import logging
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base

logger = logging.getLogger(__name__)


class Blacklist(Base):
    """Users blocked from using the bot."""

    __tablename__ = "blacklist"

    tg_id: Mapped[int] = mapped_column(primary_key=True, nullable=False)
    reason: Mapped[str] = mapped_column(default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(default=func.now(), nullable=False)

    def __repr__(self) -> str:
        return f"<Blacklist(tg_id={self.tg_id})>"

    @classmethod
    async def is_banned(cls, session: AsyncSession, tg_id: int) -> bool:
        query = await session.execute(
            select(func.count()).select_from(Blacklist).where(Blacklist.tg_id == tg_id)
        )
        return (query.scalar_one() or 0) > 0

    @classmethod
    async def ban(cls, session: AsyncSession, tg_id: int, reason: str = "") -> None:
        session.add(Blacklist(tg_id=tg_id, reason=reason[:255]))
        try:
            await session.commit()
            logger.info(f"User {tg_id} banned. Reason: {reason}")
        except Exception as exception:
            await session.rollback()
            logger.warning(f"User {tg_id} is already banned: {exception}")

    @classmethod
    async def unban(cls, session: AsyncSession, tg_id: int) -> bool:
        query = await session.execute(select(Blacklist).where(Blacklist.tg_id == tg_id))
        entry = query.scalar_one_or_none()
        if not entry:
            return False
        await session.delete(entry)
        await session.commit()
        logger.info(f"User {tg_id} unbanned.")
        return True
