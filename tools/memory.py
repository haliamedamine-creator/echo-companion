#!/usr/bin/env python3
"""Long-term memory for Echo, stored on the phone's persistent storage.

Files (default ~/ai/companion/memory/, override the folder with COMPANION_MEMORY_DIR):
  facts.json   structured facts [{"id", "text", "created", "source"}]
  facts.md     human-readable mirror of the facts
  turns.jsonl  append-only log of every completed conversation turn

Stdlib only (JSON + a threading lock). Retrieval is a tiny keyword-overlap
scorer — no embeddings, no external services, fast on the S9+ CPU.

CLI:
  python tools/memory.py list
  python tools/memory.py add "my favourite food is pizza"
  python tools/memory.py search "favourite food"
  python tools/memory.py turns [n]
  python tools/memory.py clear
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
import time
from pathlib import Path

COMP_DIR = Path(__file__).resolve().parent.parent
MEM_DIR = Path(os.environ.get("COMPANION_MEMORY_DIR") or (COMP_DIR / "memory"))
FACTS_PATH = MEM_DIR / "facts.json"
FACTS_MD = MEM_DIR / "facts.md"
TURNS_PATH = MEM_DIR / "turns.jsonl"

MAX_FACTS = 300          # oldest facts are dropped beyond this
MAX_TURNS = 5000         # turns.jsonl is trimmed to the newest half beyond this

_LOCK = threading.RLock()

_STOP = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "am", "do", "does", "did",
    "what", "whats", "what's", "who", "whom", "whose", "where", "when", "why", "how", "which",
    "that", "this", "these", "those", "it", "its", "it's", "to", "of", "in", "on", "at", "for",
    "with", "and", "or", "but", "if", "then", "so", "my", "your", "our", "their", "his", "her",
    "me", "you", "him", "them", "us", "i", "we", "he", "she", "they", "from", "by", "as",
    "about", "please", "echo", "remember", "know", "tell", "told", "said", "say", "there",
    "here", "have", "has", "had", "will", "would", "can", "could", "should", "not", "no",
    "yes", "ok", "okay", "just", "very", "really", "some", "any", "all", "also", "too",
    "more", "most", "still", "ever", "again",
}


def _ensure() -> None:
    MEM_DIR.mkdir(parents=True, exist_ok=True)


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _tokens(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", (text or "").lower()) if w not in _STOP and len(w) > 1]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())).strip()


# ----------------------------------------------------------------------------
# Facts
# ----------------------------------------------------------------------------
def load_facts() -> list[dict]:
    with _LOCK:
        try:
            data = json.loads(FACTS_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []


def _write_facts(facts: list[dict]) -> None:
    _ensure()
    tmp = FACTS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(facts, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, FACTS_PATH)
    lines = ["# Echo's long-term memory", "", f"_Updated {_now()} · {len(facts)} facts_", ""]
    for f in facts:
        lines.append(f"- {f.get('text', '')}  _(saved {f.get('created', '')}, {f.get('source', '')})_")
    FACTS_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def add_fact(text: str, source: str = "voice") -> dict:
    text = re.sub(r"\s+", " ", (text or "").strip(" .!?-–—")).strip()
    if not text:
        raise ValueError("empty fact")
    with _LOCK:
        facts = load_facts()
        n = _norm(text)
        for f in facts:
            if _norm(f.get("text", "")) == n:
                return {"added": False, "fact": f, "count": len(facts)}
        nid = max([int(f.get("id", 0)) for f in facts] + [0]) + 1
        fact = {"id": nid, "text": text, "created": _now(), "source": source}
        facts.append(fact)
        if len(facts) > MAX_FACTS:
            facts = facts[-MAX_FACTS:]
        _write_facts(facts)
        return {"added": True, "fact": fact, "count": len(facts)}


def clear_facts() -> int:
    with _LOCK:
        n = len(load_facts())
        _write_facts([])
        return n


def remove_facts(query: str) -> list[dict]:
    """Remove facts matching `query` (all query tokens present, or >= 60% overlap)."""
    qt = set(_tokens(query))
    if not qt:
        return []
    with _LOCK:
        facts = load_facts()
        keep, removed = [], []
        need = max(1, math.ceil(len(qt) * 0.6))
        for f in facts:
            overlap = len(qt & set(_tokens(f.get("text", ""))))
            if overlap >= need:
                removed.append(f)
            else:
                keep.append(f)
        if removed:
            _write_facts(keep)
        return removed


def search_facts(query: str = "", limit: int = 5) -> list[dict]:
    """Facts ranked by keyword overlap with `query` (newest first when no query)."""
    facts = load_facts()
    if not facts:
        return []
    if not (query or "").strip():
        return facts[-limit:][::-1]
    qt = set(_tokens(query))
    if not qt:
        return facts[-limit:][::-1]
    scored = []
    for i, f in enumerate(facts):
        ft = set(_tokens(f.get("text", "")))
        overlap = len(qt & ft)
        if overlap > 0:
            scored.append((overlap, i, f))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [f for _, _, f in scored[:limit]]


def relevant_facts(text: str, limit: int = 4) -> list[str]:
    """Fact strings relevant to `text` for LLM prompt injection (empty if none match)."""
    hits = search_facts(text, limit)
    return [h.get("text", "") for h in hits if h.get("text")]


def fact_to_answer(fact: str) -> str:
    """Rewrite a stored first-person fact as a second-person answer sentence."""
    s = re.sub(r"^(?:that\s+)?", "", (fact or "").strip(), flags=re.I)
    for rx, rep in (
        (r"\bmy\b", "your"), (r"\bmine\b", "yours"), (r"\bmyself\b", "yourself"),
        (r"\bi'?m\b", "you are"), (r"\bi am\b", "you are"), (r"\bi've\b", "you have"), (r"\bi\b", "you"),
        (r"\bme\b", "you"),
    ):
        s = re.sub(rx, rep, s, flags=re.I)
    s = s.strip()
    if not s:
        return ""
    return s[0].upper() + s[1:] + ("" if s.endswith((".", "!", "?")) else ".")


def answer_from_facts(question: str) -> str | None:
    """Directly answer possessive questions ("what's my name?") from stored facts.

    Only fires when the question contains a first-person possessive (my / mine / I / me)
    and every content word of the question appears in one stored fact.
    """
    ql = (question or "").lower()
    if not re.search(r"\b(my|mine|myself|i'?m|i am|i've|i|me)\b", ql):
        return None
    qt = set(_tokens(question))
    if not qt:
        return None
    for f in search_facts(question, 5):
        if qt <= set(_tokens(f.get("text", ""))):
            return fact_to_answer(f.get("text", ""))
    return None


# ----------------------------------------------------------------------------
# Conversation turns (append-only log)
# ----------------------------------------------------------------------------
def append_turn(record: dict) -> None:
    _ensure()
    rec = {"ts": _now()}
    rec.update(record)
    line = json.dumps(rec, ensure_ascii=False)
    with _LOCK:
        with open(TURNS_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        # trim if the log grew too large
        try:
            if TURNS_PATH.stat().st_size > 0:
                lines = TURNS_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
                if len(lines) > MAX_TURNS:
                    keep = lines[-(MAX_TURNS // 2):]
                    tmp = TURNS_PATH.with_suffix(".jsonl.tmp")
                    tmp.write_text("\n".join(keep) + "\n", encoding="utf-8")
                    os.replace(tmp, TURNS_PATH)
        except Exception:
            pass


def _all_turns() -> list[dict]:
    out = []
    try:
        for line in TURNS_PATH.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
                if isinstance(d, dict):
                    out.append(d)
            except Exception:
                continue
    except Exception:
        pass
    return out


def recent_turns(n: int = 5) -> list[dict]:
    with _LOCK:
        return _all_turns()[-n:]


def turns_count() -> int:
    try:
        with _LOCK:
            return sum(1 for ln in TURNS_PATH.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip())
    except Exception:
        return 0


def search_turns(query: str, limit: int = 5) -> list[dict]:
    """Past conversation turns whose input/reply overlaps the query keywords (newest first)."""
    qt = set(_tokens(query))
    if not qt:
        return []
    with _LOCK:
        turns = _all_turns()
    scored = []
    for i, t in enumerate(turns):
        text = f"{t.get('input', '')} {t.get('reply', '')}"
        overlap = len(qt & set(_tokens(text)))
        if overlap > 0:
            scored.append((overlap, i, t))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [t for _, _, t in scored[:limit]]


def stats() -> dict:
    return {
        "dir": str(MEM_DIR),
        "facts_path": str(FACTS_PATH),
        "turns_path": str(TURNS_PATH),
        "facts": len(load_facts()),
        "turns": turns_count(),
    }


def _cli(argv) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 1
    cmd = argv[1]
    if cmd == "list":
        for f in load_facts():
            print(f"#{f.get('id')} [{f.get('created')}] {f.get('text')}")
        print(json.dumps(stats()))
    elif cmd == "add":
        print(json.dumps(add_fact(" ".join(argv[2:]), source="cli"), ensure_ascii=False))
    elif cmd == "search":
        print(json.dumps(search_facts(" ".join(argv[2:]), 10), ensure_ascii=False, indent=1))
    elif cmd == "turns":
        n = int(argv[2]) if len(argv) > 2 else 5
        for t in recent_turns(n):
            print(f"[{t.get('ts')}] ({t.get('intent')}) {t.get('input')} -> {t.get('reply')}")
    elif cmd == "clear":
        print(json.dumps({"removed": clear_facts()}))
    else:
        print(f"unknown command: {cmd}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
