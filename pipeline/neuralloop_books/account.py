"""Signing in with Google. One real-browser sign-in serves the app (who you are) and NotebookLM (its
session).

NotebookLM has no public API that accepts OAuth tokens, so the session comes from signing in to Google in a
real browser window (Chrome when installed, which Google always accepts), saved by the NotebookLM library.
"""

import contextlib
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable

from . import portable

# Without Chrome, sign-in uses Chromium. The runtime's own Playwright folder is inside the signed app
# (read-only; writing there breaks its seal), so a first sign-in downloads Chromium into the person's
# NeuralLoop folder.
BROWSERS = portable.app_data() / "browsers"
SIGN_IN_TIMEOUT = 600  # seconds for a person to finish signing in


def _cli() -> list[str] | None:
    """The NotebookLM command. Run as a module of this Python, so the app's runtime works wherever it's moved
    (pip's launcher scripts hard-code the path they were installed at)."""
    if importlib.util.find_spec("notebooklm") is not None:
        return [sys.executable, "-m", "notebooklm"]
    found = shutil.which("notebooklm")
    return [found] if found else None


def _run_cli(cli: list[str], arguments: list[str], timeout: float) -> subprocess.CompletedProcess:
    """One NotebookLM command, its output read as UTF-8. It prints JSON with non-ASCII characters as they are,
    which Windows' own encoding (cp1252) garbles or refuses, so the child writes UTF-8 too."""
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    return subprocess.run(
        [*cli, *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        **portable.no_window(),
    )


def _last_line(text: str | None) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return lines[-1][:200] if lines else ""


def _problem(result: subprocess.CompletedProcess) -> str:
    """Why a NotebookLM command failed: with --json it answers on stdout as {"error", "code", "message"};
    otherwise its last line on stderr."""
    try:
        answer = json.loads(result.stdout or "")
    except ValueError:
        answer = None
    if isinstance(answer, dict) and isinstance(answer.get("message"), str) and answer["message"].strip():
        code = answer.get("code")
        message = answer["message"].strip().splitlines()[0][:200]
        return f"{message} ({code})" if isinstance(code, str) and code else message
    return _last_line(result.stderr) or _last_line(result.stdout) or f"exit {result.returncode}"


def _chrome_installed() -> bool:
    return portable.chrome_installed()


def _chromium_downloaded() -> bool:
    """Whether an earlier sign-in already downloaded Chromium (Playwright keeps it in `chromium-<build>`)."""
    try:
        return any(entry.is_dir() and entry.name.startswith("chromium") for entry in BROWSERS.iterdir())
    except OSError:
        return False


def status() -> dict:
    """{"signedIn": bool, "email": str}, from the saved session (quick, no network)."""
    cli = _cli()
    if not cli:
        return {"signedIn": False, "email": ""}
    try:
        result = _run_cli(cli, ["auth", "check", "--json"], timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return {"signedIn": False, "email": ""}
    try:
        report = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        report = {}
    email = (report.get("account") or {}).get("email") or ""
    return {"signedIn": result.returncode == 0 and report.get("status") == "ok", "email": email}


def sign_in(log: Callable[[str], None]) -> int:
    """Open a browser window for Google sign-in; print `Account: {json}` when done. Exit code 0 or 3."""
    cli = _cli()
    if not cli:
        log("Google sign-in needs the NotebookLM library. Reinstall NeuralLoop to add it.")
        return 3
    browser = "chrome" if _chrome_installed() else "chromium"
    env = None
    if browser == "chromium":
        BROWSERS.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(BROWSERS)}
        if not _chromium_downloaded():
            log("  setup: Getting a browser for Google sign-in (the first time only, about 150 MB)…")
    log("  setup: A browser window is opening. Sign in to Google there, then come back.")
    with contextlib.suppress(subprocess.TimeoutExpired):  # the status check below says it didn't finish
        # --fresh: the login's browser keeps its own profile, and when Google has expired that profile's
        # session, reusing it "signs in" with the stale cookies and closes the window in a second, before
        # anyone can type. Someone who asked to sign in always gets Google's sign-in page (and can switch
        # accounts there).
        _run_login(
            [*cli, "login", "--fresh", "--browser", browser, "--browser-timeout", str(SIGN_IN_TIMEOUT)],
            env,
            SIGN_IN_TIMEOUT + 60,  # never wait forever on a browser that hangs
        )

    now = status()
    if not now["signedIn"]:
        log("Sign-in didn't finish. Click Sign in with Google to try again, or continue without it.")
        return 3
    log("Account: " + json.dumps(now))
    return 0


class _Stopped(Exception):
    """The app stopped the sign-in (SIGTERM, when the person chose "Not now")."""


def _run_login(cmd: list[str], env: dict[str, str] | None, timeout: float) -> None:
    """Run the login in its own process group, so stopping it closes the browser window it opened too: on
    SIGTERM (or a login that outlives `timeout`) the whole group ends; a stopped sign-in exits with 130."""
    login = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, **portable.own_group()
    )

    def stop(signum: int, frame: object) -> None:
        raise _Stopped

    try:
        previous = signal.signal(signal.SIGTERM, stop)
    except ValueError:  # not the main thread: nobody can deliver the app's SIGTERM here anyway
        previous = None
    try:
        login.wait(timeout)
    except (_Stopped, subprocess.TimeoutExpired) as error:
        _end_group(login)
        if isinstance(error, _Stopped):
            raise SystemExit(130) from None
        raise
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)


