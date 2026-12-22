import logging
from datetime import datetime
from typing import Literal

from sqlalchemy import ForeignKey, Text, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base

logger = logging.getLogger(__name__)

TicketStatus = Literal["open", "answered", "closed"]


class Ticket(Base):
    """Support ticket owned by a user."""

    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    tg_id: Mapped[int] = mapped_column(ForeignKey("users.tg_id"), nullable=False)
    subject: Mapped[str] = mapped_column(default="", nullable=False)
    status: Mapped[str] = mapped_column(default="open", nullable=False)  # open | answered | closed
    created_at: Mapped[datetime] = mapped_column(default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        default=func.now(), onupdate=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<Ticket(id={self.id}, tg_id={self.tg_id}, status='{self.status}')>"

    @classmethod
    async def create(cls, session: AsyncSession, tg_id: int, subject: str = "") -> "Ticket":
        ticket = Ticket(tg_id=tg_id, subject=subject[:64])
        session.add(ticket)
        await session.commit()
        logger.info(f"Ticket created for {tg_id}.")
        return ticket

    @classmethod
    async def get_by_id(cls, session: AsyncSession, ticket_id: int) -> "Ticket | None":
        query = await session.execute(select(Ticket).where(Ticket.id == ticket_id))
        return query.scalar_one_or_none()

    @classmethod
    async def get_by_user(cls, session: AsyncSession, tg_id: int) -> list["Ticket"]:
        query = await session.execute(
            select(Ticket)
            .where(Ticket.tg_id == tg_id)
            .order_by(Ticket.updated_at.desc())
            .limit(10)
        )
        return list(query.scalars().all())

    @classmethod
    async def set_status(
        cls, session: AsyncSession, ticket_id: int, status: TicketStatus
    ) -> None:
        await session.execute(
            update(Ticket).where(Ticket.id == ticket_id).values(status=status)
        )
        await session.commit()


class TicketMessage(Base):
    """A single message in a support ticket thread."""

    __tablename__ = "ticket_messages"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    sender: Mapped[str] = mapped_column(nullable=False)  # user | admin
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(default=func.now(), nullable=False)

    def __repr__(self) -> str:
        return f"<TicketMessage(id={self.id}, ticket_id={self.ticket_id}, sender='{self.sender}')>"

    @classmethod
    async def create(
        cls, session: AsyncSession, ticket_id: int, sender: str, text: str
    ) -> "TicketMessage":
        message = TicketMessage(ticket_id=ticket_id, sender=sender, text=text)
        session.add(message)
        await session.commit()
        return message

    @classmethod
    async def get_by_ticket(cls, session: AsyncSession, ticket_id: int) -> list["TicketMessage"]:
        query = await session.execute(
            select(TicketMessage)
            .where(TicketMessage.ticket_id == ticket_id)
            .order_by(TicketMessage.created_at.asc())
            .limit(100)
        )
        return list(query.scalars().all())
