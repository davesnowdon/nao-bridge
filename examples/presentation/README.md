# NAO Bridge presentation example

Start the fake bridge from the repository root in a separate terminal.

```sh
make -C server run
```

With the bridge running, inspect the presentation profile and validate the
choreography. Validation does not change the robot.

```sh
uv run --project clients/python python examples/presentation/present.py
```

Add `--run` to apply the profile, wake, stand, speak while waving and changing
eye lights, then sit and rest. The example prints each child's actual outcome.

```sh
uv run --project clients/python python examples/presentation/present.py --run
```

Use `--bridge` to choose another endpoint. The bridge advertises whether it can
run each action. Check the gesture catalogue for wave support on the connected robot. To try animated
speech on its own, use the [hardware check](../../docs/hardware-acceptance.md#animated-speech).
On a robot where the actions are enabled, use a clear, stable surface and
allow space for the robot to stand, wave and sit.

`--animated` adds a separate animated utterance after standing. Animated speech
owns the joints and lights, so the wave and eye transition stay in the parallel
step with plain speech.

`--allow-partial-profile` accepts a presentation profile with unavailable
settings and prints the effects and gaps. `--restore-on-close` asks the bridge to
restore eligible autonomy changes after session cleanup. Restoring autonomous
life can start native activity. An interruption or wait timeout closes the
session and requests cleanup of any running sequence.

If the sequence stops or a step fails before **Sit** and **Rest**, the robot can
remain standing with stiffness enabled. Inspect the robot before issuing a
separate sit or rest command.

The [portable choreography](../../contracts/fixtures/presentation-sequence.json)
contains the plain sequence as a hand-authored HTTP request body.

## How the presentation uses the API

| Bridge feature | Why the example uses it |
| --- | --- |
| Autonomy profiles | It inspects the presentation preset and surfaces unavailable settings before the script runs. Applying it reduces spontaneous motion and can request restoration at session close. |
| Sequence validation | The same document can be checked in Swagger, the Python SDK or another client. Preflight reports missing capabilities and conflicting parallel branches before dispatch. |
| Server-side sequences | The bridge waits for wake and posture steps, then runs speech, a wave and an eye-light fade together. Once those steps finish, it runs the sit and rest steps in order. This keeps timing and cancellation independent of the client's request latency. |
| Parent and child operations | The parent gives one result for the run. Child statuses show which actions completed, failed or were cancelled when work was interrupted. |

The example owns the choreography and the decision to apply or restore autonomy.
The bridge checks resources, dispatches the steps and requests cancellation of
unfinished work when a step fails or the session closes. See the
[sequence contract](../../docs/http-api.md#sequences).
