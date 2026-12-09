"""Keywords of the l2power PDU daemons, against stub drivers."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from libby.keyword import Keyword
from libby.keyword_registry import KeywordRegistry

FOLDER = Path(__file__).parent.parent / "daemons" / "l2power"


def stub_driver(module_name: str, class_name: str) -> None:
    """Stand in for a vendor driver, since CI checks out lris2 without its submodules."""
    module = ModuleType(module_name)
    setattr(module, class_name, MagicMock)
    sys.modules[module_name] = module


def load_daemon(script: str) -> Any:
    """Import an extensionless l2power daemon script as a module, beside pdu_base."""
    sys.path.insert(0, str(FOLDER))
    loader = importlib.machinery.SourceFileLoader(script, str(FOLDER / script))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


stub_driver("lris2.driver.pdu.src.caparoc_pm_mb", "CaparocPmMb")
stub_driver("lris2.driver.pdu.src.emat08_10", "EatonEMAT")
caparoc = load_daemon("caparoc_pdu")
eaton = load_daemon("eaton_pdu")


class FakeCaparoc:  # pylint: disable=missing-function-docstring
    """Stand-in for CaparocPmMb with four channels."""

    def __init__(self) -> None:
        self.connected = False
        self.states = [False] * 4
        self.model, self.version, self.serial = "CAPAROC PM MB", "1.0.0", "1380067749"
        self.outlet_count = 4

    def connect(self, host: str, port: int) -> None:
        self.connected = bool(host) and port == 502

    def disconnect(self) -> None:
        self.connected = False

    def is_connected(self) -> bool:
        return self.connected

    def initialize(self) -> bool:
        return True

    def outlet_status(self, n: int) -> bool | None:
        return self.states[n - 1] if 1 <= n <= 4 else None

    def outlet_on(self, n: int) -> bool:
        self.states[n - 1] = True
        return True

    def outlet_off(self, n: int) -> bool:
        self.states[n - 1] = False
        return True

    def get_input_voltage(self) -> float:
        return 23.45

    def get_channel_current(self, n: int) -> float | None:
        return None if n == 4 else 0.1 * n


def keywords_of(daemon: Any) -> dict[str, Keyword]:
    """Register a daemon's keywords into a fresh registry and return them by name."""
    daemon.libby = SimpleNamespace(keyword_registry=KeywordRegistry())
    daemon._register_keywords()  # pylint: disable=protected-access
    return {keyword.name: keyword for keyword in daemon.libby.keyword_registry.drain()}


@pytest.fixture(name="daemon")
def daemon_fixture() -> Any:
    """A CAPAROC daemon wired to a stub driver."""
    daemon = caparoc.CaparocPdu()
    daemon.dev = FakeCaparoc()
    daemon.host, daemon.port, daemon.outlet_count = "192.168.30.212", 502, 4
    return daemon


def test_caparoc_connects_without_login(daemon: Any) -> None:
    """A Modbus PDU connects with only a host configured."""
    daemon._set_connected(True)  # pylint: disable=protected-access
    assert daemon.is_connected()


def test_lost_connection_reconnects(daemon: Any) -> None:
    """A keyword read reconnects a dropped connection, but not one switched off."""
    daemon._set_connected(True)  # pylint: disable=protected-access
    keywords = keywords_of(daemon)
    daemon.dev.disconnect()
    assert keywords["voltage"].handle({})["value"] == 23.45
    keywords["isconnected"].handle({"value": False})
    assert keywords["voltage"].handle({}).get("ok") is False


def test_caparoc_keywords(daemon: Any) -> None:
    """Channel and power module keywords register, outlet names and locks do not."""
    keywords = keywords_of(daemon)
    for name in ("state1", "current1", "alarms1", "trips1", "nominal1", "voltage",
                 "current", "temperature", "alarms", "reseterrors", "serial"):
        assert name in keywords
    assert "name1" not in keywords and "switchable1" not in keywords


def test_caparoc_switch_and_read(daemon: Any) -> None:
    """Writing state switches a channel; a failed read becomes an error reply."""
    daemon._set_connected(True)  # pylint: disable=protected-access
    keywords = keywords_of(daemon)
    assert keywords["state2"].handle({"value": True}).get("ok", True)
    assert daemon.dev.states[1] is True
    assert keywords["state2"].handle({})["value"] is True
    assert keywords["voltage"].handle({})["value"] == 23.45
    assert keywords["current3"].handle({})["value"] == pytest.approx(0.3)
    assert keywords["current4"].handle({}).get("ok") is False


def test_eaton_keeps_outlet_names_and_locks() -> None:
    """The Eaton daemon still registers outlet names and locks."""
    daemon = eaton.EatonPdu()
    daemon.outlet_count = 2
    keywords = keywords_of(daemon)
    assert {"name1", "switchable1", "power1", "state2"} <= keywords.keys()
