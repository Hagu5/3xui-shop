import logging

from aiogram import F, Router
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import CallbackQuery
from aiogram.utils.i18n import gettext as _
from redis.asyncio.client import Redis

from app.bot.models import ServicesContainer
from app.bot.routers.main_menu.handler import redirect_to_main_menu
from app.config import Config
from app.db.models import User

from app.bot.utils.constants import RULES_KEY_TEMPLATE

logger = logging.getLogger(__name__)
router = Router(name=__name__)


@router.callback_query(F.data == "rules:accept")
async def callback_rules_accept(
    callback: CallbackQuery,
    user: User,
    services: ServicesContainer,
    config: Config,
    redis: Redis,
    storage: RedisStorage,
    bot,
) -> None:
    await redis.set(RULES_KEY_TEMPLATE.format(tg_id=user.tg_id), "1")
    logger.info(f"User {user.tg_id} accepted the rules.")
    await redirect_to_main_menu(
        bot=bot,
        user=user,
        services=services,
        config=config,
        storage=storage,
    )
