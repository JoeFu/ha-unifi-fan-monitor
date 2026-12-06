"""SSH access to the console, pinned to the host key the user confirmed."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass

import asyncssh

CONNECT_TIMEOUT = 15
COMMAND_TIMEOUT = 45

# Asked for in this order when reading the host key for the first time, so the
# fingerprint shown matches the ED25519 one OpenSSH prints on most consoles.
HOST_KEY_ALGS = (
    "ssh-ed25519",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "rsa-sha2-512",
    "rsa-sha2-256",
)


class SshError(Exception):
    """Base error for this module."""


class SshConnectError(SshError):
    """The console could not be reached or the session broke."""


class SshAuthError(SshError):
    """The console rejected the username or password."""


class SshHostKeyError(SshError):
    """The console presented a host key other than the pinned one."""


@dataclass(frozen=True, slots=True)
class HostKeyInfo:
    """A host key in OpenSSH public-key format, with its fingerprint."""

    public_key: str
    algorithm: str
    fingerprint: str


def describe_host_key(public_key: str) -> HostKeyInfo:
    """Return algorithm and SHA256 fingerprint for an OpenSSH public key."""
    key = asyncssh.import_public_key(public_key)
    return HostKeyInfo(
        public_key=public_key,
        algorithm=key.get_algorithm(),
        fingerprint=key.get_fingerprint("sha256"),
    )


async def fetch_host_key(host: str, port: int) -> HostKeyInfo:
    """Read the console's host key without authenticating or sending a password."""
    try:
        key = await asyncio.wait_for(
            asyncssh.get_server_host_key(
                host,
                port,
                server_host_key_algs=list(HOST_KEY_ALGS),
                config=None,
            ),
            CONNECT_TIMEOUT,
        )
    except (asyncssh.Error, OSError, TimeoutError) as err:
        raise SshConnectError(f"Cannot reach {host}:{port}: {err}") from err
    if key is None:
        raise SshConnectError(f"{host}:{port} did not present a host key")
    public_key = key.export_public_key("openssh").decode().strip()
    return describe_host_key(public_key)


class ConsoleSshClient:
    """Runs the fixed scripts from remote.py over one reused SSH connection."""

    def __init__(
        self, host: str, port: int, username: str, password: str, host_key: str
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._host_key = asyncssh.import_public_key(host_key)
        self._conn: asyncssh.SSHClientConnection | None = None
        self._lock = asyncio.Lock()

    async def _connect(self) -> asyncssh.SSHClientConnection:
        try:
            return await asyncio.wait_for(
                asyncssh.connect(
                    self._host,
                    self._port,
                    username=self._username,
                    password=self._password,
                    known_hosts=([self._host_key], [], []),
                    client_keys=None,
                    agent_path=None,
                    config=None,
                ),
                CONNECT_TIMEOUT,
            )
        except asyncssh.HostKeyNotVerifiable as err:
            raise SshHostKeyError(
                f"{self._host} presented a host key that does not match the pinned one"
            ) from err
        except asyncssh.PermissionDenied as err:
            raise SshAuthError(f"{self._host} rejected the SSH credentials") from err
        except (asyncssh.Error, OSError, TimeoutError) as err:
            raise SshConnectError(
                f"Cannot connect to {self._host}:{self._port}: {err}"
            ) from err

    async def _drop(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            conn.close()
            with contextlib.suppress(asyncssh.Error, OSError, TimeoutError):
                await asyncio.wait_for(conn.wait_closed(), 5)

    async def run(self, command: str) -> str:
        """Run a command and return its stdout, reconnecting once if needed."""
        async with self._lock:
            for attempt in range(2):
                if self._conn is None:
                    self._conn = await self._connect()
                try:
                    result = await asyncio.wait_for(
                        self._conn.run(command, check=False), COMMAND_TIMEOUT
                    )
                except (asyncssh.Error, OSError) as err:
                    await self._drop()
                    if attempt:
                        raise SshConnectError(f"SSH session failed: {err}") from err
                    continue
                except TimeoutError as err:
                    await self._drop()
                    raise SshConnectError("SSH command timed out") from err
                stdout = result.stdout
                if isinstance(stdout, bytes):
                    stdout = stdout.decode(errors="replace")
                return stdout or ""
        raise SshConnectError("SSH session failed")

    async def close(self) -> None:
        """Close the connection."""
        async with self._lock:
            await self._drop()
