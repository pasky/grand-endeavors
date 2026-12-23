#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Grand Endeavors explorer: derived, read-only views of the ledger
(DESIGN.md §1 "explorer (SQLite/Datasette)"). Nothing here is canonical: it is all
derived from the ledger. Outputs go to build/ (gitignored; the published site) and
can be rebuilt at any time, except the period pages, which are frozen into the
data repo next to the period's bulletins and snapshots.

COMMANDS
  explore.py build     [--out build/] [--as-of YYYY-MM-DD]
        -> <out>/ledger.sqlite (tables, indexes, views) + <out>/metadata.json (Datasette)
  explore.py dashboard [--out build/index.html] [--as-of YYYY-MM-DD]
        -> self-contained static HTML (no JS, no external CSS/CDN): the front page, i.e.
           the framework (framework.yaml: manifesto, definitions) with the ledger's
           state, shown level by level: home (a scoreboard) > one endeavor > an opened
           milestone or challenge > its folds; plus News and About (pure-CSS :target
           switching; views/EXPLORER.md "Depth levels"). Next to it, one event log per
           section (events-<section>.html: every event once)
  explore.py site [--out build/] [--as-of YYYY-MM-DD]
        -> the published directory: index.html + event logs (live) + <period>/ (frozen
           period pages from the data repo) + ledger.sqlite + metadata.json
  explore.py period <period-dir> [--note TEXT] [--force]
        -> <period-dir>/index.html + event logs, frozen: the pages as of the period's cutoff, with
           the period's framework (<period-dir>/framework.yaml, copied on first run);
           an existing page is kept unless --force

--as-of applies the ledger time rule (DESIGN.md §2): only records with
known_at <= as-of are included, and "expected by"/"overdue" are judged against
that date. Default: today. The same ledger + as-of gives the same output.

Browse the database (optional, not a dependency):
  uvx datasette build/ledger.sqlite -m build/metadata.json
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import html
import itertools
import json
import math
import os
import re
import sqlite3
import sys

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core"))
import kpi  # noqa: E402
import kpi_charts  # noqa: E402
import ledger  # noqa: E402

SCHEMA = """
CREATE TABLE build_info (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE sections (section TEXT PRIMARY KEY, ord INTEGER, grp TEXT, title TEXT, kpi TEXT);
CREATE TABLE topics (section TEXT, topic TEXT, kind TEXT, slug TEXT, name TEXT, description TEXT,
    ord INTEGER, PRIMARY KEY (section, topic));
CREATE TABLE events (section TEXT, id TEXT, date TEXT, date_end TEXT, published TEXT,
    published_basis TEXT, retrieved TEXT, known_at TEXT, kind TEXT, significance INTEGER,
    claim TEXT, headline TEXT, verification_status TEXT, verified_by TEXT, verified_at TEXT, collector TEXT,
    note TEXT, primary_url TEXT, topics JSON, sources JSON, metrics JSON, relates JSON,
    verification JSON, supersedes JSON, superseded_by TEXT, effective INTEGER, line INTEGER,
    deployment JSON, PRIMARY KEY (section, id));
CREATE TABLE event_topics (section TEXT, event_id TEXT, topic TEXT);
CREATE TABLE event_sources (section TEXT, event_id TEXT, ord INTEGER, url TEXT, title TEXT, is_primary INTEGER);
CREATE TABLE event_relates (section TEXT, event_id TEXT, rel TEXT, related_id TEXT);
CREATE TABLE event_supersedes (section TEXT, event_id TEXT, superseded_id TEXT);
CREATE TABLE observations (section TEXT, metric TEXT, obs TEXT, obs_start TEXT, obs_end TEXT,
    obs_kind TEXT, value REAL, value_text TEXT, unit TEXT, source TEXT, published TEXT,
    published_basis TEXT, retrieved TEXT, known_at TEXT, collector TEXT, verification TEXT,
    note TEXT, tier INTEGER, effective INTEGER, line INTEGER);
CREATE TABLE assessments (section TEXT, id TEXT, target TEXT, status TEXT, label TEXT, made_at TEXT,
    known_at TEXT, rationale TEXT, evidence JSON, by TEXT, line INTEGER, basis JSON);
CREATE TABLE metrics (section TEXT, metric TEXT, unit TEXT, cadence TEXT, release_lag_days INTEGER,
    required_from TEXT, retired_after TEXT, definition TEXT, required INTEGER, retired INTEGER,
    n_obs INTEGER, latest_obs TEXT, latest_obs_end TEXT, latest_known_at TEXT, next_expected TEXT,
    overdue INTEGER, status TEXT, PRIMARY KEY (section, metric));
CREATE TABLE latest_kpi (section TEXT, metric TEXT, unit TEXT, required INTEGER, retired INTEGER,
    cadence TEXT, obs TEXT, obs_kind TEXT, value REAL, value_text TEXT, known_at TEXT,
    verification TEXT, source TEXT, prev_obs TEXT, prev_value REAL, prev_value_text TEXT,
    change REAL, change_text TEXT, change_label TEXT, comparable INTEGER, caveat TEXT,
    year_ago_obs TEXT, year_ago_value_text TEXT, year_ago_change_text TEXT,
    next_expected TEXT, overdue INTEGER, status TEXT, definition TEXT,
    PRIMARY KEY (section, metric));

CREATE INDEX ev_known ON events (known_at);
CREATE INDEX ev_date ON events (date_end);
CREATE INDEX evt_topic ON event_topics (topic, section);
CREATE INDEX evt_event ON event_topics (section, event_id);
CREATE INDEX evs_url ON event_sources (url);
CREATE INDEX evr_related ON event_relates (section, related_id);
CREATE INDEX evsup_superseded ON event_supersedes (section, superseded_id);
CREATE INDEX obs_metric ON observations (section, metric, obs_end);
CREATE INDEX obs_known ON observations (known_at);
CREATE INDEX ass_target ON assessments (section, target, made_at);

-- events minus those superseded by a record known by as_of (ledger.effective_events)
CREATE VIEW current_events AS SELECT * FROM events WHERE effective = 1;

-- the effective row per (metric, obs), as chosen by ledger.obs_as_of (precedence
-- (tier, known_at, retrieved): a non-legacy row outranks any legacy one)
CREATE VIEW current_obs AS SELECT * FROM observations WHERE effective = 1;

-- headline candidates: only periods that have ended by as_of (as ledger.latest_obs(..., when))
CREATE VIEW headline_obs AS
SELECT * FROM current_obs WHERE obs_end <= (SELECT value FROM build_info WHERE key = 'as_of');

CREATE VIEW milestone_status AS
WITH ranked AS (SELECT a.*, ROW_NUMBER() OVER (PARTITION BY section, target
                ORDER BY made_at DESC, line DESC) AS k FROM assessments a)
SELECT t.section, t.topic AS target, t.kind, t.name, t.ord,
       COALESCE(a.status, 'not yet assessed') AS status, a.label, a.made_at, a.rationale,
       a.evidence, a.by, a.id AS assessment_id, a.basis,
       -- 1 when every evidence event is legacy (an unverified pilot-2025 judgment)
       (SELECT MIN(e.verification_status = 'legacy') FROM json_each(a.evidence) j
         JOIN events e ON e.section = a.section AND e.id = j.value) AS legacy_evidence,
       p.status AS prev_status, p.made_at AS prev_made_at,
       (SELECT COUNT(*) FROM event_topics et JOIN current_events e ON e.section = et.section
         AND e.id = et.event_id WHERE et.section = t.section AND et.topic = t.topic) AS n_events
FROM topics t LEFT JOIN ranked a ON a.section = t.section AND a.target = t.topic AND a.k = 1
LEFT JOIN ranked p ON p.section = t.section AND p.target = t.topic AND p.k = 2
WHERE t.kind != 'beyond'
ORDER BY t.section, t.ord;

CREATE VIEW recent_events AS
SELECT section, known_at, date, id, kind, significance, verification_status, claim, primary_url, topics,
       supersedes
FROM current_events ORDER BY known_at DESC, date_end DESC, id DESC;

CREATE VIEW gaps AS
SELECT section, metric, unit, required, cadence, latest_obs, next_expected, status,
       CASE WHEN n_obs = 0 THEN 'never observed' ELSE 'overdue since ' || next_expected END AS gap
FROM metrics WHERE NOT retired AND (overdue OR n_obs = 0)
ORDER BY required DESC, section, metric;
"""

TABLE_DOCS = {
    "build_info": "Build parameters (as_of: the known_at cutoff applied to every record).",
    "sections": "Endeavors (sections) in framework.yaml order, with their KPI line.",
    "topics": "Topic tags per section from framework.yaml: kpi, milestone:<slug>, challenge:<slug>, beyond.",
    "events": "News/claims (ledger/events), incl. superseded ones (effective=0, superseded_by = the "
              "correcting record known by as_of). known_at = published. JSON columns keep nested fields.",
    "event_topics": "One row per (event, topic tag).",
    "event_sources": "One row per event source URL (ord 0 = first-listed).",
    "event_relates": "Event lifecycle links: event_id --rel--> related_id (update, retraction, ...).",
    "event_supersedes": "Corrections / added sources: event_id supersedes superseded_id (which then "
                        "drops out of every view once event_id is known).",
    "observations": "KPI datapoints incl. source revisions (ledger/observations); known_at = published. "
                    "tier: 0 legacy, 1 otherwise; effective=1 marks the row ledger.obs_as_of picks per "
                    "(metric, obs): highest (tier, known_at, retrieved). verification='withdrawn' rows are "
                    "withdrawal records: their value (for that metric, obs) is never effective once known.",
    "assessments": "Timestamped milestone/KPI status judgments; known_at = made_at.",
    "metrics": "Metric registry (metrics/*.csv) + derived: latest obs, next_expected "
               "(latest obs end + cadence + release_lag_days), overdue vs as_of.",
    "current_events": "Effective events (ledger.effective_events): superseded ones removed.",
    "current_obs": "Effective row per (metric, obs) (ledger.obs_as_of: non-legacy beats legacy, "
                   "then the latest known revision).",
    "headline_obs": "current_obs restricted to periods that ended by as_of (headline/schedule basis).",
    "latest_kpi": "Latest value per registered metric (ledger.latest_obs), the change vs the previous "
                  "observation with ledger.snapshot's comparability flag/caveat (granularity, calendar "
                  "month, same obs), and the like-for-like change vs the same month a year earlier.",
    "milestone_status": "Latest assessment per milestone/challenge/kpi target ('not yet assessed' if none), "
                        "with the previous status; legacy_evidence=1 if all evidence events are legacy.",
    "recent_events": "Effective events, most recently known first.",
    "gaps": "Registered (non-retired) metrics that are overdue or were never observed.",
}

QUERIES = {
    "kpi_dashboard": ("KPI dashboard", "Latest value, change vs previous observation (with its "
        "comparability flag), year-ago change for monthly series, and schedule per metric.",
        "SELECT section, metric, required, value_text || ' ' || unit AS latest, obs, known_at, "
        "verification, prev_value_text AS previous, change_text AS change, change_label, comparable, "
        "caveat, year_ago_obs, year_ago_change_text AS year_ago_change, "
        "next_expected, status FROM latest_kpi WHERE NOT retired ORDER BY section, required DESC, metric"),
    "events_by_milestone": ("Events by milestone", "Events tagged with a topic, e.g. milestone:the-bend.",
        "SELECT e.section, e.date, e.known_at, e.kind, e.significance, e.verification_status, e.claim, "
        "e.primary_url FROM event_topics t JOIN current_events e ON e.section = t.section AND e.id = t.event_id "
        "WHERE t.topic = :topic ORDER BY e.date_end DESC, e.id DESC"),
    "lifecycle_threads": ("Lifecycle threads", "Event pairs linked via relates or supersedes "
        "(later effective event -> earlier one; earlier_superseded_by if the earlier one was corrected).",
        "SELECT r.section, r.related_id AS earlier_id, b.date AS earlier_date, b.claim AS earlier_claim, "
        "b.superseded_by AS earlier_superseded_by, "
        "r.rel, r.event_id AS later_id, a.date AS later_date, a.claim AS later_claim "
        "FROM (SELECT section, event_id, rel, related_id FROM event_relates UNION ALL "
        "SELECT section, event_id, 'supersedes', superseded_id FROM event_supersedes) r "
        "JOIN current_events a ON a.section = r.section AND a.id = r.event_id "
        "LEFT JOIN events b ON b.section = r.section AND b.id = r.related_id "
        "ORDER BY r.section, r.related_id, a.date_end, r.rel"),
    "legacy_vs_verified": ("Legacy vs verified", "Effective record counts by verification status "
        "(superseded events and overridden observation rows excluded).",
        "SELECT section, 'events' AS records, verification_status AS verification, COUNT(*) AS n "
        "FROM current_events GROUP BY 1, 2, 3 UNION ALL "
        "SELECT section, 'observations', verification, COUNT(*) FROM current_obs GROUP BY 1, 2, 3 "
        "ORDER BY 1, 2, 3"),
    "overdue_metrics": ("Overdue metrics", "Metrics whose next release is past due, or never observed.",
        "SELECT * FROM gaps"),
}

D = dt.date.fromisoformat
MONTHS = {"monthly": 1, "quarterly": 3, "annual": 12}
DAYS = {"daily": 1, "weekly": 7}


def warn(msg: str) -> None:
    print(f"WARN {msg}", file=sys.stderr)


# --- derived values ---------------------------------------------------------------
def add_months(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.month - 1 + n, 12)
    last = calendar.monthrange(d.year + y, m + 1)[1]
    month_end = d.day == calendar.monthrange(d.year, d.month)[1]
    return dt.date(d.year + y, m + 1, last if month_end else min(d.day, last))


def next_expected(cadence: str, lag: str, obs_end: dt.date) -> dt.date | None:
    """When the next obs should be published: end of the next period + release lag.
    None for irregular cadence or empty lag (= no regular release, see kpi.py)."""
    if lag is None or not str(lag).strip():
        return None
    if cadence in DAYS:
        nxt = obs_end + dt.timedelta(days=DAYS[cadence])
    elif cadence in MONTHS:
        nxt = add_months(obs_end, MONTHS[cadence])
    else:
        return None
    return nxt + dt.timedelta(days=int(lag))


