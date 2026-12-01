"""The calls the csu daemon makes on the csu-hardware daemon, as libby keyword gets and sets."""
import json
from typing import Any, Protocol


class KeywordClient(Protocol):
    """The slice of ``libby.Client`` used here."""

    def get(self, name: str, *, timeout_s: float = ...) -> Any:
        """Read a keyword's value."""

    def set(self, name: str, value: Any, *, timeout_s: float | None = None) -> Any:
        """Write a keyword."""


class HardwareError(RuntimeError):
    """csu-hardware refused a call or did not answer."""


class HardwareClient:
    """Drive the bars of the csu-hardware daemon by bar number."""

    def __init__(self, client: KeywordClient, peer: str = "lris2.csu-hardware",
                 transport_errors: tuple[type[Exception], ...] = (OSError,)) -> None:
        self._client = client
        self._peer = peer
        self._errors = transport_errors

    def status(self) -> dict[int, dict[str, Any]]:
        """Return every bar's readbacks, keyed by N of CSU-N."""
        bars: dict[str, dict[str, Any]] = json.loads(self._get("status"))
        return {int(name.rsplit("-", 1)[1]): fields for name, fields in bars.items()}

    def any_moving(self) -> bool:
        """Return whether any bar moves."""
        return bool(self._get("ismoving"))

    def enable(self, number: int) -> None:
        """Energise a bar's drive."""
        self._set(f"isenabled{number}", True)

    def set_velocity(self, number: int, velocity: float) -> None:
        """Set the profile velocity of a bar's later moves."""
        self._set(f"velocity{number}", velocity)

    def move_to(self, number: int, position: float) -> None:
        """Start an absolute move of one bar."""
        self._set(f"positionvalue{number}", position)

    def home(self, number: int) -> None:
        """Start one bar's homing sequence."""
        self._set(f"home{number}", True)

    def reset(self, number: int) -> None:
        """Clear a bar's latched fault."""
        self._set(f"reset{number}", True)

    def halt(self) -> None:
        """Stop every bar."""
        self._set("halt", True)

    def _get(self, keyword: str) -> Any:
        try:
            return self._client.get(f"{self._peer}.{keyword}")
        except self._errors as error:
            raise HardwareError(f"csu-hardware: {error}") from error

    def _set(self, keyword: str, value: Any) -> None:
        try:
            self._client.set(f"{self._peer}.{keyword}", value)
        except self._errors as error:
            raise HardwareError(f"csu-hardware: {error}") from error
