# Keyboard drive

Start the bridge and run this command from the repository root on a computer
with a graphical desktop. The default bridge address is `http://127.0.0.1:3000`.
Try it first with the [fake bridge](../../README.md#run-without-a-robot).

```sh
uv run --project clients/python --python 3.12 --with pygame-ce python examples/keyboard/drive.py
```

For a real robot, point `--bridge` at the HTTP address of its bridge. Prepare
NAO in a standing posture, with motors awake and a clear floor. The app reads
the walking capability and observed posture family before opening the window.
The operator controls the route and watches for obstacles.

| Hold a key | Movement per step |
| --- | --- |
| Up or Down | 10 cm forwards or backwards |
| Left or Right | Turn 10 degrees left or right |
| A or D | Step 5 cm left or right |

Hold one direction at a time. Release it to stop, wait for the result and
then press the next direction. Space also stops the current move. Switching
away from the window requests a stop. Escape closes the window and session.

Each step uses `motion.move(wait=False)`. The app starts the next step only
after the previous operation succeeds and while the key remains down. This
gives walking a stepped rhythm. Releasing the key requests cancellation of
the app's own operation, including when its ID is still on the way back.
If the next key is already down when cancellation finishes, the app waits up
to 0.75 seconds for the bridge to observe idle locomotion. Releasing the key
abandons that step. If the window shows ‘Last step busy’, press the key again.
Physical stopping takes time. A lost connection or uncertain outcome ends
the drive. Check the robot before starting a new session.

If the client disappears, it cannot submit the next step. The current step may
still finish. With [continuous velocity](../../docs/http-api.md#velocity-control),
the running agent requests a stop when client updates expire. If the agent stops
running or loses its connection to NAO, it may be unable to deliver that stop.
