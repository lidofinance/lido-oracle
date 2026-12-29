from collections.abc import Set

from src.types import Gwei
from src.utils.validator_state import get_max_effective_balance
from src.web3py.extensions.lido_validators import LidoValidator


def get_predictable_full_inbound_balance(validator: LidoValidator, sources: Set[int] | None = None) -> Gwei:
    """
    Returns the predicted balance using only incoming flows: current balance,
    pending top-ups, and consolidations where the validator is the target.
    If `sources` is given, only consolidations from these validators count.

    Outgoing consolidations and withdrawals are NOT subtracted.
    """
    total_balance = validator.balance

    for pending_deposit in validator.pending_topups:
        total_balance += pending_deposit.amount

    for consolidation in validator.consolidating_as_target:
        if sources is None or consolidation.source_index in sources:
            total_balance += consolidation.amount

    return total_balance


def get_predictable_inbound_balance(validator: LidoValidator, sources: Set[int] | None = None) -> Gwei:
    """
    Same as `get_predictable_full_inbound_balance`, but capped at the
    validator's max effective balance. Any amount above the cap is treated
    as sweepable and not included here.
    """
    max_effective_balance = get_max_effective_balance(validator.validator)
    predictable_full_balance = get_predictable_full_inbound_balance(validator, sources)
    return min(predictable_full_balance, max_effective_balance)
