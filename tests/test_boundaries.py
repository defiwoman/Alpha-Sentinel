"""Paper-only enforcement: exchange write paths must be absent, not just disabled."""
import ast
import re
from pathlib import Path

import httpx
import pytest

import alpha_sentinel
from alpha_sentinel.adapters import ADAPTERS
from alpha_sentinel.http_client import RULES, ForbiddenRequest, PublicHttp, match_rule

SRC = Path(alpha_sentinel.__file__).parent
FILES = sorted(SRC.rglob("*.py"))


@pytest.mark.parametrize("method,url", [
    ("POST", "https://api.binance.com/api/v3/order"), ("GET", "https://api.binance.com/api/v3/account"), ("POST", "https://api.binance.com/sapi/v1/capital/withdraw/apply"),
    ("DELETE", "https://api.binance.com/api/v3/order"), ("POST", "https://api.kraken.com/0/private/AddOrder"), ("POST", "https://api.kraken.com/0/private/Withdraw"),
    ("POST", "https://api.exchange.coinbase.com/orders"), ("GET", "https://api.exchange.coinbase.com/accounts"), ("POST", "https://api.hyperliquid.xyz/exchange"),
    ("GET", "http://api.binance.com/api/v3/time"), ("GET", "https://api.binance.com.evil.test/api/v3/time"), ("GET", "https://x@api.binance.com/api/v3/time"),
    ("GET", "https://api.binance.com/api/v3/time/../order"), ("GET", "https://169.254.169.254/latest/meta-data")])
def test_write_and_private_endpoints_refused(method, url):
    with pytest.raises(ForbiddenRequest):
        match_rule(method, url)


def test_only_one_post_rule_exists_and_it_reads():
    assert [(r.host, r.path) for r in RULES if r.method != "GET"] == [("api.hyperliquid.xyz", "/info")]


def test_client_refuses_credentials_and_private_queries():
    sent = []
    h = PublicHttp(retries=0, transport=httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(200, json={})))
    u = "https://api.binance.com/api/v3/time"
    for bad in ({"headers": {"X-MBX-APIKEY": "k"}}, {"headers": {"API-Sign": "k"}}, {"headers": {"Authorization": "k"}}, {"params": {"signature": "x"}}, {"json": {"a": 1}}):
        with pytest.raises(ForbiddenRequest):
            h.request("GET", u, **bad)
    with pytest.raises(ForbiddenRequest):
        h.get(u + "?signature=abc")
    for body in ({"type": "clearinghouseState", "user": "0x0"}, {"type": "order"}, {}, None):
        with pytest.raises(ForbiddenRequest):
            h.hl_info(body)
    assert sent == []


def test_redirects_are_not_followed():
    h = PublicHttp(retries=0, transport=httpx.MockTransport(lambda r: httpx.Response(302, headers={"location": "https://evil.test"})))
    with pytest.raises(Exception, match="302"):
        h.get("https://api.binance.com/api/v3/time")


def test_no_order_code_or_signing_libraries_in_source():
    banned = re.compile(r"/api/v3/order|/private/|AddOrder|create_order|place_order|submit_order|hyperliquid\.xyz/exchange|withdraw/|sign_transaction|private_key|hmac", re.I)
    libs = {"ccxt", "web3", "eth_account", "krakenex", "coinbase", "hmac", "solders"}
    for f in FILES:
        text = f.read_text(encoding="utf-8")
        assert not banned.search(text), f
        for n in ast.walk(ast.parse(text)):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) and n.level == 0 else []
            assert not {x.split(".")[0] for x in names} & libs, f


def test_only_two_modules_can_reach_the_network():
    users = {f.name for f in FILES if re.search(r"^\s*import (httpx|requests|websockets|socket|urllib\.request)", f.read_text(encoding="utf-8"), re.M)}
    assert users == {"http_client.py", "notify.py", "ws.py"}


def test_stream_client_never_sends():
    assert not re.search(r"\bws\.send", (SRC / "adapters" / "ws.py").read_text())


def test_adapters_expose_no_write_methods():
    for a in ADAPTERS.values():
        names = {n for n in dir(a) if not n.startswith("_")}
        assert not {n for n in names if re.search(r"order|cancel|withdraw|transfer|balance|sign", n, re.I)}


def test_no_live_mode_anywhere():
    cli = (SRC / "cli.py").read_text()
    assert not re.search(r'add_parser\("(live|trade|promote|order)', cli)
    assert alpha_sentinel.PAPER_ONLY is True


def test_env_example_has_placeholders_only():
    for line in (SRC.parent / ".env.example").read_text().splitlines():
        if line and not line.startswith("#"):
            assert line.split("=", 1)[1] == "", line