# One implementation of change/comparability semantics: ledger.py (shared with snapshots).
_change_text, compare, year_ago = ledger.change_text, ledger.compare, ledger.year_ago


def framework_meta(section: str, fw: dict | None = None) -> tuple[str, str, str, dict[str, str]]:
    """(group title, section title, KPI line, {topic name: description}) from framework.yaml."""
    try:
        sec, grp = ledger.fw_section(section, fw)
    except KeyError:
        return "", section, "", {}
    desc = {t["name"]: ledger.fw_description(t) for k in ("milestones", "challenges") for t in sec.get(k) or []}
    return (grp or {}).get("title", ""), sec["title"], sec.get("kpi", ""), desc


def _known(recs: list[dict], as_of: dt.date, what: str) -> list[tuple[dict, str]]:
    out = []
    for r in recs:
        try:
            k = ledger.known_at(r)
        except (KeyError, ValueError, TypeError):
            warn(f"{what}: skipping record without a valid known_at: {str(ledger.clean(r))[:100]}")
            continue
        if k <= as_of:
            out.append((r, str(k)))
    return out


def _date_end(d: str) -> str | None:
    try:
        return str(ledger.date_end(str(d)))
    except ValueError:
        return None


def _j(v) -> str | None:
    return None if v is None else json.dumps(v, ensure_ascii=False)


# --- build ----------------------------------------------------------------------------
def build_db(db: sqlite3.Connection, as_of: dt.date, fw: dict | None = None) -> None:
    """fw: the framework to use (default: the current framework.yaml; a period page
    passes the framework frozen with that period)."""
    fw = fw or ledger.framework()
    db.executescript(SCHEMA)
    ins = lambda table, row: db.execute(
        f"INSERT INTO {table} VALUES ({','.join('?' * len(row))})", row)
    ins("build_info", ("as_of", str(as_of)))
    for n, sec in enumerate(ledger.SECTIONS):
        group, title, kpi_line, desc = framework_meta(sec, fw)
        ins("sections", (sec, n, group, title, kpi_line))
        try:
            t = ledger.framework_topics(sec, fw)
        except KeyError:  # section not in framework.yaml
            t = {"milestones": [], "challenges": []}
        tops = [("kpi", "kpi", "kpi", "KPI", kpi_line)]
        tops += [(f"milestone:{s}", "milestone", s, name, desc.get(name, "")) for s, name in t["milestones"]]
        tops += [(f"challenge:{s}", "challenge", s, name, desc.get(name, "")) for s, name in t["challenges"]]
        tops.append(("beyond", "beyond", "beyond", "Beyond the framework", ""))
        for i, (topic, kind, slug, name, d) in enumerate(tops):
            ins("topics", (sec, topic, kind, slug, name, d, i))

        known_evs = _known(ledger.events(sec), as_of, f"events/{sec}")
        # ONE supersedes implementation: a superseded event drops out once its successor is known
        live = {id(e) for e in ledger.effective_events([e for e, _ in known_evs], as_of)}
        superseded_by = {s: e.get("id") for e, _ in known_evs for s in e.get("supersedes") or []}
        for e, known in known_evs:
            v = e.get("verification") or {}
            srcs = [s for s in e.get("sources") or [] if isinstance(s, dict)]
            ins("events", (sec, e.get("id"), e.get("date"), _date_end(e.get("date", "")), e.get("published"),
                           e.get("published_basis"), e.get("retrieved"), known, e.get("kind"),
                           e.get("significance"), e.get("claim"), e.get("headline"), v.get("status"), v.get("by"), v.get("at"),
                           e.get("collector"), e.get("note"), srcs[0].get("url") if srcs else None,
                           _j(e.get("topics")), _j(e.get("sources")), _j(e.get("metrics")),
                           _j(e.get("relates")), _j(v), _j(e.get("supersedes")), superseded_by.get(e.get("id")),
                           int(id(e) in live), e.get("_line"), _j(e.get("deployment"))))
            for sid in e.get("supersedes") or []:
                ins("event_supersedes", (sec, e.get("id"), sid))
            for tp in e.get("topics") or []:
                ins("event_topics", (sec, e.get("id"), tp))
            for i, s in enumerate(srcs):
                ins("event_sources", (sec, e.get("id"), i, s.get("url"), s.get("title"), int(bool(s.get("primary")))))
            for r in e.get("relates") or []:
                ins("event_relates", (sec, e.get("id"), r.get("rel"), r.get("id")))

        obs_rows = []
        for r, known in _known(ledger.observations(sec), as_of, f"observations/{sec}"):
            try:
                kpi.obs_range(r["obs"]), float(r["value"])
            except ValueError:
                warn(f"observations/{sec}:{r['_line']}: skipping malformed obs/value")
                continue
            obs_rows.append(r)
        # ONE precedence implementation: the ledger's (tier, known_at, retrieved) rank
        eff = ledger.obs_as_of(sec, as_of, rows=obs_rows)
        eff_lines = {r["_line"] for r in eff.values()}
        for r in obs_rows:
            start, end = kpi.obs_range(r["obs"])
            ins("observations", (sec, r["metric"], r["obs"], str(start), str(end), kpi.obs_kind(r["obs"]),
                                 float(r["value"]), r["value"], r["unit"], r["source"], r["published"],
                                 r["published_basis"], r["retrieved"], str(ledger.known_at(r)), r["collector"],
                                 r["verification"], r["note"], ledger.tier(r), int(r["_line"] in eff_lines),
                                 r["_line"]))

        for a, known in _known(ledger.assessments(sec), as_of, f"assessments/{sec}"):
            ins("assessments", (sec, a.get("id"), a.get("target"), a.get("status"), a.get("label"),
                                a.get("made_at"), known, a.get("rationale"), _j(a.get("evidence")),
                                a.get("by"), a.get("_line"), _j(a.get("basis"))))

        reg, _ = kpi.load_registry(sec)
        for m, row in (reg or {}).items():
            # headline = ledger.latest_obs: effective rows whose period ended by as_of
            n_obs = sum(1 for (mm, _), r in eff.items() if mm == m and kpi.obs_range(r["obs"])[1] <= as_of)
            cur = ledger.latest_obs(eff, m, as_of)
            prev = ledger.latest_obs({k: r for k, r in eff.items() if k != (m, cur["obs"])}, m, as_of) \
                if cur else None
            end = kpi.obs_range(cur["obs"])[1] if cur else None
            retired = bool(row["_ret"] and as_of > row["_ret"])
            nxt = next_expected(row["cadence"], row["release_lag_days"], end) if cur else None
            overdue = bool(nxt and nxt < as_of and not retired)
            status = ("retired" if retired else "no data" if not cur else "overdue" if overdue else "ok")
            required = int(kpi.required_active(row, as_of))
            ins("metrics", (sec, m, row["unit"], row["cadence"],
                            int(row["release_lag_days"]) if row["release_lag_days"].isdigit() else None,
                            row["required_from"], row["retired_after"], row["definition"],
                            required, int(retired), n_obs,
                            cur and cur["obs"], end and str(end), cur and str(ledger.known_at(cur)),
                            nxt and str(nxt), int(overdue), status))
            ch = compare(cur, prev) if cur and prev else None
            ya = year_ago(eff, cur) if cur else None
            ins("latest_kpi", (sec, m, row["unit"], required, int(retired), row["cadence"],
                               *((cur["obs"], kpi.obs_kind(cur["obs"]), float(cur["value"]), cur["value"],
                                  str(ledger.known_at(cur)), cur["verification"], cur["source"])
                                 if cur else (None,) * 7),
                               *((prev["obs"], float(prev["value"]), prev["value"]) if prev else (None,) * 3),
                               *((float(ch["value"]), ch["value"], f"vs previous observation ({prev['obs']})",
                                  int(ch["comparable"]), ch["caveat"]) if ch else (None,) * 5),
                               *((ya["obs"], ya["value"], ya["change"]) if ya else (None,) * 3),
                               nxt and str(nxt), int(overdue), status, row["definition"]))
    db.commit()


def metadata(as_of: dt.date) -> dict:
    return {
        "title": "Grand Endeavors ledger",
        "description": f"Everything known about humanity's grand endeavors, as of {as_of} "
                       "(records with known_at <= as_of). Derived from the git ledger by explore.py; "
                       "'legacy' records are unverified pilot-2025 conversions.",
        "databases": {"ledger": {
            "tables": {t: {"description": d} for t, d in TABLE_DOCS.items()},
            "queries": {k: {"title": t, "description": d, "sql": s} for k, (t, d, s) in QUERIES.items()},
        }},
    }


def build(out_dir: str, as_of: dt.date) -> str:
    os.makedirs(out_dir, exist_ok=True)
    p = os.path.join(out_dir, "ledger.sqlite")
    tmp = p + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    db = sqlite3.connect(tmp)
    try:
        build_db(db, as_of)
    finally:
        db.close()
    os.replace(tmp, p)  # a failed build leaves the previous artifact intact
    with open(os.path.join(out_dir, "metadata.json"), "w", encoding="utf-8") as f:
        json.dump(metadata(as_of), f, ensure_ascii=False, indent=1)
        f.write("\n")
    return p


# --- dashboard ------------------------------------------------------------------------
def _read(name: str) -> str:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), name), encoding="utf-8") as f:
        return f.read()


CSS = _read("site.css") + kpi_charts.CSS


def esc(s) -> str:
    return html.escape("" if s is None else str(s), quote=True)


def link(url, text) -> str:
    if url and ledger.URL_RE.match(str(url)):
        return f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">{esc(text)}</a>'
    return esc(text)


def events_n(n: int, adj: str = "") -> str:
    """'1 event', '3 older events'."""
    return f"{n} {adj}event{'' if n == 1 else 's'}"


CHECKED = {"verified", "corrected", "collector"}  # the normal state: checked against the source, no badge


def badge(status) -> str:
    return f'<span class="badge b-{esc(status)}">{esc(status or "unverified")}</span>'


def exception_badge(status) -> str:
    """A record's verification badge, only when it is NOT the normal (checked) state."""
    return "" if status in CHECKED else badge(status)


def _metric_labels() -> dict[str, dict[str, str]]:
    return yaml.safe_load(_read("metric-labels.yaml")) or {}


METRIC_LABELS = _metric_labels()
METRIC_INPUTS: dict[str, list[str]] = METRIC_LABELS.pop("_inputs", None) or {}  # section -> fine-print metrics
METRIC_LEVELS: dict[str, list[str]] = METRIC_LABELS.pop("_levels", None) or {}  # metric -> name of level 1, 2, ...
# where a tile's "source" leads: a metric's own sources ({label: page}), else the reader page of a data-file
# source (exact URL or URL prefix); the file itself stays linked as "data"
METRIC_SOURCES: dict[str, dict[str, str]] = METRIC_LABELS.pop("_sources", None) or {}
SOURCE_PAGES: dict[str, str] = METRIC_LABELS.pop("_source_pages", None) or {}


def source_links(metric: str, source) -> str:
    """The tile's source link(s): the metric's reader pages, else the page of its data file (and the file
    as "data"), else the row's source as it is."""
    page = SOURCE_PAGES.get(str(source)) or next(
        (v for k, v in SOURCE_PAGES.items() if k.endswith("/") and str(source).startswith(k)), None)
    if metric in METRIC_SOURCES:
        out = " · ".join(link(u, lab) for lab, u in METRIC_SOURCES[metric].items())
    elif page:
        out = link(page, "source")
    else:
        return link(source, "source")
    return out + (f' · {link(source, "data")}' if source and str(source) not in METRIC_SOURCES.get(metric, {}).values()
                  and str(source) != page else "")


def label_order(sec: str, rows: list) -> list:
    """Metric rows in the section's metric-labels.yaml order (the reading order), unlabelled
    ones last in their given order."""
    pos = {m: i for i, m in enumerate(METRIC_LABELS.get(sec) or {})}
    return sorted(rows, key=lambda t: pos.get(t["metric"], len(pos)))

_UNLABELLED: set[tuple[str, str]] = set()


SITE_COPY: dict[str, dict] = yaml.safe_load(_read("site-copy.yaml")) or {}  # section or group -> its short labels


def copy(key: str, field: str, default: str = "") -> str:
    return (SITE_COPY.get(key) or {}).get(field) or default


def gloss(sec: str, kind: str, item: dict) -> str:
    """What a milestone or challenge is, in a few words (views/site-copy.yaml); without an
    entry, its framework description."""
    return (copy(sec, kind + "s", {}) or {}).get(item["slug"]) or plain_text(item.get("description"))


def metric_label(sec: str, metric: str, definition: str | None = None) -> str:
    """The display name of a metric (views/metric-labels.yaml); without one, the first
    clause of its registry definition (else its id), with a warning."""
    lab = (METRIC_LABELS.get(sec) or {}).get(metric)
    if lab:
        return lab
    if (sec, metric) not in _UNLABELLED:
        _UNLABELLED.add((sec, metric))
        warn(f"views/metric-labels.yaml: no label for {sec}/{metric} (shown by its definition or id)")
    first = re.split(r";|:\s| \(|, ", str(definition or ""), maxsplit=1)[0].strip()
    if len(first) > 70:
        first = first[:68].rsplit(" ", 1)[0] + "…"
    return first or metric


MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def fmt_date(d) -> str:
    """2026-09-07 -> 7 Sep 2026."""
    d = D(str(d)) if not isinstance(d, dt.date) else d
    return f"{d.day} {MON[d.month - 1]} {d.year}"


def fmt_period(obs) -> str:
    """An observation period for humans: 2026-08 -> Aug 2026, 2025-Q4 -> Q4 2025, 2026 -> 2026."""
    s = str(obs)
    if m := re.fullmatch(r"(\d{4})-(\d{2})", s):
        return f"{MON[int(m[2]) - 1]} {m[1]}"
    if m := re.fullmatch(r"(\d{4})-([QH]\d)", s):
        return f"{m[2]} {m[1]}"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return fmt_date(s)
    return s


SPARK_HOVER = 60  # most hover targets per sparkline (a long series is thinned evenly: page weight)


