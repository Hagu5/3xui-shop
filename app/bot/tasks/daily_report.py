import logging
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot.models import SubscriptionData
from app.bot.services import NotificationService
from app.bot.utils.constants import TransactionStatus
from app.db.models import Transaction, User

logger = logging.getLogger(__name__)


async def send_daily_report(
    session_factory: async_sessionmaker,
    notification_service: NotificationService,
) -> None:
    session: AsyncSession
    async with session_factory() as session:
        day_ago = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=24)  # sqlite returns naive datetimes

        completed = (
            await session.execute(
                select(Transaction).where(
                    Transaction.status == TransactionStatus.COMPLETED,
                    Transaction.updated_at >= day_ago,
                )
            )
        ).scalars().all()

        canceled_count = (
            await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.status == TransactionStatus.CANCELED,
                    Transaction.updated_at >= day_ago,
                )
            )
        ).scalar_one()

        new_users_count = (
            await session.execute(
                select(func.count(User.id)).where(User.created_at >= day_ago)
            )
        ).scalar_one()

    total_revenue = 0.0
    for transaction in completed:
        try:
            data = SubscriptionData.unpack(transaction.subscription)
            total_revenue += data.price
        except Exception as exception:
            logger.debug(f"Failed to unpack transaction {transaction.payment_id}: {exception}")

    lines = [
        "📊 <b>Ежедневный отчёт</b>",
        "",
        f"✅ Оплачено заказов: {len(completed)}",
        f"💰 Выручка: {total_revenue:g} ₽",
        f"❌ Отменено заказов: {canceled_count}",
        f"👤 Новых пользователей: {new_users_count}",
    ]
    await notification_service.notify_developer(text="\n".join(lines))
    logger.info(
        f"[Daily report] completed={len(completed)} revenue={total_revenue:g} "
        f"canceled={canceled_count} new_users={new_users_count}"
    )


def start_scheduler(
    session_factory: async_sessionmaker,
    notification_service: NotificationService,
) -> None:
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        send_daily_report,
        CronTrigger(hour=5, minute=0),  # 10:00 Yekaterinburg (server runs in UTC)
        args=[session_factory, notification_service],
    )
    scheduler.start()
    logger.info("Daily report scheduler started.")
