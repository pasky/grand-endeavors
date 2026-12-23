#!/usr/bin/env python3
# /// script
# dependencies = ["pyyaml"]
# ///
"""Regression tests for the deterministic ledger checks (ledger.py, kpi.py).

Run:  uv run core/tests/test_ledger.py      (no network; builds a throwaway ledger)
Each case pins a behavior that a review found broken or easy to regress.
The bulletin gate (validate.py) is tested in views/tests/test_validate.py.
"""
import csv
import datetime as dt
import json
import os
import re
import subprocess
import sys

from ledger_fixture import ev, fixture, has, kpi, ledger, obs, write_csv, write_jsonl

REAL_CORE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FAILS = []


def case(name, cond):
    if not cond:
        FAILS.append(name)
    print(("ok   " if cond else "FAIL ") + name)


def main():
    # --- number matching -----------------------------------------------------
    nums = kpi.kpi_numbers("fell −0.5% in 2016-2025, $2000/kg, 38,082 Mt, (+1.0%)")
    case("kpi_numbers keeps sign, years-as-data, thousands", {-0.5, 2000.0, 38082.0, 1.0} <= nums and -2025.0 not in nums)
    case("negative value matches unsigned prose", kpi.kpi_traceable("-0.5", {0.5}))
    case("positive value never matches negative evidence", not kpi.kpi_traceable("0.5", {-0.5}))

    # --- framework.yaml -------------------------------------------------------------
    fw = ledger.framework()
    case("framework sections = ledger.SECTIONS, in order",
         [s["id"] for s, _ in ledger.fw_sections(fw)] == ledger.SECTIONS)
    lib = open(os.path.join(ledger.ROOT, "core", "lib.sh")).read()
    case("lib.sh SECTIONS = ledger.SECTIONS",
         re.search(r'^SECTIONS="([^"]+)"', lib, re.M)[1].split() == ledger.SECTIONS)
    case("details are appended to the description as '- ' lines",
         ledger.fw_description({"description": "Robot works.", "details": ["8h+ shifts.", "No teleop."]})
         == "Robot works.\n- 8h+ shifts.\n- No teleop.")
    import subprocess
    out = subprocess.run([sys.executable, os.path.join(ledger.ROOT, "core", "ledger.py"), "items", "robots-hardware"],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    case("ledger.py items: one line per watch item (details inlined, gather.sh reads lines)",
         [ln.split("|")[0] for ln in out] == [t for t, _, _ in ledger.framework_items("robots-hardware")]
         and any(" • No teleoperation" in ln for ln in out))
    bad_fw = {"title": "t", "tagline": "t", "manifesto": "m", "endeavors": [
        {"id": "x", "title": "X", "milestones_order": "chain", "milestones": [{"slug": "a", "name": "A", "description": "d"},
                                                {"slug": "a", "name": "B", "description": "d"},
                                                {"slug": "Bad Slug", "name": "C", "description": "d"},
                                                {"slug": "g", "name": "G", "description": "d", "assumes": ""}],
         "challenges": [{"slug": "c", "name": "C"}]}, {"id": "x", "title": "X again"}]}
    errs = ledger.check_framework(bad_fw)
    case("framework check: duplicate section/slug, bad slug, missing description",
         has(errs, "duplicate section id") and has(errs, "duplicate milestones slug")
         and has(errs, "bad slug 'Bad Slug'") and has(errs, "name and description required"))
    case("framework check: assumes must be a non-empty string", has(errs, "g: assumes must be"))
    case("framework check: milestones_order is sequence or parallel", has(errs, "x: milestones_order must be"))
    case("an assumed gate is shown as the last description line",
         ledger.fw_description({"description": "P.", "details": ["x"], "assumes": "policy yields"})
         == "P.\n- x\n- *ETA assumes:* policy yields")

    # --- periods / cutoffs ------------------------------------------------------
    case("26H1 cutoff = period end + 14d", str(ledger.cutoff("26H1")) == "2026-07-14")
    case("26H1 previous cutoff = 25H2 cutoff", str(ledger.prev_cutoff("26H1")) == "2026-01-14")
    case("weekly cutoff = Sunday + 2d", str(ledger.cutoff("2026-W39")) == "2026-09-29")
    case("weekly previous cutoff is one week earlier", str(ledger.prev_cutoff("2026-W39")) == "2026-09-22")

    # --- registry ---------------------------------------------------------------
    fixture()
    reg, errs = ledger.kpi.load_registry("climate") if hasattr(ledger, "kpi") else kpi.load_registry("climate")
    case("fixture registry loads clean", errs == [] and len(reg) == 3)
    with open(f"{kpi.ROOT}/metrics/climate.csv", "a") as f:
        f.write("co2-x,ppm,monthly,7,,,NOAA monthly mean, unquoted comma here\n")
    case("registry row with an unquoted comma is rejected",
         any("wrong number of fields" in e for e in kpi.load_registry("climate")[1]))
    fixture()
    write_csv(f"{kpi.ROOT}/metrics/climate.csv", kpi.REG_COLUMNS, [])
    case("header-only registry still enforces registration",
         has(ledger.check_obs_row(dict(zip(ledger.OBS_COLUMNS, obs("co2-mlo-monthly", "2026-06", "431.43", "2026-07-07"))) | {"_line": 2},
                                  kpi.load_registry("climate")[0]), "not in the registry"))

    # --- ledger check -------------------------------------------------------------
    fixture()
    errs, warns = ledger.check_section("climate")
    case("clean fixture ledger passes", errs == [] and warns == [])
    reg = kpi.load_registry("climate")[0]
    row = lambda *a, **k: dict(zip(ledger.OBS_COLUMNS, obs(*a, **k))) | {"_line": 9}
    case("unregistered metric is an error", has(ledger.check_obs_row(row("co2-renamed", "2026-06", "1", "2026-07-07"), reg), "not in the registry"))
    case("unit drift vs registry is an error", has(ledger.check_obs_row(row("co2-mlo-annual", "2025", "1", "2026-01-10", unit="ppb"), reg), "!= registry"))
    case("rule-basis date must equal obs end + lag", has(ledger.check_obs_row(row("co2-mlo-monthly", "2026-06", "1", "2026-07-01", "rule"), reg), "rule-basis published must be"))
    case("published after retrieved is an error", has(ledger.check_obs_row(row("co2-mlo-monthly", "2026-06", "1", "2026-10-01"), reg), "published after retrieved"))
    case("published before the observed period is an error", has(ledger.check_obs_row(row("co2-mlo-annual", "2026", "1", "2025-12-01"), reg), "before the observed period"))
    topics = ledger.valid_topics("climate")
    bad = ev("2026-05-13-x", "2026-05-13", "short", topics=("nope",), sig=5)
    es = ledger.check_event(bad, "climate", topics)
    case("event schema: unknown topic, short claim, bad significance",
         has(es, "unknown topic") and has(es, "claim too short") and has(es, "significance"))
    # --- exact duplicate observations vs a same-day revert --------------------------------
    op = ledger.path("observations", "climate")
    saved = open(op).read()
    a1 = obs("co2-mlo-annual", "2024", "424.6", "2026-09-28", basis="seen")
    a2 = obs("co2-mlo-annual", "2024", "424.7", "2026-09-28", basis="seen")
    write_csv(op, ledger.OBS_COLUMNS, [a1, a1])
    dup_errs = ledger.check_section("climate")[0]
    write_csv(op, ledger.OBS_COLUMNS, [a1, a2, a1])
    rev_errs = ledger.check_section("climate")[0]
    with open(op, "w") as f:
        f.write(saved)
    b_new = obs("co2-mlo-annual", "2024", "424.7", "2026-09-29", basis="seen", retrieved="2026-09-29")
    b_old = obs("co2-mlo-annual", "2024", "424.7", "2026-09-27", basis="seen", retrieved="2026-09-27")
    w = obs("co2-mlo-annual", "2024", "424.6", "2026-09-28", basis="seen", verification="withdrawn")
    errs_of = {}
    wb = obs("co2-mlo-annual", "2024", "424.7", "2026-09-30", basis="seen", verification="withdrawn", retrieved="2026-09-30")
    wb[-1] = "wrong: a test withdrawal"
    c1 = obs("co2-mlo-annual", "2024", "424.8", "2026-09-28", basis="seen")
    for name, rows in [("stale", [a1, b_new, a1]), ("lower", [a1, b_old, a1]), ("wd", [a1, w, w]),
                       ("wd-revert", [a1, b_new, wb, c1, a1]), ("wd-noop", [a1, b_new, wb, a1])]:
        write_csv(op, ledger.OBS_COLUMNS, rows)
        errs_of[name] = ledger.check_section("climate")[0]
    with open(op, "w") as f:
        f.write(saved)
    case("an exact duplicate observation row is an error; a same-day revert (a, b, a) is not",
         has(dup_errs, "exact duplicate") and not has(rev_errs, "exact duplicate"))
    case("still duplicates: a repeat that cannot re-assert (displaced by a newer row), one past a "
         "lower-ranked row, and repeated withdrawal records",
         all(has(errs_of[n], "exact duplicate") for n in ("stale", "lower", "wd")))
    case("the duplicate check applies withdrawals: a revert past a withdrawn value is fine, a repeat of the "
         "value a withdrawal already restored is a duplicate",
         not has(errs_of["wd-revert"], "exact duplicate") and has(errs_of["wd-noop"], "exact duplicate"))

    # --- deployment cases (robots-hardware KPI) ----------------------------------------
    def dep(id_, published, maker, customer, status="working", **kw):
        d = {"maker": maker, "platform": "P1", "customer": customer, "job": "moves totes", "status": status}
        if status == "working":
            d["autonomy"] = "works autonomously"
        d.update(kw)
        return ev(id_, published, "A robot maker deployed its humanoid at a named customer in 2026.", deployment=d)
    ok = dep("2026-05-13-d", "2026-05-13", "Agility", "GXO", robots=3, form="bipedal humanoid")
    case("deployment case: a valid one passes", ledger.check_event(ok, "climate", topics) == [])
    noaut = dep("2026-05-13-d", "2026-05-13", "Agility", "GXO")
    del noaut["deployment"]["autonomy"]
    case("deployment case: working needs the source's autonomy words",
         has(ledger.check_event(noaut, "climate", topics), "needs 'autonomy'"))
    bad = dep("2026-05-13-d", "2026-05-13", "Agility", "", status="active", robots=0, colour="red")
    es = ledger.check_event(bad, "climate", topics)
    case("deployment case: empty customer, bad status, robots < 1, unknown field",
         has(es, "non-empty 'customer'") and has(es, "status must be") and has(es, "positive integer")
         and has(es, "unknown field"))
    evs = [dep("2026-01-10-a", "2026-01-10", "Agility", "GXO"),
           dep("2026-02-01-b", "2026-02-01", "Spirit AI", "CATL"),
           dep("2026-02-01-c", "2026-02-01", "Galbot", "catl ", job="carries bins"),  # same customer, new maker
           dep("2026-03-01-d", "2026-03-01", "agility", "GXO", robots=5),  # same pair, normalized
           dep("2026-04-01-e", "2026-04-01", "Figure", "BMW"),
           dep("2026-05-01-f", "2026-05-01", "Figure", "BMW", status="ended"),
           dep("2026-06-01-g", "2026-06-01", "Spirit AI", "CATL", status="disputed"),
           dep("2026-07-01-h", "2026-07-01", "UBTech", "Zeekr", status="disputed")]
    cases, tl = ledger.deployment_roster(evs)
    by = {(c["maker"], c["customer"]): c for c in cases}
    case("roster: one case per normalized (maker, customer) pair; a new maker at a customer is a new pair",
         len(cases) == 5 and by[("Agility", "GXO")]["events"] == ["2026-01-10-a", "2026-03-01-d"]
         and by[("Agility", "GXO")]["robots"] == 5 and by[("Galbot", "catl ")]["counted"])
    case("roster: ended and disputed stop counting (the case stays listed), never-working is not counted",
         not by[("Figure", "BMW")]["counted"] and by[("Figure", "BMW")]["status"] == "ended"
         and not by[("Spirit AI", "CATL")]["counted"] and not by[("UBTech", "Zeekr")]["counted"])
    case("roster timeline: one entry per date the count changes, with the count after it (an ending is a change)",
         [(t["date"], t["count"]) for t in tl]
         == [("2026-01-10", 1), ("2026-02-01", 3), ("2026-04-01", 4), ("2026-05-01", 3), ("2026-06-01", 2)]
         and tl[-2]["removed"] == ["Figure / BMW"] and tl[-1]["removed"] == ["Spirit AI / CATL"])
    upd = [dep("2026-01-10-a", "2026-01-10", "A", "B", job="loads parts in live production", site="Plant 1", robots=1),
           dep("2026-03-10-b", "2026-03-10", "A", "B", status="ended", job="a later non-production test", site="Plant 2")]
    uc = ledger.deployment_roster(upd)[0][0]
    res = upd + [dep("2026-05-10-c", "2026-05-10", "A", "B", job="loads parts again")]
    rc = ledger.deployment_roster(res)[0][0]
    case("roster: a resumed deployment counts again, described and linked by its latest working report",
         rc["counted"] and rc["job"] == "loads parts again" and rc["work_event"] == "2026-05-10-c"
         and rc["first_event"] == "2026-01-10-a" and len(rc["updates"]) == 1)
    case("roster: a later report propagates its status and is kept as an update, without overwriting the work",
         uc["job"] == "loads parts in live production" and uc["site"] == "Plant 1" and uc["robots"] == 1
         and uc["status"] == "ended" and uc["updates"] == [{"date": "2026-03-10", "status": "ended", "event": "2026-03-10-b",
                                                           "job": "a later non-production test", "site": "Plant 2"}])
    same = [dep("2026-01-10-z", "2026-01-10", "A", "B"), dep("2026-01-10-a", "2026-01-10", "A", "B", status="disputed")]
    c1, t1 = ledger.deployment_roster(same)
    case("roster: on one date a dispute wins whatever the ids; no net change, no timeline entry",
         not c1[0]["counted"] and t1 == [])
    late_end = [dep("2026-01-10-a", "2026-01-10", "A", "B"), dep("2026-02-10-b", "2026-02-10", "A", "B", status="disputed"),
                dep("2026-03-10-c", "2026-03-10", "A", "B", status="ended")]
    case("roster: an 'ended' report does not resolve a dispute",
         not ledger.deployment_roster(late_end)[0][0]["counted"]
         and ledger.deployment_roster(late_end, until="2026-01-31")[0][0]["counted"])
    case("deployment case: a non-string status is a schema error, not a crash",
         has(ledger.check_event(dep("2026-05-13-d", "2026-05-13", "A", "B", status=[]), "climate", topics), "status must be"))
    back = evs + [dep("2026-08-01-i", "2026-08-01", "Spirit AI", "CATL")]
    case("roster: a later working event re-counts a disputed case (since = its first working event)",
         [(t["date"], t["count"]) for t in ledger.deployment_roster(back)[1]][-1] == ("2026-08-01", 3)
         and next(c for c in ledger.deployment_roster(back)[0] if c["maker"] == "Spirit AI")["since"] == "2026-02-01")
    case("framework topics include fusion tech-tree branches as challenges",
         "challenge:d-t-fusion" in ledger.valid_topics("fusion") and "milestone:d-t-fusion" not in ledger.valid_topics("fusion"))
    dup = [ev("2026-05-13-a", "2026-05-13", "Global Carbon Budget final paper puts 2025 fossil CO2 at 38.1 GtCO2 up 1.0 percent."),
           ev("2026-05-14-b", "2026-05-14", "Global Carbon Budget final paper puts 2025 fossil CO2 at 38.1 GtCO2, up 1.0%, a record.")]
    case("near-duplicate claims are flagged", len(ledger.near_duplicates(dup)) == 1)
    par = [ev("2024-01-01-a", "2024-06-30", "IRENA global weighted-average LCOE of solar PV in 2024 was 43 USD/MWh."),
           ev("2024-01-01-b", "2024-06-30", "IRENA global weighted-average LCOE of onshore wind in 2024 was 34 USD/MWh.")]
    case("parallel claims with different figures are not duplicates", ledger.near_duplicates(par) == [])
    rew = [ev("2024-12-27-a", "2024-12-27", "Geoffrey Hinton estimated a 10-20% chance that AI leads to human extinction within the next 30 years."),
           ev("2024-12-27-b", "2024-12-27", "The Guardian reported that Geoffrey Hinton estimated a 10–20% chance of AI causing human extinction within 30 years.")]
    case("reworded duplicate with the same figures (10-20% = 10–20%) is flagged", len(ledger.near_duplicates(rew)) == 1)
    rep = [ev("2026-05-13-c", "2026-05-13", "The Global Carbon Budget 2025 final paper put the remaining 1.5C budget at 170 GtC."),
           ev("2026-05-13-d", "2026-05-13", "The Global Carbon Budget 2025 final paper found that total CO2 emissions grew 0.3% per year.")]
    rep[1]["sources"] = rep[0]["sources"]
    case("two findings of one report (shared URL, different figures) are not duplicates", ledger.near_duplicates(rep) == [])
    case("quantities: bare years drop, year-like quantities stay",
         kpi.quantities("In 2025, from 2016–2025 (2021), the 2030s, in 2020 after 1900 MW, 2000kg") == {1900.0, 2000.0})

    # --- assessments ---------------------------------------------------------------
    evs = {e["id"]: e for e in ledger.events("climate")}
    a = {"id": "2026-07-14-milestone-the-bend", "target": "milestone:the-bend", "status": "yellow", "label": "x",
         "made_at": "2026-07-14", "rationale": "r", "evidence": ["2026-08-27-climate-trace-h1"], "by": "t"}
    case("hindsight evidence (published after made_at) is rejected", has(ledger.check_assessment(a, topics, evs), "hindsight"))
    a["evidence"] = ["2026-05-13-gcb-final"]
    case("assessment with timely evidence passes", ledger.check_assessment(a, topics, evs) == [])

    # --- merge ------------------------------------------------------------------------
    st = f"{kpi.ROOT}/staged.jsonl"
    write_jsonl(st, [ev("2026-06-04-good", "2026-06-04", "CREA: China CO2 rose 2% year on year in Q1 2026, per Carbon Brief."),
                     ev("2026-06-05-bad", "2026-06-05", "Rejected by the verifier because the source does not say this.", status="rejected")])
    n0 = len(ledger.events("climate"))
    errs, stats = ledger.merge("climate", [st])
    case("merge admits verified, rejects the rest to ledger/rejected",
         errs == [] and stats["events_in"] == 1 and stats["events_rejected"] == 1
         and len(ledger.events("climate")) == n0 + 1 and os.path.exists(ledger.path("rejected", "climate")))
    write_jsonl(st, [ev("2026-06-06-ok", "2026-06-06", "A perfectly fine verified claim about emissions in 2026."),
                     ev("2026-06-07-broken", "2026-06-07", "x", topics=("nope",))])
    n1 = len(ledger.events("climate"))
    errs, _ = ledger.merge("climate", [st])
    case("merge is all-or-nothing on schema errors", errs != [] and len(ledger.events("climate")) == n1)
    good = ev("2026-06-06-ok", "2026-06-06", "A perfectly fine verified claim about emissions in 2026.")
    write_jsonl(st, [good, good])
    errs, stats = ledger.merge("climate", [st])
    n2 = len(ledger.events("climate"))
    errs2, stats2 = ledger.merge("climate", [st])
    case("same event twice in a batch is merged once; exact replay is a no-op",
         errs == [] and stats["events_in"] == 1 and errs2 == [] and stats2["events_replayed"] == 1
         and len(ledger.events("climate")) == n2 and ledger.check_section("climate")[0] == [])
    write_jsonl(st, [dict(good, claim="A conflicting different claim reusing an existing event id.")])
    case("conflicting replay of an existing id is rejected",
         has(ledger.merge("climate", [st])[0], "different content"))
    fix = ev("2026-06-06-ok-r2", "2026-06-06", "A perfectly fine verified claim about emissions in 2026.",
             supersedes=["2026-06-06-ok"])
    fix["sources"].append({"url": "https://x.org/second-source", "title": "t2", "primary": False})
    write_jsonl(st, [fix])
    errs, _ = ledger.merge("climate", [st])
    eff = {e["id"] for e in ledger.effective_events(ledger.events("climate"))}
    case("supersedes: correction with the same claim merges; views drop the superseded record",
         errs == [] and "2026-06-06-ok-r2" in eff and "2026-06-06-ok" not in eff)
    tomb = ev("2026-06-06-ok-r2-wd", "2026-06-06", "Withdrawn after re-verification: the source contradicts the emissions claim.",
              supersedes=["2026-06-06-ok-r2"], withdrawn=True)
    tomb["kind"] = "retraction"
    write_jsonl(st, [tomb])
    errs, _ = ledger.merge("climate", [st])
    eff = {e["id"] for e in ledger.effective_events(ledger.events("climate"))}
    case("withdrawal tombstone removes the record from views and is not itself shown",
         errs == [] and "2026-06-06-ok-r2" not in eff and "2026-06-06-ok-r2-wd" not in eff)
    case("withdrawal tombstone must be kind retraction",
         has(ledger.check_event(dict(tomb, kind="data"), "climate", topics), "tombstone"))
    bad_date = ev("2026-99-99-x", "2026-06-06", "A claim with an impossible date prefix in its id.")
    bad_date["date"] = "2026-99-99"
    case("impossible dates are rejected", has(ledger.check_event(bad_date, "climate", topics), "bad date"))
    seen = ev("2026-06-08-seen", "2026-06-08", "A claim whose publication date is only first-seen.")
    seen["published_basis"] = "seen"
    case("basis=seen requires published = retrieved", has(ledger.check_event(seen, "climate", topics), "first seen"))
    hp = lambda h: ledger.headline_problems({"claim": "Output rose 7.94% to 1,673 t in 2025.", "date": "2025", "headline": h})
    case("headline: one short line, no number the event does not state (rounding is fine)",
         hp("Output rises 8% to 1,673 tonnes") == [] and has(hp("Output rises 9% in a year"), "9") and has(hp("Output rises fast."), "full stop")
         and has(hp("Output rises 794% in a year"), "794") and has(hp("A share\u2028of 7.9%"), "one line")
         and has(hp("x " * 60), "one line") and has(hp("Output rises " + "very " * 20 + "fast"), "longer than") and has(hp("Up"), "3 words"))
    ep = ledger.path("events", "climate")
    before = open(ep).read().splitlines()
    one = json.loads(before[1])["id"]
    n = ledger.set_headlines("climate", {one: "A short line for lists"})
    after = open(ep).read().splitlines()
    rec = json.loads(after[1])
    case("set_headlines: in place, right after the claim, the other lines untouched",
         n == 1 and rec.pop("headline") == "A short line for lists" and rec == json.loads(before[1])
         and [x for i, x in enumerate(after) if i != 1] == [x for i, x in enumerate(before) if i != 1])
    try:
        ledger.set_headlines("climate", {one: "Now with 12345 invented things", "2020-01-01-nope": "Not a known event"})
        case("set_headlines: all or nothing", False)
    except ValueError:
        case("set_headlines: all or nothing", open(ep).read().splitlines() == after)
    orig = ev("2026-06-12-replay", "2026-06-12", "A claim merged once and then given a headline in place.")
    write_jsonl(st, [orig]); ledger.merge("climate", [st])
    ledger.set_headlines("climate", {orig["id"]: "A claim gets its headline"})
    errs, stats = ledger.merge("climate", [st])
    case("replaying a staged event whose headline was filled since is a no-op", errs == [] and stats["events_replayed"] == 1)
    case("set_headlines(replace=False) leaves an existing headline",
         ledger.set_headlines("climate", {orig["id"]: "Another line for it"}, replace=False) == 0)
    write_jsonl(ep, [json.loads(x) for x in before])
    unv = ev("2026-06-09-unv", "2026-06-09", "A claim that the verifier never looked at at all.", status="unverified")
    write_jsonl(st, [unv])
    case("lint --final rejects leftover unverified records", has(ledger.lint("climate", [st], final=True), "still unverified"))
    fresh = ev("2026-06-10-fresh", "2026-06-10", "A new staged claim linted next to existing legacy records.",
               status="unverified") | {"collector": "gather:climate/x@t"}
    write_jsonl(st, [fresh])
    case("intake must write a headline", has(ledger.lint("climate", [st]), "missing 'headline'"))
    write_jsonl(st, [fresh | {"verification": {"status": "verified", "by": "t", "at": "2026-09-28"}}])
    case("a verifier cannot drop the headline", has(ledger.lint("climate", [st], final=True), "missing 'headline'"))
    write_jsonl(st, [fresh | {"headline": "A new claim is staged"}])
    case("lint passes staged records alongside existing legacy records (no status false positives)",
         ledger.lint("climate", [st]) == [])
    so = f"{kpi.ROOT}/staged.csv"
    write_csv(so, ledger.OBS_COLUMNS, [obs("co2-mlo-annual", "2024", "424.610", "2025-01-10", "rule", verification="collector")])
    errs, stats = ledger.merge("climate", [], [so])
    case("numerically equal re-observation is not a revision", errs == [] and stats["obs_dup"] == 1 and stats["obs_in"] == 0)
    for v, when in (("425", "2026-09-01"), ("424.61", "2026-09-02")):
        write_csv(so, ledger.OBS_COLUMNS, [obs("co2-mlo-annual", "2024", v, when, "seen", verification="collector", retrieved=when)])
        ledger.merge("climate", [], [so])
    case("revision back to an earlier value is recorded (compared with the EFFECTIVE row)",
         ledger.obs_as_of("climate")[("co2-mlo-annual", "2024")]["value"] == "424.61")
    write_csv(so, ledger.OBS_COLUMNS, [obs("co2-mlo-monthly", "2025-11", "426.46", "2025-12-07", "rule", verification="collector")])
    errs, stats = ledger.merge("climate", [], [so])
    case("verified value supersedes the legacy one despite an earlier publication date",
         errs == [] and stats["obs_in"] == 1 and ledger.obs_as_of("climate")[("co2-mlo-monthly", "2025-11")]["value"] == "426.46")

    # --- observation withdrawal ------------------------------------------------------------
    def wd(o, v, when, note="the source never published this value"):
        r = obs("co2-mlo-annual", o, v, when, "seen", verification="withdrawn", retrieved=when)
        r[10] = note
        return r
    write_csv(so, ledger.OBS_COLUMNS, [wd("2024", "424.61", "2026-09-10")])   # the effective value (revision chain above)
    errs, stats = ledger.merge("climate", [], [so])
    t = ledger.obs_as_of("climate")
    case("withdrawn value drops out; the next-best non-withdrawn row is effective again",
         errs == [] and stats["obs_in"] == 1 and t[("co2-mlo-annual", "2024")]["value"] == "425")
    case("withdrawal is as-of: before it was known, the value still shows",
         ledger.obs_as_of("climate", ledger.day("2026-09-09"))[("co2-mlo-annual", "2024")]["value"] == "424.61")
    write_csv(so, ledger.OBS_COLUMNS, [obs("co2-mlo-annual", "2024", "424.61", "2026-09-11", "seen",
                                           verification="collector", retrieved="2026-09-11")])
    errs, stats = ledger.merge("climate", [], [so])
    case("a re-fetch of a withdrawn value is a no-op (not re-admitted daily)",
         errs == [] and stats["obs_withdrawn"] == 1 and stats["obs_in"] == 0)
    write_csv(so, ledger.OBS_COLUMNS, [wd("2024", "425", "2026-09-12")])
    errs, _ = ledger.merge("climate", [], [so])
    case("withdrawing every value leaves the metric@obs without an effective row",
         errs == [] and ("co2-mlo-annual", "2024") not in ledger.obs_as_of("climate")
         and ledger.check_section("climate")[0] == [])
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                                    "gather", "collectors"))
    import common
    fresh = dict(zip(ledger.OBS_COLUMNS, obs("co2-mlo-annual", "2024", "424.9", "2025-01-10", "rule",
                                             verification="collector", retrieved="2026-09-20")))
    case("collector: a replacement for an all-withdrawn metric@obs is a revision dated first seen (not backdated)",
         common.mark_revisions([fresh], ledger.observations("climate"))[0]["published"] == "2026-09-20")
    write_csv(so, ledger.OBS_COLUMNS, [wd("2023", "421.5", "2026-09-13"),
                                       obs("co2-mlo-annual", "2023", "421.5", "2026-09-01", "seen",
                                           verification="collector", retrieved="2026-09-01")])
    errs, _ = ledger.merge("climate", [], [so])
    case("a batch may stage a value and its withdrawal in either order",
         errs == [] and ledger.obs_as_of("climate")[("co2-mlo-annual", "2023")]["value"] == "421.08")
    write_csv(so, ledger.OBS_COLUMNS, [wd("2024", "999", "2026-09-13")])
    case("withdrawal of a value that was never recorded is an error",
         has(ledger.merge("climate", [], [so])[0], "no such row was known"))
    write_csv(so, ledger.OBS_COLUMNS, [wd("2023", "421.08", "2026-09-13", note="")])
    case("withdrawal needs a note", has(ledger.merge("climate", [], [so])[0], "needs a note"))

    # --- verification-review regressions -----------------------------------------------------
    fixture()
    so = f"{kpi.ROOT}/staged.csv"
    write_csv(so, ledger.OBS_COLUMNS, [
        obs("co2-mlo-annual", "2024", "425", "2026-09-01", "seen", verification="collector", retrieved="2026-09-01"),
        obs("co2-mlo-annual", "2024", "426", "2026-09-02", "seen", verification="collector", retrieved="2026-09-02"),
        obs("co2-mlo-annual", "2023", "1", "2026-09-02", "seen", verification="rejected", retrieved="2026-09-02")])
    e1, _ = ledger.merge("climate", [], [so])
    n_rej = len(ledger.load_jsonl(ledger.path("rejected", "climate")))
    e2, st2 = ledger.merge("climate", [], [so])
    case("observation batch replay (two revisions + a reject) is a full no-op",
         e1 == [] and e2 == [] and st2["obs_in"] == 0 and n_rej == len(ledger.load_jsonl(ledger.path("rejected", "climate")))
         and ledger.check_section("climate")[0] == [])
    open(os.path.join(kpi.ROOT, "ledger", ".lock-climate"), "w").close()   # empty leftover lock file
    case("an empty leftover lock file does not block merges (OS-held flock)", ledger.merge("climate", [], [so])[0] == [])
    stg = f"{kpi.ROOT}/chain.jsonl"
    same = "The same corrected claim text appears in a three-record replacement chain."
    write_jsonl(stg, [ev("2026-06-11-a", "2026-06-11", same),
                      ev("2026-06-11-c", "2026-06-11", same, supersedes=["2026-06-11-a"]),
                      ev("2026-06-11-b", "2026-06-11", same, supersedes=["2026-06-11-c"])])
    case("supersedes chains validate independently of record order",
         ledger.merge("climate", [stg])[0] == [] and ledger.check_section("climate")[0] == [])
    cyc = [ev("2026-06-12-x", "2026-06-12", "Cycle member one with its own distinct claim text here.", supersedes=["2026-06-12-y"]),
           ev("2026-06-12-y", "2026-06-12", "Cycle member two with a different distinct claim text.", supersedes=["2026-06-12-x"])]
    case("supersedes cycles are rejected", has(ledger.validate_state("climate", cyc, [], [])[0], "cycle"))
    # stale: same-day and late-discovered evidence
    fixture()
    a = {"id": "2026-09-28-milestone-the-bend", "target": "milestone:the-bend", "status": "yellow", "label": "x",
         "made_at": "2026-09-28", "rationale": "r", "evidence": ["2026-05-13-gcb-final"], "by": "t"}
    write_jsonl(f"{kpi.ROOT}/a.jsonl", [a])
    ledger.merge("climate", [], [], [f"{kpi.ROOT}/a.jsonl"])
    until = __import__("datetime").date(2026, 9, 29)
    fresh = lambda: [t for t, _ in ledger.stale_targets("climate", until)]
    case("sealed assessment is not stale without new evidence", "milestone:the-bend" not in fresh())
    write_jsonl(stg, [ev("2026-09-20-late-found", "2026-09-20", "A late-discovered September item about the emissions peak question.")])
    ledger.merge("climate", [stg])
    case("late-discovered evidence (published before made_at) makes the assessment stale", "milestone:the-bend" in fresh())
    write_jsonl(stg, [ev("2026-03-01-dac", "2026-03-01", "A direct air capture plant stores its first thousand tonnes.",
                         topics=("challenge:permanent-removal",))])
    ledger.merge("climate", [stg])
    write_jsonl(f"{kpi.ROOT}/c.jsonl", [{
        "id": "2026-09-28-challenge-permanent-removal", "target": "challenge:permanent-removal", "status": "green",
        "label": "Advancing: x", "made_at": "2026-09-28", "rationale": "r", "evidence": ["2026-03-01-dac"], "by": "t",
        "rubric": "v6", "basis": {"rule": "x", "window": {"from": "2025-09-28", "to": "2026-09-28"}, "prospects": "x",
                                 "advances": [{"event": "2026-03-01-dac", "what": "x", "substantive": True}],
                                 "setbacks": [], "prev": None, "change_note": "x"}}])
    case("challenge assessment merges clean", ledger.merge("climate", [], [], [f"{kpi.ROOT}/c.jsonl"])[0] == [])
    stale_c = lambda d: "challenge:permanent-removal" in [t for t, _ in ledger.stale_targets("climate", d)]
    case("a challenge is stale once the advance it relied on leaves the 12-month window",
         not stale_c(dt.date(2027, 2, 28)) and stale_c(dt.date(2027, 3, 2)))
    fresh_c = not stale_c(dt.date(2026, 9, 29))
    write_jsonl(stg, [ev("2026-09-10-plant-cancelled", "2026-09-10", "A storage plant was cancelled after failing tests.",
                         topics=("kpi",), kind="setback")])
    ledger.merge("climate", [stg])
    case("a setback under another topic of the section makes a challenge stale (§7 seeks them section-wide)",
         fresh_c and stale_c(dt.date(2026, 9, 29)))
    case("assessment ties on made_at: the later appended record wins",
         (write_jsonl(ledger.path("assessments", "climate"), [dict(a, id="x-9", label="old"), dict(a, id="x-10", label="new")]) or True)
         and ledger.assessment_as_of("climate", until)["milestone:the-bend"]["label"] == "new")

    # --- status rubric v1 (gather/RUBRIC.md) ----------------------------------------------------------
    fixture()
    evs = {e["id"]: e for e in ledger.events("climate")}
    topics = ledger.valid_topics("climate")
    base = {"target": "milestone:the-bend", "made_at": "2026-07-14", "rationale": "r", "by": "t",
            "evidence": ["2026-05-13-gcb-final"], "rubric": "v1",
            "basis": {"rule": "x", "eta": "x", "path": "x", "blockers": "x", "prev": None, "change_note": "x"}}
    A = lambda **k: dict(base, id=k.pop("id", "a1"), status=k.pop("status", "red"), label=k.pop("label", "Distant: x"), **k)
    case("rubric: verdict word must match the status", has(ledger.check_assessment(A(label="Worsening: x"), topics, evs), "verdict"))
    case("rubric: a 'Stale (data to YYYY): ' prefix before the verdict is allowed",
         ledger.check_assessment(A(label="Stale (data to 2021): Distant: x"), topics, evs) == [])
    case("rubric: milestone basis fields are required",
         has(ledger.check_assessment(A(basis={"rule": "x"}), topics, evs), "basis"))
    case("rubric: 'achieved' needs a verified achievement event",
         has(ledger.check_assessment(A(status="achieved", label="Achieved: x"), topics, evs), "achievement"))
    case("rubric: 'achieved' is for milestones only",
         has(ledger.check_assessment(A(target="kpi", status="achieved", label="Achieved: x"), topics, evs), "milestones only"))
    # challenges (gather/RUBRIC.md §7): momentum over the 12 months to made_at
    cev = dict(evs, **{i: ev(i, i[:10], f"Removal result {i}.", topics=("challenge:permanent-removal",))
                       for i in ("2025-09-01-old", "2026-03-01-dac", "2026-09-01-plant-closes")})
    win = {"from": "2025-10-01", "to": "2026-10-01"}
    big = {"event": "2026-03-01-dac", "what": "x", "substantive": True}
    def C(b=None, **k):
        k = {"target": "challenge:permanent-removal", "made_at": "2026-10-01", "rubric": "v6",
             "evidence": ["2026-03-01-dac", "2025-09-01-old", "2026-09-01-plant-closes"], **k}
        return dict(A(**k), basis=dict({"rule": "x", "window": win, "advances": [big], "setbacks": [],
                                        "prospects": "x", "prev": None, "change_note": "x"}, **(b or {})))
    ca = lambda **k: ledger.check_assessment(C(**k), topics, cev)
    case("challenge: a substantive advance in the window makes Advancing (green) valid",
         ca(status="green", label="Advancing: x") == [])
    case("challenge: its own verdict words; milestone verdicts are refused",
         has(ca(status="green", label="On track: x"), "verdict"))
    case("challenge: the verdict follows the basis (green needs a substantive advance, Stalled none, "
         "Inching only small ones, Setback a setback)",
         has(ca(status="green", label="Advancing: x", b={"advances": [dict(big, substantive=False)]}), "substantive")
         and has(ca(status="red", label="Stalled: x"), "no advance")
         and has(ca(status="red", label="Stalled: x", b={"advances": [],
                    "setbacks": [{"event": "2026-09-01-plant-closes", "what": "x"}]}), "no setback")
         and has(ca(status="yellow", label="Inching: x"), "none of them substantive")
         and ca(status="yellow", label="Inching: x", b={"advances": [dict(big, substantive=False)]}) == []
         and has(ca(status="red", label="Setback: x"), "needs a setback")
         and ca(status="red", label="Setback: x",
                b={"setbacks": [{"event": "2026-09-01-plant-closes", "what": "x"}]}) == [])
    case("challenge: the window is the 12 months to made_at, and its events are evidence dated inside it",
         has(ca(status="green", label="Advancing: x", b={"window": {"from": "2025-01-01", "to": "2026-10-01"}}), "window")
         and has(ca(status="green", label="Advancing: x",
                    b={"advances": [dict(big, event="2025-09-01-old")]}), "outside the window")
         and has(ca(status="green", label="Advancing: x", evidence=["2025-09-01-old"]), "not in evidence"))
    cev["2026-03-01-dac"]["verification"] = {"status": "legacy"}
    case("challenge: legacy evidence cannot be a substantive advance",
         has(ca(status="green", label="Advancing: x"), "not a verified event"))
    cev["2026-03-01-dac"]["verification"] = {"status": "verified"}
    cev["2025-09-01-old"].update(date="2025", published="2025-09-01")
    case("challenge: a partial date ends no later than its publication",
         has(ca(status="green", label="Advancing: x", b={"advances": [dict(big, event="2025-09-01-old")]}),
             "outside the window"))
    ub = {k: "x" for k in ledger.BASIS_UNKNOWN}
    case("challenge: 'unknown' only without any verified event on it",
         has(ca(status="unknown", label="Unassessed: x", b=ub), "not 'unknown'"))
    case("challenge: an 'unknown' made before its events entered the ledger stays valid",
         not has(ca(status="unknown", label="Unassessed: x", b=ub, made_at="2026-09-27"), "not 'unknown'"))
    small = {"event": "2026-03-01-dac", "what": "x", "substantive": False}
    v7 = lambda st, lab, adv, **b: ca(status=st, label=lab, rubric="v7", b=dict(advances=adv, **b))
    case("challenge v7: every advance says whether it is corroborated; a substantive one must be",
         has(v7("green", "Advancing: x", [big]), "needs corroborated")
         and has(v7("green", "Advancing: x", [dict(big, corroborated=False)]), "must be corroborated")
         and v7("green", "Advancing: x", [dict(big, corroborated=True)]) == [])
    case("challenge v7: Inching needs a corroborated advance; claims only are Stalled",
         has(v7("yellow", "Inching: x", [dict(small, corroborated=False)]), "needs corroborated advances")
         and v7("yellow", "Inching: x", [dict(small, corroborated=True)]) == []
         and v7("red", "Stalled: x", [dict(small, corroborated=False)]) == []
         and has(v7("red", "Stalled: x", [dict(small, corroborated=True)]), "no corroborated advance"))
    case("challenge v6 records keep their rules (no corroborated field)",
         ca(status="yellow", label="Inching: x", b={"advances": [small]}) == [])
    case("rubric v7 changed only challenge rules: a milestone cannot take its correction, a challenge can",
         has(ledger.check_assessment(A(rubric="v7", rubric_correction="v7"), topics, cev), "changed only the rules")
         and not has(v7("green", "Advancing: x", [dict(big, corroborated=True)], ), "changed only the rules"))
    case("challenge v7: an advance may be dated apart from its event (result_date: when its finding first "
         "became public), never after the event's publication",
         has(v7("green", "Advancing: x", [dict(big, corroborated=True, result_date="2024-11")]), "outside the window")
         and has(v7("green", "Advancing: x", [dict(big, corroborated=True, result_date="2026-04")]), "no later than")
         and v7("green", "Advancing: x", [dict(big, corroborated=True, result_date="2026-02")]) == [])
    cprev = C(id="cp", status="green", label="Advancing: x", made_at="2026-10-01")
    cnext = C(id="cn", status="red", label="Stalled: x", made_at="2027-02-01", evidence=["2026-03-01-dac"],
              b={"window": {"from": "2026-02-01", "to": "2027-02-01"}, "advances": []})
    case("challenge hysteresis: a status change without new evidence is allowed only once the relied-on "
         "advance has left the window",
         ledger.check_hysteresis("climate", [cprev, dict(cnext, made_at="2027-04-01")], cev) == []
         and has(ledger.check_hysteresis("climate", [cprev, cnext], cev), "hysteresis"))
    evs2 = dict(evs, **{"2026-08-01-late": ev("2026-08-01-late", "2026-08-01", "A later verified event about emissions peaking globally.")})
    prev = A(id="p", status="yellow", label="Progressing: x", made_at="2026-07-14")
    flip = A(id="f", made_at="2026-09-28")
    case("hysteresis: status change without newer evidence is rejected",
         has(ledger.check_hysteresis("climate", [prev, flip], evs2), "hysteresis"))
    case("hysteresis: status change backed by newer evidence passes",
         ledger.check_hysteresis("climate", [prev, dict(flip, evidence=["2026-08-01-late"])], evs2) == [])
    corr = dict(flip, rubric_correction="v1")
    pre = {k: v for k, v in prev.items() if k not in ("rubric", "basis")}
    case("hysteresis: a rubric correction may re-judge a pre-rubric record, never a v1 record",
         ledger.check_hysteresis("climate", [pre, corr], evs2) == []
         and has(ledger.check_hysteresis("climate", [prev, corr], evs2), "already under rubric v1"))
    corr2 = dict(flip, rubric="v2", rubric_correction="v2",
                 basis=dict(base["basis"], eta={"p10": 2035, "p50": 2040, "p90": None, "method": "m", "calc": "c", "cruxes": "x"}))
    case("hysteresis: a v2 correction may re-judge a v1 record, never a v2 one",
         ledger.check_hysteresis("climate", [prev, corr2], evs2) == []
         and has(ledger.check_hysteresis("climate", [dict(prev, rubric="v2"), corr2], evs2), "already under rubric v2"))
    down = dict({k: v for k, v in corr2.items() if k != "rubric_correction"}, id="d", rubric="v1", made_at="2026-09-29")
    case("hysteresis: an older-rubric record after a newer one (a parallel branch) is a judgment like any other "
         "and may be corrected, but it corrects nothing itself",
         ledger.check_hysteresis("climate", [prev, corr2, down], evs2) == []
         and ledger.check_hysteresis("climate", [prev, corr2, down, dict(corr2, id="e", made_at="2026-09-30")], evs2) == []
         and has(ledger.check_hysteresis("climate", [prev, corr2, dict(down, rubric_correction="v1")], evs2), "older than"))
    aud = dict(flip, audit_correction="2026-10-14-r1")
    case("hysteresis: an audit correction may re-judge once per target per audit",
         ledger.check_hysteresis("climate", [prev, aud], evs2) == []
         and has(ledger.check_hysteresis("climate", [prev, aud, dict(aud, id="g", status="yellow", label="Progressing: x",
                                                                   made_at="2026-09-29")], evs2), "already applied"))
    os.makedirs(os.path.join(ledger.DATA, ledger.AUDITS_DIR, "2026-10-14-r1"), exist_ok=True)
    case("rubric: audit_correction must name an existing audit directory",
         not has(ledger.check_assessment(aud, topics, evs), "audit_correction")
         and has(ledger.check_assessment(dict(aud, audit_correction="nope"), topics, evs), "audit_correction"))
    case("rubric: rubric_correction must match the record's rubric",
         has(ledger.check_assessment(dict(corr2, rubric_correction="v1"), topics, evs), "rubric_correction"))
    eta = {"p10": 2029, "p50": 2032, "p90": 2040, "method": "trend", "calc": "log(31)/log(1.45)", "cruxes": "x"}
    V2 = lambda e, **k: A(rubric="v2", basis=dict(base["basis"], eta=e), **k)
    case("rubric v2: a structured milestone ETA passes",
         ledger.check_assessment(V2(eta, status="yellow", label="Progressing: x, ETA ~2032"), topics, evs) == [])
    case("rubric v2: a free-text ETA is rejected", has(ledger.check_assessment(V2("5-10 years"), topics, evs), "basis.eta"))
    case("rubric v2: ETA keys are required",
         has(ledger.check_assessment(V2({"p50": 2032}), topics, evs), "missing"))
    case("rubric v2: p10 <= p50 <= p90", has(ledger.check_assessment(V2(dict(eta, p10=2033)), topics, evs), "p10 <= p50"))
    case("rubric v2: p90 may be null (maybe never)", ledger.check_assessment(V2(dict(eta, p90=None)), topics, evs) == [])
    case("rubric v2: years must be integers", has(ledger.check_assessment(V2(dict(eta, p50="2032")), topics, evs), "calendar year"))
    case("rubric v2: a yellow median must be within 10 years of made_at",
         has(ledger.check_assessment(V2(dict(eta, p50=2037, p90=2050), status="yellow", label="Progressing: x"),
                                     topics, evs), "p50 <= 2036"))
    case("rubric v2: a green median must be within 5 years of made_at",
         has(ledger.check_assessment(V2(eta, status="green", label="On track: x"), topics, evs), "p50 <= 2031"))
    case("rubric v2: an achieved milestone needs no ETA forecast",
         not has(ledger.check_assessment(V2("done", status="achieved", label="Achieved: x"), topics, evs), "basis.eta"))
    case("rubric v1 records keep their free-text ETA", ledger.check_assessment(A(), topics, evs) == [])
    e4 = dict(eta, p_achieved=0.95)
    V4 = lambda e, **k: A(rubric="v4", basis=dict(base["basis"], eta=e), **k)
    case("rubric v4: p_achieved is required", has(ledger.check_assessment(V4(eta), topics, evs), "p_achieved"))
    case("rubric v4: a likely milestone has all three quantiles",
         ledger.check_assessment(V4(e4, status="yellow", label="Progressing: x, ETA ~2032"), topics, evs) == [])
    case("rubric v4: p90 must be null when p_achieved < 0.9",
         has(ledger.check_assessment(V4(dict(e4, p_achieved=0.6)), topics, evs), "p90 must be null"))
    unlikely = dict(e4, p_achieved=0.2, p50=None, p90=None)
    case("rubric v4: a milestone that probably fails has no median and is red",
         ledger.check_assessment(V4(unlikely, label="Distant: x, P(by 2100) 20%"), topics, evs) == []
         and has(ledger.check_assessment(V4(unlikely, status="yellow", label="Progressing: x"), topics, evs),
                 "must be red"))
    case("rubric v4: a median year must not be reported conditional on success",
         has(ledger.check_assessment(V4(dict(unlikely, p50=2100)), topics, evs), "p50 must be null"))
    case("rubric v4: quantiles are capped at 2100 (later = null)",
         has(ledger.check_assessment(V4(dict(e4, p_achieved=1, p90=2150)), topics, evs), "<= 2100")
         and ledger.check_assessment(V4(dict(e4, p_achieved=1, p90=2100)), topics, evs) == [])
    case("rubric v4: p_achieved must be a probability",
         has(ledger.check_assessment(V4(dict(e4, p_achieved=1.5)), topics, evs), "probability"))
    na = V2(eta, id="n", target="milestone:the-nature-author", status="yellow", label="Progressing: x, ETA ~2032")
    na_ok = V2(dict(eta, assumes="journals credit AI"), id="n2", target="milestone:the-nature-author",
               status="yellow", label="Progressing: x, ETA ~2032*", made_at="2026-08-01")
    case("assumed gate: the latest assessment of a gated milestone needs eta.assumes + 'ETA ~YYYY*' (warning)",
         has(ledger.check_assumed_gates("robots-software", [na]), "assumed gate")
         and ledger.check_assumed_gates("robots-software", [na, na_ok]) == []
         and ledger.check_assumed_gates("climate", [dict(na, target="milestone:the-bend")]) == [])
    case("assumed gate: a malformed basis is reported, not a crash",
         has(ledger.check_assumed_gates("robots-software", [dict(na, basis="not an object")]), "assumed gate"))
    write_csv(f"{kpi.ROOT}/metrics/robots-software.csv", kpi.REG_COLUMNS,
              [["metr-50-horizon", "min", "irregular", "", "", "", "d"], ["metr-50-horizon-by-release", "min", "irregular", "", "", "", "d"]])
    drv = V2(dict(eta, calc="driver robots-software metr-50-horizon-by-release: 17 h; x"), id="dv", status="yellow",
             label="Progressing: x, ETA ~2032", made_at="2026-09-29")
    write_jsonl(ledger.path("assessments", "climate"), [drv])
    case("drivers: another section's series cited in the latest ETA calc (whole metric ids only)",
         ledger.foreign_drivers("climate") == [("milestone:the-bend", "robots-software", "metr-50-horizon-by-release")])
    os.remove(f"{kpi.ROOT}/metrics/robots-software.csv")
    old = dict(drv, id="dv0", made_at="2026-09-01", by="assess:20260901T000000Z")  # superseded: its notes are not required
    cur = dict(drv, by="assess:20260929T120000Z:deep")  # the fallback-mode suffix is not part of the run id
    missing = ledger.check_notes("climate", [old, cur])
    note = ledger.notes_path("climate", "20260929T120000Z")
    os.makedirs(os.path.dirname(note), exist_ok=True)
    open(note, "w").write("## milestone:the-bend\n")
    present = ledger.check_notes("climate", [old, cur])
    orphan = ledger.check_notes("climate", [dict(cur, by="owner")])
    rev = ledger.review_path("climate", "20260929T120000Z")
    open(rev, "w").write("# Review round 1\n\nx\nMAJOR: 2\n\n# Remaining\n\nMAJOR: 1\n")
    left = ledger.check_notes("climate", [old, cur])
    achieved = ledger.check_notes("climate", [old, dict(cur, status="achieved")])
    open(rev, "w").write("x\nMAJOR: 0\n")
    clean_rev = ledger.check_notes("climate", [old, cur])
    # per-target counts: only the Remaining block's lines count (round 1's own lines are history)
    open(rev, "w").write("# Review round 1\n\nx\nMAJOR milestone:the-bend: 2\nMAJOR milestone:other: 0\nMAJOR: 2\n\n"
                         "# Remaining\n\nMAJOR milestone:other: 1\nMAJOR milestone:the-bend: 0\nMAJOR: 1\n")
    per = [ledger.review_major("climate", "20260929T120000Z", t) for t in
           ("milestone:the-bend", "milestone:other", "milestone:unlisted", None)]
    other = dict(cur, id="dv-o", target="milestone:other")
    per_warn = ledger.check_notes("climate", [old, cur, other])
    os.remove(rev)
    os.remove(note)
    case("notes: a current run's last review round with MAJOR findings left warns; its review file is no orphan",
         len(left) == 1 and has(left, "1 unresolved MAJOR") and clean_rev == [] and has(achieved, "unresolved MAJOR"))
    case("notes: per-target review counts (old files: the run total for every target) warn only the target "
         "with findings left",
         per == [0, 1, 1, 1] and [w.split(":")[0] for w in per_warn if "unresolved MAJOR" in w] == ["assessment dv-o"]
         and has(left, "milestone:the-bend has 1 unresolved MAJOR"))
    cev = {i: ev(i, d, f"Claim {i} about emissions.") for i, d in
           (("2026-01-01-x", "2026-01-01"), ("2026-01-01-x-rv", "2026-05-01"), ("2026-02-01-y-wd", "2026-02-01"))}
    cev["2026-02-01-y-wd"]["withdrawn"] = True
    sup = {"2026-01-01-x": "2026-01-01-x-rv", "2026-02-01-y": "2026-02-01-y-wd"}
    v5 = dict(drv, rubric="v5", evidence=["2026-01-01-x"], made_at="2026-06-01",
              basis=dict(drv["basis"], eta=dict(drv["basis"]["eta"], calc="from 2026-01-01-x; 2026-02-01-y-wd withdrawn")))
    ce, cw = ledger.check_citations([v5], cev, sup)
    case("citations: a v5 record must not rely on a superseded record (evidence or calc); a tombstone only in calc",
         len(ce) == 1 and has(ce, "superseded by 2026-01-01-x-rv") and cw == []
         and has(ledger.check_citations([dict(v5, evidence=["2026-02-01-y-wd"])], cev, sup)[0], "tombstone"))
    case("citations: not superseded yet at made_at is fine; an older-rubric latest record only warns",
         ledger.check_citations([dict(v5, made_at="2026-04-01")], cev, sup) == ([], [])
         and ledger.check_citations([dict(v5, rubric="v4")], cev, sup)[0] == []
         and has(ledger.check_citations([dict(v5, rubric="v4")], cev, sup)[1], "superseded"))
    calc_only = dict(v5, evidence=["2026-01-01-x-rv"], basis=dict(v5["basis"], eta=dict(v5["basis"]["eta"],
                     calc="was 2026-01-01-x-, now 2026-01-01-x-rv; rs: 2026-01-02-f, 2026-09-01-late")))
    write_jsonl(ledger.path("events", "robots-software"), [ev("2026-01-02-f", "2026-01-02", "Old.", topics=("kpi",)),
                ev("2026-03-01-f-rv", "2026-03-01", "New.", topics=("kpi",), supersedes=["2026-01-02-f"]),
                ev("2026-09-01-late", "2026-09-01", "Late.", topics=("kpi",))])
    ce = ledger.check_citations([calc_only], cev, sup, "climate")[0]
    os.remove(ledger.path("events", "robots-software"))
    case("citations: ids in calc are checked too (trailing '-' stripped), across sections, incl. hindsight",
         len(ce) == 3 and has(ce, "'2026-01-01-x', which is superseded") and has(ce, "by 2026-03-01-f-rv")
         and has(ce, "'2026-09-01-late', which was published after made_at"))
    case("notes: the current milestone ETA's run needs committed working; manual records and orphan notes warn",
         len(missing) == 1 and has(missing, "20260929T120000Z.md is missing") and present == []
         and has(orphan, "no assess run") and has(orphan, "no assessment record"))
    unk = dict(A(id="u", target="kpi", status="unknown", label="Unassessed: no series"), evidence=[],
               basis={k: "x" for k in ledger.BASIS_UNKNOWN})
    case("rubric: 'unknown' needs no evidence and its own basis", ledger.check_assessment(unk, topics, evs) == [])
    write_csv(f"{kpi.ROOT}/metrics/kpi-assessment.csv", ["section", "assessed_metric", "goal_direction", "trend_window",
              "pace_benchmark", "benchmark_tier", "benchmark_source"], [["climate", "co2-mlo-annual", "down", "x", "x", "1", "x"]])
    kb = {k: "x" for k in ledger.BASIS_KPI}
    kp = dict(A(id="kp", target="kpi", status="yellow", label="Progressing: x", made_at="2025-06-01"), basis=kb)
    kf = dict(A(id="kf", target="kpi", status="red", label="Regressing: x", made_at="2026-02-01"), basis=kb)
    case("hysteresis: a KPI status change may rest on a newer observation of its assessed metric",
         ledger.check_hysteresis("climate", [kp, kf], evs2, ledger.observations("climate")) == [])
    kq = dict(kf, made_at="2025-09-01", evidence=[])
    case("hysteresis: a year after the previous KPI assessment its status may change without new evidence",
         ledger.check_hysteresis("climate", [kp, dict(kq, made_at="2026-06-01")], evs2) == []
         and has(ledger.check_hysteresis("climate", [kp, kq], evs2), "hysteresis"))
    write_jsonl(f"{kpi.ROOT}/k.jsonl", [dict(kp, made_at="2026-09-28")])
    ledger.merge("climate", [], [], [f"{kpi.ROOT}/k.jsonl"])
    stale_k = lambda d: "kpi" in [t for t, _ in ledger.stale_targets("climate", d)]
    case("the KPI is stale a year after its latest assessment (its window has moved)",
         not stale_k(dt.date(2027, 9, 27)) and stale_k(dt.date(2027, 9, 28)))
    case("kpi spec: an assessed metric that is not required (yet) is an error; the hint names an ended week",
         has(ledger.check_kpi_spec("climate", dt.date(2026, 10, 17)), "not required as of 2026-10-17")
         and has(ledger.check_kpi_spec("climate", dt.date(2026, 10, 17)), "last week 2026-W41"))
    write_csv(f"{kpi.ROOT}/metrics/kpi-assessment.csv", ["section", "assessed_metric", "goal_direction", "trend_window",
              "pace_benchmark", "benchmark_tier", "benchmark_source"], [["climate", "co2-mlo-monthly", "down", "x", "x", "1", "x"],
                                                                     ["health", "nope", "up", "x", "x", "1", "x"]])
    case("kpi spec: required from a period whose END has passed is clean, not before it",
         ledger.check_kpi_spec("climate", dt.date(2026, 6, 30)) == []
         and has(ledger.check_kpi_spec("climate", dt.date(2026, 6, 29)), "not required"))
    case("kpi spec: an assessed metric missing from the registry is an error",
         has(ledger.check_kpi_spec("health", dt.date(2026, 10, 17)), "not in metrics/health.csv"))
    os.remove(f"{kpi.ROOT}/metrics/kpi-assessment.csv")
    kpi_a = dict(A(id="k", target="kpi", label="Off track: x"), basis={k: "x" for k in ledger.BASIS_KPI})
    case("rubric: KPI assessment needs the section's spec in metrics/kpi-assessment.csv",
         has(ledger.check_hysteresis("climate", [kpi_a], evs2), "kpi-assessment.csv"))

    # --- rubric v6: shared drivers (core/drivers.py, data drivers.yaml) --------------------------------
    import yaml
    import drivers
    import anchoring
    fixture()
    root = kpi.ROOT
    spec = {"seed": 7, "n": 50, "as_of": "2026-10-15", "drivers": {"co2": {
        "description": "d", "window": "w", "fit": "f", "used_by": ["climate/the-bend"],
        "sources": {"series": ["climate/co2-mlo-annual"], "events": ["2026-05-13-gcb-final"]},
        "params": {"level": {"dist": "fixed", "value": 3.0},
                   "rate": {"dist": "lognormal", "p10": 1.0, "p50": 2.0, "p90": 6.0},
                   "rate2": {"dist": "normal", "p50": 0.0, "sd": 1.0, "couple": "rate"},
                   "route": {"dist": "categorical", "weights": {"a": 0.25, "b": 0.75}},
                   "lag": {"dist": "triangular", "min": 1, "mode": 2, "max": 4},
                   "when": {"dist": "derived", "expr": "asof + lag if route == 'a' else inf"}}}}}
    yaml.safe_dump(spec, open(f"{root}/drivers.yaml", "w"), sort_keys=False)
    case("drivers: a valid drivers.yaml checks clean", ledger.check_drivers() == [])
    cols, d1 = drivers.draws(spec, "co2")
    _, d2 = drivers.draws(spec, "co2", n=10)
    _, big = drivers.draws(spec, "co2", n=20000)
    case("drivers: draws are deterministic, and draw i does not depend on n",
         cols == list(spec["drivers"]["co2"]["params"]) and drivers.draws(spec, "co2")[1] == d1 and d1[:10] == d2)
    q = lambda xs, p: sorted(xs)[int(p * len(xs))]
    rate = [r[1] for r in big]
    case("drivers: a split lognormal reproduces its p10/p50/p90",
         all(abs(q(rate, p) / v - 1) < 0.05 for p, v in ((0.1, 1.0), (0.5, 2.0), (0.9, 6.0))))
    case("drivers: a coupled param is comonotonic with its partner (one uniform draw)",
         [r[2] for r in sorted(big, key=lambda r: r[1])] == sorted(r[2] for r in big))
    case("drivers: categorical weights and a derived expression of earlier params and asof",
         abs(sum(r[3] == "a" for r in big) / len(big) - 0.25) < 0.02
         and all((r[5] == drivers.decimal_year(dt.date(2026, 10, 15)) + r[4]) if r[3] == "a" else r[5] == float("inf") for r in d1)
         and [r[5] - r[4] for r in drivers.draws(spec, "co2", as_of=dt.date(2030, 1, 1))[1] if r[3] == "a"][:1]
         == [drivers.decimal_year(dt.date(2030, 1, 1))])
    bad = yaml.safe_load(yaml.safe_dump(spec, sort_keys=False))
    p_ = bad["drivers"]["co2"]["params"]
    p_["rate"]["dist"] = "weibull"
    p_["when"]["expr"] = "lag + nope"
    p_["rate2"]["couple"] = "when"
    bad["drivers"]["co2"]["used_by"] = ["climate/no-such"]
    bad["drivers"]["co2"]["sources"] = {"series": ["climate/unregistered"], "events": ["2025-11-13-gcb-projection-x"]}
    yaml.safe_dump(bad, open(f"{root}/drivers.yaml", "w"), sort_keys=False)
    errs = ledger.check_drivers()
    case("drivers: check catches a bad dist, unknown expr names, a bad couple, unknown milestones, series and events",
         all(has(errs, n) for n in ("param rate: needs dist", "unknown names ['nope']", "couple must name",
                                    "used_by 'climate/no-such'", "'climate/unregistered'", "'2025-11-13-gcb-projection-x'")))
    for mutate, needle in ((lambda q: q["rate"].update(label="a", spread="assumed"), "unknown key(s) ['spread']"),
                           (lambda q: q["rate"].update(p10=None), "needs numeric p10 < p50 < p90"),
                           (lambda q: q["rate"].update(sdlog=0.5), "not both"),
                           (lambda q: q["when"].update(expr="lag / 0"), "draws fail: ZeroDivisionError")):
        bad = yaml.safe_load(yaml.safe_dump(spec, sort_keys=False))
        mutate(bad["drivers"]["co2"]["params"])
        yaml.safe_dump(bad, open(f"{root}/drivers.yaml", "w"), sort_keys=False)
        case(f"drivers: check catches {needle}", has(ledger.check_drivers(), needle))
    case("drivers: a passed review_by is due (a fit that expires, e.g. a proponent date)",
         drivers.review_due({"drivers": {"co2": dict(spec["drivers"]["co2"], review_by="2027-06-30")}}, dt.date(2027, 7, 1))
         and not drivers.review_due({"drivers": {"co2": dict(spec["drivers"]["co2"], review_by="2027-06-30")}}, dt.date(2027, 6, 30)))
    tw = {"series": ["climate/co2-mlo-annual", "climate/co2-mlo-monthly"], "threshold": 1.0, "min_series": 2, "consecutive": 2}
    bad = yaml.safe_load(yaml.safe_dump(spec, sort_keys=False))
    bad["drivers"]["co2"]["tripwire"] = dict(tw, series=["climate/unregistered"], threshold=0, min_series=3, typo=1)
    yaml.safe_dump(bad, open(f"{root}/drivers.yaml", "w"), sort_keys=False)
    errs = ledger.check_drivers()
    case("drivers: check catches a bad tripwire (unknown series, threshold <= 0, min_series above the series count, unknown key)",
         all(has(errs, n) for n in ("tripwire: series 'climate/unregistered'", "threshold must be", "min_series must be",
                                    "unknown key(s) ['typo']")))
    one = {"drivers": {"co2": dict(spec["drivers"]["co2"], tripwire=tw)}}
    def fires(a, m, **kw):
        t = dict(tw, **kw)
        return drivers.tripwires({"drivers": {"co2": dict(spec["drivers"]["co2"], tripwire=t)}},
                                 lambda s, x: {"co2-mlo-annual": a, "co2-mlo-monthly": m}[x])
    up = [("2026-08", 1.2), ("2026-09", 1.5)]
    case("drivers: a tripwire fires when min_series series sit beyond the threshold on one side for the last C periods",
         len(fires(up, [("2026-07", 0.0), ("2026-08", 1.1), ("2026-09", 2.0)])) == 1
         and "2 series above +1" in fires(up, [("2026-08", 1.1), ("2026-09", 2.0)])[0])
    case("drivers: a tripwire does not fire on opposite sides, one series short, a gap in the periods or a stale series",
         not fires(up, [("2026-08", -1.1), ("2026-09", -2.0)]) and not fires(up, [("2026-08", 0.9), ("2026-09", 2.0)])
         and not fires([("2026-07", 1.2), ("2026-09", 1.5)], [("2026-07", 1.1), ("2026-09", 2.0)])
         and not fires(up, [("2026-07", 1.1), ("2026-08", 2.0)]) and not fires(up, [])
         and len(fires(up, [], min_series=1)) == 1 and not drivers.tripwires(one, lambda s, x: []))
    case("drivers: an invalid tripwire is reported by check, never evaluated (no crash)",
         not drivers.tripwires({"drivers": {"co2": dict(spec["drivers"]["co2"], tripwire=True)}}, lambda s, x: up)
         and not drivers.tripwires({"drivers": {"co2": dict(spec["drivers"]["co2"], tripwire={k: v for k, v in tw.items()
                                                                                          if k != "consecutive"})}}, lambda s, x: up))
    yaml.safe_dump(spec, open(f"{root}/drivers.yaml", "w"), sort_keys=False)
    sup_ev = ev("2026-06-01-gcb-final-rv", "2026-06-01", "Corrected GCB final: 2025 fossil CO2 at 38.2 GtCO2.",
                supersedes=["2026-05-13-gcb-final"])
    write_jsonl(ledger.path("events", "climate"), ledger.events("climate") + [sup_ev])
    case("drivers: a superseded source event is an error", has(ledger.check_drivers(), "'2026-05-13-gcb-final'"))
    out = subprocess.run([sys.executable, os.path.join(REAL_CORE, "ledger.py"), "driver-draws", "co2", "--n", "2"],
                         capture_output=True, text=True, env=dict(os.environ, GE_DATA=root))
    case("drivers: driver-draws refuses a drivers.yaml that does not check clean",
         out.returncode == 1 and "2026-05-13-gcb-final" in out.stderr)
    write_jsonl(ledger.path("events", "climate"), [e for e in ledger.events("climate") if e["id"] != sup_ev["id"]])
    out = subprocess.run([sys.executable, os.path.join(REAL_CORE, "ledger.py"), "driver-draws", "co2", "--n", "2"],
                         capture_output=True, text=True, env=dict(os.environ, GE_DATA=root)).stdout.splitlines()
    case("drivers: driver-draws prints CSV draw,<params> (inf for never)",
         out[0] == "draw,level,rate,rate2,route,lag,when" and len(out) == 3 and out[1].startswith("0,3,"))
    e6 = {"p_achieved": 0.95, "p10": 2027, "p50": 2029, "p90": 2035, "method": "trend", "calc": "x", "cruxes": "x"}
    b6 = {"rule": "x", "eta": e6, "path": "x", "blockers": "x", "prev": None, "change_note": "x"}
    r6 = {"id": "b6", "target": "milestone:the-bend", "status": "yellow", "label": "Progressing: x, ETA ~2029",
          "made_at": "2026-10-15", "rationale": "r", "evidence": ["2026-05-13-gcb-final"], "by": "t", "rubric": "v6", "basis": b6}
    with_id = dict(r6, basis=dict(b6, eta=dict(e6, calc="driver co2 draws; x")))
    case("drivers: a v6 milestone in a driver's used_by must name the driver in calc (warning; v5 exempt)",
         has(ledger.check_driver_use("climate", [r6]), "shared driver co2")
         and ledger.check_driver_use("climate", [with_id]) == []
         and ledger.check_driver_use("climate", [dict(r6, rubric="v5")]) == [])

    # --- rubric v6: external anchors (core/anchoring.py) --------------------------------------------------
    M = {"source": "manifold", "id": "AbC123", "relation": "same", "by": "2030-12-31"}
    case("anchors: metric ids (Manifold ids lowercased; Metaculus binary vs date)",
         anchoring.metrics(M) == {"p": "manifold-abc123-p"}
         and anchoring.metrics({"source": "metaculus", "id": "45", "relation": "same", "by": "2030-01-01"}) == {"p": "metaculus-45-p"}
         and list(anchoring.metrics({"source": "metaculus", "id": "45", "relation": "same"}).values())
         == ["metaculus-45-p10", "metaculus-45-p50", "metaculus-45-p90"])
    errs = anchoring.check("x", [dict(M, source="polymarket"), dict(M, relation="related"), {**M, "by": "soon"},
                                 dict(M, id="no-dash!"), M, M, {"source": "manifold", "id": "Q1", "relation": "same"}])
    case("anchors: framework check catches source, relation, deadline, id, duplicates; Manifold needs by",
         all(has(errs, n) for n in ("anchors[0]: source", "anchors[1]: relation", "anchors[2]: by must",
                                    "anchors[3]: bad manifold id", "anchors[5]: duplicate", "anchors[6]: by must")))
    g = lambda a, v, e=e6: anchoring.gap(a, v, e, "2026-10-15")
    case("anchors: binary gaps (same: |diff| > 0.25; weaker: ours above it by > 0.15; stronger: below)",
         anchoring.our_cdf(e6, "2026-10-15")(2031.0) == 0.6  # p50 2029 (2029.5: 0.5) to p90 2035 (2035.5: 0.9)
         and g(M, {"p": 0.5}) is None and g(M, {"p": 0.9}) is not None
         and g(dict(M, relation="weaker"), {"p": 0.99}) is None and g(dict(M, relation="weaker"), {"p": 0.4}) is not None
         and g(dict(M, relation="stronger"), {"p": 0.1}) is None and g(dict(M, relation="stronger"), {"p": 0.8}) is not None)
    S = dict(M, relation="similar", note="looser test, earlier")
    case("anchors: a similar anchor needs a note and is compared at wider thresholds (0.35; 10 years)",
         has(anchoring.check("x", [dict(S, note="")]), "needs a note") and anchoring.check("x", [S]) == []
         and g(S, {"p": 0.9}) is None and g(S, {"p": 0.2}) is not None
         and g(dict(S, by=None, id="9", source="metaculus"), {"p50": 2038.0}) is None
         and g(dict(S, by=None, id="9", source="metaculus"), {"p50": 2041.0}) is not None)
    D = {"source": "metaculus", "id": "9", "relation": "same"}
    unlikely = dict(e6, p_achieved=0.3, p50=None, p90=None)
    case("anchors: date gaps (median > 5 y apart or outside p10-p90; bounds; null quantiles lie past 2100)",
         g(D, {"p50": 2031.0}) is None and g(D, {"p50": 2035.5}) is not None and g(D, {"p50": 2026.5}) is not None
         and g(dict(D, relation="weaker"), {"p50": 2027.0}) is None and g(dict(D, relation="weaker"), {"p50": 2032.0}) is not None
         and g(dict(D, relation="stronger"), {"p50": 2027.0}) is not None and g(D, {"p50": 2060.0}, unlikely) is not None
         and g(dict(D, relation="weaker"), {"p50": 2060.0}, unlikely) is None)
    case("anchors: censored medians (a null p50 is past 2100, maybe never: no 'later than ours' violation)",
         g(dict(D, relation="weaker"), {"p50": 2150.0}, dict(e6, p_achieved=0.49, p50=None, p90=None)) is None
         and g(dict(D, relation="stronger"), {"p50": 2080.0}, dict(e6, p_achieved=0.49, p50=None, p90=None)) is not None)
    same_year = {"p_achieved": 0.95, "p10": 2026, "p50": 2026, "p90": 2026}
    f = anchoring.our_cdf(same_year, "2026-10-15")
    case("anchors: quantiles in the assessment year lie after made_at (0 before it, 0.9 by the end of the year)",
         f(2025.0) == 0.0 and f(2026.8) < 0.1 and 0.9 <= f(2027.0) < 0.91)
    fw = yaml.safe_load(open(f"{root}/framework.yaml"))
    bend = next(m for s, _ in ledger.fw_sections(fw) if s["id"] == "climate" for m in s["milestones"] if m["slug"] == "the-bend")
    bend["anchors"] = [dict(M, relation="weaker")]
    yaml.safe_dump(fw, open(f"{root}/framework.yaml", "w"), allow_unicode=True, sort_keys=False)
    obs_rows = ledger.observations("climate")
    arow = {**dict(zip(ledger.OBS_COLUMNS, obs("manifold-abc123-p", "2026-10-10", "0.4", "2026-10-10", "seen",
                                               unit="probability", retrieved="2026-10-10"))), "note": "forecasters=12; q"}
    reg = kpi.load_registry("climate")[0]
    case("anchors: an unregistered anchor metric warns",
         has(ledger.check_anchors("climate", [r6], obs_rows, reg), "manifold-abc123-p of milestone:the-bend is not registered"))
    reg = dict(reg, **{"manifold-abc123-p": {"unit": "probability"}})
    w = ledger.check_anchors("climate", [r6], obs_rows + [arow], reg)
    cited = dict(r6, basis=dict(b6, eta=dict(e6, calc="the market (manifold-abc123-p, 0.40) is thin; crux x")))
    case("anchors: a v6 forecast diverging beyond the threshold warns unless calc cites the anchor's metric",
         len(w) == 1 and has(w, "diverges from anchor manifold AbC123 (weaker, 12 forecasters)")
         and ledger.check_anchors("climate", [cited], obs_rows + [arow], reg) == []
         and ledger.check_anchors("climate", [dict(r6, rubric="v5")], obs_rows + [arow], reg) == [])
    Q = {"source": "metaculus", "id": "5", "relation": "same"}
    bend["anchors"] = [Q]
    yaml.safe_dump(fw, open(f"{root}/framework.yaml", "w"), allow_unicode=True, sort_keys=False)
    qrow = lambda q, o, v: {**dict(zip(ledger.OBS_COLUMNS, obs(f"metaculus-5-{q}", o, v, o, "seen", unit="year", retrieved=o))),
                            "note": "forecasters=50"}
    qreg = dict(reg, **{f"metaculus-5-{q}": {"unit": "year"} for q in ("p10", "p50", "p90")})
    old_new = [qrow("p10", "2026-10-01", "2030"), qrow("p50", "2026-10-01", "2040"), qrow("p90", "2026-10-01", "2050"),
               qrow("p10", "2026-10-08", "2045")]  # this week the median moved beyond the question's range
    case("anchors: a quantile missing from the latest collection is missing, not last week's value",
         ledger.check_anchors("climate", [r6], obs_rows + old_new, qreg) == []
         and has(ledger.check_anchors("climate", [r6], obs_rows + old_new[:3], qreg), "median 2040.0"))
    bend["anchors"] = [dict(M, relation="weaker")]
    yaml.safe_dump(fw, open(f"{root}/framework.yaml", "w"), allow_unicode=True, sort_keys=False)
    case("anchors: only anchor values known by made_at count",
         ledger.check_anchors("climate", [dict(r6, made_at="2026-10-09")], obs_rows + [arow], reg) == [])
    run6 = dict(with_id, by="assess:20261015T120000Z")
    n6 = ledger.notes_path("climate", "20261015T120000Z")
    os.makedirs(os.path.dirname(n6), exist_ok=True)
    open(n6, "w").write("## milestone:the-bend\nx\n## milestone:the-balance\npre-anchor p50: 2090\n")
    nowarn = ledger.check_notes("climate", [run6])
    open(n6, "w").write("## milestone:the-bend\nPre-anchor p50: 2029 (p10-p90 2027-2035)\n")
    case("anchors: the notes of a v6 milestone with anchors state its pre-anchor p50 (in its own section)",
         has(nowarn, "pre-anchor p50") and ledger.check_notes("climate", [run6]) == [])

    # --- milestone precursors (framework.yaml precursors:) ----------------------------------------
    bad_pre = {"title": "t", "tagline": "t", "manifesto": "m", "endeavors": [{"id": "s", "title": "S",
               "milestones": [{"slug": "a", "name": "A", "description": "d", "precursors": []},
                              {"slug": "b", "name": "B", "description": "d", "precursors": ["x", "x"]}],
               "challenges": [{"slug": "c", "name": "C", "description": "d", "precursors": ["x"]}]}]}
    pe = ledger.check_framework(bad_pre)
    case("precursors: a non-empty list of distinct metric ids, on milestones only",
         has(pe, "a: precursors must be") and has(pe, "b: precursors must be") and has(pe, "c: precursors are for milestones only"))
    bend.pop("anchors", None)
    yaml.safe_dump(fw, open(f"{root}/framework.yaml", "w"), allow_unicode=True, sort_keys=False)
    when = __import__("datetime").date(2026, 9, 29)
    plain = ledger.evidence_digest("climate", "milestone:the-bend", when)
    # no event after 2026-06-01; a co2-mlo-monthly value is published 2026-07-07
    mp = dict(A(id="mp", status="yellow", label="Progressing: x", made_at="2026-06-01"))
    mf = dict(A(id="mf", status="red", label="Distant: x", made_at="2026-09-01"))
    no_pre = ledger.check_hysteresis("climate", [mp, mf], evs, ledger.observations("climate"))
    bend["precursors"] = ["co2-mlo-monthly"]
    yaml.safe_dump(fw, open(f"{root}/framework.yaml", "w"), allow_unicode=True, sort_keys=False)
    case("precursors: their values enter the milestone's evidence digest (new values re-open it)",
         ledger.evidence_digest("climate", "milestone:the-bend", when) != plain)
    case("precursors: a milestone status change may rest on a newer value of a precursor series",
         has(no_pre, "without evidence") and ledger.check_hysteresis("climate", [mp, mf], evs, ledger.observations("climate")) == [])
    bend["precursors"] = ["no-such-series"]
    yaml.safe_dump(fw, open(f"{root}/framework.yaml", "w"), allow_unicode=True, sort_keys=False)
    case("precursors: an unregistered precursor series is an error",
         has(ledger.check_section("climate")[0], "precursor no-such-series is not a registered metric"))
    bend.pop("precursors")
    yaml.safe_dump(fw, open(f"{root}/framework.yaml", "w"), allow_unicode=True, sort_keys=False)

    # --- snapshot ---------------------------------------------------------------------
    fixture()
    pdir = f"{kpi.ROOT}/pilot-26H1"
    snap = ledger.snapshot(pdir, "climate")
    new = {e["id"] for e in snap["new_events"]}
    case("snapshot: new = published in (prev cutoff, cutoff]", new == {"2026-05-13-gcb-final"})
    case("snapshot: post-cutoff events excluded", "2026-08-27-climate-trace-h1" not in new | {e["id"] for e in snap["background_events"]})
    case("snapshot: legacy events are background, never news",
         "2025-11-13-gcb-projection" in {e["id"] for e in snap["background_events"]})
    k = snap["kpi_headlines"][0]
    case("snapshot: KPI headline = latest obs in period known by cutoff (not the July value)",
         k["current"]["obs"] == "2026-06" and k["previous"]["obs"] == "2025-11")
    case("snapshot: seasonal caveat + same-month-last-year comparison",
         not k["change"]["comparable"] and k["year_ago"]["change"] == "+1.82")
    case("snapshot: retired metrics never required", all(x["metric"] != "co2-trend-old" for x in snap["kpi_headlines"]))
    case("snapshot is self-contained: frozen series + framework",
         snap["series"]["co2-mlo-annual"][-1] == ["2025", "427.35"] and any(f["name"] == "The Bend" for f in snap["framework"]))
    reg_rows = list(csv.reader(open(f"{kpi.ROOT}/metrics/climate.csv")))
    write_csv(f"{kpi.ROOT}/metrics/climate.csv", reg_rows[0], reg_rows[1:] + [
        ["co2-old-required", "ppm", "annual", "10", "pilot-2025", "pilot-26H1", "A metric required through 26H1 then retired"]])
    case("requirement judged at the period end (retired_after = this period still counts)",
         any(k["metric"] == "co2-old-required" for k in ledger.snapshot(pdir, "climate")["kpi_headlines"]))
    write_csv(f"{kpi.ROOT}/metrics/climate.csv", reg_rows[0], reg_rows[1:])
    ev_text = ledger.snapshot_evidence_text(snap)
    write_jsonl(f"{kpi.ROOT}/sup.jsonl", [ev("2026-05-13-gcb-final-r2", "2026-05-13",
        "Global Carbon Budget final paper: 2025 fossil CO2 was 38.1 GtCO2, up 1.0 percent.", supersedes=["2026-05-13-gcb-final"])])
    write_jsonl(ledger.path("assessments", "climate"), [{"id": "2026-07-14-milestone-the-bend", "target": "milestone:the-bend",
        "status": "yellow", "label": "x", "made_at": "2026-07-14", "rationale": "r", "evidence": ["2026-05-13-gcb-final"], "by": "t"}])
    ledger.merge("climate", [f"{kpi.ROOT}/sup.jsonl"])
    s3 = ledger.snapshot(pdir, "climate")
    kept = [e for e in s3["background_events"] if e["id"] == "2026-05-13-gcb-final"]
    case("snapshot keeps superseded assessment evidence, flagged superseded_by",
         kept and kept[0].get("superseded_by") == "2026-05-13-gcb-final-r2")
    case("all series are frozen (short ones too)", "co2-mlo-monthly" in s3["series"])
    case("typed evidence pool excludes metadata (significance, ids)", '"significance"' not in ev_text and "gcb-final" not in ev_text)
    write_jsonl(ledger.path("events", "climate"), ledger.events("climate") + [
        ev("2026-01-05-minor-evidence", "2026-01-05", "A minor but cited analysis says emissions have plateaued in 2025.", sig=1)])
    write_jsonl(ledger.path("assessments", "climate"), [
        {"id": "2026-07-14-milestone-the-bend", "target": "milestone:the-bend", "status": "yellow", "label": "x",
         "made_at": "2026-07-14", "rationale": "r", "evidence": ["2026-01-05-minor-evidence"], "by": "t"}])
    snap2 = ledger.snapshot(pdir, "climate")
    case("snapshot: assessment evidence is always included",
         "2026-01-05-minor-evidence" in {e["id"] for e in snap2["background_events"]})

    # --- charts from the ledger ------------------------------------------------------------
    chart = kpi.chart(pdir, "climate", ["co2-mlo-annual"], label="year", since="2021")
    case("ledger-rendered chart verifies clean", kpi.verify_charts(chart, pdir) == [])
    case("tampered chart value is caught", kpi.verify_charts(chart.replace("427.35", "427.36"), pdir) != [])
    y_line = next(ln for ln in chart.splitlines() if "y-axis" in ln)
    case("clipping y-axis is caught",
         has(kpi.verify_charts(chart.replace(y_line, '    y-axis "ppm" 425 --> 426'), pdir), "clips"))
    case("chart excludes obs after the period end",
         "429.13" not in kpi.chart(pdir, "climate", ["co2-mlo-monthly"], match="*-0[67]"))

    print(f"\n{len(FAILS)} failure(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