def fmt_partial(d) -> str:
    """An event date of any precision for humans: 2026-09-07, 2026-09 or 2026."""
    try:
        return fmt_period(d)
    except (ValueError, IndexError):
        return str(d)


def spark_label(d: dt.date, kind: str) -> str:
    """A point's date as its series counts it: 2026, Mar 2026, 22 Sep 2026."""
    return str(d.year) if kind == "annual" else f"{MON[d.month - 1]} {d.year}" if kind == "monthly" else fmt_date(d)


def sparkline(points: list[tuple[dt.date, float]], kind: str = "", w: int = 200, h: int = 34, pad: int = 3,
              axis: str = "below", fmt=None, ends: bool = False, hover: bool = True) -> str:
    """A line of the series; axis: "below" = its first and last date under the line,
    "left" = the first year left of it (tiny ones), "" = none. Hovering shows a point: a
    vertical strip per point (at most SPARK_HOVER) marks the point and writes its value and date
    in place of the axis labels (axis "below"), or carries them as a tooltip (the tiny ones);
    pure CSS, no script.
    fmt: value -> display text (with its unit). ends: the axis labels carry the first and last
    value too. hover: False = a bare line (inside a link)."""
    if len(points) < 2:
        return ""
    (a, _), (b, _) = points[0], points[-1]
    short = (lambda d: str(d.year)) if (b - a).days >= 700 else (lambda d: f"{MON[d.month - 1]} {d.year % 100:02d}")
    lw = 24 if axis == "left" else 0
    th = h + (14 if axis == "below" else 0)
    x0, x1 = a.toordinal(), b.toordinal()
    lo, hi = min(v for _, v in points), max(v for _, v in points)
    sx = lambda d: lw + pad + (w - lw - 2 * pad) * ((d.toordinal() - x0) / (x1 - x0) if x1 > x0 else 0.5)
    sy = lambda v: h - pad - (h - 2 * pad) * ((v - lo) / (hi - lo) if hi > lo else 0.5)
    pts = " ".join(f"{sx(d):.1f},{sy(v):.1f}" for d, v in points)
    d, v = points[-1]
    labels = ""
    fmt = fmt or (lambda x: f"{x:.4g}")
    if axis == "below":
        end = lambda day, val: short(day) + (f": {esc(fmt(val))}" if ends else "")
        labels = (f'<text x="{pad}" y="{th - 4}" class="ax">{end(a, points[0][1])}</text>'
                  f'<text x="{w - pad}" y="{th - 4}" class="ax" text-anchor="end">{end(b, v)}</text>')
    elif axis == "left":
        labels = f'<text x="0" y="{h / 2 + 3:.1f}" class="ax">{a.year}</text>'
    n = len(points)
    idx = [] if not hover else sorted({round(i * (n - 1) / (SPARK_HOVER - 1)) for i in range(SPARK_HOVER)}) if n > SPARK_HOVER else range(n)
    hov = []
    xs = [sx(points[i][0]) for i in idx]
    for j, i in enumerate(idx):
        pd_, pv = points[i]
        left = lw if j == 0 else (xs[j - 1] + xs[j]) / 2
        right = w if j == len(xs) - 1 else (xs[j] + xs[j + 1]) / 2
        txt = f"{fmt(pv)} · {spark_label(pd_, kind)}"
        mark = ""
        if axis == "below":
            anchor = "start" if xs[j] < w * .34 else "end" if xs[j] > w * .66 else "middle"  # labels fit
            mark = (f'<circle cx="{xs[j]:.1f}" cy="{sy(pv):.1f}" r="3"/>'
                    f'<text x="{xs[j]:.1f}" y="{th - 4}" text-anchor="{anchor}">{esc(txt)}</text>')
        tip = "" if mark else f"<title>{esc(txt)}</title>"  # a visible label needs no tooltip too
        hov.append(f'<g class="sp">{tip}<rect x="{left:.1f}" width="{max(right - left, .5):.1f}" height="{th}"/>{mark}</g>')
    return (f'<svg class="spark" width="{w}" height="{th}" viewBox="0 0 {w} {th}" role="img">'
            f'<title>{n} {esc(kind + " " if kind else "")}values, {a} to {d}; '
            f'range {lo:g} to {hi:g}</title>{labels}'
            f'<polyline points="{pts}" fill="none" stroke="currentColor" stroke-width="1.5"/>'
            f'<circle cx="{sx(d):.1f}" cy="{sy(v):.1f}" r="2.5" fill="currentColor"/>{"".join(hov)}</svg>')


def ladder_rung(value_text, metric: str | None) -> int | None:
    """The rung (1 = lowest) a ladder metric's value stands for (metric-labels.yaml _levels),
    None for any other metric or a value off the ladder."""
    levels = METRIC_LEVELS.get(metric or "")
    try:
        n = int(float(value_text)) if levels else 0
    except (TypeError, ValueError):
        return None
    return n if 1 <= n <= len(levels or []) else None


def ladder_html(value_text, metric: str) -> str:
    """A ladder metric's rungs, lowest first, the ones reached in bold (empty for any other
    metric)."""
    if (n := ladder_rung(value_text, metric)) is None:
        return ""
    steps = [f'<b>{esc(x)}</b>' if i < n else f'<span class="mute">{esc(x)}</span>'
             for i, x in enumerate(METRIC_LEVELS[metric])]
    return (f'<div class="d" title="the ladder, lowest rung first; reached so far in bold">'
            f'rung {n} of {len(steps)}: {" → ".join(steps)}</div>')


def human_value(value_text, unit, metric: str | None = None) -> tuple[str, str]:
    """A value in a readable unit: minutes from 2 hours on as hours (METR task horizons:
    1044.78 min -> 17.4 hours); hours (task horizons: 9.567 h) as hours, under 1 hour as minutes
    (1.79 h stays 1.8 hours, as the assessment label quotes it); a level of a ladder
    (metric-labels.yaml _levels) as its rung's name."""
    if (n := ladder_rung(value_text, metric)) is not None:
        return METRIC_LEVELS[metric][n - 1], ""
    if unit in ("min", "minutes", "h"):
        try:
            v = float(value_text) * (60 if unit == "h" else 1)
        except (TypeError, ValueError):
            return str(value_text), unit
        if v >= (60 if unit == "h" else 120):
            return f"{v / 60:.1f}" if v < 6000 else f"{v / 60:.0f}", "hours"
        if unit == "h":
            return f"{v:.0f}", "min"
    return str(value_text), unit


def show_value(value_text, unit, metric: str | None = None) -> tuple[str, str]:
    """human_value for display: thousands separated, a price with its currency in front
    (1673 $/kg -> $1,673 /kg)."""
    v, u = human_value(value_text, unit, metric)
    if re.fullmatch(r"-?\d{4,}(\.\d+)?", v):
        whole, _, frac = v.partition(".")
        v = f"{int(whole):,}" + (f".{frac}" if frac else "")
    if str(u).startswith("$"):
        v, u = f"${v}", u[1:].strip()
    return v, u


def value_html(v: str, u: str) -> str:
    """A shown value: the number in bold, its unit small, set tight for % and per-units."""
    return f'<b>{esc(v)}</b>{"" if u.startswith(("%", "/")) else " "}<small>{esc(u)}</small>'


def kpi_tile(db: sqlite3.Connection, k: sqlite3.Row, empty: str = "no data yet") -> str:
    """A metric: its name (id + definition as the tooltip), the latest value, the period
    it is for, its source, the like-for-like change of a monthly series, the series,
    and when the next value is due. `empty`: what a series without values says."""
    head = (f'<div class="m" title="{esc(k["metric"])}: {esc(k["definition"])}">'
            f'{esc(metric_label(k["section"], k["metric"], k["definition"]))}</div>')
    if k["obs"] is None:
        return f'<div class="tile nodata">{head}<div class="gap">{esc(empty)}</div></div>'
    v, u = show_value(k["value_text"], k["unit"], k["metric"])
    due = f', next update due by {fmt_date(k["next_expected"])}' if k["next_expected"] and not k["overdue"] else ""
    body = (f'<div class="v" title="{esc(k["value_text"])} {esc(k["unit"])}">{esc(v)} <small>{esc(u)}</small></div>'
            + ladder_html(k["value_text"], k["metric"]) +
            f'<div class="d"><span title="published {esc(k["known_at"])}{due}">{esc(fmt_period(k["obs"]))}</span> · '
            f'{source_links(k["metric"], k["source"])}{badge("legacy") if k["verification"] == "legacy" else ""}</div>')
    if k["year_ago_obs"] is not None and k["unit"] != "doublings":  # monthly: the like-for-like change (the
        # seasonal cycle cancels); not for a gap series (a cross-check's residual has no year-on-year meaning)
        body += (f'<div class="c" title="{esc(fmt_period(k["year_ago_obs"]))}: {esc(k["year_ago_value_text"])}">'
                 f'{_arrow(k["year_ago_change_text"])} vs {esc(fmt_period(k["year_ago_obs"]))}</div>')
    body += sparkline(*spark_points(db, k), fmt=metric_fmt(k))
    if k["overdue"]:
        body += f'<div class="gap">update overdue since {esc(fmt_date(k["next_expected"]))}</div>'
    return f'<div class="tile{" overdue" if k["overdue"] else ""}">{head}{body}</div>'


def _arrow(change_text: str) -> str:
    v = float(change_text)
    cls, arrow = ("up", "▲") if v > 0 else ("down", "▼") if v < 0 else ("", "=")
    return f'<span class="{cls}">{arrow} {esc(change_text)}</span>'


KIND_NAMES = {"9999": "annual", "9999-99": "monthly", "9999-99-99": "daily",
              "9999-Q9": "quarterly", "9999-H9": "half-yearly"}


def spark_points(db: sqlite3.Connection, k: sqlite3.Row) -> tuple[list[tuple[dt.date, float]], str]:
    """Headline series of ONE granularity (never e.g. daily mixed with monthly): among those
    with >= 2 points, the one spanning the longest period (ties: more points, then the
    headline's own), so a few recent day points never hide years of monthly history; with
    none, the dominant one."""
    kinds = db.execute("SELECT obs_kind, COUNT(*), julianday(MAX(obs_end)) - julianday(MIN(obs_start)) "
                       "FROM headline_obs WHERE section=? AND metric=? GROUP BY obs_kind "
                       "ORDER BY COUNT(*) DESC, obs_kind", (k["section"], k["metric"])).fetchall()
    if not kinds:
        return [], ""
    multi = [x for x in kinds if x[1] >= 2]
    kind = (max(multi, key=lambda x: (x[2], x[1], x[0] == k["obs_kind"]))[0] if multi else kinds[0][0])
    pts = [(dt.date.fromisoformat(r[0]), r[1]) for r in db.execute(
        "SELECT obs_end, value FROM headline_obs WHERE section=? AND metric=? AND obs_kind=? "
        "ORDER BY obs_end, obs_start", (k["section"], k["metric"], kind))]
    return pts, KIND_NAMES.get(kind, kind)


TOPIC_EVENTS = 5   # front page: latest non-evidence events per topic; the rest are in the event log


def log_page(sec: str) -> str:
    """The section's event log (next to index.html): every effective event once, with its
    #ev-<section>-<id> anchor, grouped by topic (#t-<topic>)."""
    return f"events-{sec}.html"


def topic_anchor(topic: str) -> str:
    return "t-" + re.sub(r"[^a-z0-9-]+", "-", topic.lower())


def ev_href(sec: str, eid: str) -> str:
    return f"{log_page(sec)}#ev-{sec}-{eid}"
REL_WORDS = {"update": "updates", "followup": "follows up on", "retraction": "retracts", "delay": "delays",
             "confirmation": "confirms"}


_DATE = rf"\d{{1,2}} (?:{'|'.join(calendar.month_name[1:])}) \d{{4}}"


def clip_claim(claim, limit: int = 120) -> str:
    """A stand-in for a missing headline: an event's claim (which runs to a paragraph; the event log has it
    whole) without its date (shown next to it); a long one also without its parentheses, cut
    at a clause and ending in an ellipsis."""
    t = re.sub(rf"^On {_DATE},? ", "", str(claim or ""))
    t = re.sub(rf" on {_DATE}(?=[ ,.;:])", "", t, count=1).strip()
    t = t[:1].upper() + t[1:]
    if len(t) <= limit:
        return t.rstrip(".")
    for _ in range(2):  # nested ones; not a qualification that changes the claim, nor part of a name: Lp(a)
        t = re.sub(r"\s+\((?![^()]*\b(?:not|no|never|without|un\w+|disputed|claimed|alleged\w*)\b)[^()]*\)", "", t)
    if len(t) > limit:
        ends = [m.start() for m in re.finditer(r"[,;:] | [—–] ", t[:limit + 1]) if m.start() >= limit * .6]
        t = t[:ends[-1]] if ends else t[:limit].rsplit(" ", 1)[0]
    return t.rstrip(" ,;:.") + "…"  # something was left out


def headline(e: sqlite3.Row, limit: int = 120) -> str:
    """An event in one line: its headline (DESIGN.md §3), else its claim, cut."""
    return e["headline"] or clip_claim(e["claim"], limit)


MAJOR = '<span class="kd k-major" title="significance 3 of 3">Major</span>'
KINDS = {"achievement": "Achievement", "announcement": "Announcement", "projection": "Forecast", "setback": "Setback",
         "data": "Data", "analysis": "Analysis", "policy": "Policy", "retraction": "Retraction"}


def kind_badge(kind) -> str:
    """What sort of news an event is: achieved, only announced, forecast, a setback ..."""
    return f'<span class="kd k-{esc(kind)}">{esc(KINDS.get(kind, kind))}</span>'


def short(sec: str, title: str = "") -> str:
    """A section's short name (site-copy.yaml nav)."""
    return copy(sec, "nav", title or sec)


def sec_badge(sec: str, title: str = "") -> str:
    """Which endeavor an item belongs to, wherever items of several are listed together."""
    return f'<span class="sb">{icon(sec)}{esc(short(sec, title))}</span>'


