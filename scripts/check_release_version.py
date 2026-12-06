"""Check that a built client wheel and the bridge describe the same release."""

import argparse
import re
import runpy
import tomllib
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


def check(wheel: Path, tag: str | None = None) -> str:
    with ZipFile(wheel) as archive:
        (metadata_path,) = (
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        )
        metadata = BytesParser().parsebytes(archive.read(metadata_path))
    if metadata["Name"] != "nao-bridge-client":
        raise ValueError(f"Unexpected wheel distribution: {metadata['Name']}")
    version = metadata["Version"]
    if not version or not re.fullmatch(r"(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}", version):
        raise ValueError(f"Expected a stable product version, got {version!r}")
    for directory in ("clients/python", "server"):
        path = ROOT / directory / "pyproject.toml"
        declared = tomllib.loads(path.read_text())["project"]["version"]
        if declared != version:
            raise ValueError(f"{path} declares {declared}, wheel declares {version}")
    runtime = runpy.run_path(str(ROOT / "server/nao_bridge/__init__.py"))["__version__"]
    if runtime != version:
        raise ValueError(f"Bridge runtime reports {runtime}, wheel declares {version}")
    if tag is not None and tag != f"v{version}":
        raise ValueError(f"Release tag {tag!r} must match v{version}")
    return version


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--tag")
    args = parser.parse_args()
    print(check(args.wheel, args.tag))
