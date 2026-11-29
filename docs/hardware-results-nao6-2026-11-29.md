# NAO6 increment 3 smoke test, 29 November 2026

The robot reported NAOqi 2.8.7.4. Increment 3 testing used `7dd4afb` with the
discovery-frame fix at `6d2ccaf`. The operator observed the walk, early stop,
and three-pose replay. Distances below are sensor-backed bridge odometry.
[Increment 3 PR](https://github.com/davesnowdon/nao-bridge/pull/38) ·
[Discovery fix PR](https://github.com/davesnowdon/nao-bridge/pull/40)

The increment 2 image at `1e8cf5d` separately passed both hand backs and both
foot bumpers through fresh state and two independent SSE streams.

| Check | Observed result |
| --- | --- |
| Discovery and odometry | Stable connection with fresh motion and joint samples. |
| Finite walk | A 10 cm forward command succeeded. Odometry measured 10.2 cm forward, 3.5 cm right and 7.2° of right yaw. |
| Priority locomotion stop | A 28 cm move was interrupted at 6.0 cm total forward travel. The API stop operation took 223 ms and reported the walk cancelled with no unresolved operations. |
| Finite joint motion | Both head directions and three left-hand positions were measured. Scoped head cancellation and a replay of three captured poses completed. |
| Sonar in Wanderer | Estimated room ranges of about 1.1 m and 2.5 m dropped to minima of 0.28 m and 0.30 m with an object in front of the robot. Both ranges returned near baseline after removal. Placement was approximate. |
| Still in Wanderer | A 320×240 top-camera PNG passed checksum verification. Its matching odometry sample preceded the image acquisition midpoint by 72.8 ms. |

Disabling Autonomous Life placed the robot in a relaxed crouch, but the API
reported an unknown result and quarantined motion. Testing resumed after the
operator confirmed the robot was stationary and the test bridge was restarted.
The robot was left standing and idle with Autonomous Life disabled.

This is a smoke test on one NAO6. NAOv5 coverage, continuous velocity, physical
hold, and faults during locomotion remain open. Discovery keeps
`hardware_verified: false`.