def ref_li(e: sqlite3.Row, succ: dict | None = None, limit: int = 120, kind: bool = False) -> str:
    """An event as one line: its date and headline, linked to its entry in the event log. A
    superseded or withdrawn one (cited evidence keeps them) says so and links its successor."""
    succ, eid, note = succ or {}, e["id"], ""
    if not e["effective"]:
        seen: set[str] = set()
        while succ.get(eid) and eid not in seen:
            seen.add(eid)
            eid = succ[eid]
        gone = eid in succ  # no effective successor: a tombstone, not in the log
        note = f'<span class="badge">since {"withdrawn" if gone else "corrected"}</span>'
        eid = None if gone else eid
    text = esc(headline(e, limit))
    body = f'<a href="{esc(ev_href(e["section"], eid))}">{text}</a>' if eid else text
    # the event log has effective records only: what was cited is kept here
    was = "" if e["effective"] else fold("The record as cited", f'<p>{esc(e["claim"])}</p><p>{source_refs(e)}</p>')
    return (f'<li class="rf{" wk" if kind else ""}"><time>{esc(fmt_partial(e["date"]))}</time><div>{body}{note}'
            f'{exception_badge(e["verification_status"])}{was}</div>{kind_badge(e["kind"]) if kind else ""}</li>')


def source_refs(e: sqlite3.Row) -> str:
    """An event's numbered source links."""
    return " ".join(link(s.get("url"), f"[{i}] {s.get('title') or 'source'}")
                    for i, s in enumerate(json.loads(e["sources"] or "[]"), 1) if isinstance(s, dict))


def event_li(e: sqlite3.Row, names: dict[str, str], succ: dict[str, str] | None = None,
             anchor: bool = True) -> str:
    """anchor: carry the #ev-<section>-<id> target (the event log: its first occurrence);
    names: topic -> name, and ("ev", event id) -> (date, claim) of the section's events
    (lifecycle links show the linked event's date and claim, not its id)."""
    sig = int(e["significance"] or 0)
    chips = "".join(f'<span class="chip">{esc(names.get(t, t))}</span>' for t in json.loads(e["topics"] or "[]"))
    links = source_refs(e)
    succ = succ or {}

    def about(eid) -> str:  # "<date>: <claim snippet>" of a linked event (its id if unknown)
        date, claim = names.get(("ev", eid)) or (None, None)
        if claim is None:
            return esc(eid)
        return f"{esc(date)}: {esc(claim if len(claim) <= 90 else claim[:88].rsplit(' ', 1)[0] + '…')}"

    def target(eid) -> str:  # a superseded event is not shown: link to its effective successor
        seen, t = set(), eid
        while succ.get(t) and t not in seen:
            seen.add(t); t = succ[t]
        if t in succ:  # not effective and no successor: withdrawn (a tombstone is never shown)
            return f'{about(eid)} <span class="mute">(since withdrawn)</span>'
        if ("ev", t) not in names:
            return f'{esc(t)} <span class="mute">(not in the ledger as of this date)</span>'
        return (f'<a href="{esc(ev_href(e["section"], t))}" title="{esc(t)}">{about(t)}</a>'
                + (' <span class="mute">(corrected version)</span>' if t != eid else ""))
    rels = "".join(f'<div class="rel">↳ {esc(REL_WORDS.get(r.get("rel"), r.get("rel")))} {target(r.get("id"))}</div>'
                   for r in json.loads(e["relates"] or "[]") if isinstance(r, dict))
    rels += "".join(f'<div class="rel" title="{esc(s)}">↳ corrects (or adds sources to) an earlier record: '
                    f'<s class="mute">{about(s)}</s></div>' for s in json.loads(e["supersedes"] or "[]"))
    aid = f' id="ev-{esc(e["section"])}-{esc(e["id"])}"' if anchor else ""
    head = f'<h4>{esc(e["headline"])}</h4>' if e["headline"] else ""
    when = esc(fmt_partial(e["date"])) + (f' · published {esc(fmt_date(e["known_at"]))}' if e["known_at"] != e["date"] else "")
    return (f'<li class="ev"{aid}><div class="meta">{when} {kind_badge(e["kind"])}'
            f'{MAJOR if sig == 3 else ""}{exception_badge(e["verification_status"])}</div>{head}'
            f'<p>{esc(e["claim"])}</p><div class="src">{links}</div><div class="src">{chips}</div>{rels}</li>')


# --- Markdown (the framework's prose: inline emphasis/links, paragraphs, bullet lists) ---------
def plain_text(text) -> str:
    """Markdown inline -> plain text, unescaped."""
    t = re.sub(r"\[([^\]]+)\]\([^)\s]+\)", r"\1", str(text or ""))
    return re.sub(r"\*\*?(\S.*?\S|\S)\*\*?", r"\1", t)


def md_inline(text) -> str:
    t = esc(text)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
               lambda m: f'<a href="{m[2]}" target="_blank" rel="noopener noreferrer">{m[1]}</a>', t)
    t = re.sub(r"\*\*(\S.*?\S|\S)\*\*", r"<b>\1</b>", t)
    return re.sub(r"(?<![\w*])\*(\S.*?\S|\S)\*(?![\w*])", r"<i>\1</i>", t)


def md_block(text) -> str:
    out = []
    for blk in re.split(r"\n\s*\n", str(text or "").strip()):
        raw = [ln for ln in blk.splitlines() if ln.strip()]
        if raw and re.match(r"^[*-]\s", raw[0]) and all(re.match(r"^([*-]|\s)\s", ln) for ln in raw):
            # a bullet list whose items may wrap onto indented continuation lines
            items: list[str] = []
            for ln in raw:
                if re.match(r"^[*-]\s", ln):
                    items.append(ln[1:].strip())
                else:
                    items[-1] += " " + ln.strip()
            lines = ["- " + it for it in items]
        else:
            lines = [ln.strip() for ln in raw]
        if lines and all(re.match(r"^[*-]\s", ln) for ln in lines):
            out.append('<ul class="md">' + "".join(f"<li>{md_inline(ln[1:].strip())}</li>" for ln in lines) + "</ul>")
        elif lines:
            out.append(f"<p>{md_inline(' '.join(lines))}</p>")
    return "".join(out)


STATUS_WORDS = {"green": "on track or ahead", "yellow": "progressing, behind pace", "red": "off track, stalled or distant",
                "achieved": "achieved (milestones)", "unknown": "unassessed: the rubric cannot judge it yet"}
BASIS_LABELS = {"eta": "ETA", "path": "Path", "blockers": "Blockers", "assessed_quantity": "Assessed quantity",
                "window": "Window", "benchmark": "Benchmark", "benchmark_source": "Benchmark source",
                "transients_discounted": "Transients discounted", "data_as_of": "Data as of",
                "advances": "Advances in the window", "setbacks": "Setbacks in the window", "prospects": "Prospects",
                "reason": "Reason", "change_note": "Change", "rule": "Rubric rule"}
# an open challenge's momentum (gather/RUBRIC.md §7): its status as an animal on the status colour
MOMENTUM = {"green": ("🐇", "advancing: a real step forward in the last 12 months"),
            "yellow": ("🐢", "inching: only small steps in the last 12 months"),
            "red": ("🧱", "stalled or set back: no real headway, or setbacks outweighed advances, in the last 12 months"),
            "unknown": ("❔", "unassessed: too little evidence to judge yet")}


ETA_LABELS = {"method": "ETA method", "calc": "ETA calculation", "cruxes": "ETA cruxes"}
OUTLOOK_KEYS = ("eta", "eta_cruxes", "path", "blockers", "reason")


# basis keys as an assessor writes them (snake_case, stats shorthand) -> words for a reader
KEY_WORDS = {"ols": "OLS", "95ci": "95% CI", "ci": "CI", "sd": "SD", "se": "SE", "r2": "R²", "n": "n",
             "h": "(h)", "eci": "ECI", "rli": "RLI", "metr": "METR", "yoy": "year on year",
             "pct": "%", "yr": "yr", "usd2025": "2025 $", "kg": "kg", "mo": "months"}
_PERIOD_RE = re.compile(r"\d{4}(-\d{2}(-\d{2})?|-[QH]\d)?")


def _key(k) -> str:
    s = str(k)
    if " " in s or "(" in s or not re.fullmatch(r"[a-z0-9_]+", s):
        return s  # already prose ("horizon-80-software-eci (2025-06-10..2026-09-22, n=13)")
    words = [KEY_WORDS.get(w, w) for w in s.split("_")]
    out = " ".join(words)
    return out[:1].upper() + out[1:]


