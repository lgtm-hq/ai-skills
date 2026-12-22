"""Stage the same local publication and launcher runtime for both test suites."""

import json
import os
import platform
import shutil
import subprocess  # nosec B404 - checkout launcher only
import sys
import sysconfig
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from slice_b import FIXTURES, downstream, offline, relay

CHECKOUT = FIXTURES.parents[2]
PACKAGE = CHECKOUT / "npm/ai-skills"


def runtime(root: Path) -> dict[str, str]:
    """Stage an isolated launcher using the checkout engine with no PATH."""
    system = "windows" if sys.platform == "win32" else sys.platform
    arch = "arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "x64"
    bundle = root / "payloads" / f"{system}-{arch}"
    python = (
        bundle / "python" / ("python.exe" if system == "windows" else "bin/python3")
    )
    python.parent.mkdir(parents=True)
    python.symlink_to(Path(sys.executable).resolve())
    (bundle / "engine").mkdir()
    shutil.copyfile(
        PACKAGE / "test/fixtures/engine-entry.py", bundle / "engine/__main__.py"
    )
    home = root / "home"
    home.mkdir()
    return {
        "HOME": str(home),
        "PATH": "",
        "GIT_ALLOW_PROTOCOL": "file",
        "PYTHONPATH": os.pathsep.join(
            [str(CHECKOUT / "src"), sysconfig.get_path("purelib")]
        ),
        "AI_SKILLS_RUNTIME_ROOT": str(root / "payloads"),
        "AI_SKILLS_NO_UPDATE_CHECK": "1",
        "AI_SKILLS_POLICY": str(FIXTURES / "policy.yaml"),
    }


def sk(root: Path, env: dict[str, str], *args: str) -> dict[str, Any]:
    """Call the actual TypeScript launcher in the test consumer's directory."""
    bun = shutil.which("bun")
    if not bun or not (PACKAGE / "node_modules").is_dir():
        pytest.skip("Bun gateway requires bun install in npm/ai-skills")
    result = subprocess.run(  # nosec B603 - local checkout and fixture arguments
        [bun, "run", str(PACKAGE / "bin/skill.ts"), *args, "--json"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        cwd=root,
        timeout=30,
    )
    assert_that(result.returncode).described_as(result.stderr).is_zero()
    report: dict[str, Any] = json.loads(result.stdout)
    return report


if __name__ == "__main__":
    base = Path(sys.argv[1]).resolve()
    with pytest.MonkeyPatch.context() as patch:
        offline(base, patch)
        downstream(relay(base))
    print(json.dumps(runtime(base)))
