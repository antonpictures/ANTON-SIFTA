#!/usr/bin/env python3
"""
System/mic_gate.py — one body-wide half-duplex gate for the mic.

Why this exists
───────────────
Alice's speakers and her microphone share one room. While she speaks, the
mic hears her voice and feeds it back as if the owner said it (the v1
half-duplex echo-loop bug). The Talk widget already honors the in-process
`_BROCA_SPEAKING` threading.Event, but the ambient perception heartbeat,
the standalone TTS, and the hardware body run in other processes where a
threading.Event cannot reach.

This module is the process-crossing version, built on `flock`:
  * `speaking()` holds an exclusive lock for the whole playback (+ tail).
    The OS releases it if the holder dies, so a crashed TTS can never
    leave the body deaf forever (the failure mode of a plain flag file).
  * `mic_allowed()` / `wait_for_mic()` let capture sites check cheaply.
  * An epoch counter (bumped on every speaking session) lets a capture
    that overlapped speech detect it afterwards and discard itself.
  * `note_spoken()` / `is_self_echo()` are the second line of defense for
    the race window between "gate checked" and "record started": a
    transcript that mostly matches her own recent words is dropped.

State dir: $MIC_GATE_STATE_DIR or <repo>/.sifta_state.
"""
from __future__ import annotations

import fcntl
import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_LOCAL = threading.local()
TAIL_S = 0.3
SPOKEN_KEEP = 20


def _state_dir() -> Path:
    override = os.environ.get("MIC_GATE_STATE_DIR", "").strip()
    return Path(override) if override else _REPO / ".sifta_state"


def _lock_path() -> Path:
    return _state_dir() / "mic_gate.lock"


def _state_path() -> Path:
    return _state_dir() / "mic_gate_state.json"


def _spoken_path() -> Path:
    return _state_dir() / "recent_spoken.json"


def _read_state() -> dict:
    try:
        return json.loads(_state_path().read_text())
    except Exception:
        return {}


def _write_state(state: dict) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    os.replace(tmp, path)


@contextmanager
def speaking(tail_s: float = TAIL_S):
    """Hold the mic gate while audio plays. Reentrant within a thread."""
    token = enter_speaking(tail_s=tail_s)
    try:
        yield
    finally:
        exit_speaking(token)


def enter_speaking(tail_s: float = TAIL_S):
    """Acquire the gate manually (for try/finally sites). Returns a token
    for `exit_speaking`, or None when nested in an already-held gate."""
    if getattr(_LOCAL, "depth", 0) > 0:
        return None
    _state_dir().mkdir(parents=True, exist_ok=True)
    fd = os.open(str(_lock_path()), os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    state = _read_state()
    state["epoch"] = int(state.get("epoch", 0)) + 1
    state["speaking_since"] = time.time()
    _write_state(state)
    _LOCAL.depth = 1
    _LOCAL.tail_s = tail_s
    return fd


def exit_speaking(token) -> None:
    if token is None:
        return
    try:
        tail_s = getattr(_LOCAL, "tail_s", TAIL_S)
        if tail_s > 0:
            time.sleep(tail_s)
        state = _read_state()
        state["last_end"] = time.time()
        _write_state(state)
    finally:
        _LOCAL.depth = 0
        try:
            fcntl.flock(token, fcntl.LOCK_UN)
        except Exception:
            pass
        os.close(token)


def mic_allowed() -> bool:
    """True when nobody is speaking right now (non-blocking probe)."""
    if getattr(_LOCAL, "depth", 0) > 0:
        return False
    _state_dir().mkdir(parents=True, exist_ok=True)
    fd = os.open(str(_lock_path()), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        except OSError:
            return False
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    finally:
        os.close(fd)


def wait_for_mic(timeout_s: float = 10.0, poll_s: float = 0.05) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if mic_allowed():
            return True
        time.sleep(poll_s)
    return mic_allowed()


def speaking_epoch() -> int:
    return int(_read_state().get("epoch", 0))


def capture_was_interrupted(epoch_before: int) -> bool:
    """True if anyone spoke since `epoch_before` was read."""
    return speaking_epoch() != epoch_before


def hold_while(proc, tail_s: float = TAIL_S) -> None:
    """Hold the gate in a daemon thread until a Popen playback finishes."""
    def _wait():
        with speaking(tail_s=tail_s):
            try:
                proc.wait()
            except Exception:
                pass

    threading.Thread(target=_wait, daemon=True).start()


def hold_and_note(proc, text: str) -> None:
    """Gate a fire-and-forget playback (Popen) and remember what was said."""
    note_spoken(text)
    hold_while(proc)


def note_spoken(text: str) -> None:
    """Remember what she just said, for the self-echo filter."""
    text = (text or "").strip()
    if not text:
        return
    try:
        _state_dir().mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(str(_spoken_path()) + ".lock", os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            try:
                recent = json.loads(_spoken_path().read_text())
                if not isinstance(recent, list):
                    recent = []
            except Exception:
                recent = []
            recent.append(text[:2000])
            recent = recent[-SPOKEN_KEEP:]
            tmp = _spoken_path().with_suffix(".tmp")
            tmp.write_text(json.dumps(recent))
            os.replace(tmp, _spoken_path())
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
    except Exception:
        pass


def load_recent_spoken() -> list:
    try:
        data = json.loads(_spoken_path().read_text())
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _tokens(text: str) -> set:
    return {
        w for w in "".join(c if c.isalnum() else " " for c in text.lower()).split()
        if len(w) >= 3
    }


def is_self_echo(transcript: str, recent: list | None = None, threshold: float = 0.6) -> bool:
    """True when a fresh transcript is mostly her own recent speech."""
    t = _tokens(transcript or "")
    if len(t) < 4:
        return False
    for spoken in (load_recent_spoken() if recent is None else recent):
        s = _tokens(str(spoken))
        if s and len(t & s) / len(t) >= threshold:
            return True
    return False
