from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from aiogram.utils.i18n import gettext as _
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.bot.utils.navigation import NavSubscription, NavSupport


def tariff_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text=_("tariff:button:buy"),
            callback_data=NavSubscription.MAIN,
        )
    )
    builder.row(
        InlineKeyboardButton(
            text=_("tariff:button:support"),
            callback_data=NavSupport.MAIN,
        )
    )
    builder.row(
        InlineKeyboardButton(
            text=_("tariff:button:back"),
            callback_data="main_menu",
        )
    )
    return builder.as_markup()


def settings_keyboard(cabinet_url: str | None = None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if cabinet_url:
        builder.row(
            InlineKeyboardButton(
                text=_("main_menu:button:cabinet"),
                web_app=WebAppInfo(url=cabinet_url),
            )
        )
    builder.row(
        InlineKeyboardButton(
            text=_("tariff:button:support"),
            callback_data=NavSupport.MAIN,
        )
    )
    builder.row(
        InlineKeyboardButton(
            text=_("tariff:button:back"),
            callback_data="main_menu",
        )
    )
    return builder.as_markup()
