import logging
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Numeric, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base

logger = logging.getLogger(__name__)


class WithdrawalRequest(Base):
    """Payout request for referrer money rewards (manual payout by admin)."""

    __tablename__ = "withdrawal_requests"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_tg_id: Mapped[int] = mapped_column(nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(precision=38, scale=18), nullable=False)
    status: Mapped[str] = mapped_column(default="pending", nullable=False)  # pending | paid
    created_at: Mapped[datetime] = mapped_column(default=func.now(), nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(nullable=True)

    def __repr__(self) -> str:
        return (
            f"<WithdrawalRequest(id={self.id}, user_tg_id={self.user_tg_id}, "
            f"amount={self.amount}, status={self.status})>"
        )

    @classmethod
    async def create(cls, session: AsyncSession, user_tg_id: int, amount: Decimal):
        request = WithdrawalRequest(user_tg_id=user_tg_id, amount=amount)
        session.add(request)
        await session.commit()
        logger.info(f"Withdrawal request created for {user_tg_id}: {amount}")
        return request

    @classmethod
    async def get_by_id(cls, session: AsyncSession, request_id: int):
        query = await session.execute(
            select(WithdrawalRequest).where(WithdrawalRequest.id == request_id)
        )
        return query.scalar_one_or_none()

    @classmethod
    async def has_pending(cls, session: AsyncSession, user_tg_id: int) -> bool:
        query = await session.execute(
            select(func.count())
            .select_from(WithdrawalRequest)
            .where(
                WithdrawalRequest.user_tg_id == user_tg_id,
                WithdrawalRequest.status == "pending",
            )
        )
        return (query.scalar_one() or 0) > 0

    @classmethod
    async def mark_as_paid(cls, session: AsyncSession, request_id: int):
        await session.execute(
            update(WithdrawalRequest)
            .where(WithdrawalRequest.id == request_id)
            .values(status="paid", paid_at=func.now())
        )
        await session.commit()
