import logging

from hexbytes import HexBytes
from web3.types import BlockIdentifier

from src.providers.execution.base_interface import ContractInterface
from src.types import NodeOperatorId
from src.utils.cache import global_lru_cache as lru_cache


logger = logging.getLogger(__name__)


class CustomFeeRegistryContract(ContractInterface):
    abi_path = './assets/CustomFeeRegistry.json'

    @lru_cache()
    def get_fee_share_discount(self, no_id: NodeOperatorId, block_identifier: BlockIdentifier) -> int:
        """
        Returns the current fee share discount of the node operator in basis points. Pending cuts are not included
        """
        response = self.functions.getFeeShareDiscount(no_id).call(block_identifier=block_identifier)

        logger.info(
            {
                'msg': f'Call `getFeeShareDiscount({no_id})`.',
                'value': response,
                'block_identifier': repr(block_identifier),
                'to': self.address,
            }
        )
        return response

    @lru_cache()
    def supports_interface(self, interface_id: HexBytes, block_identifier: BlockIdentifier) -> bool:
        """
        Returns whether the contract implements the ERC-165 interface with the given id
        """
        response = self.functions.supportsInterface(interface_id).call(block_identifier=block_identifier)

        logger.info(
            {
                'msg': f'Call `supportsInterface({interface_id.hex()})`.',
                'value': response,
                'block_identifier': repr(block_identifier),
                'to': self.address,
            }
        )
        return response
