# CHANGELOG

All notable changes to this project are documented in this file.

This changelog format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

[comment]: <> (## [Unreleased]&#40;https://github.com/lidofinance/lido-oracle&#41; - 2021-09-15)

## [Unreleased]

### LIP-38: Withdrawals Oracle

### Changed
- Accounting and ejector load the `TriggerableWithdrawalsBus` through the `LidoLocator` and do not start before the SR phase 2 upgrade.
- Ejector: reports withdrawal requests to the WithdrawalsOracle (contract version 4, consensus version 7, SR phase 2 contracts): partial withdrawals (PWRs) from `0x02` validators of modules with `partialWithdrawalsAllowed`, full withdrawals (FWRs) otherwise. The report has no `dataFormat` any more, and its size is capped by the contract's `MAX_REQUESTS_PER_REPORT`.
- Ejector: the exit order runs in three phases: withdrawal queue demand, forced exits and Curated Module v2 active rebalancing.
- Ejector: a partial withdrawal is a whole number of ETH, because the WithdrawalsOracle rejects a report with a fractional amount.
- Ejector: a validator that a forced exit skips because of an in-flight partial withdrawal gets no new partial withdrawal in the same report. If it is the operator's only validator that can give a partial withdrawal, the operator gets no full withdrawal instead.
- Ejector: active rebalancing fixes the target stakes at its start and withdraws down to them, while an operator is at least one `EXIT_ITERATION_CHUNK` above its target. The targets count the ETH in transit that the `StakingRouter` would deposit into Curated Module v2.
- Ejector: phase 1 ranks operators by the LIP-38 target stake. A Curated Module v1 operator in a meta group keeps the group weight but no longer counts the Curated Module v2 balance, so the v1 exit order changes.
- Ejector: Curated Module v1 operators count toward their meta groups only while the `MetaRegistry` allows Curated Module v1 as an external module. A `MetaRegistry` without the module allowlist counts them always.
- Ejector: a pending consolidation counts toward the target operator's stake only if its source is a Lido validator. A consolidation from an outside validator counts after it lands, because its owner can still cancel it.
- Ejector: already requested withdrawals come from the CL pending partial withdrawals (after Gloas also those the CL already took for the next execution payload), the EIP-7002 request queue and the `TriggerableWithdrawalsBus`. A queued full withdrawal counts only if the CL processes it: the validator has no pending partials, on the CL or queued ahead of it, and is active for `SHARD_COMMITTEE_PERIOD` by the report state epoch. Otherwise the validator stays in its operator's stake. `ValidatorExitRequest` events and `EXIT_EVENTS_LOOKBACK_WINDOW_IN_SLOTS` are no longer read.
- Ejector: phase 1 predicts the ETH available by the last arrival of the requested withdrawals as LIP-38 defines it. CL rewards count only for validators the CL sweep skims (`0x01` and `0x02` at the effective-balance cap). Already requested PWRs count, capped at the balance above 32 ETH. Slashed validators count 0. The horizon no longer adds the sweep delay.

### Added
- Ejector reads `EXIT_ITERATION_CHUNK` and `ACTIVE_REBALANCING_ENABLED`, `ACTIVE_REBALANCING_RATE_LIMIT`, `ACTIVE_REBALANCING_OPERATOR_EXCESS_BP`, `ACTIVE_REBALANCING_MODULE_EXCESS_BP`, `ACTIVE_REBALANCING_GRACE_PERIOD_EPOCHS`, `ACTIVE_REBALANCING_MAX_ETH_IN_TRANSIT` from `OracleDaemonConfig`.
- Metrics `ejector_withdrawal_requests{type}` and `ejector_partial_withdrawal_gwei_amount`.

## [8.3.0](https://github.com/lidofinance/lido-oracle/releases/tag/8.3.0) - 2026-11

### Fixed
- Pending deposits with builder withdrawal credentials (`0xb0`) are no longer counted towards Lido validator balances or staking vault total value. At the Gloas fork such a deposit becomes a separate builder even when a validator already uses its pubkey, so its funds never reach the validator.

## [8.2.0](https://github.com/lidofinance/lido-oracle/releases/tag/8.2.0) - 2026-10

### Added
- `csm_0x02` oracle module for the Community Staking Module 0x02 instance. It uses the same member set as `csm` and `cm`, so the existing `MEMBER_PRIV_KEY` works. Set `STAKING_MODULE_ADDRESS` to the 0x02 module address (`CS_MODULE_0X02_ADDRESS` in `docker-compose.yml`).
- `docker-compose.yml`: `csm-0x02-oracle` service, with a Prometheus scrape target and an availability alert in `docs/monitoring/`.

## [8.1.0](https://github.com/lidofinance/lido-oracle/releases/tag/8.1.0) - 2026-09

### Execution Delegation Framework

### Added
- Execution Delegation Framework (LIP-37) support: the oracle can report through a delegation contract set by `DELEGATION_CONTRACT_ADDRESS`. The signer is resolved on every cycle from the current HashConsensus member list, so a delegate rotation is picked up without a restart. See `docs/delegation.md`.
- `MEMBER_PRIV_KEY_2` / `MEMBER_PRIV_KEY_2_FILE`: a second candidate key for soft key rotation (a plain member or a candidate delegate).
- `TELEMETRY_TX_SEND_TIMEOUT_SECONDS`: time budget for broadcasting the DataBus telemetry transaction. The send loop refreshes nonce and fee on each attempt.
- Input fingerprints: hashes of Keys API responses are logged, so members can compare inputs when report hashes diverge. See `docs/report-divergence.md`.
- Docker `HEALTHCHECK` uses a small Python probe (`src/scripts/healthcheck.py`) instead of `curl`.
- `docker-compose.yml` passes `DELEGATION_CONTRACT_ADDRESS` to all oracle services.
- `docs/oracle-eval-guide.md`.

### Fixed
- Ejector: unswept CL rewards are no longer counted twice, and only half of the deposit reserve is charged against the withdrawal queue when predicting the ETH available for finalization.
- Accounting: the active signer is re-resolved after the submit delay and before the extra data transaction is sent, so a member or delegate change during the delay is picked up (Composable Security review, L01).
- Telemetry: a DataBus transaction that is not confirmed within the timeout is no longer reported as sent. The oracle logs a warning with the tx hash and continues (L02).
- The warning for a reporting address that is not a HashConsensus member now describes the observed condition and includes the address and block hash (R02).

## [8.0.0](https://github.com/lidofinance/lido-oracle/releases/tag/8.0.0) - 2026-05

### MaxEB, Delegation, and On-chain Telemetry

### Changed
- **Accounting**: Added MaxEB (EIP-7251) support — accounting module now handles validators with increased effective balance limits introduced in Pectra. Delegation contract integration added via `DELEGATION_CONTRACT_ADDRESS`, enabling the oracle to account for delegated stake in reports.
- **Ejector**: Updated exit order iterator to support meta groups and MaxEB validator semantics. Exit queue ordering is now aware of grouped validator sets and their consolidated balances.
- **CSM / CM**: Meta group interface updated to align with new staking module contracts. Reserve-deposit logic revised to allow non-zero rebate when distribution is zero.
- **Performance sidecars**: Performance collector gains a range info endpoint and caching for `_get_last_report` to reduce redundant node calls. Epoch batch processing is more efficient with iterator-based data fetching.

### Added
- On-chain telemetry: oracles now submit lightweight telemetry reports to a Data Bus contract on startup and after each report cycle. Telemetry is fire-and-forget with deduplication by report hash and supports a separate `TELEMETRY_ACCOUNT` key.
- Filebase IPFS provider added as an alternative to Kubo/Pinata. Storacha provider removed.
- `generate-build-info` Makefile target — embeds version, branch, and commit hash into `build-info.json` for reproducible build verification.

### Fixed
- Abnormal CL rebase calculation corrected for edge cases involving overwritten slashings after a full slashings buffer cycle.

## [7.1.0 VaultOS](https://github.com/lidofinance/lido-oracle/releases/tag/7.1.0) - 2026-02

### Fixed
- APR calculation is now based on seconds elapsed, not blocks elapsed
- Support for fresh devnets

## [7.0.0 VaultOS](https://github.com/lidofinance/lido-oracle/releases/tag/7.0.0) - 2025-12

### Vaults integration into AO

### Changed
- AO changes according to [LIP-31](https://github.com/lidofinance/lido-improvement-proposals/blob/develop/LIPS/lip-31.md)

## [6.0.0](https://github.com/lidofinance/lido-oracle/releases/tag/6.0.0) - 2025-07

### Support for Triggerable Withdrawals and CSM V2

### Changed
- AO and VEBO changes according to [LIP-30](https://github.com/lidofinance/lido-improvement-proposals/blob/develop/LIPS/lip-30.md)
- CSM changes according to [LIP-29](https://github.com/lidofinance/lido-improvement-proposals/blob/develop/LIPS/lip-29.md) 

## [5.1.0](https://github.com/lidofinance/lido-oracle/releases/tag/5.1.0) - 2025-04-01

### Pectra compatibility upgrade!

### Changed
- All changes according to [LIP-27](https://github.com/lidofinance/lido-improvement-proposals/blob/develop/LIPS/lip-27.md)

## [4.1.2](https://github.com/lidofinance/lido-oracle/releases/tag/4.1.2) - 2024-02-14

### CSM Introduce! 

### Added
- New oracle module according to spec: [LIP-26](https://github.com/lidofinance/lido-improvement-proposals/blob/develop/LIPS/lip-26.md)

## [3.0.0](https://github.com/lidofinance/lido-oracle/releases/tag/3.0.0) - 2023-01-01

### **Lido v2 big upgrade. [Details!](https://blog.lido.fi/introducing-lido-v2/)**

### Added
- Withdrawals support
- Staking router support

### Changed
- Oracle split in two separate modules: ejector and accounting

## [2.6.1](https://github.com/lidofinance/lido-oracle/releases/tag/2.6.1) - 2023-04-08
### Fixed
- Correctly handle missed slot.

## [2.4.0](https://github.com/lidofinance/lido-oracle/releases/tag/2.4.0) - 2022-10-04
### Changed
- Client for Prysm node has been changed to the same as for the lighthouse node.

## [2.3.1](https://github.com/lidofinance/lido-oracle/releases/tag/2.3.0) - 2022-07-22
### Minor
- Add backoff for beacon chain failed requests. ([#0162](https://github.com/lidofinance/lido-oracle/pull/162))

## [2.3.0](https://github.com/lidofinance/lido-oracle/releases/tag/2.3.0) - 2022-07-22
### Feature
- Support MultiProvider ([#0158](https://github.com/lidofinance/lido-oracle/pull/158))
- Alternate oracles ([#0156](https://github.com/lidofinance/lido-oracle/pull/156))
- Switch to poetry ([#0153](https://github.com/lidofinance/lido-oracle/pull/153))

### Minor
- Change CD/CI ([#0155](https://github.com/lidofinance/lido-oracle/pull/155))

## [2.2.0](https://github.com/lidofinance/lido-oracle/releases/tag/2.2.0) - 2022-04-06
### Feature
- Support Kiln testnet ([#0151](https://github.com/lidofinance/lido-oracle/pull/151))

## [2.1.1](https://github.com/lidofinance/lido-oracle/releases/tag/2.1.1) - 2022-02-14
### Fixed
- Performance issue ([#0146](https://github.com/lidofinance/lido-oracle/pull/146))

## [2.1.0](https://github.com/lidofinance/lido-oracle/releases/tag/v2.1.0) - 2022-01-19
### Feature
- Changelog added ([#0141](https://github.com/lidofinance/lido-oracle/pull/141))
- Added optional prefixes for prometheus metrics ([#0131](https://github.com/lidofinance/lido-oracle/pull/131))
- Added support for EIP-1559 ([#0128](https://github.com/lidofinance/lido-oracle/pull/128))
- Added teku support ([#0135](https://github.com/lidofinance/lido-oracle/pull/135))

### Changed
- Upgrade lido-sdk library to new one to increase performance ([#0135](https://github.com/lidofinance/lido-oracle/pull/135))
- Various improves for DockerFile (added multistage, permissions, healthcheck) ([#0132](https://github.com/lidofinance/lido-oracle/pull/132))

### Fixed
- Upgrade pip in DockerFile ([#0138](https://github.com/lidofinance/lido-oracle/pull/138))
- Remove secrets from logs ([#0137](https://github.com/lidofinance/lido-oracle/pull/137))
- Fixed DockerIgnore file ([#0130](https://github.com/lidofinance/lido-oracle/pull/130))

## [2.0.0](https://github.com/lidofinance/lido-oracle/releases/tag/v2.0.0) - 2021-04-29
### Feature
- Release 2.0.0 Lido oracle
