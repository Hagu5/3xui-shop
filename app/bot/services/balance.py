import logging

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Balance, Transaction

logger = logging.getLogger(__name__)


class BalanceService:
    def __init__(self, session_factory: async_sessionmaker) -> None:
        self.session_factory = session_factory
        logger.info("Balance Service initialized.")

    async def get_kopeks(self, tg_id: int) -> int:
        async with self.session_factory() as session:
            return await Balance.get_kopeks(session=session, tg_id=tg_id)

    async def add(self, tg_id: int, kopeks: int) -> int:
        async with self.session_factory() as session:
            new_balance = await Balance.add(session=session, tg_id=tg_id, kopeks=kopeks)
        logger.info(f"Balance of {tg_id} changed by {kopeks} kopeks. New: {new_balance}")
        return new_balance

    async def deduct(self, tg_id: int, kopeks: int) -> bool:
        async with self.session_factory() as session:
            success = await Balance.deduct(session=session, tg_id=tg_id, kopeks=kopeks)
        if success:
            logger.info(f"Balance of {tg_id} deducted by {kopeks} kopeks.")
        return success
