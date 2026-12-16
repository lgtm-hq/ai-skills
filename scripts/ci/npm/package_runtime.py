#!/usr/bin/env python3
"""Build a scripts-free launcher or native runtime from a clean uv environment."""

import argparse
import json
import os
import platform
import shutil
import subprocess  # nosec B404 - fixed build-tool invocations
import sys
import sysconfig
import tarfile
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ai_skills_engine.install.transport import ARTIFACTS
from ai_skills_engine.publish.catalog import TARGETS

ROOT = Path.cwd()
GATEWAY = ROOT / "npm/ai-skills"
RELEASE = version("ai-skills")


def _runtime(stage: Path, manifest: dict[str, Any]) -> str:
    """Copy the standalone interpreter and locked runtime closure, without links."""
    os_name = "windows" if os.name == "nt" else sys.platform
    machine = platform.machine().lower()
    cpu = {"aarch64": "arm64", "amd64": "x64", "x86_64": "x64"}.get(machine, machine)
    target = f"{os_name}-{cpu}"
    if target not in TARGETS:
        raise ValueError(f"unsupported runtime: {target}")
    manifest.update(
        name=manifest["name"] + "-" + target,
        os=[sys.platform],
        cpu=[cpu],
        files=["python", "engine", "NOTICE.md", "LICENSE"],
    )
    ignore = shutil.ignore_patterns(
        "__pycache__", "*.pyc", ".venv", "pip", "pip-*", "pip3*"
    )
    shutil.copytree(src=Path(sys.base_prefix), dst=stage / "python", ignore=ignore)
    shutil.copytree(
        src=Path(sysconfig.get_path("purelib")), dst=stage / "engine/lib", ignore=ignore
    )
    shutil.copyfile(Path(__file__).with_name("entry.py"), stage / "engine/__main__.py")
    interpreter = (
        stage / "python" / ("python.exe" if os.name == "nt" else "bin/python3")
    )
    verifier = interpreter.with_name(
        "verify-artifact.exe" if os.name == "nt" else "verify-artifact"
    )
    subprocess.run(  # nosec B603 - repository verifier, no shell
        [
            require_tool("bun"),
            "build",
            "--compile",
            "lib/verify-artifact.ts",
            "--outfile",
            str(verifier),
        ],
        cwd=GATEWAY,
        check=True,
    )
    result = subprocess.run(  # nosec B603 - just-built isolated runtime
        [str(interpreter), "-I", "-B", str(stage / "engine/__main__.py"), "--version"],
        env={**os.environ, "PATH": ""},
        cwd=stage,
        check=True,
        capture_output=True,
        text=True,
    )
    if result.stdout.strip() != RELEASE:
        raise ValueError("unexpected bundled engine version")
    return f"ai-skills-{target}.tgz"


def require_tool(name: str) -> str:
    """Locate a build dependency.

    Args:
        name: Executable name.

    Returns:
        Resolved executable path.

    Raises:
        ValueError: When the executable is missing.
    """
    binary = shutil.which(name)
    if not binary:
        raise ValueError(f"missing {name}")
    return binary


def main() -> None:
    """Pack exactly the native payload or the version-matched npm launcher."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("native", "launcher"))
    args = parser.parse_args()
    if os.environ["TAG"] != "v" + RELEASE:
        raise ValueError("release tag and engine version differ")
    output = ROOT / "dist/runtime"
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as temp:
        stage = Path(temp)
        for name in ("NOTICE.md", "LICENSE"):
            shutil.copyfile(ROOT / name, stage / name)
        source = json.loads((GATEWAY / "package.json").read_bytes())
        manifest = {key: source[key] for key in ("name", "license", "repository")}
        manifest["version"] = RELEASE
        if args.mode == "launcher":
            manifest.update(
                {key: source[key] for key in ("type", "bin", "files", "engines")}
            )
            manifest["dependencies"] = {ARTIFACTS: RELEASE}
            manifest["optionalDependencies"] = {
                source["name"] + "-" + target: RELEASE for target in TARGETS
            }
            for path in source["files"]:
                if path.startswith("dist/"):
                    (stage / path).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(GATEWAY / path, stage / path)
            (stage / "dist/bin/skill.js").chmod(0o755)
            filename = "launcher.tgz"
        else:
            filename = _runtime(stage, manifest)
        (stage / "package.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        subprocess.run(  # nosec B603 - fixed Bun pack command
            [require_tool("bun"), "pm", "pack", "--filename", str(output / filename)],
            cwd=stage,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        with tarfile.open(output / filename) as archive:
            packed = {
                item.name.removeprefix("package/") for item in archive if item.isfile()
            }
            required = {
                path.relative_to(stage).as_posix()
                for path in stage.rglob("*")
                if path.is_file()
            }
            if required != packed:
                raise ValueError(
                    f"pack inventory mismatch: {sorted(required ^ packed)[:10]}"
                )


if __name__ == "__main__":
    main()
