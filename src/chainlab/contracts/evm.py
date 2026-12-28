"""Deploy and call Solidity contracts on a local EVM devnet.

Compilation is not reimplemented here. Point this module at the artifact that
`forge build` or `solc --combined-json` produced, and it will encode the
constructor, sign the deployment with a development key, broadcast it to your
node, wait for the receipt and hand back the contract address.

The ABI codec covers the elementary types (uintN, intN, address, bool, bytesN,
bytes, string) and arrays of them, fixed and dynamic, nested to any depth.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chainlab.adapters.evm import EvmAdapter
from chainlab.crypto import rlp, secp256k1
from chainlab.crypto.keccak import keccak_256
from chainlab.errors import CapabilityError, ValidationError
from chainlab.tx.evm_tx import DynamicFeeTransaction, LegacyTransaction, address_to_bytes

GWEI = 10**9


def selector(signature: str) -> bytes:
    return keccak_256(signature.encode("ascii"))[:4]


def topic(signature: str) -> str:
    return "0x" + keccak_256(signature.encode("ascii")).hex()


def _pad(word: bytes) -> bytes:
    return word.rjust(32, b"\x00")


# -- ABI types ----------------------------------------------------------------
#
# The codec follows the Solidity ABI specification for the elementary types
# (uintN, intN, address, bool, bytesN, bytes, string) and for arrays of them,
# fixed (T[k]) and dynamic (T[]), nested to any depth. Tuples are not parsed
# from type strings. Every offset and length read from return data is checked
# against the data before it is used, so a node's answer can't make the
# decoder read padding as values or loop on a huge length.

_ELEMENTARY_DYNAMIC = {"string", "bytes"}


def _split_array(type_name: str) -> tuple[str, int | None] | None:
    """``uint256[3]`` -> (``uint256``, 3), ``uint256[]`` -> (``uint256``, None)."""
    if not type_name.endswith("]"):
        return None
    opening = type_name.rfind("[")
    if opening <= 0:
        raise ValidationError(f"cannot read ABI type {type_name!r}")
    size_text = type_name[opening + 1 : -1]
    if size_text == "":
        return type_name[:opening], None
    if not (size_text.isascii() and size_text.isdigit()) or int(size_text) == 0:
        raise ValidationError(f"array size in {type_name!r} must be a positive integer")
    return type_name[:opening], int(size_text)


def _check_elementary(type_name: str) -> None:
    if type_name in {"address", "bool", "string", "bytes"}:
        return
    for prefix, low, high, step in (("uint", 8, 256, 8), ("int", 8, 256, 8), ("bytes", 1, 32, 1)):
        if type_name.startswith(prefix):
            digits = type_name[len(prefix) :]
            if digits == "" and prefix != "bytes":
                return
            if digits.isascii() and digits.isdigit():
                size = int(digits)
                if low <= size <= high and size % step == 0:
                    return
            break
    raise ValidationError(f"unsupported ABI type {type_name!r}")


def _validate_type(type_name: str) -> None:
    array = _split_array(type_name)
    if array is None:
        _check_elementary(type_name)
    else:
        _validate_type(array[0])


def _is_dynamic(type_name: str) -> bool:
    array = _split_array(type_name)
    if array is None:
        return type_name in _ELEMENTARY_DYNAMIC
    inner, size = array
    return size is None or _is_dynamic(inner)


def _head_size(type_name: str) -> int:
    """Bytes a value takes in the head of its enclosing tuple."""
    if _is_dynamic(type_name):
        return 32
    array = _split_array(type_name)
    if array is None:
        return 32
    inner, size = array
    assert size is not None  # a static array has a size
    return size * _head_size(inner)


def _to_int(value: Any, type_name: str) -> int:
    if isinstance(value, bool):
        raise ValidationError(f"{type_name} takes a number, not {value!r}")
    if isinstance(value, int):
        return value
    text = str(value).strip()
    try:
        if text.lower().startswith(("0x", "-0x")):
            return int(text, 16)
        return int(text, 10)
    except ValueError:
        raise ValidationError(f"{value!r} is not an integer for {type_name}") from None


def _to_bytes(value: Any, type_name: str) -> bytes:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    text = str(value)
    text = text[2:] if text.lower().startswith("0x") else text
    try:
        return bytes.fromhex(text)
    except ValueError:
        raise ValidationError(f"{value!r} is not hex bytes for {type_name}") from None


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"true", "1"}:
        return True
    if text in {"false", "0"}:
        return False
    raise ValidationError(f"{value!r} is not a bool (use true/false or 1/0)")


def _encode_static(type_name: str, value: Any) -> bytes:
    _check_elementary(type_name)
    if type_name.startswith("uint"):
        bits = int(type_name[4:] or 256)
        number = _to_int(value, type_name)
        if number < 0 or number >= 1 << bits:
            raise ValidationError(f"{number} does not fit in {type_name}")
        return _pad(number.to_bytes((bits + 7) // 8, "big"))
    if type_name.startswith("int"):
        bits = int(type_name[3:] or 256)
        number = _to_int(value, type_name)
        limit = 1 << (bits - 1)
        if not -limit <= number < limit:
            raise ValidationError(f"{number} does not fit in {type_name}")
        return (number & ((1 << 256) - 1)).to_bytes(32, "big")
    if type_name == "address":
        return _pad(address_to_bytes(value))
    if type_name == "bool":
        return (1 if _to_bool(value) else 0).to_bytes(32, "big")
    if type_name.startswith("bytes") and type_name != "bytes":
        size = int(type_name[5:])
        raw = _to_bytes(value, type_name)
        if len(raw) > size:
            raise ValidationError(f"{len(raw)} bytes do not fit in {type_name}")
        return raw.ljust(32, b"\x00")
    raise ValidationError(f"cannot encode ABI type {type_name}")


def _encode_value(type_name: str, value: Any) -> bytes:
    array = _split_array(type_name)
    if array is not None:
        inner, size = array
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise ValidationError(f"{type_name} takes a list, not {value!r}")
        items = list(value)
        if size is not None and len(items) != size:
            raise ValidationError(f"{type_name} takes exactly {size} items, got {len(items)}")
        body = _encode_tuple([inner] * len(items), items)
        return body if size is not None else len(items).to_bytes(32, "big") + body
    if type_name in _ELEMENTARY_DYNAMIC:
        payload = str(value).encode("utf-8") if type_name == "string" else _to_bytes(value, type_name)
        return len(payload).to_bytes(32, "big") + payload.ljust((len(payload) + 31) // 32 * 32, b"\x00")
    return _encode_static(type_name, value)


def _encode_tuple(types: Sequence[str], values: Sequence[Any]) -> bytes:
    heads: list[bytes] = []
    tails: list[bytes] = []
    head_size = sum(_head_size(type_name) for type_name in types)
    tail_size = 0
    for type_name, value in zip(types, values, strict=True):
        encoded = _encode_value(type_name, value)
        if _is_dynamic(type_name):
            heads.append((head_size + tail_size).to_bytes(32, "big"))
            tails.append(encoded)
            tail_size += len(encoded)
        else:
            heads.append(encoded)
    return b"".join(heads) + b"".join(tails)


def encode_args(types: Sequence[str], values: Sequence[Any]) -> bytes:
    """ABI-encode a call's arguments: static values in the head, each dynamic
    value in the tail with its offset in the head. Strings and bytes are
    measured in bytes, arrays in items, and arrays nest."""
    if len(types) != len(values):
        raise ValidationError(f"expected {len(types)} arguments, got {len(values)}")
    for type_name in types:
        _validate_type(type_name)
    return _encode_tuple(types, values)


def encode_call(signature: str, types: Sequence[str] = (), values: Sequence[Any] = ()) -> str:
    return "0x" + (selector(signature) + encode_args(types, values)).hex()


def _word_at(raw: bytes, at: int) -> int:
    if at < 0 or at + 32 > len(raw):
        raise ValidationError("return data is truncated")
    return int.from_bytes(raw[at : at + 32], "big")


def _decode_static(type_name: str, raw: bytes, at: int) -> Any:
    value = _word_at(raw, at)
    word = raw[at : at + 32]
    if type_name == "address":
        if value >> 160:
            raise ValidationError("an address word has bits set above 160")
        return secp256k1.to_checksum_address(word[12:])
    if type_name == "bool":
        if value > 1:
            raise ValidationError(f"a bool word holds {value}, not 0 or 1")
        return bool(value)
    if type_name.startswith("uint"):
        return value
    if type_name.startswith("int"):
        bits = int(type_name[3:] or 256)
        if value >= 1 << 255:
            value -= 1 << 256
        if not -(1 << (bits - 1)) <= value < 1 << (bits - 1):
            raise ValidationError(f"{value} does not fit in {type_name}")
        return value
    if type_name.startswith("bytes"):
        return word[: int(type_name[5:])]
    raise ValidationError(f"cannot decode ABI type {type_name}")


def _decode_value(type_name: str, raw: bytes, at: int) -> Any:
    array = _split_array(type_name)
    if array is not None:
        inner, size = array
        if size is None:
            size = _word_at(raw, at)
            at += 32
        # Every item takes at least one word, so a count the data cannot hold
        # is refused before anything is built.
        if size * 32 > len(raw) - at:
            raise ValidationError(f"{type_name}: {size} items do not fit in the data")
        return _decode_tuple([inner] * size, raw, at)
    if type_name in _ELEMENTARY_DYNAMIC:
        length = _word_at(raw, at)
        if length > len(raw) - at - 32:
            raise ValidationError(f"{type_name} of {length} bytes runs past the data")
        payload = raw[at + 32 : at + 32 + length]
        if type_name == "bytes":
            return payload
        try:
            return payload.decode("utf-8")
        except UnicodeDecodeError:
            raise ValidationError("a returned string is not valid UTF-8") from None
    return _decode_static(type_name, raw, at)


def _decode_tuple(types: Sequence[str], raw: bytes, start: int) -> list[Any]:
    values: list[Any] = []
    position = start
    for type_name in types:
        if _is_dynamic(type_name):
            offset = _word_at(raw, position)
            if offset > len(raw):
                raise ValidationError(f"{type_name}: offset {offset} is past the data")
            values.append(_decode_value(type_name, raw, start + offset))
        else:
            values.append(_decode_value(type_name, raw, position))
        position += _head_size(type_name)
    return values


def decode(types: Sequence[str], data: str | bytes) -> list[Any]:
    """Decode return data (or event data) for *types*, in order."""
    for type_name in types:
        _validate_type(type_name)
    if isinstance(data, str):
        try:
            raw = bytes.fromhex(data[2:] if data.lower().startswith("0x") else data)
        except ValueError:
            raise ValidationError("return data is not hex") from None
    else:
        raw = bytes(data)
    return _decode_tuple(types, raw, 0)


@dataclass(frozen=True)
class ContractArtifact:
    abi: list[dict[str, Any]]
    bytecode: bytes

    @classmethod
    def load(cls, path: str | Path) -> ContractArtifact:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if "bytecode" in payload and isinstance(payload["bytecode"], dict):
            bytecode_hex = payload["bytecode"].get("object", "")
        elif "bytecode" in payload:
            bytecode_hex = payload["bytecode"]
        elif "evm" in payload:
            bytecode_hex = payload["evm"]["bytecode"]["object"]
        else:
            raise ValidationError(f"{path}: no bytecode in this artifact")
        abi = payload.get("abi") or []
        if not abi and "interface" in payload:
            abi = (
                json.loads(payload["interface"])
                if isinstance(payload["interface"], str)
                else payload["interface"]
            )
        return cls(
            abi=abi,
            bytecode=bytes.fromhex(bytecode_hex[2:] if bytecode_hex.startswith("0x") else bytecode_hex),
        )

    def function(self, name: str) -> dict[str, Any]:
        for entry in self.abi:
            if entry.get("type", "function") == "function" and entry.get("name") == name:
                return entry
        raise ValidationError(f"the ABI has no function named {name}")

    def constructor_types(self) -> list[str]:
        for entry in self.abi:
            if entry.get("type") == "constructor":
                return [item["type"] for item in entry.get("inputs", [])]
        return []


def contract_address(sender: bytes, nonce: int) -> str:
    return secp256k1.to_checksum_address(keccak_256(rlp.encode([sender, nonce]))[-20:])


def _fees(adapter: EvmAdapter) -> tuple[int, int]:
    """(max_priority_fee, max_fee) from the node's own base fee."""
    latest = adapter.client.call("eth_getBlockByNumber", "latest", False) or {}
    base_fee = int(latest.get("baseFeePerGas", "0x0"), 16)
    priority = GWEI
    if base_fee:
        return priority, base_fee * 2 + priority
    price = adapter.gas_price()
    return 0, price or GWEI


