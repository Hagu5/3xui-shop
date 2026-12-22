from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from aiogram.utils.i18n import gettext as _
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.bot.utils.navigation import (
    NavAdminTools,
    NavDownload,
    NavMain,
    NavProfile,
    NavReferral,
    NavSubscription,
    NavSupport,
)


def main_menu_keyboard(
    is_admin: bool = False,
    is_referral_available: bool = False,
    is_trial_available: bool = False,
    is_referred_trial_available: bool = False,
    cabinet_url: str | None = None,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    if is_referred_trial_available:
        builder.row(
            InlineKeyboardButton(
                text=_("referral:button:get_referred_trial"),
                callback_data=NavReferral.GET_REFERRED_TRIAL,
            )
        )
    elif is_trial_available:
        builder.row(
            InlineKeyboardButton(
                text=_("subscription:button:get_trial"), callback_data=NavSubscription.GET_TRIAL
            )
        )

    builder.row(
        InlineKeyboardButton(
            text=_("main_menu:button:connect"),
            callback_data=NavDownload.MAIN,
        ),
        InlineKeyboardButton(
            text=_("main_menu:button:extend"),
            callback_data=NavSubscription.MAIN,
        ),
    )
    builder.row(
        InlineKeyboardButton(
            text=_("main_menu:button:tariff"),
            callback_data=NavMain.TARIFF,
        ),
        InlineKeyboardButton(
            text=_("main_menu:button:traffic"),
            callback_data="traffic:main",
        ),
        InlineKeyboardButton(
            text=_("main_menu:button:balance"),
            callback_data="balance:main",
        ),
    )
    builder.row(
        InlineKeyboardButton(
            text=_("main_menu:button:settings"),
            callback_data=NavMain.SETTINGS,
        ),
    )

    if cabinet_url:
        builder.row(
            InlineKeyboardButton(
                text=_("main_menu:button:cabinet"),
                web_app=WebAppInfo(url=cabinet_url),
            )
        )

    row = [
        InlineKeyboardButton(
            text=_("main_menu:button:profile"),
            callback_data=NavProfile.MAIN,
        )
    ]
    if is_referral_available:
        row.append(
            InlineKeyboardButton(
                text=_("main_menu:button:referral"),
                callback_data=NavReferral.MAIN,
            )
        )
    row.append(
        InlineKeyboardButton(
            text=_("main_menu:button:support"),
            callback_data=NavSupport.MAIN,
        )
    )
    builder.row(*row)

    if is_admin:
        builder.row(
            InlineKeyboardButton(
                text=_("main_menu:button:admin_tools"),
                callback_data=NavAdminTools.MAIN,
            )
        )

    return builder.as_markup()
