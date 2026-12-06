"""Run one robot command from a shell: speak a phrase or save a photo.

Each command opens a session, waits for the outcome and closes the session.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .client import Nao
from .errors import BridgeError, ProtocolError

PROGRAM = "nao-bridge-client"
DEFAULT_BRIDGE = "http://127.0.0.1:3000"
DEFAULT_TIMEOUT_SECONDS = 30.0
EXIT_FAILURE = 1
EXIT_INTERRUPTED = 130


def _seconds(text: str, *, allow_zero: bool) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a number of seconds") from None
    if not math.isfinite(value) or value < 0 or (value == 0 and not allow_zero):
        raise argparse.ArgumentTypeError(
            "expected a finite number of seconds, zero or more"
            if allow_zero
            else "expected a finite number of seconds above zero"
        )
    return value


def _positive_seconds(text: str) -> float:
    return _seconds(text, allow_zero=False)


def _nonnegative_seconds(text: str) -> float:
    return _seconds(text, allow_zero=True)


def _say(nao: Nao, args: argparse.Namespace) -> int:
    if args.ready_timeout:
        nao.speech.wait_ready(timeout=args.ready_timeout)
    operation = nao.speech.say(
        args.text,
        timeout=args.timeout,
        animated=True if args.animated else None,
        voice=args.voice,
        language=args.language,
    )
    print(operation.id, operation.status)
    return 0


def _capture(nao: Nao, args: argparse.Namespace) -> int:
    if not args.overwrite and os.path.lexists(args.path):
        raise FileExistsError(args.path)
    operation = nao.vision.capture(args.camera, resolution=args.resolution, timeout=args.timeout)
    result = operation.data.result
    asset_id = result.get("asset_id") if isinstance(result, dict) else None
    if not isinstance(asset_id, str):
        raise ProtocolError("Capture result did not name an asset")
    try:
        nao.assets.download(asset_id, args.path, overwrite=args.overwrite)
    finally:
        if not args.keep:
            _discard(nao, asset_id)
    print(args.path)
    return 0


def _discard(nao: Nao, asset_id: str) -> None:
    try:
        nao.assets.delete(asset_id)
    except BridgeError as error:
        _report(f"could not remove asset {asset_id} from the bridge", error)


def _report(context: str, error: BridgeError | None = None) -> None:
    message = f"{PROGRAM}: {context}"
    if error is not None:
        message += f": {error.code}: {error}"
        if error.details:
            message += " " + json.dumps(error.details, sort_keys=True)
    print(message, file=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--bridge",
        default=DEFAULT_BRIDGE,
        metavar="URL",
        help=f"bridge address (default: {DEFAULT_BRIDGE})",
    )
    common.add_argument(
        "--timeout",
        type=_positive_seconds,
        default=DEFAULT_TIMEOUT_SECONDS,
        metavar="SECONDS",
        help=f"how long to wait for the outcome (default: {DEFAULT_TIMEOUT_SECONDS:g})",
    )
    parser = argparse.ArgumentParser(prog=PROGRAM, description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    say = commands.add_parser(
        "say", parents=[common], help="speak a phrase and wait until it finishes"
    )
    say.add_argument("text", help="what the robot should say")
    say.add_argument("--animated", action="store_true", help="gesture while speaking")
    say.add_argument("--voice", help="an installed voice name")
    say.add_argument("--language", help="an installed language name")
    say.add_argument(
        "--ready-timeout",
        type=_nonnegative_seconds,
        default=0.0,
        metavar="SECONDS",
        help="first wait up to this long, separately from --timeout, for a running "
        "bridge to report speech available, for example while the robot boots "
        "(default: do not wait)",
    )
    say.set_defaults(run=_say)

    capture = commands.add_parser(
        "capture", parents=[common], help="save one camera frame as a PNG file"
    )
    capture.add_argument("path", type=Path, help="where to save the PNG file")
    capture.add_argument("--camera", help="camera ID such as top or bottom (default: top)")
    capture.add_argument(
        "--resolution", metavar="WIDTHxHEIGHT", help="for example 640x480 (default: 320x240)"
    )
    capture.add_argument("--overwrite", action="store_true", help="replace an existing file")
    capture.add_argument(
        "--keep", action="store_true", help="also leave the image in the bridge's asset store"
    )
    capture.set_defaults(run=_capture)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        client = Nao(args.bridge)
    except ValueError as error:
        parser.error(f"--bridge {args.bridge}: {error}")
    try:
        with client as nao:
            return args.run(nao, args)
    except BridgeError as error:
        _report(f"{args.command} failed", error)
    except FileExistsError as error:
        existing = error.filename or (error.args[0] if error.args else "the destination")
        _report(f"{existing} already exists; pass --overwrite to replace it")
    except TimeoutError as error:
        _report(f"{args.command} timed out: {error}")
    except OSError as error:
        _report(f"{args.command} failed: {error}")
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    return EXIT_FAILURE


if __name__ == "__main__":
    raise SystemExit(main())
