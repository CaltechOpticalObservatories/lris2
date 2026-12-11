"""The slitmask GUI's link to the ``lris2.csu`` daemon, as libby keyword gets and sets.

The daemon owns the CSU geometry and every safety check, so this only names the
keywords. Each call blocks on the broker; run them off the GUI thread.
"""
from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from typing import Any, Final, Protocol

DEFAULT_PEER: Final = "lris2.csu"
PEER_ENV: Final = "LRIS2_CSU_PEER"
# Reads and commands both answer at once: the daemon queues mask moves and serves cached reads
TIMEOUT_S: Final = 3.0


class KeywordClient(Protocol):
    """The slice of ``libby.Client`` used here."""

    def get(self, name: str, *, timeout_s: float = ...) -> Any:
        """Read a keyword's value."""

    def set(self, name: str, value: Any, *, timeout_s: float | None = None) -> Any:
        """Write a keyword."""


class CsuError(RuntimeError):
    """The csu daemon refused a command, or could not be reached."""


def rabbitmq_client() -> KeywordClient:
    """Connect to the broker named by LIBBY_RABBITMQ_URL, as the CSU demo does."""
    # Imported here so the GUI starts, and its tests run, without libby or a broker
    from libby import Client  # pylint: disable=import-outside-toplevel
    from libby.config_resolve import resolve_rabbitmq_url  # pylint: disable=import-outside-toplevel
    return Client.rabbitmq(self_id="slitmaskgui", rabbitmq_url=resolve_rabbitmq_url(None, {}))


class CsuLink:
    """Commands and reads on the csu daemon; safe to share between threads."""

    def __init__(self, connect: Callable[[], KeywordClient] = rabbitmq_client,
                 peer: str | None = None) -> None:
        self._connect = connect
        self.peer = peer or os.environ.get(PEER_ENV) or DEFAULT_PEER
        self._client: KeywordClient | None = None
        self._lock = threading.Lock()

    def send_mask(self, mask: dict[str, list[float]]) -> None:
        """Queue a mask move; the daemon refuses the whole mask if any slit can't be made."""
        self._set("mask", mask)

    def stop(self) -> None:
        """Stop every bar and abandon the command in progress."""
        self._set("stop", True)

    def reset(self) -> None:
        """Clear the latched fault of every faulted bar."""
        self._set("reset", True)

    def state(self) -> str:
        """Return idle, uncalibrated, busy, moving, homing, fault or unreachable."""
        return str(self._get("state"))

    def status(self) -> dict[int, dict[str, Any]]:
        """Return each placed row's slit and its left and right bar (None where none is placed)."""
        return {int(row): fields for row, fields in json.loads(self._get("status")).items()}

    def lasterror(self) -> str | None:
        """Return why the last command failed, or None if the daemon doesn't say."""
        try:
            return str(self._get("lasterror")) or None
        except CsuError:
            return None

    def _get(self, keyword: str) -> Any:
        return self._call(lambda client: client.get(f"{self.peer}.{keyword}", timeout_s=TIMEOUT_S))

    def _set(self, keyword: str, value: Any) -> None:
        self._call(lambda client: client.set(f"{self.peer}.{keyword}", value, timeout_s=TIMEOUT_S))

    def _call(self, call: Callable[[KeywordClient], Any]) -> Any:
        try:
            return call(self._ensure_client())
        except CsuError:
            raise
        except Exception as error:  # libby raises its own errors as well as OSError
            raise CsuError(_reason(error)) from error

    def _ensure_client(self) -> KeywordClient:
        with self._lock:
            if self._client is None:
                try:
                    self._client = self._connect()
                except Exception as error:  # a broker that is down, or libby missing
                    raise CsuError(f"cannot reach the broker: {_reason(error)}") from error
            return self._client


def _reason(error: Exception) -> str:
    # A libby KeywordError carries the daemon's own refusal text
    return str(getattr(error, "error", None) or error)
