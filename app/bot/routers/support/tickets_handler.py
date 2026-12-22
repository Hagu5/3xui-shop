import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.i18n import gettext as _
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.filters import IsAdmin
from app.bot.models import ServicesContainer
from app.bot.routers.misc.keyboard import back_to_main_menu_button
from app.config import Config
from app.db.models import Ticket, TicketMessage, User

logger = logging.getLogger(__name__)
router = Router(name=__name__)


class TicketState(StatesGroup):
    composing = State()
    replying = State()
    admin_replying = State()


STATUS_ICONS = {"open": "🟡", "answered": "🔵", "closed": "⚪️"}
STATUS_LABELS = {"open": "open", "answered": "answered", "closed": "closed"}


def tickets_keyboard(tickets: list[Ticket]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for ticket in tickets:
        subject = ticket.subject or f"#{ticket.id}"
        builder.row(
            InlineKeyboardButton(
                text=f"{STATUS_ICONS.get(ticket.status, '•')} #{ticket.id} · {subject}",
                callback_data=f"tickets:view:{ticket.id}",
            )
        )
    builder.row(
        InlineKeyboardButton(text=_("tickets:button:new"), callback_data="tickets:new")
    )
    builder.row(back_to_main_menu_button())
    return builder.as_markup()


def view_keyboard(ticket: Ticket, is_admin: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if ticket.status != "closed":
        if is_admin:
            builder.row(
                InlineKeyboardButton(
                    text=_("tickets:button:reply"),
                    callback_data=f"tickets:areply:{ticket.id}",
                ),
                InlineKeyboardButton(
                    text=_("tickets:button:close"),
                    callback_data=f"tickets:close:{ticket.id}",
                ),
            )
        else:
            builder.row(
                InlineKeyboardButton(
                    text=_("tickets:button:reply"),
                    callback_data=f"tickets:ureply:{ticket.id}",
                )
            )
    builder.row(back_to_main_menu_button())
    return builder.as_markup()


def admin_notification_keyboard(ticket_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text=_("tickets:button:reply"),
            callback_data=f"tickets:areply:{ticket_id}",
        ),
        InlineKeyboardButton(
            text=_("tickets:button:close"),
            callback_data=f"tickets:close:{ticket_id}",
        ),
    )
    return builder.as_markup()


def user_reply_keyboard(ticket_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text=_("tickets:button:reply"),
            callback_data=f"tickets:ureply:{ticket_id}",
        )
    )
    return builder.as_markup()


async def render_thread_text(
    session: AsyncSession, ticket: Ticket, user: User
) -> str:
    messages = await TicketMessage.get_by_ticket(session=session, ticket_id=ticket.id)
    lines = [_("tickets:message:thread_header").format(ticket_id=ticket.id)]
    for message in messages[-20:]:
        who = _("tickets:label:user") if message.sender == "user" else _("tickets:label:admin")
        text = message.text if len(message.text) <= 300 else message.text[:300] + "…"
        lines.append(f"\n<b>{who}:</b>\n{text}")
    return "\n".join(lines)


@router.callback_query(F.data == "tickets:main")
async def callback_tickets_main(
    callback: CallbackQuery,
    user: User,
    session: AsyncSession,
    config: Config,
) -> None:
    logger.info(f"User {user.tg_id} opened tickets page.")
    tickets = await Ticket.get_by_user(session=session, tg_id=user.tg_id)
    await callback.message.edit_text(
        text=_("tickets:message:main"),
        reply_markup=tickets_keyboard(tickets),
    )


@router.callback_query(F.data == "tickets:new")
async def callback_tickets_new(
    callback: CallbackQuery,
    user: User,
    state: FSMContext,
) -> None:
    await state.set_state(TicketState.composing)
    await callback.message.edit_text(
        text=_("tickets:message:compose"),
        reply_markup=None,
    )


@router.message(TicketState.composing, F.text)
async def message_ticket_composed(
    message: Message,
    user: User,
    session: AsyncSession,
    services: ServicesContainer,
    state: FSMContext,
) -> None:
    text = message.text.strip()
    if len(text) < 3:
        await message.answer(text=_("tickets:message:too_short"))
        return

    ticket = await Ticket.create(session=session, tg_id=user.tg_id, subject=text)
    await TicketMessage.create(session=session, ticket_id=ticket.id, sender="user", text=text)

    username = f"@{user.username}" if user.username else "—"
    await services.notification.notify_admins(
        text=_("tickets:event:new_ticket").format(
            ticket_id=ticket.id,
            user_id=user.tg_id,
            username=username,
            text=text[:500],
        ),
        reply_markup=admin_notification_keyboard(ticket.id),
    )
    await state.set_state(None)
    builder = InlineKeyboardBuilder()
    builder.row(back_to_main_menu_button())
    await message.answer(
        text=_("tickets:message:created").format(ticket_id=ticket.id),
        reply_markup=builder.as_markup(),
    )


