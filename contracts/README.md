# HTTP/SSE contract

The authoritative artefacts are [OpenAPI](../server/nao_bridge/contract/openapi.json)
and [named JSON schemas](../server/nao_bridge/contract/schemas.json). The server
serves these exact files at `/api/openapi.json` and `/api/schemas.json`. OpenAPI's
server prefix is `/api`; its paths omit that prefix. `/health/live`, `/health/ready`
and `/docs` are infrastructure routes outside that prefix. `/` redirects to the
bundled Swagger UI at `/docs`. Session-owned routes require `X-Session-ID` to
associate work with its lifecycle and resource ownership.

Read `info.version` in OpenAPI for the contract version. CI builds a
`nao-bridge-contract-<version>.zip` artefact for each checked revision. Its
`manifest.json` records the contract version and every bundled file's SHA-256.
From a checkout, create the same archive with
`python3 scripts/export_contract.py /tmp/contract-bundle`.

After extracting the archive, open `contracts/README.md`. The
[wire guide](../docs/http-api.md) gives complete requests. The
[client contract](../docs/client-contract.md) explains lifecycle rules for any
client implementation.

## Fixtures and execution

- `fixtures/requests.json`: valid/invalid named request schemas, including omitted,
  nullable and incorrectly typed fields.
- `fixtures/trajectory.json`, `fixtures/presentation-sequence.json`: portable
  examples of native timed poses and a server-side sequence with parallel actions.
- `fixtures/canonicalization.json`: request identity, numeric and Unicode cases.
- `fixtures/sensor-readings.json`: valid zero/false values, explicit unavailability,
  signed axes and response extensions without string-to-number coercion.
- `fixtures/touch.sse`, `unknown-event.sse`, `mismatched-id.sse`: normal, additive
  unknown-event and invalid framing cases. Split these byte streams at arbitrary
  offsets, including inside UTF-8 characters, when testing another client.
- `fixtures/reattach.sse`: reattachment reports a reset, followed by a current
  state snapshot. Its sensor group is explicitly unavailable.
- `fixtures/scenarios.json`: language-neutral sequences, symbolic IDs, expected
  outcomes, fixture deadlines and permitted nondeterminism.
- `scripts/conformance.py`: direct HTTP/SSE checks against the fake or native
  fixture backend. In the extracted bundle, install `jsonschema` in a Python
  environment and run `python scripts/conformance.py http://127.0.0.1:3000`
  from the archive root. In a checkout, use `uv run --project server python`
  in place of `python`. The checks dispatch fixture motion, audio and media and
  refuse physical-robot backends.

The fake-server integration tests add expiry, resource conflicts, ambiguity,
backpressure, retained history and explicit recovery. The production-container
runner adds real SDK loopback callbacks, agent kill/freeze and restart fencing.
Neither is evidence of physical stop or callback behaviour on a robot.

`ThresholdRule`, `AcceptedThreshold` and `SensorThresholdChanged` describe
configured crossings. The raw runner checks passive subscription setup.
Scripted sample tests exercise both crossings and reset behaviour through the
shared feed. Optional additions to closed schemas used only as direct request
bodies are compatible when existing fields and their constraints are unchanged.
The guard checks references and requires a version bump.

With recording storage enabled, the direct runner captures media and verifies
checksums and byte-range downloads where supported. `RecordingCreate` requires an
explicit source and positive duration. The source can be state samples (NDJSON),
camera video (MJPEG AVI) or microphone audio (PCM WAV). The request and scenario
fixtures include missing bounds and invalid selections. The
production container suite additionally kills the API during recording, then checks
that finalised assets survive and interrupted files become partial without restoring
sessions or operations. `RecordingLine` describes metadata/sample/gap/end rows;
`Asset` describes finalised completed/partial content. Assets have paginated metadata
and `asset.created` notifications, with GET reconciliation after an SSE gap.

## Request fingerprints

A key is scoped to the session (bridge instance for session creation).
Clients must generate unique session-creation keys, for example UUIDs. Its fingerprint includes method, route and the submitted JSON
shape, before defaults. This is an equality rule, not a signature protocol.

The portable test representation is recursive:

- null and booleans are `null`, `true`, `false`.
- Integers are `i:` followed by base-10 digits; JSON integer `-0` becomes `0`.
- JSON numbers containing a fraction or exponent are parsed as IEEE 754 binary64,
  then encoded as `f:` plus 16 lowercase hex digits in big-endian byte order.
  Consequently `1.0` and `1e0` agree, `1` differs, and `-0.0` differs from `0.0`.
- Strings are `s:` plus JSON string encoding with non-ASCII characters escaped as
  lowercase `\uXXXX` sequences (surrogate pairs for non-BMP characters). No Unicode
  normalisation is performed. Equivalent literal/escaped scalar values agree.
- Arrays are comma-separated representations inside brackets, preserving order.
- Objects sort keys by Unicode scalar value, then join encoded key, colon and
  encoded value inside braces.

Reject duplicate keys, invalid UTF-8/unpaired surrogates, NaN and infinities,
including finite-looking exponents that overflow binary64. Do not coerce strings,
booleans or numbers. Do not insert default fields before comparison.

Ordinary command keys and operation history are retained for 900 seconds by default;
active/uncertain operations and active resources keep their identities longer.
Capacity limits are advertised. All sessions, operations, subscriptions and keys
are process-local and disappear on API restart. Prior IDs return 404; a missing
operation does not prove that its robot-side work stopped. Never replay uncertain
work after restart.

Live sessions (including cleanup still in progress) are limited separately from
retained inactive sessions: defaults are 64 and 4,096 respectively. Under history
pressure, the oldest fully released inactive session and its creation retry key
may be discarded early; unresolved work is never evicted to free capacity.
Cleanup history holds at most 128 close/revoke operations; finished records and
their retry keys may be evicted early to admit cleanup. If all cleanup slots are
still running, admission can fail without preventing priority stop.

Priority stop has a dedicated slot per session, independent of ordinary and
cleanup budgets. Requests during an in-progress stop share its operation. Only the
latest stop operation and latest stop retry key per session are retained; a new
stop request can replace that history. A missing old result does not prove any
physical outcome. Clients must not rely on the ordinary 15-minute retention
window for session history under pressure, cleanup history or stop requests.

## Version and change guard

The additive 1.1 surface includes contact discovery, joints/postures, shared joint
and motion state, wake/rest, stiffness and posture commands, absolute joint moves
and timed trajectory runs. The
[`trajectory.json`](fixtures/trajectory.json) fixture is a portable three-pose
document. `Trajectory` and `Keyframe` in the canonical schemas define its file
shape; strict time order, discovered limits and coupled-motor consistency require
semantic validation before dispatch. Motion/hold hardware acceptance remains open.

`python scripts/check_contract.py origin/main` conservatively rejects changes to an
existing route/schema shape without a contract major bump, and additions without
a version bump. An exception permits new optional properties in response-only
objects that already allow additional properties, preserving their existing
properties and constraints. Request-reachable definitions are excluded, including
through nested references: adding validation for a previously unconstrained input
could reject an existing client. Focused tests cover this rule and its required
version bump. Other shape changes still require review and guard refinement before
shipping as a minor change. Documentation-only annotations are ignored. The guard
cannot prove semantic compatibility; lifecycle tests and review remain required.
Package/image versions are independent of contract version.
