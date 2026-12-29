import pytest

from src.providers.execution.contracts.cs_parameters_registry import (
    KeyNumberValueIntervalList,
    PerformanceCoefficients,
    StrikesParams,
)
from tests.integration.contracts.contract_utils import (
    check_contract,
    make_checker,
)


@pytest.mark.integration
def test_cs_parameters_registry(cs_params_contract, caplog):
    check_contract(
        cs_params_contract,
        [
            ("get_performance_coefficients", [1, 'latest'], make_checker(PerformanceCoefficients)),
            ("get_reward_share_data", [1, 'latest'], make_checker(KeyNumberValueIntervalList)),
            ("get_performance_leeway_data", [1, 'latest'], make_checker(KeyNumberValueIntervalList)),
            ("get_strikes_params", [1, 'latest'], make_checker(StrikesParams)),
        ],
        caplog,
    )


@pytest.mark.skip("Enable after Modules Phase-2 upgrade")
@pytest.mark.integration
def test_cs_parameters_registry_liveness_threshold(cs_params_contract, caplog):
    check_contract(
        cs_params_contract,
        [
            ("get_liveness_threshold", [1, 'latest'], make_checker(int)),
        ],
        caplog,
    )
