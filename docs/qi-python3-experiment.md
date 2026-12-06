# Python 3 qi binding against NAOqi 2.1.4 and 2.8.7: desktop evidence

Date: 6 December 2026. Scope: Linux amd64, the desktop NAOqi SDKs for 2.1.4.13 and
2.8.7.4 running on loopback with their simulated robot. No physical robot was
contacted.

**Result: the official Python 3 binding, `qi` 3.1.5, connects to a NAOqi 2.1.4
broker and behaves like the production `qi` 1.6.7 binding on every check but
one.** The earlier assumption that the modern binding only works with newer
NAOqi does not hold at the protocol level. The one difference is how 3.1.5
returns a string that is not valid UTF-8.

This is evidence about the wire protocol and the binding. It is not hardware
verification: microphone capture, speech recognition and audible cancellation
exist only on a robot and remain untested. `hardware_verified` stays false, and
nothing here changes the 0.2.0 image or the agent.

The scripts and their saved output are in
[`experiments/qi-python3`](../experiments/qi-python3/README.md).

## Question

The agent is the only Python 2 component. It exists because NAOv5 robots on
NAOqi 2.1 must stay supported and the Python 3 binding was assumed not to reach
them. That assumption was never tested. If `qi` 3.1.5 works with both firmware
generations, the Python 2.7.6 interpreter and OpenSSL 1.0 libraries copied from
the 0.1.5 image could eventually go, and nobody would have to write a new
client for the protocol.

## Setup

| Component | Tested value |
| --- | --- |
| Old broker | `naoqi-bin` from `naoqi-sdk-2.1.4.13-linux64`, build tag `jenkins-release-2.1_naoqi-sdk_linux64-17`, 63 services |
| New broker | `naoqi-bin` from `naoqi-sdk-2.8.7.4-linux64`, build tag `naoqi-jenkins-release-2.8_naoqi-sdk_linux64-6`, 113 services |
| Candidate client | `qi` 3.1.5 from PyPI on CPython 3.12.12, in an environment holding nothing else |
| Baseline client | `qi` 1.6.7 on the image's Python 2.7.6, with the same `PYTHONPATH` and `LD_LIBRARY_PATH` the bridge gives its agent |
| Baseline image | Built from `d3b6393` |

Both brokers were given a loopback address for qi messaging. They still open
other ports on every interface: the 2.1.4 broker listens on `0.0.0.0:15000`, and
the 2.8.7 broker starts a gateway on `0.0.0.0:9559`, the standard NAOqi port,
and a service on a random port. They ran on a trusted network and were stopped
after each run. Each simulates a NAO body, so `ALMotion`, `ALRobotPosture`, `ALTextToSpeech`, `ALVideoDevice` and
`ALMemory` answer; speech and camera output are stubs. Neither desktop SDK
provides `ALAudioDevice` or `ALSpeechRecognition`.

One probe ran unchanged under both bindings. It uses the calls the agent uses:
`_async=True` futures read with `.value(ms)`, a second session for stop calls,
`subscriber.signal.connect`, and `registerService` for a client-hosted service.

## Results

| Check | 3.1.5, NAOqi 2.1.4 | 1.6.7, NAOqi 2.1.4 | 3.1.5, NAOqi 2.8.7 | 1.6.7, NAOqi 2.8.7 |
| --- | --- | --- | --- | --- |
| Connect two sessions | Pass | Pass | Pass | Pass |
| List services, read version | Pass | Pass | Pass | Pass |
| Integer, float, boolean, non-ASCII text, nested list | Pass | Pass | Pass | Pass |
| Robot error raised as `RuntimeError` | Pass | Pass | Pass | Pass |
| Joint names, angles, limits and postures | Pass | Pass | Pass | Pass |
| Asynchronous `angleInterpolation` runs to completion | Pass | Pass | Pass | Pass |
| `killTasksUsingResources` from the second session ends a running motion | Pass | Pass | Pass | Pass |
| `moveTo`, then `stopMove` until `moveIsActive` is false | Pass | Pass | Pass | Pass |
| `say`, then `stopAll` | Pass | Pass | Pass | Pass |
| `ALMemory` signal delivered in order, none after disconnect | Pass | Pass | Pass | Pass |
| Client-hosted service called by a peer with a raw buffer | Pass | Pass | Pass | Pass |
| Camera frame of 230,400 bytes | Pass | Pass | Pass | Pass |
| 2,000 calls on 8 threads | Pass | Pass | Pass | Pass |
| Close, then connect a new session | Pass | Pass | Pass | Pass |
| `future.cancel()` stops a running `angleInterpolation` | No effect | No effect | No effect | No effect |
| Broker calls a client-hosted module named in `subscribeToEvent` | Pass | Pass | Not called | Not called |
| A string that is not valid UTF-8 reads back unchanged | **Wrong type** | Pass | **Wrong type** | Pass |