def _send_transaction(
    adapter: EvmAdapter,
    private_key: int,
    *,
    to: bytes,
    data: bytes,
    value: int = 0,
    gas: int | None = None,
    wait: bool = True,
    timeout: float = 60.0,
    eip1559: bool = True,
) -> dict[str, Any]:
    sender = secp256k1.public_key_to_address(secp256k1.private_key_to_public(private_key))
    nonce = adapter.get_nonce(secp256k1.to_checksum_address(sender))
    estimate = gas or adapter.estimate_gas(
        {
            "from": secp256k1.to_checksum_address(sender),
            "to": secp256k1.to_checksum_address(to) if to else None,
            "data": "0x" + data.hex(),
            "value": hex(value),
        }
    )
    gas_limit = int(estimate * 1.2) + 5000
    chain_id = adapter.chain_id()
    if eip1559:
        priority, max_fee = _fees(adapter)
        tx: DynamicFeeTransaction | LegacyTransaction = DynamicFeeTransaction(
            chain_id=chain_id,
            nonce=nonce,
            max_priority_fee_per_gas=priority,
            max_fee_per_gas=max_fee,
            gas=gas_limit,
            to=to,
            value=value,
            data=data,
        )
    else:
        tx = LegacyTransaction(
            nonce=nonce,
            gas_price=adapter.gas_price(),
            gas=gas_limit,
            to=to,
            value=value,
            data=data,
            chain_id=chain_id,
        )
    raw = tx.sign(private_key)
    txid = adapter.broadcast_transaction(raw)
    result: dict[str, Any] = {"txid": txid, "nonce": nonce, "gas": gas_limit}
    if wait:
        receipt = wait_for_receipt(adapter, txid, timeout=timeout)
        result["receipt"] = receipt
        result["status"] = "confirmed" if int(receipt.get("status", "0x0"), 16) == 1 else "failed"
        result["contract_address"] = contract_address(sender, nonce) if not to else None
    return result


