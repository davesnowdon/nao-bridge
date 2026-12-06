# Wanderer reference example

Wanderer is a terminal app that explores one NAO through the public Python SDK.
It owns its movement decisions, occupancy map, pose history and photo directory.
Start Wanderer with NAO on a level floor and room to crouch. At startup it
reads Autonomous Life and disables it if active. NAO may crouch and relax its
motors during the transition. Once the floor is clear, enter `step` for one
bounded movement or `start` for continuous exploration. Either command wakes
a resting NAO and stands it up as needed. Wanderer checks for a fresh standing
pose and fresh sonar before walking. You can enter `stop` during preparation.
Wanderer leaves Life disabled when it exits.

```bash
uv run --project examples/wanderer --locked nao-bridge-wanderer
```

The default bridge is `http://127.0.0.1:3000`. Use `--bridge` for another
address and `--photos` to choose the output directory for photos and clips. For a robot-free run,
start a separate fake bridge, then use `--no-faces` in the example so the
fixture's recurring face does not halt each step.

```bash
uv run --project server nao-bridge --backend fake --asset-directory /tmp/nao-wanderer-assets
uv run --project examples/wanderer --locked nao-bridge-wanderer --no-faces
```

Run those commands in separate terminals. The fake bridge demonstrates the
workflow. On a cold boot, Wanderer waits for Life discovery and checks fresh state before
allowing a drive. An already disabled Life needs no write. A native safeguard
or a failed transition keeps the drive idle. The optional `prepare` command
applies the full manual profile, including other autonomy settings. Use
`profile` to inspect them.

| Command | Action |
| --- | --- |
| `status`, `map` | Show drive readiness, the latest pose, recent path and local sonar returns |
| `profile` | Inspect the bridge's manual autonomy profile and any unavailable settings |
| `prepare`, `prepare --allow-partial` | Apply the manual profile while idle and show the per-setting outcome. The flag applies only supported settings. |
| `step` | Choose one bounded step from current sonar observations |
| `step forward`, `step left`, `step right` | Request 0.10 m forward or 0.06 m to either side |
| `step turn-left`, `step turn-right` | Request a 0.25 rad turn |
| `start` | Repeat the observe, choose and move cycle until stopped |
| `stop` | Cancel the app's current move and report its outcome |
| `photo`, `photo bottom` | Save a verified PNG and adjacent JSON metadata |
| `video`, `video 5` | While idle, save a verified MJPEG AVI from the default camera. The default duration is three seconds. |
| `acknowledge` | Clear the app's unknown-stop latch after inspection and a fresh idle observation |
| `reconnect` | Reopen observation sources after bridge recovery |
| `quit` | Stop the drive and close the session |

Each drive step waits for its Operation to settle. Repeating steps require a
new, fresh idle pose before choosing the next move. If either sonar reads
55 cm or less, automatic driving turns towards the clearer side. It keeps
turning in that direction until both readings exceed 55 cm. After 12 turns
without a clear forward step it stops and waits for a new command. A reading
of 30 cm or less on either side still stops the drive immediately. To start a step, both
motion and sensor observations must be fresh at the bridge and less than
350 ms old at the app. During that step the app allows up to 550 ms for the
older of the two observations, including time in the bridge queue and time
since receipt. This allows for uneven sample delivery. A near obstacle, bumper
press, detected face, lost observation or lost event continuity disarms the
drive. The app requests cancellation of the accepted move and shows whether
the bridge confirmed it. If acceptance, connection or stop is uncertain,
inspect the robot and the bridge's retained outcome before acknowledging.
Acknowledgement changes local state only. The server retains its resource
ownership and recovery rules. The app never retries an ambiguous move.

Observation reconnects automatically when the bridge is reachable. A later
drive command must be deliberate. Passive observations return even if a
native producer is quarantined. When sonar requires recovery, follow the
[bridge recovery procedure](../../docs/http-api.md#priority-stop-and-explicit-recovery)
and enter `reconnect` to reopen the observation session. After an unknown stop,
`status` reminds you when operator acknowledgement is still needed. Odometry origin or connection identity
changes reset the map and path. Empty map cells are unknown. The map shows
rough camera-independent sonar rays from fresh measured observations with
close acquisition times. Estimated distant readings never mark map cells
free. For movement decisions the app uses live observations, including both
foot bumper states, and halts if a source is stale or unavailable. Robot
coverage and physical stopping still need hardware acceptance.

Stills use the bridge's retention and checksum rules. The local sidecar
records the camera frame and acquisition window, original asset ID and
checksum, and the nearest pose from the same connection and odometry origin
when it falls within 250 ms of the capture midpoint. The signed offset is
included. It describes the correspondence between bridge acquisition times.
The camera's native timestamp uses a separate clock.

Video is available when the bridge advertises `recordings.camera` and uses the
same retention and checksum rules. Still-image pose metadata applies to PNG
captures. The terminal waits for a clip to finish before accepting more commands.

## How Wanderer uses the API

| Bridge feature | Why Wanderer uses it |
| --- | --- |
| Capability discovery and the manual profile | Wanderer checks capabilities when the event stream opens and follows updates as services start. Startup disables active Life through an autonomy transition. Once Life is off and walking and sonar are ready, use `step` or `start` to move. `prepare` applies the manual profile explicitly so the operator can inspect native settings before a drive. |
| Sonar and optional face observers, plus SSE | Observers request active sonar measurements and face detections. One stream delivers touch and lifecycle events alongside sampled sensors and motion. Lost continuity disarms the drive until the app has a fresh view. |
| Shared motion state and finite moves | Each step needs a fresh idle pose and fresh sensors. The app chooses a short displacement, submits it as one operation, then checks its outcome and odometry before choosing another. It cancels the in-flight operation when an obstacle or observation failure interrupts the step. |
| Stills, bounded recordings and assets | An asset carries the capture window and verified bytes. Wanderer combines those bridge timestamps with its own pose history, and saves a PNG with a JSON sidecar or a short video for later inspection. |

The app owns the map, route decisions and freshness limits used for driving.
The bridge supplies timestamped observations and executes and cancels individual
moves. See the [finite-walking contract](../../docs/http-api.md#finite-walking-and-odometry)
and [managed sonar lifecycle](../../docs/http-api.md#managed-sonar).