The saved output of each run is in
[`experiments/qi-python3/results`](../experiments/qi-python3/results).

## Why an old broker accepts a new client

Both bindings open a connection by asking service 0 to authenticate. NAOqi 2.1.4
has no such service: it logs `Can't find service: 0` once for each connection
and answers with an error. Unless the client was told to enforce
authentication, libqi treats that error as "no authentication here", sends its
capabilities and carries on
([`servicedirectoryclient.cpp`](https://github.com/aldebaran/libqi/blob/qi-framework-v4.0.5/src/messaging/servicedirectoryclient.cpp)).
The production binding, `qi` 1.6.7, causes the same log line, so this fallback
is already what the bridge relies on with NAOv5.

## The difference between the bindings

`qi` 3.1.5 returns a qi string that is not valid UTF-8 as Python text holding the
printed form of the bytes, for example `"b'\\x00\\x01\\xfeabc'"`. `qi` 1.6.7
returns the bytes.

The fault is on the receiving side only. A value written by 3.1.5 reads back
intact through 1.6.7, so what 3.1.5 sends is correct. True raw buffers are not
affected: camera frames and a raw-typed service parameter arrive as a
`bytearray` of the right length under both bindings.

A Python 3 agent would therefore need care only where it reads binary data that
NAOqi stores as a string, not for camera or audio buffers.

## Behaviour that belongs to the firmware

Two results are the same under both bindings, so they describe NAOqi and not the
client.

- **Cancelling a future does nothing on NAOqi 2.1.4.** Both bindings log
  `Remote end does not support cancelable calls` and the motion or speech
  continues. Stop and kill calls work. On 2.8.7 a cancelled `say` future reports
  cancelled, while a cancelled `angleInterpolation` keeps moving on both
  bindings. This matches how the bridge already treats cancellation: it relies
  on stop calls and reports an unconfirmed stop as unknown.
- **The 2.8.7 desktop broker does not call a client-hosted module named in
  `ALMemory.subscribeToEvent`.** The 2.1.4 broker does. Signals work on both.

## Idle sessions and broker loss

With `qi` 3.1.5, a session left idle for five minutes still answered a call and
delivered a signal on both brokers. When each broker was then stopped, the
session's `disconnected` signal fired, `isConnected()` returned false and the
next call raised `RuntimeError: Socket is not connected`. A new session
connected after a restart.

## Behaviour of the desktop brokers

- **The 2.1.4 broker occasionally drops a new connection, whichever binding
  makes it.** The client sees `RuntimeError: disconnected` from `connect`. It
  first appeared as a single failed `qi` 3.1.5 connection. With both bindings
  opening a session five times a second across three broker start-ups, each
  binding lost one connection out of about 380. The two failures came at
  different moments and the next attempt succeeded each time. A client of either binding should retry a failed
  connection.
- **The 2.8.7 desktop broker handles a burst of new connections badly, whichever
  binding makes them.** With `qi` 1.6.7, 32 of 40 simultaneous connections timed
  out. In an earlier run a burst of 20 `qi` 3.1.5 connections was followed by
  the broker reporting that its main service had crashed, and restarting it. The
  2.1.4 broker took the same bursts from both bindings without an error. The
  bridge holds two sessions, so this says little about the bridge, but it is a
  reason not to read the 2.8.7 desktop broker as a faithful stand-in for NAO6.

## Packaging facts

- PyPI has `qi` 3.1.5 wheels for Linux x86_64 on CPython 3.7 to 3.12 and for
  macOS arm64 on CPython 3.12. There is no Linux arm64 wheel.
- The wheel is built from the public sources. It carries its own
  `libqi.so.4.0.5`, reports `4.0.5` as its native version, and the build script
  in the libqi-python repository clones `github.com/aldebaran/libqi` and builds
  it from source. Of 200 distinctive log messages taken from the 4.0.5 source,
  140 appear verbatim in the shipped library. That is strong evidence, not
  proof: the builds are not reproducible bit for bit.
- The `qi` 1.6.7 wheel that the agent uses was not examined to the same depth.
  The libqi repository has a matching `qi-framework-v1.6.7` tag and the wheel
  ships its own `libqi.so`; the two were not compared.
- There is no CPython 3.13 wheel. The image's API process runs CPython 3.13.18,
  so loading the binding in that process would need a source build or a second
  interpreter.
- The binding and libqi are open source:
  [libqi-python](https://github.com/aldebaran/libqi-python) and
  [libqi](https://github.com/aldebaran/libqi), at 4.0.5. The libqi-python main
  branch gained CPython 3.12 and 3.13 build support on 12 April 2026 (`f51dbb3`),
  after the 3.1.5 release of April 2024, and that work is not on PyPI.
- Aldebaran was liquidated in 2025. Neither repository nor the wheels are
  mirrored by this project yet.

## Documentation for the binding

The Python API reference describes the binding as shipped with NAOqi 2.8, which
is the 1.x line. The classes used here (`Session`, `Future`, `Signal`,
`Application`) behave the same in 3.1.5. One known rename: `qi.async` became
`qi.runAsync`, because `async` is a reserved word in Python 3.

- [Python qi API reference](https://doc.aldebaran.com/2-8/dev/libqi/api/python/index.html),
  still served by the original site on 6 December 2026.
- [The same pages on the Maxtronics site](https://doc.nao6.maxtronics.com/dev/libqi/api/python/index.html).
- The NAOqi 2.8.7 SDK archive carries an offline copy under
  `doc/dev/libqi/api/python/`.
- For 3.x specifically there is only the
  [libqi-python README](https://github.com/aldebaran/libqi-python#readme) and
  the source.

## Using `qi` 3.1.5: notes for a developer

This is what to tell someone who wants to talk to a NAO from Python 3 without
the bridge. Each kind of call below ran against the 2.1.4 desktop broker.

For most applications the bridge is still the better starting point: it works
from any language and from a browser, arbitrates between programs, reports
honest outcomes for stop and cancel, and hides the differences between
firmware generations. Direct `qi` suits a single Python program that needs a
NAOqi method the bridge does not expose.

### Install

```sh
uv venv --python 3.12
uv pip install qi==3.1.5
```

- Use CPython 3.7 to 3.12 on Linux x86_64, or CPython 3.12 on an Apple silicon
  Mac. Nothing else has a wheel: not CPython 3.13, not Linux arm64 (so not a
  Raspberry Pi), not Windows, not an Intel Mac.
- The Linux wheel is self-contained. It bundles libqi 4.0.5, Boost 1.83 and
  OpenSSL 3, and needs no system packages and no Aldebaran SDK.
- The old `naoqi` module and its `ALProxy` interface are not part of this
  package. Everything goes through a `qi.Session`.
- Keep a copy of the wheel. The vendor no longer exists and PyPI is the only
  place it is published.

### Connect and call

```python
import qi

session = qi.Session()
session.connect("tcp://ROBOT:9559")

speech = session.service("ALTextToSpeech")
speech.say("Hello")  # blocks until the robot has finished speaking

motion = session.service("ALMotion")
print(motion.getAngles("Head", True))
```

- Method names and arguments are those of the NAOqi API for the robot's
  firmware, so the NAOqi 2.1 or 2.8 reference applies, not the binding's
  version.
- A refused connection raises `RuntimeError: Connect error: 111: Connection
  refused` at once. A robot error also arrives as `RuntimeError`, with NAOqi's
  message as the text.
- Retry a connection that fails with `RuntimeError: disconnected`. The 2.1.4
  desktop broker dropped one new connection in about 380 for each binding.
- The warning `qi.path.sdklayout: No Application was created` on start-up is
  harmless.
- `qi.Application(["name", "--qi-url=tcp://ROBOT:9559"])`, then `app.start()`
  and `app.session`, is the other way to get a connected session. It adds
  command-line handling.

### Call without blocking

```python
future = speech.say("A long sentence", _async=True)
future.value(5000)       # wait up to 5,000 ms; raises "Future timeout." if late
future.isRunning()
future.addCallback(lambda done: print(done.value()))
```

- Any method takes `_async=True` and then returns a `qi.Future`.
- Always pass a timeout to `value`. Without one, a lost robot blocks the thread
  for ever.
- **Do not rely on `future.cancel()` to stop the robot.** On NAOqi 2.1 it does
  nothing. On 2.8 it stops speech but not a joint interpolation. Call the stop
  method of the service instead: `stopAll` for speech, `stopMove` for walking,
  `killTasksUsingResources` for joints. The bridge's agent sends these on a
  second session, so that a stop never shares a connection with the work it
  stops, and the probes did the same.
- `qi.async` is now `qi.runAsync`, because `async` is a reserved word.

### Receive events

```python
memory = session.service("ALMemory")
subscriber = memory.subscriber("TouchChanged")
link = subscriber.signal.connect(lambda value: print(value))
...
subscriber.signal.disconnect(link)
```

- Keep a reference to the subscriber for as long as events are wanted, as the
  agent does. Whether delivery stops when the object is dropped was not tested.
- The callback runs on a thread that libqi owns, not the thread that connected
  it. Hand the value to the application's own queue and return quickly.

### Let the robot call the program

Audio capture and a few other NAOqi features call a service that the client
hosts.

```python
class Receiver:
    def processRemote(self, channels, frames, timestamp, samples):
        ...

session.listen("tcp://THIS_COMPUTER_IP:0")
service_id = session.registerService("my_receiver", Receiver())
...
session.unregisterService(service_id)
```

- **Call `listen` first with an address the robot can reach.** Without it the
  session listens on `127.0.0.1` only and logs a warning, so the robot can never
  deliver anything. This is the most likely reason for "it registers but
  nothing arrives".
- The listening port accepts connections without authentication. Use a trusted
  network and unregister when finished.
- Unsubscribe from the robot's service before removing the hosted service, or
  the robot keeps calling a service that has gone.

### Binary data

- Camera frames and audio buffers arrive as `bytearray`.
- `bytes` and `bytearray` arguments are sent correctly.
- A value that NAOqi stores as a string, and that is not valid UTF-8, comes
  back as text such as `"b'\\x00\\x01'"`, not as bytes. This is the one
  place where 3.1.5 behaves worse than the old Python 2 binding. Avoid storing
  binary data in `ALMemory`.

### What is not yet known

The only recorded run of 3.1.5 against a physical robot is the
[speech cancellation probe on NAO6](hardware-results-2026-11-18.md) of
18 November 2026. Treat motion, microphone
capture and speech recognition on a real robot as untested until the
[hardware check](#hardware-check) has been run, and test stop paths with the
robot supported and an operator beside it.

## Not covered

- The robot's own NAOqi 2.1.4.13 build. The robot runs a 32-bit build on
  different hardware; the desktop SDK is the same release line, not the same
  binary.
- Microphone capture through `ALAudioDevice` calling a client-hosted service,
  which is the most fragile callback path on hardware.
- `ALSpeechRecognition`.
- Speech cancellation with an operator confirming that sound stopped.
- Touch events, real camera frames and audio playback through
  `sendRemoteBufferToOutput`.
- A real network: the idle and loss checks used loopback.

## Hardware check

`probe_robot.py` covers the gaps that need a robot. It never moves a joint, and
speech and microphone capture run only when asked for. Stop the bridge container
first, then run it on NAOv5 and on NAO6 with an operator beside the robot:

```sh
python probe_robot.py tcp://ROBOT:9559 --speak --touch \
    --microphone --listen tcp://THIS_COMPUTER_IP:0 --idle 300
```

The script cleans up after itself on every exit path: the microphone step uses
a session of its own and always unsubscribes before it removes its service, and the
speech steps always cancel and call `stopAll`. The cancellation step fails,
rather than passes, if speech is still running after `stopAll`.

`probe_desktop.py` has two guards against being pointed at a robot. It accepts
only a loopback address, and it then refuses to continue if the target reports
a battery charge, which only a real robot does. The second guard catches a
loopback tunnel to a robot.

It was run against both desktop brokers with `--speak --desktop` to check the
script itself; `--desktop` skips the battery read, which only a robot answers.
The robot may still move by itself during the check, because the script leaves
Autonomous Life as it finds it. `probe_desktop.py` moves the simulated head and starts a walk, so it
refuses any address that is not loopback.

## What this means

- Replacing the agent's binding looks feasible. It is not a small change: the
  agent is about 5,900 lines of Python 2, and stop and cancellation would run on
  a new stack, so the full hardware acceptance pass on both robots would have to
  be repeated.
- It does not affect clients. The binding sits behind the HTTP and SSE contract,
  so it can change in a later release without breaking an application.
- 0.2.0 therefore keeps the Python 2 agent. The hardware check above is cheap to
  add to a hardware session and would settle whether a Python 3 agent is worth
  planning.
- NAOqi 2.1 support remains a firm requirement whatever the outcome.
