# NAOv5 hardware checks on 4 December 2026

The robot ran NAOqi 2.1.4.13. The bridge reported contract `1.28.0`.
The local Docker image ID was `sha256:74685bc7e4063e8117930a8908f875bec7b0e27432a93bcf39f264ab8774a14a`.
[Bridge source at 8d72b08](https://github.com/davesnowdon/nao-bridge/commit/8d72b08419210c1fa46749776d5cc9905203e489)

| Check | Observed result |
| --- | --- |
| Microphone recording and playback | With Autonomous Life active, two six-second captures produced mono 16 kHz WAV files with 95,550 and 94,185 samples. The operator understood the recorded words on playback. Stopping a capture during setup reported `microphone_unavailable`. A subsequent capture succeeded in the same session. |
| Animated speech | With Life disabled and the robot standing, the operator heard the first English phrase and saw a gesture. Cancelling the longer phrase stopped both speech and movement early. The bridge confirmed the stop and the operator heard the next plain phrase once. |
| Installed behaviour | NAOqi reported `animations/LED/CircleEyes` running. Cancellation by name returned `cancelled` with native stop confirmation. The operator saw the moving eye pattern stop and heard the confirmation phrase. |
| Head control | A 400 ms control lease expired during a head turn. The bridge confirmed a hold at the measured position. The final sample was 8.3 degrees for a 13.0 degree target. The operator saw the turn and hold. |

The animated phrase exercised NAOqi's speech gestures. Standalone nod, shake,
wave and point commands remain open for both NAOv5 and NAO6.
