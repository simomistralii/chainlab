"""The project's central promise, checked mechanically.

These tests are the ones a sceptical reader should look at first: they scan the
package for hosted providers, explorers and third-party imports, and they fail
if any of them appear.
"""

from __future__ import annotations

import ast
import pathlib
import re

import pytest

PACKAGE = pathlib.Path(__file__).resolve().parents[1] / "src" / "chainlab"
WEB = PACKAGE / "api" / "web"
FORBIDDEN_HOSTS = (
    "infura",
    "alchemy",
    "quicknode",
    "quiknode",
    "moralis",
    "chainstack",
    "ankr.com",
    "publicnode",
    "llamarpc",
    "etherscan",
    "bscscan",
    "solscan",
    "blockchair",
    "mempool.space",
    "blockstream.info",
    "blockscout",
    "helius",
)
ALLOWED_THIRD_PARTY = set()
STDLIB = {
    "__future__",
    "abc",
    "argparse",
    "ast",
    "base64",
    "collections",
    "csv",
    "dataclasses",
    "datetime",
    "decimal",
    "hashlib",
    "hmac",
    "http",
    "json",
    "mimetypes",
    "os",
    "pathlib",
    "re",
    "shutil",
    "socket",
    "sqlite3",
    "subprocess",
    "sys",
    "threading",
    "time",
    "typing",
    "urllib",
    "contextlib",
    "io",
    "textwrap",
}


def python_files() -> list[pathlib.Path]:
    return sorted(PACKAGE.rglob("*.py"))


def test_no_forbidden_hosts_outside_the_denylist() -> None:
    offenders: list[str] = []
    for path in python_files():
        if path.name == "rpc.py":
            continue
        text = path.read_text(encoding="utf-8").lower()
        for host in FORBIDDEN_HOSTS:
            if host in text:
                offenders.append(f"{path.relative_to(PACKAGE)}: {host}")
    assert offenders == []


def test_the_denylist_itself_is_in_one_place() -> None:
    holders = [
        path.name for path in python_files() if "infura.io" in path.read_text(encoding="utf-8").lower()
    ]
    assert holders == ["rpc.py"]


def test_no_third_party_imports() -> None:
    offenders: list[str] = []
    for path in python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root not in STDLIB and root != "chainlab" and root not in ALLOWED_THIRD_PARTY:
                        offenders.append(f"{path.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                root = node.module.split(".")[0]
                if root not in STDLIB and root != "chainlab" and root not in ALLOWED_THIRD_PARTY:
                    offenders.append(f"{path.name}: from {node.module}")
    assert offenders == []


def test_pyproject_has_no_runtime_dependencies() -> None:
    text = (PACKAGE.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r"^dependencies\s*=\s*\[(.*?)\]", text, re.S | re.M)
    assert match is not None
    assert match.group(1).strip() == ""


def test_only_the_rpc_client_talks_http() -> None:
    users = [path.name for path in python_files() if "urllib.request" in path.read_text(encoding="utf-8")]
    assert users == ["rpc.py"]


def test_dashboard_has_no_external_urls() -> None:
    offenders: list[str] = []
    for path in WEB.glob("*"):
        text = path.read_text(encoding="utf-8")
        for url in re.findall(r"https?://[^\s\"'<>)]+", text):
            if not url.startswith(("http://127.0.0.1", "http://localhost")):
                offenders.append(f"{path.name}: {url}")
    assert offenders == []


def test_dashboard_has_no_cdn_references() -> None:
    for path in WEB.glob("*"):
        text = path.read_text(encoding="utf-8").lower()
        for token in ("cdn.", "unpkg", "jsdelivr", "googleapis", "fonts.gstatic"):
            assert token not in text, f"{path.name} references {token}"


@pytest.mark.parametrize("name", ["index.html", "app.js", "style.css"])
def test_dashboard_assets_exist(name: str) -> None:
    assert (WEB / name).is_file()
