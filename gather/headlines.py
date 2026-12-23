#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Headlines for ledger events that lack one (records older than the field, 2026-12; new events
get theirs at gather intake). Rules: gather/HEADLINES.md.

    uv run gather/headlines.py [--section S] [--since YYYY-MM-DD] [--min-significance N] [--limit N]
                               [--jobs 6] [--writer research] [--checker smart] [--audit MODE]

Selects the effective events without a headline that were published on or after --since OR have at least
--min-significance. In batches, the writer mode drafts and the checker mode (another lab's model)
compares each draft with its full claim and keeps, rewrites or drops it. A headline must also pass
ledger.headline_problems (length, no number the event does not state). What passes is
written in place, section by section; what does not is reported and left without one (the site then
cuts the claim), so a re-run retries it. Commits nothing: review `git -C data diff --stat`, run
`ledger.py check`, commit.

--audit MODE instead reads the selected events that HAVE a headline and corrects those that misstate their claim.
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

Reply with JSON lines only, one per event, in order, nothing else: {{"id": "<its id>", "headline": "..."}}

EVENTS
{items}
"""
CHECK = """Check drafted headlines against the full claims they stand for, by these rules.

{rules}

For each event compare the draft with the claim. Does it say anything the claim does not, sound firmer, larger or
more general, lose the scope or qualification that makes it true, or name the wrong actor? Would the reader
understand it at first reading? If it is right and clear, repeat it unchanged: do not polish. Otherwise write a
corrected headline by the rules.

Reply with JSON lines only, one per event, in order, nothing else: {{"id": "<its id>", "headline": "..."}}

EVENTS
{items}
"""


AUDIT = """Audit published headlines against the full claims they stand for (each event's "draft" is the headline).

{rules}

Report ONLY headlines that misstate their claim: a different fact, actor or number; firmer, larger or more general than
the claim; a scope or qualification lost that changes what the reader takes away. Style is not your concern, and a headline
that merely leaves detail out is fine. Expect few.

Reply with JSON lines only, one per misstated headline with a corrected one that follows the rules (nothing at all if there is
none): {{"id": "<its id>", "headline": "..."}}

EVENTS
{items}
"""


def mode_model(name: str) -> str:
    agent = os.environ.get("PI_CODING_AGENT_DIR", os.path.expanduser("~/.pi/agent"))
    for p in (os.path.join(ROOT, ".pi", "modes.json"), os.path.join(agent, "modes.json")):
        if os.path.exists(p) and (m := json.load(open(p, encoding="utf-8")).get("modes", {}).get(name)):
            return f"{m['provider']}/{m['modelId']}"
    sys.exit(f"pi mode {name!r} not found in modes.json")


LINE = re.compile(r'\{\s*"+id"+\s*:\s*"([\w.-]+)"\s*,\s*"+headline"+\s*:\s*("(?:[^"\\\n]|\\.)*")\s*\}')


def parse(reply: str, ids: set[str]) -> dict[str, str]:
    """{event id: headline} of a reply's lines. Tolerates a stray quote around a key (seen from the
    writer), nothing else: a line of another shape, an id not asked for or one given twice is dropped."""
    out: dict[str, str] = {}
    seen: list[str] = []
    for m in LINE.finditer(reply):
        try:
            h = json.loads(m[2])
        except ValueError:
            continue
        seen.append(m[1])
        out[m[1]] = " ".join(h.split()).rstrip(".")
    return {i: h for i, h in out.items() if i in ids and seen.count(i) == 1}


def ask(model: str, prompt: str, ids: set[str], thinking: str = "low") -> dict[str, str]:
    """parse() of a model's reply; {} when it fails or times out (those events are reported as left)."""
    try:
        r = subprocess.run(["pi", "-p", "--no-session", "--no-tools", "--no-mcp", "--no-skills", "--no-context-files",
                            "--model", model, "--thinking", thinking], input=prompt, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        print(f"WARN: {model} timed out", file=sys.stderr)
        return {}
    if r.returncode:
        print(f"WARN: {model} failed (exit {r.returncode}): {r.stderr[-200:]}", file=sys.stderr)
        return {}
    return parse(r.stdout, ids)


def item(e: dict, h: str = "") -> str:
    return json.dumps({"id": e["id"], "kind": e["kind"], "claim": e["claim"]} | ({"draft": h} if h else {}), ensure_ascii=False)


def batch(evs: list[dict], writer: str, checker: str) -> tuple[dict[str, str], list[str], int]:
    """(id -> headline, problems, how many drafts the checker changed)."""
    ids = {e["id"] for e in evs}
    draft = ask(writer, WRITE.format(rules=RULES, items="\n".join(map(item, evs))), ids)
    final = ask(checker, CHECK.format(rules=RULES, items="\n".join(
        item(e, draft[e["id"]]) for e in evs if e["id"] in draft)), set(draft)) if draft else {}
    good, bad = {}, []
    for e in evs:
        h = final.get(e["id"])
        why = ledger.headline_problems(e | {"headline": h}) if h else ["none written"]
        if h and not why:
            good[e["id"]] = h
        else:
            bad.append(f"{e['id']}: {'; '.join(why)}{f' ({h})' if h else ''}")
    return good, bad, sum(draft[i] != h for i, h in final.items())


def audit(evs: list[dict], model: str) -> dict[str, str]:
    """id -> corrected headline, of those existing ones that misstate their claim."""
    new = ask(model, AUDIT.format(rules=RULES, items="\n".join(item(e, e["headline"]) for e in evs)), {e["id"] for e in evs}, "medium")
    return {e["id"]: new[e["id"]] for e in evs if new.get(e["id"], e["headline"]) != e["headline"]
            and not ledger.headline_problems(e | {"headline": new[e["id"]]})}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--section", choices=ledger.SECTIONS)
    ap.add_argument("--since", default="9999-12-31", help="published on or after")
    ap.add_argument("--min-significance", type=int, default=3, choices=(1, 2, 3))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--writer", default="research")
    ap.add_argument("--checker", default="smart")
    ap.add_argument("--audit", metavar="MODE", help="check existing headlines with this pi mode instead")
    a = ap.parse_args()
    writer, checker = mode_model(a.writer), mode_model(a.checker)
    left = 0
    for sec in [a.section] if a.section else ledger.SECTIONS:
        evs = [e for e in ledger.effective_events(ledger.events(sec), dt.date.today()) if ("headline" in e) == bool(a.audit)
               and (e["published"] >= a.since or e["significance"] >= a.min_significance)]
        evs = sorted(evs, key=lambda e: e["published"], reverse=True)[:a.limit]
        if not evs:
            continue
        parts = [evs[i:i + BATCH] for i in range(0, len(evs), BATCH)]
        if a.audit:
            with ThreadPoolExecutor(a.jobs) as ex:
                fixed = {k: v for r in ex.map(lambda b: audit(b, mode_model(a.audit)), parts) for k, v in r.items()}
            old = {e["id"]: e["headline"] for e in evs}
            print(f"{sec}: {ledger.set_headlines(sec, fixed)} of {len(evs)} corrected", flush=True)
            for i, h in fixed.items():
                print(f"  {i}\n    - {old[i]}\n    + {h}", flush=True)
            continue
        with ThreadPoolExecutor(a.jobs) as ex:
            res = list(ex.map(lambda b: batch(b, writer, checker), parts))
        good = {k: v for g, _, _ in res for k, v in g.items()}
        n = ledger.set_headlines(sec, good, replace=False)
        bad = [x for _, b, _ in res for x in b]
        left += len(bad)
        print(f"{sec}: {n} of {len(evs)} written ({sum(c for _, _, c in res)} reworded by the checker), {len(bad)} left", flush=True)
        for x in bad:
            print(f"  left {x}")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
