import json
from functools import reduce
from operator import xor
from unittest.mock import Mock

import pytest
from eth_utils import function_abi_to_4byte_selector
from web3.exceptions import BadFunctionCallOutput, ContractLogicError

from src import variables
from src.providers.execution.contracts.curated_staking_module import CuratedStakingModuleContract
from src.providers.execution.contracts.custom_fee_registry import CustomFeeRegistryContract
from src.providers.execution.contracts.meta_registry import MetaRegistryContract
from src.providers.execution.exceptions import InconsistentData
from src.types import NodeOperatorId
from src.web3py.extensions.curated_staking_module import CUSTOM_FEE_REGISTRY_INTERFACE_ID, CuratedModuleContracts
from src.web3py.extensions.staking_module import StakingModuleContracts
from tests.factory.blockstamp import ReferenceBlockStampFactory
from tests.factory.curated import HASH_A, HASH_B, NO_ID


MODULE = "0x" + "1" * 40
META_REGISTRY = "0x" + "2" * 40


def make_provider_address(index: int) -> str:
    return "0x" + f"{index:02x}" * 20


def make_registry(supports_interface=True, discount=0) -> Mock:
    registry = Mock(spec=CustomFeeRegistryContract)
    if isinstance(supports_interface, Exception):
        registry.supports_interface.side_effect = supports_interface
    else:
        registry.supports_interface.return_value = supports_interface
    registry.get_fee_share_discount.return_value = discount
    return registry


class CMHarness:
    """Wires `w3` so that contracts are resolved by address, like `w3.eth.contract` does."""

    def __init__(self, web3, monkeypatch, registries: list[Mock]):
        monkeypatch.setattr(variables, "STAKING_MODULE_ADDRESS", MODULE)
        monkeypatch.setattr(CuratedModuleContracts, "_load_contracts", lambda self: None)

        self.module = Mock(spec=CuratedStakingModuleContract)
        self.module.get_meta_registry_address.return_value = META_REGISTRY

        self.meta_registry = Mock(spec=MetaRegistryContract)
        self.meta_registry.get_weight_boost_providers.return_value = [
            make_provider_address(i) for i in range(1, len(registries) + 1)
        ]

        contracts = {
            MODULE: self.module,
            META_REGISTRY: self.meta_registry,
            **{make_provider_address(i): registry for i, registry in enumerate(registries, 1)},
        }
        self.contract_factory = Mock(side_effect=lambda address, **_: contracts[address])
        monkeypatch.setattr(web3.eth, "contract", self.contract_factory)

        web3.attach_modules({"staking_module": CuratedModuleContracts})
        self.staking_module: CuratedModuleContracts = web3.staking_module
        self.staking_module.module = Mock(address=MODULE)


@pytest.mark.unit
class TestStakingModuleContractsGetFeeShareDiscount:
    def test_get_fee_share_discount__base_module__returns_zero_without_contract_reads(self, web3, monkeypatch):
        monkeypatch.setattr(variables, "STAKING_MODULE_ADDRESS", MODULE)
        monkeypatch.setattr(StakingModuleContracts, "_load_contracts", lambda self: None)
        contract_factory = Mock()
        monkeypatch.setattr(web3.eth, "contract", contract_factory)
        web3.attach_modules({"staking_module": StakingModuleContracts})
        staking_module = web3.staking_module
        blockstamp = ReferenceBlockStampFactory.build(block_hash=HASH_A)

        result = staking_module.get_fee_share_discount(NO_ID, blockstamp)

        assert result == 0
        contract_factory.assert_not_called()