def _num(v) -> str:
    """A number as an assessor's script printed it (0.5431226585424532) at 4 significant digits."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return str(v)
    if not math.isfinite(v):
        return str(v)
    if isinstance(v, int) or v == int(v) and abs(v) >= 1000:
        return f"{int(v):,}" if abs(v) >= 10000 else str(int(v))
    return f"{v:.4g}"


def basis_html(v, depth: int = 0) -> str:
    """A basis value as structure, not one run-on string: a dict as a nested definition list
    (a dict of period -> number, i.e. a data series, as a row of date/value cells), a list of numbers
    comma-separated, any other list as bullets, numbers rounded."""
    if isinstance(v, dict):
        items = [(k, x) for k, x in v.items() if x not in (None, "", [], {})]
        if items and all(_PERIOD_RE.fullmatch(str(k)) for k, _ in items) \
                and all(isinstance(x, (int, float)) and not isinstance(x, bool) for _, x in items):
            return ('<span class="ser">' + "".join(f"<span><i>{esc(k)}</i>{esc(_num(x))}</span>" for k, x in items)
                    + "</span>")
        return ('<dl class="basis sub">' + "".join(f"<dt>{esc(_key(k))}</dt><dd>{basis_html(x, depth + 1)}</dd>"
                                                    for k, x in items) + "</dl>")
    if isinstance(v, list):
        if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v):  # numbers: one line
            return esc(", ".join(_num(x) for x in v))
        if len(v) == 1:
            return basis_html(v[0], depth + 1)
        return "<ul class=\"md\">" + "".join(f"<li>{basis_html(x, depth + 1)}</li>" for x in v) + "</ul>"
    return esc(_num(v))


def dot(status, title: str | None = None) -> str:
    st = status if status in STATUS_WORDS else "none"
    return f'<span class="dot s-{esc(st)}" title="{esc(title or STATUS_WORDS.get(st, "not yet assessed"))}"></span>'




def momentum(status, title: str | None = None, text: str = "") -> str:
    """An open challenge's status marker (MOMENTUM): a pill on the status tint holding the animal and,
    if given, a few words (the verdict, the key's gloss); empty when not yet assessed. Text in a pill
    sits on the line's baseline, so no emoji font can push it off the text."""
    if status not in MOMENTUM:
        return ""
    sym, words = MOMENTUM[status]
    inner = f'{sym} {esc(text)}' if text else f'<span role="img" aria-label="{esc(words)}">{sym}</span>'
    return f'<span class="mo m-{esc(status)}" title="{esc(title or words)}">{inner}</span>'


def marker(status, kind: str | None, title: str | None = None) -> str:
    """A target's status marker: an open challenge's momentum, else the status dot."""
    return momentum(status, title) if kind == "challenge" else dot(status, title)


def assessment_note(m) -> str:
    """The previous status if it changed, and a legacy-only flag (a small line, or "")."""
    prev = (f'Previously {marker(m["prev_status"], m["kind"])}{esc(m["prev_status"])} (assessed {esc(m["prev_made_at"])}).'
            if m["prev_status"] and m["prev_status"] != m["status"] else "")
    note = " ".join(x for x in (prev, badge("legacy") + " rests on unverified evidence only"
                                if m["legacy_evidence"] else "") if x)
    return f'<div class="mute small">{note}</div>' if note else ""


def assessment_html(m: sqlite3.Row) -> str:
    """How a status was judged, folded: the previous status, the outlook (a milestone's ETA and its
    cruxes, path, blockers), then the audit detail (data window, benchmark, rubric rule, ETA method)."""
    basis = json.loads(m["basis"] or "null") or {}
    rows = [(k, BASIS_LABELS[k], basis_html(basis[k])) for k in BASIS_LABELS if basis.get(k) not in (None, "", [], {})]
    eta = basis.get("eta")
    if isinstance(eta, dict) and "p50" in eta:  # rubric v2+ forecast: median + 80% range (+ v4 chance), reasoning
        yr = lambda k: eta[k] if eta.get(k) is not None else "never/after 2100"
        p = eta.get("p_achieved")
        pct = f"{round(100 * p)}%" if isinstance(p, (int, float)) and not isinstance(p, bool) else None
        head = (f"~{eta['p50']} (80% range {yr('p10')}–{yr('p90')}" + (f"; P(by 2100) {pct}" if pct else "") + ")"
                if eta.get("p50") is not None else
                f"unlikely by 2100 (P {pct or '?'}" + (f"; 10% chance by {eta['p10']}" if eta.get("p10") is not None else "") + ")")
        i = next(i for i, (k, _, _) in enumerate(rows) if k == "eta")
        rows[i:i + 1] = [("eta", "ETA", esc(head))] + [
            (f"eta_{k}", ETA_LABELS[k], basis_html(eta[k])) for k in ETA_LABELS if eta.get(k) not in (None, "", [], {})]
    rows.sort(key=lambda r: r[0] not in OUTLOOK_KEYS)  # the outlook first (stable)
    dl = "".join(f"<dt>{esc(label)}</dt><dd>{v}</dd>" for _, label, v in rows)
    return fold("How this was judged", assessment_note(m) + (f'<dl class="basis">{dl}</dl>' if dl else "")
                + f'<p class="mute small">Assessed {esc(fmt_date(m["made_at"]))} by {esc(m["by"])}.</p>')


def topic_events(db: sqlite3.Connection, sec: str, topic: str) -> list[sqlite3.Row]:
    return db.execute("SELECT e.* FROM event_topics t JOIN current_events e ON e.section = t.section "
                      "AND e.id = t.event_id WHERE t.section=? AND t.topic=? "
                      "ORDER BY e.date_end DESC, e.known_at DESC, e.id DESC", (sec, topic)).fetchall()


def evidence_fold(db, sec: str, topic: str, m: sqlite3.Row | None, succ) -> str:
    """Folded: the assessment's cited evidence, all of it, whatever its topic tags (a
    since-superseded record is shown as cited, flagged), then the topic's latest other events
    and a link to the rest. Every event is one line, linked to its full entry in the event log."""
    out = []
    cited = list(dict.fromkeys(json.loads(m["evidence"] or "[]"))) if m and m["assessment_id"] else []
    evs = [e for e in topic_events(db, sec, topic) if e["id"] not in set(cited)]
    if cited:
        rows = {r["id"]: r for r in db.execute(
            f"SELECT * FROM events WHERE section=? AND id IN ({','.join('?' * len(cited))})", (sec, *cited))}
        # newest first, like every other event list (the assessor's citation order is arbitrary); unknown ids last
        found = sorted(rows.values(), key=lambda e: (e["date_end"] or "", e["known_at"] or "", e["id"]), reverse=True)
        lis = [ref_li(e, succ) for e in found]
        lis += [f'<li class="rf"><span></span><span>{esc(i)}: not in the ledger as of this date</span></li>'
                for i in cited if i not in rows]
        out.append(f'<ul>{"".join(lis)}</ul>')
    if evs:
        if cited:
            out.append("<h4>Other events on this topic</h4>")
        out.append(f'<ul>{"".join(ref_li(e, succ) for e in evs[:TOPIC_EVENTS])}</ul>')
        if len(evs) > TOPIC_EVENTS:
            out.append(f'<p class="small"><a href="{esc(log_page(sec))}#{esc(topic_anchor(topic))}">'
                       f'{events_n(len(evs) - TOPIC_EVENTS, "more ")}</a></p>')
    if not out:
        return ""
    title = f"Evidence: {events_n(len(cited))}" if cited else f"Related events: {len(evs)}"
    return fold(title, "".join(out))


def fold(title: str, body: str, cls: str = "") -> str:
    """A folded detail (title: escaped HTML)."""
    return f'<details class="fold{" " + cls if cls else ""}"><summary>{title}</summary><div class="in">{body}</div></details>'


def verdict(label) -> tuple[str, str]:
    """An assessment label's verdict and the reason after it: "Stalled: flat since 2021" ->
    ("Stalled", "Flat since 2021")."""
    word, _, rest = str(label or "").partition(":")
    rest = rest.strip()
    return word.strip(), rest[:1].upper() + rest[1:] if not re.match(r"[a-z]+[A-Z]", rest) else rest


def status_word(m: sqlite3.Row | None) -> str:
    """A status as its marker and word: (x) Stalled."""
    if not (m and m["assessment_id"]):
        return f'<span class="vd v-none">{dot(None)}Not yet assessed</span>'
    st = m["status"] if m["status"] in STATUS_WORDS else "none"
    return f'<span class="vd v-{esc(st)}">{dot(m["status"])}{esc(verdict(m["label"])[0])}</span>'


# The milestone timeline's time axis runs from the as-of date to 2100, compressed (log of
# 1 + years-from-now / ETA_K): next year gets room, 2075 vs 2080 does not, so near and far
# milestones share one axis. Right of 2100, a zone for medians after 2100.
ETA_K = 2.0
ETA_LATER = 9.0  # % of the track
ETA_TICKS = (2027, 2028, 2030, 2035, 2040, 2050, 2060, 2075, 2100)


def sequential(fsec: dict | None) -> bool:
    """framework.yaml milestones_order: a sequence (each after the one before) or parallel."""
    return (fsec or {}).get("milestones_order") == "sequence"


def _eta(m: sqlite3.Row | None) -> dict | None:
    """A milestone assessment's forecast (rubric v2+: p10/p50/p90 years, p_achieved by 2100)."""
    if not (m and m["assessment_id"]):
        return None
    eta = (json.loads(m["basis"] or "null") or {}).get("eta")
    if not isinstance(eta, dict) or "p50" not in eta:
        return None
    year = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return {k: year(eta.get(k)) for k in ("p10", "p50", "p90", "p_achieved")} | {"assumes": eta.get("assumes")}


def eta_x(year: float | None, now: float) -> float:
    """Position (% of the track) of a moment on the timeline; None or past 2100 = after 2100."""
    if year is None or year > 2100:
        return 100 - ETA_LATER / 2
    horizon = max(2100 - now, 0)
    return (100 - ETA_LATER) * math.log1p(min(max(year - now, 0), horizon) / ETA_K) / math.log1p(max(horizon, 1) / ETA_K)


def _year_x(y: float | None, now: float) -> float:
    """A forecast year's position: mid-year, or the after-2100 zone (None, or a year past 2100)."""
    return eta_x(None if y is None or y > 2100 else min(y + .5, 2100), now)


def _achieved(m: sqlite3.Row | None) -> bool:
    return bool(m and m["assessment_id"] and m["status"] == "achieved")


def eta_order(items: list, by_topic: dict) -> list:
    """Independent milestones soonest first: achieved, then by median year (one after 2100
    by its chance by 2100, the likelier first), then those without an ETA."""
    def key(it):
        m = by_topic.get(f"milestone:{it['slug']}")
        e = _eta(m)
        if _achieved(m):
            return (0, 0)
        if e and e["p50"] is not None and e["p50"] <= 2100:
            return (1, e["p50"])
        return (2, -(e["p_achieved"] or 0)) if e else (3, 0)
    return sorted(items, key=key)


def eta_text(m: sqlite3.Row | None) -> tuple[str, str]:
    """A milestone's forecast as its row shows it: (year or chance, what that is)."""
    if _achieved(m):
        return "Achieved", ""
    e = _eta(m)
    if not e:
        return "—", "no forecast"
    star = "*" if e["assumes"] else ""  # gather/RUBRIC.md §4.2: the forecast holds under an assumption
    if e["p50"] is not None and e["p50"] <= 2100:
        return f'~{e["p50"]}{star}', ""
    return (f'{round(100 * e["p_achieved"])}%{star}', "chance by 2100") if e["p_achieved"] is not None else ("After 2100", "")


def eta_ticks(now: float) -> list[tuple[int, float]]:
    out, last = [], 0.0
    for y in ETA_TICKS:
        x = eta_x(y, now)
        if x >= 9 and x - last >= 9:
            out.append((y, x))
            last = x
    return out


def eta_track(m: sqlite3.Row | None, name: str, now: float) -> str:
    """A milestone's forecast on the (compressed) time axis: dot = median year (hollow: after
    2100), bar = 80% range."""
    after = lambda y: y is None or y > 2100
    yr = lambda y: "after 2100" if after(y) else str(y)
    marks, e = [], _eta(m)
    if _achieved(m):
        marks.append(f'<i class="ed" style="left:0" title="{esc(name)}: achieved"></i>')
    elif e:
        pa = f'; {round(100 * e["p_achieved"])}% chance by 2100' if e["p_achieved"] is not None else ""
        # no p10 by 2100: even the 10% quantile is after 2100 (or never)
        rng = f'{yr(e["p10"])}–{yr(e["p90"])}' if not after(e["p10"]) else "after 2100 or never"
        if not after(e["p10"]):
            a, b = _year_x(e["p10"], now), (100.0 if after(e["p90"]) else _year_x(e["p90"], now))
            marks.append(f'<i class="eb" style="left:{a:.1f}%;width:{max(b - a, .6):.1f}%"></i>')
        marks.append(f'<i class="ed{" ho" if after(e["p50"]) else ""}" style="left:{_year_x(e["p50"], now):.1f}%" '
                     f'title="{esc(name)}: median {yr(e["p50"])}, 80% range {rng}{pa}"></i>')
    grid = "".join(f'<i class="gl" style="left:{x:.1f}%"></i>' for _, x in eta_ticks(now))
    return f'<div class="et"><i class="lz" style="left:{100 - ETA_LATER:.1f}%"></i>{grid}{"".join(marks)}</div>'


def eta_axis(now: float) -> str:
    return ('<div class="axis"><span></span><div class="et"><span style="left:0;transform:none">now</span>'
            + "".join(f'<span style="left:{x:.1f}%">{y}</span>' for y, x in eta_ticks(now) if x < 100 - ETA_LATER - 4)
            + f'<span style="left:{100 - ETA_LATER / 2:.1f}%">2100+</span></div><span class="ty">expected</span></div>')


def topic_li(db, sec: str, item: dict, m: sqlite3.Row | None, kind: str, succ, now: float,
             axis: bool = True) -> str:
    """One milestone or challenge: a row (name and gloss; its forecast or momentum) that opens to
    the definition, where it stands and why, with the criteria, judgment and evidence folded.
    The anchor is inside the detail, so a link to it opens the row. axis: False = none of the
    section's milestones has a forecast (assessments before rubric v2), the row gives the status."""
    topic = f"{kind}:{item['slug']}"
    assessed = bool(m and m["assessment_id"])
    word = verdict(m["label"])[0] if assessed else ""  # its reason is the rationale in short
    name = f'<span class="tn"><b>{plain_md(item["name"])}</b><span>{esc(gloss(sec, kind, item))}</span></span>'
    if kind == "milestone" and not axis:
        head = name + status_word(m)
    elif kind == "milestone":
        big, small = eta_text(m)
        head = (f'{name}{eta_track(m, item["name"], now)}<span class="ty"><b>{dot(m["status"] if assessed else None)}{esc(big)}</b>'
                f'{f"<small>{esc(small)}</small>" if small else ""}</span>')
    else:
        head = name + (momentum(m["status"], text=word) if assessed else '<span class="mute small">not yet assessed</span>')
    body = [f'<p>{md_inline(item["description"])}</p>']
    if assessed:
        mark = momentum(m["status"], text=word) if kind == "challenge" else status_word(m)
        body.append(f'<p>{mark}</p><p>{esc(m["rationale"])}</p>')
        if kind == "milestone" and (e := _eta(m)) and e["assumes"]:
            body.append(f'<p class="mute">* The forecast assumes that {esc(e["assumes"])}</p>')
    else:
        body.append('<p class="mute">Not yet assessed.</p>')
    pre = [t for m_id in item.get("precursors") or [] for t in db.execute(
        "SELECT * FROM latest_kpi WHERE section=? AND metric=? AND NOT retired", (sec, m_id))]
    if pre:   # the milestone's precursor ladder: the best achieved so far (a record series
        # without values: no qualifying case recorded, which is not proof that none exists)
        body.append('<h4>Closest so far</h4><div class="tiles">'
                    + "".join(kpi_tile(db, t, empty="none documented yet") for t in pre) + "</div>")
    folds = ""
    if item.get("details"):
        folds += fold("Exact criteria" if kind == "milestone" else "More detail",
                      '<ul class="md">' + "".join(f"<li>{md_inline(d)}</li>" for d in item["details"]) + "</ul>")
    folds += (assessment_html(m) if assessed else "") + evidence_fold(db, sec, topic, m, succ)
    st = m["status"] if assessed else "none"
    return (f'<li class="e-{esc(st)}"><details><summary>{head}<i class="chev"></i></summary>'
            f'<div class="op" id="t-{esc(sec)}-{esc(kind)}-{esc(item["slug"])}">{"".join(body)}<div>{folds}</div></div></details></li>')


def kpi_about_html(db, sec: str, about, tiles: dict, definition: str = "") -> tuple[str, set[str]]:
    """framework.yaml kpi_about: markdown, or {summary, sections: [{title?, text?, chart?, metrics?, fold?}]}
    (a chart id of views/kpi_charts.py; metrics = tiles shown with the section), opened by the
    KPI's framework definition. Every titled section folds. Returns the folded explainer and
    the metrics it placed."""
    if not about and not definition:
        return "", set()
    if isinstance(about, str):
        about = {"sections": [{"text": about}]}
    placed: set[str] = set()
    as_of = D(db.execute("SELECT value FROM build_info WHERE key='as_of'").fetchone()[0])
    body = [f"<p>{md_inline(definition)}</p>"] if definition else []
    for part in (about or {}).get("sections") or []:
        part_body = [md_block(part.get("text"))]
        if (ch := part.get("chart")) and ch in kpi_charts.CHARTS:
            part_body.append(kpi_charts.CHARTS[ch](db, as_of))
        ts = [tiles[m] for m in part.get("metrics") or [] if m in tiles]
        placed |= {t["metric"] for t in ts}
        if ts:
            part_body.append('<div class="tiles">' + "".join(kpi_tile(db, t) for t in ts) + "</div>")
        body.append(fold(md_inline(part["title"]), "".join(part_body)) if part.get("title") else "".join(part_body))
    return fold("What exactly we measure", "".join(body)), placed


def kpi_block(db, sec: str, s: sqlite3.Row, ms: list, succ, fsec: dict | None = None) -> str:
    """The KPI: its latest value, the verdict on its pace, its history. One fold holds the rest:
    why the verdict, the precise definition and how the KPI is built, a counting KPI's cases, how
    it was judged, the evidence and the section's other metrics."""
    fsec = fsec or {}
    tiles = db.execute("SELECT * FROM latest_kpi WHERE section=? AND NOT retired "
                       "ORDER BY required DESC, metric", (sec,)).fetchall()
    km = next((m for m in ms if m["kind"] == "kpi"), None)
    assessed = bool(km and km["assessment_id"])
    t = headline_metric(db, sec)
    about, placed = kpi_about_html(db, sec, fsec.get("kpi_about"), {x["metric"]: x for x in tiles}, s["kpi"])
    # precursor series are shown with their milestone (topic_li)
    placed |= {p for it in fsec.get("milestones") or [] for p in it.get("precursors") or []}
    rest = label_order(sec, [x for x in tiles if x["metric"] not in placed])
    word, why = verdict(km["label"]) if assessed else ("", "")
    has = t is not None and t["obs"] is not None
    measure = kpi_measure(sec, t) or plain_text(s["kpi"])
    if has:
        v, u = show_value(t["value_text"], t["unit"], t["metric"])
        num = f'<div class="kv">{value_html(v, u)}</div>'
        when = f'{esc(fmt_period(t["obs"]))} · {source_links(t["metric"], t["source"])}'
        if t["overdue"]:
            when += f' · update overdue since {esc(fmt_date(t["next_expected"]))}'
        when += exception_badge(t["verification"])
        if not t["required"]:
            when += " · not the official KPI in this period"
        num += f'<div class="mute small">{when}</div>'
    else:
        num = f'<div class="kv no">{esc(copy(sec, "no_value", "Not measured yet"))}</div>'
    if why and has and t["known_at"] > km["made_at"]:  # its figures can predate the number above
        why += f" (as of {fmt_date(km['made_at'])})"
    # an unassessed KPI without a value has said it all in its "no value" line
    status = f'<p class="ks">{status_word(km)}{". " + esc(why) if why else ""}</p>' if has or not assessed or km["status"] != "unknown" else ""
    chart = ""
    if has:
        pts, kind = spark_points(db, t)
        # the series can be coarser than the headline and end before it: then its end values would
        # contradict the number next to it
        chart = sparkline(pts, kind, w=440, h=120, pad=5, ends=bool(pts) and pts[-1][1] == t["value"], fmt=metric_fmt(t))
    title = f"Why “{esc(word)}”, and how we measure it" if assessed and km["status"] != "unknown" else "How we measure it"
    detail = "".join([
        f'<p>{esc(km["rationale"])}</p>' if assessed else "", about, cases_html(db, sec),
        assessment_html(km) if assessed else "", evidence_fold(db, sec, "kpi", km, succ),
        fold(f"All the numbers we follow here: {len(rest)}", metric_rows(db, rest))
        if rest else ""])
    return (f'<div class="kpi{"" if chart else " solo"}"><div><div class="kn">{esc(measure)}</div>{num}{status}</div>{chart}</div>'
            + f'<details class="fold"><summary>{title}</summary><div class="in" id="t-{esc(sec)}-kpi">{detail}</div></details>')


def kpi_measure(sec: str, t: sqlite3.Row | None) -> str:
    """What the KPI's number is, in plain words (site-copy.yaml); a metric that is not the
    official KPI (yet) goes by its own name."""
    if t is not None and not t["required"]:
        return metric_label(sec, t["metric"], t["definition"])
    return copy(sec, "measure") or (metric_label(sec, t["metric"], t["definition"]) if t is not None else "")


def metric_fmt(t: sqlite3.Row):
    """value -> the metric's display text with its unit (a chart's labels)."""
    def f(x: float) -> str:
        v, u = show_value(f"{x:.6g}", t["unit"], t["metric"])
        return f"{v}{'' if u.startswith('/') or u == '%' else ' '}{u}"
    return f


def headline_metric(db, sec: str) -> sqlite3.Row | None:
    """The metric whose number stands for the KPI: a required one (with data first), else one
    that becomes required later."""
    return db.execute("SELECT k.* FROM latest_kpi k JOIN metrics m USING (section, metric) WHERE k.section=? "
                      "AND NOT k.retired AND (k.required OR COALESCE(m.required_from, '') != '') "
                      "ORDER BY k.required DESC, k.obs IS NULL, k.metric", (sec,)).fetchone()


def cases_html(db, sec: str) -> str:
    """The deployment cases a counting KPI counts (ledger.deployment_roster over the effective
    events as of the build), one row each: the case for counting it, the deployments at work
    first, then those since reported ended or disputed (greyed, with that later report).
    Empty without any."""
    evs = [{"id": r["id"], "published": r["published"], "deployment": json.loads(r["deployment"])}
           for r in db.execute("SELECT id, published, deployment FROM events WHERE section=? AND effective "
                               "AND deployment IS NOT NULL", (sec,))]
    cases, _ = ledger.deployment_roster(evs)
    cases = [c for c in cases if c["since"]]   # documented working at least once
    if not cases:
        return ""
    at_work = [c for c in cases if c["counted"]]
    other = [c for c in cases if not c["counted"]]
    makers: dict[str, int] = {}
    for c in cases:
        k = ledger._deploy_key(c)[0]
        makers[k] = makers.get(k, 0) + 1
    rows = []
    for c in at_work + other:
        plat = esc(c["platform"]) + (f' <span class="mute">({esc(c["form"])})</span>' if c["form"] else "")
        n_other = makers[ledger._deploy_key(c)[0]] - 1
        if n_other:
            plat += f' <span class="mute">· also at {n_other} other customer{"" if n_other == 1 else "s"}</span>'
        job = esc(c["job"])
        for u in c["updates"]:   # later reports: shown, never overwriting what the work was
            job += (f'<br><span class="mute small">{esc(u["status"])}, reported '
                    f'<a href="{ev_href(sec, u["event"])}">{esc(fmt_date(u["date"]))}</a>'
                    + (f': {esc(u["job"])}' if u["job"] and u["job"] != c["job"] else "") + "</span>")
        status = "at work" if c["counted"] else esc(c["status"])
        if c["counted"] and c["work_event"] != c["first_event"]:   # the latest report of it working
            status = f'<a href="{ev_href(sec, c["work_event"])}">{status}</a>'
        rows.append(
            f'<tr{"" if c["counted"] else " class=mute"}><td><a href="{ev_href(sec, c["first_event"])}">'
            f'{esc(fmt_date(c["since"]))}</a></td><td><b>{esc(c["maker"])}</b><br>{plat}</td>'
            f'<td>{esc(c["customer"])}' + (f'<br><span class="mute">{esc(c["site"])}</span>' if c["site"] else "")
            + f'</td><td>{job}</td><td>{esc(c["robots"] or "—")}</td>'
            f'<td class="small">“{esc(c["autonomy"] or "")}”</td><td>{status}</td></tr>')
    more = f' <span class="mute">(and {len(other)} since reported ended or disputed)</span>' if other else ""
    return (f'<details class="fold"><summary><span>The deployments we count: {len(at_work)}{more}</span></summary><div class="in"><div class="scroll">'
            '<table class="cases"><tr><th>Since</th><th>Maker · platform</th><th>Customer</th><th>Job</th>'
            '<th>Robots</th><th>Autonomy, as reported</th><th>Status</th></tr>' + "".join(rows) + "</table></div></div></details>")


SECTION_NEWS = 5  # an endeavor's latest news; the rest is in the event log
RECENT_DAYS = 90  # a major event this fresh comes before newer smaller ones


def indicators(db, sec: str, inputs: bool = False) -> list[sqlite3.Row]:
    """A section's tracked metrics in registry order (metrics/<section>.csv), retired ones out;
    without the series that only feed another indicator (metric-labels.yaml _inputs), or
    (inputs) only those."""
    rows = db.execute("SELECT * FROM latest_kpi WHERE section=? AND NOT retired ORDER BY rowid", (sec,)).fetchall()
    return [t for t in rows if (t["metric"] in METRIC_INPUTS.get(sec, [])) == inputs]


def major_events(db, sec: str, by: str = "date_end") -> list[sqlite3.Row]:
    """A section's significance-3 events, newest first (by: date_end, the event's date, or known_at,
    its publication)."""
    order = {"date_end": "date_end DESC, known_at DESC", "known_at": "known_at DESC, date_end DESC"}[by]
    return db.execute(f"SELECT * FROM current_events WHERE section=? AND significance=3 ORDER BY {order}, id DESC",
                      (sec,)).fetchall()


def metric_rows(db, ts: list) -> str:
    """Metrics side by side, a row each on one grid: name, series, latest value, its period and source."""
    out = []
    for k in ts:
        name = (f'<span title="{esc(k["metric"])}: {esc(k["definition"])}">'
                f'{esc(metric_label(k["section"], k["metric"], k["definition"]))}</span>')
        if k["obs"] is None:
            out.append(f'<li class="mr"><div>{name}</div><span></span><span class="rv mute">no data yet</span><span></span></li>')
            continue
        v, u = show_value(k["value_text"], k["unit"], k["metric"])
        extra = ladder_html(k["value_text"], k["metric"])
        if k["year_ago_obs"] is not None and k["unit"] != "doublings":  # like for like (see kpi_tile)
            extra += f'<div class="d">{_arrow(k["year_ago_change_text"])} vs {esc(fmt_period(k["year_ago_obs"]))}</div>'
        if k["overdue"]:
            extra += f'<div class="d">update overdue since {esc(fmt_date(k["next_expected"]))}</div>'
        out.append(f'<li class="mr"><div>{name}{extra}</div>'
                   f'<span class="rs">{sparkline(*spark_points(db, k), w=112, h=28, pad=3, axis="", hover=False)}</span>'
                   f'<span class="rv">{value_html(v, u)}</span><span class="mute small">'
                   f'<span title="published {esc(k["known_at"])}">{esc(fmt_period(k["obs"]))}</span> · '
                   f'{source_links(k["metric"], k["source"])}{exception_badge(k["verification"])}</span></li>')
    return f'<ul class="mrs">{"".join(out)}</ul>'


def supplemental_html(db, sec: str) -> str:
    """A section with no KPI, milestones or challenges (a supplemental one): the indicators we
    follow there (registry metrics, none of them a KPI)."""
    tiles, inputs = indicators(db, sec), indicators(db, sec, inputs=True)
    out = []
    if tiles:
        out.append('<div class="hd"><h2>Numbers we follow</h2></div>' + metric_rows(db, tiles))
    if inputs:
        out.append(fold(f"The {len(inputs)} series behind them", metric_rows(db, inputs)))
    return "".join(out)


def section_html(db: sqlite3.Connection, s: sqlite3.Row, fsec: dict | None = None, covered: bool = True,
                 crumb: str = "") -> str:
    """One section's view: KPI, milestones, challenges, latest news. crumb: what stands above
    the title (the endeavor it is a part of, with its other parts)."""
    sec = s["section"]
    fsec = fsec or {}
    ms = db.execute("SELECT * FROM milestone_status WHERE section=? ORDER BY ord", (sec,)).fetchall()
    by_topic = {m["target"]: m for m in ms}
    # superseded id -> its effective successor (follow chains), so links always land on a shown event
    succ = dict(db.execute("SELECT id, superseded_by FROM events WHERE section=? AND NOT effective", (sec,)).fetchall())
    as_of = D(db.execute("SELECT value FROM build_info WHERE key='as_of'").fetchone()[0])
    now = as_of.year + (as_of.timetuple().tm_yday - .5) / 365.25
    out = [f'<section class="pane" id="{esc(sec)}">{crumb}<h1>{icon(sec)} {esc(s["title"])}</h1>']
    out.append(lead(sec))
    if not covered:
        out.append('<div class="note">Not covered by this period\'s bulletins: shown is the ledger '
                   'as of the cutoff, for reference.</div>')
    if fsec.get("intro"):
        out.append(fold("Why it matters", md_block(fsec["intro"])))
    if s["kpi"]:
        out.append(kpi_block(db, sec, s, ms, succ, fsec))
    elif not (fsec.get("milestones") or fsec.get("challenges")):
        out.append(supplemental_html(db, sec))
    if items := fsec.get("milestones") or []:
        seq = sequential(fsec)
        axis = any(_eta(m) or _achieved(m) for it in items for m in [by_topic.get(f"milestone:{it['slug']}")])
        lis = "".join(topic_li(db, sec, it, by_topic.get(f"milestone:{it['slug']}"), "milestone", succ, now, axis)
                      for it in (items if seq else eta_order(items, by_topic)))
        hint = "in the order we expect them" if seq else "soonest first" if axis else ""
        hint += '<span class="wide">; the bar is the 80% range</span>' if axis else ""
        out.append(f'<div class="hd"><h2>Milestones</h2><span class="mute">{hint}</span></div>'
                   + (f'{eta_axis(now)}<ul class="tl">' if axis else '<ul class="tl ch">') + f"{lis}</ul>")
    if items := fsec.get("challenges") or []:
        title, _, aside = (fsec.get("challenges_heading") or "Open challenges").replace("Major Open Challenges", "Open challenges").partition(" (")
        lis = "".join(topic_li(db, sec, it, by_topic.get(f"challenge:{it['slug']}"), "challenge", succ, now) for it in items)
        out.append(f'<div class="hd"><h2>{md_inline(title)}</h2><span class="mute">{md_inline(aside.rstrip(")")) + "; " if aside else ""}'
                   f'progress over the last 12 months</span></div><ul class="tl ch">{lis}</ul>')
    out.append(section_news(db, sec))
    return "".join(out) + "</section>"


def lead(key: str) -> str:
    q = copy(key, "question")
    return f'<p class="lead">{esc(q)}</p>' if q else ""


def section_news(db, sec: str) -> str:
    """A section's latest news, SECTION_NEWS lines, and the link to its event log: the major events of
    the last RECENT_DAYS days, topped up with the newest notable (then minor) ones."""
    n, as_of = db.execute("SELECT COUNT(*), (SELECT value FROM build_info WHERE key='as_of') FROM current_events "
                          "WHERE section=?", (sec,)).fetchone()
    if not n:
        return ""
    since = (D(as_of) - dt.timedelta(days=RECENT_DAYS)).isoformat()
    evs = db.execute("SELECT * FROM current_events WHERE section=? ORDER BY significance = 3 AND known_at >= ? DESC, "
                     "significance >= 2 DESC, known_at DESC, date_end DESC, id DESC LIMIT ?", (sec, since, SECTION_NEWS)).fetchall()
    evs = sorted(evs, key=lambda e: (e["date_end"] or "", e["known_at"], e["id"]), reverse=True)
    return (f'<div class="hd"><h2>Latest news</h2><a href="{esc(log_page(sec))}">All {events_n(n)}</a></div>'
            f'<ul>{"".join(ref_li(e, limit=170, kind=True) for e in evs)}</ul>')


def framework_sections(fw: dict) -> list[str]:
    """The sections a framework lists (a period's frozen one may lack some): those with a view."""
    return [fs["id"] for e in fw["endeavors"] for fs in (e["sections"] if "sections" in e else [e])]


def event_log_html(db: sqlite3.Connection, s: sqlite3.Row, as_of: dt.date, fw: dict,
                   period: str | None, home: str = "index.html") -> str:
    """A section's event log: every effective event once (in full, with its anchor)
    under its first topic in framework order; under later topics a one-line link to it."""
    sec = s["section"]
    names = {r["topic"]: r["name"] for r in db.execute("SELECT topic, name FROM topics WHERE section=?", (sec,))}
    names.update({("ev", r[0]): (r[1], r[2]) for r in db.execute("SELECT id, date, COALESCE(headline, claim) FROM events WHERE section=?",
                                                                 (sec,))})
    succ = dict(db.execute("SELECT id, superseded_by FROM events WHERE section=? AND NOT effective", (sec,)).fetchall())
    topics = db.execute("SELECT topic, name FROM topics WHERE section=? ORDER BY ord", (sec,)).fetchall()
    # the front page's grouping: no KPI line -> its kpi-tagged events are under no current topic
    groups = [(t["topic"], t["name"], topic_events(db, sec, t["topic"])) for t in topics
              if t["topic"] != "kpi" or s["kpi"]]
    listed = {e["id"] for _, _, evs in groups for e in evs}
    evs = db.execute("SELECT * FROM current_events WHERE section=? "
                     "ORDER BY date_end DESC, known_at DESC, id DESC", (sec,)).fetchall()
    groups.append(("other", "Under no current topic", [e for e in evs if e["id"] not in listed]))
    shown: set[str] = set()
    body, toc = [], []
    for topic, name, tevs in groups:
        if not tevs:
            continue
        lis = []
        for e in tevs:
            if e["id"] in shown:
                lis.append(f'<li class="ev ref">{esc(e["date"])} · <a href="#ev-{esc(sec)}-{esc(e["id"])}">'
                           f'{esc(headline(e))}</a></li>')
            else:
                lis.append(event_li(e, names, succ, anchor=True))
                shown.add(e["id"])
        aid = topic_anchor(topic)
        toc.append(f'<a href="#{esc(aid)}">{md_inline(name)} ({len(tevs)})</a>')
        body.append(f'<h3 id="{esc(aid)}">{md_inline(name)} ({len(tevs)})</h3><ul>{"".join(lis)}</ul>')
    title = f'{fw["title"]}{f" — {period}" if period else ""}: {s["title"]}, event log'
    when = f"as of {esc(fmt_date(as_of))}" + (f" (period {esc(period)})" if period else "")
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{esc(title)} (as of {esc(as_of)})</title><style>{CSS}</style></head><body class=\"log\">"
            f'<header class="top"><nav><a class="brand" href="{esc(home)}">{esc(fw["title"])}</a>'
            + (f'<a href="{esc(home)}#{esc(sec)}">← {esc(s["title"])}</a>' if sec in framework_sections(fw) else "")
            + '</nav></header><main>'
            f'<h1>{esc(s["title"])}: all events</h1><p class="lead">{events_n(len(evs))} {when}, newest first within each topic.</p>'
            f'<div class="jump">{"".join(toc)}</div><section id="{esc(sec)}">{"".join(body)}</section>'
            "</main></body></html>\n")


