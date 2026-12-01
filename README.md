# fvm-anvil

`fvm-anvil` is a local development node for Filecoin smart contracts. Deploy and
call contracts with Foundry over Ethereum JSON-RPC, but execute them with
`ref-fvm` and Filecoin's builtin actors. The `gasUsed` in a receipt is Filecoin
gas, not Ethereum gas measured by `revm`.

## Run a local node

From the repository root, build with the [pinned Rust toolchain](rust-toolchain.toml)
and leave the node running:

```bash
cargo build --release -p fvm-anvil
target/release/fvm-anvil
```

By default the node listens at `http://127.0.0.1:8545`, uses chain ID `31337`,
and funds ten development accounts with 10,000 FIL each. It downloads and
verifies the official builtin actor bundle if it isn't cached. Keep the node
on a trusted interface and never use its default keys on a public network.

## Deploy a contract and inspect its gas

In a second terminal at the repository root, use [Foundry](https://getfoundry.sh/)
(`forge` and `cast`) and `jq`. Deploy the repository's example contract with an
initial value of `41`, signing locally with the first development key from the
node's startup banner:

```bash
RPC_URL=http://127.0.0.1:8545
read -rsp 'First development private key: ' DEV_KEY
printf '\n'

CONTRACT=$(forge create --root tests/acceptance --broadcast --json \
  --rpc-url "$RPC_URL" --private-key "$DEV_KEY" \
  src/NarrowSlice.sol:NarrowSlice --constructor-args 41 | jq -er '.deployedTo')
cast call "$CONTRACT" 'value()(uint256)' --rpc-url "$RPC_URL"  # 41
```

Take an in-memory snapshot, change the value, and inspect the mined transaction:

```bash
SNAPSHOT=$(cast rpc --rpc-url "$RPC_URL" anvil_snapshot | jq -er '.')
TX=$(cast send "$CONTRACT" 'setValue(uint256)' 99 --async \
  --rpc-url "$RPC_URL" --private-key "$DEV_KEY")

cast receipt "$TX" --rpc-url "$RPC_URL"
cast rpc --rpc-url "$RPC_URL" filecoin_getGasBreakdown "$TX"
cast rpc --rpc-url "$RPC_URL" filecoin_getGasTrace "$TX"
```

The receipt shows gas used and emitted logs. The breakdown shows fees, burns, and
refunds; the trace shows nested actor calls and FVM gas charges in milligas.
Revert after inspecting the transaction; this also removes its receipt and gas
diagnostics from the local chain:

```bash
cast rpc --rpc-url "$RPC_URL" anvil_revert "$SNAPSHOT"
cast call "$CONTRACT" 'value()(uint256)' --rpc-url "$RPC_URL"  # 41
```

## Save state across restarts

An in-memory snapshot disappears when the node stops. To keep the current
state, export a checkpoint from your client terminal:

```bash
target/release/fvm-anvil export-state --rpc-url "$RPC_URL" --output app.car.zst
```

Start a second node in another terminal:

```bash
target/release/fvm-anvil --state app.car.zst --port 8546
```

Back in the client terminal, read the contract from the restored node:

```bash
cast call "$CONTRACT" 'value()(uint256)' --rpc-url http://127.0.0.1:8546  # 41
```

Checkpoints preserve contracts, storage, balances, and nonces, not transaction
history or wallet keys. Keep the original signing credentials to send
transactions after restore. See [live checkpoint requirements](docs/press.md#exporting-a-running-node).

## More workflows

- **Control blocks and test state.** Mine on demand with `--no-mining` and
  `anvil_mine`, or produce timed blocks with `--block-time`. Set balances,
  nonces, code, storage, and supported ERC-20 balances or allowances through
  the [implemented Anvil RPC methods](docs/design.md#implemented-rpc-compatibility).
- **Test against a mainnet deployment.** Use [Press](docs/press.md) to extract
  selected contracts and their dependencies from a ForestCAR snapshot, optionally
  patch state with a [recipe](docs/press-recipes.md), and start the node with
  `--state`. Match the archive's [network version and actor bundle](docs/design.md#versions-and-default-environment).
- **Run Curio PDP locally.** Follow the [Curio/FWSS guide](tests/curio/README.md)
  to deploy a fresh stack, ingest a piece, and submit a proof. Curio uses native
  Filecoin RPC and WebSocket head notifications alongside Ethereum RPC. See the
  [tested compatibility boundary](docs/curio-pdp-compatibility.md).
  For historical imported-state gas comparisons, see the [FWSS benchmark](benchmarks/fwss/README.md).

This is not a full Anvil or Lotus replacement: no Forge cheatcodes, remote-chain
forking, opcode-level Geth traces, Filecoin consensus, PoRep, or PoSt. Use
`target/release/fvm-anvil --help` for CLI options, or see the [design reference](docs/design.md),
[roadmap](docs/roadmap.md), and [contributor commands](AGENTS.md#commands-and-prerequisites).

## License

Licensed under either the [Apache License, Version 2.0](LICENSE-APACHE) or the
[MIT License](LICENSE-MIT), at your option.
