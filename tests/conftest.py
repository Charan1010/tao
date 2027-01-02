"""Offline suite cannot accidentally contact external providers.

The explicitly marked live tests remain opt-in. Azurite and local browser/server
tests may connect only to loopback. Mock HTTP transports do not use sockets.
"""

from __future__ import annotations

import ipaddress
import socket

import pytest


def _loopback(host):
    if isinstance(host, bytes):
        host = host.decode("ascii", errors="replace")
    if host in ("localhost", "", None):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def deny_external_network(request, monkeypatch):
    if request.node.get_closest_marker("live") is not None:
        yield
        return
    attempts = []
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_getaddrinfo = socket.getaddrinfo

    def check(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6) and not _loopback(address[0]):
            attempts.append(str(address[0]))
            raise OSError("Offline test blocked external socket")

    def connect(sock, address):
        check(sock, address)
        return original_connect(sock, address)

    def connect_ex(sock, address):
        check(sock, address)
        return original_connect_ex(sock, address)

    def getaddrinfo(host, *args, **kwargs):
        if not _loopback(host):
            attempts.append(str(host))
            raise OSError("Offline test blocked external DNS")
        return original_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    yield
    assert not attempts, f"Offline test attempted external network: {attempts}"
