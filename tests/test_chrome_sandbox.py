"""Headless Chrome is sandboxed unless the operator explicitly opts out."""

from __future__ import annotations

import inspect
import select
import subprocess
import sys

import pytest

from parallax import chrome, html_motion, storyboard_package
from parallax.chrome import NO_SANDBOX_ENV, chrome_launch_args


@pytest.fixture(autouse=True)
def _no_opt_out(monkeypatch):
    monkeypatch.delenv(NO_SANDBOX_ENV, raising=False)


def test_default_launch_args_are_sandboxed(capsys):
    args = chrome_launch_args("/usr/bin/chrome", "--headless=new", "--disable-gpu")
    assert args == ["/usr/bin/chrome", "--headless=new", "--disable-gpu"]
    assert "--no-sandbox" not in args
    assert capsys.readouterr().err == ""


def test_default_stays_sandboxed_as_root(monkeypatch):
    monkeypatch.setattr("os.geteuid", lambda: 0, raising=False)
    assert "--no-sandbox" not in chrome_launch_args("/usr/bin/chrome", "--headless")


@pytest.mark.parametrize("value", ["", "0", "false", "no"])
def test_non_truthy_opt_out_values_keep_sandbox(monkeypatch, value):
    monkeypatch.setenv(NO_SANDBOX_ENV, value)
    assert "--no-sandbox" not in chrome_launch_args("/usr/bin/chrome", "--headless")


@pytest.mark.parametrize("value", ["1", "true", "YES"])
def test_explicit_opt_out_adds_no_sandbox_and_warns_every_time(monkeypatch, capsys, value):
    monkeypatch.setenv(NO_SANDBOX_ENV, value)
    for _ in range(2):
        assert "--no-sandbox" in chrome_launch_args("/usr/bin/chrome", "--headless")
    err = capsys.readouterr().err
    assert err.count("WITHOUT its sandbox") == 2
    assert NO_SANDBOX_ENV in err


def test_callers_cannot_sneak_no_sandbox_past_the_helper():
    with pytest.raises(ValueError):
        chrome_launch_args("/usr/bin/chrome", "--no-sandbox")


def test_storyboard_pdf_renderer_uses_helper(monkeypatch, tmp_path, capsys):
    fake = tmp_path / "chrome"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PARALLAX_CHROME", str(fake))
    args = storyboard_package.find_pdf_renderer()
    assert args[0] == str(fake) and "--no-sandbox" not in args

    monkeypatch.setenv(NO_SANDBOX_ENV, "1")
    args = storyboard_package.find_pdf_renderer()
    assert "--no-sandbox" in args
    assert "WITHOUT its sandbox" in capsys.readouterr().err


def test_html_motion_cdp_session_uses_helper(monkeypatch):
    captured: list[list[str]] = []

    class _Stop(Exception):
        pass

    def fake_popen(args, **kwargs):
        captured.append(list(args))
        raise _Stop

    monkeypatch.setattr(html_motion.subprocess, "Popen", fake_popen)
    for env in (None, "1"):
        if env:
            monkeypatch.setenv(NO_SANDBOX_ENV, env)
        with pytest.raises(_Stop):
            html_motion._CDPPipeSession("/usr/bin/chrome", 320, 240).__enter__()
    default, opted_out = captured
    assert "--no-sandbox" not in default and "--remote-debugging-pipe" in default
    assert "--no-sandbox" in opted_out


def test_no_chrome_launch_site_hardcodes_no_sandbox():
    for module in (html_motion, storyboard_package):
        assert '"--no-sandbox"' not in inspect.getsource(module)
    assert "chrome_launch_args" in inspect.getsource(html_motion._CDPPipeSession.__enter__)
    assert "chrome_launch_args" in inspect.getsource(storyboard_package.find_pdf_renderer)
    assert chrome.SANDBOX_HINT and NO_SANDBOX_ENV in chrome.SANDBOX_HINT


