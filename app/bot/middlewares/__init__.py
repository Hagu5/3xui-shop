from aiogram import Dispatcher
from aiogram.utils.i18n import I18n, SimpleI18nMiddleware
from redis.asyncio.client import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import Config

from .database import DBSessionMiddleware
from .gating import ChannelSubscriptionMiddleware, RulesMiddleware
from .garbage import GarbageMiddleware
from .maintenance import MaintenanceMiddleware
from .throttling import ThrottlingMiddleware


def register(
    dispatcher: Dispatcher,
    i18n: I18n,
    session: async_sessionmaker,
    config: Config,
    redis: Redis,
) -> None:
    middlewares = [
        ThrottlingMiddleware(),
        GarbageMiddleware(),
        SimpleI18nMiddleware(i18n),
        MaintenanceMiddleware(),
        DBSessionMiddleware(session),
        ChannelSubscriptionMiddleware(config, redis),
        RulesMiddleware(config, redis),
    ]

    for middleware in middlewares:
        dispatcher.update.middleware.register(middleware)
