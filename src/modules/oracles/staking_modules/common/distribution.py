import logging
import math
from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict, dataclass, field

from eth_typing import HexStr

from src.constants import EFFECTIVE_BALANCE_INCREMENT, MAX_EFFECTIVE_BALANCE_ELECTRA, MIN_ACTIVATION_BALANCE
from src.modules.oracles.staking_modules.common.helpers.last_report import LastReport
from src.modules.oracles.staking_modules.common.log import FramePerfLog, Logs, OperatorFrameSummary
from src.modules.oracles.staking_modules.common.state import Frame, State, ValidatorDuties
from src.modules.oracles.staking_modules.common.types import (
    ParticipationShares,
    RewardsShares,
    StrikesList,
    StrikesValidator,
)
from src.providers.execution.contracts.cs_parameters_registry import (
    PerformanceCoefficients,
)
from src.providers.execution.exceptions import InconsistentData
from src.providers.keys.client import KAPIInconsistentData
from src.types import (
    BlockStamp,
    EpochNumber,
    Gwei,
    NodeOperatorId,
    ReferenceBlockStamp,
    StakingModuleAddress,
    ValidatorIndex,
)
from src.utils.blockstamp import build_blockstamp, get_reference_blockstamp
from src.utils.slot import get_prev_non_missed_slot
from src.utils.web3converter import Web3Converter
from src.web3py.extensions.lido_validators import LidoValidator
from src.web3py.types import Web3StakingModule


logger = logging.getLogger(__name__)


@dataclass
class ValidatorDutiesOutcome:
    participation_share: ParticipationShares
    rebate_share: ParticipationShares
    strikes: int


@dataclass
class DistributionResult:
    total_rewards: RewardsShares = 0
    total_rebate: RewardsShares = 0
    total_rewards_map: dict[NodeOperatorId, RewardsShares] = field(default_factory=lambda: defaultdict(int))
    strikes: dict[StrikesValidator, StrikesList] = field(default_factory=lambda: defaultdict(StrikesList))
    logs: Logs = field(default_factory=Logs)


