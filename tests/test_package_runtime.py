"""Regression tests for the standalone CPython layouts and release gate."""

import json
import subprocess  # nosec B404 - isolated import probe
import sys
import tarfile
from pathlib import Path

import pytest
from assertpy import assert_that
from ci import check_payload_budget as budget
from ci.npm import package_runtime as runtime

from ai_skills_engine.publish.catalog import TARGETS


def _tree(root: Path, names: list[str]) -> None:
    """Create just enough of a standalone runtime to test the copy operation."""
    for name in names:
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(name, encoding="utf-8")


def _files(root: Path) -> set[str]:
    """Collect actual relative files, including accidental extra copies."""
    return {f.relative_to(root).as_posix() for f in root.rglob("*") if f.is_file()}


@pytest.mark.parametrize("library", ["libpython3.14.dylib", "libpython3.14.so.1.0"])
def test_posix_python(tmp_path: Path, library: str) -> None:
    """Keep python3 as a regular file even when uv supplied a symlink."""
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    stdlib = "lib/python3.14"
    keep = [
        f"{stdlib}/{name}"
        for name in (
            "ssl.py",
            "encodings/idna.py",
            "http/client.py",
            "_strptime.py",
            "email/utils.py",
            "urllib/parse.py",
            "lib-dynload/_ssl.cpython-314.so",
        )
    ]
    remove = [
        "bin/python",
        "bin/python3.14",
        "bin/python3-config",
        "bin/pydoc3",
        "bin/idle3",
        "include/python3.14/Python.h",
        "share/man/python.1",
        "lib/pkgconfig/python.pc",
        f"lib/{library}",
        "lib/libpython3.so",
        "lib/libtcl9tk9.0.so",
        "lib/tcl9.0/init.tcl",
        "lib/tk9.0/tk.tcl",
        "lib/itcl4.3.9/pkgIndex.tcl",
        "lib/thread3.0.7/pkgIndex.tcl",
    ]
    remove.extend(
        f"{stdlib}/{name}"
        for name in (
            "idlelib/run.py",
            "tkinter/main.py",
            "turtle.py",
            "turtledemo/demo.py",
            "ensurepip/wheels",
            "venv/main.py",
            "pydoc.py",
            "pydoc_data/topics.py",
            "unittest/main.py",
            "pdb.py",
            "_pyrepl/main.py",
            "sqlite3/dbapi2.py",
            "dbm/gnu.py",
            "curses/panel.py",
            "test/test_ssl.py",
            "ssl.pyc",
            "__pycache__/ssl.pyc",
            "lib-dynload/_sqlite3.so",
            "lib-dynload/_dbm.so",
            "lib-dynload/_curses_panel.so",
            "lib-dynload/_testcapi.so",
            "lib-dynload/xxsubtype.so",
            "lib-dynload/_tkinter.so",
        )
    )
    _tree(source, keep + remove)
    (source / "bin/python3").symlink_to("python3.14")
    runtime._copy_python(source, destination, windows=False)
    assert_that(_files(destination)).is_equal_to({*keep, "bin/python3"})
    executable = destination / "bin/python3"
    assert_that(executable.is_symlink()).is_false()
    assert_that(executable.stat().st_nlink).is_equal_to(1)
    assert_that(executable.read_text()).is_equal_to("bin/python3.14")


def test_windows_python_preserves_runtime_dlls(tmp_path: Path) -> None:
    """python.exe, SSL and ctypes must retain their native dependencies (#728)."""
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    keep = [
        "python.exe",
        "python314.dll",
        "python3.dll",
        "vcruntime140.dll",
        "vcruntime140_1.dll",
        "Lib/ssl.py",
        "Lib/encodings/idna.py",
        "DLLs/_ssl.pyd",
        "DLLs/_hashlib.pyd",
        "DLLs/_socket.pyd",
        "DLLs/_ctypes.pyd",
        "DLLs/libcrypto-3-x64.dll",
        "DLLs/libssl-3-x64.dll",
        "DLLs/libffi-8.dll",
        "DLLs/zlib1.dll",
        "DLLs/other.dll",
        "DLLs/other.pyd",
    ]
    remove = [
        "pythonw.exe",
        "libs/python314.lib",
        "include/Python.h",
        "tcl/tk.tcl",
        "DLLs/tcl90.dll",
        "DLLs/tcl9tk90.dll",
        "DLLs/_tkinter.pyd",
        "DLLs/sqlite3.dll",
        "DLLs/_sqlite3.pyd",
        "DLLs/_testconsole.pyd",
        "DLLs/xxlimited.pyd",
        "Lib/tkinter/__init__.py",
        "Lib/unittest/main.py",
        "Lib/ssl.pyc",
    ]
    _tree(source, keep + remove)
    runtime._copy_python(source, destination, windows=True)
    assert_that(_files(destination)).is_equal_to(set(keep))
    (source / "python314.dll").unlink()
    with pytest.raises(ValueError, match="python314.dll"):
        runtime._copy_python(source, tmp_path / "incomplete", windows=True)


