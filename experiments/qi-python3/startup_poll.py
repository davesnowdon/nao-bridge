# -*- coding: utf-8 -*-
"""Open a new qi session five times a second and summarise the outcomes.

Runs unchanged under Python 2 (qi 1.6.7) and Python 3 (qi 3.1.5), so it keeps
Python 2 syntax. Start it under both bindings, then start the broker, to see
how each binding fares while a broker comes up and afterwards:

  python startup_poll.py tcp://127.0.0.1:9614 30

It only connects and reads the ALMemory version, so it is safe against a robot.
"""
from __future__ import print_function

import sys
import time

import qi

INTERVAL_SECONDS = 0.2


def attempt(url):
    session = qi.Session()
    try:
        session.connect(url, _async=True).value(3000)
        memory = session.service("ALMemory", _async=True).value(2000)
        memory.version(_async=True).value(2000)
        return "ok"
    except Exception as error:  # noqa: BLE001 - a probe reports everything
        return " ".join(str(error).split())[:40]
    finally:
        if session.isConnected():
            session.close()


def main():
    url, seconds = sys.argv[1], float(sys.argv[2])
    start = time.time()
    runs = []
    while time.time() - start < seconds:
        at = round(time.time() - start, 1)
        outcome = attempt(url)
        if runs and runs[-1][2] == outcome:
            runs[-1][1] = at
            runs[-1][3] += 1
        else:
            runs.append([at, at, outcome, 1])
        time.sleep(INTERVAL_SECONDS)
    summary = "; ".join("%s-%ss %s x%d" % tuple(run) for run in runs)
    print("qi %s %s" % (getattr(qi, "__version__", "1.6.7"), summary))


if __name__ == "__main__":
    main()
