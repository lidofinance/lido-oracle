# pylint: disable=protected-access
"""Simple tests for the consensus client responses validity."""

import json
import logging
import re
from unittest.mock import Mock

import pytest
import requests
import responses
from prometheus_client import CollectorRegistry
from prometheus_client.exposition import generate_latest
from web3_multi_provider import metrics as w3_metrics

from src import variables
from src.constants import FAR_FUTURE_EPOCH
from src.providers.consensus.client import ConsensusClient
from src.providers.consensus.types import Validator
from src.providers.execution.exceptions import InconsistentData
from src.providers.http_provider import NotOkResponse
from src.types import BlockStamp, EpochNumber, SlotNumber, ValidatorIndex
from src.utils.fingerprint import digest_of
from tests.factory.blockstamp import BlockStampFactory
from tests.factory.no_registry import PendingDepositFactory


def _cl_blockstamp(block_details) -> BlockStamp:
    """A blockstamp addressing the given block's CL state.

    These tests only query CL state, so the EL fields are irrelevant and no execution client is
    needed to fill them in.
    """
    return BlockStampFactory.build(
        state_root=block_details.message.state_root,
        slot_number=block_details.message.slot,
    )


@pytest.fixture
def consensus_client(request):
    params = getattr(request, 'param', {})
    rpc_endpoint = params.get('endpoint', variables.CONSENSUS_CLIENT_URI[0])
    return ConsensusClient([rpc_endpoint], 30)


@pytest.mark.unit
class TestPendingDeposits:
    @pytest.fixture
    def queue(self):
        return [
            PendingDepositFactory.build(withdrawal_credentials='0x01' + '00' * 11 + 'aa' * 20),
            PendingDepositFactory.build(withdrawal_credentials='0xb0' + '00' * 11 + 'bb' * 20),
            PendingDepositFactory.build(withdrawal_credentials='0x02' + '00' * 11 + 'cc' * 20),
        ]

    @pytest.fixture
    def client(self, queue):
        client = ConsensusClient(['http://localhost'], 30)
        client.get_state_view = Mock(return_value=Mock(pending_deposits=queue))
        client.is_gloas_slot = Mock(return_value=False)
        return client

    def test_get_pending_deposits__builder_credential_deposit_before_gloas__skipped(self, client, queue):
        # Act
        result = client.get_pending_deposits(BlockStampFactory.build())

        # Assert
        assert result == [queue[0], queue[2]]

    def test_get_pending_deposits__builder_credential_deposit_after_gloas__kept(self, client, queue):
        # Arrange
        client.is_gloas_slot = Mock(return_value=True)

        # Act
        result = client.get_pending_deposits(BlockStampFactory.build())

        # Assert
        assert result == queue

    def test_get_all_pending_deposits__builder_credential_deposit__kept(self, client, queue):
        # Act
        result = client.get_all_pending_deposits(BlockStampFactory.build())

        # Assert
        assert result == queue


# --- Unit tests for HTTPSessionManagerProxy integration ---


@pytest.mark.unit
def test_session_manager_init_params():
    client = ConsensusClient(['http://localhost:5051'], 30)
    sm = client._session_managers['http://localhost:5051']
    assert sm._chain_id == '1'
    assert sm._network == 'beacon'
    assert sm._layer == 'cl'
    assert sm._uri == 'http://localhost:5051'


@pytest.mark.unit
def test_session_manager_per_host():
    """One session_manager is created per host with the correct URI label."""
    client = ConsensusClient(['http://host1:5051', 'http://host2:5051'], 30)
    assert set(client._session_managers.keys()) == {'http://host1:5051', 'http://host2:5051'}
    assert client._session_managers['http://host1:5051']._uri == 'http://host1:5051'
    assert client._session_managers['http://host2:5051']._uri == 'http://host2:5051'


@pytest.mark.unit
def test_make_get_request_uses_session_manager_timed_call():
    """_make_get_request routes through the matching session_manager._timed_call."""
    client = ConsensusClient(['http://localhost:5051'], 30)
    mock_response = Mock()
    client._session_managers['http://localhost:5051']._timed_call = Mock(return_value=mock_response)

    result = client._make_get_request('http://localhost:5051', 'eth/v1/beacon/genesis', timeout=30)

    client._session_managers['http://localhost:5051']._timed_call.assert_called_once_with(
        client.session.get, 'http://localhost:5051/eth/v1/beacon/genesis', timeout=30
    )
    assert result is mock_response


