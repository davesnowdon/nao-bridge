"""Bounded Python 2/3 NDJSON framing for the private agent protocol."""

from __future__ import print_function

import ctypes
import json
import os
import socket
import time

VERSION = 1
MAX_FRAME = 16384
MAX_EVENT_FRAME = 65536


class OversizedFrame(ValueError):
    pass


if hasattr(time, "monotonic"):
    monotonic = time.monotonic
else:

    class Timespec(ctypes.Structure):
        _fields_ = [("seconds", ctypes.c_long), ("nanoseconds", ctypes.c_long)]

    _clock = ctypes.CDLL("librt.so.1", use_errno=True).clock_gettime
    _clock.argtypes = [ctypes.c_int, ctypes.POINTER(Timespec)]
    _clock.restype = ctypes.c_int

    def monotonic():
        value = Timespec()
        if _clock(1, ctypes.byref(value)) != 0:
            raise OSError(ctypes.get_errno(), "clock_gettime")
        return value.seconds + value.nanoseconds / 1e9


def encode(message, max_frame=MAX_FRAME):
    data = (
        json.dumps(message, separators=(",", ":"), allow_nan=False).encode("utf-8")
        + b"\n"
    )
    if len(data) > max_frame:
        raise OversizedFrame("frame has %d bytes, limit is %d bytes" % (len(data), max_frame))
    return data


def replace_slot(path, header, payload):
    pending = path + ".tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    with os.fdopen(os.open(pending, flags, 0o600), "wb") as output:
        output.write(header)
        output.write(payload)
    os.rename(pending, path)


def reject_constant(value):
    raise ValueError("nonfinite number: " + value)


def frames(sock, idle_timeout=None):
    buffer = b""
    last_data = monotonic()
    while True:
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            if buffer and monotonic() - last_data >= 2:
                raise RuntimeError("partial frame read timeout")
            if idle_timeout is not None and monotonic() - last_data >= idle_timeout:
                raise RuntimeError("frame read timeout")
            continue
        if not chunk:
            if buffer:
                raise ValueError("truncated frame")
            return
        buffer += chunk
        last_data = monotonic()
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            if len(line) + 1 > MAX_FRAME:
                raise ValueError("oversized frame")
            message = json.loads(line.decode("utf-8"), parse_constant=reject_constant)
            if not isinstance(message, dict):
                raise ValueError("object required")
            yield message
        if len(buffer) >= MAX_FRAME:
            raise ValueError("oversized frame")
