# CSU drive temperature tests

AIT tools for measuring EPOS4 drive temperatures with external RTDs on the MTC Nucleo board
(zephyr-hispec-mtc `app/` firmware), next to the drives' own `boardtempN` in InfluxDB.

## Log the Nucleo sensors

The firmware logs every sensor about every 1.2 s on its serial console. Plug the Nucleo into
the host's USB and log to a CSV (UTC timestamps, one column per sensor):

```bash
uv venv && uv pip install -r requirements.txt
uv run python mtc_logger.py --port /dev/ttyACM0 runs/2026-12-08.csv
```

On the Windows PLC PC the port is `COMn` (Device Manager, Ports). Stop with Ctrl-C. The logger refuses to overwrite an existing CSV, so start a new file per session.

## Chart the runs

Keep a run log CSV with one row per test window (UTC, ISO 8601):

```csv
name,start,end
T1,2026-12-09T18:00:00Z,2026-12-09T20:00:00Z
```

The chart script reads the logger CSV, fetches every bar's `boardtempN` and `ismovingN` for each
window from InfluxDB, and writes per run `<name>_temperature.png`, `<name>_rise.png` (above
ambient) and `<name>_all_bars.png`, plus `summary.csv` and `summary.md`:

```bash
export LRIS2_INFLUX_TOKEN=...   # read token for the LRIS2 bucket
uv run python temperature_charts.py runs/2026-12-08.csv runs/runlog.csv \
    --bar 3 --chip sensor-1 --ambient sensor-2 --out charts
```

`--chip` and `--ambient` name the logger columns of the RTD on the EPOS4 of bar `--bar` and of
the ambient RTD. Those two columns are reconverted from the firmware's linear PT1000 reading
with the Callendar-Van Dusen curve; `--reference-ohm` (default 10200, twice the 5.1 kΩ R1 that
both excitation currents share) rescales them to a measured reference. `LRIS2_INFLUX_URL` overrides the default
`http://meridian.caltech.edu:8086`.
Motion shading comes from `ismovingN`, which the keygrabber samples every 10 s, so moves shorter than that may not show.
