import logging
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.bot.payment_gateways import Cardlink

logger = logging.getLogger(__name__)


def start_scheduler(gateway: Cardlink) -> None:
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        gateway.check_pending_bills,
        "interval",
        minutes=1,
        next_run_time=datetime.now(),
    )
    scheduler.start()
    logger.info("Cardlink pending bills scheduler started.")
