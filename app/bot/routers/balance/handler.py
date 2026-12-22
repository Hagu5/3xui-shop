import logging
import uuid

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.i18n import gettext as _
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.models import ServicesContainer, SubscriptionData
from app.bot.payment_gateways import GatewayFactory
from app.bot.routers.traffic.handler import find_package
from app.bot.utils.constants import Currency, TransactionStatus
from app.bot.utils.navigation import NavSubscription
from app.db.models import Transaction

logger = logging.getLogger(__name__)
router = Router(name=__name__)

TOPUP_AMOUNTS_RUB = (100, 250, 500, 1000)

BALANCE_PAY_PREFIX = "balance:pay:"


def _rub_to_kopeks(amount_rub: float) -> int:
    return int(round(amount_rub * 100))


def _kopeks_to_rub(kopeks: int) -> str:
    return f"{kopeks / 100:g}"


def main_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text=_("balance:button:topup"),
            callback_data="balance:topup",
        ),
        InlineKeyboardButton(
            text=_("balance:button:history"),
            callback_data="balance:history",
        ),
    )
    builder.row(
        InlineKeyboardButton(text=_("tariff:button:back"), callback_data="main_menu")
    )
    return builder.as_markup()


def amounts_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for amount in TOPUP_AMOUNTS_RUB:
        builder.row(
            InlineKeyboardButton(
                text=_("balance:button:amount").format(amount=amount),
                callback_data=f"balance:amt:{_rub_to_kopeks(amount)}",
            )
        )
    builder.row(
        InlineKeyboardButton(text=_("tariff:button:back"), callback_data="balance:main")
    )
    return builder.as_markup()


def topup_methods_keyboard(kopeks: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    rub = _kopeks_to_rub(kopeks)
    builder.row(
        InlineKeyboardButton(
            text=_("balance:button:pay_cardlink").format(price=rub),
            callback_data=f"balance:m:{kopeks}:cardlink",
        )
    )
    builder.row(
        InlineKeyboardButton(
            text=_("balance:button:pay_stars").format(price=rub),
            callback_data=f"balance:m:{kopeks}:stars",
        )
    )
    builder.row(
        InlineKeyboardButton(text=_("tariff:button:back"), callback_data="balance:topup")
    )
    return builder.as_markup()


def pay_link_keyboard(pay_url: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text=_("subscription:button:pay"), url=pay_url))
    builder.row(
        InlineKeyboardButton(text=_("tariff:button:back"), callback_data="balance:main")
    )
    return builder.as_markup()


def back_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text=_("tariff:button:back"), callback_data="balance:main")
    )
    return builder.as_markup()


async def _product_price_rub(services: ServicesContainer, data: SubscriptionData) -> float | None:
    if data.state == NavSubscription.TRAFFIC:
        package = find_package(data.duration)
        return float(package["rub"]) if package else None
    plan = services.plan.get_plan(data.devices)
    if plan is None:
        return None
    return plan.get_price(currency=Currency.RUB, duration=data.duration)


@router.callback_query(F.data == "balance:main")
async def callback_balance_main(
    callback: CallbackQuery,
    user,
    services: ServicesContainer,
    state: FSMContext,
) -> None:
    logger.info(f"User {user.tg_id} opened balance page.")
    kopeks = await services.balance.get_kopeks(user.tg_id)
    await callback.message.edit_text(
        text=_("balance:message:main").format(balance=_kopeks_to_rub(kopeks)),
        reply_markup=main_keyboard(),
    )


@router.callback_query(F.data == "balance:topup")
async def callback_balance_topup(
    callback: CallbackQuery,
    user,
    services: ServicesContainer,
    state: FSMContext,
) -> None:
    await callback.message.edit_text(
        text=_("balance:message:choose_amount"),
        reply_markup=amounts_keyboard(),
    )


@router.callback_query(F.data.regexp(r"^balance:amt:\d+$"))
async def callback_balance_amount(
    callback: CallbackQuery,
    user,
    services: ServicesContainer,
    state: FSMContext,
) -> None:
    kopeks = int(callback.data.split(":")[2])
    await callback.message.edit_text(
        text=_("balance:message:choose_method").format(amount=_kopeks_to_rub(kopeks)),
        reply_markup=topup_methods_keyboard(kopeks),
    )