@router.callback_query(F.data.regexp(r"^tickets:view:(\d+)$"))
async def callback_ticket_view(
    callback: CallbackQuery,
    user: User,
    session: AsyncSession,
) -> None:
    ticket_id = int(callback.data.split(":")[2])
    ticket = await Ticket.get_by_id(session=session, ticket_id=ticket_id)
    if not ticket or (ticket.tg_id != user.tg_id and not await IsAdmin()(user_id=user.tg_id)):
        await callback.answer()
        return
    is_admin = ticket.tg_id != user.tg_id
    await callback.message.edit_text(
        text=await render_thread_text(session=session, ticket=ticket, user=user),
        reply_markup=view_keyboard(ticket, is_admin=is_admin),
    )


@router.callback_query(F.data.regexp(r"^tickets:areply:(\d+)$"), IsAdmin())
async def callback_ticket_admin_reply(
    callback: CallbackQuery,
    user: User,
    session: AsyncSession,
    state: FSMContext,
) -> None:
    ticket_id = int(callback.data.split(":")[2])
    ticket = await Ticket.get_by_id(session=session, ticket_id=ticket_id)
    if not ticket:
        await callback.answer()
        return
    await state.set_state(TicketState.admin_replying)
    await state.update_data(ticket_id=ticket_id)
    await callback.message.answer(text=_("tickets:message:admin_reply_prompt").format(
        ticket_id=ticket_id
    ))


@router.callback_query(F.data.regexp(r"^tickets:ureply:(\d+)$"))
async def callback_ticket_user_reply(
    callback: CallbackQuery,
    user: User,
    session: AsyncSession,
    state: FSMContext,
) -> None:
    ticket_id = int(callback.data.split(":")[2])
    ticket = await Ticket.get_by_id(session=session, ticket_id=ticket_id)
    if not ticket or ticket.tg_id != user.tg_id or ticket.status == "closed":
        await callback.answer()
        return
    await state.set_state(TicketState.replying)
    await state.update_data(ticket_id=ticket_id)
    await callback.message.answer(text=_("tickets:message:reply_prompt").format(
        ticket_id=ticket_id
    ))


@router.message(TicketState.admin_replying, F.text)
async def message_ticket_admin_replied(
    message: Message,
    user: User,
    session: AsyncSession,
    services: ServicesContainer,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    ticket_id = int(data.get("ticket_id", 0))
    ticket = await Ticket.get_by_id(session=session, ticket_id=ticket_id) if ticket_id else None
    if not ticket or ticket.status == "closed":
        await state.set_state(None)
        await message.answer(text=_("tickets:message:closed"))
        return

    text = message.text.strip()
    await TicketMessage.create(session=session, ticket_id=ticket.id, sender="admin", text=text)
    await Ticket.set_status(session=session, ticket_id=ticket.id, status="answered")

    await services.notification.notify_by_id(
        chat_id=ticket.tg_id,
        text=_("tickets:message:admin_answer").format(text=text[:800]),
        reply_markup=user_reply_keyboard(ticket.id),
    )
    await services.notification.notify_admins(
        text=_("tickets:event:admin_replied").format(ticket_id=ticket.id, admin_id=user.tg_id)
    )
    await state.set_state(None)
    await message.answer(text=_("tickets:message:reply_sent").format(ticket_id=ticket.id))


@router.message(TicketState.replying, F.text)
async def message_ticket_user_replied(
    message: Message,
    user: User,
    session: AsyncSession,
    services: ServicesContainer,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    ticket_id = int(data.get("ticket_id", 0))
    ticket = await Ticket.get_by_id(session=session, ticket_id=ticket_id) if ticket_id else None
    if not ticket or ticket.tg_id != user.tg_id or ticket.status == "closed":
        await state.set_state(None)
        await message.answer(text=_("tickets:message:closed"))
        return

    text = message.text.strip()
    await TicketMessage.create(session=session, ticket_id=ticket.id, sender="user", text=text)
    await Ticket.set_status(session=session, ticket_id=ticket.id, status="open")

    username = f"@{user.username}" if user.username else "—"
    await services.notification.notify_admins(
        text=_("tickets:event:user_replied").format(
            ticket_id=ticket.id,
            user_id=user.tg_id,
            username=username,
            text=text[:500],
        ),
        reply_markup=admin_notification_keyboard(ticket.id),
    )
    await state.set_state(None)
    await message.answer(text=_("tickets:message:reply_sent").format(ticket_id=ticket.id))


@router.callback_query(F.data.regexp(r"^tickets:close:(\d+)$"), IsAdmin())
async def callback_ticket_close(
    callback: CallbackQuery,
    user: User,
    session: AsyncSession,
    services: ServicesContainer,
) -> None:
    ticket_id = int(callback.data.split(":")[2])
    ticket = await Ticket.get_by_id(session=session, ticket_id=ticket_id)
    if not ticket:
        await callback.answer()
        return
    await Ticket.set_status(session=session, ticket_id=ticket.id, status="closed")
    await services.notification.notify_by_id(
        chat_id=ticket.tg_id,
        text=_("tickets:message:ticket_closed").format(ticket_id=ticket.id),
    )
    await callback.message.edit_text(
        text=callback.message.text + "\n\n" + _("tickets:message:closed_mark")
    )
