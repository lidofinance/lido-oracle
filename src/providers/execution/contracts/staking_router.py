import logging

from eth_typing import ChecksumAddress
from web3.types import BlockIdentifier, Wei

from src.providers.execution.base_interface import ContractInterface
from src.utils.cache import global_lru_cache as lru_cache
from src.utils.dataclass import list_of_dataclasses
from src.variables import EL_REQUESTS_BATCH_SIZE
from src.web3py.extensions.lido_validators import NodeOperator, StakingModule


logger = logging.getLogger(__name__)


class StakingRouterContract(ContractInterface):
    abi_path = './assets/StakingRouter.json'

    @lru_cache(maxsize=1)
    def get_contract_version(self, block_identifier: BlockIdentifier) -> int:
        response = self.functions.getContractVersion().call(block_identifier=block_identifier)
        logger.debug(
            {
                'msg': 'Call `getContractVersion()`.',
                'value': response,
                'block_identifier': repr(block_identifier),
                'to': self.address,
            }
        )
        return response

    def get_all_node_operator_digests(
        self, module: StakingModule, block_identifier: BlockIdentifier
    ) -> list[NodeOperator]:
        """
        Returns node operator digests for each node operator in staking module
        """
        response: list = []
        i = 0

        while True:
            nos = self.functions.getNodeOperatorDigests(
                module.id,
                i * EL_REQUESTS_BATCH_SIZE,
                EL_REQUESTS_BATCH_SIZE,
            ).call(block_identifier=block_identifier)

            logger.info(
                {
                    'msg': (
                        "Call `getNodeOperatorDigests("
                        f"{module.id}, {i * EL_REQUESTS_BATCH_SIZE}, "
                        f"{EL_REQUESTS_BATCH_SIZE})`."
                    ),
                    # Too long response
                    'len': len(nos),
                    'block_identifier': repr(block_identifier),
                    'to': self.address,
                }
            )

            i += 1
            response.extend(nos)

            if len(nos) != EL_REQUESTS_BATCH_SIZE:
                break

        return [NodeOperator.from_response(no, module) for no in response]

    @lru_cache(maxsize=1)
    @list_of_dataclasses(StakingModule.from_response)
    def get_staking_modules(self, block_identifier: BlockIdentifier) -> list[StakingModule]:
        """
        Returns all registered staking modules
        """
        response = self.functions.getStakingModules().call(block_identifier=block_identifier)

        logger.info(
            {
                'msg': 'Call `getStakingModules()`.',
                'value': response,
                'block_identifier': repr(block_identifier),
                'to': self.address,
            }
        )
        return response

    @lru_cache(maxsize=32)
    def is_partial_withdrawals_allowed(self, module_id: int, block_identifier: BlockIdentifier) -> bool:
        """Whether the VEBO accepts partial withdrawal requests (PWRs) for the module's validators."""
        response = self.functions.getStakingModuleStateConfig(module_id).call(block_identifier=block_identifier)

        logger.info(
            {
                'msg': f'Call `getStakingModuleStateConfig({module_id})`.',
                'value': response,
                'block_identifier': repr(block_identifier),
                'to': self.address,
            }
        )
        return response.partialWithdrawalsAllowed

    def get_deposit_allocations(self, amount: Wei, is_top_up: bool, block_identifier: BlockIdentifier) -> list[Wei]:
        """
        How the router would split `amount` between the modules, in the order of `getStakingModules`:
        as top-ups or as initial deposits to new keys.
        """
        response = self.functions.getDepositAllocations(amount, is_top_up).call(block_identifier=block_identifier)

        logger.info(
            {
                'msg': f'Call `getDepositAllocations({amount}, {is_top_up})`.',
                'value': response,
                'block_identifier': repr(block_identifier),
                'to': self.address,
            }
        )
        _, allocated, _ = response
        return allocated

    def get_staking_modules_by_address(self, block_identifier: BlockIdentifier) -> dict[ChecksumAddress, StakingModule]:
        staking_modules = self.get_staking_modules(block_identifier)
        return {module.staking_module_address: module for module in staking_modules}
