# NAO6 and NAOv5 hardware checks, 2 December 2026

The baseline was PR #39 at `4c4fa00`, running the same Linux amd64 image on both firmware generations. The unit-specific network and operator logs remain local.

| Check | NAO6 / NAOqi 2.8.7.4 | NAOv5 / NAOqi 2.1.4.13 |
| --- | --- | --- |
| Speech and eye-light sequence cancellation | The phrase stopped early. The parent settled after the fade finished. Fresh speech worked, and green eyes were visible with Life disabled. | The phrase stopped early and the queued step never spoke. A fresh session spoke and turned the eyes green. |
| WAV cancellation | The low tones stopped early, followed by silence and both confirmation tones. | The operator confirmed the same result. |
| Recorder and motion | Voice and head touch captured poses. Measured head playback passed, and a 5 Hz recording retained 30 samples without gaps. Wanderer completed a 10 cm step. Sonar triggered a stop during the turn. | Both hand backs and foot bumpers passed through state and two SSE streams. Finite head motion worked. The public SDK completed a measured 10 cm step and stopped. Wanderer stopped on stale observations. Recorder captured a measured pose and retained 30 samples at 5 Hz without gaps. |
| Top camera | The short 1, 3, and 5 fps recordings passed. Longer 3 and 5 fps tests produced partial assets at roughly half the requested cadence, including 5 fps with preview closed. | The short 1 fps recording passed. The 3 and 5 fps recordings were partial. After unconfirmed cleanup at 5 fps, a later still was blocked despite an empty quarantine map. |
| Observer and microphone cleanup | Face observer teardown became unconfirmed once. Microphone setup failed in the default container and with explicitly bound container and host listeners. No microphone blocks arrived. | Microphone capture was gated. |

The [PR #41](https://github.com/davesnowdon/nao-bridge/pull/41) candidate at `d53fc78` recovered Life and Basic Awareness about 16 seconds after its first unconfirmed NAOv5 probe, on the same connection generation. The public API disabled Life in 6.1 seconds, reported success, and fresh state showed a relaxed crouch. A Wanderer step on that candidate stopped on a 347 ms motion sample, with approximately 1 ms of bridge queue time. The bridge confirmed stop. The later concurrent motion reads still need a live Wanderer retest. Life transition timing with the longer deadline remains open on NAO6 and for re-enabling Life on both robots.

The camera and vision recovery changes have regression coverage for delayed native cleanup and for acquiring a new feed or observer after confirmation. The camera pacing test reproduces avoidable frame losses when the first poll hits a duplicate producer timestamp. Sustained acquisition and native callback behavior still need hardware acceptance. The bridge continues to report `hardware_verified: false`.