class Distribution:
    w3: Web3StakingModule
    converter: Web3Converter
    state: State

    def __init__(self, w3: Web3StakingModule, converter: Web3Converter, state: State):
        self.w3 = w3
        self.converter = converter
        self.state = state

    def calculate(self, blockstamp: ReferenceBlockStamp, last_report: LastReport) -> DistributionResult:
        """Computes distribution of fee shares at the given timestamp"""
        result = DistributionResult()
        result.strikes.update(last_report.strikes.items())

        distributed_so_far = 0
        for frame in self.state.frames:
            from_epoch, to_epoch = frame
            logger.info({"msg": f"Calculating distribution for frame [{from_epoch};{to_epoch}]"})

            frame_blockstamp = self._get_frame_blockstamp(blockstamp, to_epoch)

            total_rewards_to_distribute = self.w3.staking_module.fee_distributor.shares_to_distribute(
                frame_blockstamp.block_hash
            )
            rewards_to_distribute_in_frame = total_rewards_to_distribute - distributed_so_far

            frame_log = FramePerfLog(frame_blockstamp, frame)
            (rewards_map_in_frame, distributed_rewards_in_frame, rebate_to_protocol_in_frame, strikes_in_frame) = (
                self._calculate_distribution_in_frame(
                    frame, frame_blockstamp, rewards_to_distribute_in_frame, frame_log
                )
            )
            if not distributed_rewards_in_frame:
                logger.info({"msg": f"No rewards distributed in frame [{from_epoch};{to_epoch}]"})

            result.strikes = self._process_strikes(result.strikes, strikes_in_frame, frame_blockstamp)
            if not strikes_in_frame:
                logger.info({"msg": f"No strikes in frame [{from_epoch};{to_epoch}]"})

            result.total_rewards += distributed_rewards_in_frame
            result.total_rebate += rebate_to_protocol_in_frame

            self.validate_distribution(result.total_rewards, result.total_rebate, total_rewards_to_distribute)
            distributed_so_far = result.total_rewards + result.total_rebate

            for no_id, rewards in rewards_map_in_frame.items():
                result.total_rewards_map[no_id] += rewards

            result.logs.frames.append(frame_log)

        if result.total_rewards != sum(result.total_rewards_map.values()):
            raise InconsistentData(
                f"Invalid distribution: {sum(result.total_rewards_map.values())=} != {result.total_rewards=}"
            )

        for no_id, last_report_rewards in last_report.rewards:
            result.total_rewards_map[no_id] += last_report_rewards

        return result

    def _get_frame_blockstamp(self, blockstamp: ReferenceBlockStamp, to_epoch: EpochNumber) -> ReferenceBlockStamp:
        if to_epoch != blockstamp.ref_epoch:
            return self._get_ref_blockstamp_for_frame(blockstamp, to_epoch)
        return blockstamp

    def _get_ref_blockstamp_for_frame(
        self, blockstamp: ReferenceBlockStamp, frame_ref_epoch: EpochNumber
    ) -> ReferenceBlockStamp:
        return get_reference_blockstamp(
            cc=self.w3.cc,
            ref_slot=self.converter.get_epoch_last_slot(frame_ref_epoch),
            slots_per_epoch=self.converter.chain_config.slots_per_epoch,
            last_finalized_slot_number=blockstamp.slot_number,
            el=self.w3.eth,
        )

    def _get_frame_state_blockstamp(self, blockstamp: ReferenceBlockStamp) -> BlockStamp:
        # Since Gloas the reference blockstamp is ref_slot's child, whose state already belongs to the next frame,
        # so validators must be read from the last block at or before ref_slot.
        if not self.w3.cc.is_gloas_slot(blockstamp.ref_slot):
            return blockstamp
        block = get_prev_non_missed_slot(self.w3.cc, blockstamp.ref_slot, blockstamp.slot_number)
        return build_blockstamp(block, self.converter.chain_config.slots_per_epoch, self.w3.eth)

    def _get_module_validators(self, blockstamp: ReferenceBlockStamp) -> dict[NodeOperatorId, list[LidoValidator]]:
        module_address = StakingModuleAddress(self.w3.staking_module.module.address)
        kapi = self.w3.kac.get_used_module_operators_keys(module_address, blockstamp)

        no_validators: dict[NodeOperatorId, list[LidoValidator]] = {}

        # Make sure even empty NO will be presented in dict
        for operator in kapi['operators']:
            if operator['moduleAddress'] != module_address:
                raise KAPIInconsistentData(
                    f"Invalid module address {operator['moduleAddress']} for module {module_address}"
                )
            no_validators[NodeOperatorId(int(operator['index']))] = []

        validators = self.w3.cc.get_validators(self._get_frame_state_blockstamp(blockstamp))
        keys = {k.key: k for k in kapi['keys']}
        for validator in validators:
            lido_key = keys.get(HexStr(validator.validator.pubkey))
            if not lido_key:
                continue
            if lido_key.module_address != module_address:
                raise KAPIInconsistentData(f"Invalid key {lido_key.key} for module {module_address}")
            no_validators[lido_key.operator_index].append(
                LidoValidator(
                    lido_id=lido_key,
                    **asdict(validator),
                )
            )

        return no_validators

    def _get_last_active_balances(
        self, frame: Frame, active_by_operator: dict[NodeOperatorId, list[LidoValidator]]
    ) -> dict[ValidatorIndex, Gwei]:
        _, to_epoch = frame
        active = [v for validators in active_by_operator.values() for v in validators]
        # Validators active until the frame end are weighted by their frame-end balance.
        balances = {v.index: v.validator.effective_balance for v in active}
        # Validators exited within the frame are weighted by their pre-exit balance, as the frame-end one may be 0.
        exited = [v for v in active if v.validator.exit_epoch <= to_epoch]
        # Validators that exited in the same epoch share one state, so they are read in one request.
        for exit_epoch in {v.validator.exit_epoch for v in exited}:
            state_slot = self.converter.get_epoch_first_slot(EpochNumber(exit_epoch - 1))
            indexes = [v.index for v in exited if v.validator.exit_epoch == exit_epoch]
            # The exit churn limit lets only a few validators exit per epoch, so the request needs no batching.
            validators_at_slot = self.w3.cc.get_validators_by_ids(state_slot, indexes)
            balances |= {v.index: v.validator.effective_balance for v in validators_at_slot}
        return balances

    def _calculate_distribution_in_frame(
        self,
        frame: Frame,
        blockstamp: ReferenceBlockStamp,
        rewards_to_distribute: RewardsShares,
        log: FramePerfLog,
    ) -> tuple[dict[NodeOperatorId, RewardsShares], RewardsShares, RewardsShares, dict[StrikesValidator, int]]:
        total_rebate_share = 0
        participation_shares: dict[NodeOperatorId, dict[ValidatorIndex, ParticipationShares]] = {}
        frame_strikes: dict[StrikesValidator, int] = {}

        network_perf = self._get_network_performance(frame)

        logger.info({"msg": f"Network performance in {frame=}: {network_perf=}"})

        operators_to_validators = self._get_module_validators(blockstamp)
        active_by_operator = {
            no_id: [v for v in validators if self.state.data[frame].attestations[v.index].assigned > 0]
            for no_id, validators in operators_to_validators.items()
        }
        last_active_balances = self._get_last_active_balances(frame, active_by_operator)

        for no_id, active_validators in active_by_operator.items():
            if not active_validators:
                logger.info({"msg": f"No active validators for {no_id=} in the frame. Skipping"})
                continue

            logger.info({"msg": f"Calculating distribution for {no_id=}"})
            log_operator = log.operators[no_id]

            curve_params = self.w3.staking_module.get_curve_params(no_id, blockstamp)
            log_operator.performance_coefficients = curve_params.perf_coeffs

            # Sort from biggest to smallest balance and by index from oldest to newest.
            # Frame-end balance on purpose: validators withdrawn in the frame get the last key numbers.
            active_validators.sort(
                key=lambda v: (-min(v.validator.effective_balance, MAX_EFFECTIVE_BALANCE_ELECTRA), v.index)
            )
            numbered_validators = enumerate(active_validators, 1)
            for key_number, validator in numbered_validators:
                key_threshold = max(network_perf - curve_params.perf_leeway_data.get_for(key_number), 0)
                key_reward_share = curve_params.reward_share_data.get_for(key_number)

                duties = self.state.get_validator_duties(frame, validator.index)

                validator_duties_outcome = self.get_validator_duties_outcome(
                    validator,
                    duties,
                    key_threshold,
                    key_reward_share,
                    curve_params.perf_coeffs,
                    log_operator,
                    last_active_balances[validator.index],
                )
                if validator_duties_outcome.strikes:
                    frame_strikes[(no_id, validator.pubkey)] = validator_duties_outcome.strikes
                    log_operator.validators[validator.index].strikes = validator_duties_outcome.strikes
                if not participation_shares.get(no_id):
                    participation_shares[no_id] = {}
                participation_shares[no_id][validator.index] = validator_duties_outcome.participation_share

                total_rebate_share += validator_duties_outcome.rebate_share

        rewards_distribution_map = self.calc_rewards_distribution_in_frame(
            participation_shares, total_rebate_share, rewards_to_distribute, log
        )
        distributed_rewards = sum(rewards_distribution_map.values())
        # Rebate all rewards if there are no active validators or validators are below the threshold in frame.
        rebate_to_protocol = rewards_to_distribute - distributed_rewards

        for no_id, no_rewards in rewards_distribution_map.items():
            log.operators[no_id].distributed_rewards = no_rewards
        log.distributable = rewards_to_distribute
        log.distributed_rewards = distributed_rewards
        log.rebate_to_protocol = rebate_to_protocol

        return rewards_distribution_map, distributed_rewards, rebate_to_protocol, frame_strikes

    def _get_network_performance(self, frame: Frame) -> float:
        att_aggr = self.state.get_att_network_aggr(frame)
        prop_aggr = self.state.get_prop_network_aggr(frame)
        sync_aggr = self.state.get_sync_network_aggr(frame)
        network_perf = PerformanceCoefficients().calc_performance(ValidatorDuties(att_aggr, prop_aggr, sync_aggr))
        return network_perf

    @staticmethod
    def get_validator_duties_outcome(
        validator: LidoValidator,
        duties: ValidatorDuties,
        threshold: float,
        reward_share: float,
        perf_coeffs: PerformanceCoefficients,
        log_operator: OperatorFrameSummary,
        last_active_effective_balance: Gwei,
    ) -> ValidatorDutiesOutcome:
        if duties.attestation is None or duties.attestation.assigned == 0:
            # It's possible that the validator is not assigned to any duty, hence it's performance
            # is not presented in the aggregates (e.g. exited, pending for activation etc).
            #
            # There is a case when validator is exited and still in sync committee. But we can't count his
            # `participation_share` because there is no `assigned` attestations for him.
            return ValidatorDutiesOutcome(participation_share=0, rebate_share=0, strikes=0)

        log_validator = log_operator.validators[validator.index]

        if validator.validator.slashed:
            # It means that validator was active during the frame and got slashed and didn't meet the exit
            # epoch, so we should not count such validator for operator's share.
            log_validator.slashed = True
            strikes = 1 if threshold > 0 else 0
            return ValidatorDutiesOutcome(participation_share=0, rebate_share=0, strikes=strikes)

        performance = perf_coeffs.calc_performance(duties)

        log_validator.threshold = threshold
        log_validator.reward_share = reward_share
        log_validator.performance = performance
        log_validator.attestation_duty = duties.attestation
        if duties.proposal:
            log_validator.proposal_duty = duties.proposal
        if duties.sync:
            log_validator.sync_duty = duties.sync

        #
        # Due to CL rewarding process, validators are getting rewards in proportion to their effective balance:
        # https://github.com/ethereum/consensus-specs/blob/master/specs/phase0/beacon-chain.md#helpers
        # Distribution should calculate participation and rebate shares proportional to effective balance as well.
        # NOTE: Moment of getting 2048 ETH can be too close to the report and trick the distribution.
        #
        # A full withdrawal zeroes the frame-end balance, so exited validators are weighted by their last active epoch.
        val_effective_balance = max(MIN_ACTIVATION_BALANCE, last_active_effective_balance)
        participation_share_multiplier = val_effective_balance // EFFECTIVE_BALANCE_INCREMENT

        log_validator.participation_share_multiplier = participation_share_multiplier

        if performance >= threshold:
            #
            #  - Count of assigned attestations used as a metrics of time the validator was active in the current frame.
            #  - Reward share is a share of the operator's reward the validator should get, and
            #    it can be less than 1 due to the value from `CSParametersRegistry`.
            #    In case of decimal value, the reward should be rounded up in favour of the operator.
            #
            #    Example:
            #     - Validator was 103 epochs active in the frame (assigned 103 attestations)
            #     - Reward share for this Operator's key is 0.85
            #    87.55 ≈ 88 of 103 participation shares should be counted for the operator key's reward.
            #    The rest 15 participation shares should be counted for the protocol's rebate.
            #
            assigned_att = duties.attestation.assigned * participation_share_multiplier
            participation_share = math.ceil(assigned_att * reward_share)
            rebate_share = assigned_att - participation_share
            if rebate_share < 0:
                raise ValueError(f"Invalid rebate share for validator {validator.index}: {rebate_share=}")
            return ValidatorDutiesOutcome(participation_share, rebate_share, strikes=0)

        # In case of bad performance the validator should be striked and assigned attestations are not counted for
        # the operator's reward and rebate, so rewards will be socialized between CSM operators.
        return ValidatorDutiesOutcome(participation_share=0, rebate_share=0, strikes=1)

    @staticmethod
    def calc_rewards_distribution_in_frame(
        participation_shares: dict[NodeOperatorId, dict[ValidatorIndex, ParticipationShares]],
        rebate_share: ParticipationShares,
        rewards_to_distribute: RewardsShares,
        log: FramePerfLog,
    ) -> dict[NodeOperatorId, RewardsShares]:
        if rewards_to_distribute < 0:
            raise ValueError(f"Invalid rewards to distribute: {rewards_to_distribute=}")

        rewards_distribution: dict[NodeOperatorId, RewardsShares] = defaultdict(int)

        node_operators_participation_shares_sum = 0
        per_node_operator_participation_shares: dict[NodeOperatorId, ParticipationShares] = {}
        for no_id, per_validator_participation_shares in participation_shares.items():
            no_participation_share = sum(per_validator_participation_shares.values())
            if no_participation_share == 0:
                # Skip operators with zero participation
                continue
            per_node_operator_participation_shares[no_id] = no_participation_share
            node_operators_participation_shares_sum += no_participation_share

        total_shares = rebate_share + node_operators_participation_shares_sum

        for no_id, no_participation_share in per_node_operator_participation_shares.items():
            rewards_distribution[no_id] = rewards_to_distribute * no_participation_share // total_shares

            # Just for logging purpose. We don't expect here any accurate values.
            for val_index, val_participation_share in participation_shares[no_id].items():
                log.operators[no_id].validators[val_index].distributed_rewards = (
                    rewards_to_distribute * val_participation_share // total_shares
                )

        distributed_sum = sum(rewards_distribution.values())
        if distributed_sum > rewards_to_distribute:
            raise ValueError(f"Invalid distribution: {distributed_sum=} > {rewards_to_distribute=}")

        return rewards_distribution

    @staticmethod
    def validate_distribution(total_distributed_rewards, total_rebate, total_rewards_to_distribute):
        if (total_distributed_rewards + total_rebate) > total_rewards_to_distribute:
            raise ValueError(
                f"Invalid distribution: {total_distributed_rewards} + {total_rebate} > {total_rewards_to_distribute}"
            )
        if total_rewards_to_distribute != 0 and total_distributed_rewards == 0 and total_rebate == 0:
            raise ValueError(
                f"Invalid distribution: {total_rewards_to_distribute=} but nothing was distributed or rebated"
            )

    def _process_strikes(
        self,
        acc: dict[StrikesValidator, StrikesList],
        strikes_in_frame: dict[StrikesValidator, int],
        frame_blockstamp: ReferenceBlockStamp,
    ) -> dict[StrikesValidator, StrikesList]:
        merged = deepcopy(acc)

        for key in strikes_in_frame:
            if key not in merged:
                merged[key] = StrikesList()
            merged[key].push(strikes_in_frame[key])

        for key in list(merged.keys()):
            no_id, _ = key
            if key not in strikes_in_frame:
                merged[key].push(StrikesList.SENTINEL)  # Just shifting...
            maxlen = self.w3.staking_module.get_curve_params(no_id, frame_blockstamp).strikes_params.lifetime
            merged[key].resize(maxlen)
            # NOTE: Cleanup sequences like [0,0,0] since they don't bring any information.
            if not sum(merged[key]):
                del merged[key]

        return merged
