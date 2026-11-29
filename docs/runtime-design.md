# Runtime and event transport design

Status: architecture and implementation direction, 6 November 2026. The maintained-base Python/ASGI split is implemented for increment 1; see [implementation evidence](implementation-status.md). Physical robot behavior and Apple Silicon acceptance remain separate gates. Media, motion and sequences below describe later increments.

The [original container experiment](runtime-experiment.md) and [maintained-base comparison](inverted-packaging-experiment.md) provide executable packaging and IPC evidence for Linux amd64. It exercises the complete pinned candidate dependency set beside the real SDK; the production increment-1 suite adds API/agent supervision and HTTP/SSE conformance. Physical robot behavior and Apple Silicon acceptance remain separate gates.

## Two processes, one container

```mermaid
flowchart LR
    Clients[Python and future clients] -->|HTTP commands and state| API[Modern Python ASGI API]
    API -->|SSE events| Clients
    API -->|Bounded local control protocol| Agent[Python 2 robot agent]
    Agent -->|Replies and observations| API
    Agent <--> SDK[NAOqi SDK and robot]
    Agent -->|Separate bounded media transfer| Store[Modern recording and asset workers]
    API --> Store
    Store -->|HTTP media and downloads| Clients
```

| Modern API process | Legacy robot agent |
| --- | --- |
| HTTP/SSE and public contract validation | Bundled SDK loading and native service connections |
| Sessions, resource ownership, operation history/idempotency | Native callbacks and service-scoped task handles |
| Server-side sequence/parallel scheduling and cancellation coordination | Narrow typed command dispatch, native completion/cancel adapters |
| State cache, freshness classification, event fan-out | Shared physical state acquisition and receipt/source timestamps |
| Asset quotas/retention/checksums, recording lifecycle, media serving | Native camera/audio acquisition and bounded data transfer |
| Explicit recovery requests | Generation checks, expiry enforcement, stop/hold and fencing acknowledgement |

The agent is an adapter, not a second public API or arbitrary NAOqi/Python execution service. Its protocol enumerates the supported primitive actions and observations. The modern process remains authoritative for public semantics; the agent repeats constraints needed at dispatch time, such as generation, expired deadlines, setpoint order, joint bounds, and validity of native handles.

Keep those checks narrow: validate the command envelope, finite values, cached discovered limits, authority/order/deadline, and service/handle ownership at the native boundary. Do not reproduce public defaults, profile expansion, sequence validation, or resource policy in Python 2. Use portable fixtures and a versioned capability snapshot to keep boundary checks consistent with the modern process. Generation, sequence, and TTL alone do not establish that a numeric target or native handle is valid.

One agent owns the robot, and one API process owns its public state. Do not start multiple independent API workers with duplicated sessions or resource tables. Use asynchronous HTTP/event handling and bounded workers for blocking file/codec work. A lightweight supervisor manages both processes and shutdown/restart; the deployment remains one container per robot, with no broker requirement.

## Why modern Python first

The API workload is chiefly protocol/state coordination and I/O. Modern Python offers typed domain models, async I/O, schema tooling, and the same testing/tooling ecosystem as the initial client. Start with an ASGI application; FastAPI/Starlette with Uvicorn is the candidate stack to pin and prove in 1A. Keep the canonical OpenAPI/JSON schemas independent of framework-generated models, and test for drift. Heavy encoding or checksumming must not block the event loop.

Rust is a credible alternative: explicit ownership and a suitably linked binary can simplify some deployment constraints. It does not remove distributed-state, cancellation, native-task, or robot-disconnect problems, and a future Rust client does not require a Rust server. We should not add a second modern implementation language solely for hypothetical throughput. Reconsider Rust if the Python stack cannot be packaged reproducibly beside the SDK, or measured resource/latency constraints justify the cost.

