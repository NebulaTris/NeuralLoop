import json
import subprocess
from types import SimpleNamespace

import pytest

from neuralloop_books import account

from .platforms import posix_only


@pytest.fixture(autouse=True)
def login_through_run(monkeypatch, request):
    """Sign-in's login runs through `subprocess.run` fakes here; the real process handling has a test of its
    own."""
    if request.node.name.startswith("test_stopping_sign_in"):
        return
    monkeypatch.setattr(
        account, "_run_login", lambda cmd, env, timeout: account.subprocess.run(cmd, env=env, timeout=timeout)
    )


def fake_run(responses, calls):
    def run(argv, **kwargs):
        calls.append(argv)
        code, out = responses.pop(0)
        return SimpleNamespace(returncode=code, stdout=out, stderr="")

    return run


def test_status_reports_the_signed_in_google_account(monkeypatch):
    calls = []
    body = json.dumps({"status": "ok", "account": {"email": "pip@example.com"}})
    monkeypatch.setattr(account.subprocess, "run", fake_run([(0, body)], calls))
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    assert account.status() == {"signedIn": True, "email": "pip@example.com"}
    assert calls[0][:6] == ["/venv/bin/python", "-m", "notebooklm", "auth", "check", "--json"]


def test_status_when_signed_out_or_not_installed(monkeypatch):
    monkeypatch.setattr(account.subprocess, "run", fake_run([(1, '{"status": "error"}')], []))
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    assert account.status() == {"signedIn": False, "email": ""}
    monkeypatch.setattr(account, "_cli", lambda: None)
    assert account.status() == {"signedIn": False, "email": ""}


def test_sign_in_uses_chrome_when_installed_and_reports_the_account(monkeypatch):
    calls, lines = [], []
    ok = json.dumps({"status": "ok", "account": {"email": "pip@example.com"}})
    monkeypatch.setattr(account.subprocess, "run", fake_run([(0, ""), (0, ok)], calls))
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    monkeypatch.setattr(account, "_chrome_installed", lambda: True)
    assert account.sign_in(lines.append) == 0
    assert calls[0][:4] == ["/venv/bin/python", "-m", "notebooklm", "login"] and "chrome" in calls[0]
    assert json.loads(lines[-1].removeprefix("Account: ")) == {"signedIn": True, "email": "pip@example.com"}


def test_sign_in_always_shows_googles_sign_in_page(monkeypatch):
    """The login browser keeps its own profile; when Google has expired that profile's session, reusing it
    "signs in" with the stale cookies in a second and closes the window before anyone can type. A person
    who asks to sign in always gets a fresh window (which is also how they switch accounts)."""
    calls = []
    ok = json.dumps({"status": "ok", "account": {"email": "pip@example.com"}})
    monkeypatch.setattr(account.subprocess, "run", fake_run([(0, ""), (0, ok)], calls))
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    monkeypatch.setattr(account, "_chrome_installed", lambda: True)
    account.sign_in(lambda line: None)
    assert "--fresh" in calls[0]


def test_sign_in_that_does_not_finish_says_how_to_retry(monkeypatch, tmp_path):
    lines = []
    monkeypatch.setattr(account.subprocess, "run", fake_run([(1, ""), (1, "{}")], []))
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    monkeypatch.setattr(account, "_chrome_installed", lambda: False)
    monkeypatch.setattr(account, "BROWSERS", tmp_path / "browsers")
    assert account.sign_in(lines.append) == 3
    assert "didn't finish" in lines[-1]


def test_status_survives_a_missing_command(monkeypatch):
    def missing(argv, **kwargs):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(account.subprocess, "run", missing)
    monkeypatch.setattr(account, "_cli", lambda: ["/gone/notebooklm"])
    assert account.status() == {"signedIn": False, "email": ""}


def test_the_library_runs_through_this_python_so_a_moved_app_still_works(monkeypatch):
    import sys

    # As in the app's runtime, which has notebooklm-py (an optional extra: tests don't need it).
    installed = {"notebooklm": object()}
    monkeypatch.setattr(account.importlib.util, "find_spec", lambda name: installed.get(name))
    monkeypatch.setattr(account.shutil, "which", lambda name: "/somewhere/else/notebooklm")
    assert account._cli() == [sys.executable, "-m", "notebooklm"]


