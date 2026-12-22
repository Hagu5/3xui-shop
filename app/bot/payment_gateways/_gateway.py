import logging
from abc import ABC, abstractmethod

from aiogram import Bot
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.utils.i18n import I18n
from aiogram.utils.i18n import gettext as _
from aiogram.utils.i18n import lazy_gettext as __
from aiohttp.web import Application
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.models import ServicesContainer, SubscriptionData
from app.bot.routers.main_menu.handler import redirect_to_main_menu
from app.bot.utils.constants import (
    DEFAULT_LANGUAGE,
    EVENT_PAYMENT_CANCELED_TAG,
    EVENT_PAYMENT_SUCCEEDED_TAG,
    Currency,
    TransactionStatus,
)
from app.bot.utils.formatting import format_device_count, format_subscription_period
from app.config import Config
from app.db.models import Transaction, User

logger = logging.getLogger(__name__)

from app.bot.models import SubscriptionData
from app.bot.utils.constants import Currency
from app.bot.utils.navigation import NavSubscription


class PaymentGateway(ABC):
    name: str
    currency: Currency
    callback: str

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
        self.app = app
        self.config = config
        self.session = session
        self.storage = storage
        self.bot = bot
        self.i18n = i18n
        self.services = services

    @abstractmethod
    async def create_payment(self, data: SubscriptionData) -> str:
        pass

    @abstractmethod
    async def handle_payment_succeeded(self, payment_id: str) -> None:
        pass

    @abstractmethod
    async def handle_payment_canceled(self, payment_id: str) -> None:
        pass

    async def _on_payment_succeeded(self, payment_id: str) -> None:
        logger.info(f"Payment succeeded {payment_id}")

        async with self.session() as session:
            transaction = await Transaction.get_by_id(session=session, payment_id=payment_id)
            data = SubscriptionData.unpack(transaction.subscription)
            logger.debug(f"Subscription data unpacked: {data}")
            user = await User.get(session=session, tg_id=data.user_id)

            await Transaction.update(
                session=session,
                payment_id=payment_id,
                status=TransactionStatus.COMPLETED,
            )

        if data.state == NavSubscription.BALANCE:
            new_balance = await self.services.balance.add(user.tg_id, data.duration)
            await self.bot.send_message(
                user.tg_id,
                _("balance:message:credited").format(
                    amount=f"{data.duration / 100:g}",
                    balance=f"{new_balance / 100:g}",
                ),
            )
            await self.services.notification.notify_developer(
                text=EVENT_PAYMENT_SUCCEEDED_TAG
                + "\n\n"
                + _("payment:event:balance_topped").format(
                    payment_id=payment_id,
                    user_id=user.tg_id,
                    username=f"@{user.username}" if user.username else "—",
                    amount=f"{data.duration / 100:g}",
                ),
            )
            locale = user.language_code if user else DEFAULT_LANGUAGE
            with self.i18n.use_locale(locale):
                await redirect_to_main_menu(
                    bot=self.bot,
                    user=user,
                    services=self.services,
                    config=self.config,
                    storage=self.storage,
                )
            return

        if data.state == NavSubscription.TRAFFIC:
            await self.services.vpn.add_traffic(user=user, gb=data.duration)
            logger.info(f"Traffic +{data.duration} GB purchased by {user.tg_id}")
            await self.bot.send_message(
                user.tg_id,
                _("traffic:message:purchased").format(gb=data.duration),
            )
            await self.services.notification.notify_developer(
                text=EVENT_PAYMENT_SUCCEEDED_TAG
                + "\n\n"
                + _("payment:event:traffic_purchased").format(
                    payment_id=payment_id,
                    user_id=user.tg_id,
                    username=f"@{user.username}" if user.username else "—",
                    gb=data.duration,
                    price=f"{data.price:g}",
                ),
            )
            locale = user.language_code if user else DEFAULT_LANGUAGE
            with self.i18n.use_locale(locale):
                await redirect_to_main_menu(
                    bot=self.bot,
                    user=user,
                    services=self.services,
                    config=self.config,
                    storage=self.storage,
                )
            return

        if self.config.shop.REFERRER_REWARD_ENABLED:
            await self.services.referral.add_referrers_rewards_on_payment(
                referred_tg_id=data.user_id,
                payment_amount=data.price,  # TODO: (!) add currency unified processing
                payment_id=payment_id,
            )
            if payment_id.startswith("cardlink:") and data.state != NavSubscription.TRAFFIC:
                await self.services.referral.grant_first_topup_bonus(
                    referred_tg_id=data.user_id,
                    payment_amount=data.price,
                    payment_id=payment_id,
                )
                referred_bonus = await self.services.referral.grant_referred_first_topup_bonus(
                    referred_tg_id=data.user_id,
                    payment_amount=data.price,
                    payment_id=payment_id,
                )
                if referred_bonus:
                    await self.bot.send_message(
                        data.user_id,
                        _("referral:message:referred_bonus_credited").format(
                            amount=f"{referred_bonus / 100:g}"
                        ),
                    )

        await self.services.notification.notify_developer(
            text=EVENT_PAYMENT_SUCCEEDED_TAG
            + "\n\n"
            + _("payment:event:payment_succeeded").format(
                payment_id=payment_id,
                user_id=user.tg_id,
                username=f"@{user.username}" if user.username else "—",
                price=f"{data.price:g}",
                devices=format_device_count(data.devices),
                duration=format_subscription_period(data.duration),
            ),
        )

        locale = user.language_code if user else DEFAULT_LANGUAGE
        with self.i18n.use_locale(locale):
            await redirect_to_main_menu(
                bot=self.bot,
                user=user,
                services=self.services,
                config=self.config,
                storage=self.storage,
            )

            if data.is_extend:
                await self.services.vpn.extend_subscription(
                    user=user,
                    devices=data.devices,
                    duration=data.duration,
                )
                logger.info(f"Subscription extended for user {user.tg_id}")
                await self.services.notification.notify_extend_success(
                    user_id=user.tg_id,
                    data=data,
                )
            elif data.is_change:
                await self.services.vpn.change_subscription(
                    user=user,
                    devices=data.devices,
                    duration=data.duration,
                )
                logger.info(f"Subscription changed for user {user.tg_id}")
                await self.services.notification.notify_change_success(
                    user_id=user.tg_id,
                    data=data,
                )
            else:
                await self.services.vpn.create_subscription(
                    user=user,
                    devices=data.devices,
                    duration=data.duration,
                )
                logger.info(f"Subscription created for user {user.tg_id}")
                key = await self.services.vpn.get_key(user)
                await self.services.notification.notify_purchase_success(
                    user_id=user.tg_id,
                    key=key,
                )

    async def _on_payment_canceled(self, payment_id: str) -> None:
        logger.info(f"Payment canceled {payment_id}")
        async with self.session() as session:
            transaction = await Transaction.get_by_id(session=session, payment_id=payment_id)
            data = SubscriptionData.unpack(transaction.subscription)

            await Transaction.update(
                session=session,
                payment_id=payment_id,
                status=TransactionStatus.CANCELED,
            )

        await self.services.notification.notify_developer(
            text=EVENT_PAYMENT_CANCELED_TAG
            + "\n\n"
            + _("payment:event:payment_canceled").format(
                payment_id=payment_id,
                user_id=data.user_id,
                username=f"@{transaction.user.username}" if transaction.user.username else "—",
                price=f"{data.price:g}",
                devices=format_device_count(data.devices),
                duration=format_subscription_period(data.duration),
            ),
        )