@pytest.mark.unit
def test_make_get_request_uses_correct_session_manager_per_host():
    """Each fallback host uses its own session_manager for accurate metric labels."""
    client = ConsensusClient(['http://host1:5051', 'http://host2:5051'], 30)
    mock_response = Mock()
    client._session_managers['http://host1:5051']._timed_call = Mock(return_value=mock_response)
    client._session_managers['http://host2:5051']._timed_call = Mock(return_value=mock_response)

    client._make_get_request('http://host2:5051', 'eth/v1/beacon/genesis')

    client._session_managers['http://host1:5051']._timed_call.assert_not_called()
    client._session_managers['http://host2:5051']._timed_call.assert_called_once()


@pytest.mark.unit
def test_make_get_request_uses_provider_session():
    """_make_get_request passes self.session.get to _timed_call, preserving retry strategy."""
    client = ConsensusClient(['http://localhost:5051'], 30)
    mock_response = Mock()
    mock_response.status_code = 200
    client.session.get = Mock(return_value=mock_response)
    client._session_managers['http://localhost:5051']._timed_call = Mock(side_effect=lambda fn, *a, **kw: fn(*a, **kw))

    client._make_get_request('http://localhost:5051', 'eth/v1/beacon/genesis')

    client.session.get.assert_called_once()


@pytest.mark.unit
def test_session_manager_metrics_recorded():
    """Verify that HTTPSessionManagerProxy writes metrics on each request."""
    registry = CollectorRegistry()
    w3_metrics.init_metrics(registry=registry)
    try:
        client = ConsensusClient(['http://localhost:5051'], 30)

        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.headers = {}
        client.session.get = Mock(return_value=mock_response)
        client._make_get_request(
            'http://localhost:5051',
            'eth/v1/beacon/genesis',
            timeout=30,
        )

        output = generate_latest(registry).decode()

        # Counter incremented once with success labels
        assert 'http_rpc_requests_total{' in output
        assert 'result="success"' in output
        assert 'network="beacon"' in output
        assert 'layer="cl"' in output
        assert 'chain_id="1"' in output

        # Response time histogram observed
        assert 'http_rpc_response_seconds_count{' in output

        # Per-method CL path counter (normalized path used as method label)
        assert 'rpc_request_total{' in output
        assert 'method="/eth/v1/beacon/genesis"' in output
    finally:
        # Reset module-level metrics back to dummies so other tests are unaffected
        w3_metrics._HTTP_RPC_SERVICE_REQUESTS = w3_metrics._DummyMetric()
        w3_metrics._HTTP_RPC_BATCH_SIZE = w3_metrics._DummyMetric()
        w3_metrics._RPC_REQUEST = w3_metrics._DummyMetric()
        w3_metrics._RPC_SERVICE_RESPONSE_SECONDS = w3_metrics._DummyMetric()
        w3_metrics._RPC_SERVICE_REQUEST_PAYLOAD_BYTES = w3_metrics._DummyMetric()
        w3_metrics._RPC_SERVICE_RESPONSE_PAYLOAD_BYTES = w3_metrics._DummyMetric()


@pytest.mark.integration
@pytest.mark.testnet
def test_get_block_root(consensus_client: ConsensusClient):
    block_root = consensus_client.get_block_root('head')
    assert len(block_root.root) == 66


@pytest.mark.integration
@pytest.mark.testnet
def test_get_block_details(consensus_client: ConsensusClient, web3):
    root = consensus_client.get_block_root('head').root
    block_details = consensus_client.get_block_details(root)
    assert block_details


@pytest.mark.integration
@pytest.mark.testnet
def test_get_block_attestations_and_sync(consensus_client: ConsensusClient):
    root = consensus_client.get_block_root('finalized').root

    attestations_and_syncs = consensus_client.get_block_attestations_and_sync(root)
    assert attestations_and_syncs
    attestations, syncs = attestations_and_syncs
    assert attestations
    assert syncs


