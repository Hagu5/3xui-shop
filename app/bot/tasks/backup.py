import logging
import os
import sqlite3
import tempfile
from datetime import datetime

from aiogram import Bot
from aiogram.types import FSInputFile
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

logger = logging.getLogger(__name__)

BACKUP_TAG = "#BackupDatabase"


async def send_daily_backup(bot: Bot, db_path: str, dev_id: int) -> None:
    """Copy the sqlite DB via the online backup API and send it to the dev."""
    if not dev_id:
        logger.warning("DEV_ID is not set, scheduled backup skipped.")
        return
    if not os.path.exists(db_path):
        logger.error(f"Database file not found: {db_path}")
        return

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".sqlite3")
    tmp_path = tmp.name
    tmp.close()
    try:
        source = sqlite3.connect(db_path)
        target = sqlite3.connect(tmp_path)
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()

        filename = f"backup_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.sqlite3"
        await bot.send_document(
            chat_id=dev_id,
            document=FSInputFile(path=tmp_path, filename=filename),
            caption=BACKUP_TAG,
        )
        logger.info(f"Scheduled backup sent to {dev_id}: {filename}")
    except Exception as exception:
        logger.error(f"Scheduled backup failed: {exception}")
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def start_scheduler(bot: Bot, db_path: str, dev_id: int) -> None:
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        send_daily_backup,
        CronTrigger(hour=4, minute=0),
        args=[bot, db_path, dev_id],
    )
    scheduler.start()
    logger.info("Daily backup scheduler started (04:00).")
