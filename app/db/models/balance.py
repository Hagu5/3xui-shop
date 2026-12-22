import logging
from typing import Self

from sqlalchemy import ForeignKey, Integer, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from . import Base

logger = logging.getLogger(__name__)


class Balance(Base):
    """
    User balance in kopeks (1/100 of ruble).

    Attributes:
        tg_id (int): Telegram user ID (primary key, FK to users).
        kopeks (int): Balance amount in kopeks.
    """

    __tablename__ = "balances"

    tg_id: Mapped[int] = mapped_column(
        ForeignKey("users.tg_id"), primary_key=True, nullable=False
    )
    kopeks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    def __repr__(self) -> str:
        return f"<Balance(tg_id={self.tg_id}, kopeks={self.kopeks})>"

    @classmethod
    async def get_kopeks(cls, session: AsyncSession, tg_id: int) -> int:
        query = await session.execute(select(Balance.kopeks).where(Balance.tg_id == tg_id))
        return query.scalar_one_or_none() or 0

    @classmethod
    async def add(cls, session: AsyncSession, tg_id: int, kopeks: int) -> int:
        existing = await session.get(Balance, tg_id)
        if existing is None:
            session.add(Balance(tg_id=tg_id, kopeks=kopeks))
            await session.commit()
            return kopeks
        await session.execute(
            update(Balance)
            .where(Balance.tg_id == tg_id)
            .values(kopeks=Balance.kopeks + kopeks)
        )
        await session.commit()
        return existing.kopeks + kopeks

    @classmethod
    async def deduct(cls, session: AsyncSession, tg_id: int, kopeks: int) -> bool:
        current = await cls.get_kopeks(session=session, tg_id=tg_id)
        if current < kopeks:
            return False
        await session.execute(
            update(Balance)
            .where(Balance.tg_id == tg_id)
            .values(kopeks=Balance.kopeks - kopeks)
        )
        await session.commit()
        return True
