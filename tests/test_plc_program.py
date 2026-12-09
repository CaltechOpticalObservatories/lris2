"""The PLC motion server source against coo-ethercat's symbol contract and its generated files."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

from cooethercat.backends.twincat import SYMBOLS

PLC = Path(__file__).parent.parent / "plc"
SOURCE = PLC / "MotionServer.st"


def load_generator() -> ModuleType:
    """Import plc/gen_tc.py, which is a script rather than a package module."""
    spec = importlib.util.spec_from_file_location("gen_tc", PLC / "gen_tc.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def struct_members(name: str) -> set[str]:
    """Return the member names of one STRUCT declared in MotionServer.st."""
    match = re.search(rf"TYPE {name} :\s*STRUCT(.*?)END_STRUCT", SOURCE.read_text(encoding="utf-8"),
                      re.DOTALL)
    assert match is not None, f"{name} not declared"
    return set(re.findall(r"^\s*(\w+)\s*:", match[1], re.MULTILINE))


def test_every_contract_symbol_is_declared() -> None:
    """Every field coo-ethercat reads or writes is a member of the PLC's axis structs."""
    declared = {half: struct_members(f"ST_Axis{half}") for half in ("Cmd", "Sts")}
    for field, symbol in SYMBOLS.items():
        half, member = symbol.member.split(".")
        assert member in declared[half], f"{field}: {symbol.member} missing from ST_Axis{half}"


def test_generated_objects_match_the_source(tmp_path: Path) -> None:
    """The committed object files are what gen_tc.py makes of MotionServer.st."""
    load_generator().split(SOURCE, tmp_path)
    generated = {path.name: path.read_text(encoding="utf-8") for path in tmp_path.iterdir()}
    committed = {path.name: path.read_text(encoding="utf-8")
                 for path in (PLC / "csu-motion-server").iterdir()}
    assert generated == committed, "run python plc/gen_tc.py"
