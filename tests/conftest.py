"""No test may reach the internet or the real token."""

import socket

import pytest

from scanner import __main__ as cli
from scanner import indmoney

LOCAL = ("127.0.0.1", "localhost")


@pytest.fixture(autouse=True)
def stay_local(monkeypatch, tmp_path_factory):
    resolve, connect = socket.getaddrinfo, socket.socket.connect

    def check(host):
        if host not in LOCAL:
            pytest.fail(f"a test tried to reach {host}")  # not caught by `except Exception`

    def guarded_resolve(host, *args, **kwargs):
        check(host)
        return resolve(host, *args, **kwargs)

    def guarded_connect(self, address):
        check(address[0])
        return connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", guarded_resolve)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    # The shipped history file would add real companies to a --live run; a test names its own.
    history = tmp_path_factory.getbasetemp() / "no_history.csv"
    history.write_text("symbol,name,listing_date,board,qib_subscription\n", "utf-8")
    monkeypatch.setattr(cli, "HISTORY_FILE", history)
    monkeypatch.delenv(indmoney.TOKEN_NAME, raising=False)
    # No old test may start a cup and handle job on the real price pack.
    monkeypatch.setenv("CUP_PACK", str(tmp_path_factory.getbasetemp() / "no-cup-pack"))
    missing = tmp_path_factory.getbasetemp() / "no-token" / ".env"
    monkeypatch.setattr(indmoney.read_token, "__defaults__", (missing,))
