"""Check contextual speech and its interruption on a supervised NAO."""

import argparse
import sys

from nao_bridge_client import BridgeError, Nao, OperationCancelled


def confirmed(question: str) -> bool:
    return input(question + " [y/N] ").strip().lower() in {"y", "yes"}


def check(bridge: str, voice: str | None = None, language: str | None = None) -> None:
    with Nao(bridge, name="animated-speech-check") as nao:
        robot = nao.robot.info()
        options = nao.speech.options()
        print(f"{robot.name or robot.robot_id} ({robot.model}, NAOqi {robot.naoqi_version})")
        if options.animated.status != "available":
            raise RuntimeError(f"Animated speech unavailable: {options.animated.reason}")
        print("Installed voices:", ", ".join(options.voices))
        print("Animated languages:", ", ".join(options.animated_languages))
        if not confirmed("Is NAO awake, standing and clear to gesture?"):
            raise RuntimeError("Check stopped before dispatch")
        nao.speech.say(
            "Hello everyone. Let me tell you a story.",
            animated=True,
            voice=voice,
            language=language,
            timeout=30,
        )
        if not confirmed("Did you hear the phrase and see contextual movement?"):
            raise RuntimeError("Expressive completion was not observed")
        phrase = "There were three friends who loved to tell stories. "
        op = nao.speech.say(phrase * 8, animated=True, voice=voice, language=language, wait=False)
        print("Operation", op.id)
        input("Press Enter while the second phrase and gestures are in progress. ")
        try:
            op.cancel(timeout=10)
        except OperationCancelled as error:
            if not (error.operation.result or {}).get("stop_confirmed"):
                raise RuntimeError("Cancellation did not confirm a native stop") from error
        else:
            raise RuntimeError("The utterance finished before cancellation")
        if not confirmed("Did both the voice and gesture stop early and stay stopped?"):
            raise RuntimeError("Physical stop was not confirmed")
        nao.speech.say("Fresh speech works.", timeout=15)
        if not confirmed("Did you hear the fresh phrase once?"):
            raise RuntimeError("Fresh speech was not confirmed")
    print("Animated speech check passed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge", default="http://127.0.0.1:3000")
    parser.add_argument("--voice", help="Installed voice for both animated phrases")
    parser.add_argument("--language", help="Installed language for both animated phrases")
    args = parser.parse_args()
    try:
        check(args.bridge, args.voice, args.language)
    except (BridgeError, RuntimeError, TimeoutError, EOFError) as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        sys.exit(130)