def pages(as_of: dt.date, fw: dict | None = None, period: str | None = None,
          covered: set[str] | None = None, note: str = "", periods: list[str] = (),
          home: str = "index.html") -> dict[str, str]:
    """The published pages by file name: `home` (the dashboard: the framework, what we
    track and why, with the ledger's state as of `as_of`) and one event log per section
    with events (log_page). period: period pages (frozen at its cutoff, `covered` =
    sections with a bulletin); periods: period pages to link from the live page."""
    fw = fw or ledger.framework()
    db = sqlite3.connect(":memory:")
    try:
        build_db(db, as_of, fw)
        db.row_factory = sqlite3.Row
        out = {home: _dashboard_html(db, as_of, fw, period, covered, note, periods)}
        for s in db.execute("SELECT * FROM sections ORDER BY ord").fetchall():
            if db.execute("SELECT 1 FROM current_events WHERE section=?", (s["section"],)).fetchone():
                out[log_page(s["section"])] = event_log_html(db, s, as_of, fw, period, home)
        return out
    finally:
        db.close()


def dashboard(as_of: dt.date, fw: dict | None = None, period: str | None = None,
              covered: set[str] | None = None, note: str = "", periods: list[str] = ()) -> str:
    """The front page alone (pages()[PAGE])."""
    return pages(as_of, fw, period, covered, note, periods)[PAGE]


