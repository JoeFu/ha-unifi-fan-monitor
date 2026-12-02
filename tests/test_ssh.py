"""SSH client against a real local asyncssh server (keyboard-interactive login)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import asyncssh
import pytest

from custom_components.unifi_fan_monitor.ssh import (
    ReadOnlySshClient,
    SshAuthError,
    SshConnectError,
    SshHostKeyError,
    fetch_host_key,
)

PASSWORD = "correct horse"


@pytest.fixture(autouse=True)
def _allow_sockets(socket_enabled):
    """These tests talk to a real SSH server on 127.0.0.1."""
    yield


class _Server(asyncssh.SSHServer):
    """Accepts root with PASSWORD via keyboard-interactive only, like UniFi OS."""

    commands: list[str] = []

    def begin_auth(self, username: str) -> bool:
        return True

    def password_auth_supported(self) -> bool:
        return False

    def kbdint_auth_supported(self) -> bool:
        return True

    def get_kbdint_challenge(self, username, lang, submethods):
        return "", "", "", [(f"({username}@udw) Password: ", False)]

    def validate_kbdint_response(self, username, responses):
        return username == "root" and list(responses) == [PASSWORD]


async def _handle(process: asyncssh.SSHServerProcess) -> None:
    _Server.commands.append(process.command)
    process.stdout.write(f"ran:{len(process.command)}\n")
    process.exit(0)


@pytest.fixture
async def server() -> AsyncIterator[tuple[int, asyncssh.SSHKey]]:
    key = asyncssh.generate_private_key("ssh-ed25519")
    _Server.commands = []
    acceptor = await asyncssh.listen(
        "127.0.0.1",
        0,
        server_host_keys=[key],
        server_factory=_Server,
        process_factory=_handle,
    )
    port = acceptor.sockets[0].getsockname()[1]
    yield port, key
    acceptor.close()
    await acceptor.wait_closed()


def _public(key: asyncssh.SSHKey) -> str:
    return key.export_public_key("openssh").decode().strip()


async def test_fetch_host_key_does_not_log_in(server) -> None:
    port, key = server
    info = await fetch_host_key("127.0.0.1", port)
    assert info.algorithm == "ssh-ed25519"
    assert info.fingerprint == key.get_fingerprint("sha256")
    assert info.fingerprint.startswith("SHA256:")
    assert _Server.commands == []


async def test_run_with_pinned_key_and_reuses_connection(server) -> None:
    port, key = server
    client = ReadOnlySshClient("127.0.0.1", port, "root", PASSWORD, _public(key))
    try:
        assert await client.run("echo one") == "ran:8\n"
        first_conn = client._conn
        assert await client.run("echo three") == "ran:10\n"
        assert client._conn is first_conn
    finally:
        await client.close()
    assert _Server.commands == ["echo one", "echo three"]


async def test_reconnects_after_connection_drop(server) -> None:
    port, key = server
    client = ReadOnlySshClient("127.0.0.1", port, "root", PASSWORD, _public(key))
    try:
        await client.run("a")
        client._conn.close()
        await client._conn.wait_closed()
        assert await client.run("bb") == "ran:2\n"
    finally:
        await client.close()


async def test_wrong_host_key_is_refused_before_login(server) -> None:
    port, _ = server
    other = _public(asyncssh.generate_private_key("ssh-ed25519"))
    client = ReadOnlySshClient("127.0.0.1", port, "root", PASSWORD, other)
    with pytest.raises(SshHostKeyError):
        await client.run("echo hi")
    assert _Server.commands == []


async def test_wrong_password(server) -> None:
    port, key = server
    client = ReadOnlySshClient("127.0.0.1", port, "root", "nope", _public(key))
    with pytest.raises(SshAuthError):
        await client.run("echo hi")


async def test_unreachable_host() -> None:
    sock = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = sock.sockets[0].getsockname()[1]
    sock.close()
    await sock.wait_closed()
    with pytest.raises(SshConnectError):
        await fetch_host_key("127.0.0.1", port)
