"""Chart CSU drive temperature runs from the MTC logger CSV and the InfluxDB keyword archive."""

from __future__ import annotations

import argparse
import csv
import datetime
import math
import os
import re
import sys
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import numpy as np
from influxdb_client.client.influxdb_client import InfluxDBClient
from matplotlib.axes import Axes
from matplotlib.figure import Figure

TOKEN_ENV: Final = "LRIS2_INFLUX_TOKEN"
URL_ENV: Final = "LRIS2_INFLUX_URL"
DEFAULT_URL: Final = "http://meridian.caltech.edu:8086"
DEFAULT_ORG: Final = "caltech"
DEFAULT_BUCKET: Final = "LRIS2"
CSU_PEER: Final = "csu-hardware"
BOARDTEMP: Final = "boardtemp"
ISMOVING: Final = "ismoving"
KEYWORD: Final = re.compile(rf"^(?P<name>{BOARDTEMP}|{ISMOVING})(?P<bar>\d+)$")
FLUX: Final = """from(bucket: "{bucket}")
  |> range(start: {start}, stop: {stop})
  |> filter(fn: (r) => r.peer == "{peer}" and r._field == "value"
                       and r._measurement =~ /^({boardtemp}|{ismoving})[0-9]+$/)
  |> keep(columns: ["_time", "_measurement", "_value"])"""

# Conversion in the zephyr-hispec-mtc firmware: linear PT1000, both IOUTs sharing R1 (2 x 5.1 kOhm)
FIRMWARE_R0_OHM: Final = 1000.0
FIRMWARE_OHM_PER_C: Final = 3.85
FIRMWARE_REFERENCE_OHM: Final = 10200.0
# IEC 60751 Callendar-Van Dusen coefficients for 0 °C and above
CVD_A: Final = 3.9083e-3
CVD_B: Final = -5.775e-7
RTD_NOTE: Final = "RTDs uncalibrated"

STEADY_WINDOW: Final = datetime.timedelta(minutes=5)
COOLED_MARGIN_C: Final = 1.0
SECONDS_PER_MINUTE: Final = 60.0

# Categorical slots 1 to 3 in fixed order, then the recessive inks
CHIP_COLOR: Final = "#257de0"
BOARD_COLOR: Final = "#f47230"
AMBIENT_COLOR: Final = "#00b894"
OTHER_BARS_COLOR: Final = "#b3b3b3"
MOTION_COLOR: Final = "#e6e6e6"
FIGURE_SIZE: Final = (10.0, 5.0)
DPI: Final = 150


@dataclass(frozen=True)
class Series:
    """Samples of one trace, sorted by time."""

    times: tuple[datetime.datetime, ...] = ()
    values: tuple[float, ...] = ()

    @classmethod
    def from_samples(cls, samples: Iterable[tuple[datetime.datetime, float]]) -> Series:
        """Build a series from (time, value) samples in any order."""
        ordered = sorted(samples)
        return cls(tuple(t for t, _ in ordered), tuple(v for _, v in ordered))

    def window(self, start: datetime.datetime, end: datetime.datetime) -> Series:
        """Return the samples within [start, end]."""
        kept = [(t, v) for t, v in zip(self.times, self.values) if start <= t <= end]
        return Series(tuple(t for t, _ in kept), tuple(v for _, v in kept))

    def minutes_since(self, origin: datetime.datetime) -> np.ndarray:
        """Return the sample times as minutes after origin."""
        return np.array([(t - origin).total_seconds() / SECONDS_PER_MINUTE for t in self.times])

    def at(self, times: Sequence[datetime.datetime]) -> np.ndarray:
        """Interpolate the trace at the given times."""
        return np.interp([t.timestamp() for t in times],
                         [t.timestamp() for t in self.times], self.values)


@dataclass(frozen=True)
class Run:
    """One test window from the run log."""

    name: str
    start: datetime.datetime
    end: datetime.datetime


@dataclass(frozen=True)
class Telemetry:
    """CSU per-bar board temperatures and motion flags over a run."""

    boardtemp: Mapping[int, Series] = field(default_factory=dict)
    ismoving: Mapping[int, Series] = field(default_factory=dict)


@dataclass(frozen=True)
class Summary:
    """Headline numbers of one trace in one run."""

    trace: str
    start_c: float
    steady_c: float
    peak_c: float
    ambient_c: float
    cool_to_start_min: float | None
    cool_to_ambient_min: float | None


Fetch = Callable[[datetime.datetime, datetime.datetime], Telemetry]


def parse_utc(text: str) -> datetime.datetime:
    """Parse an ISO time, taking a naive one as UTC."""
    parsed = datetime.datetime.fromisoformat(text.strip())
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.UTC)


