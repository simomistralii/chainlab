"""The command line, driven with a fake adapter so no node is needed."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pytest

from chainlab import cli
from chainlab.errors import PolicyError
from tests.support import FakeAdapter


@pytest.fixture(autouse=True)
def fake_adapter(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        cli, "create_adapter", lambda chain, config, specs=None: FakeAdapter(chain=chain)
    )


def test_selftest_passes(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["selftest"]) == 0
    assert "checks passed" in capsys.readouterr().out


def test_selftest_json(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["selftest", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["failed"] == 0
    assert len(payload["checks"]) >= 10


def test_chains_lists_every_builtin(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["chains", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert {row["chain"] for row in payload["chains"]} == {
        "ethereum",
        "bnb",
        "bitcoin",
        "litecoin",
        "dogecoin",
        "solana",
        "cosmos",
    }


def test_chains_text_output_is_a_table(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["chains"]) == 0
    out = capsys.readouterr().out
    assert "ethereum" in out
    assert "endpoint" in out


def test_status(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["status", "--chain", "ethereum", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["chains"][0]["reachable"] is True


def test_balance(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["balance", "--chain", "ethereum", "--address", "0x" + "11" * 20, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["amount"] == 5 * 10**18
    assert payload["formatted"] == "5"


def test_block(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["block", "--chain", "ethereum", "--height", "1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["height"] == 1


def test_transaction(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["tx", "--chain", "ethereum", "--txid", "0xtx1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["txid"] == "0xtx1"


def test_keys_generate(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["keys", "generate", "--kind", "solana", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["kind"] == "solana"
    assert payload["address"]
    assert "never send real funds" in payload["warning"]


def test_keys_address_from_secret(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["keys", "address", "--kind", "evm", "--secret", "11" * 32, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["address"].startswith("0x")


def test_bitcoin_key_prints_wif(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["keys", "generate", "--kind", "bitcoin", "--wif", "--json", "--no-secret"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["wif"].startswith("c")
    assert "secret" not in payload


def test_index_run_and_status(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["index", "run", "--chain", "ethereum", "--limit", "2", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["blocks"] == 2
    assert cli.main(["index", "status", "--chain", "ethereum", "--json"]) == 0
    overview = json.loads(capsys.readouterr().out)
    assert overview["blocks"] == 2


def test_analysis_address(capsys: pytest.CaptureFixture[str]) -> None:
    cli.main(["index", "run", "--chain", "ethereum", "--json"])
    capsys.readouterr()
    assert (
        cli.main(["analysis", "address", "--chain", "ethereum", "--address", "0x" + "11" * 20, "--json"]) == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["indexed_activity"]["sent_count"] == 3


@pytest.mark.parametrize(
    ("topic", "key"), [("tx-counts", "days"), ("top", "addresses"), ("address", "sent"), ("address", "received")]
)
def test_analysis_csv_matches_json(topic: str, key: str, capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = cli.main(["index", "run", "--chain", "ethereum", "--json"])
    assert exit_code == 0
    capsys.readouterr()
    args = ["analysis", topic, "--chain", "ethereum"]
    if topic == "address":
        args.extend(["--address", "0x" + ("11" if key == "sent" else "22") * 20])
    exit_code = cli.main([*args, "--json"])
    assert exit_code == 0
    expected = json.loads(capsys.readouterr().out)[key]
    assert expected
    exit_code = cli.main([*args, "--csv"])
    assert exit_code == 0
    rows = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
    if topic == "address":
        directions = [row.pop("direction") for row in rows]
        assert all(direction == key for direction in directions)
    assert rows == [
        {k: "" if v is None else str(v) for k, v in row.items()} for row in expected
    ]


def test_analysis_csv_empty_and_quoting(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    args = ["analysis", "tx-counts", "--chain", "ethereum", "--csv"]
    exit_code = cli.main(args)
    assert exit_code == 0
    assert capsys.readouterr().out == "day,tx_count\n"
    label = 'day, "one"'
    monkeypatch.setattr(cli.analytics, "transaction_counts", lambda *_: [{"day": label, "tx_count": 2}])
    exit_code = cli.main(args)
    assert exit_code == 0
    assert list(csv.reader(io.StringIO(capsys.readouterr().out))) == [["day", "tx_count"], [label, "2"]]


def test_contracts_build_reports_missing_forge(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert cli.main(["contracts", "build", "--dir", ".", "--json"]) == 1
    assert "not on PATH" in capsys.readouterr().err


def test_config_writes_a_file(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert cli.main(["config", "--path", str(tmp_path / "written.json")]) == 0
    assert (tmp_path / "written.json").exists()
    assert "wrote" in capsys.readouterr().out


def test_doctor_reports_policy_refusals(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(chain: str, config: object, specs: object = None) -> None:
        raise PolicyError("that endpoint is a hosted provider")

    monkeypatch.setattr(cli, "create_adapter", refuse)
    assert cli.main(["doctor", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert all(row["policy"] != "ok" for row in payload["chains"])


def test_invalid_input_exits_one(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    from chainlab.errors import ValidationError

    class Failing(FakeAdapter):
        def get_balance(self, address: str):  # type: ignore[override]
            raise ValidationError("that is not an address")

    monkeypatch.setattr(cli, "create_adapter", lambda chain, config, specs=None: Failing(chain=chain))
    assert cli.main(["balance", "--chain", "ethereum", "--address", "nope"]) == 1
    assert "error:" in capsys.readouterr().err


def test_policy_refusal_exits_three(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Refusing(FakeAdapter):
        def get_balance(self, address: str):  # type: ignore[override]
            raise PolicyError("that endpoint is a hosted provider")

    monkeypatch.setattr(cli, "create_adapter", lambda chain, config, specs=None: Refusing(chain=chain))
    assert cli.main(["balance", "--chain", "ethereum", "--address", "0x" + "11" * 20]) == 3
    assert "refused" in capsys.readouterr().err


def test_unknown_chain_in_status_is_reported_not_crashed(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from chainlab.errors import ConfigError

    def refuse(chain: str, config: object, specs: object = None) -> None:
        raise ConfigError(f"unknown chain {chain!r}")

    monkeypatch.setattr(cli, "create_adapter", refuse)
    assert cli.main(["status", "--chain", "no-such-chain", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["chains"][0]["reachable"] is False
