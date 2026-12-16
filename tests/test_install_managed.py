"""Interactive prompts and unattended managed installs."""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from assertpy import assert_that
from install_helpers import profile_path

from ai_skills_engine.install import managed
from ai_skills_engine.install.plan import Command, Request

pytest_plugins = ["install_helpers"]


@pytest.mark.parametrize("stdin", [None, Mock(closed=True)], ids=["missing", "closed"])
def test_unavailable_stdin_skips_prompts(
    monkeypatch: pytest.MonkeyPatch, stdin: Mock | None
) -> None:
    """Detached processes can have no standard input at all."""
    monkeypatch.setattr(sys, "stdin", stdin)
    assert_that(managed._interactive()).is_false()


@pytest.mark.parametrize("console", [False, True], ids=["nul", "console"])
def test_windows_prompt_requires_console_mode(
    monkeypatch: pytest.MonkeyPatch, console: bool
) -> None:
    """NUL passes the Windows CRT's isatty check but has no console mode."""
    stdin = Mock(closed=False)
    stdin.isatty.return_value = True
    stdin.fileno.return_value = 0
    msvcrt = Mock()
    msvcrt.get_osfhandle.return_value = 42
    ctypes = Mock()
    ctypes.windll.kernel32.GetConsoleMode.return_value = int(console)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setitem(sys.modules, "msvcrt", msvcrt)
    monkeypatch.setitem(sys.modules, "ctypes", ctypes)
    monkeypatch.setitem(sys.modules, "ctypes.wintypes", ctypes.wintypes)

    assert_that(managed._interactive()).is_equal_to(console)
    assert_that(ctypes.windll.kernel32.GetConsoleMode.call_count).is_equal_to(1)


def test_windows_stdin_without_descriptor(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stream that cannot expose its descriptor must not trigger a prompt."""
    stdin = Mock(closed=False)
    stdin.fileno.side_effect = OSError("no descriptor")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setitem(sys.modules, "msvcrt", Mock())
    assert_that(managed._interactive()).is_false()
    assert_that(stdin.fileno.called).is_true()


def test_selection_eof_detects_cursor_and_keeps_default_bundles(
    consumer: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Losing input at either prompt preserves noninteractive install defaults."""
    monkeypatch.setenv("USERPROFILE", str(consumer))
    (consumer / ".cursor").mkdir()
    monkeypatch.setattr(managed, "_interactive", lambda: True)
    prompt = Mock(side_effect=EOFError)
    monkeypatch.setattr("builtins.input", prompt)
    request = Request(
        command=Command.INSTALL,
        artifacts=consumer,
        profile_path=profile_path(consumer),
        repo_root=consumer,
        scope="user",
    )
    result = managed._selection(
        request=request, ids=["lgtm-hq/git-pr", "fixture/tools"], yes=False
    )
    assert_that(prompt.call_count).is_equal_to(2)
    assert_that(result.agents).is_equal_to(("cursor",))
    assert_that(result.skills).is_equal_to(("lgtm-hq/git-pr",))
