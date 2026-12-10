"""Log the MTC Nucleo board's serial temperature lines to a CSV with UTC timestamps."""

from __future__ import annotations

import argparse
import csv
import datetime
import re
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Final, TextIO

import serial

DEFAULT_BAUD: Final = 115200
TEMPERATURES_MARKER: Final = "Temperatures:"
READING: Final = re.compile(r"(?P<sensor>[\w-]+)=(?:(?P<celsius>-?\d+(?:\.\d+)?) C|invalid)")


def parse_temperatures(line: str) -> dict[str, float | None] | None:
    """Return sensor id to °C (None when invalid) for a `Temperatures:` log line, else None."""
    _, marker, readings = line.partition(TEMPERATURES_MARKER)
    if not marker:
        return None
    return {
        match["sensor"]: float(match["celsius"]) if match["celsius"] is not None else None
        for match in READING.finditer(readings)
    }


def serial_lines(device: serial.Serial) -> Iterator[str]:
    """Yield decoded lines from the serial port until it closes."""
    while device.is_open:
        raw = device.readline()
        if raw:
            yield raw.decode("utf-8", errors="replace")


def write_csv(lines: Iterable[str], out: TextIO) -> int:
    """Write a row per temperature line, columns fixed by the first; return the row count."""
    writer: csv.DictWriter[str] | None = None
    rows = 0
    for line in lines:
        readings = parse_temperatures(line)
        if not readings:
            continue
        if writer is None:
            writer = csv.DictWriter(out, fieldnames=["utc", *readings], extrasaction="ignore")
            writer.writeheader()
        utc = datetime.datetime.now(datetime.UTC).isoformat(timespec="milliseconds")
        writer.writerow({"utc": utc, **{sensor: "" if value is None else value
                                        for sensor, value in readings.items()}})
        out.flush()
        rows += 1
    return rows


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="/dev/ttyACM0", help="serial device of the Nucleo")
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    parser.add_argument("out", type=Path, help="new CSV to write; an existing file is refused")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Log until interrupted."""
    args = parse_args(argv)
    try:
        with (serial.Serial(args.port, args.baud, timeout=5) as device,
              args.out.open("x", newline="", encoding="utf-8") as out):
            rows = write_csv(serial_lines(device), out)
    except KeyboardInterrupt:
        return 0
    print(f"serial port closed after {rows} rows", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
