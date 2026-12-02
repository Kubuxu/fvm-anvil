#!/usr/bin/env python3
"""Round-trip a live checkpoint via the real CLI and HTTP endpoint."""

import argparse
import contextlib
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


WRONG_MNEMONIC = "test test test test test test test test test test test junk"
INIT_CODE = "0x600b600c600039600b6000f360005460005260206000f3"


def rpc(url, method, *params):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    with urlopen(Request(url, payload.encode(), {"Content-Type": "application/json"}), timeout=2) as response:
        result = json.load(response)
    assert "error" not in result, result
    return result["result"]


def export_status_without_header(url):
    try:
        with urlopen(Request(url + "/state/export", b""), timeout=2) as response:
            return response.status
    except HTTPError as error:
        with error:
            return error.code


@contextlib.contextmanager
def node(binary, bundle, *args):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryFile() as logs:
        process = subprocess.Popen([binary, "--port", str(port), "--actor-bundle", bundle, *args], stderr=logs)
        try:
            for _ in range(150):
                if process.poll() is not None:
                    break
                try:
                    rpc(url, "eth_chainId")
                    break
                except URLError:
                    time.sleep(0.1)
            else:
                raise AssertionError("node did not become ready")
            assert process.poll() is None, "node exited before readiness"
            yield url
        except BaseException:
            logs.seek(0)
            print(logs.read().decode(errors="replace"))
            raise
        finally:
            process.terminate()
            process.wait(timeout=10)


def cast(url, key, *args):
    result = subprocess.run(
        ["cast", "send", "--rpc-url", url, "--private-key", key, "--json", *args],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr.replace(key.removeprefix("0x"), "[redacted]")
    return json.loads(result.stdout)


def export(binary, url, path, *, check=True):
    return subprocess.run([binary, "export-state", "--rpc-url", url, "--output", path], check=check)


def current_root(url):
    return rpc(url, "filecoin_getStateRoots")["current"]


def word(value):
    return f"0x{value:064x}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=Path("target/debug/fvm-anvil"))
    parser.add_argument("--actor-bundle", required=True, type=Path, help="Compatible v18 actor CAR (NV28).")
    args = parser.parse_args()
    binary = args.binary.resolve()
    bundle = args.actor_bundle.resolve()

    with tempfile.TemporaryDirectory() as directory:
        seed = Path(directory) / "seed.car.zst"
        saved = Path(directory) / "saved.car.zst"
        genesis_config = Path(directory) / "genesis.json"
        walletless_config = Path(directory) / "walletless.json"
        restored_config = Path(directory) / "restored.json"
        wallet_args = ("--accounts", "7", "--derivation-path", "m/44'/60'/0'/1")
        with node(
            binary, bundle,
            "--network-version", "28",
            "--chain-id", "4242",
            "--gas-limit", "8000000000",
            "--block-base-fee-per-gas", "12345",
            "--timestamp", "1000",
            "--quiet", "--config-out", genesis_config, "--mnemonic-random", *wallet_args,
        ) as url:
            assert export_status_without_header(url) == 403
            genesis = json.loads(genesis_config.read_text())
            assert len(genesis["private_keys"]) == 7
            key = genesis["private_keys"][0]
            sender = genesis["available_accounts"][0]
            deployment = cast(url, key, "--create", INIT_CODE)
            assert int(deployment["status"], 16) == 1, deployment
            contract = deployment["contractAddress"]
            tx_hash = deployment["transactionHash"]
            assert rpc(url, "anvil_setStorageAt", contract, "0x0", word(41))
            seeded_root = current_root(url)
            export(binary, url, seed)

        with node(binary, bundle, "--state", seed, "--config-out", walletless_config) as url:
            walletless = json.loads(walletless_config.read_text())
            assert walletless["available_accounts"] == genesis["available_accounts"]
            assert walletless["private_keys"] == []
            assert "wallet" not in walletless
            assert current_root(url) == seeded_root
            assert rpc(url, "eth_call", {"to": contract, "data": "0x"}, "latest") == word(41)
            assert rpc(url, "eth_getTransactionReceipt", tx_hash) is None
            assert rpc(url, "anvil_setStorageAt", contract, "0x0", word(99))
            rpc(url, "anvil_setBalance", sender, "0x100000000000000000")
            rpc(url, "anvil_setNonce", sender, "0x7")
            root = current_root(url)
            assert root != seeded_root
            head = rpc(url, "eth_getBlockByNumber", "latest", False)
            accounts = rpc(url, "eth_accounts")
            export(binary, url, saved)
            assert export(binary, url, saved, check=False).returncode != 0

        seed.unlink()
        mnemonic = genesis["wallet"]["mnemonic"]
        rejected_config = Path(directory) / "rejected.json"
        for options, message in (
            ((*wallet_args, "--mnemonic", WRONG_MNEMONIC), "is not in the checkpoint"),
            (("--accounts", "7", "--mnemonic", mnemonic), "is not in the checkpoint"),
            (("--accounts", "0", "--mnemonic", mnemonic), "--accounts must be between"),
            (("--accounts", "8", "--mnemonic", mnemonic), "--accounts must be between"),
        ):
            rejected = subprocess.run(
                [binary, "--actor-bundle", bundle, "--state", saved,
                 "--config-out", rejected_config, *options],
                capture_output=True, timeout=10,
            )
            assert rejected.returncode != 0
            assert message.encode() in rejected.stderr
            assert not rejected_config.exists()

        with node(
            binary, bundle,
            "--state", saved, "--quiet", "--config-out", restored_config,
            "--mnemonic", mnemonic, *wallet_args,
        ) as url:
            config = json.loads(restored_config.read_text())
            assert config["available_accounts"] == genesis["available_accounts"]
            assert config["private_keys"] == genesis["private_keys"], "restored keys differ"
            assert config["wallet"] == genesis["wallet"], "restored wallet metadata differs"
            assert current_root(url) == root
            assert rpc(url, "eth_chainId") == hex(4242)
            assert rpc(url, "eth_accounts") == accounts
            restored = rpc(url, "eth_getBlockByNumber", "latest", False)
            for key in ("number", "timestamp", "gasLimit", "baseFeePerGas"):
                assert restored[key] == head[key], key
            assert rpc(url, "eth_call", {"to": contract, "data": "0x"}, "latest") == word(99)
            assert rpc(url, "eth_getBalance", sender, "latest") == "0x100000000000000000"
            assert rpc(url, "eth_getTransactionCount", sender, "latest") == "0x7"
            receipt = cast(url, config["private_keys"][0], contract)
            assert int(receipt["status"], 16) == 1, receipt
            assert rpc(url, "eth_getTransactionCount", sender, "latest") == "0x8"
    print("checkpoint acceptance passed")


if __name__ == "__main__":
    main()
