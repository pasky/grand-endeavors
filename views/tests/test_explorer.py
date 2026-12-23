#!/usr/bin/env python3
# /// script
# dependencies = ["pyyaml"]
# ///
"""Regression tests for explore.py (SQLite build + static dashboard).

Run:  uv run views/tests/test_explorer.py      (stdlib, offline; builds a throwaway fixture ledger)
"""
import datetime as dt
import json
import os
import re
import sqlite3
import sys
import tempfile
from unittest import mock

VIEWS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [VIEWS, os.path.join(os.path.dirname(VIEWS), "core")]
import explore  # noqa: E402
import kpi  # noqa: E402
import ledger  # noqa: E402

FAILS = []
D = dt.date.fromisoformat


def case(name, cond):
    if not cond:
        FAILS.append(name)
    print(("ok   " if cond else "FAIL ") + name)


FRAMEWORK = """title: Five Grand Endeavors
tagline: Tracking humanity's progress.
manifesto: Science has a communication problem.
endeavors:
  - id: climate
    title: Climate and Environment
    intro: Fixing the past.
    kpi: Atmospheric CO₂ concentration (ppm) and 10-year trend (ppm/year)
    milestones:
      - {slug: the-bend, name: The Bend, description: Global emissions peak & decline.}
      - {slug: the-balance, name: The Balance, description: Net zero.}
    challenges:
      - {slug: permanent-removal, name: Permanent Removal, description: Durable carbon removal at gigaton scale.}
  - title: Supplemental
    supplemental: true
    sections:
      - {id: knowledge-beyond, title: The Knowledge Beyond, intro: Deep understanding.}
"""

REGISTRY = """metric,unit,cadence,release_lag_days,required_from,retired_after,definition
co2-monthly,ppm,monthly,7,pilot-26H1,,Monthly mean CO2 at a fixture station for tests
co2-trend,ppm/yr,annual,10,pilot-26H1,,Ten-year mean CO2 growth for the fixture tests
co2-never,ppm,monthly,7,pilot-26H1,,A required metric that was never observed at all
co2-old,ppm/yr,annual,,,pilot-2025,Retired decadal growth series kept only for history
horizon,minutes,irregular,,,,Task horizon with both dated (daily) and monthly obs labels
co2-nolag,ppm,annual,,,,"Annual series with no regular release (empty lag) "" onmouseover=""x"
"""

OBS = [
    # metric, obs, value, unit, published, verification
    ("co2-monthly", "2026-05", "428.10", "ppm", "2026-06-07", "verified"),
    ("co2-monthly", "2026-06", "429.00", "ppm", "2026-07-07", "verified"),
    ("co2-monthly", "2026-06", "429.25", "ppm", "2026-07-20", "corrected"),  # source revision
    ("co2-trend", "2025", "2.56", "ppm/yr", "2026-01-10", "verified"),
    ("co2-trend", "2024", "2.64", "ppm/yr", "2025-01-10", "legacy"),
    ("co2-old", "2020", "2.4", "ppm/yr", "2025-01-03", "legacy"),
    ("co2-monthly", "2026-09", "430.00", "ppm", "2026-09-05", "verified"),  # period still in progress
    ("co2-nolag", "2023", "1.0", "ppm", "2024-02-01", "verified"),
    ("co2-monthly", "2025-06", "426.00", "ppm", "2025-07-07", "verified"),  # year-ago comparison
    # precedence: a LATER-dated legacy row must not override the verified value
    ("co2-monthly", "2026-04", "427.80", "ppm", "2026-05-07", "verified"),
    ("co2-monthly", "2026-04", "427.9", "ppm", "2026-08-01", "legacy"),
    # mixed granularity: 3 daily obs + 1 monthly headline obs
    ("horizon", "2026-01-10", "30", "minutes", "2026-01-10", "collector"),
    ("horizon", "2026-03-05", "45", "minutes", "2026-03-05", "collector"),
    ("horizon", "2026-04-02", "60", "minutes", "2026-04-02", "collector"),
    ("horizon", "2026-04", "58", "minutes", "2026-05-01", "collector"),
]

EVENTS = [
    {"id": "2026-03-01-first-peak-claim", "date": "2026-03-01", "published": "2026-03-02",
     "published_basis": "source", "retrieved": "2026-03-05", "kind": "projection",
     "topics": ["milestone:the-bend"], "claim": "An agency projected that global fossil CO2 emissions peak in 2026.",
     "sources": [{"url": "https://example.org/a", "title": "Report A", "primary": True}],
     "significance": 2, "verification": {"status": "legacy"}, "collector": "backfill:test"},
    {"id": "2026-07-01-peak-update", "date": "2026-07-01", "published": "2026-07-02",
     "published_basis": "source", "retrieved": "2026-07-03", "kind": "data",
     "topics": ["kpi", "milestone:the-bend"],
     "claim": "Updated data <script>alert(1)</script> show fossil CO2 emissions fell 1% in H1 2026.",
     "headline": "Updated data <script>alert(1)</script> show emissions down",
     "sources": [{"url": "https://example.org/b?x=1&y=2", "title": "Data \"B\" & more", "primary": True},
                 {"url": "javascript:alert(2)", "title": "bad link", "primary": False}],
     "metrics": [{"metric": "co2-monthly", "obs": "2026-06", "value": "429.25"}],
     "significance": 3, "relates": [{"id": "2026-03-01-first-peak-claim", "rel": "update"}],
     "verification": {"status": "verified", "by": "verify-agent", "at": "2026-07-04"},
     "collector": "gather:climate/milestone-the-bend@2026-07-04"},
    {"id": "2026-09-30-late-news", "date": "2026-09-30", "published": "2026-10-05",
     "published_basis": "source", "retrieved": "2026-10-06", "kind": "announcement",
     "topics": ["beyond"], "claim": "A late announcement that is published after the default as-of.",
     "sources": [{"url": "https://example.org/c", "title": "C", "primary": True}],
     "significance": 1, "verification": {"status": "verified", "by": "v", "at": "2026-10-06"},
     "collector": "gather:test"},
    # supersedes: a correction replaces the original once it is known (2026-08-15)
    {"id": "2026-05-01-pledge-coverage", "date": "2026-05-01", "published": "2026-05-02",
     "published_basis": "source", "retrieved": "2026-05-02", "kind": "analysis",
     "topics": ["milestone:the-balance"], "claim": "A tracker found net-zero pledges cover 90% of global emissions.",
     "sources": [{"url": "https://example.org/d", "title": "D", "primary": True}],
     "significance": 2, "verification": {"status": "verified", "by": "v", "at": "2026-05-02"},
     "collector": "gather:test"},
    {"id": "2026-06-01-pledge-followup", "date": "2026-06-01", "published": "2026-06-02",
     "published_basis": "source", "retrieved": "2026-06-02", "kind": "analysis",
     "topics": ["milestone:the-balance"], "claim": "A follow-up study examined how many of those pledges are legally binding.",
     "sources": [{"url": "https://example.org/e", "title": "E", "primary": True}],
     "relates": [{"id": "2026-05-01-pledge-coverage", "rel": "followup"}],
     "significance": 1, "verification": {"status": "verified", "by": "v", "at": "2026-06-02"},
     "collector": "gather:test"},
    {"id": "2026-05-01-pledge-coverage-corrected", "date": "2026-05-01", "published": "2026-08-15",
     "published_basis": "source", "retrieved": "2026-08-15", "kind": "analysis",
     "topics": ["milestone:the-balance"], "claim": "A tracker found net-zero pledges cover 88% of global emissions (corrected).",
     "sources": [{"url": "https://example.org/d2", "title": "D corrected", "primary": True}],
     "supersedes": ["2026-05-01-pledge-coverage"],
     "significance": 2, "verification": {"status": "corrected", "by": "v", "at": "2026-08-15"},
     "collector": "gather:test"},
]

