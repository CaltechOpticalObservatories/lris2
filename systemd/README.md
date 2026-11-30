# Running daemons under systemd

Operated with the `lris2` command, which comes from
[instrumentctl](https://github.com/CaltechOpticalObservatories/instrumentctl)
and is shared with the other instruments. All that is specific to LRIS2 is
`src/cli/instrument.toml`.

One template unit, `lris2@.service`, runs any `daemons/<script>` that is an
`Lris2Daemon` subclass taking `-c <config.yaml>` and blocking in
`daemon.serve()`. Each running daemon is an instance, `lris2@<name>`, backed by
an env file in `systemd/instances/`:

```sh
LRIS2_DAEMON=<path relative to daemons/, e.g. vacuum-gauge>
LRIS2_HOST=<the host it belongs on, so deploy refuses the wrong one>
```

Its config is `/etc/lris2/<name>.yaml`, deployed there from
`config/<subsystem>/<name>.yaml`.

## Host setup

Once per host, as an admin:

```bash
sudo apt install -y acl git curl
sudo git clone --recurse-submodules \
    https://github.com/CaltechOpticalObservatories/lris2 /opt/lris2/app
sudo /opt/lris2/app/systemd/install.sh l2dev alice   # operators to enrol
```

On the host that runs `rcam`, add `--extra camera`; see
[the camera daemon's module](#the-camera-daemons-module). Log out and back in
afterwards, for the new groups and `PATH`, then run `lris2 doctor`.

`install.sh` builds the venv with a pinned `uv` and hands over to
`lris2 install`, from
[instrumentctl](https://github.com/CaltechOpticalObservatories/instrumentctl#host-setup),
whose README describes each step. It creates the `lris2` account and the
`lris2-ops` group, enrols the operators named, and gives `/opt/lris2` and
`/etc/lris2` to that group, so operators pull, sync and edit configs without
sudo. It is safe to re-run and reports only what it changes.

Override `LRIS2_REPO_DIR`, `LRIS2_VENV_DIR` and `LRIS2_ETC_DIR` for other
paths.

## Secrets

Credentials and per-host settings live in `/etc/lris2/secrets.env`, which every
unit reads at start; restart a service after changing it.

| Variable | Host | Used by |
|---|---|---|
| `LRIS2_INFLUX_TOKEN` | lris2-137 | keygrabber |
| `LRIS2_PDU_USERNAME` | lris2-137, lris2-ethercat | `l2power` daemons |
| `LRIS2_PDU137_PASSWORD` | lris2-137 | `l2power_pdu_137`; the PDU's serial number |
| `LRIS2_PDUETHERCAT_PASSWORD` | lris2-ethercat | `l2power_pdu_ethercat`; the PDU's serial number |
| `LIBBY_RABBITMQ_URL` | lris2-ethercat | every daemon and the libby CLI on a host without the broker, e.g. `amqp://131.215.193.41` |
| `LRIS2_CSU_DEMO_PASSWORD` | lris2-ethercat | taking control in the [CSU demo](../scripts/csu_demo/README.md) |

## Day to day

Nothing below needs root, for anyone in `lris2-ops`:

```bash
lris2 deploy rpress        # copy its files here, enable, start
lris2 deploy --new         # every instance not deployed yet
lris2 status               # what is deployed, and is it running
lris2 restart rpress       # after editing /etc/lris2/rpress.yaml
lris2 logs rpress -f       # follow its log
lris2 doctor               # why isn't it working
```

Reading a keyword is `libby`. `/etc/profile.d/lris2.sh` puts the venv on
`PATH` and wires its TAB completion, so it works in a fresh login shell with
nothing to set up.

Do not activate a virtualenv to use them. One holding its own editable `lris2`
shadows the deployed package while the daemons keep using `/opt/lris2/app`,
which is a confusing way to lose an afternoon.

`doctor` checks the host and your account, and compares the installed unit and
polkit rule against what `install` would write now, so a host whose unit
predates a template change is reported rather than silently stale.

## Dashboard

A web page of every deployed daemon, with start, stop and restart. It has no
login and listens on loopback, so serve it once per host and tunnel to it:

```bash
sudo systemctl enable --now lris2-dashboard
ssh -L 8750:127.0.0.1:8750 <host>          # then open http://127.0.0.1:8750/
```

## Updating

```bash
git -C /opt/lris2/app pull
lris2 restart <name>
```

The venv installs the repo editable, so a pull alone moves the daemons and the
CLI. A change to the dependency list needs `sudo /opt/lris2/app/systemd/install.sh`
as well, which also picks up merged fixes in libby and the other git
dependencies.

## The camera daemon's module

`rcam` is optional, like any other daemon a host may not run, so neither its
dependencies nor its module are installed by default. On the host that runs
it, the `camera` extra builds `camera_interface` from lris2-camerad-instrument
into the venv. rcam reads its camerad config from a clone in `/opt/lris2/extra`,
`install.sh` builds the module from that clone instead of GitHub, and the
controller loads the ACF from `/etc/lris2/LRIS2.acf`:

```bash
sudo git clone https://github.com/CaltechOpticalObservatories/lris2-camerad-instrument \
     /opt/lris2/extra/lris2-camerad-instrument
cp /opt/lris2/extra/lris2-camerad-instrument/config/LRIS2.acf /etc/lris2/
sudo /opt/lris2/app/systemd/install.sh --extra camera
```

To change the module or its config, edit the clone, rerun `install.sh` and
`lris2 restart rcam`; keep a change with a pull request from the clone.

The extra is recorded in `/etc/lris2/extras`, so later runs keep it, and
`lris2 doctor` reports it if a plain `uv sync` removed it.

A new ACF takes effect once copied to `/etc/lris2/LRIS2.acf` and rcam
restarts. Without the module the daemon still starts and serves its keywords,
reporting `state: nocamera`.

## The CSU's EtherCAT master

The csu_hardware daemon drives the bars either through the PLC (`master: twincat`) or
as the EtherCAT master itself (`master: pysoem`), set under `hardware` in
`/etc/lris2/csu_hardware.yaml`. As soft master it owns `enp3s0` outright, cabled to the
first drive with no switch, and needs raw socket access, granted once:

```bash
sudo systemctl edit lris2@csu_hardware
#   [Service]
#   AmbientCapabilities=CAP_NET_RAW CAP_NET_ADMIN
```

To switch, with every bar disabled: move the drive chain's EtherCAT cable
between the PLC and `enp3s0`, set `master:` to match, then `lris2 restart csu_hardware`.

## The Galil driver's bindings

The `galil` driver imports `gclib`, whose Python bindings come from Galil's
own index and load Galil's `libgclib`, so they are an extra too. On a host
with Galil's `gclib` package installed:

```bash
sudo /opt/lris2/app/systemd/install.sh --extra galil
```
