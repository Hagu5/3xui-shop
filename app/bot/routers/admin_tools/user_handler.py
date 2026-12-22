import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from aiogram.utils.i18n import gettext as _
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.filters import IsAdmin
from app.bot.utils.navigation import NavAdminTools
from app.db.models import Blacklist, User

logger = logging.getLogger(__name__)
router = Router(name=__name__)


@router.callback_query(F.data == NavAdminTools.USER_EDITOR, IsAdmin())
async def callback_user_editor(callback: CallbackQuery, user: User) -> None:
    logger.info(f"Admin {user.tg_id} opened user editor.")
    await callback.answer(text=_("global:popup:development"), show_alert=True)


@router.message(Command("ban"), IsAdmin())
async def command_ban(message: Message, session: AsyncSession) -> None:
    """Ban a user: /ban <tg_id> [reason]"""
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await message.answer(text=_("admin:ban:usage"))
        return
    tg_id = int(parts[1])
    reason = parts[2] if len(parts) > 2 else ""
    await Blacklist.ban(session=session, tg_id=tg_id, reason=reason)
    await message.answer(text=_("admin:ban:banned").format(tg_id=tg_id))


@router.message(Command("unban"), IsAdmin())
async def command_unban(message: Message, session: AsyncSession) -> None:
    """Unban a user: /unban <tg_id>"""
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await message.answer(text=_("admin:ban:usage_unban"))
        return
    tg_id = int(parts[1])
    if await Blacklist.unban(session=session, tg_id=tg_id):
        await message.answer(text=_("admin:ban:unbanned").format(tg_id=tg_id))
    else:
        await message.answer(text=_("admin:ban:not_banned").format(tg_id=tg_id))
