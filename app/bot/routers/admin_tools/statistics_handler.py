import logging
from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.types import CallbackQuery
from aiogram.utils.i18n import gettext as _
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.filters import IsAdmin
from app.bot.models import SubscriptionData
from app.bot.utils.constants import TransactionStatus
from app.bot.utils.navigation import NavAdminTools
from app.db.models import Transaction, User

logger = logging.getLogger(__name__)
router = Router(name=__name__)


@router.callback_query(F.data == NavAdminTools.STATISTICS, IsAdmin())
async def callback_statistics(
    callback: CallbackQuery,
    user: User,
    session: AsyncSession,
) -> None:
    logger.info(f"Admin {user.tg_id} opened statistics.")
    now = datetime.now(timezone.utc).replace(tzinfo=None)  # sqlite returns naive datetimes

    users_total = (
        await session.execute(select(func.count()).select_from(User))
    ).scalar_one()
    trials_total = (
        await session.execute(
            select(func.count()).select_from(User).where(User.is_trial_used.is_(True))
        )
    ).scalar_one()

    new_counts = {}
    for label, days in (("24h", 1), ("7d", 7), ("30d", 30)):
        cutoff = now - timedelta(days=days)
        new_counts[label] = (
            await session.execute(
                select(func.count()).select_from(User).where(User.created_at >= cutoff)
            )
        ).scalar_one()

    completed = (
        await session.execute(
            select(Transaction).where(Transaction.status == TransactionStatus.COMPLETED)
        )
    ).scalars().all()

    def price_of(transaction: Transaction) -> float:
        try:
            return SubscriptionData.unpack(transaction.subscription).price
        except Exception:
            return 0.0

    revenue_total = sum(price_of(t) for t in completed)
    cutoff_30d = now - timedelta(days=30)
    cutoff_24h = now - timedelta(hours=24)
    revenue_30d = sum(price_of(t) for t in completed if t.updated_at >= cutoff_30d)
    revenue_24h = sum(price_of(t) for t in completed if t.updated_at >= cutoff_24h)
    orders_30d = sum(1 for t in completed if t.updated_at >= cutoff_30d)
    paid_user_ids = {t.tg_id for t in completed}
    conversion = (len(paid_user_ids) / users_total * 100) if users_total else 0

    text = _("admin:statistics:text").format(
        users_total=users_total,
        users_24h=new_counts["24h"],
        users_7d=new_counts["7d"],
        users_30d=new_counts["30d"],
        orders_total=len(completed),
        orders_30d=orders_30d,
        revenue_total=f"{revenue_total:g}",
        revenue_30d=f"{revenue_30d:g}",
        revenue_24h=f"{revenue_24h:g}",
        trials_total=trials_total,
        trial_conversion=f"{trials_total / users_total * 100:.1f}" if users_total else "0",
        paid_users=len(paid_user_ids),
        conversion=f"{conversion:.1f}",
    )
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    from app.bot.routers.misc.keyboard import back_to_main_menu_button

    builder = InlineKeyboardBuilder()
    builder.row(back_to_main_menu_button())
    await callback.message.edit_text(
        text=text, reply_markup=builder.as_markup()
    )
