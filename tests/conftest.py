import pytest
import pytest_socket


@pytest.fixture(autouse=True)
def _allow_localhost_sockets():
    """The fake grid lives on 127.0.0.1; pytest-socket (pulled in by the HA plugin) blocks everything by default."""
    pytest_socket.enable_socket()
    pytest_socket.socket_allow_hosts(["127.0.0.1", "::1"], allow_unix_socket=True)
    yield
