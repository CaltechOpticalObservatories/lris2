"""Tests for the CSU temperature chart script, with telemetry injected in place of InfluxDB."""

import datetime
from pathlib import Path

import pytest

from temperature_charts import (FIRMWARE_REFERENCE_OHM, RtdSetup, Run, Series, Telemetry,
                                cvd_celsius, firmware_resistance, make_charts, motion_spans,
                                read_runs, read_sensors, recompute_rtds, summarize,
                                telemetry_from_records)

START = datetime.datetime(2026, 12, 9, 18, 0, tzinfo=datetime.UTC)
SETUP = RtdSetup(bar_number=3, chip="sensor-1", ambient="sensor-2")


def minutes(n: float) -> datetime.datetime:
    """Return the time n minutes after START."""
    return START + datetime.timedelta(minutes=n)


def series(*points: tuple[float, float]) -> Series:
    """Build a series from (minute, value) pairs."""
    return Series.from_samples((minutes(m), v) for m, v in points)


def test_read_sensors_skips_invalid_readings(tmp_path: Path) -> None:
    """Keep a sensor's valid samples and drop its blank ones."""
    log = tmp_path / "log.csv"
    log.write_text("utc,sensor-1,sensor-2\n"
                   "2026-12-09T18:00:00.000+00:00,30.5,21.0\n"
                   "2026-12-09T18:00:01.200+00:00,,21.1\n", encoding="utf-8")
    sensors = read_sensors(log)
    assert sensors["sensor-1"].values == (30.5,)
    assert sensors["sensor-2"].times[1] == START + datetime.timedelta(seconds=1.2)


def test_read_runs_takes_naive_times_as_utc(tmp_path: Path) -> None:
    """Read run windows, treating times without an offset as UTC."""
    log = tmp_path / "runs.csv"
    log.write_text("name,start,end\nT1,2026-12-09T18:00:00,2026-12-09 19:00:00Z\n",
                   encoding="utf-8")
    assert read_runs(log) == [Run("T1", START, minutes(60))]


def test_telemetry_from_records_groups_by_bar_and_sorts() -> None:
    """Group boardtemp and ismoving per bar, ignoring other keywords."""
    telemetry = telemetry_from_records([("boardtemp3", minutes(1), 41.0),
                                        ("boardtemp3", minutes(0), 40.0),
                                        ("ismoving3", minutes(0), True),
                                        ("current3", minutes(0), 0.2)])
    assert telemetry.boardtemp[3] == series((0, 40.0), (1, 41.0))
    assert telemetry.ismoving[3].values == (1.0,)
    assert set(telemetry.boardtemp) == {3}


def test_motion_spans_end_at_next_clear_sample() -> None:
    """Close a span at the first clear sample and at the end of the data."""
    moving = series((0, 0), (1, 1), (2, 1), (3, 0), (4, 1), (5, 1))
    assert motion_spans(moving) == [(minutes(1), minutes(3)), (minutes(4), minutes(5))]


def test_summarize_measures_peak_and_cooling() -> None:
    """Report peak, steady state and the minutes from peak back near start and ambient."""
    trace = series((0, 40.0), (10, 50.0), (20, 40.5), (30, 30.0), (40, 30.0))
    summary = summarize("boardtemp3", trace, ambient_c=29.5)
    assert (summary.start_c, summary.peak_c, summary.steady_c) == (40.0, 50.0, 30.0)
    assert summary.cool_to_start_min == pytest.approx(10.0)
    assert summary.cool_to_ambient_min == pytest.approx(20.0)


def test_summarize_leaves_cooling_blank_when_never_cooled() -> None:
    """Return None when the trace never comes back within the margin."""
    summary = summarize("boardtemp3", series((0, 20.0), (10, 40.0)), ambient_c=20.0)
    assert summary.cool_to_start_min is None


def test_make_charts_writes_pngs_and_summary(tmp_path: Path) -> None:
    """Write three PNGs per run and the summary table from injected telemetry."""
    sensors = {"sensor-1": series((0, 30.0), (5, 45.0), (10, 35.0)),
               "sensor-2": series((0, 21.0), (10, 21.5))}
    telemetry = Telemetry(boardtemp={3: series((0, 35.0), (5, 52.0), (10, 40.0)),
                                     4: series((0, 34.0), (10, 39.0))},
                          ismoving={3: series((0, 0), (2, 1), (4, 0))})
    windows: list[tuple[datetime.datetime, datetime.datetime]] = []

    def fetch(start: datetime.datetime, stop: datetime.datetime) -> Telemetry:
        windows.append((start, stop))
        return telemetry

    summaries = make_charts([Run("T3", START, minutes(10))], SETUP, sensors, fetch,
                            tmp_path / "charts")
    assert windows == [(START, minutes(10))]
    assert [s.trace for s in summaries["T3"]] == ["RTD on bar 3 EPOS4", "boardtemp3"]
    for chart in ("temperature", "rise", "all_bars"):
        assert (tmp_path / "charts" / f"T3_{chart}.png").stat().st_size > 0
    table = (tmp_path / "charts" / "summary.md").read_text(encoding="utf-8").splitlines()
    assert table[2].startswith("| T3 | RTD on bar 3 EPOS4 | 30.0 |")


def test_make_charts_rejects_run_without_board_samples(tmp_path: Path) -> None:
    """Fail loudly when InfluxDB has no boardtemp for the bar in the window."""
    sensors = {"sensor-1": series((0, 30.0)), "sensor-2": series((0, 21.0))}
    with pytest.raises(ValueError, match="boardtemp3"):
        make_charts([Run("T1", START, minutes(1))], SETUP, sensors, lambda *_: Telemetry(),
                    tmp_path)


@pytest.mark.parametrize(("ohm", "celsius"), [(1000.0, 0.0), (1077.935, 20.0), (1232.419, 60.0)])
def test_cvd_celsius_matches_iec_60751(ohm: float, celsius: float) -> None:
    """Invert the PT1000 curve at its IEC 60751 resistances."""
    assert cvd_celsius(ohm) == pytest.approx(celsius, abs=1e-3)


def test_firmware_resistance_inverts_linear_conversion() -> None:
    """Recover the firmware's resistance and rescale it to another reference."""
    assert firmware_resistance(20.0, FIRMWARE_REFERENCE_OHM) == pytest.approx(1077.0)
    assert firmware_resistance(0.0, 2 * FIRMWARE_REFERENCE_OHM) == pytest.approx(2000.0)


def test_recompute_rtds_converts_only_rtd_columns() -> None:
    """Reconvert the named RTD columns and leave the others as logged."""
    sensors = {"sensor-1": series((0, 20.243)), "adc-chip": series((0, 14.0))}
    recomputed = recompute_rtds(sensors, ("sensor-1", "sensor-2"), FIRMWARE_REFERENCE_OHM)
    assert recomputed["sensor-1"].values[0] == pytest.approx(20.0, abs=1e-3)
    assert recomputed["adc-chip"] == sensors["adc-chip"]
    assert "sensor-2" not in recomputed
