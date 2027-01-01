"""No test reaches the network (#212): a real broker is one unstubbed call away.

Connections off this machine are refused, and so is the conn service socket,
which is logged in to the brokers. Refusals are recorded, because the code
under test usually swallows the error; conftest fails the test afterwards.
"""
import ipaddress
import os
import socket
import traceback

REFUSED: list[str] = []
# Calls to offline hosts answered before a socket opened: "test -> url". They do
# not fail the test; conftest lists them at the end of the run.
BLOCKED: list[str] = []


def record_blocked(url: str) -> None:
    BLOCKED.append(f"{os.environ.get('PYTEST_CURRENT_TEST', '?').split(' ')[0]} -> "
                   f"{url.split('?')[0]}")

_connect, _connect_ex = socket.socket.connect, socket.socket.connect_ex


def _local(family, address) -> bool:
    if family == getattr(socket, "AF_UNIX", None):
        return "ramboq_conn" not in str(address)
    host = str(address[0]).split("%")[0]
    if host in ("localhost", ""):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_unspecified


def _check(sock, address) -> None:
    if not _local(sock.family, address):
        calls = [f"{f.filename.split('/backend/')[-1]}:{f.lineno}" for f in traceback.extract_stack()
                 if "/backend/" in f.filename and "network_guard" not in f.filename]
        REFUSED.append(f"{address} from {' > '.join(calls[-8:])}")
        raise ConnectionRefusedError(f"tests may not connect to {address}")


def _guarded_connect(self, address):
    _check(self, address)
    return _connect(self, address)


def _guarded_connect_ex(self, address):
    _check(self, address)
    return _connect_ex(self, address)


def install() -> None:
    socket.socket.connect = _guarded_connect
    socket.socket.connect_ex = _guarded_connect_ex