def read_runs(path: Path) -> list[Run]:
    """Read the run log CSV with columns name, start and end (UTC)."""
    with path.open(newline="", encoding="utf-8") as runs:
        return [Run(row["name"], parse_utc(row["start"]), parse_utc(row["end"]))
                for row in csv.DictReader(runs)]


def read_sensors(path: Path) -> dict[str, Series]:
    """Read the MTC logger CSV into a series per sensor column, skipping invalid readings."""
    samples: dict[str, list[tuple[datetime.datetime, float]]] = defaultdict(list)
    with path.open(newline="", encoding="utf-8") as log:
        for row in csv.DictReader(log):
            utc = parse_utc(row.pop("utc"))
            for sensor, celsius in row.items():
                if celsius:
                    samples[sensor].append((utc, float(celsius)))
    return {sensor: Series.from_samples(rows) for sensor, rows in samples.items()}


def firmware_resistance(celsius: float, reference_ohm: float) -> float:
    """Return the RTD resistance behind a logged reading, rescaled to reference_ohm."""
    logged_ohm = FIRMWARE_R0_OHM + FIRMWARE_OHM_PER_C * celsius
    return logged_ohm * reference_ohm / FIRMWARE_REFERENCE_OHM


def cvd_celsius(ohm: float) -> float:
    """Invert the Callendar-Van Dusen PT1000 curve."""
    ratio = ohm / FIRMWARE_R0_OHM
    return (-CVD_A + math.sqrt(CVD_A**2 - 4 * CVD_B * (1 - ratio))) / (2 * CVD_B)


def recompute_rtds(sensors: Mapping[str, Series], columns: Iterable[str],
                   reference_ohm: float) -> dict[str, Series]:
    """Reconvert the RTD columns with Callendar-Van Dusen and the given reference resistance."""
    recomputed = dict(sensors)
    for column in columns:
        if trace := sensors.get(column):
            recomputed[column] = Series(trace.times, tuple(
                cvd_celsius(firmware_resistance(c, reference_ohm)) for c in trace.values))
    return recomputed


def telemetry_from_records(
        records: Iterable[tuple[str, datetime.datetime, float | bool]]) -> Telemetry:
    """Group (keyword, time, value) records into per-bar series."""
    grouped: dict[str, dict[int, list[tuple[datetime.datetime, float]]]] = {
        BOARDTEMP: defaultdict(list), ISMOVING: defaultdict(list)}
    for keyword, time, value in records:
        match = KEYWORD.match(keyword)
        if match:
            grouped[match["name"]][int(match["bar"])].append((time, float(value)))
    return Telemetry(*({number: Series.from_samples(rows) for number, rows in grouped[name].items()}
                       for name in (BOARDTEMP, ISMOVING)))


@dataclass(frozen=True)
class InfluxArchive:
    """Query the keygrabber's csu-hardware keywords from InfluxDB."""

    url: str
    org: str
    bucket: str
    token: str = field(repr=False)

    def __call__(self, start: datetime.datetime, stop: datetime.datetime) -> Telemetry:
        """Fetch every bar's boardtemp and ismoving between start and stop."""
        flux = FLUX.format(bucket=self.bucket, start=start.isoformat(), stop=stop.isoformat(),
                           peer=CSU_PEER, boardtemp=BOARDTEMP, ismoving=ISMOVING)
        with InfluxDBClient(url=self.url, token=self.token, org=self.org) as client:
            tables = client.query_api().query(flux)
        return telemetry_from_records((record.get_measurement(), record.get_time(),
                                       record.get_value())
                                      for table in tables for record in table.records)


def motion_spans(moving: Series) -> list[tuple[datetime.datetime, datetime.datetime]]:
    """Return (start, end) spans where the flag is set, ending at the next clear sample."""
    spans: list[tuple[datetime.datetime, datetime.datetime]] = []
    began: datetime.datetime | None = None
    for time, value in zip(moving.times, moving.values):
        if value and began is None:
            began = time
        elif not value and began is not None:
            spans.append((began, time))
            began = None
    if began is not None:
        spans.append((began, moving.times[-1]))
    return spans


def first_time_below(trace: Series, after: datetime.datetime,
                     level: float) -> datetime.datetime | None:
    """Return the first sample time at or after `after` with the trace at or below level."""
    return next((t for t, v in zip(trace.times, trace.values) if t >= after and v <= level), None)


def summarize(trace_name: str, trace: Series, ambient_c: float) -> Summary:
    """Compute start, steady state, peak and cooling times of one trace."""
    values = np.array(trace.values)
    peak_index = int(values.argmax())
    peak_time = trace.times[peak_index]
    steady = trace.window(trace.times[-1] - STEADY_WINDOW, trace.times[-1])

    def minutes_to(level: float) -> float | None:
        cooled = first_time_below(trace, peak_time, level + COOLED_MARGIN_C)
        return None if cooled is None else (cooled - peak_time).total_seconds() / SECONDS_PER_MINUTE

    return Summary(trace=trace_name, start_c=float(values[0]),
                   steady_c=float(np.mean(steady.values)), peak_c=float(values[peak_index]),
                   ambient_c=ambient_c, cool_to_start_min=minutes_to(float(values[0])),
                   cool_to_ambient_min=minutes_to(ambient_c))