def _end_group(process: subprocess.Popen) -> None:
    """End a process and everything it started (its group): politely, then for good after a few seconds."""
    portable.end_tree(process, wait=5)


def sign_out() -> int:
    """Forget the saved Google session (NotebookLM stops being used until the next sign-in)."""
    cli = _cli()
    if not cli:
        return 0
    result = _run_cli(cli, ["auth", "logout"], timeout=60)
    return 0 if result.returncode == 0 else 3


def usage() -> dict:
    """NotebookLM's live usage: how much of the five-hour and weekly windows is left, when each resets, and
    whether it can make a podcast or video right now. {"known": False} when it can't be read, with `problem`
    (NotebookLM's last word on why) when its command failed."""
    cli = _cli()
    if not cli:
        return {"known": False}
    try:
        result = _run_cli(cli, ["usage", "--json"], timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"known": False, "problem": _last_line(str(error)) or type(error).__name__}
    if result.returncode != 0:
        problem = _problem(result)
        if "AUTH_ERROR" in problem:  # the saved session exists but Google no longer accepts it
            return {"known": False, "problem": problem, "needsSignIn": True}
        return {"known": False, "problem": problem}
    try:
        return _usage_summary(json.loads(result.stdout or "{}"))
    except (KeyError, TypeError, ValueError):  # a report in a shape we don't know: say we don't know
        return {"known": False}


def _usage_summary(report) -> dict:
    """The app's summary of `notebooklm usage --json`; raises on a report it doesn't understand."""
    if not isinstance(report, dict) or not report.get("windows"):
        return {"known": False}
    windows = {w.get("kind"): w for w in _dicts(report["windows"])}
    actions = {a.get("kind"): a for a in _dicts(report.get("actions") or [])}

    def window(kind: str) -> dict:
        w = windows.get(kind, {})
        return {
            "remaining": round(float(w.get("remaining_percent", 0)), 1),
            "resetsAt": w.get("resets_at", ""),
        }

    return {
        "known": True,
        "available": bool(report.get("available")) and not report.get("is_exhausted"),
        "fiveHour": window("five_hour"),
        "weekly": window("weekly"),
        "podcast": bool(actions.get("audio_overview", {}).get("has_sufficient_quota")),
        "video": bool(actions.get("video_overview", {}).get("has_sufficient_quota")),
    }


def _dicts(value) -> list:
    """`value` when it is a list of objects (as the report's windows and actions are); TypeError otherwise."""
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise TypeError("expected a list of objects")
    return value
