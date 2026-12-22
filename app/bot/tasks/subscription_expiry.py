import logging
from datetime import datetime, timedelta, timezone

from aiogram.utils.i18n import I18n
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from redis.asyncio.client import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot.services import NotificationService, VPNService
from app.db.models import User

logger = logging.getLogger(__name__)

REDIS_KEY_TEMPLATE = "user:notified:expiry:{window}:{tg_id}:{expiry_day}"

WINDOWS = (
    # (name, lower bound of time left, upper bound of time left)
    ("3d", timedelta(hours=48), timedelta(hours=72)),
    ("1d", timedelta(0), timedelta(hours=24)),
    ("0d", timedelta(hours=-24), timedelta(0)),
)

MESSAGE_BY_WINDOW = {
    "3d": "task:message:subscription_expiry_3d",
    "1d": "task:message:subscription_expiry",
    "0d": "task:message:subscription_expired",
}


async def notify_users_with_expiring_subscription(
    session_factory: async_sessionmaker,
    redis: Redis,
    i18n: I18n,
    vpn_service: VPNService,
    notification_service: NotificationService,
) -> None:
    session: AsyncSession
    async with session_factory() as session:
        users = await User.get_all(session=session)

        logger.info(
            f"[Background task] Starting subscription expiration check for {len(users)} users."
        )

        for user in users:
            try:
                client_data = await vpn_service.get_client_data(user)
            except Exception as exception:
                logger.debug(f"Expiry check skipped for {user.tg_id}: {exception}")
                continue

            if not client_data or client_data._expiry_time == -1:
                continue

            now = datetime.now(timezone.utc)
            expiry_datetime = datetime.fromtimestamp(
                client_data._expiry_time / 1000, timezone.utc
            )
            expiry_day = expiry_datetime.strftime("%Y%m%d")
            time_left = expiry_datetime - now

            for window, lower, upper in WINDOWS:
                if not (lower < time_left <= upper):
                    continue

                dedup_key = REDIS_KEY_TEMPLATE.format(
                    window=window, tg_id=user.tg_id, expiry_day=expiry_day
                )
                if not await redis.set(dedup_key, "true", nx=True, ex=14 * 86400):
                    continue

                await notification_service.notify_by_id(
                    chat_id=user.tg_id,
                    text=i18n.gettext(
                        MESSAGE_BY_WINDOW[window],
                        locale=user.language_code,
                    ).format(
                        devices=client_data.max_devices,
                        expiry_time=client_data.expiry_time,
                    ),
                )
                logger.info(
                    f"[Background task] Sent {window} expiry notification to user {user.tg_id}."
                )
                break

        logger.info("[Background task] Subscription check finished.")


def start_scheduler(
    session_factory: async_sessionmaker,
    redis: Redis,
    i18n: I18n,
    vpn_service: VPNService,
    notification_service: NotificationService,
) -> None:
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        notify_users_with_expiring_subscription,
        "interval",
        minutes=15,
        args=[session_factory, redis, i18n, vpn_service, notification_service],
        next_run_time=datetime.now(tz=timezone.utc),
    )
    scheduler.start()
    logger.info("Subscription expiry scheduler started.")