def prune_logs(out_dir: str, keep) -> None:
    """Drop event logs (events-*.html) not in `keep` from a directory this module owns
    (the site root, a period dir), e.g. of a section with no events any more."""
    for name in os.listdir(out_dir):
        if re.fullmatch(r"events-.+\.html", name) and name not in keep:
            os.remove(os.path.join(out_dir, name))


def write_pages(out_dir: str, pgs: dict[str, str], prune: bool = False) -> list[str]:
    """Write rendered pages (each replaced atomically); prune: out_dir is ours (site
    root, period dir), drop stale event logs there."""
    os.makedirs(out_dir, exist_ok=True)
    written = []
    for name, page in pgs.items():
        p = os.path.join(out_dir, name)
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            f.write(page)
        os.replace(p + ".tmp", p)
        written.append(p)
    if prune:
        prune_logs(out_dir, pgs)
    return written


ICONS = {"robots-software": "💻", "robots-hardware": "🦾", "rockets": "🚀", "fusion": "⚡", "health": "🧬",
         "climate": "🌍", "exobrain": "🧠", "knowledge-beyond": "🔭", "society-cohesion": "🤝", "robots-and-automation": "🤖"}
STREAM_N = 100  # events in the news view (+ the status changes over the same span)
HOME_NEWS = 5   # the home page's latest news, one per section


def icon(key: str) -> str:
    return f'<span class="ic" aria-hidden="true">{ICONS.get(key, "◆")}</span>'


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def plain_md(text) -> str:
    """Markdown inline -> escaped plain text (for places that must not contain links)."""
    return esc(plain_text(text))


def board_row(db, sec: str, title: str, part_of: str = "") -> str:
    """A section on the home page's scoreboard: its name (part_of: the endeavor it is a part of), what is
    measured, its history, the latest value and the verdict."""
    t = headline_metric(db, sec)
    km = db.execute("SELECT * FROM milestone_status WHERE section=? AND kind='kpi'", (sec,)).fetchone()
    val, spark = '<span class="mute">—</span>', ""
    if t is not None and t["obs"] is not None:
        v, u = show_value(t["value_text"], t["unit"], t["metric"])
        val = (f'<span title="{esc(fmt_period(t["obs"]))}">{value_html(v, u)}</span>'
               + exception_badge(t["verification"]))
        spark = sparkline(*spark_points(db, t), w=112, h=32, pad=3, axis="", hover=False)
    sub = f"<small>{esc(part_of)}</small>" if part_of else ""
    return (f'<a class="row" href="#{esc(sec)}"><span class="rn">{icon(sec)}<span>{esc(title)}{sub}</span></span>'
            f'<span class="rm">{esc(kpi_measure(sec, t))}</span><span class="rs">{spark}</span>'
            f'<span class="rv">{val}</span><span class="rp">{status_word(km)}</span></a>')


def next_milestones(db, fsecs: list[dict]) -> str:
    """Each section's soonest milestone still ahead, soonest first."""
    rows = []
    for fs in fsecs:
        by = {m["target"]: m for m in db.execute("SELECT * FROM milestone_status WHERE section=?", (fs["id"],))}
        ahead = [(e["p50"], it, "*" if e["assumes"] else "") for it in fs.get("milestones") or []
                 for m in [by.get(f"milestone:{it['slug']}")] if (e := _eta(m)) and not _achieved(m)
                 and e["p50"] is not None and e["p50"] <= 2100]
        if ahead:
            y, it, star = min(ahead, key=lambda x: x[0])
            rows.append((y, f'<li><a class="ln yr" href="#t-{esc(fs["id"])}-milestone-{esc(it["slug"])}"><span>~{y}{star}</span>'
                            f'<span>{esc(gloss(fs["id"], "milestone", it))}</span>{sec_badge(fs["id"], fs["title"])}</a></li>'))
    return "".join(li for _, li in sorted(rows, key=lambda r: r[0]))


def status_changes(db: sqlite3.Connection, since: str) -> list[dict]:
    """Assessments that changed a target's status (or first assessed it), made on/after `since`.
    Same-day flips collapse to the day's final status (a re-assessment that ends where it began
    is not a change)."""
    names = {(r[0], r[1]): (r[2], r[3]) for r in db.execute("SELECT section, topic, name, kind FROM topics")}
    rows = db.execute("SELECT section, target, status, label, made_at FROM assessments "
                      "ORDER BY section, target, made_at, line").fetchall()
    days: dict[tuple, dict] = {}
    for r in rows:  # the status at the end of each day
        days.setdefault((r["section"], r["target"]), {})[r["made_at"]] = r
    out = []
    for (sec, target), byday in days.items():
        prev = None
        for day in sorted(byday):
            r = byday[day]
            if r["status"] != prev and day >= since:
                name, kind = names.get((sec, target), (target, None))
                out.append({"section": sec, "target": target, "name": name, "kind": kind, "day": day,
                            "prev": prev, "status": r["status"], "label": r["label"]})
            prev = r["status"]
    return out


def news_items(db: sqlite3.Connection, where: dict[str, str]) -> tuple[list[dict], str]:
    """The STREAM_N latest events by the date they became known, the real status changes of the same
    span (all of them while there are fewer events) and each section's latest major event,
    newest first; and that span's start. A first
    assessment is our bookkeeping, not news. where: section -> its title, for the
    sections with a view only (a period's frozen framework may lack some), so every link lands."""
    secs = list(where)
    evs = db.execute(f"SELECT * FROM current_events WHERE section IN ({','.join('?' * len(secs))}) "
                     "ORDER BY known_at DESC, significance DESC, date_end DESC, id DESC LIMIT ?",
                     (*secs, STREAM_N)).fetchall()
    since = evs[-1]["known_at"] if len(evs) == STREAM_N else ""
    have = {(e["section"], e["id"]) for e in evs}
    major = [e for sec in secs for e in major_events(db, sec, "known_at")[:1]] if since else []
    evs += [e for e in major if (e["section"], e["id"]) not in have]
    items = [{"day": c["day"], "sec": c["section"], "sig": None, "change": c}
             for c in status_changes(db, since) if c["section"] in where and c["prev"]]
    items += [{"day": e["known_at"], "sec": e["section"], "sig": int(e["significance"] or 0), "event": e} for e in evs]
    return sorted(items, key=lambda i: (i["day"], i["sig"] or 0), reverse=True), since  # a day: major first, status changes last


def news_text(i: dict, anchors: set[str], limit: int = 120) -> tuple[str, str]:
    """(link, HTML text) of a news item."""
    if e := i.get("event"):
        return ev_href(i["sec"], e["id"]), esc(headline(e, limit)) + exception_badge(e["verification_status"])
    c = i["change"]
    a = f't-{i["sec"]}-{c["target"].replace(":", "-")}'
    word, why = verdict(c["label"])
    now = momentum(c["status"], text=word) if c["kind"] == "challenge" else status_word({"assessment_id": 1, **c})
    rank = ("red", "yellow", "green", "achieved")
    way = ("" if c["prev"] not in rank or c["status"] not in rank else
           "up" if rank.index(c["status"]) > rank.index(c["prev"]) else "down")
    return ("#" + (a if a in anchors else i["sec"]),
            f'<b>{plain_md(c["name"])}</b> {"moves " + way + " to" if way else "is now"} {now} {esc(why)}')


def latest_news(db, where: dict, anchors: set[str]) -> str:
    """The home page's news: the newest major event of each section, HOME_NEWS at most."""
    evs = sorted((e for sec in where for e in major_events(db, sec, "known_at")[:1]),
                 key=lambda e: e["known_at"], reverse=True)
    out = []
    for e in evs[:HOME_NEWS]:
        href, text = news_text({"sec": e["section"], "event": e}, anchors, 100)
        d = D(e["known_at"])
        out.append(f'<li><a class="ln" href="{esc(href)}"><span>{d.day} {MON[d.month - 1]}</span><span>{text}</span>'
                   f'{sec_badge(e["section"], where[e["section"]])}</a></li>')
    return "".join(out)


def stream_html(items: list[dict], since: str, where: dict[str, str], anchors: set[str]) -> str:
    """The news view: major events and status changes by day, each with its endeavor and kind; chips
    filter by endeavor and a checkbox adds the smaller news (pure CSS, stream_css)."""
    if not items:
        return '<div class="pane stream" id="news"><h1>News</h1><p class="mute">No events yet.</p></div>'
    out = []
    for day, group in itertools.groupby(items, key=lambda i: i["day"]):
        lis = []
        for i in group:
            href, text = news_text(i, anchors)
            cls = "chg" if i["sig"] is None else f'sig{i["sig"]}'
            tag = kind_badge(i["event"]["kind"]) if "event" in i else '<span class="kd">Status</span>'
            lis.append(f'<li class="si {cls} x-{esc(i["sec"])}"><a href="{esc(href)}">{sec_badge(i["sec"], where[i["sec"]])}'
                       f'<span class="nt">{text}</span>{tag}</a></li>')
        out.append(f'<li class="dg"><h3>{esc(fmt_date(day))}</h3><ul>{"".join(lis)}</ul></li>')
    chip = lambda i, label, on="": f'<label><input type="radio" name="ft" id="ft-{esc(i)}"{on}><span>{label}</span></label>'
    have = [s for s in where if any(i["sec"] == s for i in items)]
    flt = (f'<div class="flt" role="group" aria-label="Show news of">{chip("any", "All", " checked")}'
           + "".join(chip(s, f"{icon(s)}{esc(short(s, where[s]))}") for s in have) + "</div>")
    older = " · ".join(f'<a href="{esc(log_page(s))}">{esc(short(s, t))}</a>' for s, t in where.items()
                       if any(i["sec"] == s and i.get("event") for i in items))
    return (f'<div class="pane stream" id="news"><h1>News</h1>{flt}'
            '<div class="sf"><label><input type="checkbox" id="f-all">Include smaller news</label></div>'
            f'<ul>{"".join(out)}</ul>'
            + (f'<p class="mute small older">Older news, by topic: {older}</p>' if older else "") + "</div>")


def view_css(keys: list[str], secs: list[str]) -> str:
    """Per-view rules (pure CSS): the top bar marks the current view (keys); the news view's chips
    keep one section's items (secs), and only days that have some."""
    on = ",".join(f'body:has(#{k}:target,#{k} :target) .top a[href="#{k}"]' for k in keys)
    off = ",".join(f".stream:has(#ft-{x}:checked) .si:not(.x-{x}),.stream:has(#ft-{x}:checked) .dg:not(:has(.x-{x})),"
                   f".stream:has(#ft-{x}:checked):not(:has(#f-all:checked)) .dg:not(:has(.x-{x}:is(.sig3,.chg)))" for x in secs)
    return ("@supports selector(:has(a)){" + on + "{color:var(--ink);border-color:var(--acc)}"
            + (off + "{display:none}" if off else "") + "}")


