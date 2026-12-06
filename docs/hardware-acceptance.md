# Test with a real robot

With the bridge running and connected to your NAO, run this from the repository root:

```bash
uv run --project server python scripts/hardware_acceptance.py http://127.0.0.1:3000
```

The script checks the connection first, then asks you to press Enter to start
speech testing. It runs the API checks, asks whether the speech sounded right and
stopped, and tells you which head sensor to touch. Allow about five minutes. Start
with an idle robot and bridge. When `speech.activity` is available the run
checks for an observed start and end on each utterance and verifies speech
is still active before cancellation and priority stop. A missing or unexpected
speech event is recorded against the utterance. The run continues through the
remaining checks and returns a failed result. An unsuccessful stop operation
or an operator reporting that speech continued ends the run immediately. The priority-stop test can interrupt work owned by
other sessions.

You do not need to fill in a checklist, copy IDs or collect logs. The script creates
a new directory under `hardware-results/` and prints the path to **report.md** at
the end. That report contains the result of every check, your physical observations
and available robot/version/host/image details. Detailed HTTP/SSE evidence and
machine-readable results are saved alongside it. If the matching local Docker
container is accessible, its image details and logs are collected automatically;
unavailable metadata is noted without blocking the tests.

## Next hardware session

Use the same candidate image on NAO6 with NAOqi 2.8 and NAOv5 with NAOqi 2.1. See the [release evidence](release-readiness.md#platform-and-robot-coverage)
for completed checks and those still open on each robot. Keep the runner output under `hardware-results/`.
For the supervised checks, record the image digest, firmware, operation IDs,
observed effects and any partial result in the same run report. Run one robot
at a time. The scripts save their own reports where indicated.

| Check | What to observe |
| --- | --- |
| Cold boot and posture | Start the bridge while NAO boots. Use `--inspect` and read `GET /api/speech/options` repeatedly. Compare the observed posture name, family and measured leg shape with the actual pose. If speech starts late, confirm fresh sensors or a camera still work first, then speak using the same session and connection generation. If speech is already ready, record that the delayed case was unobserved. |
| Late walking discovery | Start Wanderer while NAO is still booting. If walking is initially unavailable, leave both processes running. Check that the robot name appears in `GET /api/robot`, the connection generation stays the same and Wanderer receives fresh odometry and sonar. With the floor clear, request one step. Record whether a late service was observed. |
| Wanderer startup with Autonomous Life active | On each robot, leave room for NAO to crouch and start Wanderer with Life active. Check that Life becomes disabled and the drive stays idle. If NAO relaxes its motors, enter `step forward` with the floor clear. Check that Wanderer wakes NAO, stands it up and completes one short step. Verify a second step starts from standing without repeating the preparation. Quit Wanderer and check that Life stays disabled. |
| Life, sonar and sampling | Time Life off and on from the public API and record the physical posture and motor state. Run `--sample-timing --with-sonar` while stationary. Compare motion sample ages with and without the sonar observer, and with the earlier posture-family baseline where available. Confirm observer cleanup and a fresh subscription. |
| Relaxed hand and walking | With Life off, an awake, stable robot and a clear floor, relax one hand through the API and confirm zero measured hand stiffness with stiff legs. Try a posture change, a short finite walk, a short velocity control and an animated phrase. Verify the operation results and physical effects. Check hand stiffness before each action as NAOqi may change it. The agent must never add a hand-stiffening command. |
| Expression and installed behaviours | Run the [animated speech check](#animated-speech) with an installed alternative voice or language. Confirm voice, movement, early cancellation and return to the original voice. If a Japanese voice is installed, listen for the requested volume and rate and check whether control markup is spoken aloud. If only one voice is installed, record its name and skip the voice comparison. Run the [named behaviour stop check](#installed-behaviour-cancellation) and confirm the observed effect ends and fresh work succeeds. |
| Continuous control and gestures | Let a small head setpoint expire while the head is still moving. Compare measured and commanded angles and observe whether the head holds. For low-speed velocity, observe expiry and explicit stop, then record distance or odometry. Try nod, shake, wave and point from their advertised postures. Start and stop head-only face tracking, confirm a hold and reacquire it. |
| Reference applications | Use [keyboard drive](../examples/keyboard/README.md) to verify continuous travel across several lease renewals while holding one key, then check release, Space, loss of window focus and close. Check Wanderer’s 10 cm step with fresh motion and clear sonar, especially on NAOv5. Run the [presentation](../examples/presentation/README.md) and verify the gestures, lights and speech. Smoke-test Recorder capture, replay and a slider release. |
| Microphone | Start a recording on a cold connection, make a sound, download the WAV and listen. Stop a recording during setup and start another on the same connection. If audio is missing, use the [microphone probe](#checking-microphone-capture) to distinguish setup, callback delivery and cleanup. |
| Camera and vision | Record sustained clips at 1, 3 and 5 fps with preview off, then repeat with preview attached. Record actual frame counts, timing and partial-asset status. Stop and reacquire preview and vision observers, then take a still on the same connection. |
| Passive observations | Compare posture and temperature readings with observed state, check head, hand and foot events with `--hand-foot` and confirm subscription cleanup. Exercise temperature thresholds using a threshold near the current reading. Record fall or thermal alerts only if they occur naturally. |

Idle network disconnection and Apple Silicon verification remain deferred.
Physical stop after loss of the agent or bridge connection is a separate open
release check. The supervised cancellation and expiry checks above cover a
connected bridge.

### Checking posture during boot

Use `--inspect` for a read-only report. The report shows the native posture name and family alongside the shape
inferred from both measured legs, awake state and maximum measured stiffness.
Compare these readings with the posture you see. Missing or stale groups cannot establish a pose. The JSON summary
includes knee and hip angles, group quality and the hottest measured joint.
Repeat the inspection after boot to see Life transitions since the bridge
connected. These readings describe the robot at sample time.

### Animated speech

Start the [standard robot container](../README.md#run-with-a-real-nao). Check
`GET /api/speech/options` for `animated.status` and the available animated languages.

With the robot awake, standing and clear to gesture, run this from the repository
root. Use an idle robot with spontaneous movement disabled so you can identify
the gestures.

```sh
uv run --project clients/python python scripts/check_animated_speech.py
```

Use `--bridge` to select another address. The script checks discovery, speaks
a short phrase, then waits for you to interrupt a longer one. It checks the
reported cancellation and asks whether both voice and gesture stopped before
sending fresh speech. Use `--voice` with an installed voice or `--language`
with an installed language to check selection. Listen for the original voice
on the final phrase after cancellation. Repeat on each firmware generation.

### Installed behaviour cancellation

Choose an installed behaviour from `GET /api/behaviors` whose effects you
recognise and that runs long enough to interrupt. Prepare the robot for that
behaviour, then replace the example name with its exact installed name.

```sh
uv run --project clients/python python scripts/check_behavior_stop.py 'package/behavior'
```

The script waits for NAOqi to report the behaviour running and prompts you to
cancel it. It checks that the bridge confirms the named stop and asks whether
the physical effects stopped early. Repeat on both robot generations.

### Checking microphone capture

With a freshly booted robot, run the following inside the normal bridge image
using the same network route as the bridge. Replace the container name and SDK
endpoint with those for your robot. Make an audible sound during both captures.

```sh
docker exec -e PYTHONPATH=/opt/legacy/qi167 \
  -e LD_LIBRARY_PATH=/opt/legacy/qi167/qi/linux:/usr/lib/x86_64-linux-gnu:/opt/legacy/lib \
  nao-bridge /opt/legacy/bin/python2.7 /opt/nao-bridge/agent/probe_microphone.py \
  tcp://robot.local:9559
```

The JSON report times service registration, preferences, subscription and
first audio. Each run requires ten valid front-channel PCM blocks, a nonzero
peak and confirmed cleanup. It retains counts and peak amplitude only. A
second subscription tests warm setup on the same connection. An unconfirmed
cleanup ends the probe. For a routing comparison, pass `--listen` with an
SDK listener URI reachable from the robot. Record the firmware, network
configuration and both results. On NAOqi 2.8 an on-robot reference capture
took 1.97 seconds for its first preferences call. Compare the cold and warm
times and check for callback service lookup errors separately. On NAOqi 2.1
the working on-robot reference uses a broker-registered sound extractor.
Run the remote probe separately on that firmware to establish whether the
container can receive callbacks through its qi service. Also start a public
microphone recording, download the WAV and listen to it. Stop a second
recording during cold preferences setup and verify another
recording can start on the same connection.

## If the bridge is not running yet

Build and start it once, using your robot's IP address:

```bash
make image
export NAO_IP='192.168.1.100'
docker run --init --platform linux/amd64 --name nao-bridge \
  -p 127.0.0.1:3000:3000 -e NAO_IP nao-bridge-core
```

Leave that terminal running and run the test command in another terminal. If you
already have the bridge running, use that instance. For a different container name,
add `--container NAME` to the test command; for a remote bridge, supply its URL.
Docker access is optional for testing through the API.

## What it verifies

- Connection, readiness, capabilities and fresh sensor state.
- Speech with defaults and quieter/slower settings, without executing duplicate
  keyed requests twice.
- Per-operation cancellation and priority stop, with your confirmation that speech
  actually stopped early and did not resume, followed by fresh speech to check
  that the worker and speech resource were released.
- Front/middle/rear head-touch press/release reaching two independent subscribers,
  while subscriptions coexist with command traffic.
- Continued delivery after one subscriber closes, explicit reset on SSE reconnect,
  new touch delivery after reconnect, session renewal and cleanup.

Answer `y`, `n` or `s` (not observed) to listening questions. A negative answer or a
protocol error stops further test actions and is recorded automatically. `q` or
Ctrl-C ends the run and attempts session cleanup; any cleanup failure is included.
An uncertain command is not automatically retried.

Session renewal retries transient transport failures only within the last confirmed
lease. Expiry, an invalid session or a changed identity ends the run; renewal never
creates a replacement session or retries a speech command.

Each touch step allows three minutes. Incidental touches on other sensors remain
in the transcript while the script waits for the requested sensor's press/release.
Releases before the first press are also retained but ignored; each step still
requires a complete press followed by a release within the same three-minute window.

**PASS** means the selected checks passed, including the requested physical
observations. **FAIL** includes the error or negative observation. **INCOMPLETE**
means a required observation was skipped. Untested checks are explicitly listed.
Exit codes are 0 for pass, 1 for failure and 2 for incomplete. This is a result for
the tested speech/touch scope, not a claim about motion, media or every failure
mode. The report does not turn an HTTP cancellation response into proof of physical
stop; that is why the few listening questions remain.

## Optional disconnect/restart checks

Add `--faults` to the same command:

```bash
uv run --project server python scripts/hardware_acceptance.py --faults
```

After the ordinary tests and cleanup, the script asks you to disconnect and
reconnect the robot's network. It checks readiness, freshness and connection
generation itself. It then prompts before restarting a matching local bridge
container and verifies recovery and rejection of old session IDs. For a remote
bridge or unavailable Docker access, it asks you to restart the bridge instead.
Results go into the same report; no separate monitor or manual result recording
is needed. These checks run while idle; in-flight/process-freeze/load tests remain
listed as outside this run's scope.

## Optional hand and foot contacts

To verify just the hands and feet, run:

```bash
uv run --project server python scripts/hardware_acceptance.py --hand-foot-only
```

The four prompts cover the back of each hand and the front of each foot bumper.
Hold each contact for about two seconds. The report checks press and release in
fresh state and two SSE subscriptions. This mode uses only discovery, state reads and
requests for sessions and subscriptions.

To test the stacked changes in order, use this runner from the increment-4
checkout and pass the URL of the bridge built from the increment-2 candidate.
The focused mode has been rehearsed against that candidate's sensor catalogue.

To include those checks in the full guided run:

```bash
uv run --project server python scripts/hardware_acceptance.py --hand-foot
```

The four prompts follow the head sensors. Both modes use the sensor IDs and
state paths advertised by the bridge, and report each contact by its public ID.

## Measure shared sampling

```bash
uv run --project server python scripts/hardware_acceptance.py --sample-timing
```

This mode automatically collects ten seconds of SSE samples. The report
records the accepted rate, frame rate on the bridge clock, and
coalesced frames. For sensors, joints and motion, it counts each fresh
acquisition timestamp once and reports the observed rate, sample age and
longest gap between fresh acquisitions. It also reports the longest gap between
SSE sends and receipts, plus queue delay measured on the bridge's clock.

To check the cost of reading posture family on NAOqi 2.1 and 2.8, compare
each robot's motion sample rate, age and longest gap with its own contract
1.26.0 baseline. Use the same sampling command, network and robot activity
for both runs. Without a comparable baseline the report gives the current
cadence only.

For a stationary comparison with the same sampled groups as Wanderer, run
`--sample-timing --with-sonar`. The script starts a managed sonar observer,
measures a window of sensor and motion events, then uses a separate sensor-only
window to measure acquisition duration. The session closes the observer at the
end. Keep the robot stationary throughout this check.

For connection checks only, use `--inspect`. For a simulated backend, use
`--rehearsal`; the report is prominently labelled as a rehearsal. `--output DIR`
lets you choose a new results directory but is not required. Existing results are
never overwritten. Raw results stay local and are excluded from Git and Docker
build context. Use the generated report to record findings, distinguishing observed
hardware results from incomplete or deferred checks.
