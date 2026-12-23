#!/usr/bin/env python3
# /// script
# dependencies = ["pyyaml"]
# ///
"""Grand Endeavors ledger: the canonical, append-only record of what is known
and when it became known. See DESIGN.md (§2 time semantics, §3 schemas).

COMMANDS
  ledger.py check [section ...]                    validate ledger files (all sections by default)
  ledger.py topics <section>                       valid topic tags (from framework.yaml)
  ledger.py recent <section> [--limit N]           compact event list (for intake dedup prompts)
  ledger.py lint <section> [--events F..] [--obs F..] [--assessments F..] [--final]
                                                   validate staged files as if merged
  ledger.py merge <section> [--events F..] [--obs F..] [--assessments F..]
                                                   validate the whole proposed state, then merge
                                                   admitted records atomically (idempotent on replay;
                                                   rejected ones -> ledger/rejected/)
  ledger.py stale <section> --until D              assessment targets with newer evidence (+ next ids)
  ledger.py drivers <section>                      other sections' series that current ETAs cite
  ledger.py driver-draws [<driver>] [--seed N] [--n K] [--as-of D] [--section S]
                                                   shared ETA driver draws as CSV (data drivers.yaml,
                                                   core/drivers.py); no driver: list driver|used_by|params
  ledger.py anchors <section>                      external forecast anchors (framework.yaml; core/anchoring.py)
  ledger.py precursors <section>                   milestone|precursor series (framework.yaml precursors:)
  ledger.py series <section> <metric> --as-of D [--with-note]
                                                   effective observations obs,value,verification,published[,note]
  ledger.py items <section>                        gather watch list from framework.yaml
  ledger.py state <section> [--get-item T | --record JSON]  per-item gather watermarks
  ledger.py cutoff <period>                        bulletin cutoff date (+ previous period's cutoff)
  ledger.py snapshot <period-dir> <section>        write <period-dir>/snapshot/<section>.json
  ledger.py withdraw-obs <section> <metric> <obs> <value> --reason R --source URL [--date D]
                                                   append a withdrawal record (a wrong value drops out)
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the mechanism repo (code, framework, rubric)
# The data (ledger, registry, period bulletins) is a SEPARATE git repository:
# $GE_DATA, default <mechanism>/data (gitignored here). See DESIGN.md §7.
DATA = os.environ.get("GE_DATA") or os.path.join(ROOT, "data")
SECTIONS = ["robots-software", "robots-hardware", "rockets", "fusion", "health",
            "climate", "exobrain", "knowledge-beyond", "society-cohesion"]
EVENT_KINDS = {"achievement", "announcement", "projection", "setback", "data",
               "analysis", "policy", "retraction"}
RELS = {"update", "retraction", "confirmation", "delay", "followup"}
EV_VERIF = {"verified", "corrected", "legacy"}
# 'withdrawn' = a withdrawal record: its value (for its metric@obs) is wrong and drops out of
# every view once the withdrawal is known (DESIGN.md §3); the rows themselves stay
OBS_VERIF = {"verified", "corrected", "collector", "legacy", "withdrawn"}
STAGED_VERIF = {"verified", "corrected", "collector", "rejected", "unverified"}
BASES = {"source", "rule", "seen"}
# an event's optional `deployment` case (a KPI that counts deployment cases, robots-hardware;
# DESIGN.md §3): working = the source documents the work; ended = it stopped; disputed = a credible
# source contradicts the case (both stop it counting until a later working event)
DEPLOY_STATUS = {"working", "ended", "disputed"}
DEPLOY_REQUIRED = ("maker", "platform", "customer", "job", "status")
DEPLOY_OPTIONAL = ("form", "site", "robots", "autonomy")
OBS_COLUMNS = ["metric", "obs", "value", "unit", "source", "published",
               "published_basis", "retrieved", "collector", "verification", "note"]
ASSESS_STATUS = {"green", "yellow", "red", "achieved", "unknown"}
# gather/RUBRIC.md rubric versions, oldest first; new records use the last one
RUBRICS = ("v1", "v2", "v3", "v4", "v5", "v6", "v7")
# a version that changed only some targets' rules: its rubric_correction is for those (gather/RUBRIC.md)
RUBRIC_SCOPE = {"v7": "challenge:"}
RUBRIC = RUBRICS[-1]
ETA_KEYS = {"p10", "p50", "p90", "method", "calc", "cruxes"}  # rubric v2+: milestone basis.eta
# gather/RUBRIC.md: verdict words bound to each status (same in all versions)
VERDICTS = {"green": ("Ahead", "On track"), "yellow": ("Behind pace", "Progressing"),
            "red": ("Off track", "Stalled", "Regressing", "Distant", "Blocked"), "achieved": ("Achieved",),
            "unknown": ("Unassessed",)}
# gather/RUBRIC.md §7: an open challenge's status is its momentum over the last 12 months
CHALLENGE_VERDICTS = {"green": ("Advancing",), "yellow": ("Inching",), "red": ("Stalled", "Setback"),
                      "unknown": ("Unassessed",)}
BASIS_UNKNOWN = {"rule", "reason", "prev", "change_note"}
BASIS_CHALLENGE = {"rule", "window", "advances", "setbacks", "prospects", "prev", "change_note"}
BASIS_KPI = {"rule", "assessed_quantity", "window", "benchmark", "benchmark_source",
             "transients_discounted", "data_as_of", "prev", "change_note"}
BASIS_MILESTONE = {"rule", "eta", "path", "blockers", "prev", "change_note"}


def kpi_assessment_spec(section: str) -> dict | None:
    """metrics/kpi-assessment.csv row for a section (gather/RUBRIC.md: fixed per KPI)."""
    p = os.path.join(DATA, "metrics", "kpi-assessment.csv")
    if not os.path.exists(p):
        return None
    with open(p, newline="", encoding="utf-8") as f:
        return next((r for r in csv.DictReader(f) if r["section"] == section), None)
EVENT_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-[a-z0-9][a-z0-9-]*$")
DATE_RE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
URL_RE = re.compile(r"^https?://\S+$")


def path(kind: str, section: str) -> str:
    ext = "csv" if kind == "observations" else ("json" if kind == "state" else "jsonl")
    return os.path.join(DATA, "ledger", kind, f"{section}.{ext}")


# gather/assess.sh commits each run's ETA working next to its records as
# <NOTES_DIR>/<section>/<run id>.md; a record names its run in by = "assess:<run id>[:<mode>]"
NOTES_DIR = "ledger/assessments/notes"
AUDITS_DIR = "ledger/audits"  # ETA audit reports, one directory per audit (gather/RUBRIC.md rule 8)
ASSESS_BY_RE = re.compile(r"^assess:(\d{8}T\d{6}Z)(:[\w-]+)?$")


def notes_path(section: str, run_id: str) -> str:
    return os.path.join(DATA, NOTES_DIR, section, f"{run_id}.md")


def review_path(section: str, run_id: str) -> str:
    """assess.sh's review of the run (rounds; each ends with 'MAJOR <target>: <n>' lines and 'MAJOR: <n>'),
    next to its notes."""
    return os.path.join(DATA, NOTES_DIR, section, f"{run_id}.review.md")


def review_major(section: str, run_id: str, target: str | None = None) -> int | None:
    """MAJOR findings the run left (assess.sh writes them after the accepted rounds; an unverified fix
    keeps the previous round's counts): the review file's LAST line "MAJOR: <n>" is the run's total, and the
    "MAJOR <target>: <n>" lines right before it the per-target counts. With a target: its own count;
    the total when the file has no line for it (files predating per-target counts, or a round whose
    per-target lines were inconsistent). None: no review, or no final "MAJOR: <n>" line."""
    p = review_path(section, run_id)
    if not os.path.isfile(p):
        return None
    lines = [ln.strip() for ln in open(p, encoding="utf-8") if ln.strip()]
    m = re.fullmatch(r"MAJOR: (\d+)", lines[-1]) if lines else None
    if not m:
        return None
    per: dict[str, int] = {}
    for ln in reversed(lines[:-1]):
        pm = re.fullmatch(r"MAJOR (\S+): (\d+)", ln)
        if not pm:
            break
        per.setdefault(pm.group(1), int(pm.group(2)))
    return per.get(target, int(m.group(1))) if target else int(m.group(1))


def assess_run(rec: dict) -> str | None:
    """The assess.sh run id of an assessment record (None for backfills/manual records)."""
    m = ASSESS_BY_RE.match(str(rec.get("by") or ""))
    return m.group(1) if m else None


def day(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def date_start(s: str) -> dt.date:
    """First day covered by a YYYY / YYYY-MM / YYYY-MM-DD date."""
    import kpi
    return kpi.obs_range(s)[0]


def date_end(s: str) -> dt.date:
    """Last day covered by a YYYY / YYYY-MM / YYYY-MM-DD date."""
    import kpi
    return kpi.obs_range(s)[1]


def momentum_from(made_at: dt.date) -> dt.date:
    """gather/RUBRIC.md §7: a challenge's window is the 12 months after this day, up to made_at."""
    try:
        return made_at.replace(year=made_at.year - 1)
    except ValueError:  # 29 February
        return made_at.replace(year=made_at.year - 1, day=28)


def in_momentum_window(e: dict, made_at: dt.date) -> bool:
    """An event's date (YYYY / YYYY-MM / YYYY-MM-DD) overlaps the window (momentum_from, made_at]; a
    partial date ends no later than the event's publication (a result published in March 2025 dated
    "2025" does not count until the end of 2026)."""
    import kpi
    start, end = kpi.obs_range(e["date"])
    if _valid_day(e.get("published", "")):
        end = min(end, day(e["published"]))
    return end > momentum_from(made_at) and start <= made_at


def momentum_items(a: dict) -> list[dict]:
    """The advances and setbacks a challenge assessment's basis lists."""
    basis = a.get("basis") if isinstance(a.get("basis"), dict) else {}
    return [x for k in ("advances", "setbacks") for x in basis.get(k) or [] if isinstance(x, dict)]


def momentum_date(x: dict, e: dict) -> dict:
    """What the window is judged on for an advance or setback x of event e (gather/RUBRIC.md §7): the
    event, or (v7) the item's result_date, when its key finding first became public, if the
    assessor dated it apart from the event (a 2026 paper on a run reported in 2024: 2024-11)."""
    return {"date": x["result_date"]} if x.get("result_date") else e


# --- framework (framework.yaml: the endeavor definitions) ---------------------
_FW_CACHE: dict = {}


def framework(root: str | None = None) -> dict:
    """framework.yaml of the mechanism repo (or of `root`), parsed and checked."""
    import yaml
    p = os.path.join(root or ROOT, "framework.yaml")
    key = (p, os.path.getmtime(p))
    if key not in _FW_CACHE:
        with open(p, encoding="utf-8") as f:
            fw = yaml.safe_load(f)
        errs = check_framework(fw)
        if errs:
            raise ValueError(f"{p}: " + "; ".join(errs))
        _FW_CACHE[key] = fw
    return _FW_CACHE[key]


def check_framework(fw: dict) -> list[str]:
    errs = []
    for k in ("title", "tagline", "manifesto", "endeavors"):
        if not fw.get(k):
            errs.append(f"missing {k}")
    secs = [s for s, _ in fw_sections(fw)]
    ids = [s.get("id") for s in secs]
    if len(set(ids)) != len(ids):
        errs.append("duplicate section id")
    for s in secs:
        if not s.get("id") or not s.get("title"):
            errs.append(f"section without id/title: {s}")
        if s.get("milestones_order", "parallel") not in ("sequence", "parallel"):
            errs.append(f"{s.get('id')}: milestones_order must be sequence or parallel")
        for kind in ("milestones", "challenges"):
            slugs = [t.get("slug") for t in s.get(kind) or []]
            if len(set(slugs)) != len(slugs):
                errs.append(f"{s.get('id')}: duplicate {kind} slug")
            for t in s.get(kind) or []:
                if not (t.get("slug") and re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", t["slug"])):
                    errs.append(f"{s.get('id')}: bad slug {t.get('slug')!r}")
                if not t.get("name") or not t.get("description"):
                    errs.append(f"{s.get('id')}: {t.get('slug')}: name and description required")
                if "assumes" in t and not (isinstance(t["assumes"], str) and t["assumes"].strip()):
                    errs.append(f"{s.get('id')}: {t.get('slug')}: assumes must be a non-empty string")
                if "precursors" in t:  # the milestone's precursor series (fw_precursors)
                    pre = t["precursors"]
                    if kind != "milestones":
                        errs.append(f"{s.get('id')}: {t.get('slug')}: precursors are for milestones only")
                    elif not (isinstance(pre, list) and pre and all(isinstance(m, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]*", m)
                                                                    for m in pre) and len(set(pre)) == len(pre)):
                        errs.append(f"{s.get('id')}: {t.get('slug')}: precursors must be a non-empty list of distinct metric ids")
                if "anchors" in t:  # external forecast anchors (core/anchoring.py; gather/RUBRIC.md §4.1 step 4)
                    import anchoring as anchors
                    errs += anchors.check(f"{s.get('id')}: {t.get('slug')}", t["anchors"]) if kind == "milestones" \
                        else [f"{s.get('id')}: {t.get('slug')}: anchors are for milestones only"]
    return errs


def fw_anchors(section: str, fw: dict | None = None) -> dict[str, list[dict]]:
    """{milestone:<slug>: [anchor]} of a section's framework.yaml `anchors:` (core/anchoring.py)."""
    try:
        s, _ = fw_section(section, fw)
    except KeyError:
        return {}
    return {f"milestone:{t['slug']}": t["anchors"] for t in s.get("milestones") or [] if t.get("anchors")}


def fw_precursors(section: str, fw: dict | None = None) -> dict[str, list[str]]:
    """{milestone:<slug>: [metric id]} of a section's framework.yaml `precursors:`: registered series
    of the section that measure the milestone's precursor ladder (the best achievement so far on
    the milestone's own scale). Their new values count as new evidence for the milestone
    (evidence_digest, check_hysteresis), like events tagged with it."""
    try:
        s, _ = fw_section(section, fw)
    except KeyError:
        return {}
    return {f"milestone:{t['slug']}": list(t["precursors"]) for t in s.get("milestones") or [] if t.get("precursors")}


def fw_sections(fw: dict) -> list[tuple[dict, dict | None]]:
    """[(section, its group or None)] in framework order."""
    out = []
    for e in fw.get("endeavors") or []:
        if "sections" in e:
            out += [(s, e) for s in e["sections"]]
        else:
            out.append((e, None))
    return out


def fw_section(section: str, fw: dict | None = None) -> tuple[dict, dict | None]:
    """(section, group) from the framework; KeyError if the section is not defined."""
    for s, g in fw_sections(fw or framework()):
        if s["id"] == section:
            return s, g
    raise KeyError(f"section {section!r} is not in framework.yaml")


def fw_description(item: dict) -> str:
    """A milestone/challenge description incl. its details as '\\n- <text>' lines, and the
    gate its ETA assumes away (gather/RUBRIC.md §4.2) as a last '\\n- *ETA assumes:* ...' line."""
    return (item["description"] + "".join(f"\n- {d}" for d in item.get("details") or [])
            + (f"\n- *ETA assumes:* {item['assumes']}" if item.get("assumes") else ""))


def framework_topics(section: str, fw: dict | None = None) -> dict[str, list[tuple[str, str]]]:
    """{'milestones': [(slug, name)...], 'challenges': [...]} from framework.yaml."""
    s, _ = fw_section(section, fw)
    return {k: [(t["slug"], t["name"]) for t in s.get(k) or []] for k in ("milestones", "challenges")}


def framework_items(section: str, fw: dict | None = None) -> list[tuple[str, str, str]]:
    """Gather watch list: (topic, name, description) for the KPI, every milestone
    and challenge in framework.yaml, plus the open-ended 'beyond' sweep."""
    s, g = fw_section(section, fw)
    intro = re.sub(r"\s+", " ", s.get("intro") or (g or {}).get("intro") or "").strip()[:600]
    items = [("kpi", "KPI", s.get("kpi") or f"The section's key indicators. {intro}")]
    for kind, topic in (("milestones", "milestone"), ("challenges", "challenge")):
        for t in s.get(kind) or []:
            items.append((f"{topic}:{t['slug']}", t["name"], fw_description(t)))
    items.append(("beyond", "Beyond the Framework",
                  "Significant developments for this endeavor that fit no milestone or challenge: "
                  "surprising breakthroughs, setbacks, policy shifts, new players, important data releases."))
    return items


def valid_topics(section: str) -> set[str]:
    t = framework_topics(section)
    return ({"kpi", "beyond"} | {f"milestone:{s}" for s, _ in t["milestones"]}
            | {f"challenge:{s}" for s, _ in t["challenges"]})


# --- loading --------------------------------------------------------------------
def load_jsonl(p: str) -> list[dict]:
    if not os.path.exists(p):
        return []
    out = []
    with open(p, encoding="utf-8") as f:
        for i, ln in enumerate(f, 1):
            if ln.strip():
                try:
                    rec = json.loads(ln)
                except json.JSONDecodeError as e:
                    raise ValueError(f"{os.path.relpath(p, DATA)}:{i}: bad JSON ({e})")
                rec["_line"] = i
                out.append(rec)
    return out


def load_obs(p: str) -> list[dict]:
    if not os.path.exists(p):
        return []
    with open(p, newline="", encoding="utf-8") as f:
        r = csv.DictReader(f)
        if r.fieldnames != OBS_COLUMNS:
            raise ValueError(f"{os.path.relpath(p, DATA)}: header must be exactly {','.join(OBS_COLUMNS)}")
        rows = [dict(row, _line=i) for i, row in enumerate(r, 2)]
    for row in rows:
        if None in row or any(v is None for v in row.values()):
            raise ValueError(f"{os.path.relpath(p, DATA)}:{row['_line']}: wrong number of fields")
    return rows


def events(section: str) -> list[dict]:
    return load_jsonl(path("events", section))


def observations(section: str) -> list[dict]:
    return load_obs(path("observations", section))


def assessments(section: str) -> list[dict]:
    return load_jsonl(path("assessments", section))


def clean(rec: dict) -> dict:
    return {k: v for k, v in rec.items() if not k.startswith("_")}


def rule_published(obs: str, lag_days: str, retrieved: str) -> str:
    """Rule-basis publication date: obs end + registry lag, capped at retrieved."""
    import kpi
    return str(min(kpi.obs_range(obs)[1] + dt.timedelta(days=int(lag_days)), day(retrieved)))


# --- validation -------------------------------------------------------------------
def _valid_day(s) -> bool:
    try:
        return bool(DAY_RE.match(str(s))) and bool(day(str(s)))
    except ValueError:
        return False


def _valid_date(s) -> bool:
    try:
        return bool(DATE_RE.match(str(s))) and bool(date_end(str(s)))
    except ValueError:
        return False


def check_event(e: dict, section: str, topics: set[str], staged: bool = False) -> list[str]:
    at = f"event {e.get('id', '?')}"
    errs = []
    need = ["id", "date", "published", "published_basis", "retrieved", "kind", "topics",
            "claim", "sources", "significance", "verification", "collector"]
    errs += [f"{at}: missing '{k}'" for k in need if k not in e]
    if errs:
        return errs
    extra = set(e) - set(need) - {"metrics", "relates", "supersedes", "withdrawn", "note", "deployment", "headline", "_line"}
    if extra:
        errs.append(f"{at}: unknown field(s) {sorted(extra)}")
    if "deployment" in e:
        errs += check_deployment(at, e["deployment"])
    if "headline" in e:
        errs += [f"{at}: headline {x}" for x in headline_problems(e)]
    if not EVENT_ID_RE.match(str(e["id"])):
        errs.append(f"{at}: id must be YYYY-MM-DD-slug")
    if not _valid_date(e["date"]):
        errs.append(f"{at}: bad date '{e['date']}' (YYYY, YYYY-MM or YYYY-MM-DD, a real date)")
    elif not str(e["id"]).startswith(str(e["date"])):
        errs.append(f"{at}: id must start with the event date")
    elif not _valid_day(str(e["id"])[:10]):
        errs.append(f"{at}: id date prefix is not a real date")
    for k in ("published", "retrieved"):
        if not _valid_day(e[k]):
            errs.append(f"{at}: {k} must be a real YYYY-MM-DD date")
    if e["published_basis"] not in BASES:  # 'rule' = scheduled data release, estimated date
        errs.append(f"{at}: published_basis must be one of {sorted(BASES)}")
    if not errs:
        if day(e["published"]) > day(e["retrieved"]):
            errs.append(f"{at}: published after retrieved")
        if e["published_basis"] == "seen" and e["published"] != e["retrieved"]:
            errs.append(f"{at}: published_basis=seen means published = retrieved (first seen)")
    if e["kind"] not in EVENT_KINDS:
        errs.append(f"{at}: kind '{e['kind']}' not in {sorted(EVENT_KINDS)}")
    if not isinstance(e["topics"], list) or not e["topics"]:
        errs.append(f"{at}: topics must be a non-empty list")
    else:
        errs += [f"{at}: unknown topic '{t}' (valid: ledger.py topics {section})" for t in e["topics"] if t not in topics]
    if len(str(e["claim"]).split()) < 6:
        errs.append(f"{at}: claim too short to be self-contained")
    if not isinstance(e["sources"], list) or not e["sources"]:
        errs.append(f"{at}: needs at least one source")
    else:
        for s in e["sources"]:
            if not isinstance(s, dict) or not URL_RE.match(str(s.get("url", ""))):
                errs.append(f"{at}: source needs a single http(s) url")
    if e["significance"] not in (1, 2, 3):
        errs.append(f"{at}: significance must be 1, 2 or 3")
    v = e["verification"]
    # staged mode also accepts ledger statuses (lint validates staged + existing
    # records together); admission is decided separately in prepare()
    allowed = (STAGED_VERIF | EV_VERIF) if staged else EV_VERIF
    if not isinstance(v, dict) or v.get("status") not in allowed:
        errs.append(f"{at}: verification.status must be one of {sorted(allowed)}")
    elif v["status"] != "legacy" and not (v.get("by") and v.get("at")):
        errs.append(f"{at}: verification needs 'by' and 'at'")
    for r in e.get("relates", []) or []:
        if not isinstance(r, dict) or r.get("rel") not in RELS or not r.get("id"):
            errs.append(f"{at}: relates entries need id + rel in {sorted(RELS)}")
    sup = e.get("supersedes", [])
    if not isinstance(sup, list) or not all(isinstance(x, str) for x in sup):
        errs.append(f"{at}: supersedes must be a list of event ids")
    if "withdrawn" in e and (e["withdrawn"] is not True or e["kind"] != "retraction" or not sup):
        errs.append(f"{at}: a withdrawal tombstone needs withdrawn=true, kind 'retraction' and supersedes")
    for m in e.get("metrics", []) or []:
        if not isinstance(m, dict) or not {"metric", "obs", "value"} <= set(m):
            errs.append(f"{at}: metrics entries need metric, obs, value")
    return errs


HEADLINE_MAX = 100  # characters


def headline_problems(e: dict) -> list[str]:
    """What is wrong with an event's `headline`, the claim in one short line for lists: plain
    text, at most HEADLINE_MAX characters, and no number the event does not state (rounding is fine)."""
    import textcheck
    h = e["headline"]
    if not isinstance(h, str) or h != h.strip() or len(h.splitlines()) != 1 or len(h.split()) < 3:
        return ["must be one line of at least 3 words"]
    out = [f"longer than {HEADLINE_MAX} characters ({len(h)})"] if len(h) > HEADLINE_MAX else []
    if h.endswith("."):
        out.append("ends with a full stop")
    if bad := textcheck.numbers_ok(h, {"claim": e["claim"], "year": str(e["date"])[:4]}, shares=False):
        out.append("states number(s) the event does not: " + ", ".join(bad))
    return out


def set_headlines(section: str, new: dict[str, str], replace: bool = True) -> int:
    """Set events' headlines in place (DESIGN.md §3: wording that does not change a claim is
    bookkeeping). All or nothing: any invalid headline or unknown id raises ValueError. Lines of other events keep
    their bytes. replace: False = leave an event that has one by now (written since the caller looked).
    Returns the number of events changed."""
    p, left, n = path("events", section), dict(new), 0
    with _Lock(section):
        with open(p, encoding="utf-8", newline="") as f:
            lines = f.read().split("\n")   # (not splitlines: a claim may hold U+2028)
        for i, ln in enumerate(lines):
            e = json.loads(ln) if ln.strip() else {}
            if e.get("id") not in left:
                continue
            h = left.pop(e["id"])
            if bad := headline_problems(e | {"headline": h}):
                raise ValueError(f"event {e['id']}: headline {'; '.join(bad)}")
            if e.get("headline") == h or "headline" in e and not replace:
                continue
            out = {}
            for k, v in e.items():   # right after the claim
                if k != "headline":
                    out[k] = v
                if k == "claim":
                    out["headline"] = h
            lines[i] = json.dumps(out, ensure_ascii=False)
            n += 1
        if left:
            raise ValueError(f"unknown event(s) in {section}: {', '.join(sorted(left))}")
        if n:
            tmp = f"{p}.tmp-{os.getpid()}"
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write("\n".join(lines))
            os.replace(tmp, p)
    return n


def check_deployment(at: str, d) -> list[str]:
    """An event's `deployment` case: required non-empty strings maker, platform, customer, job;
    status in DEPLOY_STATUS; optional form, site (strings), robots (a positive integer = the
    disclosed count), autonomy (the source's own words saying the robot works autonomously;
    required for status working)."""
    if not isinstance(d, dict):
        return [f"{at}: deployment must be an object"]
    errs = []
    extra = set(d) - set(DEPLOY_REQUIRED) - set(DEPLOY_OPTIONAL)
    if extra:
        errs.append(f"{at}: deployment has unknown field(s) {sorted(extra)}")
    for k in DEPLOY_REQUIRED:
        if not isinstance(d.get(k), str) or not d[k].strip():
            errs.append(f"{at}: deployment needs a non-empty '{k}'")
    if not isinstance(d.get("status"), str) or d["status"] not in DEPLOY_STATUS:
        errs.append(f"{at}: deployment status must be one of {sorted(DEPLOY_STATUS)}")
    for k in ("form", "site", "autonomy"):
        if k in d and d[k] is not None and (not isinstance(d[k], str) or not d[k].strip()):
            errs.append(f"{at}: deployment '{k}' must be a non-empty string or null")
    if "robots" in d and d["robots"] is not None and (type(d["robots"]) is not int or d["robots"] < 1):
        errs.append(f"{at}: deployment robots must be a positive integer or null")
    if d.get("status") == "working" and not (isinstance(d.get("autonomy"), str) and d["autonomy"].strip()):
        errs.append(f"{at}: a working deployment needs 'autonomy' (the source's words that the robot works autonomously)")
    return errs


def _deploy_key(d: dict) -> tuple[str, str]:
    norm = lambda s: " ".join(str(s).casefold().split())
    return norm(d["maker"]), norm(d["customer"])


def deployment_roster(evs: list[dict], until: str | None = None) -> tuple[list[dict], list[dict]]:
    """The deployment cases of a section's EFFECTIVE events (ledger.effective_events), one per
    (maker, customer) pair (case- and whitespace-insensitive): (cases, timeline). `until`
    (YYYY-MM-DD): only events published by then.
    Events apply in publication order; all of one date apply before the count is compared, and
    within a pair a date's events apply working, then ended, then disputed (a same-day dispute
    wins). A case counts from the publication of its first `working` event while its latest
    status is `working`: an `ended` or `disputed` event stops it counting from that event's
    publication (when it became known), a later `working` event counts it again.
    Later reports propagate without overwriting what the work was: the descriptive fields
    (platform, form, site, job, robots, autonomy) come from the latest `working` event that has
    them; every `ended`/`disputed` event is kept in `updates`.
    case = {maker, customer, platform, form, site, job, robots, autonomy, since, first_event,
    work_event (the latest working one), latest_event, status (its latest event's), counted,
    events: [ids], updates: [{date, status, event, job, site}]}. timeline = [{date, count, added, removed, events}], one entry per
    publication date on which the counted set changed (net)."""
    order = {"working": 0, "ended": 1, "disputed": 2}
    dep = sorted((e for e in evs if isinstance(e.get("deployment"), dict)
                  and (until is None or str(e["published"]) <= until)),
                 key=lambda e: (str(e["published"]), order.get(e["deployment"].get("status"), 3), str(e["id"])))
    cases: dict[tuple[str, str], dict] = {}
    timeline: list[dict] = []
    counted = lambda c: c["since"] is not None and c["status"] == "working"
    label = lambda c: f"{c['maker']} / {c['customer']}"
    i = 0
    while i < len(dep):
        day_ = str(dep[i]["published"])
        before = {k for k, c in cases.items() if counted(c)}
        changed: list[str] = []
        while i < len(dep) and str(dep[i]["published"]) == day_:
            e = dep[i]; i += 1
            d, k = e["deployment"], _deploy_key(e["deployment"])
            c = cases.setdefault(k, {"maker": d["maker"], "customer": d["customer"], "since": None,
                                     "first_event": None, "events": [], "updates": []})
            c["events"].append(e["id"]); c["latest_event"] = e["id"]; c["status"] = d["status"]
            if d["status"] == "working":
                c["work_event"] = e["id"]
                if c["since"] is None:
                    c["since"], c["first_event"] = e["published"], e["id"]
                for f in ("platform", "form", "site", "job", "robots", "autonomy"):
                    if d.get(f) is not None:
                        c[f] = d[f]
            else:
                c["updates"].append({"date": e["published"], "status": d["status"], "event": e["id"],
                                     "job": d.get("job"), "site": d.get("site")})
            changed.append(e["id"])
        after = {k for k, c in cases.items() if counted(c)}
        if before != after:
            key_of = {x["id"]: _deploy_key(x["deployment"]) for x in dep}
            timeline.append({"date": day_, "count": len(after),
                             "added": [label(cases[k]) for k in sorted(after - before)],
                             "removed": [label(cases[k]) for k in sorted(before - after)],
                             "events": [x for x in changed if key_of[x] in after ^ before]})
    out = []
    for c in cases.values():
        c["counted"] = counted(c)
        for f in ("platform", "form", "site", "job", "robots", "autonomy", "work_event"):
            c.setdefault(f, None)
        out.append(c)
    out.sort(key=lambda c: (c["since"] or "9999", c["maker"].casefold(), c["customer"].casefold()))
    return out, timeline


def check_eta(at: str, eta, status: str, made_at: str, rubric: str = RUBRIC) -> list[str]:
    """gather/RUBRIC.md v2+ §4.1/§6: a milestone ETA is a forecast {p10, p50, p90, method, calc,
    cruxes}, and the status agrees with its median. v2/v3: p10, p50 years, p90 a year or null.
    v4: plus p_achieved (P by 2100); each quantile is null exactly when p_achieved is below its
    level, so a milestone that probably fails has no median (and is red)."""
    v4 = rubric not in ("v2", "v3")
    keys = ETA_KEYS | ({"p_achieved"} if v4 else set())
    if not isinstance(eta, dict) or keys - set(eta):
        return [f"{at}: basis.eta must be an object with {sorted(keys)}"
                + (f" (missing {sorted(keys - set(eta))})" if isinstance(eta, dict) else "")]
    year = lambda v: isinstance(v, int) and not isinstance(v, bool) and 1900 <= v <= 2300
    errs = [f"{at}: basis.eta.{k} must be a non-empty string" for k in ("method", "calc", "cruxes")
            if not (isinstance(eta[k], str) and eta[k].strip())]
    if v4:
        p = eta["p_achieved"]
        if not (isinstance(p, (int, float)) and not isinstance(p, bool) and 0 <= p <= 1):
            return errs + [f"{at}: basis.eta.p_achieved must be a probability (0-1)"]
        for k, level in (("p10", 0.1), ("p50", 0.5), ("p90", 0.9)):
            if p < level and eta[k] is not None:
                errs.append(f"{at}: basis.eta.{k} must be null: p_achieved {p} < {level} (gather/RUBRIC.md §4.1 step 5)")
            elif p >= level and not (year(eta[k]) and eta[k] <= 2100):
                errs.append(f"{at}: basis.eta.{k} must be a calendar year <= 2100 (p_achieved {p} >= {level}; "
                            "a quantile past 2100 is null)")
    else:
        errs += [f"{at}: basis.eta.{k} must be a calendar year" for k in ("p10", "p50") if not year(eta[k])]
        if eta["p90"] is not None and not year(eta["p90"]):
            errs.append(f"{at}: basis.eta.p90 must be a calendar year or null (maybe never)")
    if errs:
        return errs
    qs = [eta[k] for k in ("p10", "p50", "p90") if eta[k] is not None]
    if qs != sorted(qs):
        errs.append(f"{at}: basis.eta needs p10 <= p50 <= p90")
    if eta["p50"] is None:
        if status != "red":
            errs.append(f"{at}: without a median (p_achieved < 0.5) the status must be red, not {status}")
    elif _valid_day(made_at):
        y = int(made_at[:4])
        if eta["p50"] < y:
            errs.append(f"{at}: basis.eta.p50 {eta['p50']} is before made_at")
        limit = {"green": 5, "yellow": 10}.get(status)
        if limit is not None and eta["p50"] > y + limit:
            errs.append(f"{at}: status {status} needs basis.eta.p50 <= {y + limit} (made_at + {limit} years; "
                        "gather/RUBRIC.md §4)")
    return errs


def check_momentum(at: str, a: dict, basis: dict, evs: dict[str, dict]) -> list[str]:
    """gather/RUBRIC.md §7: a challenge's basis.window is the 12 months to made_at; its advances and
    setbacks are evidence events dated in it, and the verdict follows from them. Since v7 every
    advance says whether it is corroborated: Inching needs a corroborated one, Stalled none."""
    made = day(a["made_at"])
    v7 = a.get("rubric") in RUBRICS and RUBRICS.index(a["rubric"]) >= RUBRICS.index("v7")
    flags = ("corroborated", "substantive") if v7 else ("substantive",)
    errs = []
    want = {"from": str(momentum_from(made)), "to": a["made_at"]}
    if basis["window"] != want:
        errs.append(f"{at}: basis.window must be {want} (the 12 months to made_at; gather/RUBRIC.md §7)")
    items = {}
    for k in ("advances", "setbacks"):
        xs = basis[k]
        if not isinstance(xs, list) or not all(isinstance(x, dict) and x.get("event") and x.get("what") for x in xs):
            errs.append(f"{at}: basis.{k} must be a list of {{event, what"
                        + ("".join(f", {f}" for f in flags) + "}" if k == "advances" else "}") + " objects (may be empty)")
            return errs
        for f in flags if k == "advances" else ():
            if not all(isinstance(x.get(f), bool) for x in xs):
                errs.append(f"{at}: every basis.advances item needs {f}: true|false")
        if k == "advances" and v7 and any(x.get("substantive") is True and x.get("corroborated") is False for x in xs):
            errs.append(f"{at}: a substantive advance must be corroborated (gather/RUBRIC.md §7)")
        items[k] = xs
        for x in xs:
            eid = x["event"]
            if eid not in (a.get("evidence") or []):
                errs.append(f"{at}: basis.{k} event '{eid}' is not in evidence")
            elif x.get("result_date") is not None and not (
                    _valid_date(x["result_date"]) and eid in evs and _valid_day(evs[eid].get("published", ""))
                    and date_start(str(x["result_date"])) <= day(evs[eid]["published"])):
                errs.append(f"{at}: basis.{k} '{eid}': result_date must be a YYYY[-MM[-DD]] date no later than "
                            "the event's publication")
            elif eid in evs and _valid_date(momentum_date(x, evs[eid]).get("date", "")) \
                    and not in_momentum_window(momentum_date(x, evs[eid]), made):
                errs.append(f"{at}: basis.{k} event '{eid}' (dated {momentum_date(x, evs[eid])['date']}) is outside "
                            f"the window {want['from']}..{want['to']}")
            elif k == "advances" and x.get("substantive") is True and eid in evs \
                    and evs[eid].get("verification", {}).get("status") not in ("verified", "corrected"):
                errs.append(f"{at}: substantive advance '{eid}' is not a verified event (legacy cannot establish it)")
    verdict = str(a["label"]).split(":", 1)[0]
    big = any(x.get("substantive") is True for x in items["advances"])
    real = [x for x in items["advances"] if not v7 or x.get("corroborated") is True]  # v6: any advance counts
    rule = {"green": (big, "needs a substantive advance"),
            "yellow": (real and not big, "needs " + ("corroborated " if v7 else "") + "advances, none of them substantive"),
            "red": ((not real and (v7 or not items["setbacks"])) if verdict == "Stalled" else bool(items["setbacks"]),
                    ("Stalled needs no corroborated advance" if v7 else "Stalled needs no advance and no setback")
                    if verdict == "Stalled" else "Setback needs a setback")}
    ok, why = rule.get(a["status"], (True, ""))
    if not ok:
        errs.append(f"{at}: {a['status']} ({verdict}) {why} in basis (gather/RUBRIC.md §7)")
    return errs


def check_assessment(a: dict, topics: set[str], evs: dict[str, dict]) -> list[str]:
    """made_at = the as-of date of the evidence considered (not wall-clock), so
    every evidence event must be known by then; `by` records the actual run."""
    at = f"assessment {a.get('id')}"
    need = ("id", "target", "status", "label", "made_at", "rationale", "evidence", "by")
    errs = [f"{at}: missing '{k}'" for k in need if k not in a]
    if errs:
        return errs
    extra = set(a) - set(need) - {"evidence_digest", "rubric", "basis", "rubric_correction", "definition_change",
                                  "audit_correction", "_line"}
    if extra:
        errs.append(f"{at}: unknown field(s) {sorted(extra)}")
    if a["status"] not in ASSESS_STATUS:
        errs.append(f"{at}: status must be one of {sorted(ASSESS_STATUS)}")
    if a["status"] == "achieved":
        if not str(a["target"]).startswith("milestone:"):
            errs.append(f"{at}: 'achieved' is for milestones only")
        elif not any(evs.get(e, {}).get("kind") == "achievement"
                     and evs.get(e, {}).get("verification", {}).get("status") in ("verified", "corrected")
                     for e in a.get("evidence") or []):
            errs.append(f"{at}: 'achieved' needs a verified evidence event of kind 'achievement'")
    if "rubric" in a:  # gather/RUBRIC.md rubric (records before v1 have no rubric field)
        if a["rubric"] not in RUBRICS:
            errs.append(f"{at}: unknown rubric '{a['rubric']}'")
        else:
            challenge = str(a["target"]).startswith("challenge:")
            words = (CHALLENGE_VERDICTS if challenge else VERDICTS).get(a["status"], ())
            verdict_part = re.sub(r"^Stale \(data to \d{4}(-\d{2})?\): ", "", str(a["label"]))  # gather/RUBRIC.md stale prefix
            if not any(verdict_part.startswith(w + ":") for w in words):
                errs.append(f"{at}: label must start with a verdict bound to '{a['status']}': "
                            + ", ".join(f"'{w}:'" for w in words))
            if len(str(a["label"])) > 100:
                errs.append(f"{at}: label longer than 100 chars")
            want = BASIS_UNKNOWN if a["status"] == "unknown" else BASIS_KPI if a["target"] == "kpi" \
                else BASIS_CHALLENGE if challenge else BASIS_MILESTONE
            basis = a.get("basis")
            if not isinstance(basis, dict) or want - set(basis):
                errs.append(f"{at}: basis must be an object with {sorted(want)}"
                            + (f" (missing {sorted(want - set(basis))})" if isinstance(basis, dict) else ""))
            if "audit_correction" in a and not (isinstance(a["audit_correction"], str) and re.fullmatch(
                    r"[\w.-]+", a["audit_correction"]) and os.path.isdir(os.path.join(DATA, AUDITS_DIR, a["audit_correction"]))):
                errs.append(f"{at}: audit_correction must name an audit directory {AUDITS_DIR}/<audit id>/ "
                            "(gather/RUBRIC.md rule 8)")
            if a.get("rubric_correction") not in (None, a["rubric"]):
                errs.append(f"{at}: rubric_correction must be the record's rubric '{a['rubric']}'")
            scope = RUBRIC_SCOPE.get(a.get("rubric_correction"))
            if scope and not str(a["target"]).startswith(scope):
                errs.append(f"{at}: rubric {a['rubric_correction']} changed only the rules of {scope}* targets; "
                            f"{a['target']} cannot take its correction")
            if a["rubric"] != "v1" and str(a["target"]).startswith("milestone:") \
                    and a["status"] not in ("unknown", "achieved") and isinstance(basis, dict) and "eta" in basis:
                errs += check_eta(at, basis["eta"], a["status"], a["made_at"], a["rubric"])
            if challenge and a["status"] != "unknown" and isinstance(basis, dict) and not (want - set(basis)) \
                    and _valid_day(a["made_at"]):
                errs += check_momentum(at, a, basis, evs)
            # effective as of made_at, and already in the ledger then (retrieved): evidence found later
            # must not invalidate a judgment made before it was there
            if challenge and a["status"] == "unknown" and _valid_day(a["made_at"]) and any(
                    a["target"] in (e.get("topics") or [])
                    and e.get("verification", {}).get("status") in ("verified", "corrected")
                    and _valid_day(e.get("retrieved", "")) and day(e["retrieved"]) <= day(a["made_at"])
                    for e in effective_events([e for e in evs.values() if _valid_day(e.get("published", ""))],
                                              day(a["made_at"]))):
                errs.append(f"{at}: an open challenge with verified events is judged, not 'unknown' (gather/RUBRIC.md §7)")
    if a["target"] not in topics - {"beyond"}:
        errs.append(f"{at}: unknown target '{a['target']}'")
    if not _valid_day(a["made_at"]):
        return errs + [f"{at}: made_at must be a real YYYY-MM-DD date"]
    if not a["evidence"] and a["status"] != "unknown":
        errs.append(f"{at}: needs evidence (event ids)")
    for eid in a["evidence"]:
        if eid not in evs:
            errs.append(f"{at}: evidence '{eid}' is not an event")
        elif known_at(evs[eid]) > day(a["made_at"]):
            errs.append(f"{at}: evidence '{eid}' was published after made_at (hindsight)")
    return errs


def check_obs_row(r: dict, reg: dict | None, staged: bool = False) -> list[str]:
    import kpi
    at = f"obs {r.get('metric')}@{r.get('obs')} (line {r.get('_line')})"
    errs = []
    if reg is not None and r["metric"] not in reg:
        errs.append(f"{at}: metric not in the registry")
    elif reg is not None and reg[r["metric"]]["unit"] != r["unit"]:
        errs.append(f"{at}: unit '{r['unit']}' != registry '{reg[r['metric']]['unit']}'")
    try:
        kpi.obs_range(r["obs"])
    except ValueError:
        errs.append(f"{at}: malformed obs")
    if not kpi.VALUE_RE.match(r["value"] or ""):
        errs.append(f"{at}: value must be a plain decimal")
    if not URL_RE.match(r["source"] or ""):
        errs.append(f"{at}: source must be one http(s) URL")
    for k in ("published", "retrieved"):
        if not _valid_day(r[k]):
            errs.append(f"{at}: {k} must be a real YYYY-MM-DD date")
    if r["published_basis"] not in BASES:
        errs.append(f"{at}: published_basis must be one of {sorted(BASES)}")
    if not errs:
        if day(r["published"]) > day(r["retrieved"]):
            errs.append(f"{at}: published after retrieved")
        if day(r["published"]) < kpi.obs_range(r["obs"])[0]:
            errs.append(f"{at}: published before the observed period began")
        if r["published_basis"] == "seen" and r["published"] != r["retrieved"]:
            errs.append(f"{at}: published_basis=seen means published = retrieved (first seen)")
        if r["published_basis"] == "rule":
            lag = (reg or {}).get(r["metric"], {}).get("release_lag_days")
            if not lag:
                errs.append(f"{at}: published_basis=rule needs release_lag_days in the registry")
            else:
                want = min(kpi.obs_range(r["obs"])[1] + dt.timedelta(days=int(lag)), day(r["retrieved"]))
                if day(r["published"]) != want:
                    errs.append(f"{at}: rule-basis published must be {want} (obs end + {lag}d, capped at retrieved)")
    allowed = (STAGED_VERIF | OBS_VERIF) if staged else OBS_VERIF
    if r["verification"] not in allowed:
        errs.append(f"{at}: verification must be one of {sorted(allowed)}")
    if r["verification"] == "withdrawn" and not (r["note"] or "").strip():
        errs.append(f"{at}: a withdrawal record needs a note saying why the value is wrong")
    if not r["collector"]:
        errs.append(f"{at}: empty collector (provenance)")
    return errs


def _claim_key(e: dict) -> str:
    return re.sub(r"\W+", " ", str(e.get("claim", "")).lower()).strip()


def validate_state(section: str, evs: list[dict], obs: list[dict], ass: list[dict],
                   staged_statuses: bool = False) -> tuple[list[str], list[str]]:
    """THE validation path for a (proposed) ledger state; used by check, lint and merge."""
    import kpi
    errs, warns = [], []
    topics = valid_topics(section)
    reg, reg_errs = kpi.load_registry(section)
    if obs or any(e.get("metrics") for e in evs):
        errs += reg_errs
    ids: dict[str, dict] = {}
    for e in evs:
        es = check_event(e, section, topics, staged=staged_statuses)
        errs += es
        if e.get("id") in ids:
            errs.append(f"event {e.get('id')}: duplicate id")
        ids[e.get("id")] = e
        if es:
            continue
        for m in e.get("metrics", []) or []:
            if reg is not None and m.get("metric") not in reg:
                errs.append(f"event {e['id']}: linked metric '{m.get('metric')}' not registered")
    superseded_by: dict[str, str] = {}
    parent = {i: i for i in ids}  # union-find over supersedes edges = replacement lineages

    def root(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for e in evs:
        eid = e.get("id")
        for r in e.get("relates", []) or []:
            if isinstance(r, dict) and r.get("id") not in ids:
                errs.append(f"event {eid}: relates to unknown event '{r.get('id')}'")
            elif isinstance(r, dict) and r.get("id") == eid:
                errs.append(f"event {eid}: relates to itself")
        for s in e.get("supersedes", []) or []:
            if s not in ids:
                errs.append(f"event {eid}: supersedes unknown event '{s}'")
            elif s == eid:
                errs.append(f"event {eid}: supersedes itself")
            elif s in superseded_by:
                errs.append(f"event {eid}: '{s}' is already superseded by {superseded_by[s]}")
            else:
                superseded_by[s] = eid
                if eid in parent:
                    parent[root(s)] = root(eid)
    # cycles: following superseded_by from any record must terminate
    for start in superseded_by:
        seen, x = set(), start
        while x in superseded_by:
            if x in seen:
                errs.append(f"event {start}: supersedes cycle")
                break
            seen.add(x)
            x = superseded_by[x]
    seen_claim: dict[str, str] = {}
    for e in sorted(evs, key=lambda e: str(e.get("id"))):  # order-independent
        eid, c = e.get("id"), _claim_key(e)
        other = seen_claim.get(c)
        if other and eid in parent and other in parent and root(other) != root(eid):
            errs.append(f"event {eid}: same claim as {other} (duplicate; to correct or add a source, use supersedes)")
        seen_claim.setdefault(c, eid)
    warns += near_duplicates([e for e in evs if e.get("id") not in superseded_by])
    keys = set()
    for w in obs:  # a withdrawal must withdraw a value that was known by then
        if w.get("verification") == "withdrawn" and _valid_day(w.get("published")) and kpi.VALUE_RE.match(w.get("value") or "") \
                and not any(r is not w and r.get("verification") != "withdrawn" and r.get("metric") == w["metric"]
                            and r.get("obs") == w["obs"] and _same_value(r, w)
                            and _valid_day(r.get("published")) and known_at(r) <= known_at(w) for r in obs):
            errs.append(f"obs {w['metric']}@{w['obs']} (line {w.get('_line')}): withdrawal of value {w['value']}, "
                        "but no such row was known by its date")
    prefix: dict[tuple, list] = {}   # the rows so far per metric@obs, in ledger (append) order
    for r in obs:
        row_errs = check_obs_row(r, reg, staged=staged_statuses)
        errs += row_errs
        k = (r.get("metric"), r.get("obs"), r.get("published"), r.get("value"), r.get("verification"))
        mo = (r.get("metric"), r.get("obs"))
        before = prefix.setdefault(mo, [])
        # a repeat is a duplicate, except a same-day REVERT: a later row re-asserting a value that
        # a different, not higher-ranked effective row had displaced (a derived series going
        # 11 -> 12 -> 11 within one day; the later of equal rank is effective). "Effective" is
        # obs_as_of over the rows so far (withdrawals applied). Withdrawal records are never exempt.
        if k in keys:
            cur = obs_as_of("", rows=before).get(mo) if not row_errs else None
            if r.get("verification") == "withdrawn" or cur is None or _same_value(cur, r) or _rank(r) < _rank(cur):
                errs.append(f"obs {r.get('metric')}@{r.get('obs')}: exact duplicate row (line {r.get('_line')})")
        keys.add(k)
        if not row_errs:
            before.append(r)
    aids = set()
    for a in ass:
        errs += check_assessment(a, topics, ids)
        if a.get("id") in aids:
            errs.append(f"assessment {a.get('id')}: duplicate id")
        aids.add(a.get("id"))
    errs += check_hysteresis(section, ass, ids, obs)
    warns += check_assumed_gates(section, ass)
    warns += check_anchors(section, ass, obs, reg) + check_driver_use(section, ass)
    errs += [f"framework.yaml {t}: precursor {m} is not a registered metric of {section}"
             for t, ms in fw_precursors(section).items() for m in ms if reg is not None and m not in reg]
    e2, w2 = check_citations(ass, ids, superseded_by, section)
    return errs + e2, warns + w2


CITED_ID_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}-[a-z0-9][a-z0-9-]*")  # = EVENT_ID_RE, unanchored (trailing '-' stripped)


def check_citations(ass: list[dict], evs: dict[str, dict], superseded_by: dict[str, str],
                    section: str | None = None) -> tuple[list[str], list[str]]:
    """gather/RUBRIC.md §6 (v5+): an assessment cites only records effective at its made_at, in
    `evidence` and in basis.eta.calc: not one superseded by then (its replacement's claim, often
    narrower, is what holds), and its evidence holds no withdrawal tombstone. Errors for v5+ records; warnings for
    the latest record of a target under an older rubric (fixed by its next re-assessment)."""
    rank = lambda r: RUBRICS.index(r) if r in RUBRICS else -1
    latest: dict[str, dict] = {}
    for a in sorted((a for a in ass if _valid_day(a.get("made_at", ""))), key=lambda a: a["made_at"]):
        latest[a.get("target")] = a
    if section and ass:  # calc may cite other sections' records (driver data, RUBRIC.md §4.1 step 2)
        evs, superseded_by = dict(evs), dict(superseded_by)
        for s in SECTIONS:
            if s == section:
                continue
            for e in load_jsonl(path("events", s)):
                evs.setdefault(e.get("id"), e)
                for old in e.get("supersedes") or []:
                    superseded_by.setdefault(old, e.get("id"))
    errs, warns = [], []
    for a in ass:
        new = rank(a.get("rubric")) >= RUBRICS.index("v5")
        if not (new or latest.get(a.get("target")) is a) or not _valid_day(a.get("made_at", "")):
            continue
        basis = a.get("basis") if isinstance(a.get("basis"), dict) else {}
        eta = basis.get("eta") if isinstance(basis.get("eta"), dict) else {}
        evidence = list(a.get("evidence") or [])
        calc_ids = [m.rstrip("-") for m in CITED_ID_RE.findall(str(eta.get("calc") or ""))]
        for eid in dict.fromkeys(evidence + calc_ids):
            e, rep = evs.get(eid), superseded_by.get(eid)
            # a tombstone may be named in calc (to explain why a claim is not used), never relied on as evidence
            why = ("is a withdrawal tombstone" if e and e.get("withdrawn") and eid in evidence else
                   "was published after made_at (hindsight)" if e and eid not in evidence and _valid_day(
                       e.get("published", "")) and known_at(e) > day(a["made_at"]) else
                   f"is superseded by {rep}" if e and rep in evs and known_at(evs[rep]) <= day(a["made_at"]) else None)
            if why:
                (errs if new else warns).append(f"assessment {a.get('id')}: cites '{eid}', which {why} "
                                                "(cite effective records only; gather/RUBRIC.md §6)")
    return errs, warns


def _latest(ass: list[dict]) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    for a in sorted((a for a in ass if _valid_day(a.get("made_at", ""))), key=lambda a: a["made_at"]):
        latest[a.get("target")] = a
    return latest


def _v6_eta(a: dict) -> dict | None:
    """basis.eta of a rubric v6+ milestone forecast (not achieved/unknown), else None."""
    rank = RUBRICS.index(a["rubric"]) if a.get("rubric") in RUBRICS else -1
    eta = (a.get("basis") or {}).get("eta") if isinstance(a.get("basis"), dict) else None
    if rank < RUBRICS.index("v6") or a.get("status") in ("unknown", "achieved") or not isinstance(eta, dict) \
            or not isinstance(eta.get("p_achieved"), (int, float)) or check_eta("", eta, a.get("status"), a.get("made_at"), a["rubric"]):
        return None
    return eta


def _cites(text: str, ident: str) -> bool:
    return bool(re.search(rf"(?<![\w-]){re.escape(ident)}(?![\w-])", text))


def check_anchors(section: str, ass: list[dict], obs: list[dict], reg: dict | None) -> list[str]:
    """gather/RUBRIC.md §4.1 step 4 (v6+): the LATEST assessment of a milestone with framework.yaml
    `anchors:` explains each anchor that diverges from its forecast beyond the thresholds of
    core/anchoring.py (anchor values known by its made_at), naming the anchor's metric id in
    basis.eta.calc. Warnings: anchors move daily, a gap is explained at the next assessment."""
    import anchoring as anchors
    fw = fw_anchors(section)
    warns = [f"anchor metric {m} of {t} is not registered in metrics/{section}.csv" for t, al in sorted(fw.items())
             for a in al for m in anchors.metrics(a).values() if reg is not None and m not in reg]
    latest = _latest(ass)
    for t, al in sorted(fw.items()):
        a = latest.get(t)
        eta = _v6_eta(a) if a else None
        if eta is None:
            continue
        table = obs_as_of(section, day(a["made_at"]), rows=obs)
        calc = str(eta.get("calc") or "")
        for anc in al:
            ms = anchors.metrics(anc)
            latest = {q: latest_obs(table, m) for q, m in ms.items()}
            # one vintage: the latest collection; a quantile it lacks (beyond a Metaculus question's
            # range) is missing, never an older collection's value
            vintage = max((r["obs"] for r in latest.values() if r), default=None)
            rows = {q: r for q, r in latest.items() if r and r["obs"] == vintage}
            vals = {q: float(r["value"]) for q, r in rows.items()}
            n = next((anchors.forecasters(r.get("note", "")) for r in rows.values()), None)
            why = anchors.gap(anc, vals, eta, a["made_at"]) if vals else None
            if why and not any(_cites(calc, m) for m in ms.values()):
                warns.append(f"assessment {a.get('id')}: {t} diverges from anchor {anc['source']} {anc['id']} "
                             f"({anc['relation']}{f', {n} forecasters' if n is not None else ''}): {why}; "
                             f"basis.eta.calc must explain the gap and name {' / '.join(ms.values())} "
                             "(gather/RUBRIC.md §4.1 step 4)")
    return warns


def check_driver_use(section: str, ass: list[dict]) -> list[str]:
    """gather/RUBRIC.md §4.1 step 2 (v6+): the LATEST assessment of a milestone in a shared driver's
    used_by (drivers.yaml) samples the driver's draws and names the driver id in basis.eta.calc."""
    import drivers
    spec = drivers.load(DATA)
    latest = _latest(ass)
    warns = []
    for did, d in sorted(((spec or {}).get("drivers") or {}).items()):
        for u in (d or {}).get("used_by") or []:
            sec, _, slug = str(u).partition("/")
            a = latest.get(f"milestone:{slug}") if sec == section else None
            eta = _v6_eta(a) if a else None
            if eta is not None and not _cites(str(eta.get("calc") or ""), did):
                warns.append(f"assessment {a.get('id')}: milestone:{slug} uses shared driver {did} (drivers.yaml), "
                             f"but basis.eta.calc does not name it: sample its draws (ledger.py driver-draws {did}) "
                             "and name it (gather/RUBRIC.md §4.1 step 2)")
    return warns


def check_drivers() -> list[str]:
    """Schema and references of the data repo's drivers.yaml (core/drivers.py)."""
    import drivers
    import kpi
    regs: dict[str, dict] = {}

    def series_ok(sec, m):
        if sec not in SECTIONS:
            return False
        if sec not in regs:
            regs[sec] = kpi.load_registry(sec)[0] or {}
        return m in regs[sec]
    evs: dict[str, dict] = {}
    sup: set[str] = set()
    for s in SECTIONS:
        for e in load_jsonl(path("events", s)):
            evs[e.get("id")] = e
            sup.update(e.get("supersedes") or [])

    def milestone_ok(sec, slug):
        return sec in SECTIONS and f"milestone:{slug}" in valid_topics(sec)
    try:
        spec = drivers.load(DATA)
    except Exception as e:  # a YAML syntax error
        return [f"{drivers.DRIVERS_FILE}: {e}"]
    return drivers.check(spec, series_ok, lambda i: i in evs and i not in sup and not evs[i].get("withdrawn"),
                         milestone_ok)


def driver_tripwires(spec: dict | None, when: dt.date | None = None) -> list[str]:
    """drivers.tripwires() over the effective observations (as of `when`; None = everything)."""
    import drivers
    tables: dict[str, dict] = {}

    def values(sec: str, metric: str) -> list[tuple[str, float]]:
        if sec not in tables:
            tables[sec] = obs_as_of(sec, when) if sec in SECTIONS else {}
        return [(o, float(r["value"])) for (m, o), r in tables[sec].items() if m == metric]
    return drivers.tripwires(spec, values)


def check_assumed_gates(section: str, ass: list[dict]) -> list[str]:
    """gather/RUBRIC.md §4.2: the LATEST assessment of a milestone whose framework entry `assumes:`
    a gate away carries basis.eta.assumes and an asterisked ETA in its label. A warning, not an
    error: adding `assumes:` to framework.yaml must not invalidate the ledger until re-assessment."""
    try:
        sec, _ = fw_section(section)
    except KeyError:
        return []
    gated = {f"milestone:{t['slug']}" for t in sec.get("milestones") or [] if t.get("assumes")}
    latest: dict[str, dict] = {}
    for a in sorted((a for a in ass if _valid_day(a.get("made_at", ""))), key=lambda a: a["made_at"]):
        latest[a.get("target")] = a
    warns = []
    for t in sorted(gated & set(latest)):
        a = latest[t]
        if a.get("rubric") in (None, "v1") or a.get("status") in ("unknown", "achieved"):
            continue
        basis = a.get("basis")
        eta = basis.get("eta") if isinstance(basis, dict) else None  # (a malformed basis is check_assessment's error)
        if not (isinstance(eta, dict) and str(eta.get("assumes") or "").strip()) \
                or not re.search(r"(ETA ~\d{4}|P\(by 2100\) \d+%)\*", str(a.get("label"))):
            warns.append(f"assessment {a.get('id')}: {t} has an assumed gate in framework.yaml; its latest assessment "
                         "needs basis.eta.assumes and 'ETA ~YYYY*' (or 'P(by 2100) NN%*') in the label (gather/RUBRIC.md §4.2; re-assess "
                         "with DEFCHANGE)")
    return warns


def check_hysteresis(section: str, ass: list[dict], evs: dict[str, dict], obs: list[dict] | None = None) -> list[str]:
    """gather/RUBRIC.md rules 1 and 4 for rubric records: a status change needs evidence
    published after the previous assessment, or a once-per-target-per-version rubric correction.
    KPI assessments need the section's fixed spec in metrics/kpi-assessment.csv."""
    errs = []
    by_target: dict[str, list[dict]] = {}
    for a in sorted((a for a in ass if _valid_day(a.get("made_at", ""))), key=lambda a: a["made_at"]):  # stable: file order on ties
        by_target.setdefault(a.get("target"), []).append(a)
    rank = lambda r: RUBRICS.index(r) + 1 if r in RUBRICS else 0  # 0 = pre-rubric record
    for target, recs in by_target.items():
        for i, (prev, a) in enumerate(zip(recs, recs[1:])):
            if a.get("rubric") not in RUBRICS:
                continue
            if rank(a["rubric"]) < rank(prev.get("rubric")):
                # made where the newer rubric had not been merged yet (a parallel branch): a judgment like any
                # other, but it corrects nothing. A later correction may re-judge it, as any record made under
                # an older rubric (assess.sh always writes the current version, so this is no loophole)
                if a.get("rubric_correction"):
                    errs.append(f"assessment {a['id']}: a rubric_correction under rubric {a['rubric']}, older than the "
                                f"previous record's {prev.get('rubric')}")
                    continue
            if a.get("definition_change"):
                continue  # gather/RUBRIC.md rule 6: framework definition changed -> fresh judgment
            if a.get("audit_correction"):  # gather/RUBRIC.md rule 8: once per target per audit
                if any(p.get("audit_correction") == a["audit_correction"] for p in recs[:i + 1]):
                    errs.append(f"assessment {a['id']}: audit_correction {a['audit_correction']} was already applied "
                                f"to {target} (once per target per audit; gather/RUBRIC.md rule 8)")
                elif not a.get("rubric_correction"):
                    continue
            if a.get("rubric_correction"):
                # a correction re-judges a record made under an OLDER rubric; never one already under its version
                if rank(prev.get("rubric")) >= rank(a["rubric_correction"]):
                    errs.append(f"assessment {a['id']}: rubric_correction {a['rubric_correction']} of a record already "
                                f"under rubric {prev.get('rubric')} (needs newer evidence instead; gather/RUBRIC.md rule 4)")
                continue
            if "unknown" in (a["status"], prev["status"]):
                continue  # 'unknown' is the absence of a judgment, not a status flip
            newer_obs = False
            if target == "kpi" and obs:  # a KPI moves on observations of its assessed metric
                spec = kpi_assessment_spec(section) or {}
                newer_obs = any(r["metric"] == spec.get("assessed_metric") and tier(r)
                                and day(prev["made_at"]) < known_at(r) <= day(a["made_at"]) for r in obs)
            if target == "kpi":  # gather/RUBRIC.md rule 1: a year on, the window has moved
                newer_obs = newer_obs or kpi_window_moved(prev["made_at"], day(a["made_at"]))
            elif obs and (pre := fw_precursors(section).get(target)):  # a milestone moves on its precursor series
                newer_obs = any(r["metric"] in pre and tier(r)
                                and day(prev["made_at"]) < known_at(r) <= day(a["made_at"]) for r in obs)
            elif str(target).startswith("challenge:"):  # gather/RUBRIC.md §7: an advance or setback aged out
                newer_obs = aged_out(prev, evs, day(a["made_at"]))
            if a["status"] != prev["status"] and not newer_obs and not any(
                    e in evs and known_at(evs[e]) > day(prev["made_at"]) for e in a.get("evidence") or []):
                errs.append(f"assessment {a['id']}: status change {prev['status']}->{a['status']} without evidence "
                            f"published after {prev['made_at']} (gather/RUBRIC.md hysteresis rule 1; a prev under an "
                            f"older rubric may be re-judged with rubric_correction {RUBRIC})")
        if target == "kpi" and any(a.get("rubric") in RUBRICS and a["status"] != "unknown" for a in recs) \
                and not kpi_assessment_spec(section):
            errs.append(f"assessment of {section} kpi under the rubric, but metrics/kpi-assessment.csv has no row for it")
    return errs


def check_notes(section: str, ass: list[dict]) -> list[str]:
    """The ETA working behind each CURRENT milestone ETA (rubric v2+) is committed as
    notes_path(section, run). Warnings: the notes of records predating gather/assess.sh
    committing them were archived by hand, and an older record may stay current for good."""
    latest: dict[str, dict] = {}
    for a in sorted((a for a in ass if _valid_day(a.get("made_at", ""))), key=lambda a: a["made_at"]):
        latest[a.get("target")] = a
    warns = []
    for t, a in sorted(latest.items(), key=lambda kv: str(kv[0])):
        run = assess_run(a)
        major = review_major(section, run, str(t)) if str(t).startswith(("milestone:", "challenge:")) and run else None
        if major:  # whatever the status
            warns.append(f"assessment {a.get('id')}: current {t} has {major} unresolved "
                         f"MAJOR review finding(s) in {os.path.relpath(review_path(section, run), DATA)}")
        if not str(t).startswith("milestone:") or a.get("rubric") not in RUBRICS[1:] \
                or a.get("status") in ("unknown", "achieved"):
            continue
        if not run:
            warns.append(f"assessment {a.get('id')}: current {t} ETA has no assess run in by={a.get('by')!r}, "
                         "so no committed working (notes)")
        elif not os.path.isfile(notes_path(section, run)):
            warns.append(f"assessment {a.get('id')}: current {t} ETA has no committed working: "
                         f"{os.path.relpath(notes_path(section, run), DATA)} is missing")
        elif t in fw_anchors(section) and _v6_eta(a) is not None:
            # gather/RUBRIC.md §4.1 step 4: the forecast is written down before any anchor is read
            text = open(notes_path(section, run), encoding="utf-8").read()
            m = re.search(rf"^## {re.escape(t)}(?![\w-])(.*?)(?=^## milestone:|\Z)", text, re.M | re.S)
            if not (m and re.search(r"pre-anchor p50", m.group(1), re.I)):
                warns.append(f"assessment {a.get('id')}: {t} has anchors, but its notes section states no "
                             "'pre-anchor p50' (written before reading any anchor; gather/RUBRIC.md §4.1 step 4)")
    runs = {assess_run(a) for a in ass}
    d = os.path.join(DATA, NOTES_DIR, section)
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if not (f.endswith(".md") and f.removesuffix(".md").removesuffix(".review").removesuffix(".reader") in runs):
            warns.append(f"{NOTES_DIR}/{section}/{f}: no assessment record of this section is by its run")
    return warns


def check_section(section: str) -> tuple[list[str], list[str]]:
    try:
        errs, warns = validate_state(section, events(section), observations(section), assessments(section))
    except ValueError as e:
        return [str(e)], []
    return errs + check_kpi_spec(section, dt.date.today()), warns + check_notes(section, assessments(section))


def check_kpi_spec(section: str, today: dt.date) -> list[str]:
    """The KPI's assessed metric (metrics/kpi-assessment.csv) must be a registered metric that
    is required today: else the dashboard does not headline it, bulletins skip it and its
    new values do not make the KPI stale (required_from = a period's END, e.g. 26H2 = Dec 31)."""
    import kpi
    spec = kpi_assessment_spec(section)
    if not spec:
        return []
    m = spec["assessed_metric"]
    row = (kpi.load_registry(section)[0] or {}).get(m)
    if row is None:
        return [f"metrics/kpi-assessment.csv: assessed metric '{m}' is not in metrics/{section}.csv"]
    if not kpi.required_active(row, today):
        return [f"metrics/kpi-assessment.csv: assessed metric '{m}' is not required as of {today} "
                f"(required_from '{row['required_from']}', retired_after '{row['retired_after']}'; "
                f"a period counts from its END: use one that has ended, e.g. last week "
                f"{today - dt.timedelta(days=7):%G-W%V}, to require it now)"]
    return []


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9.]+", text.lower()) if len(w) > 2}


def _figures(claim: str) -> set[float]:
    """A claim's figures for dedup: magnitudes ("10-20%" = "10–20%"), bare years dropped."""
    import kpi
    return {abs(n) for n in kpi.quantities(claim)}


def _urls(e: dict) -> set[str]:
    return {str(s.get("url", "")).rstrip("/") for s in e.get("sources") or [] if isinstance(s, dict)}


def near_duplicates(evs: list[dict], threshold: float = 0.6, days: int = 7) -> list[str]:
    """Warn on likely duplicate events dated within `days` of each other, unless
    linked via relates/supersedes or stating different figures. Claim word
    overlap (Jaccard) must reach `threshold`, or less for a reworded claim with
    a second signal: 0.45 with a shared source URL, 0.3 with the same
    (non-empty) figures."""
    out = []
    items = sorted(((date_end(str(e["date"])), e) for e in evs if _valid_date(e.get("date", ""))),
                   key=lambda t: t[0])
    words = {e["id"]: _words(str(e.get("claim", ""))) for _, e in items}
    figs = {e["id"]: _figures(str(e.get("claim", ""))) for _, e in items}
    for i, (d1, a) in enumerate(items):
        for d2, b in items[i + 1:]:
            if (d2 - d1).days > days:
                break
            wa, wb = words[a["id"]], words[b["id"]]
            linked = {r.get("id") for r in (a.get("relates") or []) + (b.get("relates") or [])} \
                | set(a.get("supersedes") or []) | set(b.get("supersedes") or [])
            na, nb = figs[a["id"]], figs[b["id"]]
            if (na and nb and na != nb) or not (wa and wb) or linked & {a["id"], b["id"]}:
                continue  # parallel claims with different figures (e.g. solar vs wind LCOE)
            j = len(wa & wb) / len(wa | wb)
            if j >= threshold or (j >= 0.45 and _urls(a) & _urls(b)) or (j >= 0.3 and na and na == nb):
                out.append(f"events {a['id']} / {b['id']}: near-identical claims — duplicate? "
                           "(withdraw or supersede one, or link them with relates)")
    return out


# --- cutoffs --------------------------------------------------------------------------
def period_kind(period: str) -> str:
    for kind, rx in (("year", r"\d{4}"), ("half", r"\d{2}H[12]"), ("quarter", r"\d{4}-Q[1-4]"),
                     ("month", r"\d{4}-\d{2}"), ("week", r"\d{4}-W\d{2}")):
        if re.fullmatch(rx, period):
            return kind
    raise ValueError(f"unrecognized period '{period}'")


def period_start(period: str) -> dt.date:
    import kpi
    k = period_kind(period)
    end = kpi.period_as_of(period)
    if k == "year":
        return dt.date(end.year, 1, 1)
    if k == "half":
        return dt.date(end.year, end.month - 5, 1)
    if k == "quarter":
        return dt.date(end.year, end.month - 2, 1)
    if k == "month":
        return dt.date(end.year, end.month, 1)
    return end - dt.timedelta(days=6)


LAG = {"week": 2, "month": 7, "quarter": 14, "half": 14, "year": 14}


def cutoff(period: str) -> dt.date:
    import kpi
    return kpi.period_as_of(period) + dt.timedelta(days=LAG[period_kind(period)])


def prev_cutoff(period: str) -> dt.date:
    """Cutoff of the previous period of the same kind (its end is our start - 1 day)."""
    k = period_kind(period)
    prev_end = period_start(period) - dt.timedelta(days=1)
    return prev_end + dt.timedelta(days=LAG[k])



# --- as-of queries ----------------------------------------------------------------------
def known_at(rec: dict) -> dt.date:
    return day(rec["published"]) if "published" in rec else day(rec["made_at"])


def tier(r: dict) -> int:
    """Observation precedence: any non-legacy row outranks a legacy (report-
    extracted) one, whatever their publication dates (legacy migration dates are
    not source revisions)."""
    return 0 if r.get("verification") == "legacy" else 1


def _rank(r: dict) -> tuple:
    return (tier(r), known_at(r), r["retrieved"])


def _same_value(a: dict, b: dict) -> bool:
    try:
        return float(a["value"]) == float(b["value"])
    except (ValueError, TypeError):
        return False


def withdrawn(row: dict, withdrawals: list[dict]) -> bool:
    """Is this value of its metric@obs withdrawn by one of `withdrawals`? (Whatever
    the row's own date: a re-fetch of a withdrawn value stays withdrawn.)"""
    return any(w["metric"] == row["metric"] and w["obs"] == row["obs"] and _same_value(w, row)
               for w in withdrawals)


def obs_withdrawals(rows: list[dict]) -> dict[tuple[str, str], dict]:
    """{(metric, obs): latest withdrawal row}. Collectors treat it like an effective
    row when none is left, so a replacement value is dated first seen (a revision),
    not backdated by its rule/source date into views from before the withdrawal."""
    out: dict[tuple[str, str], dict] = {}
    for r in rows:
        if r["verification"] == "withdrawn":
            k = (r["metric"], r["obs"])
            if k not in out or known_at(r) >= known_at(out[k]):
                out[k] = r
    return out


def obs_as_of(section: str, when: dt.date | None = None, rows: list[dict] | None = None) -> dict[tuple[str, str], dict]:
    """{(metric, obs): effective row} as of `when` (None = everything): among rows
    known by then, the highest-ranked (non-legacy first, then latest known),
    skipping values withdrawn by a withdrawal record known by then. A metric@obs
    whose every known value is withdrawn has no effective row."""
    out: dict[tuple[str, str], dict] = {}
    known = [r for r in (observations(section) if rows is None else rows) if when is None or known_at(r) <= when]
    wds = [r for r in known if r["verification"] == "withdrawn"]
    for r in known:
        if r["verification"] != "withdrawn" and not (wds and withdrawn(r, wds)):
            k = (r["metric"], r["obs"])
            if k not in out or _rank(r) >= _rank(out[k]):
                out[k] = r
    return out


def latest_obs(table: dict, metric: str, when: dt.date | None = None) -> dict | None:
    import kpi
    rows = [r for (m, _), r in table.items() if m == metric
            and (when is None or kpi.obs_range(r["obs"])[1] <= when)]
    return max(rows, key=lambda r: (kpi.obs_range(r["obs"])[1], kpi.obs_range(r["obs"])[0])) if rows else None


def effective_events(evs: list[dict], when: dt.date | None = None) -> list[dict]:
    """Events known by `when`, minus those superseded by a record also known by then,
    minus withdrawal tombstones (withdrawn=true: the superseded record is simply gone)."""
    known = [e for e in evs if when is None or known_at(e) <= when]
    gone = {s for e in known for s in (e.get("supersedes") or [])}
    return [e for e in known if e["id"] not in gone and not e.get("withdrawn")]


def assessment_as_of(section: str, when: dt.date) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for a in assessments(section):
        if day(a["made_at"]) <= when:
            if a["target"] not in out or a["made_at"] >= out[a["target"]]["made_at"]:  # ties: later appended wins
                out[a["target"]] = a
    return out


def evidence_digest(section: str, target: str, when: dt.date) -> str:
    """Fingerprint of the verified evidence available for `target` as of `when`:
    effective non-legacy events tagged with it (ids, so replacements count), and
    for the KPI the effective non-legacy values of the required metrics, for a
    milestone those of its precursor series (fw_precursors), for a challenge also the section's
    setback and retraction events under other topics (gather/RUBRIC.md §7). Stored on
    assessments at merge time; a different current digest means new or late-
    discovered evidence, whatever its publication date."""
    import hashlib
    import kpi
    eff = effective_events(events(section), when)
    items = sorted(e["id"] for e in eff if target in e["topics"] and e["verification"]["status"] != "legacy")
    if target.startswith("challenge:"):  # gather/RUBRIC.md §7 seeks setbacks section-wide, whatever their tags
        items += sorted(f"setback:{e['id']}" for e in eff if e.get("kind") in ("setback", "retraction")
                        and target not in e["topics"] and e["verification"]["status"] != "legacy")
    if target == "kpi":
        reg = kpi.load_registry(section)[0] or {}
        req = {m for m, row in reg.items() if kpi.required_active(row, when)}
        items += sorted(f"{m}@{o}={r['value']}" for (m, o), r in obs_as_of(section, when).items()
                        if m in req and tier(r))
    elif pre := fw_precursors(section).get(target):
        items += sorted(f"{m}@{o}={r['value']}" for (m, o), r in obs_as_of(section, when).items()
                        if m in pre and tier(r))
    return hashlib.sha1("\n".join(items).encode()).hexdigest()[:16]


KPI_REJUDGE_DAYS = 365  # gather/RUBRIC.md rule 1: a KPI's window has moved a year since its last judgment


def kpi_window_moved(prev_made_at: str, when: dt.date) -> bool:
    """gather/RUBRIC.md rule 1: a year has passed since the KPI assessment made at prev_made_at, so
    its trend window has moved (a sparse series, e.g. a record that stands until beaten, can leave
    the window without any new observation) and the KPI is re-judged, its status free to change."""
    return (when - day(prev_made_at)).days >= KPI_REJUDGE_DAYS


def aged_out(a: dict, evs: dict[str, dict], when: dt.date) -> bool:
    """gather/RUBRIC.md §7: an advance or setback that challenge assessment `a` relied on has left
    the 12-month window as of `when` (so its momentum may change without new evidence)."""
    return any(x.get("event") in evs and _valid_date(momentum_date(x, evs[x["event"]]).get("date", ""))
               and not in_momentum_window(momentum_date(x, evs[x["event"]]), when) for x in momentum_items(a))


def stale_targets(section: str, until: dt.date, force: bool = False) -> list[tuple[str, str]]:
    """Assessment targets (kpi, milestones, challenges) needing a (re)assessment as of `until`:
    never assessed, or their evidence digest changed since the latest assessment
    (assessments without a digest: evidence published after made_at), or (a challenge) an
    advance or setback it relied on left the 12-month window, or (the KPI) a year has passed
    since its latest assessment (its window has moved). Returns
    [(target, next free assessment id)]."""
    valid = sorted(t for t in valid_topics(section) if t.startswith(("milestone:", "challenge:"))
                   or (t == "kpi" and kpi_assessment_spec(section)))  # no KPI spec => not assessable (gather/RUBRIC.md)
    current = assessment_as_of(section, until)
    ids = {a["id"] for a in assessments(section)}
    out = []
    for t in valid:
        a = current.get(t)
        if a is None:
            newer = True
        elif a.get("evidence_digest"):
            newer = a["evidence_digest"] != evidence_digest(section, t, until)
        else:  # older records: publication-date rule
            since = day(a["made_at"])
            newer = any(t in e["topics"] and known_at(e) > since
                        for e in effective_events(events(section), until) if e["verification"]["status"] != "legacy")
            if t == "kpi" and not newer:
                import kpi
                reg = kpi.load_registry(section)[0] or {}
                req = {m for m, row in reg.items() if kpi.required_active(row, until)}
                newer = any(r["metric"] in req and tier(r) and since < known_at(r) <= until for r in observations(section))
            elif not newer and (pre := fw_precursors(section).get(t)):
                newer = any(r["metric"] in pre and tier(r) and since < known_at(r) <= until for r in observations(section))
        if a is not None and not newer and t.startswith("challenge:"):
            newer = aged_out(a, {e["id"]: e for e in events(section)}, until)
        if a is not None and not newer and t == "kpi":
            newer = kpi_window_moved(a["made_at"], until)
        if newer or force:
            base = f"{until}-{t.replace(':', '-')}"
            aid, n = base, 1
            while aid in ids:
                n += 1
                aid = f"{base}-{n}"
            out.append((t, aid))
    return out


def change_text(cur: str, before: str) -> str:
    nd = max(len(v.split(".")[1]) if "." in v else 0 for v in (cur, before))
    return f"{float(cur) - float(before):+.{nd}f}"


def compare(cur: dict, before: dict) -> dict:
    """Change cur vs before, with comparability safeguards (used by snapshots and the explorer):
    not comparable across observation granularities (kpi.obs_kind), across
    different calendar months (seasonal cycle not removed), or for the same obs
    (a source revision is not a change over time)."""
    same_obs = cur["obs"] == before["obs"]
    seasonal = len(cur["obs"]) == 7 and len(before["obs"]) == 7 and cur["obs"][5:] != before["obs"][5:]
    import kpi
    other_kind = kpi.obs_kind(cur["obs"]) != kpi.obs_kind(before["obs"])
    return {"value": change_text(cur["value"], before["value"]), "from_obs": before["obs"], "to_obs": cur["obs"],
            "comparable": not (same_obs or seasonal or other_kind),
            "caveat": ("same observation, unchanged: no new data" if same_obs
                       and float(cur["value"]) == float(before["value"]) else
                       "same observation revised by the source" if same_obs else
                       "different calendar month: seasonal cycle not removed" if seasonal else
                       "different observation granularity" if other_kind else "")}


def year_ago(table: dict, cur: dict) -> dict | None:
    """Like-for-like change for a monthly obs: the same month a year earlier."""
    if len(cur["obs"]) != 7:
        return None
    ya = table.get((cur["metric"], f"{int(cur['obs'][:4]) - 1}{cur['obs'][4:]}"))
    return ya and {"obs": ya["obs"], "value": ya["value"], "change": change_text(cur["value"], ya["value"])}


# --- snapshot -----------------------------------------------------------------------------
SERIES_YEARS = 15  # frozen chart history per snapshot (bounds weekly snapshot size in git)

# background context per bulletin kind: (years back, minimum significance); lifecycle
# predecessors and assessment evidence are always included on top
BACKGROUND = {"week": (1, 3), "month": (1, 2), "quarter": (2, 2), "half": (2, 2), "year": (2, 2)}


def snapshot(period_dir: str, section: str) -> dict:
    """Deterministic, SELF-CONTAINED bulletin input: the ledger as of the period's
    cutoff, including chart series and the framework (framework.yaml), so drafting and
    validation need no live state."""
    import kpi
    period = os.path.basename(os.path.normpath(period_dir)).removeprefix("pilot-")
    cut, prev = cutoff(period), prev_cutoff(period)
    start, end = period_start(period), kpi.period_as_of(period)
    prev_end = start - dt.timedelta(days=1)
    reg, _ = kpi.load_registry(section)
    reg = reg or {}
    all_known = [e for e in events(section) if known_at(e) <= cut]
    evs = effective_events(all_known)
    by_id = {e["id"]: e for e in evs}
    succ = {s: e["id"] for e in all_known for s in (e.get("supersedes") or [])}
    audit_by_id = {e["id"]: (e | {"superseded_by": succ[e["id"]]} if e["id"] in succ else e) for e in all_known}
    new = [e for e in evs if known_at(e) > prev and e["verification"]["status"] != "legacy"]
    new_ids = {e["id"] for e in new}
    years, min_sig = BACKGROUND[period_kind(period)]
    bg_from = dt.date(start.year - years, start.month, 1)
    background = [e for e in evs if e["id"] not in new_ids and e["significance"] >= min_sig
                  and date_end(e["date"]) >= bg_from]
    have = new_ids | {e["id"] for e in background}
    # lifecycle: earlier events that new ones update/retract
    for e in new:
        for r in e.get("relates", []) or []:
            if r["id"] in by_id and r["id"] not in have:
                background.append(by_id[r["id"]]); have.add(r["id"])
    # evidence cited by the current/previous assessments must be visible too
    ass_now, ass_prev = assessment_as_of(section, cut), assessment_as_of(section, prev)
    for a in list(ass_now.values()) + list(ass_prev.values()):
        for eid in a.get("evidence", []):  # even if superseded since: flagged superseded_by
            if eid in audit_by_id and eid not in have:
                background.append(audit_by_id[eid]); have.add(eid)
    now_t, prev_t = obs_as_of(section, cut), obs_as_of(section, prev)
    kpis = []
    for m, row in reg.items():
        if not kpi.required_active(row, end):   # requirement judged at the PERIOD END
            continue
        cur = latest_obs(now_t, m, end)        # obs within the period, known by the cutoff
        before = latest_obs(prev_t, m, prev_end)
        change = compare(cur, before) if cur and before else None
        year_ago_ = year_ago(now_t, cur) if cur else None
        kpis.append({"metric": m, "unit": row["unit"], "definition": row["definition"],
                     "current": clean(cur) if cur else None,
                     "previous": clean(before) if before else None, "change": change,
                     "year_ago": year_ago_})
    series, chartable = {}, []
    for m in sorted({m for (m, _) in now_t}):
        pts = sorted(([o, r["value"]] for (mm, o), r in now_t.items()
                      if mm == m and kpi.obs_range(o)[1] <= end
                      and kpi.obs_range(o)[0].year >= end.year - SERIES_YEARS),
                     key=lambda p: kpi.obs_range(p[0])[0])
        if pts:
            series[m] = pts           # everything is frozen; the index below is guidance
        if len(pts) >= 5:
            chartable.append({"metric": m, "n": len(pts), "first": pts[0][0], "last": pts[-1][0],
                              "granularities": sorted({kpi.obs_kind(o) for o, _ in pts})})
    other_obs = sorted({m for (m, _) in now_t} - {k["metric"] for k in kpis})
    return {
        "section": section, "period": period, "period_start": str(start),
        "period_end": str(end), "cutoff": str(cut), "previous_cutoff": str(prev),
        "rule": "records with known_at (published) <= cutoff; 'new' = known_at in (previous_cutoff, cutoff]",
        "framework": [{"topic": t, "name": n, "description": d} for t, n, d in framework_items(section)],
        "new_events": [clean(e) for e in sorted(new, key=lambda e: (e["date"], e["id"]))],
        "background_events": [clean(e) for e in sorted(background, key=lambda e: (e["date"], e["id"]))],
        "kpi_headlines": kpis,
        "other_metrics": [{"metric": m, "unit": reg.get(m, {}).get("unit", ""),
                           "definition": reg.get(m, {}).get("definition", ""),
                           "latest": clean(latest_obs(now_t, m, end) or {})} for m in other_obs],
        "chartable_metrics": chartable,
        "series": series,
        "assessments": {t: {"current": clean(a), "previous": clean(ass_prev[t]) if t in ass_prev else None}
                        for t, a in sorted(ass_now.items())},
    }


def dump_snapshot(snap: dict) -> str:
    """Readable JSON (indent=1), but each frozen series on one line (size)."""
    body = json.dumps({k: v for k, v in snap.items() if k != "series"}, ensure_ascii=False, indent=1)
    series = ",\n".join(f"  {json.dumps(m)}: {json.dumps(pts, ensure_ascii=False)}" for m, pts in snap["series"].items())
    return body[:-2] + ',\n "series": {\n' + series + "\n }\n}\n"


def snapshot_evidence_text(snap: dict) -> str:
    """The typed, citable text of a snapshot (for number traceability): claims,
    notes and dates of events; KPI values/changes; latest other-metric values;
    assessment labels/rationales; framework descriptions; period dates. NOT ids,
    significance, chart series or other metadata."""
    parts = [snap.get("period", ""), snap.get("period_start", ""), snap.get("period_end", ""),
             snap.get("cutoff", ""), snap.get("previous_cutoff", "")]
    for f in snap.get("framework", []):
        parts += [f["name"], f["description"]]
    for e in snap["new_events"] + snap["background_events"]:
        parts += [e["claim"], e.get("note", ""), str(e["date"]), e["published"]]
        parts += [f"{m['obs']} {m['value']}" for m in e.get("metrics", []) or []]
    for k in snap["kpi_headlines"]:
        for r in (k["current"], k["previous"]):
            if r:
                parts += [r["obs"], r["value"], r["published"], r.get("note", "")]
        if k["change"]:
            parts += [k["change"]["value"], k["change"]["from_obs"], k["change"]["to_obs"]]
        if k["year_ago"]:
            parts += [k["year_ago"]["obs"], k["year_ago"]["value"], k["year_ago"]["change"]]
        parts.append(k["definition"])
    for o in snap["other_metrics"]:
        if o["latest"]:
            parts += [o["latest"]["obs"], o["latest"]["value"], o["latest"]["published"], o["latest"].get("note", "")]
        parts.append(o.get("definition", ""))
    for a in snap["assessments"].values():
        for x in (a["current"], a["previous"]):
            if x:
                parts += [x["label"], x["rationale"], x["made_at"]]
    return "\n".join(p for p in parts if p)


def _date_text(d: str) -> str:
    """A record date plus its parts, so prose like "18 September" traces to 2026-09-18."""
    parts = str(d).split("-")
    return " ".join([str(d)] + [str(int(p)) for p in parts[1:] if p.isdigit()])


def snapshot_records(snap: dict) -> dict[str, dict]:
    """The citable records of a snapshot, by footnote label (DESIGN.md §5 gate):
    every event (its id) and every metric (its registry id), each with its source
    URLs and its typed evidence text (as in snapshot_evidence_text)."""
    out: dict[str, dict] = {}
    for e in snap["new_events"] + snap["background_events"]:
        text = [e["claim"], e.get("note", ""), _date_text(e["date"]), _date_text(e["published"])]
        text += [f"{m['obs']} {m['value']}" for m in e.get("metrics", []) or []]
        out[e["id"]] = {"urls": {s["url"] for s in e["sources"]}, "text": "\n".join(t for t in text if t)}
    metrics = [(k["metric"], k.get("definition", ""), k.get("unit", ""), [k["current"], k["previous"]], k)
               for k in snap["kpi_headlines"]]
    metrics += [(o["metric"], o.get("definition", ""), o.get("unit", ""), [o["latest"]], None)
                for o in snap["other_metrics"]]
    for m, definition, unit, rows, k in metrics:
        rec = out.setdefault(m, {"urls": set(), "text": ""})
        text = [rec["text"], definition, unit]
        for r in rows:
            if r:
                rec["urls"].add(r["source"])
                text += [_date_text(r["obs"]), r["value"], _date_text(r["published"]), r.get("note", "")]
        if k and k["change"]:
            text += [k["change"]["value"], k["change"]["from_obs"], k["change"]["to_obs"]]
        if k and k["year_ago"]:
            text += [k["year_ago"]["obs"], k["year_ago"]["value"], k["year_ago"]["change"]]
        text += [f"{o} {v}" for o, v in snap.get("series", {}).get(m, [])]
        rec["text"] = "\n".join(t for t in text if t)
    return out


def snapshot_text(snap: dict) -> str:  # backwards-compatible name
    return snapshot_evidence_text(snap)


def snapshot_urls(snap: dict) -> set[str]:
    urls = set()
    for e in snap["new_events"] + snap["background_events"]:
        urls |= {s["url"] for s in e["sources"]}
    for k in snap["kpi_headlines"]:
        for r in (k["current"], k["previous"]):
            if r:
                urls.add(r["source"])
    for o in snap["other_metrics"]:
        if o["latest"]:
            urls.add(o["latest"]["source"])
    return urls


# --- merge (prepare -> validate the whole proposed state -> write) ------------------------
def _same(a: dict, b: dict) -> bool:
    return clean(a) == clean(b)


def prepare(section: str, ev_files=(), obs_files=(), ass_files=(), allow_legacy: bool = False,
            lint_mode: bool = False, seal: bool = False) -> tuple[list[str], list[str], dict]:
    """Plan a merge of staged files. Replays are idempotent: a staged record that
    is identical to one already in the ledger (or rejected/) is a no-op; a
    conflicting one is an error. In lint_mode, 'unverified' records are validated
    as if admitted (nothing is written)."""
    errs: list[str] = []
    topics = valid_topics(section)
    cur_ev, cur_obs, cur_ass = events(section), observations(section), assessments(section)
    rejected_now = load_jsonl(path("rejected", section))
    by_id = {e["id"]: e for e in cur_ev}
    ass_by_id = {a["id"]: a for a in cur_ass}
    admit_statuses = {"verified", "corrected"} | ({"legacy"} if allow_legacy else set()) \
        | ({"unverified"} if lint_mode else set())
    plan = {"events": [], "obs": [], "ass": [], "rejected": [], "stats": dict.fromkeys(
        ["events_in", "events_rejected", "events_replayed", "obs_in", "obs_rejected", "obs_dup",
         "obs_withdrawn", "assessments_in", "assessments_replayed"], 0)}
    st = plan["stats"]
    staged_ids: dict[str, dict] = {}
    for f in ev_files:
        for e in load_jsonl(f):
            es = check_event(e, section, topics, staged=True)
            if allow_legacy and isinstance(e.get("verification"), dict) and e["verification"].get("status") == "legacy":
                es = [x for x in es if "verification.status" not in x]
            if es:
                errs += [f"{os.path.basename(f)}: {x}" for x in es]
                continue
            eid, status = e["id"], e["verification"]["status"]
            if eid in staged_ids:
                if not _same(e, staged_ids[eid]):
                    errs.append(f"event {eid}: staged twice with different content")
                continue
            staged_ids[eid] = e
            if status in admit_statuses:
                if eid in by_id:
                    # (a headline may have been filled or reworded in the ledger since: not a conflict)
                    if _same(e | {"headline": None}, by_id[eid] | {"headline": None}):
                        st["events_replayed"] += 1
                    else:
                        errs.append(f"event {eid}: id already in the ledger with different content "
                                    f"(to correct it or add a source, stage a NEW record with \"supersedes\": [\"{eid}\"])")
                    continue
                # older records may lack one (gather/headlines.py fills them), new intake may not
                if str(e["collector"]).startswith("gather:") and "headline" not in e and not e.get("withdrawn"):
                    errs.append(f"event {eid}: missing 'headline' (DESIGN.md §3)")
                plan["events"].append(e)
                st["events_in"] += 1
            elif status == "rejected" or (status == "unverified" and not lint_mode):
                if not any(_same(e | {"_kind": "event"}, x) for x in rejected_now):
                    plan["rejected"].append(clean(e) | {"_kind": "event"})
                st["events_rejected"] += 1
            else:
                errs.append(f"event {eid}: status '{status}' cannot be merged")
    effective = obs_as_of(section)  # current effective row per (metric, obs)
    wds = [r for r in cur_obs if r["verification"] == "withdrawn"]
    have_rows = {tuple(r[c] for c in OBS_COLUMNS) for r in cur_obs}
    # withdrawals last, so one batch may carry a value and its withdrawal in any order
    staged_obs = sorted(((f, r) for f in obs_files for r in load_obs(f)),
                        key=lambda fr: fr[1]["verification"] == "withdrawn")
    for f, r in staged_obs:
        ident = tuple(r[c] for c in OBS_COLUMNS)
        if ident in have_rows:        # exact replay (incl. of an admitted revision)
            st["obs_dup"] += 1
            continue
        have_rows.add(ident)
        es = check_obs_row(r, __import__("kpi").load_registry(section)[0], staged=True)
        if es:
            errs += [f"{os.path.basename(f)}: {x}" for x in es]
            continue
        if r["verification"] == "withdrawn":
            plan["obs"].append(r)
            wds.append(r)
            effective = obs_as_of(section, rows=cur_obs + plan["obs"])
            st["obs_in"] += 1
        elif r["verification"] in {"verified", "corrected", "collector"} | ({"legacy"} if allow_legacy else set()) \
                | ({"unverified"} if lint_mode else set()):
            k = (r["metric"], r["obs"])
            if withdrawn(r, wds):  # e.g. a collector re-fetching a withdrawn value: no-op
                st["obs_withdrawn"] += 1
                continue
            eff = effective.get(k)
            # no-op iff the EFFECTIVE value is numerically equal and not outranked
            if eff and float(eff["value"]) == float(r["value"]) and tier(eff) >= tier(r):
                st["obs_dup"] += 1
                continue
            plan["obs"].append(r)
            effective[k] = r if not eff or _rank(r) >= _rank(eff) else eff
            st["obs_in"] += 1
        else:
            rec = clean(r) | {"_kind": "observation"}
            if not any(_same(rec, x) for x in rejected_now):
                plan["rejected"].append(rec)
            st["obs_rejected"] += 1
    for f in ass_files:
        for a in load_jsonl(f):
            if seal and "evidence_digest" not in a and a.get("target") and _valid_day(a.get("made_at")):
                a = a | {"evidence_digest": evidence_digest(section, a["target"], day(a["made_at"]))}
            aid = a.get("id")
            if aid in ass_by_id:
                if _same(a, ass_by_id[aid]):
                    st["assessments_replayed"] += 1
                else:
                    errs.append(f"assessment {aid}: id already in the ledger with different content")
                continue
            plan["ass"].append(a)
            st["assessments_in"] += 1
    # the whole proposed state must validate (the same checks as `ledger.py check`)
    se, warns = validate_state(section, cur_ev + plan["events"], cur_obs + plan["obs"],
                               cur_ass + plan["ass"], staged_statuses=lint_mode)
    errs += se
    return errs, warns, plan


class _Lock:
    """Exclusive per-section merge lock: an OS-held flock on ledger/.lock-<section>
    (released by the kernel if the process dies; no stale PID files)."""
    def __init__(self, section: str):
        self.p = os.path.join(DATA, "ledger", f".lock-{section}")

    def __enter__(self):
        import fcntl
        os.makedirs(os.path.dirname(self.p), exist_ok=True)
        self.f = open(self.p, "a")
        fcntl.flock(self.f, fcntl.LOCK_EX)   # waits for a concurrent merge
        return self

    def __exit__(self, *a):
        import fcntl
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def _append_atomic(p: str, text: str) -> None:
    """Append by rewrite: old bytes + new text -> temp file -> os.replace."""
    if not text:
        return
    os.makedirs(os.path.dirname(p), exist_ok=True)
    old = open(p, encoding="utf-8").read() if os.path.exists(p) else ""
    if old and not old.endswith("\n"):
        old += "\n"
    tmp = f"{p}.tmp-{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(old + text)
    os.replace(tmp, p)


def merge(section: str, ev_files=(), obs_files=(), ass_files=(),
          allow_legacy: bool = False) -> tuple[list[str], dict]:
    """Validate everything first; write nothing on any error. Files are written
    rejected -> observations -> events -> assessments, each atomically; since
    replays are no-ops, re-running after a crash completes the merge."""
    with _Lock(section):
        errs, _, plan = prepare(section, ev_files, obs_files, ass_files, allow_legacy, seal=True)
        if errs:
            return errs, plan["stats"]
        jl = lambda recs: "".join(json.dumps(clean(r) if not r.get("_kind") else r, ensure_ascii=False) + "\n"
                                  for r in recs)
        _append_atomic(path("rejected", section), jl(plan["rejected"]))
        if plan["obs"]:
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=OBS_COLUMNS, lineterminator="\n", extrasaction="ignore")
            if not os.path.exists(path("observations", section)):
                w.writeheader()
            w.writerows(plan["obs"])
            _append_atomic(path("observations", section), buf.getvalue())
        _append_atomic(path("events", section), jl(sorted(plan["events"], key=lambda e: e["id"])))
        _append_atomic(path("assessments", section), jl(plan["ass"]))
        return [], plan["stats"]