ASSESSMENTS = [
    {"id": "climate-the-bend-2026-07-02", "target": "milestone:the-bend", "status": "green",
     "label": "Peak in sight", "made_at": "2026-07-02", "rationale": "Emissions fell \"><b onclick=alert(3)>.",
     "evidence": ["2026-07-01-peak-update"], "by": "assess-agent"},
    {"id": "climate-the-bend-2026-10-01", "target": "milestone:the-bend", "status": "red",
     "label": "Rebound", "made_at": "2026-10-01", "rationale": "Later judgment.",
     "evidence": [], "by": "assess-agent"},
    {"id": "climate-the-balance-2026-03-03", "target": "milestone:the-balance", "status": "red",
     "label": "Distant", "made_at": "2026-03-03", "rationale": "Pilot-era judgment.",
     "evidence": ["2026-03-01-first-peak-claim"], "by": "migration:pilot-2025/climate.md"},
]


def write(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def make_fixture(root):
    write(root, "framework.yaml", FRAMEWORK)
    write(root, "metrics/climate.csv", REGISTRY)
    rows = [",".join(ledger.OBS_COLUMNS)]
    for m, o, v, u, pub, ver in OBS:
        rows.append(f"{m},{o},{v},{u},https://example.org/data,{pub},source,{pub},test:fixture,{ver},")
    write(root, "ledger/observations/climate.csv", "\n".join(rows) + "\n")
    write(root, "ledger/events/climate.jsonl", "".join(json.dumps(e) + "\n" for e in EVENTS))
    write(root, "ledger/assessments/climate.jsonl", "".join(json.dumps(a) + "\n" for a in ASSESSMENTS))
    write(root, "ledger/events/fusion.jsonl", "\n  \n")  # empty files must work like missing ones
    write(root, "ledger/assessments/fusion.jsonl", "")


def q(db, sql, *args):
    return db.execute(sql, args).fetchall()


def q_page_db(as_of):
    """(id,) of the effective climate events as of a date."""
    db = sqlite3.connect(":memory:")
    explore.build_db(db, as_of)
    try:
        return q(db, "SELECT id FROM current_events WHERE section='climate'")
    finally:
        db.close()


def main():
    # pure date math
    ne = explore.next_expected
    case("next_expected monthly: month end + 1 month + lag", ne("monthly", "7", D("2026-01-31")) == D("2026-03-07"))
    case("next_expected quarterly", ne("quarterly", "0", D("2026-03-31")) == D("2026-06-30"))
    case("next_expected annual + lag", ne("annual", "10", D("2025-12-31")) == D("2027-01-10"))
    case("next_expected daily", ne("daily", "2", D("2026-05-10")) == D("2026-05-13"))
    case("next_expected weekly, zero lag", ne("weekly", "0", D("2026-05-10")) == D("2026-05-17"))
    case("next_expected leap year month end", ne("monthly", "0", D("2028-01-31")) == D("2028-02-29"))
    case("next_expected irregular -> None", ne("irregular", "5", D("2026-05-10")) is None)
    case("next_expected empty lag = no regular release -> None", ne("annual", "", D("2025-12-31")) is None)

    with tempfile.TemporaryDirectory() as root, \
            mock.patch.object(ledger, "ROOT", root), mock.patch.object(kpi, "ROOT", root), \
            mock.patch.object(ledger, "DATA", root):
        make_fixture(root)
        out = os.path.join(root, "build")
        explore.build(out, D("2026-09-28"))
        db = sqlite3.connect(os.path.join(out, "ledger.sqlite"))
        n = lambda t: q(db, f"SELECT COUNT(*) FROM {t}")[0][0]
        case("as-of filters events (late news excluded)", n("events") == 5)
        case("event_topics / sources / relates / supersedes flattened",
             (n("event_topics"), n("event_sources"), n("event_relates"), n("event_supersedes")) == (6, 6, 2, 1))
        case("superseded event kept for audit, not effective",
             q(db, "SELECT effective, superseded_by, supersedes FROM events WHERE id='2026-05-01-pledge-coverage'")
             == [(0, "2026-05-01-pledge-coverage-corrected", None)]
             and q(db, "SELECT supersedes FROM events WHERE id='2026-05-01-pledge-coverage-corrected'")
             == [('["2026-05-01-pledge-coverage"]',)])
        case("current_events == ledger.effective_events",
             sorted(r[0] for r in q(db, "SELECT id FROM current_events")) ==
             sorted(e["id"] for e in ledger.effective_events(ledger.events("climate"), D("2026-09-28"))))
        case("recent_events: effective only", "2026-05-01-pledge-coverage" not in
             {r[0] for r in q(db, "SELECT id FROM recent_events")} and n("recent_events") == 4)
        case("observations incl. revisions", n("observations") == 15)
        case("assessments as-of (later one excluded)", n("assessments") == 2)
        case("sections: all SECTIONS, framework-less ones included", n("sections") == len(ledger.SECTIONS))
        case("topics from framework.yaml", {r[0] for r in q(db, "SELECT topic FROM topics WHERE section='climate'")}
             == {"kpi", "beyond", "milestone:the-bend", "milestone:the-balance", "challenge:permanent-removal"})
        ev = q(db, "SELECT known_at, verification_status, primary_url, json_array_length(relates) FROM events "
                   "WHERE id='2026-07-01-peak-update'")[0]
        case("event flattened columns", ev == ("2026-07-02", "verified", "https://example.org/b?x=1&y=2", 1))

        m = {r[0]: r[1:] for r in q(db, "SELECT metric, next_expected, overdue, status, required, retired, n_obs FROM metrics")}
        case("overdue monthly metric", m["co2-monthly"][:3] == ("2026-08-07", 1, "overdue"))
        case("annual metric on schedule", m["co2-trend"][:3] == ("2027-01-10", 0, "ok"))
        case("never-observed required metric", m["co2-never"] == (None, 0, "no data", 1, 0, 0))
        case("retired metric", m["co2-old"][2:5] == ("retired", 0, 1))
        case("empty lag: no schedule, not overdue", m["co2-nolag"][:3] == (None, 0, "ok"))
        gaps = {r[0]: r[1] for r in q(db, "SELECT metric, gap FROM gaps")}
        case("gaps view", gaps == {"co2-monthly": "overdue since 2026-08-07", "co2-never": "never observed"})

        k = q(db, "SELECT value_text, prev_value_text, change, obs, prev_obs FROM latest_kpi WHERE metric='co2-monthly'")[0]
        case("latest_kpi uses revised value + previous obs, skips in-progress period",
             k == ("429.25", "428.10", 1.15, "2026-06", "2026-05"))
        when = D("2026-09-28")
        table = ledger.obs_as_of("climate", when)
        same = all((ledger.latest_obs(table, mm, when) or {}).get("obs") == obs and
                   (ledger.latest_obs(table, mm, when) or {}).get("value") == val
                   for mm, obs, val in q(db, "SELECT metric, obs, value_text FROM latest_kpi"))
        case("latest_kpi agrees with ledger.latest_obs(obs_as_of)", same)
        # P1 precedence: tier (non-legacy > legacy) before known_at
        cur = dict(q(db, "SELECT verification, value_text FROM current_obs WHERE metric='co2-monthly' AND obs='2026-04'"))
        case("later-dated legacy row does not override verified (current_obs)", cur == {"verified": "427.80"})
        eff = q(db, "SELECT metric, obs, value_text FROM current_obs")
        case("current_obs == ledger.obs_as_of (one implementation)",
             sorted(eff) == sorted((m_, o_, r["value"]) for (m_, o_), r in table.items()))
        case("observations.tier/effective columns",
             q(db, "SELECT tier, effective FROM observations WHERE metric='co2-monthly' AND obs='2026-04' "
                   "ORDER BY tier") == [(0, 0), (1, 1)])
        # comparability safeguards (as ledger.snapshot)
        k = q(db, "SELECT change_text, change_label, comparable, caveat, year_ago_obs, year_ago_change_text "
                  "FROM latest_kpi WHERE metric='co2-monthly'")[0]
        case("monthly change vs previous obs: labelled, flagged seasonal, year-ago like-for-like",
             k == ("+1.15", "vs previous observation (2026-05)", 0,
                   "different calendar month: seasonal cycle not removed", "2025-06", "+3.25"))
        k = q(db, "SELECT obs, prev_obs, comparable, caveat FROM latest_kpi WHERE metric='horizon'")[0]
        case("granularity change flagged not comparable",
             k == ("2026-04", "2026-04-02", 0, "different observation granularity"))
        k = q(db, "SELECT comparable, caveat, year_ago_obs FROM latest_kpi WHERE metric='co2-trend'")[0]
        case("annual vs annual comparable, no year-ago row", k == (1, "", None))
        mk = lambda o, v: {"metric": "x", "obs": o, "value": v}
        c = explore.compare
        case("compare: same obs revised -> not comparable",
             (c(mk("2026-05", "1.5"), mk("2026-05", "1.4"))["comparable"],
              c(mk("2026-05", "1.5"), mk("2026-05", "1.4"))["caveat"]) == (False, "same observation revised by the source"))
        case("compare: same obs unchanged", c(mk("2026", "2"), mk("2026", "2.0"))["caveat"]
             == "same observation, unchanged: no new data")
        case("compare: same calendar month a year apart is comparable",
             c(mk("2026-05", "430"), mk("2025-05", "427.5")) ==
             {"value": "+2.5", "from_obs": "2025-05", "to_obs": "2026-05", "comparable": True, "caveat": ""})
        case("compare: daily vs daily comparable", c(mk("2026-05-02", "3"), mk("2026-05-01", "1"))["comparable"])
        # sparkline: one granularity only
        db.row_factory = sqlite3.Row
        row = lambda m_: db.execute("SELECT * FROM latest_kpi WHERE metric=?", (m_,)).fetchone()
        pts, kind = explore.spark_points(db, row("horizon"))
        case("sparkline falls back to the dominant granularity, never mixes",
             kind == "daily" and [str(d) for d, _ in pts] == ["2026-01-10", "2026-03-05", "2026-04-02"])
        pts, kind = explore.spark_points(db, row("co2-monthly"))
        case("sparkline uses the headline granularity",
             kind == "monthly" and len(pts) == 4 and (D("2026-04-30"), 427.8) in pts)
        db.row_factory = None
        ass = ledger.assessment_as_of("climate", when)
        case("milestone_status agrees with ledger.assessment_as_of",
             {t: a["id"] for t, a in ass.items()} ==
             dict(q(db, "SELECT target, assessment_id FROM milestone_status WHERE assessment_id IS NOT NULL")))
        ms = {r[0]: r[1] for r in q(db, "SELECT target, status FROM milestone_status WHERE section='climate'")}
        case("milestone_status latest + not yet assessed",
             ms.get("milestone:the-bend") == "green" and ms.get("challenge:permanent-removal") == "not yet assessed"
             and "beyond" not in ms)
        leg = dict(q(db, "SELECT target, legacy_evidence FROM milestone_status WHERE assessment_id IS NOT NULL"))
        case("milestone_status flags all-legacy evidence",
             leg == {"milestone:the-bend": 0, "milestone:the-balance": 1})
        case("recent_events newest known first",
             q(db, "SELECT id FROM recent_events")[0][0] == "2026-05-01-pledge-coverage-corrected")
        case("milestone_status n_events counts effective events only",
             q(db, "SELECT n_events FROM milestone_status WHERE target='milestone:the-balance'")[0][0] == 2)

        meta = json.load(open(os.path.join(out, "metadata.json")))
        queries = meta["databases"]["ledger"]["queries"]
        ok = True
        for name, qq in queries.items():
            try:
                db.execute(qq["sql"], {"topic": "milestone:the-bend"}).fetchall()
            except sqlite3.Error as e:
                print(f"     {name}: {e}")
                ok = False
        case("canned queries execute", ok)
        thread = q(db, queries["lifecycle_threads"]["sql"])
        case("lifecycle threads via relates + supersedes",
             sorted((r[1], r[4], r[5]) for r in thread) == [
                 ("2026-03-01-first-peak-claim", None, "update"),
                 ("2026-05-01-pledge-coverage", "2026-05-01-pledge-coverage-corrected", "followup"),
                 ("2026-05-01-pledge-coverage", "2026-05-01-pledge-coverage-corrected", "supersedes")])
        by_ms = q(db, queries["events_by_milestone"]["sql"].replace(":topic", "'milestone:the-balance'"))
        case("events_by_milestone: effective only", len(by_ms) == 2 and not any("90%" in r[6] for r in by_ms))
        legacy = {(r[1], r[2]): r[3] for r in q(db, queries["legacy_vs_verified"]["sql"])}
        case("legacy vs verified counts (effective records)",
             legacy[("events", "legacy")] == 1 and legacy[("events", "verified")] == 2
             and legacy[("events", "corrected")] == 1
             and legacy[("observations", "legacy")] == 2)
        db.close()

        # earlier / later as-of: revision not yet known; later assessment + event visible
        db = sqlite3.connect(":memory:")
        explore.build_db(db, D("2026-07-10"))
        case("as-of before revision -> original value",
             q(db, "SELECT value_text FROM latest_kpi WHERE metric='co2-monthly'")[0][0] == "429.00")
        case("as-of before the correction is known -> original event effective",
             q(db, "SELECT id FROM current_events WHERE id LIKE '2026-05-01-pledge%'")
             == [("2026-05-01-pledge-coverage",)] and q(db, "SELECT COUNT(*) FROM event_supersedes")[0][0] == 0)
        db = sqlite3.connect(":memory:")
        explore.build_db(db, D("2026-10-10"))
        case("later as-of sees late event + newer assessment",
             q(db, "SELECT COUNT(*) FROM current_events")[0][0] == 5 and
             q(db, "SELECT status, prev_status FROM milestone_status WHERE target='milestone:the-bend'")[0]
             == ("red", "green"))

        page = explore.dashboard(D("2026-09-28"))
        pgs = explore.pages(D("2026-09-28"))
        log = pgs.get("events-climate.html", "")
        case("pages escape claims", "<script>alert(1)" not in page + log and "&lt;script&gt;alert(1)" in log
             and "Updated data &lt;script&gt;alert" in page)
        case("event log escapes source titles/urls", "Data &quot;B&quot; &amp; more" in log
             and 'href="https://example.org/b?x=1&amp;y=2"' in log)
        case("dashboard drops non-http links", "javascript:" not in page + log)
        case("dashboard links rel=noopener", 'rel="noopener noreferrer"' in page)
        case("dashboard self-contained (no script/link/src)",
             not any(s in page for s in ("<script", "<link", " src=", "@import")))
        case("dashboard gap markers", all(s in page for s in ("update overdue since 7 Aug 2026", "Not yet assessed", "Data gaps: 2")))
        case("dashboard is self-explanatory: manifesto, intros, definitions, how to read it",
             all(s in page for s in ("<h1>Five Grand Endeavors</h1>", "Tracking humanity&#x27;s progress.",
                                     "<p>Science has a communication problem.</p>", "<p>Fixing the past.</p>",
                                     "<p>Global emissions peak &amp; decline.</p>", "<p>Atmospheric CO₂ concentration (ppm)",
                                     "How to read it", "<h2>Milestones</h2>", "<h2>Open challenges</h2>")))
        bend = re.search(r'<li class="e-green"><details><summary>(.*?)</summary><div class="op" id="t-climate-milestone-the-bend">(.*?)</li>\n?', page, re.S)
        case("milestone: its row has the name and gloss; opened (the anchor is inside, so a link opens it): the "
             "definition, status and rationale", bend is not None
             and "<b>The Bend</b><span>Greenhouse gas emissions peak for good</span>" in bend[1] and "Emissions fell" not in bend[1]
             and "Peak in sight</span></p><p>Emissions fell &quot;&gt;&lt;b onclick" in bend[2])
        ids = re.findall(r' id="([^"]+)"', log)
        case("event log: every effective event once with its anchor; later topics link to it",
             sorted(i for i in ids if i.startswith("ev-")) == sorted(
                 f"ev-climate-{r[0]}" for r in q_page_db(D("2026-09-28")))
             and len(ids) == len(set(ids)) and log.count("Updated data &lt;script&gt;") >= 2
             and '<li class="ev ref">' in log and 'href="index.html#climate"' in log)
        case("events in lists: the headline when there is one, else the claim cut; the log has both",
             "show emissions down</a>" in page and "show emissions down</h4><p>Updated data" in log
             and "An agency projected that global fossil CO2 emissions peak in 2026</a>" in page)
        case("front page: no event anchors (they live in the event log), events still under each topic",
             ' id="ev-' not in page and page.count("Updated data &lt;script&gt;") >= 2
             and pgs[explore.PAGE] == page and set(pgs) == {"index.html", "events-climate.html"})
        hrefs = re.findall(r'href="events-climate\.html#([^"]+)"', page + log) + re.findall(r'href="#([^"]+)"', log)
        case("every event-log link (front page and log) lands on an anchor in the log",
             hrefs and all(f' id="{h}"' in log for h in hrefs))
        case("event log badges: legacy shown, the normal checked state (verified) not",
             '<span class="badge b-legacy">legacy</span></div><p>An agency' in log and 'badge b-verified' not in page + log)
        case("dashboard escapes attributes", "<b onclick" not in page and '" onmouseover="' not in page
             and "&quot;&gt;&lt;b onclick" in page)
        case("dashboard sparkline", "<svg" in page and "<polyline" in page)
        tdb = sqlite3.connect(":memory:")
        explore.build_db(tdb, D("2026-09-28"))
        tdb.row_factory = sqlite3.Row
        tiles = "".join(explore.kpi_tile(tdb, t) for t in tdb.execute("SELECT * FROM latest_kpi WHERE section='climate'"))
        case("dashboard tiles: no change vs the previous observation (the series shows it)",
             "vs previous observation" not in page and "not comparable" not in page)
        case("dashboard tiles: monthly like-for-like change vs a year earlier, human periods",
             '<div class="c" title="Jun 2025: 426.00"><span class="up">\u25b2 +3.25</span> vs Jun 2025</div>' in tiles
             and '<span title="published 2026-07-20">Jun 2026</span>' in tiles and ">obs " not in tiles
             and "known 2026" not in tiles and "required</span>" not in tiles)
        case("dashboard tiles: metric label (id + definition as tooltip), else the definition's first clause",
             explore.metric_label("climate", "co2-mlo-monthly") == "CO\u2082 at Mauna Loa, monthly mean (NOAA)"
             and '<div class="m" title="co2-monthly: Monthly mean CO2 at a fixture station for tests">'
                 'Monthly mean CO2 at a fixture station for tests</div>' in tiles
             and explore.metric_label("x", "m", "Mean of NOAA rates (Jan 1 -> Dec 31); obs = final year")
             == "Mean of NOAA rates" and explore.metric_label("x", "m2") == "m2")
        case("dashboard sparkline names its granularity, labels its time axis",
             "<title>3 daily values, 2026-01-10 to 2026-04-02" in tiles
             and re.search(r'class="ax">Jan 26</text><text [^>]*class="ax" text-anchor="end">Apr 26</text>', tiles)
             is not None)
        case("event log lifecycle link", 'href="events-climate.html#ev-climate-2026-03-01-first-peak-claim"' in log)
        case("dashboard as-of excludes late event", "late announcement" not in page)
        case("superseded event hidden, its correction shown",
             "cover 90%" not in page and "cover 88%" in page and "Not shown: 1 earlier event since corrected or replaced." in page
             and re.search(r"4 events \(1 from the 2025 pilot report, not yet checked\) and \d+ data points", page))
        case("event log: supersedes line + relates link redirected to the successor",
             'corrects (or adds sources to) an earlier record: <s class="mute">2026-05-01: A tracker found net-zero '
             'pledges cover 90%' in log
             and 'href="events-climate.html#ev-climate-2026-05-01-pledge-coverage-corrected" title="2026-05-01-pledge-coverage-corrected">'
                 '2026-05-01: A tracker found net-zero pledges cover 88% of global emissions (corrected).</a> '
                 '<span class="mute">(corrected version)</span>' in log
             and "\u21b3 follows up on <a" in log and "\u21b3 updates <a" in log)
        kfold = page[page.index('id="t-climate-kpi"'):page.index("<h2>Milestones</h2>")]
        case("the KPI shows one number; every metric of the section, also one never observed, is in its fold",
             all(f'title="{m}:' in kfold and page.count(f'title="{m}:') == 1 for m in ("co2-monthly", "co2-never", "co2-nolag"))
             and "no data yet" in kfold)
        db = sqlite3.connect(":memory:")
        explore.build_db(db, D("2026-10-10"))
        db.row_factory = sqlite3.Row
        fsec, _ = ledger.fw_section("climate")
        sec = explore.section_html(db, db.execute("SELECT * FROM sections WHERE section='climate'").fetchone(), fsec)
        case("a changed status names the previous one", re.search(
            r"Previously <span class=\"dot s-green\"[^>]*></span>green \(assessed 2026-07-02\)", sec) is not None)
        case("cited evidence shown under the target even when tagged with another topic",
             re.search(r'id="t-climate-milestone-the-balance">.*?<summary>Evidence: 1 event</summary>.*?An agency projected.*?'
                       r'Other events on this topic', page, re.S) is not None)
        ev_sec = explore.evidence_fold(
            db, "climate", "milestone:the-balance",
            {"assessment_id": "x", "evidence": '["2026-05-01-pledge-coverage", "nope"]'},
            {"2026-05-01-pledge-coverage": "2026-05-01-pledge-coverage-corrected"})
        gone = explore.evidence_fold(db, "climate", "kpi", {"assessment_id": "x", "evidence": '["2026-05-01-pledge-coverage"]'},
                                     {"2026-05-01-pledge-coverage": "t", "t": None})
        case("superseded / withdrawn / unknown evidence is flagged, not dropped, and links to an entry that exists",
             '<a href="events-climate.html#ev-climate-2026-05-01-pledge-coverage-corrected">A tracker found net-zero pledges '
             'cover 90% of global emissions</a><span class="badge">since corrected</span>' in ev_sec
             and "nope: not in the ledger as of this date" in ev_sec and "Evidence: 2 events" in ev_sec
             and "global emissions<span class=\"badge\">since withdrawn</span>" in gone
             and "The record as cited" in ev_sec and "https://example.org/d\"" in gone)
        row = lambda st, eta: {"assessment_id": "x", "status": st, "basis": json.dumps({"eta": eta})}
        tl_items = [{"slug": s, "name": n} for s, n in (("a", "Alpha"), ("b", "Beta"), ("c", "Gamma"), ("d", "Delta"),
                                                        ("e", "Epsilon"))]
        tl_rows = {"milestone:a": row("yellow", {"p10": 2030, "p50": 2040, "p90": None}),
                   "milestone:b": row("yellow", {"p10": 2028, "p50": 2031, "p90": 2035}),
                   "milestone:c": row("red", {"p_achieved": 0.3, "p10": 2080, "p50": None, "p90": None}),
                   "milestone:e": row("red", {"p_achieved": 0.2, "p10": 2090, "p50": 2150, "p90": 2300})}  # legacy: years past 2100
        order = [it["slug"] for it in explore.eta_order(tl_items, tl_rows)]
        case("independent milestones soonest first: by median, one after 2100 by its chance, no forecast last",
             order == ["b", "a", "c", "e", "d"])
        texts = {k: explore.eta_text(v) for k, v in tl_rows.items()}
        case("a milestone's row gives its year, else its chance by 2100, else says there is no forecast",
             texts == {"milestone:a": ("~2040", ""), "milestone:b": ("~2031", ""), "milestone:c": ("30%", "chance by 2100"),
                       "milestone:e": ("20%", "chance by 2100")} and explore.eta_text(None) == ("\u2014", "no forecast")
             and explore.eta_text(row("yellow", {"p50": 2029, "assumes": "x"})) == ("~2029*", ""))
        tr = lambda k: explore.eta_track(tl_rows.get(k), "N", 2026.8)
        case("a milestone's track: median dot (hollow after 2100) and 80% bar; none without a forecast",
             'class="ed"' in tr("milestone:b") and 'class="eb"' in tr("milestone:b") and 'class="ed ho"' in tr("milestone:c")
             and "median 2031, 80% range 2028\u20132035" in tr("milestone:b") and 'class="ed' not in tr("milestone:d"))
        x = lambda y: explore.eta_x(y, 2026.8)
        case("timeline axis: compressed (a near year wider than a far one), clamped at now, after 2100 apart",
             x(2028) - x(2027) > x(2080) - x(2075) > 0 and x(2020) == 0 and x(2100) < x(None) < 100
             and explore._year_x(2100, 2026.8) == x(2100) and explore._year_x(2101, 2026.8) == x(None)
             and explore.eta_x(2100, 2102.5) == 0)
        s_row = db.execute("SELECT * FROM sections WHERE section='climate'").fetchone()
        case("milestones without any forecast: no axis, the row gives the status",
             'class="axis"' not in explore.section_html(db, s_row, fsec)
             and re.search(r"</span></span><span class=\"vd v-red\">.{0,120}Distant</span><i", explore.section_html(db, s_row, fsec)) is not None)
        about = dict(fsec, kpi_about={"summary": "How it is built", "sections": [
            {"title": "Part one", "text": "- a\n  wraps", "chart": "no-such-chart", "metrics": ["co2-nolag"]}]})
        ab = explore.section_html(db, s_row, about)
        fold = ab[ab.index("What exactly we measure"):ab.index("How this was judged")]
        case("kpi_about sections: titled parts fold, their tiles placed there only, an unknown chart skipped",
             "<summary>Part one</summary>" in fold and "<li>a wraps</li>" in fold
             and ab.count('title="co2-nolag:') == fold.count('title="co2-nolag:') == 1)
        order = lambda html: re.findall(r'id="t-climate-milestone-([^"]+)"', html)
        case("milestones: a sequence keeps the framework's order",
             order(explore.section_html(db, s_row, dict(fsec, milestones_order="sequence"))) == ["the-bend", "the-balance"])
        db.execute("INSERT INTO assessments (section, id, target, status, label, made_at, rationale, evidence, basis, line) "
                   "VALUES ('climate', 'c1', 'challenge:permanent-removal', 'yellow', 'Inching: pilots only', '2026-10-01', "
                   "'Small plants.', '[]', '{\"prospects\": \"A large plant starts in 2027.\"}', 20)")
        ch_li = explore.section_html(db, s_row, fsec)
        ch_li = ch_li[ch_li.index("<b>Permanent Removal</b>"):]
        case("challenge: its momentum on the row; rationale and prospects in the detail",
             re.match(r'<b>Permanent Removal</b><span>[^<]+</span></span><span class="mo m-yellow"[^>]*>🐢 Inching</span>'
                      r'<i class="chev"></i></summary>', ch_li) is not None
             and "<p>Small plants.</p>" in ch_li and "A large plant starts in 2027." in ch_li)
        db.execute("DELETE FROM assessments WHERE target LIKE 'challenge:%'")
        am = {"assessment_id": "x", "status": "yellow", "label": "Progressing: x, ETA ~2034", "made_at": "2026-10-06",
              "prev_status": None, "prev_made_at": None, "legacy_evidence": 0, "kind": "milestone", "by": "t",
              "evidence": "[]", "basis": json.dumps({"rule": "§4", "path": "p", "eta": {
                  "p10": 2031, "p50": 2034, "p90": None, "method": "trend", "calc": "log(31)/log(1.45)", "cruxes": "c"}})}
        ah = explore.assessment_html(am)
        case("rubric v2 ETA: median + 80% range, its cruxes and the path first, then method and calculation",
             "<dt>ETA</dt><dd>~2034 (80% range 2031–never/after 2100)</dd>" in ah
             and ah.index("<dt>ETA cruxes</dt><dd>c</dd>") < ah.index("<dt>Path</dt><dd>p</dd>")
             < ah.index("<dt>Rubric rule</dt>") and "<dt>ETA method</dt><dd>trend</dd>" in ah
             and "<dt>ETA calculation</dt><dd>log(31)/log(1.45)</dd>" in ah)
        am4 = dict(am, basis=json.dumps({"eta": {"p_achieved": 0.2, "p10": 2078, "p50": None, "p90": None,
                                                  "method": "m", "calc": "c", "cruxes": "x"}}))
        case("rubric v4 ETA without a median: the chance, not a fake year",
             "<dt>ETA</dt><dd>unlikely by 2100 (P 20%; 10% chance by 2078)</dd>" in explore.assessment_html(am4)
             and "P(by 2100) 95%" in explore.assessment_html(dict(am, basis=json.dumps({"eta": {
                 "p_achieved": 0.95, "p10": 2031, "p50": 2034, "p90": 2040, "method": "m", "calc": "c", "cruxes": "x"}}))))
        tomb = dict(db.execute("SELECT * FROM current_events LIMIT 1").fetchone())
        tomb["relates"] = '[{"id": "x", "rel": "update"}]'
        case("lifecycle link to a withdrawn record: no dangling anchor",
             'x <span class="mute">(since withdrawn)</span>' in explore.event_li(tomb, {}, {"x": "t", "t": None}) and '#ev-climate-"' not in page)
        case("markdown: inline emphasis, escaped, http links only",
             explore.md_inline("**b** *i* <x> [t](https://a.b/?q=1&r=2) [j](javascript:x)")
             == '<b>b</b> <i>i</i> &lt;x&gt; <a href="https://a.b/?q=1&amp;r=2" target="_blank" '
                'rel="noopener noreferrer">t</a> [j](javascript:x)'
             and explore.md_block("a\nb\n\n* x\n* y") == '<p>a b</p><ul class="md"><li>x</li><li>y</li></ul>'
             and explore.md_block("- x\n  wraps\n- y") == '<ul class="md"><li>x wraps</li><li>y</li></ul>')
        bh = explore.basis_html({"points": {"2025-06": 0.0431234, "2026-01": 2}, "fit": {"r2": 0.98612, "ci": [1, 2.5]}})
        case("basis as structure: a period -> number object as data cells, nested keys in words, numbers rounded",
             '<span class="ser"><span><i>2025-06</i>0.04312</span><span><i>2026-01</i>2</span></span>' in bh
             and "<dt>R\u00b2</dt><dd>0.9861</dd><dt>CI</dt><dd>1, 2.5</dd>" in bh
             and explore.basis_html(["a.", "b."]) == '<ul class="md"><li>a.</li><li>b.</li></ul>'
             and explore.basis_html([float("nan"), float("inf")]) == "nan, inf")

        # --- layout: home, one view per endeavor, News, About ---------------
        top = page[page.index('<header class="top">'):page.index("</header>")]
        case("layout: home, a view per section, News and About, switched by pure CSS (:target)",
             all(f' class="pane{x}" id="{i}"' in page for x, i in (("", "intro"), ("", "climate"), ("", "knowledge-beyond"),
                                                                   (" stream", "news"), ("", "about")))
             and ".pane:target" in page and 'body:has(#climate:target,#climate :target) .top a[href="#climate"]' in page)
        case("layout: the top bar has the endeavors, News and About; supplemental sections are on the home page only",
             re.findall(r'href="#([^"]+)"', top) == ["intro", "climate", "news", "about"] and 'class="also"' in page
             and '<a href="#knowledge-beyond">' in page)
        row = re.search(r'<a class="row" href="#climate">.*?</a>', page, re.S)[0]
        pos = [row.index(x) for x in ("CO₂ in the air", "<svg", "429.25", "Not yet assessed")]
        case("scoreboard row: what is measured, its series, the value, the verdict",
             pos == sorted(pos) and "<b>429.25</b> <small>ppm</small>" in row)
        # a supplemental section (no KPI, milestones or challenges): its indicators and major events instead
        kb = {"metrics/knowledge-beyond.csv": "metric,unit,cadence,release_lag_days,required_from,retired_after,"
              "definition\nqubits,qubits,annual,,,,Largest logical qubit count\nempty,x,annual,,,,Never observed\n"
              "feed,qubits,annual,,,,Feeder series only behind another indicator\n",
              "ledger/observations/knowledge-beyond.csv": ",".join(ledger.OBS_COLUMNS) + "\n" + "".join(
                  f"qubits,{y},{v},qubits,https://example.org/q,{y}-12-31,source,{y}-12-31,test:fixture,verified,\n"
                  for y, v in ((2024, 12), (2025, 48))) + f"feed,2025,777,qubits,https://example.org/f,2025-12-31,"
                  "source,2025-12-31,test:fixture,verified,\n",
              "ledger/events/knowledge-beyond.jsonl": "".join(json.dumps(
                  {"id": f"2026-0{i}-01-kb", "date": f"2026-0{i}-01", "published": f"2026-0{i}-01",
                   "published_basis": "source", "retrieved": f"2026-0{i}-01", "kind": "achievement",
                   "topics": ["beyond"], "claim": f"KB claim {i}.", "significance": sig,
                   "sources": [{"url": "https://example.org/k", "title": "K", "primary": True}],
                   "verification": {"status": "verified"}, "collector": "test"}) + "\n"
                  for i, sig in ((1, 3), (2, 2), (3, 3)))}
        for rel, text in kb.items():
            write(root, rel, text)
        saved_inputs = dict(explore.METRIC_INPUTS)
        explore.METRIC_INPUTS["knowledge-beyond"] = ["feed"]
        try:
            sp = explore.dashboard(D("2026-09-28"))
        finally:
            explore.METRIC_INPUTS.clear()
            explore.METRIC_INPUTS.update(saved_inputs)
        for rel in kb:
            os.remove(os.path.join(root, rel))
        kpane = sp[sp.index('id="knowledge-beyond">'):]
        kpane = kpane[:kpane.index("</section>")]
        case("supplemental: indicator tiles (input series folded), then the major events, newest first",
             kpane.index("<h2>Numbers we follow</h2>") < kpane.index("<b>48</b>") < kpane.index("The 1 series behind")
             < kpane.index("777") < kpane.index("KB claim 3") < kpane.index("KB claim 1") and "KPI" not in kpane)
        gdir = os.path.join(root, "grouped")
        write(gdir, "framework.yaml", FRAMEWORK.replace("endeavors:\n", "endeavors:\n"
              "  - title: Robots and Automation\n    intro: Automating labor.\n    sections:\n"
              "      - {id: robots-software, title: Software, kpi: Task horizon}\n"
              "      - {id: robots-hardware, title: Hardware, kpi: Fleet size}\n", 1))
        gp = explore.dashboard(D("2026-09-28"), fw=ledger.framework(gdir))
        case("layout: the parts of a multi-section endeavor (AI, Robots) each have a view, a top bar item and a scoreboard "
             "row; tabs join them and the endeavor's own anchor leads to the first",
             all(f'<section class="pane" id="{x}">' in gp and f'<a class="row" href="#{x}">' in gp for x in ("robots-software", "robots-hardware"))
             and gp.count("<p>Automating labor.</p>") == 2 and gp.count("<small>Robots and Automation</small>") == 2
             and re.search(r'id="robots-software"><div class="crumb" id="robots-and-automation" >', gp) is not None
             and '<a href="#robots-hardware" aria-current=page>Hardware</a>' in gp)
        nocl = explore.dashboard(D("2026-09-28"), fw=ledger.framework(gdir) | {"endeavors": [
            e for e in ledger.framework(gdir)["endeavors"] if e.get("id") != "climate"]})
        case("gaps: by section title + metric name (definition fallback); unlinked without a pane",
             "<li>climate: <span title=\"co2-never\">A required metric that was never observed at all"
             "</span> (a KPI metric), never observed" in nocl and 'href="#climate"' not in nocl
             and '<li><a href="#climate">Climate and Environment</a>: ' in page)
        stream = page[page.index('<div class="pane stream" id="news">'):page.index('id="about"')]
        hrefs = re.findall(r'<li class="si[^>]*><a href="([^"]+)"', stream)
        log = "events-climate.html#"
        case("news: events newest-known first; first assessments (no previous status) left out",
             hrefs == [log + "ev-climate-2026-05-01-pledge-coverage-corrected",
                       log + "ev-climate-2026-07-01-peak-update", log + "ev-climate-2026-06-01-pledge-followup",
                       log + "ev-climate-2026-03-01-first-peak-claim"])
        logpage = explore.pages(D("2026-09-28"))["events-climate.html"]
        case("event log: lifecycle lines show the linked claim; own one-column layout",
             "\u21b3 updates <a href=\"events-climate.html#ev-climate-2026-03-01-first-peak-claim\"" in logpage
             and "An agency projected" in logpage and '<body class="log">' in logpage)
        case("stream: event links land in the event log; superseded/late left out",
             all(f' id="{h.split("#")[1]}"' in (logpage if h.startswith("events-") else page) for h in hrefs)
             and "cover 90%" not in stream
             and "late announcement" not in stream)
        db.execute("INSERT INTO assessments (section, target, status, label, made_at, line) VALUES "
                   "('climate', 'milestone:the-balance', 'yellow', 'x', '2026-09-01', 10), "
                   "('climate', 'milestone:the-balance', 'red', 'y', '2026-09-01', 11), "
                   "('climate', 'milestone:the-balance', 'yellow', 'z', '2026-09-02', 12)")
        ch = [(c["day"], c["prev"], c["status"]) for c in explore.status_changes(db, "2026-01-01")
              if c["target"] == "milestone:the-balance"]
        case("status changes: first assessment, same-day flips collapse, since cutoff",
             ch == [("2026-03-03", None, "red"), ("2026-09-02", "red", "yellow")]
             and [c["day"] for c in explore.status_changes(db, "2026-09-02")
                  if c["target"] == "milestone:the-balance"] == ["2026-09-02"])
        only_kb = explore.news_items(db, {"knowledge-beyond": "K"})
        case("news: only sections with a view (a frozen framework may lack some)", only_kb == ([], "")
             and "No events yet" in explore.stream_html([], "", {}, set()))
        db.execute("DELETE FROM events")
        w = {"climate": "C"}
        no_ev = explore.stream_html(*explore.news_items(db, w), w, set())
        case("news: status changes (real ones: the 2 of the 4 with a previous status) shown without any events",
             no_ev.count('class="si chg x-climate"') == 2 and 'href="#climate"' in no_ev and "moves down to" in no_ev)
        css = explore.view_css(["climate"], ["climate"])
        case("news: each item names its endeavor and kind; a chip per endeavor filters",
             '<span class="sb">' in stream and '<span class="kd k-projection">Forecast</span>' in stream
             and 'id="ft-climate"' in stream and ".stream:has(#ft-climate:checked) .si:not(.x-climate)" in css)
        case("values in readable units: minutes (or hours) from 2 hours on as hours, shorter hours as minutes",
             explore.human_value("1044.78", "min") == ("17.4", "hours")
             and explore.human_value("185.91", "min") == ("3.1", "hours")
             and explore.human_value("90", "min") == ("90", "min") and explore.human_value("89", "s") == ("89", "s")
             and explore.human_value("9.567", "h") == ("9.6", "hours") and explore.human_value("0.225", "h") == ("14", "min"))
        explore.METRIC_LEVELS["lad"] = ["Low", "Mid", "High"]
        try:
            lad = explore.ladder_html("2", "lad")
            case("a ladder metric (metric-labels _levels) reads as its rung's name, the ladder lowest first, reached rungs bold",
                 explore.human_value("2", "tier", "lad") == ("Mid", "")
                 and "rung 2 of 3" in lad and lad.index("<b>Low</b>") < lad.index("<b>Mid</b>") < lad.index(">High<")
                 and "<b>High</b>" not in lad
                 and explore.human_value("4", "tier", "lad") == ("4", "tier") and explore.ladder_html("4", "lad") == "")
        finally:
            del explore.METRIC_LEVELS["lad"]
        case("shown values: thousands separated, a price with its currency in front",
             explore.show_value("1673", "$/kg") == ("$1,673", "/kg") and explore.show_value("2198.4", "PFlop/s") == ("2,198.4", "PFlop/s")
             and explore.show_value("429.18", "ppm") == ("429.18", "ppm"))
        hl = explore.clip_claim
        case("headline: no date; a long one loses its parentheses (not a negation, not a name), cut at a clause or word",
             hl("On 15 December 2026 the FDA approved (after review) a blood test.") == "The FDA approved (after review) a blood test"
             and hl("Acme sells Lp(a)X (a drug) and a test (not reviewed) to clinics", 55) == "Acme sells Lp(a)X and a test (not reviewed) to clinics\u2026"
             and hl("Acme announced on 3 May 2026, after years of work, a drug.") == "Acme announced, after years of work, a drug"
             and hl("A study of many people found a large effect, which others doubt strongly", 50) == "A study of many people found a large effect\u2026"
             and hl("word " * 40, 22) == "Word word word word\u2026")
        case("verdict: the label's word and its reason", explore.verdict("Stalled: flat since 2021") == ("Stalled", "Flat since 2021")
             and explore.verdict("Distant") == ("Distant", "") and explore.verdict("On track: ~5 h: rising") == ("On track", "~5 h: rising"))
        long = [(D("2020-01-01") + dt.timedelta(days=i), float(i)) for i in range(200)]
        sl = explore.sparkline(long, "daily", fmt=lambda v: f"{v:g} ppm")
        tiny = explore.sparkline(long[:3], "daily", axis="left", fmt=lambda v: f"{v:g} ppm")
        case("sparkline hover: a strip per point (thinned to SPARK_HOVER), the point's value and date shown; "
             "tiny ones as tooltips",
             sl.count('<g class="sp">') == explore.SPARK_HOVER and ">199 ppm · 18 Jul 2020</text>" in sl
             and "<title>2 ppm · 3 Jan 2020</title>" in tiny and tiny.count('<g class="sp">') == 3)
        cdb = sqlite3.connect(":memory:")
        cdb.executescript("CREATE TABLE current_obs (section, metric, obs, obs_kind, obs_end, value, note);"
                          "CREATE TABLE build_info (key, value); INSERT INTO build_info VALUES ('as_of', '2026-12-20');")
        for m, rows in {"horizon-80-software-eci-v2": [("2025-06-10", .394), ("2026-09-22", 7.93)],
                        "eci-frontier-by-release": [("2025-06-10", 147.37), ("2026-09-22", 166.82)],
                        "horizon-80-remote-rli": [("2025-06-05", .005), ("2026-09-22", .404)],
                        "horizon-50-remote-rli": [("2025-06-05", .025), ("2026-09-22", 2.005)],
                        "rli-automation-by-release": [("2025-06-05", .83), ("2026-09-22", 21.25)],
                        "horizon-80-blended-v2": [("2025-06-10", .045), ("2026-09-22", 1.79)]}.items():
            cdb.executemany("INSERT INTO current_obs VALUES ('robots-software', ?, ?, '9999-99-99', ?, ?, ?)",
                            [(m, o, o, v, "new best by release date: ECI 1 of Opus X (released x)") for o, v in rows])
        charts = {k: f(cdb, D("2026-12-20")) for k, f in explore.kpi_charts.CHARTS.items()}
        case("KPI derivation charts draw from the ledger (and the frozen calibration file), hover = tooltips",
             all(c.startswith('<figure class="kc"><svg') for c in charts.values())
             and "Opus X, ECI 166.82 → software 7.9 h" in charts["task-horizon-timeline"]
             and charts["eci-calibration"].count("METR measured") >= 20)
        cdb.execute("UPDATE current_obs SET metric = replace(metric, '-v2', '')")
        early = explore.kpi_charts.task_horizon_timeline(cdb, D("2026-10-20"))
        case("KPI derivation charts before the 2026-11-06 refit: the first calibration's series, no ECI line "
             "or axis (it did not exist yet), the RLI conversion as before",
             "Opus X, ECI 166.82 → software 7.9 h" in early and ">ECI</text>" not in early and ">RLI</text>" in early
             and explore.kpi_charts.eci_calibration(cdb, D("2026-10-20")) == ""
             and explore.kpi_charts.rli_conversion(cdb, D("2026-10-20")).startswith('<figure class="kc"><svg'))
        cdb.execute("DELETE FROM current_obs")
        case("KPI derivation charts: nothing to draw without the series (the calibration needs only its file)",
             explore.kpi_charts.task_horizon_timeline(cdb, D("2026-12-20")) == ""
             and explore.kpi_charts.rli_conversion(cdb, D("2026-12-20")) == ""
             and "today's frontier, " not in explore.kpi_charts.eci_calibration(cdb, D("2026-12-20")))
        # the cap at a positive limit: newest first, exact omitted count; cited evidence exempt
        db = sqlite3.connect(":memory:")
        explore.build_db(db, D("2026-09-28"))
        db.row_factory = sqlite3.Row
        topic, tevs = next((t, e) for t in ("kpi", "milestone:the-bend", "milestone:the-balance")
                           if len(e := explore.topic_events(db, "climate", t)) >= 2)
        with mock.patch.object(explore, "TOPIC_EVENTS", 1):
            one = explore.evidence_fold(db, "climate", topic, None, {})
            allcited = explore.evidence_fold(
                db, "climate", topic, {"assessment_id": "x", "evidence": json.dumps([e["id"] for e in tevs])}, {})
        claim = lambda e: explore.esc(explore.headline(e))
        case("cap 1: the newest event shown, the rest counted and linked",
             claim(tevs[0]) in one and claim(tevs[1]) not in one
             and f'#{explore.topic_anchor(topic)}">{explore.events_n(len(tevs) - 1, "more ")}' in one)
        case("cap does not apply to cited evidence",
             all(claim(e) in allcited for e in tevs) and "more event" not in allcited)
        oldfirst = explore.evidence_fold(
            db, "climate", topic, {"assessment_id": "x", "evidence": json.dumps([e["id"] for e in tevs][::-1])}, {})
        case("cited evidence newest first, whatever the citation order",
             oldfirst.index(claim(tevs[0])) < oldfirst.index(claim(tevs[-1])))
        db.close()

        write(out, "events-personal.html", "not ours")
        with mock.patch.object(sys, "argv", ["explore.py", "dashboard", "--as-of", "2026-09-28",
                                             "--out", os.path.join(out, "d.html")]):
            rc = explore.main()
        case("CLI dashboard", rc == 0 and open(os.path.join(out, "d.html"), encoding="utf-8").read() == page)
        case("CLI dashboard: event logs link back to the named page; unrelated files kept",
             'href="d.html#climate"' in open(os.path.join(out, "events-climate.html"), encoding="utf-8").read()
             and os.path.exists(os.path.join(out, "events-personal.html")))

        # --- period pages and the published site ------------------------------------------
        pdir = os.path.join(root, "pilot-26H1")
        write(root, "pilot-26H1/climate.md", "# Climate\n")
        write(root, "pilot-2026-W38/climate.md", "# Climate\n")   # a period without a page: not linked
        frozen = FRAMEWORK.replace("Global emissions peak &amp; decline.", "OLD bend wording.").replace(
            "Global emissions peak & decline.", "OLD bend wording.")
        write(root, "pilot-26H1/framework.yaml", frozen)
        p = explore.period_page(pdir, note="Reconstructed *later*.")
        pg = open(p, encoding="utf-8").read()
        case("period page: as of the cutoff, with the period's frozen framework",
             "cutoff <b>2026-07-14</b>" in pg and "OLD bend wording." in pg and "peak &amp; decline" not in pg
             and "Reconstructed <i>later</i>." in pg and 'href="../"' in pg and "ledger.sqlite" not in pg)
        plog = open(os.path.join(pdir, "events-climate.html"), encoding="utf-8").read()
        case("period page: its event log is frozen next to it, as of the cutoff",
             "pilot-26H1" in plog and "2026-07-14" in plog and "late announcement" not in plog)
        write(root, "pilot-26H1/events-gone.html", "stale")
        case("period page: sections without a bulletin are marked",
             pg.count("Not covered by this period") == 1 and "late announcement" not in pg)
        try:
            explore.period_page(pdir)
            refused = False
        except ValueError:
            refused = True
        case("period page is frozen: no silent overwrite, --force replaces it",
             refused and open(p, encoding="utf-8").read() == pg
             and "Reconstructed" not in open(explore.period_page(pdir, force=True), encoding="utf-8").read())
        explore.period_page(pdir, note="Reconstructed *later*.", force=True)
        fresh = os.path.join(root, "pilot-2025")
        os.makedirs(fresh)
        explore.period_page(fresh)
        case("period page: first run freezes the current framework.yaml",
             open(os.path.join(fresh, "framework.yaml")).read() == FRAMEWORK)
        site_dir = os.path.join(out, "site")   # not in the data dir (it would look like a period dir)
        explore.site(site_dir, D("2026-09-28"))
        live = open(os.path.join(site_dir, "index.html"), encoding="utf-8").read()
        case("site: live page links the period pages (newest first), copies them",
             'Earlier periods: <a href="pilot-26H1/">pilot-26H1</a> · <a href="pilot-2025/">pilot-2025</a>' in live
             and open(os.path.join(site_dir, "pilot-26H1", "index.html"), encoding="utf-8").read() == pg
             and os.path.exists(os.path.join(site_dir, "pilot-26H1", "events-climate.html"))
             and not os.path.exists(os.path.join(site_dir, "pilot-26H1", "events-gone.html"))
             and os.path.exists(os.path.join(site_dir, "events-climate.html"))
             and not os.path.exists(os.path.join(site_dir, "pilot-2026-W38")))
        anchors, links = {}, []
        for dp, _, fs in os.walk(site_dir):
            for f in fs:
                if f.endswith(".html"):
                    h = open(os.path.join(dp, f), encoding="utf-8").read()
                    anchors[os.path.join(dp, f)] = set(re.findall(r' id="([^"]+)"', h))
                    links += [(os.path.join(dp, f), t) for t in re.findall(r'href="([^":]*#[^"]*)"', h)]
        def target(f, href):  # (page path, anchor) of a relative link
            page, frag = href.split("#", 1)
            p = os.path.normpath(os.path.join(os.path.dirname(f), page)) if page else f
            return (p if p.endswith(".html") else os.path.join(p, "index.html")), frag
        dangling = [(f, t) for f, t in links if target(f, t)[1] not in anchors.get(target(f, t)[0], set())]
        case("site: every internal #anchor link resolves (front pages, event logs, period pages)",
             links and not dangling)
        os.remove(os.path.join(pdir, "events-climate.html"))   # e.g. regenerated with no climate events
        explore.site(site_dir, D("2026-09-28"))
        case("site: published period dir mirrors the data repo (stale event log dropped)",
             not os.path.exists(os.path.join(site_dir, "pilot-26H1", "events-climate.html"))
             and os.path.exists(os.path.join(site_dir, "pilot-26H1", "index.html")))
        case("site: ledger.sqlite + old dashboard.html redirects",
             os.path.exists(os.path.join(site_dir, "ledger.sqlite"))
             and 'url=./' in open(os.path.join(site_dir, "dashboard.html")).read())

    # the counted deployment cases table (robots-hardware KPI)
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(explore.SCHEMA)
    case("cases: no deployment events, no table", explore.cases_html(db, "robots-hardware") == "")
    dep = lambda maker, customer, status, **kw: json.dumps(dict(
        {"maker": maker, "platform": "Digit", "customer": customer, "job": "moves <totes>",
         "status": status, "autonomy": "autonomously"}, **kw))
    for i, (pub, eff, d) in enumerate([
            ("2025-11-20", 1, dep("Agility", "GXO", "working", robots=3, form="bipedal humanoid")),
            ("2026-03-25", 1, dep("Agility", "Schaeffler", "working", site="Cheraw, SC")),
            ("2025-04-06", 1, dep("Figure", "BMW", "working")),
            ("2025-11-19", 1, dep("Figure", "BMW", "ended")),
            ("2026-01-01", 0, dep("UBTech", "Zeekr", "working")),          # superseded: not effective
            ("2026-02-01", 1, dep("Spirit AI", "CATL", "disputed"))]):
        db.execute("INSERT INTO events (section, id, published, effective, deployment) VALUES (?,?,?,?,?)",
                   ("robots-hardware", f"{pub}-e{i}", pub, eff, d))
    db.execute("INSERT INTO build_info VALUES ('as_of', '2026-10-18')")
    html = explore.cases_html(db, "robots-hardware")
    case("cases: at work first in order, then ended/disputed greyed; platform form, other customers, escaped",
         "The deployments we count: 2 " in html and "(and 1 since reported ended or disputed)" in html
         and html.index("GXO") < html.index("Schaeffler") < html.index("BMW")
         and "<tr class=mute>" in html and "(bipedal humanoid)" in html and "also at 1 other customer" in html
         and "&lt;totes&gt;" in html and "Zeekr" not in html)
    case("cases: the later report shows under the job, linked; a never-working case is not listed",
         "ended, reported <a href=" in html and "Spirit AI" not in html)
    db.close()
    # sparkline granularity: the longest-spanning kind, so new day points never hide years of months
    sp = sqlite3.connect(":memory:")
    sp.execute("CREATE TABLE headline_obs (section, metric, obs_kind, obs_start, obs_end, value)")
    for y, mo in [(2024, m) for m in range(1, 13)] + [(2025, m) for m in range(1, 13)]:
        end = (dt.date(y + (mo == 12), mo % 12 + 1, 1) - dt.timedelta(days=1)).isoformat()
        sp.execute("INSERT INTO headline_obs VALUES ('s','m','9999-99',?,?,1)", (f"{y}-{mo:02d}-01", end))
    for d in ("2026-01-10", "2026-01-17", "2026-01-24"):
        sp.execute("INSERT INTO headline_obs VALUES ('s','m','9999-99-99',?,?,2)", (d, d))
    pts, kind_name = explore.spark_points(sp, {"section": "s", "metric": "m", "obs_kind": "9999-99-99"})
    case("sparkline: years of months beat a few recent day points (the headline's own kind)", len(pts) == 24)
    sp.execute("DELETE FROM headline_obs WHERE obs_kind='9999-99'")
    sp.execute("INSERT INTO headline_obs VALUES ('s','m','9999-99','2026-01-01','2026-01-31',3)")
    pts, _ = explore.spark_points(sp, {"section": "s", "metric": "m", "obs_kind": "9999-99"})
    case("sparkline: a single monthly point next to day points still gives the day series", len(pts) == 3)
    sp.close()

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall explorer tests passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
