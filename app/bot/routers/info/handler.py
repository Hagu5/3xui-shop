import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery
from aiogram.utils.i18n import gettext as _

from app.bot.models import ServicesContainer
from app.bot.utils.navigation import NavMain
from app.config import Config
from app.db.models import User

from .keyboard import settings_keyboard, tariff_keyboard

logger = logging.getLogger(__name__)
router = Router(name=__name__)


@router.callback_query(F.data == NavMain.TARIFF)
async def callback_tariff(
    callback: CallbackQuery,
    user: User,
    services: ServicesContainer,
    state: FSMContext,
) -> None:
    logger.info(f"User {user.tg_id} opened tariff page.")

    durations = services.plan.data.get("durations", [])
    plans = services.plan.get_all_plans()
    devices = plans[0].devices if plans else "-"
    lines = []
    for plan in plans:
        for duration in durations:
            try:
                price_rub = plan.get_price(currency="RUB", duration=duration)
            except KeyError:
                continue
            try:
                price_xtr = plan.get_price(currency="XTR", duration=duration)
                stars = f" · <code>{int(price_xtr)} ⭐</code>"
            except KeyError:
                stars = ""
            lines.append(
                f"▸ <b>{duration} дн</b> — <code>{int(price_rub)} ₽</code>{stars}"
            )

    text = _("tariff:message:main").format(
        devices=devices,
        prices="\n".join(lines),
    )

    await callback.message.edit_text(
        text=text,
        reply_markup=tariff_keyboard(),
    )


@router.callback_query(F.data == NavMain.SETTINGS)
async def callback_settings(
    callback: CallbackQuery,
    user: User,
    services: ServicesContainer,
    state: FSMContext,
    config: Config,
) -> None:
    logger.info(f"User {user.tg_id} opened settings page.")
    await callback.message.edit_text(
        text=_("settings:message:main").format(name=user.first_name),
        reply_markup=settings_keyboard(cabinet_url=config.bot.CABINET_URL),
    )