@pytest.mark.integration
@pytest.mark.testnet
def test_get_attestation_committees(consensus_client: ConsensusClient):
    root = consensus_client.get_block_root('finalized').root
    block_details = consensus_client.get_block_details(root)
    blockstamp = _cl_blockstamp(block_details)

    attestation_committees = list(consensus_client.get_attestation_committees(blockstamp))
    assert attestation_committees

    attestation_committee = attestation_committees[0]
    attestation_committee_by_slot = consensus_client.get_attestation_committees(
        blockstamp, slot=attestation_committee.slot
    )
    assert attestation_committee_by_slot[0].slot == attestation_committee.slot
    assert attestation_committee_by_slot[0].index == attestation_committee.index
    assert attestation_committee_by_slot[0].validators == attestation_committee.validators


@pytest.mark.integration
@pytest.mark.testnet
def test_get_sync_committee(consensus_client: ConsensusClient):
    root = consensus_client.get_block_root('finalized').root
    block_details = consensus_client.get_block_details(root)
    blockstamp = _cl_blockstamp(block_details)
    epoch = blockstamp.slot_number // 32

    sync_committee = consensus_client.get_sync_committee(blockstamp, epoch)
    assert sync_committee

    # Prysm error fallback
    consensus_client._get = Mock(
        side_effect=[
            NotOkResponse(status=404, text=consensus_client.PRYSM_STATE_NOT_FOUND_ERROR),
            (sync_committee.__dict__, "dummy_metadata"),
        ]
    )
    sync_committee = consensus_client.get_sync_committee(blockstamp, epoch)
    assert sync_committee


@pytest.mark.integration
@pytest.mark.testnet
def test_get_validators(consensus_client: ConsensusClient):
    root = consensus_client.get_block_root('finalized').root
    block_details = consensus_client.get_block_details(root)
    blockstamp = _cl_blockstamp(block_details)

    validators: list[Validator] = consensus_client.get_validators(blockstamp)
    assert validators

    validators_no_cache = consensus_client.get_validators_no_cache(blockstamp)
    assert validators_no_cache[42] == validators[42]


@pytest.mark.integration
@pytest.mark.testnet
def test_get_state_view(consensus_client: ConsensusClient):
    root = consensus_client.get_block_root('finalized').root
    block_details = consensus_client.get_block_details(root)
    blockstamp = _cl_blockstamp(block_details)

    state_view = consensus_client.get_state_view(blockstamp)
    assert state_view.slot == blockstamp.slot_number
    assert state_view.earliest_exit_epoch != 0
    assert state_view.exit_balance_to_consume >= 0


@pytest.mark.unit
def test_get_returns_nor_dict_nor_list(consensus_client: ConsensusClient):
    resp = requests.Response()
    resp.status_code = 200
    resp._content = b'{"data": 1}'

    consensus_client.session.get = Mock(return_value=resp)
    bs = BlockStampFactory.build()

    raises = pytest.raises(ValueError, match='Expected (mapping|list) response')

    with raises:
        consensus_client.get_config_spec()

    with raises:
        consensus_client.get_genesis()

    with raises:
        consensus_client.get_block_root('head')

    with raises:
        consensus_client.get_block_header(SlotNumber(0))

    with raises:
        consensus_client.get_block_details(SlotNumber(0))

    with raises:
        consensus_client.get_block_attestations_and_sync(SlotNumber(0))

    with raises:
        consensus_client.get_attestation_committees(bs)

    with raises:
        consensus_client.get_sync_committee(bs, EpochNumber(0))

    with raises:
        consensus_client.get_proposer_duties(EpochNumber(0), Mock())

    with raises:
        consensus_client.get_state_block_roots(SlotNumber(0))

    with raises:
        consensus_client.get_state_view_no_cache(bs)

    with raises:
        consensus_client.get_validators_no_cache(bs)

    with raises:
        consensus_client._get_chain_id_with_provider(0)


def _state_data(**overrides) -> dict:
    return {
        'slot': '42',
        'validators': [],
        'balances': [],
        'slashings': [],
        'exit_balance_to_consume': '0',
        'earliest_exit_epoch': '0',
        'pending_deposits': [],
        'pending_partial_withdrawals': [],
        'pending_consolidations': [],
        **overrides,
    }