@pytest.mark.unit
class TestCuratedModuleContractsGetFeeShareDiscount:
    def test_get_fee_share_discount__any_consensus_version__does_not_read_consensus_version(self, web3, monkeypatch):
        registry = make_registry(discount=5000)
        harness = CMHarness(web3, monkeypatch, [registry])
        harness.staking_module.oracle = Mock()
        blockstamp = ReferenceBlockStampFactory.build(block_hash=HASH_A)

        result = harness.staking_module.get_fee_share_discount(NO_ID, blockstamp)

        assert result == 5000
        harness.staking_module.oracle.get_consensus_version.assert_not_called()

    def test_get_fee_share_discount__no_providers__returns_zero(self, web3, monkeypatch):
        harness = CMHarness(web3, monkeypatch, [])
        blockstamp = ReferenceBlockStampFactory.build(block_hash=HASH_A)

        result = harness.staking_module.get_fee_share_discount(NO_ID, blockstamp)

        assert result == 0
        harness.meta_registry.get_weight_boost_providers.assert_called_once_with(HASH_A)

    @pytest.mark.parametrize("discount", [0, 100, 5000, 10000])
    def test_get_fee_share_discount__single_match__returns_registry_discount(self, web3, monkeypatch, discount):
        registry = make_registry(discount=discount)
        harness = CMHarness(web3, monkeypatch, [registry])
        blockstamp = ReferenceBlockStampFactory.build(block_hash=HASH_A)

        result = harness.staking_module.get_fee_share_discount(NO_ID, blockstamp)

        assert result == discount
        harness.module.get_meta_registry_address.assert_called_once_with(HASH_A)
        registry.supports_interface.assert_called_once_with(CUSTOM_FEE_REGISTRY_INTERFACE_ID, HASH_A)
        registry.get_fee_share_discount.assert_called_once_with(NO_ID, HASH_A)

    def test_get_fee_share_discount__other_providers_do_not_support_interface__skips_them_and_uses_match(
        self, web3, monkeypatch
    ):
        other = make_registry(supports_interface=False)
        registry = make_registry(discount=5000)
        harness = CMHarness(web3, monkeypatch, [other, registry, make_registry(supports_interface=False)])
        blockstamp = ReferenceBlockStampFactory.build(block_hash=HASH_A)

        result = harness.staking_module.get_fee_share_discount(NO_ID, blockstamp)

        assert result == 5000
        other.get_fee_share_discount.assert_not_called()

    def test_get_fee_share_discount__only_provider_does_not_support_interface__returns_zero(self, web3, monkeypatch):
        registry = make_registry(supports_interface=False, discount=5000)
        harness = CMHarness(web3, monkeypatch, [registry])
        blockstamp = ReferenceBlockStampFactory.build(block_hash=HASH_A)

        result = harness.staking_module.get_fee_share_discount(NO_ID, blockstamp)

        assert result == 0
        registry.get_fee_share_discount.assert_not_called()

    def test_get_fee_share_discount__two_matches__raises_inconsistent_data(self, web3, monkeypatch):
        harness = CMHarness(web3, monkeypatch, [make_registry(), make_registry()])
        blockstamp = ReferenceBlockStampFactory.build(block_hash=HASH_A)

        with pytest.raises(InconsistentData, match="Multiple CustomFeeRegistry"):
            harness.staking_module.get_fee_share_discount(NO_ID, blockstamp)

    @pytest.mark.parametrize(
        "error", [ContractLogicError("execution reverted"), BadFunctionCallOutput("0x"), ValueError("boom")]
    )
    def test_get_fee_share_discount__interface_check_fails__propagates(self, web3, monkeypatch, error):
        harness = CMHarness(web3, monkeypatch, [make_registry(supports_interface=error)])
        blockstamp = ReferenceBlockStampFactory.build(block_hash=HASH_A)

        with pytest.raises(type(error)):
            harness.staking_module.get_fee_share_discount(NO_ID, blockstamp)

    @pytest.mark.parametrize("error", [ContractLogicError("execution reverted"), BadFunctionCallOutput("0x")])
    def test_get_fee_share_discount__discount_read_fails__propagates(self, web3, monkeypatch, error):
        registry = make_registry()
        registry.get_fee_share_discount.side_effect = error
        harness = CMHarness(web3, monkeypatch, [registry])
        blockstamp = ReferenceBlockStampFactory.build(block_hash=HASH_A)

        with pytest.raises(type(error)):
            harness.staking_module.get_fee_share_discount(NO_ID, blockstamp)

    @pytest.mark.parametrize("discount", [1, 50, 150, 10001, 10100, 20000])
    def test_get_fee_share_discount__invalid_discount__raises_inconsistent_data(self, web3, monkeypatch, discount):
        harness = CMHarness(web3, monkeypatch, [make_registry(discount=discount)])
        blockstamp = ReferenceBlockStampFactory.build(block_hash=HASH_A)

        with pytest.raises(InconsistentData, match="Invalid fee share discount"):
            harness.staking_module.get_fee_share_discount(NO_ID, blockstamp)

    def test_get_fee_share_discount__several_operators_in_one_frame__discovers_registry_once(self, web3, monkeypatch):
        registry = make_registry()
        registry.get_fee_share_discount.side_effect = lambda no_id, _: no_id * 100
        harness = CMHarness(web3, monkeypatch, [registry])
        blockstamp = ReferenceBlockStampFactory.build(block_hash=HASH_A)

        result = [harness.staking_module.get_fee_share_discount(NodeOperatorId(i), blockstamp) for i in (1, 2, 3)]

        assert result == [100, 200, 300]
        harness.meta_registry.get_weight_boost_providers.assert_called_once_with(HASH_A)
        registry.supports_interface.assert_called_once_with(CUSTOM_FEE_REGISTRY_INTERFACE_ID, HASH_A)

    def test_get_fee_share_discount__frames_with_different_blocks__reads_state_at_each_frame_block(
        self, web3, monkeypatch
    ):
        registry_a = make_registry(discount=1000)
        registry_b = make_registry(discount=2000)
        harness = CMHarness(web3, monkeypatch, [registry_a, registry_b])
        providers = {HASH_A: [make_provider_address(1)], HASH_B: [make_provider_address(2)]}
        harness.meta_registry.get_weight_boost_providers.side_effect = lambda block_hash: providers[block_hash]
        blockstamp_a = ReferenceBlockStampFactory.build(block_hash=HASH_A)
        blockstamp_b = ReferenceBlockStampFactory.build(block_hash=HASH_B)

        result = [
            harness.staking_module.get_fee_share_discount(NO_ID, blockstamp_a),
            harness.staking_module.get_fee_share_discount(NO_ID, blockstamp_b),
        ]

        assert result == [1000, 2000]
        harness.meta_registry.get_weight_boost_providers.assert_any_call(HASH_A)
        harness.meta_registry.get_weight_boost_providers.assert_any_call(HASH_B)
        registry_a.get_fee_share_discount.assert_called_once_with(NO_ID, HASH_A)
        registry_b.get_fee_share_discount.assert_called_once_with(NO_ID, HASH_B)

    def test_get_fee_share_discount__registry_state_differs_between_frames__reads_discount_at_own_block(
        self, web3, monkeypatch
    ):
        registry = make_registry()
        registry.get_fee_share_discount.side_effect = lambda no_id, block_hash: 1000 if block_hash == HASH_A else 3000
        harness = CMHarness(web3, monkeypatch, [registry])
        blockstamp_a = ReferenceBlockStampFactory.build(block_hash=HASH_A)
        blockstamp_b = ReferenceBlockStampFactory.build(block_hash=HASH_B)

        result = [
            harness.staking_module.get_fee_share_discount(NO_ID, blockstamp_a),
            harness.staking_module.get_fee_share_discount(NO_ID, blockstamp_b),
        ]

        assert result == [1000, 3000]
        registry.get_fee_share_discount.assert_any_call(NO_ID, HASH_A)
        registry.get_fee_share_discount.assert_any_call(NO_ID, HASH_B)
        harness.meta_registry.get_weight_boost_providers.assert_any_call(HASH_A)
        harness.meta_registry.get_weight_boost_providers.assert_any_call(HASH_B)


@pytest.mark.unit
class TestCustomFeeRegistryInterfaceId:
    def test_custom_fee_registry_interface_id__abi_functions_of_interface__equals_xor_of_selectors(self):
        # Functions ICustomFeeRegistry declares itself: inherited ones do not take part in its interface id.
        names = {
            "FEE_SHARE_DISCOUNT_STEP",
            "MAX_FEE_SHARE_DISCOUNT_CUT_COOLDOWN",
            "initialize",
            "requestFeeShareDiscount",
            "cancelFeeShareDiscountCut",
            "applyFeeShareDiscountCut",
            "setFeeShareDiscountCutCooldown",
            "getFeeShareDiscountCutCooldown",
            "getFeeShareDiscount",
            "getFeeShareDiscountState",
        }
        with open(CustomFeeRegistryContract.abi_path) as f:
            abi = json.load(f)
        functions = [item for item in abi if item["type"] == "function" and item["name"] in names]
        assert len(functions) == len(names)

        interface_id = reduce(xor, (int.from_bytes(function_abi_to_4byte_selector(fn), "big") for fn in functions))

        assert interface_id.to_bytes(4, "big") == CUSTOM_FEE_REGISTRY_INTERFACE_ID
