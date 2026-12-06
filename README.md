# NAO Bridge

NAO Bridge lets applications observe and control a NAO through HTTP and Server-Sent
Events (SSE). Explore the API in the bundled Swagger UI or use the synchronous and
asynchronous Python clients. One container serves one robot. A modern Python
process runs the API and a thin Python 2 agent talks to the NAOqi SDK.

## Install the 0.2.0 release

Use the matching Docker image and Python client for this release. On a Linux
amd64 host that can reach NAO, replace the example IP address with the robot's:

```bash
docker run --rm --init --name nao-bridge -p 127.0.0.1:3000:3000 \
  -e NAO_IP=192.168.1.100 davesnowdon/nao-bridge:0.2.0
```

Open <http://127.0.0.1:3000/docs> to explore the API. To write a Python
application, install the SDK in a Python 3.10 or newer environment:

```bash
python -m pip install "nao-bridge-client==0.2.0"
```

Applications using `NAOBridgeClient` or `/api/v1` need changes to use 0.2.0.
To keep an existing app running, pin both `nao-bridge-client==0.1.5` and
`davesnowdon/nao-bridge:0.1.5`. See [Coming from v1](#coming-from-v1)
when you are ready to migrate.

## How the API works

- **Discovery and state.** Use `GET /api/robot` for identity and connection status,
  `GET /api/robot/capabilities` for features available on this connection, and
  `GET /api/state` for observations such as joint angles and sensor readings.
  Each state group reports the age and quality of its measurements. These reads
  work without a session.
- **Sessions and operations.** A session is a renewable lease for the commands,
  subscriptions and ongoing activities your app starts. Apps can share the robot
  while the bridge prevents conflicting use of resources such as the same joints
  or speaker. A finite command returns an operation to follow through completion.
  HTTP 202 confirms acceptance. The operation reports success, failure,
  cancellation or an unknown outcome when confirmation is unavailable. Closing
  or expiring a session initiates cleanup of its work.
- **Events and observations.** SSE delivers live updates such as touch, speech
  recognition, operation changes and sampled state. A reconnect reports a gap
  and sends current observations. Read retained operations to reconcile their
  outcomes after a gap. Active sources such as sonar and face detection have
  their own managed observers, which request data for the session to receive.
- **Profiles, trajectories and sequences.** A profile applies a named set of
  autonomy settings. A trajectory is a timed series of joint targets. A sequence
  is a finite script that can run actions in order or in parallel. The bridge
  executes the timing and coordinates cancellation. The app decides what to
  capture, where to walk or what to present.
- **Recordings and assets.** Recordings capture samples, video or microphone
  audio for a bounded time. Captures and recordings produce downloadable assets.
  Metadata includes completion status and a checksum. An optional Docker volume
  keeps the files across container replacement.

The same [HTTP and SSE contract](contracts/README.md) serves Swagger, the Python
SDK and other clients. Read the [API coverage map](docs/api-coverage.md) for the
available routes, or the [release evidence](docs/release-readiness.md) for what has
been verified on robot hardware.

## Run without a robot

Install uv and run these commands from the repository root.

```bash
make install
uv run --project server nao-bridge --backend fake --asset-directory /tmp/nao-bridge-assets
```

The fake backend listens at `http://127.0.0.1:3000`. It simulates robot state and
commands, and the asset directory lets you try captures and recordings. Use
the [native fixture](#run-the-native-sdk-fixture) when you need synthetic touch
events. If port 3000 is in use, add `--port 3001` and use that port in the
browser and examples below.

## Run with a real NAO

To test a source checkout, build the image locally. It bundles the API server
and the Python 2 NAOqi agent. Run these commands from the repository root on
a Linux amd64 host that can reach the robot. Replace `192.168.1.100` with your
NAO's IP address.

```bash
make image
docker run --rm --init --name nao-bridge \
  -p 127.0.0.1:3000:3000 \
  -e NAO_IP=192.168.1.100 \
  nao-bridge-core
```

In another terminal, check that the bridge has connected to the robot.

```bash
curl -fsS http://127.0.0.1:3000/api/robot
```

Look for `"backend":"naoqi"` and `"connection":"connected"` in the response, then
open Swagger UI at <http://127.0.0.1:3000/docs>. If port 3000 is already in use,
change the host-side mapping to `-p 127.0.0.1:3001:3000` and use port 3001 in
the URLs. Press Ctrl+C in the Docker terminal to stop the bridge.

## Explore the API in a browser

Open <http://127.0.0.1:3000/docs>. Swagger UI and its assets are bundled. Expand
an endpoint and click **Try it out**, then **Execute**. Swagger adds the
`/api` prefix to its requests.

1. Run `GET /robot` to see the robot identity, connection and backend.
2. Open a session with `POST /sessions` and `{"name":"swagger-demo"}`. Copy its
   `id` into the **X-Session-ID** header field on the following requests. The
   default lease is 30 seconds. To keep it open while exploring, send
   `PATCH /sessions/{session_id}` with the same ID in the path and header and
   body `{}`. The response gives the expiry and suggested renewal interval.
3. Run `POST /speech/utterances` with `{"text":"Hello from NAO Bridge"}`.
   The response includes the ID of the speech operation.
4. Read `GET /operations/{operation_id}` with that ID. A `succeeded` result means
   the backend confirmed the utterance finished. On the fake backend the
   utterance is simulated.
5. Close the session with `POST /sessions/{session_id}/close` and `{}`. This
   returns a cleanup operation. Use the same operation read to check its outcome.

Follow the [HTTP walkthrough](docs/http-api.md) for raw requests and the
[Python events example](clients/python/examples/events.py) for live SSE. Swagger
can create a subscription and show its configuration. Use an SSE client to
follow events as they arrive.

## Run a command from a shell

The Python package installs `nao-bridge-client`, which runs one command and
exits. Each command opens a session, waits for the outcome and closes the
session.

```bash
nao-bridge-client say "Hello from NAO Bridge"
nao-bridge-client capture photo.png
```

Both use `http://127.0.0.1:3000`. Pass `--bridge` for another address. `say`
prints the operation ID and its outcome. Add `--ready-timeout 60` to wait for
speech while the robot boots. The bridge itself must already be running.
`capture` saves a PNG and then removes the bridge's copy. Pass `--keep` to
leave it in the asset store. It refuses an existing file before taking a photo
unless you pass `--overwrite`. Run `nao-bridge-client say --help` or
`nao-bridge-client capture --help` for the remaining options.

Without Python, two requests make the robot speak. The first opens a session
and the second sends the utterance. This example uses `jq` to read the session
ID.

```bash
SID=$(curl -fsS -X POST http://127.0.0.1:3000/api/sessions \
  -H 'Content-Type: application/json' -d '{"name":"shell"}' | jq -r .id)
curl -fsS -X POST http://127.0.0.1:3000/api/speech/utterances \
  -H "X-Session-ID: $SID" -H 'Content-Type: application/json' \
  -d '{"text":"Hello from NAO Bridge"}'
```

The session lasts 30 seconds unless renewed, and its expiry cancels work that
is still running. Follow the [HTTP walkthrough](docs/http-api.md) to renew the
session, read the outcome or fetch a photo.

## Use the Python client

The same workflow uses a Python context manager. The SDK opens the session on
the first command or subscription, renews it and closes it on context exit.
`say()` waits for completion by default. Pass `wait=False` to get an operation
handle right after acceptance.

During robot startup the bridge can be connected while NAOqi is still loading
voices. The bridge rejects early speech commands without queuing them.
`wait_ready()` polls the read-only speech options for up to a minute and raises
`SpeechReadyTimeout` if speech stays unavailable.

```python
from nao_bridge_client import Nao

with Nao("http://127.0.0.1:3000") as nao:
    nao.speech.wait_ready(timeout=60)
    operation = nao.speech.say("Hello from NAO Bridge", timeout=10)
    print(operation.id, operation.status)
```

Run the [speech example](clients/python/example_usage.py) with
`uv run --project clients/python python clients/python/example_usage.py`.
Pass the bridge URL as the last argument if it uses another port. See the
[Python client guide](clients/python/README.md) for `AsyncNao` and the domain helpers. [The client contract guide](docs/client-contract.md) explains the
lifecycle for anyone implementing another client.

## Coming from v1

The rewrite uses `/api` and the Python `Nao` and `AsyncNao` clients. These are the
entry points for three common v1 tasks.

| Task | v1 | Rewrite |
| --- | --- | --- |
| Check status | `GET /api/v1/status` | `GET /api/robot` for connection, `GET /api/robot/capabilities` for features, and `GET /api/state` for observations |
| Say something | `POST /api/v1/speech/say`, or `client.say(...)` | `nao-bridge-client say "..."` from a shell, `nao.speech.say(...)` in Python, or `POST /api/speech/utterances` with a session and follow the operation |
| Take a picture | `GET /api/v1/vision/top/vga?format=jpeg` | `nao-bridge-client capture photo.png` from a shell. In Python use `nao.vision.capture(...)` and `nao.assets.download(...)`. Over HTTP, `POST /api/vision/captures`, wait for the operation, then download its PNG asset. |

## Examples

- [Recorder](examples/recorder/README.md) captures measured joint poses; edits and
  plays trajectories; and downloads sample and media recordings.
- [Wanderer](examples/wanderer/README.md) reacts to live observations, takes
  bounded steps and saves photos alongside pose metadata.
- [Keyboard drive](examples/keyboard/README.md) uses continuous velocity while you
  hold a key and requests a stop on release. The agent
  requests a stop when client updates expire. If the agent or its connection to
  the robot is lost, physical stopping is unverified.
- [Presentation](examples/presentation/README.md) validates and runs a sequence
  with speech, a gesture and lights in parallel.

## Container deployment

Browser apps can connect from any origin without bridge configuration. CORS
preflight requests and session headers are supported automatically.

Run one API process per robot; multiworker deployment is unsupported.
`/health/live` stays available during robot/agent loss; `/health/ready` reports
whether the robot connection is ready. The API restarts a failed agent while
retaining its own diagnostics and in-memory operation state.

An API restart starts a new bridge instance with empty sessions, operations,
subscriptions and retry history. Nothing is resumed or replayed. Previously
submitted robot work may still be running; restarting the bridge does not
establish its outcome. The container records to `/var/lib/nao-bridge/assets` by
default. A volume is optional: mount that directory to retain recording assets
when replacing/removing a container. Its metadata stores files, never sessions or
operations. Without a mount, assets last only as long as the container filesystem.

For persistent recordings, add `--mount type=volume,source=nao-bridge-assets,target=/var/lib/nao-bridge/assets`
before the image name. Reuse the same volume for that robot when replacing the
container. Docker creates the named volume on first use.

Storage defaults are a 256 MiB content quota, 256 retained/active assets and seven
days' retention. Set `--asset-quota-bytes` / `NAO_BRIDGE_ASSET_QUOTA_BYTES` and
`--asset-retention-seconds` / `NAO_BRIDGE_ASSET_RETENTION_SECONDS` as needed.
`--asset-directory` / `NAO_BRIDGE_ASSET_DIR` chooses a writable directory; only one
bridge process may own it. Local runs without a directory keep recording unavailable.
Storage initialisation failure disables recordings/assets while robot control
continues. Existing finalised assets remain downloadable after a later write failure.

### Run the native SDK fixture

To exercise the SDK without a robot, append `--host 0.0.0.0 --backend native-fixture`
after the image name in the [Docker command](#run-with-a-real-nao). The fixture registers local
services and sends synthetic head, hand and foot contact events through the SDK.
`GET /api/robot` identifies this backend as `native-fixture`.

## Develop and verify

```bash
make check             # lint, types, server/client tests, socket conformance
make test-container    # production image, offline SDK callbacks and agent faults
```

For a real robot, run the guided test against your running bridge:

```bash
uv run --project server python scripts/hardware_acceptance.py
```

It asks you to listen and touch the head sensors, runs the automated checks and
writes one report with results and available logs/metadata. See the
[short test guide](docs/hardware-acceptance.md); no separate checklist is needed.

uv manages project runtimes and dependencies; manual Python installations are not
required. Local server development uses Python 3.12; the image carries pinned
Python 3.13 and a private Python 2/SDK bundle. Legacy library paths are confined to
the agent subprocess. Docker inputs and Python dependencies are locked; updating
those locks requires rerunning the native/container checks.

The [API plan](docs/api-plan.md), [delivery plan](docs/delivery-plan.md) and
[runtime design](docs/runtime-design.md) describe the complete intended system.
The [API coverage map](docs/api-coverage.md) links the public surfaces to SDK
methods and verification. The [release evidence](docs/release-readiness.md)
records which workflows have been exercised on each robot generation.
Maintained build inputs live in [server/packaging](server/packaging/README.md).
Historical findings and archived sources are linked from the
[packaging decision](docs/inverted-packaging-experiment.md).
