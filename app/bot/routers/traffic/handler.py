import json
import logging
from pathlib import Path

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.i18n import gettext as _
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.bot.models import ServicesContainer, SubscriptionData
from app.bot.payment_gateways import GatewayFactory
from app.bot.utils.navigation import NavSubscription
from app.config import DEFAULT_DATA_DIR

logger = logging.getLogger(__name__)
router = Router(name=__name__)

PACKAGES_FILE = DEFAULT_DATA_DIR / "traffic_packages.json"
_PACKAGES_CACHE: dict = {"mtime": 0.0, "packages": []}


def load_packages() -> list[dict]:
    try:
        mtime = PACKAGES_FILE.stat().st_mtime
        if mtime != _PACKAGES_CACHE["mtime"]:
            data = json.loads(PACKAGES_FILE.read_text(encoding="utf-8"))
            _PACKAGES_CACHE["packages"] = [
                package for package in data.get("packages", []) if package.get("enabled", True)
            ]
            _PACKAGES_CACHE["mtime"] = mtime
    except Exception as exception:
        logger.error(f"Failed to load traffic packages: {exception}")
    return _PACKAGES_CACHE["packages"]


def find_package(gb: int) -> dict | None:
    return next((package for package in load_packages() if package["gb"] == gb), None)


def packages_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for package in load_packages():
        builder.row(
            InlineKeyboardButton(
                text=_("traffic:button:package").format(
                    gb=package["gb"], price=package["rub"]
                ),
                callback_data=f"traffic:m:{package['gb']}",
            )
        )
    builder.row(
        InlineKeyboardButton(text=_("tariff:button:back"), callback_data="main_menu")
    )
    return builder.as_markup()


def methods_keyboard(gb: int, balance_kopeks: int = 0, tg_id: int = 0) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    package = find_package(gb)
    if package:
        builder.row(
            InlineKeyboardButton(
                text=_("traffic:button:pay_cardlink").format(price=package["rub"]),
                callback_data=f"traffic:p:{gb}:cardlink",
            )
        )
        builder.row(
            InlineKeyboardButton(
                text=_("traffic:button:pay_stars").format(price=package["xtr"]),
                callback_data=f"traffic:p:{gb}:stars",
            )
        )
        if balance_kopeks >= int(round(float(package["rub"]) * 100)):
            pay_data = SubscriptionData(
                state=NavSubscription.TRAFFIC,
                is_extend=True,
                user_id=tg_id,
                devices=0,
                duration=gb,
                price=float(package["rub"]),
            )
            builder.row(
                InlineKeyboardButton(
                    text=_("balance:button:pay_with_balance").format(
                        balance=f"{balance_kopeks / 100:g}"
                    ),
                    callback_data=f"balance:pay:{pay_data.pack()}",
                )
            )
    builder.row(
        InlineKeyboardButton(text=_("tariff:button:back"), callback_data="traffic:main")
    )
    return builder.as_markup()


def pay_link_keyboard(pay_url: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=_("subscription:button:pay"), url=pay_url))
    builder.row(
        InlineKeyboardButton(text=_("tariff:button:back"), callback_data="traffic:main")
    )
    return builder.as_markup()


@router.callback_query(F.data == "traffic:main")
async def callback_traffic_main(
    callback: CallbackQuery,
    user,
    services: ServicesContainer,
    state: FSMContext,
) -> None:
    logger.info(f"User {user.tg_id} opened traffic shop.")
    if not load_packages():
        await callback.message.edit_text(
            text=_("traffic:message:unavailable"),
            reply_markup=packages_keyboard(),
        )
        return
    await callback.message.edit_text(
        text=_("traffic:message:main"),
        reply_markup=packages_keyboard(),
    )


@router.callback_query(F.data.regexp(r"^traffic:m:\d+$"))
async def callback_traffic_method(
    callback: CallbackQuery,
    user,
    services: ServicesContainer,
    state: FSMContext,
) -> None:
    gb = int(callback.data.split(":")[2])
    package = find_package(gb)
    if not package:
        await callback.answer()
        return
    logger.info(f"User {user.tg_id} selected traffic package {gb} GB.")
    balance_kopeks = await services.balance.get_kopeks(user.tg_id)
    await callback.message.edit_text(
        text=_("traffic:message:choose_method").format(gb=gb),
        reply_markup=methods_keyboard(gb, balance_kopeks=balance_kopeks, tg_id=user.tg_id),
    )


@router.callback_query(F.data.regexp(r"^traffic:p:\d+:(cardlink|stars)$"))
async def callback_traffic_pay(
    callback: CallbackQuery,
    user,
    services: ServicesContainer,
    gateway_factory: GatewayFactory,
    state: FSMContext,
) -> None:
    _prefix, _p, gb_raw, method = callback.data.split(":")
    gb = int(gb_raw)
    package = find_package(gb)
    if not package:
        await callback.answer()
        return

    gateway_name = (
        NavSubscription.PAY_CARDLINK if method == "cardlink" else NavSubscription.PAY_TELEGRAM_STARS
    )
    gateway = gateway_factory.get_gateway(gateway_name)
    price = float(package["rub"] if method == "cardlink" else package["xtr"])

    data = SubscriptionData(
        state=NavSubscription.TRAFFIC,
        is_extend=True,
        user_id=user.tg_id,
        devices=0,
        duration=gb,
        price=price,
    )

    try:
        pay_url = await gateway.create_payment(data)
    except Exception as exception:
        logger.error(f"Traffic payment creation failed for {user.tg_id}: {exception}")
        await callback.message.edit_text(text=_("payment:popup:error"))
        return

    await callback.message.edit_text(
        text=_("traffic:message:pay").format(
            gb=gb, price=int(price), currency=gateway.currency.symbol
        ),
        reply_markup=pay_link_keyboard(pay_url),
    )
