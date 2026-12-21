import logging
import uuid
from decimal import Decimal

import aiohttp
from aiogram import Bot
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.utils.i18n import I18n
from aiogram.utils.i18n import gettext as _
from aiogram.utils.i18n import lazy_gettext as __
from aiohttp.web import Application
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.filters.is_dev import IsDev
from app.bot.models import ServicesContainer, SubscriptionData
from app.bot.payment_gateways import PaymentGateway
from app.bot.utils.constants import Currency, TransactionStatus
from app.bot.utils.formatting import format_device_count, format_subscription_period
from app.bot.utils.navigation import NavSubscription
from app.config import Config
from app.db.models import Transaction

logger = logging.getLogger(__name__)

PAYMENT_ID_PREFIX = "cardlink:"

# Статусы счёта Cardlink: NEW, PROCESS, UNDERPAID, SUCCESS, OVERPAID, FAIL
BILL_STATUSES_SUCCESS = ("SUCCESS", "OVERPAID")
BILL_STATUSES_FAILED = ("FAIL",)


class Cardlink(PaymentGateway):
    name = ""
    currency = Currency.RUB
    callback = NavSubscription.PAY_CARDLINK

    def __init__(
        self,
        app: Application,
        config: Config,
        session: async_sessionmaker,
        storage: RedisStorage,
        bot: Bot,
        i18n: I18n,
        services: ServicesContainer,
    ) -> None:
        self.name = __("payment:gateway:cardlink")
        self.app = app
        self.config = config
        self.session = session
        self.storage = storage
        self.bot = bot
        self.i18n = i18n
        self.services = services
        self._http: aiohttp.ClientSession | None = None
        logger.info("Cardlink payment gateway initialized.")

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._http is None or self._http.closed:
            base_url = self.config.cardlink.BASE_URL
            if not base_url.endswith("/"):
                base_url += "/"
            self._http = aiohttp.ClientSession(
                base_url=base_url,
                headers={
                    "Authorization": f"Bearer {self.config.cardlink.API_TOKEN}",
                    "Accept": "application/json",
                },
                timeout=aiohttp.ClientTimeout(total=30),
            )
        return self._http

    async def create_payment(self, data: SubscriptionData) -> str:
        if await IsDev()(user_id=data.user_id):
            amount = Decimal("1")
        else:
            amount = Decimal(str(data.price))

        devices = format_device_count(data.devices)
        duration = format_subscription_period(data.duration)

        bill_id, pay_url = await self._create_bill(
            amount=amount,
            title=_("payment:invoice:title").format(devices=devices, duration=duration),
            description=_("payment:invoice:description").format(devices=devices, duration=duration),
        )
        if not bill_id or not pay_url:
            raise RuntimeError("Cardlink did not return bill data.")

        async with self.session() as session:
            await Transaction.create(
                session=session,
                tg_id=data.user_id,
                subscription=data.pack(),
                payment_id=f"{PAYMENT_ID_PREFIX}{bill_id}",
                status=TransactionStatus.PENDING,
            )

        logger.info(f"Payment link created for user {data.user_id}: {pay_url}")
        return pay_url

    async def handle_payment_succeeded(self, payment_id: str) -> None:
        await self._on_payment_succeeded(payment_id)

    async def handle_payment_canceled(self, payment_id: str) -> None:
        await self._on_payment_canceled(payment_id)

    async def _create_bill(self, amount: Decimal, title: str, description: str) -> tuple[str | None, str | None]:
        bot_username = (await self.bot.get_me()).username
        payload = {
            "amount": str(amount),
            "shop_id": self.config.cardlink.SHOP_ID,
            "order_id": str(uuid.uuid4()),
            "name": title,
            "description": description,
            "type": "NORMAL",
            "currency_in": self.currency.code,
            "ttl": 3600,
            "success_url": f"https://t.me/{bot_username}",
            "fail_url": f"https://t.me/{bot_username}",
        }
        try:
            session = await self._get_session()
            async with session.post("/bill/create", json=payload) as response:
                body = await response.json()
                if response.status != 200 or not body.get("success"):
                    logger.error(f"Cardlink bill creation failed: {response.status} {body}")
                    return None, None
                return body.get("bill_id"), body.get("link_page_url") or body.get("link_url")
        except Exception as exception:
            logger.error(f"Cardlink bill creation error: {exception}")
            return None, None

    async def _get_bill_status(self, bill_id: str) -> str | None:
        try:
            session = await self._get_session()
            async with session.get("/bill/status", params={"id": bill_id}) as response:
                body = await response.json()
                if response.status != 200:
                    logger.error(f"Cardlink bill status failed: {response.status} {body}")
                    return None
                return body.get("status")
        except Exception as exception:
            logger.error(f"Cardlink bill status error for {bill_id}: {exception}")
            return None

    async def check_pending_bills(self) -> None:
        async with self.session() as session:
            stmt = select(Transaction).where(
                Transaction.status == TransactionStatus.PENDING,
                Transaction.payment_id.like(f"{PAYMENT_ID_PREFIX}%"),
            )
            result = await session.execute(stmt)
            pending_transactions = result.scalars().all()

        if not pending_transactions:
            return

        logger.info(f"[Cardlink] Checking {len(pending_transactions)} pending bills.")
        for transaction in pending_transactions:
            bill_id = transaction.payment_id.removeprefix(PAYMENT_ID_PREFIX)
            status = await self._get_bill_status(bill_id)

            if status in BILL_STATUSES_SUCCESS:
                logger.info(f"[Cardlink] Bill {bill_id} paid.")
                await self.handle_payment_succeeded(transaction.payment_id)
            elif status in BILL_STATUSES_FAILED:
                logger.info(f"[Cardlink] Bill {bill_id} failed.")
                await self.handle_payment_canceled(transaction.payment_id)