def about_html(fw: dict, stats: str, gaps: str, periods: str, live: bool) -> str:
    """The About view: why the site exists, how to read it, the data behind it."""
    key = "".join(f"<dt>{dot(st)}{esc(w)}</dt><dd>{esc(d)}</dd>" for st, w, d in (
        ("green", "On track", "a KPI moves at the pace its goal needs, or faster; a milestone is expected within 5 years, along a path with evidence behind it"),
        ("yellow", "Behind pace, Progressing", "a KPI moves, but too slowly; a milestone is expected within 10 years"),
        ("red", "Stalled, Regressing, Distant", "a KPI stalls or moves the wrong way; a milestone is further off than that, or its path is blocked"),
        ("achieved", "Achieved", "a milestone has been met"),
        ("unknown", "Unassessed", "too little evidence to judge")))
    mom = "".join(f"<dt>{momentum(st, text=w)}</dt><dd>{esc(d)}</dd>" for st, w, d in (
        ("green", "Advancing", "a real step forward"), ("yellow", "Inching", "only small steps"),
        ("red", "Stalled, Setback", "no real headway, or setbacks outweigh it")))
    return (f'<div class="pane" id="about"><h1>About</h1><div class="prose">{md_block(fw["manifesto"])}</div>'
            '<div class="hd"><h2>How to read it</h2></div><div class="prose">'
            "<p>Each endeavor has a <b>KPI</b>, the number we watch (Robots and Automation has two, for AI and for robots); <b>milestones</b>, "
            "events that anyone could check; and <b>open challenges</b>, the problems in the way. A KPI is judged by its "
            "pace, not its level: a good number that has stopped improving counts as stalled.</p>"
            "<p>AI agents gather the news, check it against its sources, and make the judgments and forecasts by a "
            '<a href="https://github.com/pasky/grand-endeavors/blob/main/gather/RUBRIC.md">written rubric</a>.</p>'
            f'<dl class="key">{key}</dl>'
            "<p>A milestone's year is our median forecast: we think it as likely to come earlier as later. "
            "Its bar spans the years we give an 80% chance. Where even the median lies beyond 2100, we give the chance "
            "that it happens by then. A bar that runs into the 2100+ zone means late or never. An asterisk marks a forecast "
            "that rests on an assumption, given when you open it.</p><p>A challenge is judged by what happened in the last 12 months, "
            f'not by how close it is to being solved.</p><dl class="key">{mom}</dl>'
            "<p>Every event links to its sources and has been checked against them. The exception is marked "
            f'{badge("legacy")}: entries from our 2025 pilot report that we have not checked yet.</p></div>'
            f'<div class="hd"><h2>Data</h2></div><div class="prose">{stats}'
            '<p><a href="https://github.com/pasky/grand-endeavors-data">Source data</a> · '
            '<a href="https://github.com/pasky/grand-endeavors">Code and definitions</a>'
            + (' · <a href="ledger.sqlite">SQLite database</a>' if live else "") + f"</p>{periods}</div>{gaps}</div>")


def _dashboard_html(db: sqlite3.Connection, as_of: dt.date, fw: dict, period: str | None,
                    covered: set[str] | None, note: str, periods: list[str]) -> str:
    """The front page: home (scoreboard, next milestones, latest news), one view per endeavor,
    News and About; one view shows at a time (:target)."""
    secs = {r["section"]: r for r in db.execute("SELECT * FROM sections ORDER BY ord")}
    one = lambda q: db.execute(q).fetchone()[0]
    cov = lambda s: covered is None or s in covered
    panes, rows, also, nav, main_secs = [], [], [], [], []
    where: dict[str, str] = {}  # section -> its title
    for e in fw["endeavors"]:
        parts = [fs for fs in (e["sections"] if "sections" in e else [e]) if fs["id"] in secs]
        supp = e.get("supplemental")
        group = e["title"] if "sections" in e and not supp else ""  # one endeavor in several parts: AI, Robots
        for n, fs in enumerate(parts):
            sec, crumb = fs["id"], ""
            if group:
                tabs = "".join(f'<a href="#{esc(p["id"])}"{" aria-current=page" if p is fs else ""}>{esc(p["title"])}</a>'
                               for p in parts)
                # the endeavor's own anchor leads to its first part
                crumb = (f'<div class="crumb"{f""" id="{esc(slug(group))}" """ if n == 0 else ""}><span>{esc(group)}</span>{tabs}</div>')
                fs = fs | {"intro": fs.get("intro") or e.get("intro")}
            panes.append(section_html(db, secs[sec], fs, covered=cov(sec), crumb=crumb))
            where[sec] = fs["title"]
            if supp:
                also.append(f'<a href="#{esc(sec)}"><b>{icon(sec)} {esc(fs["title"])}</b>'
                            f'<span class="mute">{esc(copy(sec, "question"))}</span></a>')
            else:
                rows.append(board_row(db, sec, fs["title"], group))
                main_secs.append(fs)
                nav.append((sec, short(sec, fs["title"])))
    anchors = set(re.findall(r' id="(t-[^"]+)"', "".join(panes)))
    items, since = news_items(db, where)

    title = fw["title"] + (f" — {period}" if period else "")
    ahead, news = next_milestones(db, main_secs), latest_news(db, where, anchors)
    home = (f'<div class="pane" id="intro"><div class="hero"><h1>{esc(title)}</h1>'
            f'<span class="mute">{esc(fmt_date(as_of))}</span></div>'
            f'<p class="lead">{md_inline(fw["tagline"])}</p>'
            f'<div class="board"><div class="row bh"><span></span><span>What we measure</span><span>Trend</span><span class="rv">Latest</span><span>Pace</span></div>{"".join(rows)}</div><div class="two">'
            + (f'<div><div class="hd"><h2>Next milestones</h2><span class="mute">our forecast</span></div><ul>{ahead}</ul></div>' if ahead else "")
            + (f'<div><div class="hd"><h2>Latest news</h2><a href="#news">All news</a></div><ul>{news}</ul></div>' if news else "")
            + "</div>" + (f'<div class="hd"><h2>Also watching</h2><span class="mute">outside the five endeavors</span></div><div class="also">{"".join(also)}</div>' if also else "")
            + "</div>")

    # a gap of a section without a view (a period's frozen framework may lack it) is listed, unlinked
    gaps = db.execute("SELECT g.*, m.definition FROM gaps g JOIN metrics m USING (section, metric)").fetchall()

    def gap(g) -> str:
        sec = g["section"]
        name = esc(secs[sec]["title"])
        return (f'<li>{f"""<a href="#{esc(sec)}">{name}</a>""" if sec in where else name}: '
                f'<span title="{esc(g["metric"])}">{esc(metric_label(sec, g["metric"], g["definition"]))}</span>'
                f'{" (a KPI metric)" if g["required"] else ""}, {esc(g["gap"])}</li>')
    gap_html = fold(f"Data gaps: {len(gaps)}", f'<ul class="md">{"".join(map(gap, gaps))}</ul>') if gaps else ""
    n_leg = one("SELECT COUNT(*) FROM current_events WHERE verification_status='legacy'")
    n_sup = one("SELECT COUNT(*) FROM events WHERE NOT effective")
    stats = (f'<p>{events_n(one("SELECT COUNT(*) FROM current_events"))}'
             + (f" ({n_leg} from the 2025 pilot report, not yet checked)" if n_leg else "")
             + f' and {one("SELECT COUNT(*) FROM current_obs")} data points.'
             + (f" Not shown: {events_n(n_sup, 'earlier ')} since corrected or replaced." if n_sup else "") + "</p>")
    per = ("<p>Earlier periods: " + " · ".join(f'<a href="{esc(p)}/">{esc(p)}</a>' for p in periods) + "</p>"
           if periods else "")
    nav_ids = [k for k, _ in nav] + ["news", "about"]
    bar = (f'<header class="top"><nav><a class="brand" href="#intro">{esc(fw["title"])}</a>'
           + "".join(f'<a href="#{esc(k)}">{esc(t)}</a>' for k, t in nav)
           + '<span class="sep"></span><a href="#news">News</a><a href="#about">About</a></nav></header>')
    banner = (f'<div class="note">Period page <b>{esc(period)}</b>: the ledger as of the period\'s cutoff '
              f'<b>{esc(as_of)}</b>, frozen. <a href="../">→ live dashboard</a></div>' if period else "")
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{esc(title)} (as of {esc(as_of)})</title><style>{CSS}{view_css(nav_ids, list(where))}</style>"
            f'</head><body class="site">{banner}'
            f'{f"<div class=note>{md_inline(note)}</div>" if note else ""}{bar}<main>{home}{"".join(panes)}'
            f"{stream_html(items, since, where, anchors)}{about_html(fw, stats, gap_html, per, not period)}</main>"
            f'<footer><span>As of {esc(fmt_date(as_of))}</span><a href="#about">How to read this, sources and data</a></footer>'
            "</body></html>\n")


# --- pages: live, period, site ------------------------------------------------------------
PAGE = "index.html"


def period_dirs() -> list[str]:
    """Period dirs in the data repo that have a frozen page (newest first by cutoff)."""
    out = []
    for d in sorted(os.listdir(ledger.DATA)) if os.path.isdir(ledger.DATA) else []:
        if os.path.isfile(os.path.join(ledger.DATA, d, PAGE)):
            try:
                out.append((ledger.cutoff(d.removeprefix("pilot-")), d))
            except ValueError:
                warn(f"{d}/{PAGE}: not a period dir name, not linked")
    return [d for _, d in sorted(out, reverse=True)]


def period_page(period_dir: str, note: str = "", force: bool = False) -> str:
    """Freeze <period-dir>/index.html: the dashboard as of the period's cutoff, with
    the framework of that period (<period-dir>/framework.yaml; copied from the
    mechanism repo on the first run, then kept). An existing page is frozen: it is
    replaced only with force (a regenerated one may differ, see views/EXPLORER.md;
    give it a note saying so). Returns the page path."""
    import shutil
    name = os.path.basename(os.path.normpath(period_dir))
    out = os.path.join(period_dir, PAGE)
    if os.path.exists(out) and not force:
        raise ValueError(f"{out} exists and is frozen (regenerate with --force, and a --note saying why)")
    cut = ledger.cutoff(name.removeprefix("pilot-"))
    fw_path = os.path.join(period_dir, "framework.yaml")
    if not os.path.exists(fw_path):
        shutil.copy(os.path.join(ledger.ROOT, "framework.yaml"), fw_path)
    fw = ledger.framework(period_dir)
    covered = {s for s in ledger.SECTIONS
               if os.path.isfile(p := os.path.join(period_dir, f"{s}.md")) and os.path.getsize(p) > 0}
    pgs = pages(cut, fw, period=name, covered=covered, note=note)  # render first, then replace atomically
    write_pages(period_dir, dict(sorted(pgs.items(), key=lambda kv: kv[0] == PAGE)), prune=True)  # index.html last
    return out


def site(out_dir: str, as_of: dt.date) -> list[str]:
    """The published directory: index.html + event logs (live), the frozen period pages
    (<period>/index.html + its event logs, copied from the data repo), ledger.sqlite +
    metadata.json, and dashboard.html redirecting to the old URL's successor."""
    import shutil
    os.makedirs(out_dir, exist_ok=True)
    periods = period_dirs()
    written = []
    for d in periods:
        os.makedirs(os.path.join(out_dir, d), exist_ok=True)
        frozen = [n for n in sorted(os.listdir(os.path.join(ledger.DATA, d)))
                  if n == PAGE or re.fullmatch(r"events-.+\.html", n)]
        for name in frozen:
            shutil.copy(os.path.join(ledger.DATA, d, name), os.path.join(out_dir, d, name))
            written.append(os.path.join(out_dir, d, name))
        prune_logs(os.path.join(out_dir, d), frozen)   # the published copy mirrors the data repo
    written += write_pages(out_dir, pages(as_of, periods=periods), prune=True)
    with open(os.path.join(out_dir, "dashboard.html"), "w", encoding="utf-8") as f:
        f.write('<!DOCTYPE html><meta charset="utf-8"><meta http-equiv="refresh" content="0; url=./">'
                '<title>Moved</title><a href="./">Grand Endeavors dashboard</a>\n')
    written.append(build(out_dir, as_of))
    return written


# --- CLI ----------------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build"); b.add_argument("--out", default=os.path.join(ledger.ROOT, "build"))
    d = sub.add_parser("dashboard"); d.add_argument("--out", default=os.path.join(ledger.ROOT, "build", PAGE))
    st = sub.add_parser("site"); st.add_argument("--out", default=os.path.join(ledger.ROOT, "build"))
    for p in (b, d, st):
        p.add_argument("--as-of", type=dt.date.fromisoformat, default=dt.date.today(), help="YYYY-MM-DD (default: today)")
    pp = sub.add_parser("period"); pp.add_argument("period_dir")
    pp.add_argument("--note", default="", help="a remark shown under the page header (Markdown)")
    pp.add_argument("--force", action="store_true", help="replace an existing (frozen) page")
    a = ap.parse_args()
    try:
        if a.cmd == "build":
            p = build(a.out, a.as_of)
            db = sqlite3.connect(p)
            counts = {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                      for t in ("current_events", "observations", "current_obs", "assessments", "metrics", "gaps")}
            counts["superseded_events"] = db.execute("SELECT COUNT(*) FROM events WHERE NOT effective").fetchone()[0]
            db.close()
            print(f"wrote {p} (+ metadata.json) as of {a.as_of}: {counts}")
        elif a.cmd == "dashboard":
            pgs = pages(a.as_of, periods=period_dirs(), home=os.path.basename(a.out))
            for p in write_pages(os.path.dirname(os.path.abspath(a.out)), pgs):
                print(f"wrote {p} as of {a.as_of}")
        elif a.cmd == "site":
            for p in site(a.out, a.as_of):
                print(f"wrote {p}")
        else:
            print(f"wrote {period_page(a.period_dir, a.note, a.force)}")
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