The [FastAPI concurrency documentation](https://fastapi.tiangolo.com/async/) describes async request handling; the project's [SSE](https://fastapi.tiangolo.com/tutorial/server-sent-events/) and [WebSocket](https://fastapi.tiangolo.com/advanced/websockets/) documentation establish that either transport is available in the candidate modern stack. These establish available mechanisms, not benchmark results for NAO Bridge.

## Selected packaging and fallback

Use a pinned Ubuntu 24.04 base with the original Python 2 interpreter, the pinned qi wheel and required legacy libraries in a private prefix, alongside a separately pinned modern Python/ASGI runtime. The [maintained-base experiment](inverted-packaging-experiment.md) passes the full Linux amd64 integration suite, binary dependency audit and synthetic media execution. Adopt that direction for production integration; keep the proven legacy-base recipe as a comparison reference. Apple Silicon and real-robot validation of the current image remain open; earlier hardware results are tied to their [recorded images](implementation-status.md).

The old Ubuntu Flask package was a deliberate workaround for unavailable legacy PyPI dependencies. The recipe copies the Python 2 interpreter and private libraries from an immutable donor stage, omitting Flask and unrelated application packages. Hardware testing exposed a cancellation-protocol incompatibility in the donor's qi binding. The runtime now installs the official, hash-pinned qi 1.6.7 Python 2 wheel and omits the donor SDK; its dependencies are bundled or supplied by the private libraries and maintained base, without resolving old Python dependencies from PyPI. Preserve the interpreter ABI; a Python 2 rebuild is a separate change requiring the same tests. See the [packaging inputs](../server/packaging/README.md).

Keep `PYTHONPATH`, `LD_LIBRARY_PATH`, and interpreter selection isolated between processes. Only the legacy agent receives the qi wheel and private-library paths; no SDK SONAME aliases remain. Both processes use the maintained base's glibc and loader; do not copy donor glibc components into the image. The base also supplies `libcrypt`, `libnsl` and the C++/GCC runtimes. Python 2's SSL extensions and the qi wheel use the donor OS package's private OpenSSL 1.0 libraries. The configured non-root user passes the experiment. Production mounts and callback networking still need validation.

Pin and record the base/donor digests, interpreter archive, modern wheels, complete OS package inventory, and copied legacy library hashes/provenance. Keep package copyright files. The OS repository is pinned to an Ubuntu archive snapshot: live-archive removal of locked packages reproduced the rebuild risk on 18 November. Retain artifacts for longer-term availability; a version lock or snapshot service alone is not an indefinite archive guarantee. Fetch dependencies at build time only. Refresh pins deliberately and rerun the binary/native/ASGI/IPC checks; a maintained base does not update the vendored SDK libraries or separately bundled Python runtime.

The tested modern interpreter is a [python-build-standalone](https://gregoryszorc.com/docs/python-build-standalone/main/running.html) distribution supporting dynamic extension modules, identical in both comparison images. Its compatibility is established by the actual dependency and execution tests, not just a minimum-glibc claim. Rust remains a fallback only if a measured supported-platform or resource constraint justifies it; current Linux results do not require changing languages. Do not move the public stateful API into Python 2 or add a required second container to resolve packaging issues.

## Internal protocol

Start with versioned newline-delimited JSON over a permission-restricted local Unix socket. It is private to the two supervised processes, never an exposed TCP/HTTP service. Use named messages with a bounded frame size, request ID, API/agent instance IDs, connection/control generation, action, and typed payload. Replies distinguish accepted, completed, rejected, and unknown native outcomes; notifications preserve structured values. No pickle, Python expressions, or arbitrary proxy method strings.

Maintain separate bounded control/response, observation, and bulk-media paths so a camera stream or slow client cannot prevent a stop/heartbeat. A shared file or framed binary transfer can carry bounded media using validated opaque handles; do not embed large base64 frames in command JSON. Define ownership, finalization, cancellation, size limits, and cleanup for transferred buffers/files. Public assets remain managed by the modern process.

The current implementation has separate priority, ordinary command, interactive
control, and observation Unix-socket lanes. Interactive updates use a bounded
latest-target slot and independent expiry/hold workers, not the ordinary native
worker queue. The priority lane retains request capacity when control traffic is
busy. Both the private control path and HTTP operation lifecycle are tested in the
SDK fixture. Python control helpers have socket-level integration coverage; progress is tracked in
[increment-2-status.md](increment-2-status.md). Bulk media transfer remains later work.

Protocol fixtures must cover version mismatch, partial/malformed frames, unexpected EOF, request timeout after native dispatch, duplicate request IDs, stale generations, saturated queues, and agent restart. Never retransmit uncertain side-effecting native calls merely because an IPC response was lost. Translate ambiguity into the public Operation's `unknown` state.

The API grants bounded control authority tied to the current session/generation. The agent rejects old generations and expired grants before dispatch. Convert API deadlines into agent-local monotonic deadlines through a measured bounded request exchange; do not extend a TTL by a long queue delay or compare unrelated clock origins blindly. The API must retain enough request evidence to reconcile a lost reply while both process instances remain unchanged. This is not durable exactly-once execution across crashes.

For processes in the same Linux container/time namespace, the experiment confirms Python 2 `clock_gettime(CLOCK_MONOTONIC)` and Python 3 `time.monotonic()` share a clock domain. Use that explicit deployment invariant with a handshake sanity check, preserving the original absolute deadline through queues. A future split across clock domains requires measured clock translation instead.

## Expiry, failures, and recovery

- The agent independently checks interactive-control TTL and API heartbeat liveness. A session-renewal PATCH cannot extend an interactive setpoint's TTL. Tentative API-heartbeat target: every 250 ms, lost after one second; measure under representative load before release.
- Native work cannot monopolize the heartbeat/watchdog reader or priority stop path. Prove independent dispatch capacity with a blocked ordinary native call; a separate queue alone is insufficient if all calls share the same blocking lock or transport.
- On API/IPC loss, invalidate its control authority, reject queued setpoints, and attempt controlled stop/hold and cancellation of native work. If API restarts while the agent survives, require a generation handshake and reconciliation before accepting new commands.
- When the API loses an established IPC lane, it closes the other lanes and gives a live agent a bounded window to act on priority-lane EOF before terminating it. The lost replies remain unknown to the API.
- On agent loss, the API remains available for diagnostics, reports unknown affected operations, and invalidates old control sessions. Restarting the agent does not establish that robot-side tasks have stopped. Reconnect, discover, and reconcile before releasing affected resources.
- Robot-network loss, an agent crash, or entire-container failure can prevent a stop reaching the robot. Keep that boundary explicit; bounded finite movement remains the default Wanderer strategy.
- Explicit revocation fences old work at the agent before resource release. If a native call has already been dispatched, fencing cannot retract it. A force-release result must retain that uncertainty and identify unresolved native work; original operations do not become successful. Reject override if the dispatch boundary cannot acknowledge the generation change.

The modern process owns the recovery workflow; the agent owns evidence about native dispatch/stop. Log correlated IDs across both processes and define process/agent readiness separately from robot connectivity. Test both graceful shutdown and forced process termination in the actual combined container.

Evaluate whole-container restart as a simpler operational recovery option in 1A, but do not treat it as a replacement for these failure semantics. Pipe/socket EOF detects closure, not a frozen or deadlocked process that retains its descriptors; the experiment's frozen-API case requires an independent liveness deadline. Setpoint TTL alone does not cover other in-flight native work. A fresh container also cannot prove earlier robot-side tasks stopped, and generation fencing remains necessary for session revocation and queued work while processes are alive. The current contract retains API diagnostics after agent loss. Compare lost diagnostics/operation evidence, shutdown ordering, bounded stop attempts, and fresh-start behavior before changing that choice; do not implement two recovery modes speculatively.

API state is process-local. A fresh API instance does not reload operations, sessions, subscriptions, idempotency keys or resource ownership. There is no operation journal or data volume requirement in increment 1. Agent restarts retain only the state still held by the running API. Neither kind of restart proves that robot-side work stopped; do not automatically replay it.

## Recording acquisition and asset storage

Resolve acquisition separately for video and audio in 1A, with full recording acceptance in 4B. Prefer acquisition through NAOqi into bounded bridge-side buffers: camera images from the video-device subscription and microphone buffers through the SDK's supported callback/module mechanism. This avoids making robot filesystem access or SSH access a deployment prerequisite. Native robot-side recorders are alternatives to measure, not an automatic shortcut: a bridge Asset then requires reliable file retrieval, quota/cleanup on both machines, file-access setup, and recovery after interrupted recording or transfer. Keep robot filenames private and never infer that arbitrary robot files can be downloaded through the public API.

Start the video-format experiment with MJPEG in one explicitly selected container, with WAV as the initial audio candidate where supported. JPEG frames still need a tested encoder and a valid container muxer; this is not a promise of zero codec dependencies. Encode/mux in bounded modern-process workers, outside the event loop and priority IPC path. Test decoding and seeking in the intended applications, rate/size tradeoffs, and stream timestamps before advertising formats. H.264 is a later requirement-driven option.

Write sample recordings in the modern process from the same acquisition feed as `/state` and `state.sample`, before per-viewer coalescing or drops. A recording has its own bounded writer queue and explicit loss markers; it must not depend on an SSE subscriber keeping up.

Recognition configuration has a separate supervised worker and a one-request
queue on the private command lane, so four occupied ordinary command workers do
not prevent listener cleanup. One API-owned native producer uses increasing
configuration revisions; the modern process owns session-specific logical listeners
and filters their hypotheses. Each native setter checks the current API authority.
Authority loss immediately fences callbacks and later writes, then a separate
bounded cleanup worker attempts the owned unsubscribe. It does not block the
watchdog/actuator stop path. Public priority stop leaves an in-flight configuration
to finish in order while the API requests producer shutdown; cutting through a
native language/vocabulary setter could leave its outcome uncertain.

The native shared sampler has four permanent, supervised workers: sensors
(contacts/battery), joints, motion/posture, and autonomy. Each runs one acquisition
at a time with a requested 10 Hz cadence; a slow group cannot occupy another
group's worker. Native call timeouts remain bounded. A failed group reports its
own unavailable reading without discarding unrelated services. Discovery and
connection monitoring run separately. Reconnect changes the sampler generation
and captures new service adapters; old in-flight results are discarded before
publication. Workers are reused across reconnects, so failures cannot accumulate
threads or a queued backlog of acquisition requests. The modern cache combines
per-group updates with their original acquisition windows, not a claimed atomic
snapshot. Native service serialization and actual source rates still need hardware
measurement.

The implemented storage foundation uses one bounded JSON manifest per asset,
without a database. Bounded recording workers and public routes now connect it
to the acquisition feed. An exclusive directory lock prevents two API processes
from sharing quota accounting. Admission reserves each recording's maximum content
size and an asset-count slot. Compute SHA-256 incrementally while writing; fsync
content, atomically rename it, then atomically publish/fsync finalized metadata.
Active files are not downloadable. Finalized content, including partial recordings,
is immutable. Open readers pin assets against deletion and expiry.

At startup, reconcile writing/deleting manifests before admitting new work. Keep
interrupted recordings as partial assets with an explicit interruption error,
trimming incomplete NDJSON tails and hashing surviving bytes. Validate completed
file sizes/checksums; storage initialization fails closed on corrupt metadata or
unaccounted contents instead of silently losing data. Robot control remains available
with recording storage marked unavailable. Interrupted deletion is resumed through a durable tombstone.
Quota covers content bytes, with separate bounded metadata/count overhead; do not
evict unexpired assets to admit new work. Run storage I/O in bounded workers outside
the event loop and priority IPC path. This storage retains recording data only:
it never restores sessions, operations, or robot commands.

## Retain HTTP commands and SSE events

The modern runtime removes the old Flask/WebSocket dependency obstacle. We have reconsidered the choice on API needs and retain HTTP/SSE:

- Events and sampled state flow from bridge to clients; commands already have clean HTTP admission, errors, idempotency, and operation resources.
- Reactive joint/base controls can update through persistent HTTP connections using ordered, latest-value setpoints. They do not require an event socket to become a command protocol. Test their actual update rate/latency before claiming HTTP is sufficient at arbitrary rates.
- Cameras/audio/files keep dedicated binary media paths. SSE carries neither encoded media nor large payloads.
- WebSockets would require defining command framing, acknowledgements, correlation, errors, flow control, and reconnect semantics alongside the HTTP contract. Transport choice alone solves none of session ownership or motion expiry.

No historical event replay ships in this plan. Reconnect sends readiness, an explicit gap, and current state; GET operations reconciles retained outcomes, and recordings retain sample/media data independently. SSE's standard reconnection fields do not imply server retention. Explicit session renewals remain separate from observation traffic.

Reconsider an optional WebSocket data/control channel only if measured interactive workloads need it, or a concrete full-duplex media feature is added. That would reuse the existing domain/operation/ownership semantics, not replace them. Neither WebSockets nor a second event transport is required in these four increments.

## Capacity and acceptance

Initial supported targets are eight simultaneous SSE streams, four per session, sixteen subscriptions total, and the per-stream queue bounds in the API plan. Expose actual configured limits in capabilities. Validate command acceptance, cancellation/stop, shared sampling, and renewals at that limit, with slow consumers and active media. Reject excess admission; do not merely grow threads/queues.

Async stream handling removes the assumption that each stream needs a Flask thread, but memory, sockets, native callbacks, media workers, and IPC all still need budgets. Publish measurements for the selected Python/runtime dependencies and robot/host matrix. If the target is not met, reduce and document supported limits or resolve the bottleneck before release.
