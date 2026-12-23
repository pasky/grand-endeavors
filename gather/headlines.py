#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Headlines for ledger events that lack one (records older than the field, 2026-12; new events
get theirs at gather intake). Rules: gather/HEADLINES.md.

    uv run gather/headlines.py [--section S] [--since YYYY-MM-DD] [--min-significance N] [--limit N]
                               [--jobs 6] [--writer research] [--checker smart]

Selects the effective events without a headline that were published on or after --since OR have at least
--min-significance. In batches, the writer mode drafts and the checker mode (another lab's model)
compares each draft with its full claim and keeps, rewrites or drops it. A headline must also pass
ledger.headline_problems (length, no number the event does not state). What passes is
written in place, section by section; what does not is reported and left without one (the site then
cuts the claim), so a re-run retries it. Commits nothing: review `git -C data diff --stat`, run
`ledger.py check`, commit.
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "core"))
import ledger  # noqa: E402

BATCH = 25
RULES = open(os.path.join(ROOT, "gather", "HEADLINES.md"), encoding="utf-8").read()
WRITE = """Write the headline of each event below, by these rules.

{rules}

Reply with JSON lines only, one per event, in order, nothing else: {{"n": <n>, "headline": "..."}}

EVENTS
{items}
"""
CHECK = """Check drafted headlines against the full claims they stand for, by these rules.

{rules}

For each event compare the draft with the claim. Does it say anything the claim does not, sound firmer, larger or
more general, lose the scope or qualification that makes it true, or name the wrong actor? Would the reader
understand it at first reading? If it is right and clear, repeat it unchanged: do not polish. Otherwise write a
corrected headline by the rules.

Reply with JSON lines only, one per event, in order, nothing else: {{"n": <n>, "headline": "..."}}

EVENTS
{items}
"""


def mode_model(name: str) -> str:
    agent = os.environ.get("PI_CODING_AGENT_DIR", os.path.expanduser("~/.pi/agent"))
    for p in (os.path.join(ROOT, ".pi", "modes.json"), os.path.join(agent, "modes.json")):
        if os.path.exists(p) and (m := json.load(open(p, encoding="utf-8")).get("modes", {}).get(name)):
            return f"{m['provider']}/{m['modelId']}"
    sys.exit(f"pi mode {name!r} not found in modes.json")


def ask(model: str, prompt: str) -> dict[int, str]:
    """{n: headline} of a model's reply ({} when it fails: those events are reported as left)."""
    r = subprocess.run(["pi", "-p", "--no-session", "--no-tools", "--no-mcp", "--no-skills", "--no-context-files",
                        "--model", model, "--thinking", "low"], input=prompt, capture_output=True, text=True, timeout=900)
    # (a regex, not json per line: the odd reply has a stray quote around a key)
    out = {int(m[1]): " ".join(json.loads(m[2], strict=False).split()).rstrip(".")
           for m in re.finditer(r'"n"\s*:\s*(\d+)\s*,\s*"+headline"+\s*:\s*("(?:[^"\\\n]|\\["\\/bfnrt]|\\u[0-9a-fA-F]{4})*")', r.stdout)}
    if not out:
        print(f"WARN: no usable reply from {model} (exit {r.returncode}): {(r.stderr or r.stdout)[-200:]}", file=sys.stderr)
    return out


def batch(evs: list[dict], writer: str, checker: str) -> tuple[dict[str, str], list[str], int]:
    """(id -> headline, problems, how many drafts the checker changed)."""
    item = lambda n, e, h="": json.dumps({"n": n, "kind": e["kind"], "claim": e["claim"]} | ({"draft": h} if h else {}),
                                         ensure_ascii=False)
    draft = ask(writer, WRITE.format(rules=RULES, items="\n".join(item(n, e) for n, e in enumerate(evs, 1))))
    final = ask(checker, CHECK.format(rules=RULES, items="\n".join(
        item(n, e, draft[n]) for n, e in enumerate(evs, 1) if n in draft))) if draft else {}
    good, bad = {}, []
    for n, e in enumerate(evs, 1):
        h = final.get(n)
        why = ledger.headline_problems(e | {"headline": h}) if h else ["none written"]
        if h and not why:
            good[e["id"]] = h
        else:
            bad.append(f"{e['id']}: {'; '.join(why)}{f' ({h})' if h else ''}")
    return good, bad, sum(n in draft and draft[n] != h for n, h in final.items())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--section", choices=ledger.SECTIONS)
    ap.add_argument("--since", default="9999-12-31", help="published on or after")
    ap.add_argument("--min-significance", type=int, default=3, choices=(1, 2, 3))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--writer", default="research")
    ap.add_argument("--checker", default="smart")
    a = ap.parse_args()
    writer, checker = mode_model(a.writer), mode_model(a.checker)
    left = 0
    for sec in [a.section] if a.section else ledger.SECTIONS:
        evs = [e for e in ledger.effective_events(ledger.events(sec), dt.date.today()) if "headline" not in e
               and (e["published"] >= a.since or e["significance"] >= a.min_significance)]
        evs = sorted(evs, key=lambda e: e["published"], reverse=True)[:a.limit]
        if not evs:
            continue
        with ThreadPoolExecutor(a.jobs) as ex:
            res = list(ex.map(lambda b: batch(b, writer, checker), [evs[i:i + BATCH] for i in range(0, len(evs), BATCH)]))
        good = {k: v for g, _, _ in res for k, v in g.items()}
        n = ledger.set_headlines(sec, good)
        bad = [x for _, b, _ in res for x in b]
        left += len(bad)
        print(f"{sec}: {n} of {len(evs)} written ({sum(c for _, _, c in res)} reworded by the checker), {len(bad)} left", flush=True)
        for x in bad:
            print(f"  left {x}")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