def lint(section: str, ev_files=(), obs_files=(), ass_files=(), allow_legacy: bool = False,
         final: bool = False) -> list[str]:
    """Validate staged files as if merged (nothing written). final=True: no
    'unverified' record may remain (run after the verifier)."""
    errs, warns, _ = prepare(section, ev_files, obs_files, ass_files, allow_legacy, lint_mode=not final)
    staged = {e.get("id") for f in (*ev_files, *ass_files) for e in load_jsonl(f)}
    # warnings involving a staged record: likely duplicates (the verifier resolves them), and an
    # assessment's unexplained anchor gap or unnamed shared driver (the assessor fixes them)
    for w in warns:
        if any(re.search(rf"\b{re.escape(str(i))}\b", w) for i in staged):
            print(f"  WARN  {w}")
    if final:
        for f in ev_files:
            errs += [f"event {e.get('id')}: still unverified" for e in load_jsonl(f)
                     if isinstance(e.get("verification"), dict) and e["verification"].get("status") == "unverified"]
        for f in obs_files:
            errs += [f"obs {r['metric']}@{r['obs']}: still unverified" for r in load_obs(f) if r["verification"] == "unverified"]
    return errs


def foreign_drivers(section: str) -> list[tuple[str, str, str]]:
    """(target, other section, metric) for every registered series of ANOTHER section that the
    latest assessment's basis.eta.calc cites (gather/RUBRIC.md §4.1 step 2 driver trends).
    KNOWN GAP (TODO.md): stale_targets() ignores these, so a new observation of the driver
    does not re-assess the milestone; assess.sh prints a warning per driver instead."""
    import kpi
    latest: dict[str, dict] = {}
    for a in sorted((a for a in assessments(section) if _valid_day(a.get("made_at", ""))), key=lambda a: a["made_at"]):
        latest[a["target"]] = a
    regs = {s: sorted((kpi.load_registry(s)[0] or {}), key=len, reverse=True) for s in SECTIONS if s != section}
    out = []
    for t, a in sorted(latest.items()):
        eta = (a.get("basis") or {}).get("eta")
        calc = str(eta.get("calc", "")) if isinstance(eta, dict) else ""
        for s, metrics in regs.items():
            out += [(t, s, m) for m in metrics if re.search(rf"(?<![\w-]){re.escape(m)}(?![\w-])", calc)]
    return out


