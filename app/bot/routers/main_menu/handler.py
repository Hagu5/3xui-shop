import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import CallbackQuery, Message
from aiogram.utils.i18n import gettext as _
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.filters import IsAdmin
from app.bot.models import ServicesContainer
from app.bot.utils.constants import MAIN_MESSAGE_ID_KEY, PREVIOUS_CALLBACK_KEY
from app.bot.utils.navigation import NavMain
from app.config import Config
from app.db.models import Invite, Referral, User

from .keyboard import main_menu_keyboard

logger = logging.getLogger(__name__)
router = Router(name=__name__)


async def prepare_main_menu_text(user: User, services: ServicesContainer) -> str:
    client_data = None
    if user.server_id:
        client_data = await services.vpn.get_client_data(user)

    if not client_data:
        return _("main_menu:message:cabinet_no_subscription").format(name=user.first_name)

    connection = await services.vpn.server_pool_service.get_connection(user)
    server_name = connection.server.name if connection else "-"

    total = getattr(client_data, "raw_traffic_total", 0)
    used = getattr(client_data, "raw_traffic_used", 0)
    if total and total > 0:
        percent = used / total * 100
        zone = "🟩" if percent < 70 else "🟨" if percent < 90 else "🟥"
    else:
        zone = "🟦"

    return _("main_menu:message:cabinet").format(
        name=user.first_name,
        expiry=client_data.expiry_time,
        traffic_used=client_data.traffic_used,
        traffic_total=client_data.traffic_total,
        devices_online=client_data.devices_online,
        max_devices=client_data.max_devices,
        server=server_name,
        activity=client_data.last_online_human,
        zone=zone,
    )


async def process_invite_attribution(session: AsyncSession, user: User, invite_hash: str) -> bool:
    logger.info(f"Checking invite {invite_hash} for user {user.tg_id}")
    try:
        invite = await Invite.get_by_hash(session=session, hash_code=invite_hash)
        if not invite or not invite.is_active:
            logger.info(f"Invalid or inactive invite hash: {invite_hash}")
            return False

        user.source_invite_name = invite.name
        await session.commit()

        await Invite.increment_clicks(session=session, invite_id=invite.id)

        logger.info(f"User {user.tg_id} attributed to invite {invite.name}")
        return True
    except Exception as exception:
        logger.critical(f"Invite attribution error for user {user.tg_id}: {exception}")
        return False


async def process_creating_referral(session: AsyncSession, user: User, referrer_id: int) -> bool:
    logger.info(f"Assigning user {user.tg_id} as a referred to a referrer user {referrer_id}")
    try:
        referrer = await User.get(session=session, tg_id=referrer_id)
        if not referrer or referrer.tg_id == user.tg_id:
            logger.info(
                f"Failed to assign user {user.tg_id} as a referred to a referrer user {referrer_id}."
                f"Invalid string received."
            )
            return False

        await Referral.create(
            session=session, referrer_tg_id=referrer.tg_id, referred_tg_id=user.tg_id
        )
        logger.info(
            f"User {user.tg_id} assigned as referred to a referrer with tg id {referrer.tg_id}"
        )
        return True
    except Exception as exception:
        logger.critical(
            f"Referral creation error for {user.tg_id} (arg: {referrer_id}): {exception}"
        )
        return False


@router.message(Command(NavMain.START))
async def command_main_menu(
    message: Message,
    user: User,
    state: FSMContext,
    services: ServicesContainer,
    config: Config,
    session: AsyncSession,
    command: CommandObject,
    is_new_user: bool,
) -> None:
    logger.info(f"User {user.tg_id} opened main menu page.")
    previous_message_id = await state.get_value(MAIN_MESSAGE_ID_KEY)

    if previous_message_id:
        try:
            await message.bot.delete_message(chat_id=user.tg_id, message_id=previous_message_id)
            logger.debug(f"Main message for user {user.tg_id} deleted.")
        except Exception as exception:
            logger.error(f"Failed to delete main message for user {user.tg_id}: {exception}")
        finally:
            await state.clear()

    if command.args and is_new_user:
        if command.args.isdigit():
            await process_creating_referral(
                session=session, user=user, referrer_id=int(command.args)
            )
        else:
            await process_invite_attribution(session=session, user=user, invite_hash=command.args)

    is_admin = await IsAdmin()(user_id=user.tg_id)
    main_menu = await message.answer(
        text=await prepare_main_menu_text(user=user, services=services),
        reply_markup=main_menu_keyboard(
            is_admin,
            is_referral_available=config.shop.REFERRER_REWARD_ENABLED,
            is_trial_available=await services.subscription.is_trial_available(user),
            is_referred_trial_available=await services.referral.is_referred_trial_available(user),
            cabinet_url=config.bot.CABINET_URL,
        ),
    )
    await state.update_data({MAIN_MESSAGE_ID_KEY: main_menu.message_id})
    await state.update_data({PREVIOUS_CALLBACK_KEY: NavMain.MAIN_MENU})


@router.callback_query(F.data == NavMain.MAIN_MENU)
async def callback_main_menu(
    callback: CallbackQuery,
    user: User,
    services: ServicesContainer,
    state: FSMContext,
    config: Config,
) -> None:
    logger.info(f"User {user.tg_id} returned to main menu page.")
    await state.clear()
    await state.update_data({MAIN_MESSAGE_ID_KEY: callback.message.message_id})
    await state.update_data({PREVIOUS_CALLBACK_KEY: NavMain.MAIN_MENU})
    is_admin = await IsAdmin()(user_id=user.tg_id)
    await callback.message.edit_text(
        text=await prepare_main_menu_text(user=user, services=services),
        reply_markup=main_menu_keyboard(
            is_admin,
            is_referral_available=config.shop.REFERRER_REWARD_ENABLED,
            is_trial_available=await services.subscription.is_trial_available(user),
            is_referred_trial_available=await services.referral.is_referred_trial_available(user),
            cabinet_url=config.bot.CABINET_URL,
        ),
    )


async def redirect_to_main_menu(
    bot: Bot,
    user: User,
    services: ServicesContainer,
    config: Config,
    storage: RedisStorage | None = None,
    state: FSMContext | None = None,
) -> None:
    logger.info(f"User {user.tg_id} redirected to main menu page.")

    if not state:
        state: FSMContext = FSMContext(
            storage=storage,
            key=StorageKey(bot_id=bot.id, chat_id=user.tg_id, user_id=user.tg_id),
        )

    # The main menu is the root of the navigation tree: reset the back-chain so
    # pages opened from here (e.g. download) return straight to the main menu.
    await state.update_data({PREVIOUS_CALLBACK_KEY: NavMain.MAIN_MENU})

    main_message_id = await state.get_value(MAIN_MESSAGE_ID_KEY)
    is_admin = await IsAdmin()(user_id=user.tg_id)

    try:
        await bot.edit_message_text(
            text=await prepare_main_menu_text(user=user, services=services),
            chat_id=user.tg_id,
            message_id=main_message_id,
            reply_markup=main_menu_keyboard(
                is_admin,
                is_referral_available=config.shop.REFERRER_REWARD_ENABLED,
                is_trial_available=await services.subscription.is_trial_available(user),
                is_referred_trial_available=await services.referral.is_referred_trial_available(
                    user
                ),
                cabinet_url=config.bot.CABINET_URL,
            ),
        )
    except Exception as exception:
        logger.error(f"Error redirecting to main menu page: {exception}")
