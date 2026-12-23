<p align="center">
  <img src="docs/assets/banner.svg" alt="chainlab: your nodes in, one policy gate, an index and an API out" width="100%">
</p>

<p align="center">
  <a href="https://github.com/simomistralii/chainlab/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/simomistralii/chainlab/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/simomistralii/chainlab/actions/workflows/codeql.yml"><img alt="CodeQL" src="https://github.com/simomistralii/chainlab/actions/workflows/codeql.yml/badge.svg"></a>
  <img alt="Python 3.10 to 3.14" src="https://img.shields.io/badge/python-3.10%20%E2%80%93%203.14-3776ab">
  <img alt="Runtime dependencies: none" src="https://img.shields.io/badge/runtime%20deps-0-34d399">
  <img alt="Hosted RPC and explorers: refused" src="https://img.shields.io/badge/hosted%20RPC%20%26%20explorers-refused-fb7185">
  <img alt="Typed: mypy clean" src="https://img.shields.io/badge/typing-mypy%20clean-2a6db2">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#the-rule-enforced-in-code">The rule</a> ·
  <a href="#what-it-does">What it does</a> ·
  <a href="#how-a-request-travels">Architecture</a> ·
  <a href="#performance">Performance</a> ·
  <a href="#what-was-verified-and-what-was-not">Verification</a> ·
  <a href="#security-and-the-honest-limits">Limits</a>
</p>

# chainlab

A self-hosted, multi-chain platform for reading, indexing and signing on
Bitcoin, Ethereum, BNB Smart Chain, Solana and more, through **nodes you run
yourself**. No explorers. No hosted RPC providers. No paid services. No
telemetry. Every number chainlab shows you came from a node on your machine,
and the code that fetched it is the code in this repository.

```console
$ chainlab status
chain     height  endpoint         network   state
ethereum  2       127.0.0.1:8545   devnet    ok
bnb               127.0.0.1:8546   devnet    node not running
bitcoin   207     127.0.0.1:18443  regtest   ok
litecoin          127.0.0.1:9332   mainnet   node not running
dogecoin          127.0.0.1:22555  mainnet   node not running
cosmos            127.0.0.1:1317   mainnet   node not running
solana            127.0.0.1:8899   localnet  node not running
```

| | |
| --- | --- |
| **Chains** | Bitcoin, Litecoin, Dogecoin, Ethereum, BNB Smart Chain, Solana, Cosmos Hub, and any EVM chain you declare in the config (Polygon, Arbitrum, Base, Optimism ship as examples) |
| **Talks to** | your nodes only: loopback by default, your LAN with `allow_nonlocal`, never a hosted provider or explorer |
| **Gives you** | a CLI where every command takes `--json`, a SQLite index with reorg repair, a REST API and a three-file dashboard |
| **Signs with** | its own pure-Python secp256k1 (RFC 6979) and ed25519, checked against published vectors |
| **Depends on** | nothing at runtime: the standard library only |
| **Tested by** | 473 tests with sockets blocked, a live devnet job on every push, CodeQL |

## Quick start