def test_without_the_library_the_notebooklm_command_on_path_is_used(monkeypatch):
    monkeypatch.setattr(account.importlib.util, "find_spec", lambda name: None)
    on_path = {"notebooklm": "/opt/bin/notebooklm"}
    monkeypatch.setattr(account.shutil, "which", lambda name: on_path.get(name))
    assert account._cli() == ["/opt/bin/notebooklm"]
    monkeypatch.setattr(account.shutil, "which", lambda name: None)
    assert account._cli() is None


def test_sign_out_clears_the_saved_session(monkeypatch):
    calls = []
    monkeypatch.setattr(account.subprocess, "run", fake_run([(0, "")], calls))
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    assert account.sign_out() == 0
    assert calls[0][-2:] == ["auth", "logout"]


USAGE = {
    "status": "ready",
    "available": True,
    "is_exhausted": False,
    "windows": [
        {
            "kind": "five_hour",
            "used_percent": 40.0,
            "remaining_percent": 60.0,
            "resets_at": "2026-09-29T10:21:40+00:00",
        },
        {
            "kind": "weekly",
            "used_percent": 7.7,
            "remaining_percent": 92.3,
            "resets_at": "2026-10-04T13:21:40+00:00",
        },
    ],
    "actions": [
        {"kind": "audio_overview", "has_sufficient_quota": True, "estimated_cost_percent": 44.1},
        {"kind": "video_overview", "has_sufficient_quota": False, "estimated_cost_percent": 43.7},
    ],
}


def test_usage_summarises_notebooklms_windows_and_what_it_can_still_make(monkeypatch):
    calls = []
    monkeypatch.setattr(account.subprocess, "run", fake_run([(0, json.dumps(USAGE))], calls))
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    usage = account.usage()
    assert calls[0][-2:] == ["usage", "--json"]
    assert usage["fiveHour"] == {"remaining": 60.0, "resetsAt": "2026-09-29T10:21:40+00:00"}
    assert usage["weekly"]["remaining"] == 92.3 and usage["podcast"] is True and usage["video"] is False
    assert usage["available"] is True


def test_usage_when_signed_out_or_unknown(monkeypatch):
    monkeypatch.setattr(account.subprocess, "run", fake_run([(1, "")], []))
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    assert account.usage()["known"] is False


