# Keyboard drive

Start the bridge and run this command from the repository root on a computer
with a graphical desktop. The default bridge address is `http://127.0.0.1:3000`.
Try it first with the [fake bridge](../../README.md#run-without-a-robot).

```sh
uv run --project clients/python --python 3.12 --with pygame-ce python examples/keyboard/drive.py
```

For a real robot, point `--bridge` at the HTTP address of its bridge. Prepare
NAO in a standing posture, with motors awake and a clear floor. The app reads
the velocity control capability and observed posture family before opening the window.
The operator controls the route and watches for obstacles.

| Hold a key | Requested velocity |
| --- | --- |
| Up or Down | 4 cm/s forwards or backwards |
| Left or Right | Turn left or right at 0.2 rad/s |
| A or D | 3 cm/s sideways |

Hold one direction at a time. The SDK keeps one velocity control active for
as long as the key stays down. Releasing the key, pressing Space, switching
away from the window or closing it cancels that control. Escape stops and
quits. Physical stopping takes time.

If you press another direction during a stop, keep the new key down. The
app waits for cancellation to finish and allows up to 0.75 seconds for the
bridge to observe idle locomotion. If it still reports busy, release the key
and press again.

The app uses `nao.motion.velocity(..., ttl=0.75)`. The SDK renews the
command while its scope is open. If renewals cease, the running agent
requests a stop when the lease expires. If the agent loses its connection
to the robot, delivery of that stop is uncertain. See the
[velocity control contract](../../docs/http-api.md#velocity-control).