def new_axes(title: str, ylabel: str, run: Run) -> tuple[Figure, Axes]:
    """Return a figure with recessive grid and a minutes-since-start axis."""
    figure = Figure(figsize=FIGURE_SIZE, layout="constrained")
    axes = figure.add_subplot()
    axes.set_title(title, loc="left")
    axes.set_xlabel(f"Minutes since {run.start:%Y-%m-%d %H:%M} UTC")
    axes.set_ylabel(ylabel)
    axes.grid(color="#e6e6e6", linewidth=0.8)
    axes.set_axisbelow(True)
    for side in ("top", "right"):
        axes.spines[side].set_visible(False)
    return figure, axes


def shade_motion(axes: Axes, run: Run, moving: Series) -> None:
    """Shade the spans where the bar was moving."""
    for index, (began, ended) in enumerate(motion_spans(moving)):
        axes.axvspan((began - run.start).total_seconds() / SECONDS_PER_MINUTE,
                     (ended - run.start).total_seconds() / SECONDS_PER_MINUTE,
                     color=MOTION_COLOR, linewidth=0, label="Moving" if index == 0 else None)


def save(figure: Figure, path: Path) -> Path:
    """Write the figure as a PNG and return its path."""
    figure.savefig(path, dpi=DPI)
    return path


@dataclass(frozen=True)
class RtdSetup:
    """Where the RTDs sit: the bar whose EPOS4 carries one, and each one's logger column."""

    bar_number: int
    chip: str
    ambient: str


@dataclass(frozen=True)
class RunTraces:
    """The traces charted for one run, cut to its window."""

    run: Run
    setup: RtdSetup
    chip: Series
    board: Series
    ambient: Series
    moving: Series
    all_boards: Mapping[int, Series]

    def labelled(self) -> tuple[tuple[str, Series, str], ...]:
        """Return (label, trace, color) for the on-chip RTD, that bar's boardtemp and ambient."""
        number = self.setup.bar_number
        return ((f"RTD on bar {number} EPOS4", self.chip, CHIP_COLOR),
                (f"{BOARDTEMP}{number}", self.board, BOARD_COLOR),
                ("Ambient RTD", self.ambient, AMBIENT_COLOR))


def plot_temperatures(traces: RunTraces, out_dir: Path) -> Path:
    """Chart the three traces in °C with motion shaded."""
    run = traces.run
    figure, axes = new_axes(f"{run.name}: drive temperatures ({RTD_NOTE})", "Temperature (°C)", run)
    shade_motion(axes, run, traces.moving)
    for label, trace, color in traces.labelled():
        axes.plot(trace.minutes_since(run.start), trace.values, color=color, linewidth=2,
                  label=label)
    axes.legend(frameon=False)
    return save(figure, out_dir / f"{run.name}_temperature.png")


def plot_rise(traces: RunTraces, out_dir: Path) -> Path:
    """Chart the on-chip RTD and boardtemp as rise above ambient."""
    run = traces.run
    figure, axes = new_axes(f"{run.name}: rise above ambient ({RTD_NOTE})", "Above ambient (°C)",
                            run)
    shade_motion(axes, run, traces.moving)
    for label, trace, color in traces.labelled()[:2]:
        rise = np.array(trace.values) - traces.ambient.at(trace.times)
        axes.plot(trace.minutes_since(run.start), rise, color=color, linewidth=2, label=label)
    axes.legend(frameon=False)
    return save(figure, out_dir / f"{run.name}_rise.png")


def plot_all_bars(traces: RunTraces, out_dir: Path) -> Path:
    """Chart every bar's boardtemp, highlighting the bar carrying the RTD."""
    run = traces.run
    number = traces.setup.bar_number
    figure, axes = new_axes(f"{run.name}: {BOARDTEMP} of every bar", "Temperature (°C)", run)
    others = [trace for other, trace in sorted(traces.all_boards.items()) if other != number]
    for index, trace in enumerate(others):
        axes.plot(trace.minutes_since(run.start), trace.values, color=OTHER_BARS_COLOR,
                  linewidth=1, label="Other bars" if index == 0 else None)
    axes.plot(traces.board.minutes_since(run.start), traces.board.values, color=BOARD_COLOR,
              linewidth=2, label=f"{BOARDTEMP}{number}")
    axes.legend(frameon=False)
    return save(figure, out_dir / f"{run.name}_all_bars.png")


