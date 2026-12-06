# Python 3 qi binding experiment

These scripts test whether the official Python 3 binding, `qi` 3.1.5, can stand
in for the `qi` 1.6.7 binding that the bridge's Python 2 agent uses. The
findings are in [docs/qi-python3-experiment.md](../../docs/qi-python3-experiment.md).

Nothing here is part of the bridge or its image.

| File | Purpose |
| --- | --- |
| `probe_desktop.py` | The comparison probe. Runs under both bindings. **Desktop brokers only**: it turns the simulated head and starts a walk. |
| `probe_robot.py` | The supervised check for a physical robot. It never commands a joint. |
| `idle_and_loss.py` | Holds an idle session, then reports what the client sees when the broker goes away. |
| `binary_crosscheck.py` | Shows how each binding sends and receives a string that is not valid UTF-8. |
| `startup_poll.py` | Opens a new session five times a second, to compare the bindings while a broker starts. |
| `results/` | Output of the runs on 6 December 2026. |

## Requirements

- The desktop NAOqi SDKs, `naoqi-sdk-2.1.4.13-linux64` and
  `naoqi-sdk-2.8.7.4-linux64`. They are proprietary and are not in this
  repository; do not add them.
- A Python 3.12 environment holding only the candidate binding:

  ```sh
  uv venv --python 3.12 /tmp/qi315
  uv pip install --python /tmp/qi315/bin/python qi==3.1.5
  ```

- A bridge image for the baseline, built with `make image`. Its Python 2 and
  `qi` 1.6.7 are used directly; the bridge itself is not started.

## Start the desktop brokers

Give each broker a scratch home directory, because it writes preferences and,
for 2.8.7, unpacks about 3.4 GB of packages there.

```sh
SDK=/path/to/naoqi-sdk-2.1.4.13-linux64
HOME=/tmp/naoqi214 LD_LIBRARY_PATH=$SDK/lib $SDK/bin/naoqi-bin \
    --broker-ip 127.0.0.1 --broker-port 9614 --disable-life \
    --writable-path /tmp/naoqi214

SDK=/path/to/naoqi-sdk-2.8.7.4-linux64
HOME=/tmp/naoqi287 LD_LIBRARY_PATH=$SDK/lib $SDK/bin/naoqi-bin \
    --qi-listen-url tcp://127.0.0.1:9628 --qi-standalone \
    --writable-path /tmp/naoqi287
```

The brokers open more than the port asked for. While it runs, the 2.1.4 broker
also listens on `0.0.0.0:15000`. The 2.8.7 broker starts a gateway on
`0.0.0.0:9559`, the standard NAOqi port, and a service on a random port on
every interface. Run them on a trusted network and stop them afterwards. The
2.8.7 broker starts helper processes that outlive it unless the whole process
group is stopped.

## Run the comparison

```sh
# Candidate binding
/tmp/qi315/bin/python probe_desktop.py tcp://127.0.0.1:9614

# Baseline: the image's Python 2 with qi 1.6.7
docker run --rm --network host -v "$PWD:/probe:ro" \
    -e PYTHONPATH=/opt/legacy/qi167 \
    -e LD_LIBRARY_PATH=/opt/legacy/qi167/qi/linux:/usr/lib/x86_64-linux-gnu:/opt/legacy/lib \
    --entrypoint /opt/legacy/bin/python2.7 nao-bridge-core \
    /probe/probe_desktop.py tcp://127.0.0.1:9614
```

Repeat with port 9628 for NAOqi 2.8.7. `binary_crosscheck.py` runs the same two
ways with `write` or `read` as a second argument.

`probe_desktop.py` exits with status 1 when any step fails. Two failures are
expected under both bindings and are discussed in the findings: cancelling a
motion future, and on 2.8.7 the legacy module callback.

`probe_desktop.py`, `binary_crosscheck.py` and `startup_poll.py` keep Python 2
syntax on purpose.
The local `ruff.toml` stops `ruff format` and the upgrade rules from changing
them.

## Run the hardware check

Only with an operator beside the robot, and with the bridge container stopped:

```sh
/tmp/qi315/bin/python probe_robot.py tcp://ROBOT:9559 --speak --touch \
    --microphone --listen tcp://THIS_COMPUTER_IP:0 --idle 300
```

Run it on NAOv5 first, then on NAO6. `--listen` must name an address the robot
can reach, because the robot connects back to deliver audio. Record the output
with the hardware results.
