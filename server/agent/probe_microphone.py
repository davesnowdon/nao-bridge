"""Run two bounded, count-only capture attempts with the packaged SDK."""
from __future__ import print_function

import argparse
import array
import json
import sys

import qi
from microphone import AudioDevice
from wire import monotonic


def probe(device):
    result = {"stage_ms": {}, "blocks": 0, "frames": 0, "peak_pcm": 0}
    previous = [0]
    started = monotonic()

    def timing(stage, seconds):
        result["stage_ms"][stage] = round(seconds * 1000, 1)

    def collect(blocks):
        for meta, pcm in blocks:
            if meta["sequence"] <= previous[0]:
                continue
            previous[0] = meta["sequence"]
            result["blocks"] += 1
            result["frames"] += meta["frames"]
            result["peak_pcm"] = max(result["peak_pcm"], max(abs(v) for v in array.array("h", pcm)))

    try:
        device.feed(collect, lambda: result["blocks"] < 10 and monotonic() - started < 10,
                    lambda method, *args: method(*args, _async=True), timing)
    except Exception as error:
        result["error"] = str(error)
    result["cleanup_confirmed"] = device.cleanup()
    result["passed"] = (result["cleanup_confirmed"] and result["blocks"] >= 10
                        and result["peak_pcm"] > 0 and "error" not in result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("endpoint", help="Robot SDK endpoint, e.g. tcp://robot.local:9559")
    parser.add_argument("--listen", help="Optional SDK callback listener URI")
    args = parser.parse_args()
    session = qi.Session()
    try:
        try:
            if args.listen:
                session.listen(args.listen)
            session.connect(args.endpoint, _async=True).value(3000)
        except Exception as error:
            print(json.dumps({"runs": [], "error": str(error), "stage": "connection"}, sort_keys=True))
            return 1
        device = AudioDevice(session, monotonic)
        first = probe(device)
        runs = [first]
        if first["cleanup_confirmed"]:
            runs.append(probe(device))
        print(json.dumps({"runs": runs}, sort_keys=True))
        return 0 if len(runs) == 2 and all(run["passed"] for run in runs) else 1
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