def test_notebooklms_output_is_read_as_utf8_on_every_system(monkeypatch):
    """It prints its JSON with non-ASCII characters as they are; Windows' own encoding (cp1252) garbled or
    refused them, so the allowance always read as unknown there."""
    seen = {}

    def run(argv, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(returncode=0, stdout=json.dumps(USAGE, ensure_ascii=False), stderr="")

    monkeypatch.setattr(account.subprocess, "run", run)
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    assert account.usage()["known"] is True
    assert seen["encoding"] == "utf-8" and seen["errors"] == "replace"
    assert seen["env"]["PYTHONIOENCODING"] == "utf-8" and seen["env"]["PYTHONUTF8"] == "1"


def test_usage_that_fails_says_what_notebooklm_answered(monkeypatch):
    """With --json, NotebookLM writes its error as JSON on stdout, not stderr."""
    answer = json.dumps({"error": True, "code": "AUTH_ERROR", "message": "Session expired — sign in again"})

    def run(argv, **kwargs):
        return SimpleNamespace(returncode=1, stdout=answer, stderr="")

    monkeypatch.setattr(account.subprocess, "run", run)
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    assert account.usage() == {
        "known": False,
        "problem": "Session expired — sign in again (AUTH_ERROR)",
        "needsSignIn": True,
    }


def test_usage_that_fails_says_why(monkeypatch):
    def run(argv, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="Traceback…\nAuthError: session expired\n")

    monkeypatch.setattr(account.subprocess, "run", run)
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    assert account.usage() == {"known": False, "problem": "AuthError: session expired"}


@pytest.mark.parametrize(
    "report",
    [
        [1, 2],
        "ready",
        {"windows": "five_hour"},
        {"windows": [{"kind": "five_hour", "remaining_percent": None}]},
        {"windows": [{"kind": "five_hour", "remaining_percent": "lots"}]},
        {"windows": ["five_hour"]},
        {"windows": [{"kind": "weekly", "remaining_percent": 50}], "actions": "audio_overview"},
        {"windows": [{"kind": "weekly", "remaining_percent": 50}], "actions": ["audio_overview"]},
    ],
)
def test_usage_that_cant_be_read_is_unknown(monkeypatch, report):
    monkeypatch.setattr(account.subprocess, "run", fake_run([(0, json.dumps(report))], []))
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    assert account.usage() == {"known": False}


def test_a_sign_in_browser_that_hangs_is_given_up_on(monkeypatch, tmp_path):
    import subprocess

    lines, seen = [], {}

    def run(argv, **kwargs):
        if "login" in argv:
            seen["timeout"] = kwargs.get("timeout")
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
        return SimpleNamespace(returncode=1, stdout="{}", stderr="")

    monkeypatch.setattr(account.subprocess, "run", run)
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    monkeypatch.setattr(account, "_chrome_installed", lambda: False)
    monkeypatch.setattr(account, "BROWSERS", tmp_path / "browsers")
    assert account.sign_in(lines.append) == 3
    assert seen["timeout"] and seen["timeout"] > account.SIGN_IN_TIMEOUT


def test_sign_in_without_chrome_gets_its_browser_outside_the_signed_app(monkeypatch, tmp_path):
    """The runtime's Playwright folder is inside the signed app (read-only, and writing it breaks the seal);
    a first sign-in on a Mac without Chrome downloads Chromium into the person's own NeuralLoop folder."""
    seen = {}

    def run(cmd, **kwargs):
        if "login" in cmd:
            seen["cmd"], seen["env"] = cmd, kwargs.get("env")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, '{"status": "ok", "account": {"email": "a@b.c"}}', "")

    monkeypatch.setattr(account.subprocess, "run", run)
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    monkeypatch.setattr(account, "_chrome_installed", lambda: False)
    monkeypatch.setattr(account, "BROWSERS", tmp_path / "browsers")
    monkeypatch.setenv(
        "PLAYWRIGHT_BROWSERS_PATH", "/Applications/NeuralLoop.app/Contents/Resources/runtime/browsers"
    )
    assert account.sign_in(lambda _: None) == 0
    assert "chromium" in seen["cmd"]
    assert seen["env"]["PLAYWRIGHT_BROWSERS_PATH"] == str(tmp_path / "browsers")
    assert (tmp_path / "browsers").is_dir()


def test_sign_in_says_it_is_getting_a_browser_only_the_first_time(monkeypatch, tmp_path):
    def run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, '{"status": "ok", "account": {"email": "a@b.c"}}', "")

    monkeypatch.setattr(account.subprocess, "run", run)
    monkeypatch.setattr(account, "_cli", lambda: ["/venv/bin/python", "-m", "notebooklm"])
    monkeypatch.setattr(account, "_chrome_installed", lambda: False)
    monkeypatch.setattr(account, "BROWSERS", tmp_path / "browsers")
    first: list[str] = []
    assert account.sign_in(first.append) == 0
    assert any("150 MB" in line for line in first)

    (tmp_path / "browsers" / "chromium-1187").mkdir()  # where Playwright put Chromium the first time
    later: list[str] = []
    assert account.sign_in(later.append) == 0
    assert not any("150 MB" in line for line in later)


@posix_only
def test_stopping_sign_in_closes_the_login_and_everything_it_opened(tmp_path):
    """The app stops a sign-in with SIGTERM ("Not now"); the login and the browser it started go too, not just
    Python."""
    import os
    import signal
    import sys
    import threading
    import time

    pid_file = tmp_path / "browser.pid"
    login = (
        "import subprocess, sys, time\n"
        "browser = subprocess.Popen(['sleep', '60'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(browser.pid))\n"
        "time.sleep(60)\n"
    )

    def stop_when_the_browser_is_up():
        for _ in range(200):
            if pid_file.exists() and pid_file.read_text():
                break
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=stop_when_the_browser_is_up, daemon=True).start()
    before = signal.getsignal(signal.SIGTERM)
    started = time.monotonic()
    with pytest.raises(SystemExit) as stopped:
        account._run_login([sys.executable, "-c", login], None, 60)
    assert stopped.value.code == 130 and time.monotonic() - started < 20
    browser = int(pid_file.read_text())
    for _ in range(100):  # the browser is gone (killed, then reaped by init)
        try:
            os.kill(browser, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        os.kill(browser, signal.SIGKILL)
        pytest.fail("the browser the login opened kept running")
    assert signal.getsignal(signal.SIGTERM) == before