# --- CLI ---------------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check"); c.add_argument("sections", nargs="*")
    t = sub.add_parser("topics"); t.add_argument("section", choices=SECTIONS)
    r = sub.add_parser("recent"); r.add_argument("section", choices=SECTIONS); r.add_argument("--limit", type=int, default=150)
    for name in ("merge", "lint"):
        m = sub.add_parser(name); m.add_argument("section", choices=SECTIONS)
        m.add_argument("--events", nargs="*", default=[]); m.add_argument("--obs", nargs="*", default=[])
        m.add_argument("--assessments", nargs="*", default=[])
        m.add_argument("--legacy", action="store_true", help="admit verification=legacy (one-off report conversions)")
        if name == "lint":
            m.add_argument("--final", action="store_true", help="after verify: no 'unverified' record may remain")
    cu = sub.add_parser("cutoff"); cu.add_argument("period")
    it = sub.add_parser("items"); it.add_argument("section", choices=SECTIONS)
    sta = sub.add_parser("stale"); sta.add_argument("section", choices=SECTIONS); sta.add_argument("--until", required=True)
    sta.add_argument("--force", action="store_true", help="all targets (e.g. after a rubric change)")
    dr = sub.add_parser("drivers"); dr.add_argument("section", choices=SECTIONS)
    dd = sub.add_parser("driver-draws", help="shared ETA driver draws (drivers.yaml); no driver: list them")
    dd.add_argument("driver", nargs="?"); dd.add_argument("--seed", type=int, help="default: drivers.yaml seed (canonical)")
    dd.add_argument("--n", type=int, help="default: drivers.yaml n (canonical)")
    dd.add_argument("--as-of", help="the `asof` of derived expressions (default: drivers.yaml as_of)")
    dd.add_argument("--section", choices=SECTIONS, help="list only drivers used by this section's milestones")
    an = sub.add_parser("anchors"); an.add_argument("section", choices=SECTIONS)
    pc = sub.add_parser("precursors"); pc.add_argument("section", choices=SECTIONS)
    se = sub.add_parser("series"); se.add_argument("section", choices=SECTIONS); se.add_argument("metric")
    se.add_argument("--as-of", required=True)
    se.add_argument("--with-note", action="store_true", help="append the row's note (e.g. an anchor's forecasters=n)")
    stt = sub.add_parser("state"); stt.add_argument("section", choices=SECTIONS)
    stt.add_argument("--get-item", help="last_until of one watch item"); stt.add_argument("--record", help="JSON object of a finished run")
    s = sub.add_parser("snapshot"); s.add_argument("period_dir"); s.add_argument("section", choices=SECTIONS)
    wd = sub.add_parser("withdraw-obs"); wd.add_argument("section", choices=SECTIONS)
    wd.add_argument("metric"); wd.add_argument("obs"); wd.add_argument("value", help="the wrong value")
    wd.add_argument("--reason", required=True, help="why the value is wrong (stored as the note)")
    wd.add_argument("--source", required=True, help="URL showing it (e.g. the source's corrected page)")
    wd.add_argument("--date", default=str(dt.date.today()), help="withdrawal date = known_at (default today)")
    wd.add_argument("--by", default=os.environ.get("USER", "owner"), help="who withdraws it (collector field)")
    a = ap.parse_args()
    try:
        if a.cmd == "check":
            n_e = 0
            for sec in a.sections or SECTIONS:
                errs, warns = check_section(sec)
                for w in warns:
                    print(f"  WARN  [{sec}] {w}")
                for e in errs:
                    print(f"  ERROR [{sec}] {e}")
                n_e += len(errs)
            if not a.sections:  # the shared drivers span sections
                import drivers
                for e in check_drivers():
                    print(f"  ERROR [drivers] {e}")
                    n_e += 1
                for w in drivers.review_due(drivers.load(DATA), dt.date.today()) + driver_tripwires(drivers.load(DATA)):
                    print(f"  WARN  [drivers] {w}")
            print(f"\nledger check: {n_e} error(s)")
            return 1 if n_e else 0
        if a.cmd == "topics":
            print("\n".join(sorted(valid_topics(a.section))))
        elif a.cmd == "recent":
            evs = sorted(effective_events(events(a.section)), key=lambda e: (e["date"], e["id"]))[-a.limit:]
            for e in evs:
                print(f"{e['id']} [{e['kind']}; {','.join(e['topics'])}; {e['verification']['status']}] {e['claim']}")
            if not evs:
                print(f"(no events yet for {a.section})")
        elif a.cmd == "merge":
            errs, stats = merge(a.section, a.events, a.obs, a.assessments, a.legacy)
            for e in errs:
                print(f"  ERROR {e}")
            print(f"merge {a.section}: {'ABORTED (nothing written)' if errs else 'ok'} {stats}")
            return 1 if errs else 0
        elif a.cmd == "withdraw-obs":
            import tempfile
            import kpi
            unit = ((kpi.load_registry(a.section)[0] or {}).get(a.metric) or {}).get("unit", "")
            row = dict(zip(OBS_COLUMNS, [a.metric, a.obs, a.value, unit, a.source, a.date, "seen", a.date,
                                         f"withdraw:{a.by}@{a.date}", "withdrawn", a.reason]))
            with tempfile.TemporaryDirectory() as d:
                f = os.path.join(d, "withdraw.csv")
                with open(f, "w", newline="", encoding="utf-8") as fh:
                    w = csv.DictWriter(fh, fieldnames=OBS_COLUMNS, lineterminator="\n")
                    w.writeheader(); w.writerow(row)
                errs, stats = merge(a.section, obs_files=[f])
            for e in errs:
                print(f"  ERROR {e}")
            print(f"withdraw-obs {a.section} {a.metric}@{a.obs}={a.value}: {'ABORTED' if errs else 'ok'} {stats}")
            return 1 if errs else 0
        elif a.cmd == "lint":
            errs = lint(a.section, a.events, a.obs, a.assessments, a.legacy, a.final)
            for e in errs:
                print(f"  ERROR {e}")
            print(f"lint {a.section}: {len(errs)} error(s)")
            return 1 if errs else 0
        elif a.cmd == "items":
            for topic, name, desc in framework_items(a.section):
                # ONE line per item (gather.sh reads topic|name|desc lines): details inline
                print(f"{topic}|{name}|{desc}".replace("\n- ", " • ").replace("\n", " "))
        elif a.cmd == "stale":
            for target, aid in stale_targets(a.section, day(a.until), a.force):
                print(f"{target}|{aid}")
        elif a.cmd == "drivers":
            for t, s, m in foreign_drivers(a.section):
                print(f"{t}|{s}|{m}")
        elif a.cmd == "driver-draws":
            import drivers
            spec = drivers.load(DATA)
            if spec is None:
                if not a.driver:
                    return 0  # no shared drivers (yet)
                raise ValueError(f"no {drivers.DRIVERS_FILE} in {DATA}")
            errs = check_drivers()
            if errs:
                raise ValueError("; ".join(errs))
            if not a.driver:  # driver|used_by|params (the assess prompt lists these)
                for did, d in spec["drivers"].items():
                    if a.section is None or any(str(u).startswith(a.section + "/") for u in d["used_by"]):
                        print(f"{did}|{' '.join(d['used_by'])}|{' '.join(d['params'])}")
                return 0
            one = {"drivers": {a.driver: spec["drivers"].get(a.driver)}}
            for w in (drivers.review_due(one, day(a.as_of) if a.as_of else dt.date.today())
                      + driver_tripwires(one, day(a.as_of) if a.as_of else None)):
                print(f"WARN: {w}", file=sys.stderr)
            cols, rows = drivers.draws(spec, a.driver, a.seed, a.n, day(a.as_of) if a.as_of else None)
            print(",".join(["draw", *cols]))
            for i, r in enumerate(rows):
                print(",".join([str(i), *map(drivers.fmt, r)]))
        elif a.cmd == "anchors":  # target|source|id|relation|by|metric ids|note
            import anchoring as anchors
            for t, al in fw_anchors(a.section).items():
                for x in al:
                    print(f"{t}|{x['source']}|{x['id']}|{x['relation']}|{x.get('by') or ''}|"
                          + " ".join(anchors.metrics(x).values()) + "|" + " ".join(str(x.get("note") or "").split()))
        elif a.cmd == "precursors":  # target|metric ids
            for t, ms in fw_precursors(a.section).items():
                print(f"{t}|{' '.join(ms)}")
        elif a.cmd == "series":
            import kpi
            t = obs_as_of(a.section, day(a.as_of))
            for (m, o), r in sorted(t.items(), key=lambda kv: kpi.obs_range(kv[0][1])[0]):
                if m == a.metric:
                    print(f"{o},{r['value']},{r['verification']},{r['published']}"
                          + (f",{r['note']}" if a.with_note else ""))
        elif a.cmd == "state":
            p = path("state", a.section)
            st = json.load(open(p)) if os.path.exists(p) else {"section": a.section, "items": {}, "runs": []}
            st.setdefault("items", {})
            if a.get_item:
                print(st["items"].get(a.get_item) or "")
            elif a.record:
                run = json.loads(a.record)
                st["runs"].append(run)
                for item in run["items"]:
                    st["items"][item] = max(filter(None, [st["items"].get(item), run["until"]]))
                st.pop("last_until", None)  # superseded by per-item watermarks
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w") as f:
                    json.dump(st, f, indent=1, ensure_ascii=False)
                    f.write("\n")
                print(f"state {a.section}: items={st['items']} runs={len(st['runs'])}")
        elif a.cmd == "cutoff":
            print(f"cutoff {cutoff(a.period)} previous_cutoff {prev_cutoff(a.period)} "
                  f"period {period_start(a.period)}..{__import__('kpi').period_as_of(a.period)}")
        elif a.cmd == "snapshot":
            snap = snapshot(a.period_dir, a.section)
            out = os.path.join(a.period_dir, "snapshot", f"{a.section}.json")
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(out, "w", encoding="utf-8") as f:
                f.write(dump_snapshot(snap))
            print(f"wrote {out}: {len(snap['new_events'])} new, {len(snap['background_events'])} background events, "
                  f"{len(snap['kpi_headlines'])} KPI headlines, cutoff {snap['cutoff']}")
    except (ValueError, RuntimeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
