from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .server_pool import Connection, ServerPoolService

import logging

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.models import ClientData
from app.bot.utils.time import (
    add_days_to_timestamp,
    days_to_timestamp,
    get_current_timestamp,
)
from app.config import Config
from app.db.models import Promocode, User

logger = logging.getLogger(__name__)


class VPNService:
    def __init__(
        self,
        config: Config,
        session: async_sessionmaker,
        server_pool_service: ServerPoolService,
    ) -> None:
        self.config = config
        self.session = session
        self.server_pool_service = server_pool_service
        logger.info("VPN Service initialized.")

    async def _get_client_entries(self, user: User) -> tuple[Connection | None, list[dict[str, Any]]]:
        connection = await self.server_pool_service.get_connection(user)
        if not connection:
            return None, []
        try:
            entries = [
                entry
                for entry in await connection.v3.list_clients()
                if entry.get("email") == str(user.tg_id)
            ]
        except Exception as exception:
            logger.error(f"Failed to fetch clients for {user.tg_id}: {exception}")
            return connection, []
        return connection, entries

    async def is_client_exists(self, user: User) -> dict[str, Any] | None:
        connection, entries = await self._get_client_entries(user)

        if not connection:
            return None

        if entries:
            logger.debug(f"Client {user.tg_id} exists on server {connection.server.name}.")
            return entries[0]

        logger.critical(f"Client {user.tg_id} not found on server {connection.server.name}.")
        return None

    async def get_limit_ip(self, user: User, client: dict[str, Any]) -> int:
        return int(client.get("limitIp") or 0)

    async def get_client_data(self, user: User) -> ClientData | None:
        logger.debug(f"Starting to retrieve client data for {user.tg_id}.")

        connection, entries = await self._get_client_entries(user)

        if not connection or not entries:
            logger.critical(f"Client {user.tg_id} not found on server {connection.server.name if connection else '-'}.")
            return None

        try:
            client = entries[0]
            limit_ip = await self.get_limit_ip(user=user, client=client)
            max_devices = -1 if limit_ip == 0 else limit_ip
            traffic_total = int(client.get("totalGB") or 0)
            expiry_time = -1 if client.get("expiryTime", 0) == 0 else int(client["expiryTime"])

            traffic_used = 0
            traffic_up = 0
            traffic_down = 0
            for entry in entries:
                traffic = entry.get("traffic") or {}
                traffic_up += int(traffic.get("up") or 0)
                traffic_down += int(traffic.get("down") or 0)
            traffic_used = traffic_up + traffic_down

            if traffic_total <= 0:
                traffic_remaining = -1
                traffic_total = -1
            else:
                traffic_remaining = traffic_total - traffic_used

            devices_online = 0
            last_online = 0
            try:
                for inbound in await connection.v3.list_inbounds():
                    for stat in inbound.get("clientStats") or []:
                        if stat.get("email") == str(user.tg_id):
                            seen = int(stat.get("lastOnline") or 0)
                            if seen > 0:
                                devices_online += 1
                                last_online = max(last_online, seen)
            except Exception as exception:
                logger.debug(f"Failed to fetch device activity for {user.tg_id}: {exception}")

            client_data = ClientData(
                max_devices=max_devices,
                traffic_total=traffic_total,
                traffic_remaining=traffic_remaining,
                traffic_used=traffic_used,
                traffic_up=traffic_up,
                traffic_down=traffic_down,
                expiry_time=expiry_time,
                devices_online=devices_online,
                last_online=last_online,
            )
            logger.debug(f"Successfully retrieved client data for {user.tg_id}: {client_data}.")
            return client_data
        except Exception as exception:
            logger.error(f"Error retrieving client data for {user.tg_id}: {exception}")
            return None

    async def get_key(self, user: User) -> str | None:
        async with self.session() as session:
            user = await User.get(session=session, tg_id=user.tg_id)

        if not user.server_id:
            logger.debug(f"Server ID for user {user.tg_id} not found.")
            return None

        from app.bot.utils.network import extract_base_url

        subscription = extract_base_url(
            url=self.config.xui.PUBLIC_HOST or user.server.host,
            port=self.config.xui.SUBSCRIPTION_PORT,
            path=self.config.xui.SUBSCRIPTION_PATH,
        )
        key = f"{subscription}{user.vpn_id}"
        logger.debug(f"Fetched key for {user.tg_id}: {key}.")
        return key

    async def create_client(
        self,
        user: User,
        devices: int,
        duration: int,
        enable: bool = True,
        flow: str = "xtls-rprx-vision",
        total_gb: int = 0,
    ) -> bool:
        logger.info(f"Creating new client {user.tg_id} | {devices} devices {duration} days.")

        await self.server_pool_service.assign_server_to_user(user)
        connection = await self.server_pool_service.get_connection(user)

        if not connection:
            return False

        client = {
            "email": str(user.tg_id),
            "id": user.vpn_id,
            "enable": enable,
            "expiryTime": days_to_timestamp(duration),
            "flow": flow,
            "limitIp": devices,
            "subId": user.vpn_id,
            "totalGB": total_gb,
            "comment": "safesurf",
        }

        try:
            inbound_ids = [inbound["id"] for inbound in await connection.v3.list_inbounds()]
        except Exception as exception:
            logger.error(f"Error fetching inbounds for {user.tg_id}: {exception}")
            return False

        if not inbound_ids:
            logger.critical(f"No inbounds found on server {connection.server.name}.")
            return False

        try:
            await connection.v3.add_client(inbound_ids=inbound_ids, client=client)
            logger.info(
                f"Successfully created client for {user.tg_id} "
                f"in {len(inbound_ids)} inbounds."
            )
            return True
        except Exception as exception:
            logger.error(f"Error creating client for {user.tg_id}: {exception}")
            return False

    async def update_client(
        self,
        user: User,
        devices: int,
        duration: int,
        replace_devices: bool = False,
        replace_duration: bool = False,
        enable: bool = True,
        flow: str = "xtls-rprx-vision",
        total_gb: int = 0,
    ) -> bool:
        logger.info(f"Updating client {user.tg_id} | {devices} devices {duration} days.")
        connection = await self.server_pool_service.get_connection(user)

        if not connection:
            return False

        try:
            existing = await self.is_client_exists(user)

            if existing is None:
                logger.critical(f"Client {user.tg_id} not found for update.")
                return False

            if not replace_devices:
                current_device_limit = await self.get_limit_ip(user=user, client=existing)
                devices = current_device_limit + devices

            current_time = get_current_timestamp()

            if not replace_duration:
                expiry_time_to_use = max(int(existing.get("expiryTime") or 0), current_time)
            else:
                expiry_time_to_use = current_time

            expiry_time = add_days_to_timestamp(timestamp=expiry_time_to_use, days=duration)

            if total_gb <= 0:
                # Preserve previously purchased traffic (RESET_TRAFFIC_ON_PAYMENT=false).
                total_gb = int(existing.get("totalGB") or 0)

            client = {
                "email": str(user.tg_id),
                "subId": user.vpn_id,
                "totalGB": total_gb,
                "expiryTime": expiry_time,
                "limitIp": devices,
                "enable": enable,
                "flow": flow,
                "comment": "safesurf",
            }

            await connection.v3.update_client(email=str(user.tg_id), client=client)
            logger.info(f"Client {user.tg_id} updated successfully.")
            return True
        except Exception as exception:
            logger.error(f"Error updating client {user.tg_id}: {exception}")
            return False

    async def create_subscription(self, user: User, devices: int, duration: int) -> bool:
        if not await self.is_client_exists(user):
            return await self.create_client(user=user, devices=devices, duration=duration)
        return False

    async def add_traffic(self, user: User, gb: int) -> bool:
        """Add purchased traffic (GB) on top of the client's current limit."""
        connection = await self.server_pool_service.get_connection(user)
        if not connection:
            return False
        try:
            entries = [
                entry
                for entry in await connection.v3.list_clients()
                if entry.get("email") == str(user.tg_id)
            ]
            if not entries:
                logger.critical(f"Client {user.tg_id} not found for traffic top-up.")
                return False
            current = max(int(entry.get("totalGB") or 0) for entry in entries)
            new_total = current + gb * 1024**3
            await connection.v3.update_client(
                email=str(user.tg_id),
                client={
                    "email": str(user.tg_id),
                    "subId": user.vpn_id,
                    "totalGB": new_total,
                    "expiryTime": int(entries[0].get("expiryTime") or 0),
                    "limitIp": int(entries[0].get("limitIp") or 0),
                    "enable": bool(entries[0].get("enable", True)),
                    "comment": "safesurf",
                },
            )
            logger.info(f"Added {gb} GB traffic to {user.tg_id}: total {new_total} bytes.")
            return True
        except Exception as exception:
            logger.error(f"Failed to add traffic for {user.tg_id}: {exception}")
            return False

    async def extend_subscription(self, user: User, devices: int, duration: int) -> bool:
        return await self.update_client(
            user=user,
            devices=devices,
            duration=duration,
            replace_devices=True,
        )

    async def change_subscription(self, user: User, devices: int, duration: int) -> bool:
        if await self.is_client_exists(user):
            return await self.update_client(
                user,
                devices,
                duration,
                replace_devices=True,
                replace_duration=True,
            )
        return False

    async def process_bonus_days(self, user: User, duration: int, devices: int) -> bool:
        if await self.is_client_exists(user):
            updated = await self.update_client(user=user, devices=0, duration=duration)
            if updated:
                logger.info(f"Updated client {user.tg_id} with additional {duration} days(-s).")
                return True
        else:
            created = await self.create_client(user=user, devices=devices, duration=duration)
            if created:
                logger.info(f"Created client {user.tg_id} with additional {duration} days(-s)")
                return True

        return False

    async def activate_promocode(self, user: User, promocode: Promocode) -> bool:
        async with self.session() as session:
            activated = await Promocode.set_activated(
                session=session,
                code=promocode.code,
                user_id=user.tg_id,
            )

        if not activated:
            logger.critical(f"Failed to activate promocode {promocode.code} for user {user.tg_id}.")
            return False

        logger.info(f"Begun applying promocode ({promocode.code}) to a client {user.tg_id}.")
        success = await self.process_bonus_days(
            user,
            duration=promocode.duration,
            devices=self.config.shop.BONUS_DEVICES_COUNT,
        )

        if success:
            return True

        async with self.session() as session:
            await Promocode.set_deactivated(session=session, code=promocode.code)

        logger.warning(f"Promocode {promocode.code} not activated due to failure.")
        return False
