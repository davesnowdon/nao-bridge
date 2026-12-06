# Replacement API release evidence

The 0.2.0 candidate replaces the old NAO Bridge API with the language-neutral
HTTP/SSE contract and the `Nao` and `AsyncNao` clients. Clients should check
the contract major on discovery, accept additive fields and event types, and
consult capabilities before using optional functions. Reattachment reports a
gap and current observations. Stable operation and asset rules are part of the
contract. [Compatibility and lifecycle guide](client-contract.md)

The [next hardware session](hardware-acceptance.md#next-hardware-session) lists
the procedures used on each robot, including deferred checks.

## Platform and robot coverage

| Platform or robot | Observed evidence | Remaining release checks |
| --- | --- | --- |
| Linux amd64 | Production image and pinned Python 2 SDK run together. CI exercises HTTP, SSE and real SDK loopback callbacks, motion/media workers and restart fencing. | Repeat the native suite on the release image and keep its digest with the results. |
| NAO6 with NAOqi 2.8 | Speech and interruption, head/hand/foot events, Recorder pose replay and sample recording, finite walking and stop, sonar and a still with odometry passed smoke checks. WAV playback and the eye-light sequence were observed. Wanderer disabled active Life, steered from standing and resumed driving from its existing terminal after a bridge restart. | Time Life in both directions. Retest sustained video and vision observer cleanup. Verify microphone callbacks, controlled hold, physical stop after IPC loss, and the full presentation. |
| NAOv5 with NAOqi 2.1 | Speech and contact events, finite head motion, a measured 10 cm SDK walk, Recorder pose/sample capture, and WAV and speech/light sequence cancellation passed. The bridge recovered autonomy discovery and disabled Life. Wanderer completed repeated moves and stopped at an obstacle. Animated speech and the CircleEyes behaviour stopped on cancellation. Recorded speech was intelligible on playback. A head turn held after its control lease expired. | The final Wanderer wake-through-first-step retest was skipped. Repeat sustained camera timing and feed reacquisition. Verify physical stop after IPC loss. |
| Apple Silicon Docker Desktop | The image targets `linux/amd64`. | Emulation and native callback behaviour remain deferred. |

Discovery enables joint setpoints, velocity, head tracking, built-in gestures
and microphone recording when the robot provides their native services.
Physical stopping after unexpected agent or bridge loss during motion remains
unverified. The bridge restart on NAO6 took place while walking was idle. `hardware_verified` remains false.
Animated speech and installed behaviours run by default when their native services
are available. Their physical cancellation checks passed on NAOv5 and remain open on NAO6.
The standalone nod, shake, wave and point commands still need physical checks on both robots.
[4 December NAOv5 results](hardware-results-naov5-2026-12-04.md) ·
[Hardware checks](hardware-acceptance.md#animated-speech) ·
[Wanderer steering and recovery results](https://github.com/davesnowdon/nao-bridge/pull/54)
Inspect each robot's capabilities for optional native services and sensor sources.
[Baseline robot evidence](implementation-status.md) ·
[Recorder gates](increment-2-status.md) · [Wanderer gates](increment-3-status.md) ·
[NAO6 motion evidence](hardware-results-nao6-2026-11-29.md) ·
[Media, expression and presentation gates](increment-4-status.md) ·
[2 December checks on both robot generations](hardware-results-2026-12-02.md)

## Publishing 0.2.0

Publish a stable GitHub release tagged `v0.2.0` from the tested commit.
Promoting a GitHub pre-release with that tag to a stable release also starts publication.
The release workflow checks the tag against the built wheel, the server and
the client package metadata. It pulls the candidate image by digest on a clean
runner, checks the installed wheel against its fake backend and runs the
native suite and soak on that image. After PyPI serves the staged files with
the expected checksums, the workflow promotes the tested digest to the
version tag. For the latest GitHub release it also updates the minor version
tag, `main` and `latest`. Branch builds can publish development tags only.
Use the exact version tags for repeatable installs.

The image and SDK use product version `0.2.0`. The HTTP/SSE contract has
its own version, currently `1.28.0`. Older applications can keep using the
`0.1.5` image with the `0.1.5` Python client.

## Artefacts and workflows

Build the Linux amd64 image from the versioned source with `make image`, verify
the pinned runtime with `make test-container`, and run the mixed workload with
`make soak-container`. The Docker deployment uses a single image and can mount
an optional named volume for recordings. The asset store retains finalised
files and metadata across container replacement, while session and operation
state starts empty. [Build and deployment commands](../README.md#run-with-a-real-nao)

CI exports the versioned HTTP/SSE bundle with the canonical schemas and raw
workflow runner. The `nao-bridge-python-distributions` CI artefact contains the
SDK wheel and source distribution, the Recorder and Wanderer wheels and the
presentation and keyboard drive examples. The staging step installs the wheels in a clean
environment and checks the entry points and bundled Recorder browser assets.
Installed workflows also captured and exported a Recorder pose, saved a Wanderer
photo with pose metadata, and ran the animated presentation with eight completed
child operations against a fake bridge. The installed Recorder UI was exercised
in headless Chrome.
[Contract bundle](../contracts/README.md) · [Recorder tutorial](../examples/recorder/README.md) ·
[Wanderer tutorial](../examples/wanderer/README.md) ·
[Presentation tutorial](../examples/presentation/README.md)

From the extracted Python artefact on Linux, install the candidate wheels and
choose an example. Start the bridge first.

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python distributions/*.whl
.venv/bin/nao-bridge-recorder --bridge http://127.0.0.1:3000
.venv/bin/nao-bridge-wanderer --bridge http://127.0.0.1:3000
.venv/bin/python examples/presentation/present.py --bridge http://127.0.0.1:3000
```

For keyboard drive, install its graphical input dependency in that environment
with `uv pip install --python .venv/bin/python pygame-ce` and start
`.venv/bin/python examples/keyboard/drive.py` on a desktop.

The installed Recorder serves its UI on `http://127.0.0.1:8123`. For a local
staging rehearsal, run `uv run --project server --locked python
scripts/stage_python_distributions.py /tmp/nao-bridge-python-distributions`
from the source tree with a new output directory.
