# lris2

LRIS2 Instrument Control Software

## Structure

- `daemons/` – libby hardware daemons, one script per device type
- `config/` – one YAML per daemon instance, named for its `peer_id`
- `systemd/` – per-instance env files and the host setup script
- `grafana/` – Grafana dashboards, imported on meridian
- `gui/` – Graphical interfaces (`slitmaskgui`, `demo`)
- `scripts/` – AIT and utility scripts
- `src/driver/` – Hardware driver submodules
- `tests/` – Unit tests

## Quick start

```bash
# 1) Clone
git clone <repo-url>
cd lris2

# 2) Make sure submodule URLs are in sync
git submodule sync --recursive
git submodule update --init --recursive

# 3) Create the environment and install, editable
uv sync --all-packages --extra dev
```

`--all-packages` matters: the drivers under `src/driver/` are uv workspace
members, and a plain `uv sync` installs only this package's own dependencies.
Run commands through `uv run <command>`. Instrument hosts install with
`systemd/install.sh` instead; see [`systemd/README.md`](systemd/README.md).

## The camera daemon

`daemons/camera` serves the Archon as `lris2.rcam`: the generic camera
keywords, every declared bias channel, and the HeaterX setpoints and
temperatures. It needs more than the other daemons, since it drives camerad
in-process rather than over a socket:

```bash
uv sync --all-packages --extra camera    # builds the camera_interface module too
uv run daemons/camera -c config/r/rcam.yaml
```

On a deployed host it runs as a service and both checkouts live under
`/opt/lris2`; see [`systemd/README.md`](systemd/README.md).

Reading does not need the detector powered. Opening the link is enough:

```bash
libby modify lris2.rcam.isopen true
libby show "lris2.rcam.%"
```

A keyword write needs `loadfirmware` first, so the controller holds the
configuration camerad parsed; a write patches a single configuration line and
the line numbers have to agree. The controller also refuses to apply a bias
change while the detector is unpowered.

`config/r/rcam.yaml` names every channel that gets a keyword, and carries
the voltage limits for the four module 4 rails that have them.

## Submodules

This repo uses submodules under `src/driver/`:

| Submodule | Path | Import |
|-----------|------|--------|
| coo-ethercat | `src/driver/coo_ethercat` | `lris2.driver.coo_ethercat` |
| galil | `src/driver/galil` | `galil` (needs the `galil` extra) |
| pdu | `src/driver/pdu` | `lris2.driver.pdu.src` |
| sunpower | `src/driver/sunpower` | `lris2.driver.sunpower` |

### Pull the submodules

```bash
git submodule sync --recursive
git submodule update --init --recursive
```

### Update to the latest on a tracked branch (e.g., main)

> Only do this if you intend to move submodule pointers and commit them.

```bash
# One-off refresh to submodules' tracked branches
git submodule update --remote --merge --recursive

# Record updated pointers in parent repo
git add .gitmodules .
git commit -m "Update submodules to latest on main"
```

## Running the daemons

Each daemon takes its config with `-c` and serves keywords over libby
(RabbitMQ by default), addressed as `lris2.<peer_id>.<keyword>`:

```bash
daemons/vacuum-gauge -c config/lris2_rpress.yaml
libby show lris2.rpress.pressure1
```

The `libby` CLI reads `~/.libby/cli_config.yaml`; on the instrument host it
needs only:

```yaml
transport: rabbitmq
rabbitmq_url: amqp://localhost
```

The PDUs are the exception: like hispec's `hspower`, they form their own
group, `l2power`, one peer per PDU. `daemons/l2power/` holds a shared base
and one script per PDU family:

```bash
uv run daemons/l2power/eaton_pdu -c config/l2power/l2power_pdu_137.yaml
uv run daemons/l2power/caparoc_pdu -c config/l2power/l2power_pdu_ethercat_dc.yaml
libby modify l2power.pdu-137.state3 false
```

