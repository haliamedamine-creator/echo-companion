#!/usr/bin/env python3
"""Unit tests for tools/memory.py (long-term storage). Uses a temporary folder.

Run from the repo root:  python tests/memory_test.py
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="echo-mem-")
os.environ["COMPANION_MEMORY_DIR"] = TMP

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import memory  # noqa: E402

checks = []


def check(name, cond):
    checks.append((name, bool(cond)))
    if not cond:
        print("FAIL:", name)


def main() -> int:
    r = memory.add_fact("my favourite food is pizza", source="test")
    check("add fact", r["added"] and r["count"] == 1)
    r = memory.add_fact("My favourite food is pizza.", source="test")
    check("dedupe fact", (not r["added"]) and r["count"] == 1)
    memory.add_fact("my name is Amine", source="test")
    memory.add_fact("I live in Vilnius", source="test")
    memory.add_fact("my work is at Google", source="test")
    check("four facts", len(memory.load_facts()) == 4)

    hits = memory.search_facts("favourite food")
    check("search facts", hits and "pizza" in hits[0]["text"])
    rel = memory.relevant_facts("where do I live?")
    check("relevant facts", rel and "Vilnius" in rel[0])

    check("answer name", memory.answer_from_facts("what's my name?") == "Your name is Amine.")
    check("answer food", memory.answer_from_facts("what is my favourite food?") == "Your favourite food is pizza.")
    check("answer work", memory.answer_from_facts("where is my work?") == "Your work is at Google.")
    check("no memory answer for weather", memory.answer_from_facts("what is the weather?") is None)

    check("fact_to_answer", memory.fact_to_answer("my name is Amine") == "Your name is Amine.")
    check("fact_to_answer i like", memory.fact_to_answer("I like green tea") == "You like green tea.")

    removed = memory.remove_facts("favourite food")
    check("remove fact", len(removed) == 1 and "pizza" in removed[0]["text"])
    check("removed gone", len(memory.load_facts()) == 3)

    memory.append_turn({"source": "test", "intent": "chat", "input": "hello there", "reply": "hi", "tools": []})
    memory.append_turn({"source": "test", "intent": "weather", "input": "weather in Vilnius", "reply": "It is cold", "tools": ["weather"]})
    check("turns logged", memory.turns_count() == 2)
    check("recent turns", memory.recent_turns(1)[0]["input"] == "weather in Vilnius")
    st = memory.search_turns("Vilnius weather")
    check("search turns", st and "Vilnius" in st[0]["input"])
    check("files on disk", all(Path(p).exists() for p in (memory.FACTS_PATH, memory.FACTS_MD, memory.TURNS_PATH)))
    md = memory.FACTS_MD.read_text(encoding="utf-8")
    check("facts.md mirror", "Your name is Amine" not in md and "my name is Amine" in md)

    n = memory.clear_facts()
    check("clear facts", n == 3 and memory.load_facts() == [])
    check("turns survive clear", memory.turns_count() == 2)

    passed = sum(1 for _, ok in checks if ok)
    print(f"{passed}/{len(checks)} passed")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    try:
        rc = main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(rc)
