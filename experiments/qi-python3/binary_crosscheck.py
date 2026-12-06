# -*- coding: utf-8 -*-
"""Show how a qi binding sends and receives a byte string that is not valid UTF-8.

Runs unchanged under Python 2 (qi 1.6.7) and Python 3 (qi 3.1.5), so it keeps
Python 2 syntax. Write with one binding, then read with each:

  python binary_crosscheck.py tcp://127.0.0.1:9614 write
  python binary_crosscheck.py tcp://127.0.0.1:9614 read

It only touches its own ALMemory keys.
"""
from __future__ import print_function

import sys

import qi

SAMPLE = b"\x00\x01\xfeabc"
KEYS = (("QiProbe/Binary/bytes", SAMPLE), ("QiProbe/Binary/bytearray", bytearray(SAMPLE)))


def main():
    url, mode = sys.argv[1], sys.argv[2]
    if mode not in ("write", "read"):
        sys.exit("mode must be write or read, not %r" % mode)
    version = getattr(qi, "__version__", "1.6.7")
    session = qi.Session()
    session.connect(url, _async=True).value(5000)
    memory = session.service("ALMemory", _async=True).value(2000)
    for key, value in KEYS:
        if mode == "write":
            memory.insertData(key, value, _async=True).value(2000)
            print("qi %s wrote %s as %s" % (version, key, type(value).__name__))
        else:
            back = memory.getData(key, _async=True).value(2000)
            print("qi %s read %s as %s %r" % (version, key, type(back).__name__, back))
    session.close()


if __name__ == "__main__":
    main()
