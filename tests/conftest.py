"""No test may reach the internet, a time server or a broker. Only loopback is open, for the panel."""

import socket
import sqlite3
from collections.abc import Callable
from ipaddress import ip_address

import pytest

from desk.store import db as store

_PROXIES = [f"{name}_PROXY" for name in ("HTTP", "HTTPS", "ALL")]


def _local(host: object) -> bool:
    if host in (None, "", "localhost", b"localhost"):
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


@pytest.fixture
def busy_at(monkeypatch) -> Callable[[str], list[str]]:
    """Another process holds the database in the very moment of the first note with these words."""

    def words(text: str) -> list[str]:
        write, lost = store.insert, list[str]()

        def insert(con, table, row):
            if table == "events" and text in row["payload"] and not lost:
                lost.append(row["payload"])
                raise sqlite3.OperationalError("database is locked")
            return write(con, table, row)

        monkeypatch.setattr(store, "insert", insert)
        return lost

    return words


@pytest.fixture(autouse=True)
def no_internet(monkeypatch):
    tried = []

    def guard(name, address_of):
        real = getattr(socket.socket, name)

        def call(self, *args):
            address = address_of(args)
            if isinstance(address, tuple) and not _local(address[0]):
                tried.append(address)
                raise ConnectionRefusedError(f"a test tried to reach {address}")
            return real(self, *args)

        monkeypatch.setattr(socket.socket, name, call)

    guard("connect", lambda args: args[0])
    guard("connect_ex", lambda args: args[0])
    guard("sendto", lambda args: args[-1])
    look_up = socket.getaddrinfo

    def names(host, *args, **more):
        if not _local(host):
            tried.append(host)
            raise socket.gaierror(f"a test tried to look up {host}")
        return look_up(host, *args, **more)

    monkeypatch.setattr(socket, "getaddrinfo", names)
    for name in _PROXIES:  # through a proxy the attempt would look local
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    yield
    assert not tried, f"the test tried to reach {tried}"
