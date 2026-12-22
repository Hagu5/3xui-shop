import json
import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.i18n import gettext as _
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.bot.filters import IsAdmin
from app.bot.models import ServicesContainer
from app.bot.routers.misc.keyboard import back_button, back_to_main_menu_button
from app.bot.services.plan import PlanService
from app.bot.utils.navigation import NavAdminTools
from app.config import DEFAULT_PLANS_DIR
from app.db.models import User

logger = logging.getLogger(__name__)
router = Router(name=__name__)


class TariffState(StatesGroup):
    editing_price = State()


def tariffs_keyboard(plan: dict) -> "object":
    builder = InlineKeyboardBuilder()
    prices = (plan.get("prices") or {}).get("RUB", {})
    for duration in plan.get("durations", []):
        builder.row(
            InlineKeyboardButton(
                text=_("tariff_editor:button:duration").format(
                    duration=duration, price=prices.get(str(duration), "—")
                ),
                callback_data=f"{NavAdminTools.TARIFF_EDIT_DURATION}_{duration}",
            )
        )
    builder.row(back_button(NavAdminTools.MAIN))
    builder.row(back_to_main_menu_button())
    return builder.as_markup()


def load_plans_file() -> dict:
    return json.loads(DEFAULT_PLANS_DIR.read_text(encoding="utf-8"))


@router.callback_query(F.data == NavAdminTools.TARIFF_EDITOR, IsAdmin())
async def callback_tariff_editor(
    callback: CallbackQuery,
    user: User,
    services: ServicesContainer,
) -> None:
    logger.info(f"Admin {user.tg_id} opened tariff editor.")
    plan = services.plan.get_all_plans()[0]
    durations = services.plan.get_durations()
    data = {
        "devices": plan.devices,
        "prices": {"RUB": {str(d): plan.get_price(currency="RUB", duration=d) for d in durations}},
        "durations": durations,
    }
    await callback.message.edit_text(
        text=_("tariff_editor:message:main").format(devices=plan.devices),
        reply_markup=tariffs_keyboard(data),
    )


@router.callback_query(
    F.data.startswith(NavAdminTools.TARIFF_EDIT_DURATION + "_"), IsAdmin()
)
async def callback_tariff_edit_duration(
    callback: CallbackQuery,
    user: User,
    state: FSMContext,
) -> None:
    duration = int(callback.data.split("_")[-1])
    await state.set_state(TariffState.editing_price)
    await state.update_data(duration=duration)
    await callback.message.edit_text(
        text=_("tariff_editor:message:enter_price").format(duration=duration),
        reply_markup=None,
    )


@router.message(TariffState.editing_price, F.text, IsAdmin())
async def message_tariff_price_entered(
    message: Message,
    user: User,
    services: ServicesContainer,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    duration = int(data.get("duration", 0))
    try:
        price = int(message.text.strip())
        if price <= 0:
            raise ValueError
    except ValueError:
        await message.answer(text=_("tariff_editor:message:invalid_price"))
        return

    plans_data = load_plans_file()
    for plan in plans_data.get("plans", []):
        plan.setdefault("prices", {}).setdefault("RUB", {})[str(duration)] = price
    DEFAULT_PLANS_DIR.write_text(
        json.dumps(plans_data, ensure_ascii=False, indent=4), encoding="utf-8"
    )

    new_service = PlanService()
    services.plan = new_service
    await state.set_state(None)
    logger.info(f"Admin {user.tg_id} set price for {duration} days to {price} RUB.")

    plan = new_service.get_all_plans()[0]
    durations = new_service.get_durations()
    data_view = {
        "devices": plan.devices,
        "prices": {"RUB": {str(d): plan.get_price(currency="RUB", duration=d) for d in durations}},
        "durations": durations,
    }
    await message.answer(
        text=_("tariff_editor:message:price_updated").format(duration=duration, price=price),
        reply_markup=tariffs_keyboard(data_view),
    )
