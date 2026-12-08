"""Tests for the MTC serial temperature logger."""

import io

from mtc_logger import parse_temperatures, write_csv

LINE = ("[00:01:23.456,000] <inf> main_app: Temperatures: "
        "sensor-1=21.65 C sensor-2=-3.50 C adc-chip=19.81 C\r\n")


def test_parse_temperatures_reads_every_sensor() -> None:
    """Read each sensor of a firmware log line in °C."""
    assert parse_temperatures(LINE) == {"sensor-1": 21.65, "sensor-2": -3.5, "adc-chip": 19.81}


def test_parse_temperatures_keeps_invalid_sensor_as_none() -> None:
    """Keep an invalid sensor as None so its column stays."""
    line = "<inf> main_app: Temperatures: sensor-1=invalid sensor-2=22.00 C"
    assert parse_temperatures(line) == {"sensor-1": None, "sensor-2": 22.0}


def test_parse_temperatures_ignores_other_lines() -> None:
    """Return None for log lines without temperatures."""
    assert parse_temperatures("<inf> main_app: Sensor thread started (period: 500ms)") is None


def test_write_csv_writes_header_once_and_skips_noise() -> None:
    """Write one header, then a row per temperature line with invalid readings blank."""
    out = io.StringIO()
    lines = ["<inf> main_app: All threads started\n", LINE,
             LINE.replace("sensor-1=21.65 C", "sensor-1=invalid")]
    assert write_csv(lines, out) == 2
    rows = out.getvalue().splitlines()
    assert rows[0] == "utc,sensor-1,sensor-2,adc-chip"
    assert rows[1].endswith(",21.65,-3.5,19.81")
    assert rows[2].endswith(",,-3.5,19.81")