# ---------------------------------------------------------------------------
# Lookup
# ---------------------------------------------------------------------------

def _fake_browser(path, body="exit 0"):
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return str(path)


def test_find_chrome_binary_uses_install_paths_that_are_not_on_path(monkeypatch, tmp_path):
    """macOS app bundles are never on PATH; before, motion rendering only searched PATH."""
    app = _fake_browser(tmp_path / "Google Chrome")
    monkeypatch.delenv(chrome.CHROME_ENV, raising=False)
    monkeypatch.setattr(chrome.shutil, "which", lambda _: None)
    monkeypatch.setattr(chrome, "_CHROME_PATHS", (str(tmp_path / "missing"), app))
    assert chrome.find_chrome_binary() == app
    assert html_motion.find_chrome_binary is chrome.find_chrome_binary
    assert storyboard_package.find_pdf_renderer()[0] == app


def test_no_browser_raises_for_motion_and_falls_through_for_pdf(monkeypatch):
    monkeypatch.delenv(chrome.CHROME_ENV, raising=False)
    monkeypatch.setattr(chrome.shutil, "which", lambda _: None)
    monkeypatch.setattr(chrome, "_CHROME_PATHS", ())
    with pytest.raises(chrome.ChromeNotFoundError, match=chrome.CHROME_ENV):
        chrome.find_chrome_binary()
    assert storyboard_package.find_pdf_renderer() is None


def test_parallax_chrome_wins_and_a_wrong_value_is_an_error_everywhere(monkeypatch, tmp_path):
    chosen = _fake_browser(tmp_path / "chosen")
    monkeypatch.setattr(chrome, "_CHROME_PATHS", (_fake_browser(tmp_path / "installed"),))
    monkeypatch.setenv(chrome.CHROME_ENV, chosen)
    assert chrome.find_chrome_binary() == chosen
    monkeypatch.setenv(chrome.CHROME_ENV, str(tmp_path / "nope"))
    for lookup in (chrome.find_chrome_binary, storyboard_package.find_pdf_renderer):
        with pytest.raises(RuntimeError, match="does not point to an executable"):
            lookup()


# ---------------------------------------------------------------------------
# CDP pipe launch
# ---------------------------------------------------------------------------

# Runs in a fresh interpreter so descriptors 3 and 4 are ours to arrange. A stand-in browser copies
# descriptor 3 to descriptor 4, which is exactly the wiring --remote-debugging-pipe needs.
_CDP_ECHO = """
import os, select, sys
from parallax import html_motion
state = sys.argv[2]
if state == "held":
    held = [os.open(os.devnull, os.O_RDONLY), os.open(os.devnull, os.O_RDONLY)]
    assert held == [3, 4], held
if state == "not_inherited":
    held = select.kqueue()
    assert held.fileno() == 3, held.fileno()
with html_motion._CDPPipeSession(sys.argv[1]) as session:
    os.write(session._c2b_w, b"ping")
    sys.stdout.write(os.read(session._b2c_r, 16).decode())
"""


@pytest.mark.parametrize("state", [
    "free",
    "held",
    # A kqueue is open in the parent but does not exist in a forked child. macOS leaves such a descriptor
    # on 3 after any network call, and `Popen(pass_fds=(3, 4))` then failed with Errno 9 before Chrome started.
    pytest.param("not_inherited", marks=pytest.mark.skipif(not hasattr(select, "kqueue"), reason="needs kqueue (macOS/BSD)")),
])
def test_cdp_pipe_reaches_the_browser_whatever_the_parent_has_on_descriptors_3_and_4(tmp_path, state):
    browser = _fake_browser(tmp_path / "chrome", "exec cat <&3 >&4")
    run = subprocess.run([sys.executable, "-c", _CDP_ECHO, browser, state], capture_output=True, text=True, timeout=60)
    assert (run.returncode, run.stdout) == (0, "ping"), run.stderr