def _mock_state_response(client: ConsensusClient, data: dict, *, gloas: bool = False) -> None:
    resp = requests.Response()
    resp.status_code = 200
    resp._content = json.dumps({'data': data}).encode()
    client.session.get = Mock(return_value=resp)
    client.is_gloas_slot = Mock(return_value=gloas)


@pytest.mark.unit
def test_get_state_view_no_cache__state_fetched__logs_fingerprint_of_returned_state(
    consensus_client: ConsensusClient, caplog
):
    """Without this the call site can be dropped in a refactor and CI stays green."""
    caplog.set_level(logging.INFO)
    _mock_state_response(consensus_client, _state_data())
    bs = BlockStampFactory.build(slot_number=SlotNumber(42))

    state = consensus_client.get_state_view_no_cache(bs)

    line = next(
        r.msg for r in caplog.records if isinstance(r.msg, dict) and r.msg.get('msg') == 'Beacon state fingerprint.'
    )
    assert line['digest'] == digest_of(state)
    assert line['state_root'] == bs.state_root
    assert line['slot'] == 42


@pytest.mark.unit
@pytest.mark.parametrize(
    'field',
    [
        'exit_balance_to_consume',
        'earliest_exit_epoch',
        'pending_deposits',
        'pending_partial_withdrawals',
        'pending_consolidations',
    ],
)
def test_get_state_view_no_cache__electra_field_missing__raises(consensus_client: ConsensusClient, field: str):
    # Arrange
    data = _state_data()
    del data[field]
    _mock_state_response(consensus_client, data)

    # Act / Assert
    with pytest.raises(TypeError, match=field):
        consensus_client.get_state_view_no_cache(BlockStampFactory.build(slot_number=SlotNumber(42)))


@pytest.mark.unit
def test_get_state_view_no_cache__pre_gloas_state_without_expected_withdrawals__returns_no_withdrawals(
    consensus_client: ConsensusClient,
):
    # Arrange
    _mock_state_response(consensus_client, _state_data(), gloas=False)

    # Act
    state = consensus_client.get_state_view_no_cache(BlockStampFactory.build(slot_number=SlotNumber(42)))

    # Assert
    assert state.payload_expected_withdrawals == []
    consensus_client.is_gloas_slot.assert_called_once_with(SlotNumber(42))


@pytest.mark.unit
def test_get_state_view_no_cache__gloas_state_without_expected_withdrawals__raises_inconsistent_data(
    consensus_client: ConsensusClient,
):
    # Arrange
    _mock_state_response(consensus_client, _state_data(), gloas=True)

    # Act / Assert
    with pytest.raises(InconsistentData, match='payload_expected_withdrawals'):
        consensus_client.get_state_view_no_cache(BlockStampFactory.build(slot_number=SlotNumber(42)))


@pytest.mark.unit
def test_get_state_view_no_cache__response_slot_differs_from_requested__raises_inconsistent_data(
    consensus_client: ConsensusClient,
):
    # Arrange: a Gloas slot was requested, the response claims a pre-Gloas slot and omits the withdrawals.
    _mock_state_response(consensus_client, _state_data(slot='41'))
    consensus_client.is_gloas_slot = Mock(side_effect=lambda slot: slot >= 42)

    # Act / Assert
    with pytest.raises(InconsistentData, match='expected \\[42\\]'):
        consensus_client.get_state_view_no_cache(BlockStampFactory.build(slot_number=SlotNumber(42)))


@pytest.mark.unit
def test_get_state_view_no_cache__gloas_state_with_expected_withdrawals__adds_them_to_balances(
    consensus_client: ConsensusClient,
):
    # Arrange
    validator = {
        'pubkey': '0x' + 'aa' * 48,
        'withdrawal_credentials': '0x02' + '00' * 31,
        'effective_balance': '32000000000',
        'slashed': False,
        'activation_eligibility_epoch': '0',
        'activation_epoch': '0',
        'exit_epoch': str(FAR_FUTURE_EPOCH),
        'withdrawable_epoch': str(FAR_FUTURE_EPOCH),
    }
    data = _state_data(
        validators=[validator],
        balances=['32000000000'],
        payload_expected_withdrawals=[{'validator_index': '0', 'amount': '5'}],
    )
    _mock_state_response(consensus_client, data, gloas=True)

    # Act
    state = consensus_client.get_state_view_no_cache(BlockStampFactory.build(slot_number=SlotNumber(42)))

    # Assert
    assert state.indexed_validators[0].balance == 32000000005


