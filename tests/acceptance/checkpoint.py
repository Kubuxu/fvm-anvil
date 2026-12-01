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


SENDER = "0xf39fd6e51aad88f6f4ce6ab8827279cfffb92266"
KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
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


def cast(url, *args):
    return subprocess.check_output(
        ["cast", "send", "--rpc-url", url, "--private-key", KEY, "--json", *args], text=True,
    ).strip()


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
        with node(
            binary, bundle,
            "--network-version", "28",
            "--chain-id", "4242",
            "--gas-limit", "8000000000",
            "--block-base-fee-per-gas", "12345",
            "--timestamp", "1000",
        ) as url:
            assert export_status_without_header(url) == 403
            deployment = json.loads(cast(url, "--create", INIT_CODE))
            assert int(deployment["status"], 16) == 1, deployment
            contract = deployment["contractAddress"]
            tx_hash = deployment["transactionHash"]
            assert rpc(url, "anvil_setStorageAt", contract, "0x0", word(41))
            seeded_root = current_root(url)
            export(binary, url, seed)

        with node(binary, bundle, "--state", seed) as url:
            assert current_root(url) == seeded_root
            assert rpc(url, "eth_call", {"to": contract, "data": "0x"}, "latest") == word(41)
            assert rpc(url, "eth_getTransactionReceipt", tx_hash) is None
            assert rpc(url, "anvil_setStorageAt", contract, "0x0", word(99))
            rpc(url, "anvil_setBalance", SENDER, "0x100000000000000000")
            rpc(url, "anvil_setNonce", SENDER, "0x7")
            root = current_root(url)
            assert root != seeded_root
            head = rpc(url, "eth_getBlockByNumber", "latest", False)
            accounts = rpc(url, "eth_accounts")
            export(binary, url, saved)
            assert export(binary, url, saved, check=False).returncode != 0

        seed.unlink()
        with node(binary, bundle, "--state", saved) as url:
            assert current_root(url) == root
            assert rpc(url, "eth_chainId") == hex(4242)
            assert rpc(url, "eth_accounts") == accounts
            restored = rpc(url, "eth_getBlockByNumber", "latest", False)
            for key in ("number", "timestamp", "gasLimit", "baseFeePerGas"):
                assert restored[key] == head[key], key
            assert rpc(url, "eth_call", {"to": contract, "data": "0x"}, "latest") == word(99)
            assert rpc(url, "eth_getBalance", SENDER, "latest") == "0x100000000000000000"
            assert rpc(url, "eth_getTransactionCount", SENDER, "latest") == "0x7"
            receipt = json.loads(cast(url, contract))
            assert int(receipt["status"], 16) == 1, receipt
            assert rpc(url, "eth_getTransactionCount", SENDER, "latest") == "0x8"
    print("checkpoint acceptance passed")


if __name__ == "__main__":
    main()