Two ways to get nodes. Both are free software; neither is free infrastructure
(see [Costs](#costs-what-free-actually-means)).

### With Docker Compose

```bash
git clone https://github.com/simomistralii/chainlab
cd chainlab
docker compose up -d bitcoind evm-devnet      # regtest + a devnet EVM chain
docker compose --profile bnb --profile solana up -d   # optional, heavy
pip install -e .
chainlab doctor
chainlab serve                                 # dashboard on http://127.0.0.1:8080
```

### Without Docker

Install the node software yourself and point chainlab at it:

```bash
# Bitcoin regtest
bitcoind -regtest -datadir=/tmp/btcreg -txindex=1 -rpcuser=dev -rpcpassword=dev -daemon

# An EVM devnet (Foundry)
anvil --port 8545 --chain-id 31337 &

# A Solana validator
solana-test-validator --reset --quiet &

pip install -e .
chainlab doctor
```

`chainlab doctor` asks each configured endpoint for its height and reports the
policy decision for each one, so a misconfigured endpoint is obvious before you
run anything else.

## The rule, enforced in code

Three constraints from the project's specification are not documentation
promises; they are checked before every request:

1. **No explorers.** etherscan, bscscan, solscan, blockchair, mempool.space,
   blockstream.info, blockscout and friends are refused by name.
2. **No hosted RPC.** infura, alchemy, quicknode, moralis, chainstack, ankr,
   publicnode, llamarpc, helius and the rest are refused by name.
3. **Only your nodes.** Anything that is not `127.0.0.1`, `localhost` or `::1`
   is refused unless that chain's config sets `allow_nonlocal`, for a node you
   run on another box in your own network.

The refusal happens in `src/chainlab/rpc.py` before a socket opens, and it
cannot be waved through: the provider list is checked even when
`allow_nonlocal` is on. `tests/test_no_third_party.py` asserts that no other
module in the package so much as mentions those names, and CI fails if one
appears.

```
$ chainlab balance --chain ethereum --address 0xf39F... --config bad.json
refused: endpoint 'https://mainnet.infura.io/v3/...' is a hosted blockchain API
or explorer (infura.io). chainlab talks only to nodes you run yourself.
```

<p align="center">
  <img src="docs/assets/policy.svg" alt="The endpoint policy run on ten URLs, with allow_nonlocal off and on" width="100%">
</p>

Each cell in that table is `check_endpoint` run on the URL when the figure was
drawn (`tools/figures.py`), so the picture cannot drift from the code: a test
redraws it and fails if it changed.

## Several endpoints, fallback and quorum

One node can be down, behind, or lying. A chain can therefore list several
endpoints, and chainlab uses them:

```json
{
  "chains": {
    "ethereum": {
      "endpoints": ["http://127.0.0.1:8545", "http://10.0.0.5:8545"],
      "allow_nonlocal": true
    }
  }
}
```

They are tried in the order written. The first one that answers wins, and the
answer carries its provenance: which endpoint answered, which were tried
before it, how long each took, and why each one failed.

```python
from chainlab.config import load_config
from chainlab.endpoints import client_for, quorum_call

client = client_for(load_config("chainlab.json").chain("ethereum"), chain="ethereum")
client.call("eth_blockNumber")
print(client.provenance())
# {'chain': 'ethereum', 'endpoints': ['127.0.0.1:8545', '10.0.0.5:8545'],
#  'answered_by': '127.0.0.1:8545',
#  'attempts': [{'endpoint': '127.0.0.1:8545', 'ok': True, 'ms': 3}]}
```

**Quorum** asks every endpoint the same read-only question at once and compares
the answers, which is how a node that is stale or censoring stops being
invisible:

```python
from chainlab.endpoints import build_clients, quorum_call

clients = build_clients(config.chain("ethereum"))
print(quorum_call("ethereum", "eth_blockNumber", clients=clients).as_dict())
# {'agree': False, 'answered': 2,
#  'groups': {'9f1c3d2a…': ['127.0.0.1:8545'], '3ab7e0c1…': ['10.0.0.5:8545']}, …}
```

`agree` is `True` when every endpoint that answered returned the same value,
`False` when they split, and `None` when fewer than two answered, because one
answer is not a comparison. Quorum mode is read-only by construction: a method
that could change the chain (`eth_sendRawTransaction`, `sendrawtransaction`,
`sendTransaction`) is refused before a socket opens.

The endpoint policy applies to every URL in the list, not only the first: a
hosted provider anywhere in it is refused by name.

## What it does

| | Bitcoin | Ethereum | BNB Chain | Solana |
| --- | --- | --- | --- | --- |
| block height, blocks | yes | yes | yes | yes (slots) |
| transactions | yes (`txindex=1`) | yes | yes | yes |
| balance | yes (`scantxoutset`) | yes | yes | yes |
| address history | local indexer | local indexer | local indexer | node signature index |
| read-only calls | script decode | `eth_call` | `eth_call` | `simulateTransaction` |
| contract logs / events | n/a | yes | yes | program logs |
| broadcast | `sendrawtransaction` | `eth_sendRawTransaction` | same | `sendTransaction` |
| local signing | secp256k1, BIP143 | secp256k1, EIP-155/1559 | same | ed25519 |
| smart contracts | **Bitcoin Script only** | Solidity | Solidity | programs, not EVM contracts |

Bitcoin does not have general Turing-complete smart contracts, and this project
does not pretend otherwise: what it gives you is raw transactions and Bitcoin
Script, decoded and classified. Solana has programs, not EVM contracts; the
adapter speaks program instructions, and deploying a program uses the Solana
CLI. Ethereum and BNB Chain share one adapter because they speak the same
JSON-RPC, and any other EVM chain joins them with a config entry.

<p align="center">
  <img src="docs/assets/capabilities.svg" alt="What each adapter does, read from its capabilities()" width="100%">
</p>

## How a request travels

<p align="center">
  <img src="docs/assets/pipeline.svg" alt="From the command, through the config and the endpoint policy, to an adapter and your node, and into the SQLite index" width="100%">
</p>

```
your machine
├── nodes you run            bitcoind · anvil/geth · BSC node · solana-test-validator · gaiad
├── chainlab
│   ├── endpoint policy      local only, no hosted providers, no explorers, no redirects
│   ├── adapters             evm · bitcoin · solana · cosmos  (one interface, chosen by kind)
│   ├── indexer → SQLite     blocks, transactions, outputs, logs, token transfers, reorgs
│   ├── tokens               ERC-20 · ERC-721 · ERC-1155 · SPL, with a registry
│   ├── analysis             address activity, balance history, daily counts, events
│   ├── contract toolkit     deploy · call · events (EVM), invoke (Solana)
│   ├── local signing        secp256k1 (RFC 6979) · ed25519, pure Python
│   ├── REST API             127.0.0.1:8080
│   └── dashboard            three static files, no CDN, no build step
└── chainlab.sqlite3         your index, on your disk
```

[ARCHITECTURE.md](ARCHITECTURE.md) has the design reasoning.

## The index and the analysis

```bash
chainlab index run --chain bitcoin --limit 200
chainlab analysis overview  --chain bitcoin
chainlab analysis address   --chain bitcoin --address bcrt1q...
chainlab analysis tx-counts --chain ethereum
# CSV also supports top and address (one direction column for sent and received).
chainlab analysis tx-counts --chain ethereum --csv
chainlab analysis tokens    --chain ethereum
chainlab analysis events    --chain ethereum --address 0x...
```

The schema is in `src/chainlab/indexer/schema.sql`: blocks, transactions,
per-output rows, addresses, balance snapshots, ERC-20 style transfers, contract
logs. Amounts are stored as exact integer strings, because wei-scale totals do
not fit in SQLite's 64-bit integers. Re-indexing is idempotent, and a reorg at
the tip replaces the block whose hash changed.

## API and dashboard

`chainlab serve` starts a REST API and the dashboard on `127.0.0.1:8080`
(never `0.0.0.0` by default). The dashboard shows each chain's height, the
endpoint it came from, and a lookup box for balances, blocks, transactions and
indexed activity.

![the dashboard](docs/dashboard.png)

Endpoints are listed in [docs/api.md](docs/api.md). The routing function is
tested without opening a socket, and the end-to-end tests start the real server
on 127.0.0.1 and ask it over HTTP, including the requests it must refuse: a
foreign `Host` header (DNS rebinding), a cross-site POST, a malformed number.

## Performance

Everything chainlab hashes and signs is its own Python: auditable in an
afternoon, and slow next to a C library. Here is how slow, measured by
`tools/bench.py` and drawn from `docs/assets/bench.json`:

<p align="center">
  <img src="docs/assets/bench.svg" alt="Median time per call for chainlab's hashing, encoding and signing" width="100%">
</p>

A few milliseconds per signature is nothing for a devnet or for signing your own
transactions by hand. It is the wrong tool for signing thousands a second, and
the [limits](#security-and-the-honest-limits) say why it is also the wrong tool
for a valuable key on a shared machine.

## Costs: what "free" actually means

Free here means **free software**. Running the nodes is not free, and a
platform that told you otherwise would be lying to you. The numbers below are
the shape of it; [docs/hardware.md](docs/hardware.md) has the detail and the
per-chain reasoning.

| Chain | Disk for a full node | Sync time | What it costs you |
| --- | --- | --- | --- |
| Bitcoin | ~700 GB (pruned node: ~10 GB) | 1–3 days | bandwidth, electricity, an SSD |
| Ethereum (execution + consensus) | ~1.5 TB and growing | 2–5 days | a fast NVMe, 16 GB+ RAM, constant bandwidth |
| BNB Smart Chain | ~1.5 TB (full), ~200 GB (snap) | 1–3 days | same order as Ethereum |
| Solana | ~300 GB+ (validator) | hours to days | 16 GB+ RAM, fast disk, sustained bandwidth |

The dashboard, the indexer, the API and the devnets cost almost nothing: anvil,
regtest and localnet fit in a few hundred megabytes, which is why they are the
default. Switching to a mainnet node is a config change and a much larger
machine, not a different code path. See [docs/mainnet.md](docs/mainnet.md).

## What was verified, and what was not

This project was built on a machine with **no Docker** and **no synced
mainnet node**. Rather than describe everything as if it were tested, here is
the split.

| Claim | How it was checked |
| --- | --- |
| EVM adapter: height, blocks, transactions, balance, `eth_call`, logs | against a real **anvil devnet**, responses recorded into `tests/fixtures/ethereum/` |
| Deploy and call a Solidity contract | deployed `Counter` to that devnet with a hand-signed EIP-1559 transaction, read `count()` back, incremented it, decoded the event |
| Bitcoin adapter: height, blocks, transactions, balance, UTXOs | against a real **bitcoind regtest**, responses recorded into `tests/fixtures/bitcoin/` |
| Bitcoin signing and broadcast | built and signed a P2WPKH spend with chainlab's own code, the node accepted it, txid matched |
| Solana message + signature bytes | byte-identical to `solders` (not a dependency) for the same inputs |
| Solana adapter parsing and normalisation | against **recorded JSON-RPC shapes**; no validator ran here (1 GB of RAM), so these fixtures are written, not captured, and the file says so |
| Indexer, analysis queries, API routes, CLI | 473 tests with sockets blocked; the end-to-end ones run the real command and the real server against a node on 127.0.0.1 that replays the recorded devnet and regtest responses |
| Cosmos adapter | REST gateway paths for height, block, balances, transaction and module queries, tested against the documented shapes; no gaiad ran here, and signing/broadcasting is refused with a reason |
| Cardano | **not implemented.** A cardano-node speaks Ouroboros over a local socket, not HTTP, and the convenient alternatives are hosted services this project refuses. The kind is rejected at load time rather than stubbed |
| Bitcoin-family chains by parameters | Litecoin and Dogecoin addresses built and decoded with their own version bytes and bech32 prefix, and a Bitcoin address refused on them (`tests/test_bitcoin_family.py`). No litecoind or dogecoind ran here, and `docs/bitcoin-family.md` says so |
| Adding an EVM chain needs no code | a chain declared only in `chain_specs` gets an adapter, appears in the API and CLI, and its name appears nowhere in `src/` (asserted by `tests/test_chain_config.py`); the Polygon/Arbitrum/Base/Optimism entries ship in `examples/chains.evm.json` |
| ERC-20, ERC-721, ERC-1155 in the index | three real contracts deployed to anvil, transfers decoded from their logs, registry filled by asking each contract with ERC-165 (`scripts/devnet_lifecycle.py`) |
| NFT + marketplace lifecycle | mint to the cap, list, buy, cancel on anvil, with the creator royalty, the platform fee and the seller proceeds checked to the wei, and every failure path asserted by revert string |
| Deployed code matches the artifacts | `scripts/verify_contracts.py`: runtime bytecode compared with immutable slots masked, plus the constructor state read back. Not source verification, and it says so |
| SPL token transfers | parsed from the documented `jsonParsed` instruction shapes and tested against those; no validator ran here, and a bare `transfer` (no mint in the instruction) is skipped rather than filed under an empty token |
| Reorg detection and repair | a real `evm_revert` reorg on anvil and a real `invalidateblock` reorg on regtest, both corrected: orphaned rows deleted, replacement rows indexed, one reorg event each (`scripts/live_reorg_check.py`) |
| Finality | read from the node where it exposes it (`finalized` block tag, `finalized` commitment), otherwise height minus the chain's finality depth; the regtest run reported a finalized height 5 blocks behind the tip |
| Crypto and transaction encoders | published vectors: EIP-155, BIP143, RFC 8032, BIP-173, BIP-350, Keccak, RIPEMD-160, RLP (`chainlab selftest`) |
| ABI codec | 6,000 random cases encoded and decoded against `eth_abi`, no differences, plus 3,000 corrupted inputs that must fail cleanly (review of 2026-12-20; `eth_abi` is not a dependency) |
| Solana message compiler | 2,000 random multi-instruction messages byte-identical to `solders` (same review; not a dependency) |
| `docker compose up` | **not run here.** The compose file is validated as YAML and every service has a health check, but no Docker exists on the build machine, so it is documented, not proven |
| A mainnet node | **not run here.** The code path is the same; the machine is not. `docs/mainnet.md` has the step-by-step runbook for someone who has one, and says which numbers are ranges rather than measurements |
| The devnet CI job | runs on every push: it starts anvil and bitcoind regtest with `scripts/devnets.sh` and runs the five live scripts. Green on `d5acf6d`; the first two runs failed at the reorg step for node-state reasons that are fixed and documented in `docs/ci.md` |

`docs/verification.md` records the exact commands and the outputs of every
live run, so you can repeat them. The example contracts under `contracts/`
are **unaudited teaching code, devnet only**: read
[contracts/README.md](contracts/README.md) before doing anything with them.

<details>
<summary><b>Every command</b></summary>

```bash
chainlab chains                          # configured chains and endpoints
chainlab doctor                          # reachability and policy, per chain
chainlab status                          # block height from each node
chainlab balance  --chain ethereum --address 0x...
chainlab block    --chain bitcoin  --height 206
chainlab tx       --chain solana   --txid <signature>
chainlab history  --chain solana   --address <pubkey>
chainlab call     --chain ethereum --to 0x... --data 0x...
chainlab script   --target bcrt1q...     # Bitcoin script decode, not a contract call
chainlab keys generate --kind evm        # development key, warning included
chainlab index run    --chain ethereum --limit 50
chainlab analysis address --chain ethereum --address 0x...
chainlab analysis tokens  --chain ethereum
chainlab serve                            # API + dashboard
chainlab selftest                         # published vectors, offline
```

Every command takes `--json`.

</details>

<details>
<summary><b>Deploying and calling a contract (EVM)</b></summary>

```bash
# compile with Foundry (free software, not a chainlab dependency)
chainlab contracts build --dir examples/contracts     # runs `forge build` for you

python - <<'PY'
from chainlab.adapters.evm import EvmAdapter
from chainlab.chains import get_chain_spec
from chainlab.config import ChainConfig
from chainlab.contracts import evm as contracts

adapter = EvmAdapter.from_config(get_chain_spec("ethereum"),
                                 ChainConfig(key="ethereum", endpoint="http://127.0.0.1:8545"))
artifact = contracts.ContractArtifact.load("examples/contracts/out/Counter.sol/Counter.json")
deployed = contracts.deploy(adapter, int("<dev key>", 16), artifact, args=[7])
print(deployed["contract_address"])
print(contracts.call(adapter, deployed["contract_address"], "count()"))   # 7
contracts.send(adapter, int("<dev key>", 16), deployed["contract_address"], "increment()")
print(contracts.call(adapter, deployed["contract_address"], "count()"))   # 8
print(contracts.events(adapter, deployed["contract_address"], "Incremented(address,uint256)"))
PY
```

This exact flow is what `scripts/live_evm_check.py` runs against a real devnet.

</details>

<details>
<summary><b>Solana programs</b></summary>

Programs are deployed with the Solana CLI (the BPF loader deploy is not
reimplemented), and invoked through chainlab:

```bash
solana program deploy target/deploy/chainlab_example.so \
  --url http://127.0.0.1:8899 --keypair ~/.config/solana/id.json

chainlab call --chain solana --to <program id> --data <hex instruction data>
```

`examples/solana/` has a minimal program and the exact steps. The read-only
call path uses `simulateTransaction` with signature verification off, which is
how a program's logs and return data are read without sending anything.

</details>

## Example contracts

`contracts/` holds five small Solidity contracts (ERC-20, ERC-721 with
metadata and an EIP-2981 royalty, ERC-1155, a fixed-price sale, and a
marketplace with royalties and a capped fee) and the scripts that deploy,
drive and verify them on a devnet.

**They are unaudited teaching contracts.** Not audited, not upgradeable, not
deployed to any mainnet by this project, and not something to sell anything
with. A bug in a contract that holds value is somebody else's money, and a real
launch needs an independent audit and legal advice first.
[contracts/README.md](contracts/README.md) says all of it, and what the flow
does and does not prove.

```bash
anvil --port 8545 --chain-id 31337 &
python scripts/devnet_lifecycle.py   # 51 checks: mint, list, buy, cancel, failures
python scripts/verify_contracts.py   # deployed code against the artifacts
```

## Testing

```bash
pip install -e ".[dev]"
python -m pytest          # 473 tests, no internet in any of them
chainlab selftest         # 16 published vectors, no node needed
python tools/figures.py --check
ruff check src tests scripts tools
mypy
```

The suite never touches the internet: `tests/conftest.py` replaces
`socket.connect` with a function that raises, so a test that tries to reach out
fails loudly instead of silently depending on a network. The adapter tests
replay responses recorded from the live devnet and regtest runs.

The end-to-end tests (`tests/test_e2e.py`) go further: they start the real
`chainlab` command in a fresh process, from a directory outside the repository,
against a node on 127.0.0.1 that replays those recordings over HTTP. That covers
the config file, the endpoint policy, the HTTP client, the adapters, the index,
the server and the exit codes for bad input, and CI runs them again against the
installed wheel. Every `chainlab` command in this README is parsed by the real
argument parser too, so the docs cannot drift from the CLI.

The figures above are drawn by `tools/figures.py` from the code itself (the
chain specs, the denylist, each adapter's `capabilities()`, the index schema
and the benchmark file), and `tests/test_figures.py` fails if a committed
figure no longer matches.

## Security and the honest limits

- **Development keys only.** `chainlab keys generate` makes keys for devnets.
  The warning is printed with the key, every time. Do not put real funds on
  them.
- **The crypto is not constant time.** Pure-Python secp256k1 and ed25519 are
  correct against published vectors, but they are not hardened against timing
  attacks. Signing a mainnet transaction with a valuable key on a shared
  machine is outside what this project promises.
- **The indexer is not a consensus system.** It trusts your node. If your node
  is wrong, the index is wrong.
- **`scantxoutset` is slow.** Bitcoin address balances scan the whole UTXO set.
  Exact, and minutes on mainnet.
- **The API has no authentication** because it binds to loopback. It answers
  only requests addressed to a loopback name (a web page that rebinds its own
  domain to 127.0.0.1 gets HTTP 421), refuses POSTs from another site's page,
  and sends a strict Content-Security-Policy. If you put it behind a proxy, add
  authentication yourself.
- **Requests go only where the config says.** The client follows no redirects
  and ignores `HTTP(S)_PROXY`, so a node's RPC password cannot be carried to a
  host the endpoint policy never checked.

Found a security problem? See [SECURITY.md](SECURITY.md).

## Licence

MIT. Every dependency is free software; there are no runtime dependencies at
all.