@pytest.mark.unit
class TestGetProposerDuties:
    DUTY = {"pubkey": "0xaa", "validator_index": "7", "slot": "3200"}

    @staticmethod
    def _response(status: int, dependent_root: str = "", data: list | None = None) -> requests.Response:
        resp = requests.Response()
        resp.status_code = status
        resp._content = json.dumps({"data": data or [], "dependent_root": dependent_root}).encode()
        return resp

    @pytest.fixture
    def client(self):
        return ConsensusClient(['http://a/'], 30)

    def test_get_proposer_duties__root_matches__returns_duties_from_v2(self, client):
        client.session.get = Mock(return_value=self._response(200, "0x02", [self.DUTY]))

        duties = client.get_proposer_duties(EpochNumber(100), "0x02")

        assert [(d.slot, d.validator_index) for d in duties] == [(3200, 7)]
        client.session.get.assert_called_once()
        assert client.session.get.call_args.args[0] == 'http://a/eth/v2/validator/duties/proposer/100'

    def test_get_proposer_duties__root_mismatch__raises(self, client):
        client.session.get = Mock(return_value=self._response(200, "0x01"))

        with pytest.raises(ValueError, match="Dependent root for proposer duties request mismatch"):
            client.get_proposer_duties(EpochNumber(100), "0x02")

    def test_get_proposer_duties__not_found__raises_without_v1_fallback(self, client):
        client.session.get = Mock(return_value=self._response(404))

        with pytest.raises(NotOkResponse):
            client.get_proposer_duties(EpochNumber(100), "0x02")
        client.session.get.assert_called_once()

    def test_get_proposer_duties__forked_host__returns_duties_of_synced_host(self):
        client = ConsensusClient(['http://forked/', 'http://synced/'], 30)
        synced_duty = {**self.DUTY, "validator_index": "8"}
        client.session.get = Mock(
            side_effect=lambda url, **_: (
                self._response(200, "0xfork", [self.DUTY])
                if url.startswith('http://forked/')
                else self._response(200, "0x02", [synced_duty])
            )
        )

        duties = client.get_proposer_duties(EpochNumber(100), "0x02")

        assert [(d.slot, d.validator_index) for d in duties] == [(3200, 8)]


def build_validator_response(index: int) -> dict:
    return {
        'index': str(index),
        'balance': '32000000000',
        'status': 'active_ongoing',
        'validator': {
            'pubkey': '0x' + '11' * 48,
            'withdrawal_credentials': '0x01',
            'effective_balance': '32000000000',
            'slashed': False,
            'activation_eligibility_epoch': '0',
            'activation_epoch': '0',
            'exit_epoch': str(FAR_FUTURE_EPOCH),
            'withdrawable_epoch': str(FAR_FUTURE_EPOCH),
        },
    }


@pytest.mark.unit
@responses.activate
def test_get_validators_by_ids__ids_requested__posts_ids_as_strings_and_parses_validators():
    client = ConsensusClient(['http://localhost:5051'], 30)
    ids = [ValidatorIndex(i) for i in range(250)]
    responses.add(
        responses.POST,
        'http://localhost:5051/eth/v1/beacon/states/100/validators',
        json={'data': [build_validator_response(i) for i in ids]},
    )

    validators = client.get_validators_by_ids(SlotNumber(100), ids)

    assert len(responses.calls) == 1
    assert json.loads(responses.calls[0].request.body) == {'ids': [str(i) for i in ids]}
    assert [v.index for v in validators] == ids


@pytest.mark.unit
@responses.activate
def test_get_validators_by_ids__response_misses_an_id__raises_value_error():
    client = ConsensusClient(['http://localhost:5051'], 30)
    ids = [ValidatorIndex(i) for i in range(250)]
    responses.add(
        responses.POST,
        'http://localhost:5051/eth/v1/beacon/states/100/validators',
        json={'data': [build_validator_response(i) for i in ids if i != 150]},
    )

    with pytest.raises(ValueError, match=re.escape("missing=[150], unexpected=[]")):
        client.get_validators_by_ids(SlotNumber(100), ids)
