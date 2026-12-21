import logging
from datetime import datetime

from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from redis.asyncio.client import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.services import NotificationService, VPNService
from app.db.models import User

logger = logging.getLogger(__name__)

REDIS_KEY_TEMPLATE = "safesurf:traffic_alert:{tg_id}:{threshold}"

GB = 1024**3


async def check_traffic_thresholds(
    session_factory: async_sessionmaker,
    redis: Redis,
    bot: Bot,
    vpn_service: VPNService,
    notification_service: NotificationService,
) -> None:
    async with session_factory() as session:
        users = await User.get_all(session=session)

    for user in users:
        try:
            client_data = await vpn_service.get_client_data(user)
        except Exception as exception:
            logger.debug(f"Traffic check skipped for {user.tg_id}: {exception}")
            continue
        if not client_data:
            continue
        total_bytes = client_data.raw_traffic_total
        used_bytes = client_data.raw_traffic_used
        if total_bytes <= 0 or used_bytes <= 0:
            continue
        percent = used_bytes / total_bytes
        for threshold in (1.0, 0.8):
            if percent >= threshold:
                key = REDIS_KEY_TEMPLATE.format(tg_id=user.tg_id, threshold=threshold)
                if await redis.set(key, "1", nx=True, ex=7 * 86400):
                    if threshold >= 1.0:
                        text = (
                            "⚠️ Трафик исчерпан. Подключение может работать "
                            "нестабильно. Докупите пакет: «📶 Купить трафик»."
                        )
                    else:
                        text = (
                            "📊 Использовано 80% трафика. Чтобы не остаться без "
                            "интернета, докупите пакет: «📶 Купить трафик»."
                        )
                    try:
                        await bot.send_message(user.tg_id, text)
                    except Exception as exception:
                        logger.warning(
                            f"Failed to send traffic alert to {user.tg_id}: {exception}"
                        )


def start_scheduler(
    session_factory: async_sessionmaker,
    redis: Redis,
    bot: Bot,
    vpn_service: VPNService,
    notification_service: NotificationService,
) -> None:
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        check_traffic_thresholds,
        "interval",
        hours=1,
        next_run_time=datetime.now(),
        args=(session_factory, redis, bot, vpn_service, notification_service),
    )
    scheduler.start()
    logger.info("Traffic threshold scheduler started.")
