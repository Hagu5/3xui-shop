import logging
import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, TelegramObject
from aiogram.utils.i18n import gettext as _
from aiogram.utils.keyboard import InlineKeyboardBuilder
from redis.asyncio.client import Redis

from app.config import Config

logger = logging.getLogger(__name__)


def channel_url(channel_id: str) -> str | None:
    channel_id = channel_id.strip()
    if channel_id.startswith("@"):
        return f"https://t.me/{channel_id.lstrip('@')}"
    if channel_id.lstrip("-").isalnum() and not channel_id.startswith("-"):
        return f"https://t.me/{channel_id}"
    return None  # private -100... id: no public link derivable


class ChannelSubscriptionMiddleware(BaseMiddleware):
    """Requires subscription to the configured channel when enabled."""

    _cache: dict[int, float] = {}

    def __init__(self, config: Config, redis: Redis) -> None:
        self.config = config
        self.redis = redis
        logger.debug("Channel Subscription Middleware initialized.")

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not self.config.bot.REQUIRED_SUBSCRIPTION or not self.config.bot.CHANNEL_ID:
            return await handler(event, data)

        tg_user = event.event.from_user
        if tg_user is None or tg_user.is_bot:
            return await handler(event, data)

        if tg_user.id in self.config.bot.ADMINS:
            return await handler(event, data)

        cached_until = self._cache.get(tg_user.id, 0)
        if time.time() < cached_until:
            return await handler(event, data)

        bot = data.get("bot")
        subscribed = True
        try:
            member = await bot.get_chat_member(self.config.bot.CHANNEL_ID, tg_user.id)
            subscribed = member.status in ("member", "administrator", "creator")
        except Exception as exception:
            logger.warning(f"Subscription check failed for {tg_user.id}: {exception}")

        if not subscribed:
            builder = InlineKeyboardBuilder()
            url = channel_url(self.config.bot.CHANNEL_ID)
            if url:
                builder.row(InlineKeyboardButton(text=_("channel:button:subscribe"), url=url))
            await bot.send_message(
                chat_id=tg_user.id,
                text=_("channel:message:required"),
                reply_markup=builder.as_markup(),
            )
            logger.info(f"User {tg_user.id} blocked: channel subscription required.")
            return None

        self._cache[tg_user.id] = time.time() + 3600
        return await handler(event, data)


RULES_KEY_TEMPLATE = "safesurf:rules_accepted:{tg_id}"


class RulesMiddleware(BaseMiddleware):
    """Shows service rules on first interaction when enabled."""

    def __init__(self, config: Config, redis: Redis) -> None:
        self.config = config
        self.redis = redis
        logger.debug("Rules Middleware initialized.")

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not self.config.bot.RULES_REQUIRED:
            return await handler(event, data)

        tg_user = event.event.from_user
        if tg_user is None or tg_user.is_bot:
            return await handler(event, data)

        if tg_user.id in self.config.bot.ADMINS:
            return await handler(event, data)

        event_obj = event.event
        if isinstance(event_obj, CallbackQuery) and event_obj.data == "rules:accept":
            return await handler(event, data)

        if await self.redis.get(RULES_KEY_TEMPLATE.format(tg_id=tg_user.id)):
            return await handler(event, data)

        bot = data.get("bot")
        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(
                text=_("rules:button:accept"),
                callback_data="rules:accept",
            )
        )
        rules_text = self.config.bot.RULES_TEXT or _("rules:message:default")
        await bot.send_message(
            chat_id=tg_user.id,
            text=rules_text,
            reply_markup=builder.as_markup(),
        )
        logger.info(f"User {tg_user.id} blocked until rules are accepted.")
        return None
