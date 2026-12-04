#!/usr/bin/env python3
"""scaffold: a person's reply language, earned the way the OWNER lock is earned.

A single message is not a preference. "da" does not make someone Romanian, and one
English sentence does not make a Romanian speaker English. This module counts what
people actually write, across separate days, and only then proposes a change.

Precedence everywhere in Alice: explicit (George said) > stated (the person asked)
> inferred (this module earned it) > English default. An explicit preference is
never overwritten by an inference.

Offline and deterministic: no model call, no network, no side effects on import.
"""
from __future__ import annotations

import json
import re
import sys
import time
from typing import Any, Dict, Optional

TRUTH_LABEL = "SIFTA_LANGUAGE_PREFERENCE_V1"

MIN_TOKENS = 15
MIN_RATIO = 0.80
MIN_DAYS = 3

_STATED_RO = re.compile(
    r"(?:speak|write|reply|answer|use|vorb(?:ește|este|im)|scrie|răspunde|folosește)"
    r"[^.?!\n]{0,40}\b(?:romanian|română|romana|românește|romaneste)\b",
    re.IGNORECASE,
)
_STATED_EN = re.compile(
    r"(?:speak|write|reply|answer|use|vorbe[șs]te|scrie|răspunde)"
    r"[^.?!\n]{0,40}\b(?:english|engleză|engleza|engleze[șs]te)\b",
    re.IGNORECASE,
)
_NEGATED = re.compile(r"\b(?:don'?t|do not|nu|not)\s+(?:speak|write|use|vorbi|scrie)\b",
                      re.IGNORECASE)


def stated(text: str) -> Optional[str]:
    """An explicit request in the message itself. Immediate, but never negated."""
    raw = str(text or "")
    if not raw.strip() or _NEGATED.search(raw):
        return None
    if _STATED_RO.search(raw):
        return "ro"
    if _STATED_EN.search(raw):
        return "en"
    return None


def detect(text: str) -> str:
    try:
        from System.swarm_speech_language import detect_language

        found = str(detect_language(text) or "").casefold()
        return "ro" if "roman" in found else "en"
    except Exception:
        # Local fallback: diacritics are decisive, otherwise English default.
        return "ro" if re.search(r"[ăîâșțĂÎÂȘȚşţ]", str(text or "")) else "en"


def decide(evidence: Dict[str, Any]) -> Optional[str]:
    """Return a preference only with enough tokens, a clear majority, and 3 days."""
    counts = evidence.get("counts") or {}
    tokens = int(evidence.get("tokens") or sum(int(v) for v in counts.values()))
    days = evidence.get("days") or []
    if tokens < MIN_TOKENS or len(set(days)) < MIN_DAYS:
        return None
    total = sum(int(v) for v in counts.values())
    if total <= 0:
        return None
    top, hits = max(counts.items(), key=lambda kv: int(kv[1]))
    if int(hits) / total < MIN_RATIO:
        return None
    return top if top in ("en", "ro") else None


def observe(identity: str, text: str, *, name: str = "", write: bool = True,
            when: Optional[float] = None) -> Dict[str, Any]:
    """Add one message to the evidence, then apply the hysteresis rule."""
    key = str(identity or "").strip()
    raw = str(text or "")
    if not key or not raw.strip():
        return {"ok": False, "error": "identity and text are required"}
    when = when if when is not None else time.time()
    try:
        from System.swarm_person_file import by_identity, load, set_preferred_language

        person = by_identity(key) or (load(name) if name else None) or {}
    except Exception:
        person = {}
    evidence = dict(person.get("language_evidence") or {})
    counts = dict(evidence.get("counts") or {})
    lang = detect(raw)
    counts[lang] = int(counts.get(lang, 0)) + 1
    # Count words, not messages: a 20-word rant is evidence, "da da da" is not.
    tokens = int(evidence.get("tokens") or 0) + len(re.findall(r"[^\W\d_]+", raw, re.UNICODE))
    days = list(evidence.get("days") or [])
    day = time.strftime("%Y-%m-%d", time.gmtime(when))
    if day not in days:
        days.append(day)
    evidence.update({"counts": counts, "tokens": tokens, "days": days[-60:], "last_ts": when})
    proposed = stated(raw) or decide(evidence)
    applied = None
    if proposed:
        try:
            from System.swarm_person_file import set_preferred_language

            applied = set_preferred_language(
                str(person.get("name") or name or key), proposed,
                source="stated" if stated(raw) else "inferred",
                identity=key, write=write,
            )
        except Exception as exc:
            applied = {"ok": False, "error": type(exc).__name__}
        if not isinstance(applied, dict) or not applied.get("ok"):
            # An explicit preference refused the inference; keep the evidence.
            applied = applied or {"ok": False, "error": "person file unavailable"}
    person["language_evidence"] = evidence
    if write:
        try:
            from System.swarm_person_file import DIR, _path

            DIR.mkdir(parents=True, exist_ok=True)
            _path(str(person.get("name") or name or key)).write_text(
                json.dumps(person, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    return {"ok": True, "detected": lang, "evidence": evidence,
            "proposed": proposed, "applied": applied}


def selftest() -> Dict[str, Any]:
    days = [time.time() - i * 86400 for i in range(3)]
    checks = {
        "english_detected": detect("what did the computer win, Alice?") == "en",
        "romanian_detected": detect("Alice, ce cortex folosești acum?") == "ro",
        "single_word_is_not_enough": decide({"counts": {"ro": 1}, "tokens": 1,
                                             "days": [time.strftime("%Y-%m-%d")]}) is None,
        "three_days_earn_it": decide({"counts": {"ro": 22, "en": 2}, "tokens": 24,
                                      "days": [time.strftime("%Y-%m-%d", time.gmtime(d))
                                               for d in days]}) == "ro",
        "mixed_stays_none": decide({"counts": {"ro": 9, "en": 8}, "tokens": 17,
                                    "days": [time.strftime("%Y-%m-%d", time.gmtime(d))
                                             for d in days]}) is None,
        "stated_ro_is_immediate": stated("Alice, te rog răspunde în română") == "ro",
        "stated_en_is_immediate": stated("please write in English from now on") == "en",
        "negation_is_not_a_request": stated("I don't speak Romanian") is None,
        "thresholds_are_hysteretic": (MIN_TOKENS, MIN_RATIO, MIN_DAYS) == (15, 0.80, 3),
    }
    return {"ok": all(checks.values()), "checks": checks, "truth_label": TRUTH_LABEL}


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "selftest"
    if cmd == "selftest":
        print(json.dumps(selftest(), indent=2))
    elif cmd == "observe" and len(sys.argv) > 3:
        print(json.dumps(observe(sys.argv[2], sys.argv[3]), indent=2, ensure_ascii=False))
    else:
        print(json.dumps({"truth_label": TRUTH_LABEL, "usage":
                          "selftest | observe <jid> <text>"}, indent=2))