def run_traces(run: Run, setup: RtdSetup, sensors: Mapping[str, Series],
               telemetry: Telemetry) -> RunTraces:
    """Cut every trace to the run window, failing when a charted trace has no samples."""
    def cut(trace: Series | None, what: str) -> Series:
        if trace is None or not (windowed := trace.window(run.start, run.end)).times:
            raise ValueError(f"{run.name}: no {what} samples in the run window")
        return windowed

    number = setup.bar_number
    return RunTraces(run=run, setup=setup, chip=cut(sensors.get(setup.chip), setup.chip),
                     board=cut(telemetry.boardtemp.get(number), f"{BOARDTEMP}{number}"),
                     ambient=cut(sensors.get(setup.ambient), setup.ambient),
                     moving=telemetry.ismoving.get(number, Series()).window(run.start, run.end),
                     all_boards={other: trace.window(run.start, run.end)
                                 for other, trace in telemetry.boardtemp.items()})


def chart_run(traces: RunTraces, out_dir: Path) -> list[Summary]:
    """Save the run's charts and return a summary per charted drive trace."""
    plot_temperatures(traces, out_dir)
    plot_rise(traces, out_dir)
    plot_all_bars(traces, out_dir)
    ambient_c = float(np.mean(traces.ambient.values))
    return [summarize(label, trace, ambient_c) for label, trace, _ in traces.labelled()[:2]]


def format_cell(value: str | float | None) -> str:
    """Format a summary cell: one decimal for numbers, blank for never."""
    if value is None:
        return ""
    return value if isinstance(value, str) else f"{value:.1f}"


SUMMARY_COLUMNS: Final = ("Run", "Trace", "Start (°C)", "Steady (°C)", "Peak (°C)",
                          "Ambient (°C)", "Peak to start + 1 °C (min)",
                          "Peak to ambient + 1 °C (min)")


def summary_rows(summaries: Mapping[str, Sequence[Summary]]) -> list[list[str]]:
    """Return the formatted summary table rows, run by run."""
    return [[format_cell(cell) for cell in (run, s.trace, s.start_c, s.steady_c, s.peak_c,
                                            s.ambient_c, s.cool_to_start_min,
                                            s.cool_to_ambient_min)]
            for run, run_summaries in summaries.items() for s in run_summaries]


def write_summary(summaries: Mapping[str, Sequence[Summary]], out_dir: Path) -> None:
    """Write the summary table as CSV and as Markdown for the slides."""
    rows = summary_rows(summaries)
    with (out_dir / "summary.csv").open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(SUMMARY_COLUMNS)
        writer.writerows(rows)
    lines = ["| " + " | ".join(row) + " |"
             for row in (list(SUMMARY_COLUMNS), ["---"] * len(SUMMARY_COLUMNS), *rows)]
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def make_charts(runs: Sequence[Run], setup: RtdSetup, sensors: Mapping[str, Series],
                fetch: Fetch, out_dir: Path) -> dict[str, list[Summary]]:
    """Chart every run into out_dir, write the summary table, and return it by run."""
    out_dir.mkdir(parents=True, exist_ok=True)
    summaries = {run.name: chart_run(run_traces(run, setup, sensors, fetch(run.start, run.end)),
                                     out_dir)
                 for run in runs}
    write_summary(summaries, out_dir)
    return summaries


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sensors", type=Path, help="CSV written by mtc_logger.py")
    parser.add_argument("runs", type=Path, help="run log CSV: name,start,end (UTC ISO times)")
    parser.add_argument("--bar", type=int, required=True, help="bar whose EPOS4 carries the RTD")
    parser.add_argument("--chip", required=True, help="logger column of the RTD on the EPOS4")
    parser.add_argument("--ambient", required=True, help="logger column of the ambient RTD")
    parser.add_argument("--reference-ohm", type=float, default=FIRMWARE_REFERENCE_OHM,
                        help="reference resistance the RTD readings are ratioed against")
    parser.add_argument("--out", type=Path, default=Path("charts"), help="output folder")
    parser.add_argument("--org", default=DEFAULT_ORG)
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Chart the runs, querying InfluxDB with the token from the environment."""
    options = parse_args(argv)
    token = os.environ.get(TOKEN_ENV)
    if not token:
        print(f"set {TOKEN_ENV} to an InfluxDB read token", file=sys.stderr)
        return 1
    archive = InfluxArchive(url=os.environ.get(URL_ENV, DEFAULT_URL), org=options.org,
                            bucket=options.bucket, token=token)
    setup = RtdSetup(bar_number=options.bar, chip=options.chip, ambient=options.ambient)
    sensors = recompute_rtds(read_sensors(options.sensors), (setup.chip, setup.ambient),
                             options.reference_ohm)
    make_charts(read_runs(options.runs), setup, sensors, archive, options.out)
    print((options.out / "summary.md").read_text(encoding="utf-8"), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
