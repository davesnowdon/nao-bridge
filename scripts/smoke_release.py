"""Exercise an installed SDK wheel against a release image running the fake backend."""

import sys
from importlib.metadata import version

from nao_bridge_client import Nao
from nao_bridge_client.cli import main as command

with Nao(sys.argv[1]) as nao:
    robot = nao.robot.info()
    assert robot.backend == "fake"
    assert robot.bridge_version == version("nao-bridge-client")
    with nao.events.subscribe(samples=[{"groups": ["sensors"], "rate_hz": 5}]) as stream:
        sample = next(event for event in stream if event.type == "state.sample")
        assert sample.data["state"]["groups"]["sensors"]["quality"] == "fresh"
    assert nao.speech.say("Release smoke test", timeout=10).status == "succeeded"
assert command(["say", "Release smoke test from the shell", "--bridge", sys.argv[1]]) == 0
