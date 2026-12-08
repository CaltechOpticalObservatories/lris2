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