@router.callback_query(F.data.regexp(r"^balance:m:\d+:(cardlink|stars)$"))
async def callback_balance_topup_pay(
    callback: CallbackQuery,
    user,
    services: ServicesContainer,
    gateway_factory: GatewayFactory,
    state: FSMContext,
) -> None:
    _prefix, _m, kopeks_raw, method = callback.data.split(":")
    kopeks = int(kopeks_raw)

    gateway_name = (
        NavSubscription.PAY_CARDLINK if method == "cardlink" else NavSubscription.PAY_TELEGRAM_STARS
    )
    gateway = gateway_factory.get_gateway(gateway_name)

    data = SubscriptionData(
        state=NavSubscription.BALANCE,
        is_extend=True,
        user_id=user.tg_id,
        devices=0,
        duration=kopeks,
        price=float(kopeks) / 100,
    )

    try:
        pay_url = await gateway.create_payment(data)
    except Exception as exception:
        logger.error(f"Balance top-up payment creation failed for {user.tg_id}: {exception}")
        await callback.message.edit_text(text=_("payment:popup:error"))
        return

    await callback.message.edit_text(
        text=_("balance:message:pay").format(
            amount=_kopeks_to_rub(kopeks), currency=gateway.currency.symbol
        ),
        reply_markup=pay_link_keyboard(pay_url),
    )


@router.callback_query(F.data.startswith(BALANCE_PAY_PREFIX))
async def callback_balance_pay(
    callback: CallbackQuery,
    user,
    session: AsyncSession,
    services: ServicesContainer,
    gateway_factory: GatewayFactory,
    bot: Bot,
    state: FSMContext,
) -> None:
    data = SubscriptionData.unpack(callback.data[len(BALANCE_PAY_PREFIX):])
    price_rub = await _product_price_rub(services, data)
    if price_rub is None:
        await services.notification.show_popup(callback=callback, text=_("payment:popup:error"))
        return

    kopeks = _rub_to_kopeks(price_rub)
    if not await services.balance.deduct(user.tg_id, kopeks):
        await services.notification.show_popup(
            callback=callback, text=_("balance:popup:insufficient"), cache_time=60
        )
        return

    payment_id = f"balance:{uuid.uuid4().hex[:16]}"
    transaction = await Transaction.create(
        session=session,
        tg_id=user.tg_id,
        subscription=data.pack(),
        payment_id=payment_id,
        status=TransactionStatus.COMPLETED,
    )
    if not transaction:
        await services.balance.add(user.tg_id, kopeks)
        await services.notification.show_popup(callback=callback, text=_("payment:popup:error"))
        return

    gateways = gateway_factory.get_gateways()
    gateway = next((g for g in gateways if g.currency == Currency.RUB), gateways[0])

    try:
        await gateway.handle_payment_succeeded(payment_id=payment_id)
    except Exception as exception:
        logger.error(f"Balance payment fulfillment failed for {payment_id}: {exception}")
        await services.balance.add(user.tg_id, kopeks)
        await Transaction.update(
            session=session, payment_id=payment_id, status=TransactionStatus.CANCELED
        )
        await services.notification.show_popup(callback=callback, text=_("payment:popup:error"))


@router.callback_query(F.data == "balance:history")
async def callback_balance_history(
    callback: CallbackQuery,
    user,
    session: AsyncSession,
    services: ServicesContainer,
    state: FSMContext,
) -> None:
    transactions = await Transaction.get_by_user(session=session, tg_id=user.tg_id)
    transactions = sorted(transactions, key=lambda t: t.created_at, reverse=True)[:10]

    if not transactions:
        await callback.message.edit_text(
            text=_("balance:message:history_empty"),
            reply_markup=back_keyboard(),
        )
        return

    lines = []
    for transaction in transactions:
        try:
            data = SubscriptionData.unpack(transaction.subscription)
            if data.state == NavSubscription.BALANCE:
                product = _("balance:history:topup").format(amount=_kopeks_to_rub(data.duration))
            elif data.state == NavSubscription.TRAFFIC:
                product = _("balance:history:traffic").format(gb=data.duration)
            else:
                product = _("balance:history:subscription").format(duration=data.duration)
            price = f"{data.price:g}"
        except Exception:
            product = transaction.payment_id
            price = "—"
        status_icon = (
            "✅"
            if transaction.status == TransactionStatus.COMPLETED
            else "❌" if transaction.status == TransactionStatus.CANCELED else "⏳"
        )
        lines.append(
            f"{status_icon} {transaction.created_at:%d.%m.%Y %H:%M} — {product} — {price} ₽"
        )

    await callback.message.edit_text(
        text=_("balance:message:history").format(history="\n".join(lines)),
        reply_markup=back_keyboard(),
    )