def wait_for_receipt(
    adapter: EvmAdapter, txid: str, timeout: float = 60.0, interval: float = 0.5
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        receipt = adapter.client.call("eth_getTransactionReceipt", txid)
        if receipt:
            return receipt
        time.sleep(interval)
    raise CapabilityError(f"no receipt for {txid} after {timeout:.0f}s; is the devnet mining?")


def deploy(
    adapter: EvmAdapter,
    private_key: int,
    artifact: ContractArtifact,
    args: Sequence[Any] = (),
    *,
    value: int = 0,
    wait: bool = True,
    timeout: float = 60.0,
) -> dict[str, Any]:
    types = artifact.constructor_types()
    data = artifact.bytecode + encode_args(types, args)
    return _send_transaction(adapter, private_key, to=b"", data=data, value=value, wait=wait, timeout=timeout)


def call(
    adapter: EvmAdapter,
    address: str,
    signature: str,
    types: Sequence[str] = (),
    values: Sequence[Any] = (),
    *,
    returns: str | Sequence[str] = "uint256",
    sender: str | None = None,
) -> Any:
    """Read-only call. *signature* is the Solidity signature without returns.

    Pass a list of types for a function that returns several values, and the
    answer is a tuple in the order the ABI lists them.
    """
    data = encode_call(signature.split(" returns")[0].strip(), types, values)
    result = adapter.call_readonly(address, data, sender=sender)
    if isinstance(returns, str):
        return decode([returns], result.output)[0]
    return tuple(decode(list(returns), result.output))


def send(
    adapter: EvmAdapter,
    private_key: int,
    address: str,
    signature: str,
    types: Sequence[str] = (),
    values: Sequence[Any] = (),
    *,
    value: int = 0,
    wait: bool = True,
    timeout: float = 60.0,
) -> dict[str, Any]:
    call_signature = signature.split(" returns")[0].strip()
    data = bytes.fromhex(encode_call(call_signature, types, values)[2:])
    return _send_transaction(
        adapter,
        private_key,
        to=address_to_bytes(address),
        data=data,
        value=value,
        wait=wait,
        timeout=timeout,
    )


def build_with_forge(project_dir: str | Path, *, forge: str = "forge") -> dict[str, Any]:
    """Compile a Foundry project by calling `forge build`.

    chainlab does not compile Solidity itself: solc is a large compiler with its
    own release cadence, and Foundry is the free tool that already wraps it.
    This runs the compiler you installed, and says so plainly when it is missing.
    """
    import shutil
    import subprocess

    if shutil.which(forge) is None:
        raise CapabilityError(
            f"{forge!r} is not on PATH. Install Foundry (free software) or compile "
            "with solc and load the artifact with ContractArtifact.load."
        )
    project = Path(project_dir).expanduser()
    if not project.is_dir():
        raise ValidationError(f"{project} is not a directory")
    completed = subprocess.run(
        [forge, "build", "--root", str(project)],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise CapabilityError(f"forge build failed in {project}: {completed.stderr.strip()[:400]}")
    artifacts = sorted(path.relative_to(project).as_posix() for path in project.glob("out/**/*.json"))
    return {
        "project": str(project),
        "command": f"{forge} build --root {project}",
        "artifacts": artifacts,
        "stdout": completed.stdout.strip()[-400:],
    }


def events(
    adapter: EvmAdapter,
    address: str,
    event_signature: str,
    *,
    from_height: int = 0,
    to_height: int | str = "latest",
) -> list[dict[str, Any]]:
    logs = adapter.get_logs(
        address=address,
        from_height=from_height,
        to_height=to_height,
        topics=[topic(event_signature)],
    )
    return [
        {
            "txid": log.txid,
            "log_index": log.log_index,
            "topics": list(log.topics),
            "data": log.data,
            "decoded": _decode_event(event_signature, log.topics, log.data),
        }
        for log in logs
    ]


def _event_types(signature: str) -> list[str]:
    opening = signature.find("(")
    if opening < 0 or not signature.endswith(")"):
        raise ValidationError(f"{signature!r} is not an event signature like Name(type,...)")
    inside = signature[opening + 1 : -1].strip()
    return [part.strip() for part in inside.split(",")] if inside else []


def _decode_event(
    signature: str,
    topics: Sequence[str],
    data: str,
    indexed: Sequence[bool] | None = None,
) -> dict[str, Any]:
    """Decode a log with the types in its event signature.

    A signature does not say which parameters are indexed. Pass *indexed* (one
    flag per parameter) to say so; without it the first ``len(topics) - 1``
    parameters are taken as the indexed ones, which is how most events are
    declared. Indexed values are keyed ``topic1``, ``topic2``...; the rest come
    out of the data as ``data0``, ``data1``... An indexed string, bytes or
    array is stored by the EVM as its hash, so that hash is what you get.
    """
    types = _event_types(signature)
    count = len(topics) - 1
    flags = list(indexed) if indexed is not None else [i < count for i in range(len(types))]
    if len(flags) != len(types):
        raise ValidationError("indexed needs one flag per event parameter")
    decoded: dict[str, Any] = {}
    topic_types = [t for t, flag in zip(types, flags, strict=True) if flag]
    data_types = [t for t, flag in zip(types, flags, strict=True) if not flag]
    for position, item in enumerate(topics[1:], start=1):
        word = _to_bytes(item, "topic")
        type_name = topic_types[position - 1] if position - 1 < len(topic_types) else "bytes32"
        if _is_dynamic(type_name) or _split_array(type_name) is not None:
            decoded[f"topic{position}"] = "0x" + word.hex()
        else:
            value = _decode_static(type_name, word.rjust(32, b"\x00"), 0)
            decoded[f"topic{position}"] = "0x" + value.hex() if isinstance(value, bytes) else value
    if data and data != "0x":
        try:
            values = decode(data_types, data)
        except ValidationError:
            raw = _to_bytes(data, "data")
            values = [int.from_bytes(raw[i * 32 : (i + 1) * 32], "big") for i in range(len(raw) // 32)]
        for index, value in enumerate(values):
            decoded[f"data{index}"] = "0x" + value.hex() if isinstance(value, bytes) else value
    return decoded