def test_import_probe_fails_on_missing_lazy_dependency(tmp_path: Path) -> None:
    """An engine submodule outside the version path must still be imported."""
    package = tmp_path / "engine/lib/ai_skills_engine"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "install").mkdir()
    (package / "install/__init__.py").touch()
    module = package / "install/lazy.py"
    module.write_text("import fractions\n")
    python = Path(sys.executable)
    assert_that(runtime._trace(python, tmp_path)).contains(
        "fractions", "ssl", "encodings.idna"
    )
    module.write_text("import missing_install_module\n")
    with pytest.raises(subprocess.CalledProcessError):
        runtime._trace(python, tmp_path)


def test_all_targets_have_budgets() -> None:
    """The data file must cover the same platforms as the publisher."""
    limits = json.loads(budget.BUDGETS.read_bytes())
    assert_that(set(limits)).is_equal_to(set(TARGETS))
    for row in limits.values():
        assert_that(row["bytes"]).is_between(1, budget.MAX_BYTES - 1)
        assert_that(row["files"]).is_positive()


@pytest.mark.parametrize(
    ("extra_bytes", "extra_files", "passes"),
    [(1, 1, True), (0, 0, True), (-1, 0, False), (0, -1, False)],
)
def test_budget_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra_bytes: int,
    extra_files: int,
    passes: bool,
) -> None:
    """Use actual compressed bytes and regular files, excluding directories."""
    path = tmp_path / "ai-skills-linux-x64.tgz"
    with tarfile.open(path, "w:gz") as archive:
        directory = tarfile.TarInfo("package")
        directory.type = tarfile.DIRTYPE
        archive.addfile(directory)
        for name in ("package/one", "package/two"):
            archive.addfile(tarfile.TarInfo(name))
    size = path.stat().st_size
    data = {"linux-x64": {"bytes": size + extra_bytes, "files": 2 + extra_files}}
    limits = tmp_path / "limits.json"
    limits.write_text(json.dumps(data))
    monkeypatch.setattr(budget, "BUDGETS", limits)
    monkeypatch.setattr(sys, "argv", ["budget", str(tmp_path)])
    if passes:
        budget.main()
    else:
        with pytest.raises(SystemExit, match="budget exceeded"):
            budget.main()
    report = capsys.readouterr().out.splitlines()[-1].split()
    assert_that(report).is_equal_to(
        [
            "linux-x64",
            str(size),
            str(size + extra_bytes),
            "2",
            str(2 + extra_files),
            "PASS" if passes else "FAIL",
        ]
    )
    assert_that(budget.check(path, native=True)).is_equal_to(passes)


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.REGTYPE])
def test_bad_archive_members_fail_closed(tmp_path: Path, kind: bytes) -> None:
    """Neither links nor generated bytecode belong in npm packages."""
    path = tmp_path / "ai-skills-windows-x64.tgz"
    with tarfile.open(path, "w:gz") as archive:
        item = tarfile.TarInfo(
            "package/main.pyc" if kind == tarfile.REGTYPE else "package/link"
        )
        item.type = kind
        archive.addfile(item)
    with pytest.raises(ValueError, match="unexpected member"):
        budget.check(path, native=True)


def test_incomplete_release_fails_closed(tmp_path: Path) -> None:
    """Missing and unexpected targets must be reported before attestation."""
    with pytest.raises(ValueError, match="linux-x64"):
        budget.check(tmp_path, native=False)
    with pytest.raises(ValueError, match="unknown"):
        budget.check(tmp_path / "ai-skills-unknown.tgz", native=True)
