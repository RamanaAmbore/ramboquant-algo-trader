"""The test suite's network guard refuses anything off this machine (#212)."""
import socket

import pytest

from backend.tests import network_guard


@pytest.mark.parametrize("family,address", [
    (socket.AF_INET, ("192.0.2.1", 443)),
    (socket.AF_INET, ("api.example.invalid", 443)),
    (socket.AF_UNIX, "/tmp/ramboq_conn.sock"),
])
def test_a_connection_off_this_machine_is_refused_and_recorded(family, address):
    before = len(network_guard.REFUSED)
    with socket.socket(family, socket.SOCK_STREAM) as s:
        for connect in (s.connect, s.connect_ex):
            with pytest.raises(ConnectionRefusedError):
                connect(address)
    assert len(network_guard.REFUSED) == before + 2
    del network_guard.REFUSED[before:]


def test_loopback_is_allowed():
    with socket.socket() as server, socket.socket() as client:
        server.bind(("127.0.0.1", 0))
        server.listen()
        client.connect(server.getsockname())


def test_broker_hosts_answer_unreachable_without_a_connection_attempt():
    import requests
    before = len(network_guard.REFUSED)
    with pytest.raises(requests.ConnectionError):
        requests.Session().post("https://kite.zerodha.com/api/login?x=1", data={})
    assert len(network_guard.REFUSED) == before
    assert network_guard.BLOCKED.pop().endswith("-> https://kite.zerodha.com/api/login")
