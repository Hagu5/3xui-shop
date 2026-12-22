from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.bot.services import VPNService

import logging
from decimal import Decimal

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.services.balance import BalanceService
from app.bot.utils.constants import ReferrerRewardLevel, ReferrerRewardType
from app.bot.utils.formatting import to_decimal
from app.bot.models import SubscriptionData
from app.bot.utils.navigation import NavSubscription
from app.bot.utils.constants import TransactionStatus
from app.config import Config
from app.db.models import Referral, ReferrerReward, Transaction, User

logger = logging.getLogger(__name__)


class ReferralService:
    def __init__(
        self,
        config: Config,
        session_factory: async_sessionmaker,
        vpn_service: VPNService,
    ) -> None:
        self.config = config
        self.session_factory = session_factory
        self.vpn_service = vpn_service
        self.balance = BalanceService(session_factory=session_factory)
        logger.info("Referral Service initialized")

    async def grant_first_topup_bonus(
        self, referred_tg_id: int, payment_amount: float, payment_id: str
    ) -> bool:
        """One-time bonus to the inviter when the referred user tops up
        for the first time (Bedolaga REFERRAL_INVITER_BONUS)."""
        bonus = self.config.shop.REFERRAL_FIRST_TOPUP_BONUS
        minimum = self.config.shop.REFERRAL_MIN_FIRST_TOPUP
        if bonus <= 0 or payment_amount < minimum:
            return False

        async with self.session_factory() as session:
            referral = await Referral.get_referral_with_users(session, referred_tg_id)
            if not referral:
                return False
            referrer_tg_id = referral.referrer_tg_id

            already_granted = await ReferrerReward.get_rewards_by_suffix(
                session=session, tg_id=referrer_tg_id, suffix=":inviter_first_topup"
            )
            if already_granted:
                return False

            reward = await ReferrerReward.create_referrer_reward(
                session=session,
                user_tg_id=referrer_tg_id,
                reward_type=ReferrerRewardType.MONEY,
                amount=Decimal(bonus),
                payment_id=f"{payment_id}:inviter_first_topup",
                reward_level=ReferrerRewardLevel.FIRST_LEVEL,
            )
            if reward:
                logger.info(
                    f"First top-up bonus {bonus} granted to {referrer_tg_id} "
                    f"for referral {referred_tg_id}."
                )
                return True
        return False

    async def grant_referred_first_topup_bonus(
        self, referred_tg_id: int, payment_amount: float, payment_id: str
    ) -> int:
        """One-time balance bonus to the referred user on their first
        qualifying top-up (Bedolaga REFERRAL_REFERRED_BONUS). Returns kopeks."""
        bonus = self.config.shop.REFERRAL_REFERRED_BONUS
        minimum = self.config.shop.REFERRAL_MIN_FIRST_TOPUP
        if bonus <= 0 or payment_amount < minimum:
            return 0

        async with self.session_factory() as session:
            referral = await Referral.get_referral(session, referred_tg_id)
            if not referral:
                return 0

            already_granted = await Transaction.get_by_suffix(
                session=session, tg_id=referred_tg_id, suffix=":referred_first_topup"
            )
            if already_granted:
                return 0

            bonus_kopeks = int(Decimal(bonus) * 100)
            record = SubscriptionData(
                state=NavSubscription.BALANCE,
                is_extend=True,
                user_id=referred_tg_id,
                devices=0,
                duration=bonus_kopeks,
                price=float(bonus),
            )
            await Transaction.create(
                session=session,
                tg_id=referred_tg_id,
                subscription=record.pack(),
                payment_id=f"{payment_id}:referred_first_topup",
                status=TransactionStatus.COMPLETED,
            )

        await self.balance.add(referred_tg_id, bonus_kopeks)
        logger.info(f"Referred first top-up bonus {bonus} granted to {referred_tg_id}.")
        return bonus_kopeks

    async def get_pending_money_sum(self, tg_id: int) -> Decimal:
        async with self.session_factory() as session:
            rewards = await ReferrerReward.get_pending_rewards(session, user_tg_id=tg_id)
        return sum(
            (reward.amount for reward in rewards if reward.reward_type == ReferrerRewardType.MONEY),
            Decimal(0),
        )

    async def request_withdrawal(self, user: User) -> tuple[bool, str]:
        from app.db.models import WithdrawalRequest

        minimum = Decimal(self.config.shop.REFERRAL_WITHDRAWAL_MIN)
        balance_kopeks = await self.balance.get_kopeks(user.tg_id)
        if Decimal(balance_kopeks) / 100 < minimum:
            return False, f"below_minimum:{minimum}"
        async with self.session_factory() as session:
            if await WithdrawalRequest.has_pending(session, user_tg_id=user.tg_id):
                return False, "already_pending"
        if not await self.balance.deduct(user.tg_id, balance_kopeks):
            return False, "insufficient"
        async with self.session_factory() as session:
            request = await WithdrawalRequest.create(
                session=session,
                user_tg_id=user.tg_id,
                amount=Decimal(balance_kopeks) / 100,
            )
        return True, f"created:{request.id}:{Decimal(balance_kopeks) / 100}"

    async def approve_withdrawal(self, request_id: int, admin_tg_id: int) -> tuple[bool, str]:
        from app.db.models import WithdrawalRequest

        async with self.session_factory() as session:
            request = await WithdrawalRequest.get_by_id(session=session, request_id=request_id)
            if not request or request.status != "pending":
                return False, "not_found"
            await WithdrawalRequest.mark_as_paid(session=session, request_id=request_id)
            logger.info(
                f"Withdrawal request {request_id} for {request.user_tg_id} "
                f"approved by admin {admin_tg_id}. Balance was deducted at request time."
            )
            return True, f"paid:{request.user_tg_id}:{request.amount}"

    async def is_referred_trial_available(self, user: User) -> bool:
        is_first_check_ok = (
            self.config.shop.REFERRED_TRIAL_ENABLED
            and not user.server_id
            and not user.is_trial_used
        )
        if not is_first_check_ok:
            return False

        async with self.session_factory() as session:
            referral = await Referral.get_referral(session, user.tg_id)

        return bool(referral and not referral.referred_rewarded_at)

    async def reward_referred_user(self, user: User, days_count: int) -> bool:
        if not await self.is_referred_trial_available(user=user):
            logger.warning(
                f"Aborting. Tried to give referred-trial to the user {user.tg_id}, when it is unavailable."
            )
            return False

        async with self.session_factory() as session:
            referral = await Referral.get_referral_with_users(
                session=session, referred_tg_id=user.tg_id
            )

            rewarded = await Referral.set_rewarded(
                session=session, referral=referral, referred_bonus_days=days_count
            )
            if not rewarded:
                logger.warning(
                    f"Aborting. Tried to duplicate referred-trial period to a user {user.tg_id}"
                )
                return False

            logger.info(
                f"Started giving reward to referred user {referral.referred_tg_id}. Referral ID: {referral.id}"
            )
            referred_success = await self.vpn_service.process_bonus_days(
                referral.referred,
                duration=self.config.shop.REFERRED_TRIAL_PERIOD,
                devices=self.config.shop.BONUS_DEVICES_COUNT,
            )

            if referred_success:
                logger.info(
                    f"Referred-trial has been successfully processed for referral ID {referral.id}"
                )
                return True

            logger.warning(
                f"Failed while giving referred-trial {referral.id}. Rolling back Referral.referred_rewarded_at."
            )
            await Referral.rollback_rewarded(
                session=session,
                referral=referral,
            )

            return False

    async def add_referrers_rewards_on_payment(
        self, referred_tg_id: int, payment_amount: float, payment_id: str
    ) -> bool:
        if not self.config.shop.REFERRER_REWARD_ENABLED:
            logger.warning(
                f"Aborting. Tried to assign referrers payment reward for user {referred_tg_id}, when it is disabled."
            )
            return False

        async with self.session_factory() as session:
            referral = await Referral.get_referral_with_users(session, referred_tg_id)
            if not referral:
                logger.warning(f"No referral found for user {referred_tg_id} on payment event.")
                return False
            referrer_tg_id = referral.referrer_tg_id

            mode = self.config.shop.REFERRER_REWARD_TYPE

            if mode == ReferrerRewardType.DAYS.value:
                first_level_reward_amount = self.config.shop.REFERRER_LEVEL_ONE_PERIOD
                second_level_reward_amount = self.config.shop.REFERRER_LEVEL_TWO_PERIOD
            elif mode == ReferrerRewardType.MONEY.value:
                # TODO: add currency check before usage
                payment_amount = to_decimal(payment_amount)
                first_level_rate = Decimal(self.config.shop.REFERRER_LEVEL_ONE_RATE) / Decimal(100)
                second_level_rate = Decimal(self.config.shop.REFERRER_LEVEL_TWO_RATE) / Decimal(100)

                first_level_reward_amount = to_decimal(payment_amount * first_level_rate)
                second_level_reward_amount = to_decimal(payment_amount * second_level_rate)

            rewards_created = []

            if referrer_tg_id and first_level_reward_amount > 0:
                reward = await ReferrerReward.create_referrer_reward(
                    session=session,
                    user_tg_id=referrer_tg_id,
                    reward_type=ReferrerRewardType.from_str(mode),
                    amount=first_level_reward_amount,
                    reward_level=ReferrerRewardLevel.FIRST_LEVEL,
                    payment_id=payment_id,
                )
                rewards_created.append(reward)

            second_level_referral = await Referral.get_referral(session, referrer_tg_id)
            if (
                second_level_reward_amount > 0
                and second_level_referral
                and second_level_referral.referrer_tg_id
            ):
                reward = await ReferrerReward.create_referrer_reward(
                    session=session,
                    user_tg_id=second_level_referral.referrer_tg_id,
                    reward_type=ReferrerRewardType.from_str(mode),
                    amount=second_level_reward_amount,
                    reward_level=ReferrerRewardLevel.SECOND_LEVEL,
                    payment_id=payment_id,
                )
                rewards_created.append(reward)

            # for reward in rewards_created:  # todo: celery tasks might be added at async queue here in the future
            #     if reward:
            #         await create_some_celery_task(reward.id)

            return bool(rewards_created)

    async def process_referrer_rewards_after_payment(self, reward: ReferrerReward) -> bool:
        if reward.rewarded_at:
            logger.info(
                f"ReferrerReward {reward.id} (tg_id: {reward.user_tg_id}) was already given earlier."
            )
            return False

        async with self.session_factory() as session:
            if reward.reward_type == ReferrerRewardType.DAYS:
                days = int(reward.amount)
                user = await User.get(session=session, tg_id=reward.user_tg_id)
                if not user:
                    return False

                success = await self.vpn_service.process_bonus_days(
                    user=user, duration=days, devices=self.config.shop.BONUS_DEVICES_COUNT
                )
                if not success:
                    logger.error(
                        f"Failed to give {days} days reward to a referrer user {reward.user_tg_id}"
                    )
                    return False

                logger.info(f"Gave {days} days to a referrer user {reward.user_tg_id}")

            elif reward.reward_type == ReferrerRewardType.MONEY:
                kopeks = int(to_decimal(reward.amount) * 100)
                await self.balance.add(reward.user_tg_id, kopeks)
                logger.info(
                    f"Credited {reward.amount} RUB to balance of {reward.user_tg_id} "
                    f"as referrer reward {reward.id}."
                )

            else:
                logger.warning(
                    f"Failed to give referrer reward. Unknown reward type: {reward.reward_type}"
                )
                return False

            await ReferrerReward.mark_reward_as_given(session=session, reward=reward)

            logger.info(
                f"ReferrerReward {reward.id} (tg_id: {reward.user_tg_id}) successfully rewarded."
            )
            return True