A daemon or libby CLI on another host reaches the instrument broker through
`LIBBY_RABBITMQ_URL` in `/etc/lris2/secrets.env`, which overrides a
`rabbitmq_url` in the daemon config; `install.sh` exports it to login shells. The broker admits remote guests with
`loopback_users = none` in `/etc/rabbitmq/rabbitmq.conf`. Every variable that
goes in `secrets.env` is listed in [`systemd/README.md`](systemd/README.md#secrets).

For running daemons as services, see [`systemd/README.md`](systemd/README.md).

## The CSU

Two daemons serve the configurable slit unit:

- `lris2.csu-hardware` (`daemons/csu/hardware`): every bar's position,
  velocity, enable, halt, reference (`home{n}`, `homed{n}`), travel limits (`limits{n}`),
  fault, and whether its drive is on the bus in EtherCAT OP (`online{n}`), plus
  drive telemetry (board temperature, I2t, current, supply), for engineering,
  telemetry and debugging.
  It drives the PLC motion server over ADS through coo-ethercat. While the PLC
  is unreachable, bar keywords fail at once and `plcstate` reads `unreachable`.
  Bar and telemetry keywords accept readings up to 0.5 s old, cached in
  coo-ethercat, so a dump of every keyword reads the PLC and each drive object
  once; any write clears the cache.
- `lris2.csu` (`daemons/csu/csu`): the CSU as slits on rows, for
  the slitmask GUI and observers. It moves bars only through csu-hardware.

```bash
uv run daemons/csu/hardware -c config/csu/csu_hardware.yaml
uv run daemons/csu/csu -c config/csu/csu.yaml
libby modify lris2.csu.mask '{"5": [0.0, 20.0], "1": [5.0, 250.0]}'
```

The csu daemon's keywords:

| Keyword | Does |
|---|---|
| `mask` | Every slit as `{row: [x mm, width mm]}`; a write moves the placed bars of each row named |
| `rows` | Rows of the CSU, numbered from 1 at the top |
| `geometry` | `opening_mm`, `center_mm` and `min_width_mm` from `config/csu/csu.yaml` |
| `velocity` | Bar velocity in mm/s for mask moves |
| `reset` | Clear the fault of every faulted placed bar |
| `stop` | Stop every bar, abandoning the command in progress |
| `state` | `idle`, `uncalibrated`, `busy`, `moving`, `homing`, `fault` or `unreachable` |
| `calibrated` | Every placed bar's position is referenced |
| `lasterror` | Why the last command failed |
| `ismoving` | Any bar is moving |
| `status` | Each row's slit and its left and right bar's position, motion and fault |

A mask uses the slitmask GUI's coordinates: `x` is the slit center measured
from the CSU center, and `row` is the GUI's `bar_id + 1`. The left and right bar
of a row form a pair, from `placement` in `config/csu/csu.yaml`; a row
with only one bar placed still makes a slit, open to the far end of the 260 mm
opening. A mask is checked before any bar moves: every slit must lie inside the
opening and need only placed bars, a bar pair's slit must be at least
`geometry.min_width_mm` (0.5 mm) wide, and none of its bars may be moving,
faulted or uncalibrated. A mask moves the bars that open their slits first, and
those that close them once the first have stopped.

`mask` and `reset` answer once the command is accepted and run in
the background: `state` reads `busy` until the bars settle, and another command
is refused until then, except `stop`. A command csu-hardware refuses midway
leaves `state` at `fault` and its reason in `lasterror`.

The bars have incremental encoders, so a bar's position means nothing until it
is referenced, and again after the drives or TwinCAT restart. Calibrate each
bar in the browser demo: take control, jog the bar fully open while watching
the webcam, then press Set position with 0. Nothing moves; the PLC's NC axis
takes 0 at that spot and reports the bar homed. A bar's travel limits apply
once it is homed: `config/csu/csu_hardware.yaml` sets them to 0 to 260 mm in its
closing direction. Set limits in the demo (or a write to `limits{n}`) replaces
them until csu-hardware restarts; settled values go into the config.

The PLC program's source is `plc/MotionServer.st`. After editing it, run
`python plc/gen_tc.py` to regenerate the object files in
`plc/csu-motion-server/`, then `plc/setup-csu.ps1 -Activate` on the XAE PC to
install and activate them. The script turns on InfoData State for each drive box
and links it into the PLC, so the PLC knows which drives are in OP.
`-DriveBoxes` lists the XAE path of the drive box behind each NC axis, in axis
order; the default matches the lab:

```powershell
.\plc\setup-csu.ps1 -Solution <solution.sln> -Activate
```

Activate the PLC before reinstalling csu-hardware on lris2-ethercat: its status
reads need the program's `Sts.bOnline`.

The EtherCAT layout in XAE:

- One master, `Device 3 (EtherCAT)`, on the CX port `em0`.
- Boxes `Drive 1 (EPOS4)` to `Drive 23 (EPOS4)` in one line in box order, with no
  coupler or junctions. NC `Axis N` drives `Drive N`, which is bar CSU-(N-1).
- All drives share the default sync unit.
- CAPAROC channel 3 powers CSU-11 to CSU-16. Channel 4 must be on for the line
  to reach OP.

The browser demo in [`scripts/csu_demo`](scripts/csu_demo/README.md) drives the
bars through `lris2.csu-hardware` and lays them out from the csu daemon's
`placement`.

## The rotator

`daemons/rotator/rotator_control.py` drives the instrument rotator on its Galil
DMC-4143 through the `galil` driver: angles in degrees from the cable wrap
centre, soft limits inside the +/-265 deg hard stops, and move, slew, track,
unwind and halt. Motion is refused while ELO or the abort input is active or the
axis is off. The setup program runs a watchdog thread on the controller that
stops the axis when the library's heartbeat has been silent for `watchdog_s`,
so motion never outlives the host. `config/rot/rot.yaml` holds the scaling,
limits and speeds.

Tracking starts from any angle: while the target is more than `track_handover_s`
away at slew speed the axis jogs at slew speed, then the tracking law (demand
rate plus proportional and integral terms on the error) takes over. The mode is
`acquiring` until the error has stayed within `track_tolerance_deg` for
`track_settle_s`, then `tracking`. Demands are extrapolated by a quadratic
through the last three; a jump over `max_track_step_deg` or a reversal restarts
the fit. Non-finite, out-of-order or too fast demands are refused, and tracking
faults after `demand_timeout_s` without one.

With
only the controller connected, `feedback: reference` reads the angle from the
commanded position, and `rot_dryrun.dmc` sets axis B up to run its profile with
zero output.

## Testing

Tests mirror the `src/` layout under `tests/`.

To run tests from the project root:

```bash
pytest
```

## Contributing

1. Create a feature branch.
2. Include tests for new behavior.
3. Run `pytest` before opening a PR.