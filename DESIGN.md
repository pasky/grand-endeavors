# Grand Endeavors — system design

Status: adopted 2026-09 (replaces the period-centric `generate.sh` pipeline).

## 1. Principle: the ledger is the product

Grand Endeavors tracks humanity's progress on a handful of endeavors (framework.yaml).
The primary artifact is a continuously growing, verified **ledger** of what is
known and when it became known. Everything readers see is a **view** of it:

- a live **explorer/dashboard** (latest state, history, gaps, sources). It is
  the public front page: it also carries the framework (framework.yaml), so a
  reader needs nothing else; and
- **bulletins** at a fixed cadence (weekly, half-year, annual, …): a snapshot of
  the ledger at a deterministic cutoff, with a narrative on top.

Data gathering therefore runs on its own schedule. The deterministic collectors
run daily (§4a); the LLM gather runs are still started by hand, and become
progressively more continuous. It is independent of bulletin frequency.
News (events) matters more than KPI numbers: KPIs move slowly, and most of the
story is what happened.

```
 sources ──► GATHER (per section, own cadence) ──► LEDGER (git, append-only*) ──► VIEWS
   web        intake agents (LLM, per watch item)    events/      *.jsonl      explorer (SQLite/Datasette)
   data files collectors (deterministic scripts)     observations/*.csv        bulletins (snapshot @ cutoff
              verify (fresh agent) → merge           assessments/ *.jsonl        → draft → edit → gate)
              assess (milestone status)              state/ rejected/          round-up (period README)
```

\* content only; bookkeeping (sections, tags, duplicates) is edited in place (§3).

## 2. Time semantics (one rule set everywhere)

Every record carries:
- **event/obs date**: when the thing happened, or which period a number describes.
- **published**: when it became public, with `published_basis`:
  - `source`: the source states it (article date, report date).
  - `rule`: estimated as obs end + the registry's `release_lag_days` (regular
    data releases such as NOAA monthly means), clamped to ≤ retrieved.
  - `seen`: unknown; we use the date we first retrieved it (an upper bound;
    enforced: `seen` ⇒ published = retrieved).
- **retrieved**: when we fetched it.

`known_at = published`. It reconstructs *public* history from publication
dates, some of them estimated (`rule`). It does not prove that we held a value
at T.

The **effective observation** for (metric, obs) as of T is the highest-ranked
row with `known_at ≤ T`. Rank = (tier, known_at, retrieved), where tier puts any
non-legacy row above a legacy one: legacy migration dates are not source
revisions, so a report-extracted "426.5" never shadows NOAA's "426.46". Source
revisions are appended as new rows, never overwritten. A merge is a no-op for a
value that equals the current effective row (numerically, same or higher tier),
so a revision back to an earlier value is still recorded.

**Bulletin cutoff** = period end + lag (weekly/`YYYY-Www`: 2 days;
monthly: 7 days; quarter/half/year: 14 days). A bulletin shows the ledger as of
its cutoff. "New in this bulletin" = records with `known_at` in
(cutoff of the previous period of the same kind, this cutoff]. Nothing
published after the cutoff back-fills an old bulletin: it is news for the next
one. A retrospective or late run produces exactly the same bulletin as an
on-time run, given the same ledger.

## 3. Ledger layout and record schemas (`ledger/`, validated by `ledger.py`)

```
ledger/events/<section>.jsonl        news/claims (one JSON object per line)
ledger/observations/<section>.csv    KPI datapoints (tabular, high volume)
ledger/assessments/<section>.jsonl   timestamped KPI/milestone/challenge status judgments
ledger/assessments/notes/<section>/<run id>.md   each assess run's ETA working (by = assess:<run id>)
ledger/audits/<date>-r<round>/       ETA audit reports (an assess run's AUDIT input)
ledger/audits/<date>-anchors/        approval of external forecast anchors (framework.yaml anchors:)
ledger/rejected/<section>.jsonl      staged records that failed verification (kept for audit)
ledger/state/<section>.json          gather bookkeeping (per-watch-item watermarks, run log)
ledger/staging/                      (gitignored) in-flight gather output
metrics/<section>.csv                metric registry = schema/contract for observations
drivers.yaml                         shared ETA drivers: one fitted distribution each (core/drivers.py)
```

**Shared drivers** (rubric v6, RUBRIC.md §4.1 step 2): `drivers.yaml` in the
data repo holds one fitted distribution per quantity that several milestone
ETAs rest on (AI task horizons, the Dyna failure-rate halving, IRENA LCOE
learning, fossil CO₂ deceleration, launch mass, the first fusion plant's
start): its sources (registered series, events), fit window, parameters
(fixed, split lognormal/normal by p10/p50/p90, triangular, categorical,
derived expressions; comonotonic `couple`) and `used_by` milestones.
`ledger.py driver-draws <driver> [--as-of D]` prints its deterministic draws
(canonical `seed` and `n`; draw i is the same for every milestone, so the
milestones agree draw by draw). `check` validates the file (references must
be registered series and effective events, and a sample of draws must
evaluate) and warns when a current v6 milestone in a `used_by` does not name
the driver in `basis.eta.calc`, or when a driver's `review_by` date (its fit
expires, e.g. a proponent date in it passes) is past. A driver may also declare a
`tripwire`: registered series of measured-minus-fitted gaps (e.g. task-horizon's
`horizon-80-gap-*-v2`, a measured horizon vs the ECI conversion, in doublings);
`check` and `driver-draws` warn "re-open the fit" while at least `min_series` of
them sit beyond `threshold` on the same side for their last `consecutive`
contiguous observations, ending at the latest observation among them.

**External anchors** (rubric v6, RUBRIC.md §4.1 step 4): a milestone's
`anchors:` in framework.yaml names community forecasts (Manifold, Metaculus)
of the same event, of a weaker/stronger bounding one, or of a `similar` one
(different resolution criteria, compared at wider thresholds, with a note on
the wording differences) (`core/anchoring.py`).
`gather/collectors/anchors.py` stores them weekly as observations of the
section (`manifold-<id>-p`, `metaculus-<id>-p` or `-p10/-p50/-p90`, registered
in `metrics/<section>.csv`; the note holds `forecasters=<n>`). `check` warns
when a current v6 forecast diverges from an anchor known by its made_at
beyond the rubric's thresholds and `calc` does not cite the anchor's metric
id, or when its notes state no pre-anchor p50. Metaculus needs an API token
(`METACULUS_TOKEN`) with aggregate access; without one its anchors are skipped.

**Event** (`events/<section>.jsonl`):

| field | meaning |
|---|---|
| `id` | `YYYY-MM-DD-slug`, unique per section; date = event date |
| `date` | event date (YYYY-MM-DD; YYYY-MM or YYYY if only that is known) |
| `published`, `published_basis`, `retrieved` | see §2 |
| `kind` | `achievement` `announcement` `projection` `setback` `data` `analysis` `policy` `retraction` |
| `topics` | ≥1 of `kpi`, `milestone:<slug>`, `challenge:<slug>`, `beyond` (slugs from framework.yaml: stable ids, kept across renames) |
| `claim` | one self-contained factual sentence with numbers AND their metric scope |
| `headline` | the claim in one plain line for lists, at most 100 characters: what happened, for a reader outside the field, with the claim's certainty (claims, plans, projects) and no number the event does not state (checked). Required at intake; `gather/headlines.py` fills records that predate it (2026-12). Display wording, so it is bookkeeping: edited in place |
| `sources` | `[{url, title, primary}]`, deep links, at least one; primary sources preferred |
| `metrics` | optional `[{metric, obs, value}]` links to registered observations |
| `deployment` | optional deployment case `{maker, platform, customer, job, status, form?, site?, robots?, autonomy?}`, status `working` `ended` `disputed`; staged only where a registered metric's definition counts such cases (robots-hardware `gp-deployments`, whose definition holds the counting rules). `ledger.deployment_roster` derives the cases (one per maker/customer pair; `ended`/`disputed` stop it counting, later reports are kept as its updates, never overwriting the work) for the section's collector and the dashboard's case table |
| `significance` | 1 minor · 2 notable · 3 major |
| `relates` | optional `[{id, rel}]`, rel ∈ `update` `retraction` `confirmation` `delay` `followup` (event lifecycle) |
| `withdrawn` | optional `true`: a withdrawal tombstone (kind `retraction`, with `supersedes`). The superseded record disappears from views and the tombstone is not shown; the claim says why |
| `supersedes` | optional `[ids]`: this record replaces them (a correction, or an added/better source). Views use the effective events: a superseded record disappears once its replacement is known. The ledger itself stays append-only |
| `verification` | `{status, by, at, note}`, status ∈ `verified` `corrected` `legacy` |
| `collector` | provenance, e.g. `gather:climate/milestone-the-bend@2026-09-29` |

**Observation** (`observations/<section>.csv`): `metric,obs,value,unit,source,
published,published_basis,retrieved,collector,verification,note`.
`verification` ∈ `verified` `corrected` `collector` (deterministic parse of a
primary data file) `legacy` `withdrawn`. `metric` and `unit` must match `metrics/<section>.csv`.
A `withdrawn` row is a **withdrawal record**: its value for that metric@obs is
wrong (the `note` says why, `source` shows it; added with `ledger.py
withdraw-obs`, known_at = the withdrawal date). Once it is known, every row with
that value drops out (whatever its own date, so a collector re-fetching it is a
no-op at merge), and the next-best row is effective again; with none left, the
metric@obs has no value. Before it is known, as-of views still show the value.
It must withdraw a value recorded no later than itself.
The registry also gives `cadence` and `release_lag_days` (enabling "expected by"
and "overdue" in views, and `rule`-basis publication dates) and
`required_from`/`retired_after` (KPI components; basis changes).
**Append-only covers content, not bookkeeping** (owner 2026-12-20). *Content*, what
the ledger says about the world and when, is never edited: an event's claim, dates,
sources and verification, an observation's value, an assessment. A correction is a new
record (`supersedes`, a withdrawal record, an `-rv` re-verification), so as-of views keep
showing what was believed then. *Bookkeeping* is edited in place, in a data commit
saying what and why (git history is its audit trail): which section an event sits in,
its topic tags and significance, merging duplicate events (the better-verified one is
kept), wording that does not change a claim, and derived fields such as `rule`-basis
dates (formula output: correcting a metric's `release_lag_days` recomputes them, as
for `co2-global-monthly` 7 → 70 d, 2026-10). Two limits: no assessment may be left citing
a removed id (citations follow it to the kept record; `ledger.py check`), and frozen
bulletins, snapshots and period pages are not regenerated. Moved or re-tagged events
change their targets' evidence digests, so those targets come up for re-assessment.
Done so far: brain-computer interface and wearable events consolidated into exobrain
from knowledge-beyond and health (2026-12).

**Assessment** (`assessments/<section>.jsonl`): `{id, target ("kpi" |
"milestone:<slug>" | "challenge:<slug>"), status ("green"|"yellow"|"red"|"achieved"|"unknown"), label,
made_at, rationale, evidence: [event ids], by, rubric, basis}`. Optional fields:
- `rubric_correction: "<the record's rubric>"`, `definition_change: "<commit>"` and
  `audit_correction: "<audit id>"` (rubric rules 4, 6 and 8);
- `evidence_digest`, the staleness seal added by merge.

`rubric` is the RUBRIC.md version ("v1" ... "v7"); records without it predate
rubric v1. `basis` is the structured reasoning.
`ledger.py check` requires its top-level keys; the nested structure shown is the
expected content, but it is not checked:
- KPI: `rule, assessed_quantity, window: {current, previous}, benchmark,
  benchmark_source, transients_discounted, data_as_of, prev: {status,
  made_at}, change_note`;
- milestone: `rule, eta, path, blockers, prev, change_note` (window and
  benchmark may be null). Since rubric v2, `eta` of a milestone that is neither
  achieved nor unknown is a checked forecast `{p10, p50, p90, method, calc, cruxes}`:
  years with p10 ≤ p50 ≤ p90 (p90 may be null), and the status agrees with
  p50 (RUBRIC.md §4.1, §6); a milestone whose framework entry `assumes:` a
  gate away also has `eta.assumes` and "ETA ~YYYY*" in its label (§4.2;
  `check` warns). Since v4 it also has `p_achieved` (the chance it happens by
  2100), and a quantile is null when that chance is below its level, so a
  milestone that probably fails has no median and is red. Under v1 it was
  free text;
- challenge (RUBRIC.md §7): `rule, window: {from, to}, advances: [{event, what,
  corroborated (since v7), substantive, result_date?}], setbacks: [{event, what, result_date?}],
  prospects, prev, change_note` (result_date: when the finding first became public, if not the event's date),
  checked: the window is the 12 months to made_at, the listed events are
  evidence dated in it, and the status agrees with them. Its verdict words are
  Advancing, Inching, Stalled and Setback;
- unknown: `rule, reason, prev, change_note`.

`made_at` is the as-of date of the evidence that was considered, not the
wall-clock time of the run (`by` records the run). Every evidence event must be
known by `made_at` (checked), so a retrospective assessment ("status as of 14 Jul given what was public then") is honest and
reproducible. Its `known_at` is `made_at`.

Statuses follow the rubric in **gather/RUBRIC.md** (v6). KPI status = pace
toward the goal versus what the goal needs (never the level). Milestone status =
the median of a reasoned ETA forecast on evidence, with `achieved` as a terminal status. Records carry `rubric`,
a structured `basis` and verdict-bound labels. Hysteresis (a status change needs
newer evidence, or a once-per-target `rubric_correction` / per-audit
`audit_correction`) is enforced by
`ledger.py check`. Each KPI's assessed metric, window and benchmark are fixed in
`metrics/kpi-assessment.csv`; `ledger.py check` requires that metric to be registered
and required today (`required_from` counts from the period's END). `gather/assess.sh` runs the assessment stage (called by
gather.sh; standalone with FORCE=1 / CORRECTION=1 after a rubric change).

`legacy` records were converted from the pilot-2025 reports. They are useful
history, but they were not verified at ingest. Views flag them, and bulletins
may use them only as background context, never as this period's news.
Re-verification replaces them: a `verified`/`corrected` record with a new id
(`<id>-rv`, `supersedes` the legacy id) or a withdrawal tombstone (`<id>-wd`).
`gather/reverify_legacy.py` does it for the legacy events still standing:
sequential fetching (live + Wayback captures, one request at a time, archive.org
paced and backed off) into a cache, LLM judges per batch on the cache only
(`gather/reverify-judge.md`), a mechanical audit (every quote verbatim in a fetched
document, every figure and year of a new claim in a quote), then `ledger.py merge`.
Per-event results: `ledger/reverify/<section>.<date>[-<pass>].jsonl`, with the judges'
quotes and the fetched documents (URL, status, fetch time, sha256 of the cached text).
Legacy observations need no supersedes: any non-legacy row for the same metric@obs
outranks them. A single pass on 2026-10-16 re-verified the unshadowed ones. Each row
was checked against a quote in a cached document and added as a `verified` or
`corrected` row (`ledger/reverify/<section>.2026-10-16-obs.jsonl`).
Only rockets `cost-to-leo-best` 2025 stays `legacy` (TODO.md: a sourcing decision).

## 4. Gather (`gather/gather.sh <section>`; env UNTIL, SINCE, ITEMS, OVERLAP_DAYS)

1. **plan**: watch items from framework.yaml: the KPI, every milestone, every challenge,
   and always an open-ended `beyond` sweep for significant developments outside
   the framework.
2. **collect**: deterministic collectors (`gather/collectors/<section>.py`) fetch
   machine-readable sources into staged observations. No LLM.
3. **intake** (one web-capable agent per watch item): find developments
   published in the item's window, and stage event records and observations.
   Windows are per item: from the item's last UNTIL minus OVERLAP_DAYS (default
   3, because sources publish and index late) to UNTIL. It is given the curated
   **reference sources** tagged with its item (`gather/sources/<section>.yaml`:
   URL, what it covers, release cadence, tier primary/secondary/news; listed by
   `gather/sources.py list`) as a starting point, not a whitelist. It is shown the
   section's effective events so that it **dedups**:
   - a status change becomes a new event linked via `relates`;
   - a correction, or a better source for a known event, becomes a replacement
     record with `supersedes`.
4. **verify** (a fresh agent that did not do the intake): visit every staged
   record's source. Confirm that the claim, dates, kind and scope are stated by
   the source (never from background knowledge). Mark each record verified,
   corrected or rejected. A parsed `lint --final` then guarantees that nothing
   is left unverified.
5. **merge** (`ledger.py merge`, deterministic, one call for all staged files):
   the whole proposed ledger state goes through the same validation as
   `ledger.py check`, under a per-section lock. Nothing is written on any
   error; each file is replaced atomically. Replays are idempotent (identical =
   no-op, conflicting = error), so a crashed merge can simply be re-run.
   Rejected records go to `rejected/`.
   If intake merged records, the section's collector runs again, so series it derives
   from intake-staged ones (knowledge-beyond's Q-Day gap from observations,
   robots-hardware's deployment-case count from events) are current in the same run.
6. **assess**: `ledger.py stale` lists targets whose evidence is newer than
   their latest assessment (effective events tagged with the target; for the
   KPI also required-metric observations; for a milestone also the observations
   of its framework.yaml `precursors:` series; for a challenge also an advance or
   setback that left its 12-month window), plus never-assessed targets, each
   with its next free assessment id. The trigger is stateless, so a run that
   died before assessing is caught up by the next one. **Known gap**: a
   milestone whose ETA rests on another section's series (`ledger.py drivers`)
   is not re-assessed when that series updates; assess.sh and gather.sh warn
   about every such milestone (TODO.md). Provider-side false-positive blocks
   ("This request was blocked ...") hit some assess runs at random: a failed
   agent's file is salvaged if it covers exactly the targets and lints clean;
   otherwise a blocked run is retried fresh, then once more in the fallback
   mode (ASSESS_FALLBACK_MODE, default `deep` from modes.json; `by` gets the
   mode suffix). The commit message records every block, salvage and fallback.
   The agent writes its per-milestone ETA working (RUBRIC.md §4.1: gap, data
   points, model, calculation, cross-checks, cruxes; a `## milestone:<slug>`
   section each) to `eta-notes.md` in its staging dir; a run with milestone
   targets is incomplete without it (the records' `by` must name the attempt;
   each fresh attempt starts without either file). The pipeline commits it with the records
   as `ledger/assessments/notes/<section>/<run id>.md`: `basis.eta` is the
   summary, the notes are its audit trail (`ledger.py check` warns when a
   current rubric v2+ milestone ETA has no notes, and on notes no record uses).
   An assessor reads its targets' previous working and updates that model
   (RUBRIC.md rule 7: re-deriving from scratch made v4 ETAs jump by up to
   a decade on the same evidence), but no other run's staging files. With
   `AUDIT=<audit id>`, it must address that audit's findings
   (`ledger/audits/<audit id>/`, `audit_correction`). The prompt lists the
   shared drivers its milestones must sample (`driver-draws --section`) and
   their external anchors (`ledger.py anchors`); the notes state each anchored
   milestone's pre-anchor p50 before the anchors are read, and `lint` prints
   the anchor-gap and driver warnings about the staged records.
   **Review** (permanent since 2026-10-15, after the manual audit rounds of
   2026-10-14; challenges since 2026-10-28, when an audit of their first
   assessments changed 4 of 21 colours): when milestones or challenges are
   assessed, a fresh agent in another mode
   (`ASSESS_REVIEW_MODE`, default `deep`) audits the staged records + notes
   against a checklist and a fixed severity bar, without editing them. While
   MAJOR findings remain, the assessor fixes them and the reviewer checks again,
   up to `REVIEW_FIX_ROUNDS` times (default 3; one until 2026-12-15, when a newer
   reviewer left 5-20 MAJOR per section after one fix); a failed fix restores the
   draft and ends the loop. The rounds are committed as
   `notes/<section>/<run id>.review.md`, each headed by its reviewer's model (and
   the fixing assessor's); the notes and reader files name theirs and the commit
   message lists them all, so a model switch shows in the data (2026-12-15: a
   reviewer upgrade alone took the MAJOR counts from 0-4 to 11-30 per run).
   `REVIEW_EXISTING=1` reviews the committed current records instead of
   assessing (same loop; the result is appended as new records with the same
   made_at): for findings an earlier run left, or a newer review model. It is an
   audit (RUBRIC.md rule 8, `ledger/audits/review-<section>-<run id>/` pointing at
   the review file): the records of targets with MAJOR findings set
   `audit_correction`, so a fix may change a status without new evidence. It
   refuses targets with newer evidence (those need a real re-assessment), and
   commits nothing when the review fails or the last fix is unverified. Each round ends with a
   "MAJOR <target>: <n>" line per milestone or challenge target and "MAJOR: <n>" (their
   total); the file ends with the findings left, in the same format (the last
   accepted round's counts). `ledger.py check` warns per current milestone or challenge
   with MAJOR findings left (files without per-target lines, and rounds whose
   per-target lines do not list exactly the targets or do not add up to the
   total, charge the total to every milestone of the run).
   A failed review is noted in the commit message, never fatal (except under
   `REVIEW_EXISTING`). `REVIEW=0` skips it.
   **Reader pass** (since 2026-10-18): every run, a reviewer on another model
   than the assessor (`ASSESS_READER_MODE`, default `best`; `oracle` when `best`
   is the assessor's own model) reads only the staged labels and
   rationales, as the dashboard's reader (RUBRIC.md §6: every sentence tells a
   general reader something; the words match the numbers), without editing
   them; it ends "EDITS: <n>". It reads as an editor, not a copy editor: it may
   restructure a text and drop any sentence §6 does not require. Records it would
   change get one fix by the assessor, limited to label and rationale text: the
   verdict word stays, every number in the new text occurs in the drafted record
   or rounds one of its numbers (`core/textcheck.py`), and no other staged file
   changes (else the fix is discarded and the draft restored). Committed as
   `notes/<section>/<run id>.reader.md`; never fatal (a reviewer that edits any
   staged file aborts); `READER=0` skips it.
   Last, the **editorial pass** (§4b) reads every section's KPI text side by
   side whenever one of them is new; `EDITORIAL=0` skips it.
7. Each step commits only its own paths. The write-scope guard (cooperative,
   not isolation) lets agents touch only staging and the registry. It checks
   committed changes, uncommitted changes and already-dirty files, and runs
   even if the agent crashes. The registry is APPEND_ONLY: existing rows can
   never change.

## 4a. Scheduled collection (`gather/collect.sh`, daily systemd timer)

`gather/collect.sh [section...]` is the LLM-free part of §4: for every section
with a collector it runs `gather/collectors/run.sh <section>` (collect + merge),
and for every section with framework.yaml anchors `COLLECTOR=anchors
gather/collectors/run.sh <section>` (weekly per anchor: one already observed
in the last 7 days is skipped),
`ledger.py check`, and commits that section's observations ("collect <section>
(<date>)"). Then it refreshes the published site (`explore.py site` → `build/`)
and pushes the data repo. A failing section does not stop the others, but the
script exits non-zero. It refuses to run if the data repo has uncommitted or
untracked files, or (unless `NO_PUSH=1`) is not on `main`. Runs take seconds to
minutes; there is no agent cost.

It runs in the owner's main checkout (`~/projects/hai/grand-endeavors`, whose
`build/` is published at pasky.or.cz/grand-endeavors/), from a systemd **user**
timer: daily at 12:00 UTC (NOAA re-issues its daily CO₂ file around 11:00 UTC),
`Persistent=true` so a missed run happens at the next boot. The units live in
`gather/systemd/`. The service hard-codes the checkout path and puts the pyenv
shims on PATH (`uv`); pushes authenticate via `gh auth` (token in
`~/.config/gh/hosts.yml`). The user has lingering enabled, so it runs without a
login session. Setup, once:

```sh
cd ~/projects/hai/grand-endeavors
systemctl --user link $PWD/gather/systemd/grand-endeavors-collect.service \
                      $PWD/gather/systemd/grand-endeavors-collect.timer
systemctl --user enable --now grand-endeavors-collect.timer
```

The units are symlinks into the checkout, so a changed unit file needs only
`systemctl --user daemon-reload`. Operations:

```sh
systemctl --user list-timers grand-endeavors-collect.timer   # next/last run
systemctl --user start grand-endeavors-collect.service       # run now
systemctl --user status grand-endeavors-collect.service      # last result ("failed" if any section failed)
journalctl --user -u grand-endeavors-collect.service -e      # its output
systemctl --user disable --now grand-endeavors-collect.timer # stop scheduling
```

**Failures are not notified.** Check `systemctl --user status` (above). The
dashboard only helps while the site keeps being rebuilt: it computes "overdue"
when the page is generated, so if a collector fails but the run goes on, its
series turn up in the gaps list within days. But if the timer stops or the run
aborts before the rebuild, the page simply freezes; the tell is its "Live
ledger state as of <date>" line falling behind. A failed push is not visible
there at all.

**One pipeline run at a time.** Every entry point that commits to the data repo
(`gather.sh`, `assess.sh`, `bulletin.sh`, `roundup.sh`, `collect.sh`) runs
under a flock on `<data git dir>/ge-pipeline.lock` (`core/pipeline-lock.sh`):
a second run waits up to `LOCK_WAIT` seconds (default 3 h, then exit 75), so a
collect run that coincides with a 75-minute gather waits for it, and the
gather's write-scope guard never sees the collector's commits. Nested calls
(`gather.sh` → `assess.sh`) inherit the lock. Each worktree has its own git dir,
hence its own lock. Gather intake, bulletins and round-ups are not scheduled;
see TODO.md.

**Weekly re-assessment** (`gather/reassess.sh`, `grand-endeavors-reassess.timer`,
Mondays 14:00 UTC; set up and operated like the collect units above, with
`reassess` for `collect`). Assessments are otherwise made only by gather runs,
so a KPI whose collector brought new observations, a milestone whose precursor
series moved, or an open challenge whose advance left its 12-month window
(RUBRIC.md §7) would keep its status until someone ran a gather. For every
section with a target `ledger.py stale` lists as of today it runs
`assess.sh` (current rubric, review and reader passes: about 15 minutes of
agent time per section), then the editorial pass if any section was assessed,
the site refresh and the data push. `DRY_RUN=1` only lists the stale targets.
The service sources `~/.bashrc` for the agents' API keys, `pi` and nvm's node. It does not apply rubric corrections: after a new rubric
version, run `CORRECTION=1 FORCE=1 ONLY=<targets> gather/assess.sh <section>`.

## 4b. Editorial pass (`gather/editorial.sh`; the last step of every gather run)

The reader pass sees one section's records at a time and polishes them. The
editorial pass reads every section's current KPI label and rationale side by
side, so it catches habits that only show in comparison: one KPI describes its
status rule while another states what was found, or one keeps a caveat that
another drops.
It runs only when some current KPI record is unread, meaning no earlier pass
lists it on its report's `Read:` line (`FORCE=1` re-reads, e.g. after a §6
change).
An editor on another model than the assessor's (`EDITORIAL_MODE`, default
`best`, `oracle` when `best` is the assessor's model) writes a report and
proposals. It may restructure a text freely under RUBRIC.md §6, and it edits
nothing else. A fact check on the assessor's model then accepts or rejects each
proposal against the full record (basis included), on facts, meanings, missing
essentials and §6, not on taste. Rejected proposals get one revision by the
editor (or are given up) and one more check.
An accepted proposal must also pass `core/textcheck.py`, the same mechanical
check the reader fix gets. It is then appended as a copy of the current record
with only label and rationale changed: same status, made_at, evidence, digest
(merge seals one if the record had none) and basis, with `by: editorial:<run
id>`, a sentence prefixed to `basis.change_note` naming the record it rewords,
and no one-shot correction flags (`rubric_correction`, `audit_correction`,
`definition_change`: the copy re-judges nothing). The copies are written to a
directory the agents never saw, and all of them validate before the first merge. The copy wins on the made_at
tie by file order, the hysteresis rules see no status change, and staleness is
unaffected.
The report (editor, proposals, fact check, outcome) is committed as
`ledger/assessments/notes/editorial/<run id>.md`. Milestones and statuses are
never touched.

## 5. Bulletin (`views/bulletin.sh <period-dir> <section>`)

1. **snapshot** (`ledger.py snapshot`, deterministic, **self-contained**): the
   ledger as of the cutoff. It includes:
   - new events and background events (effective events only; background
     always includes lifecycle predecessors and the evidence cited by the
     assessments);
   - current and previous assessments;
   - KPI headlines: the required registry metrics as of the PERIOD END, with
     change versus the previous cutoff, comparability caveats and same month
     last year;
   - the frozen chart series;
   - the framework (from framework.yaml).

   It is written to `<period-dir>/snapshot/<section>.json` and committed.
   Drafting, chart rendering and validation read the snapshot, not live
   state, so a later ledger or framework change cannot alter or invalidate a
   committed bulletin.
2. **draft**: from the snapshot only, in the reference format. Footnotes cite
   snapshot sources, and charts are rendered from the frozen series
   (`kpi.py chart`).
3. **edit**: editorial review (structure, clarity, metric-scope hygiene, fidelity
   to the snapshot). No research. A gap is recorded in
   `<period-dir>/gaps/<section>.md`; the next gather's intake agents see those
   bullets.
4. **gate** (`validate.py --snapshot`), fatal by default (`STRICT=0` =
   report-only). It checks that:
   - every cited URL is a snapshot source;
   - every footnote is labelled with the id of the snapshot record it cites
     (an event id, or a metric id for KPI/metric values), its URLs are that
     record's sources, and every number from the start of its sentence (or
     the previous footnote) up to the marker occurs in the cited records
     (bare years excepted);
   - every prose number occurs in the snapshot's typed evidence text (claims,
     values, labels, dates; not ids or metadata);
   - the KPI headlines are reported;
   - charts match the frozen series;
   - every milestone and challenge has its own heading;
   - plus the usual link, footnote and mermaid checks.

`views/roundup.sh <period-dir>` compiles the bulletins into the period README, as
before. Its Quick Reference table is not written by the agent but generated
from the snapshots (`views/quickref.py`: KPI headline values, KPI status and
milestone statuses as of the cutoff, with a link to the period page); the gate
requires it to match the snapshots exactly. Then the script freezes the **period page** `<period-dir>/index.html`
(with its per-section event logs `events-<section>.html`): the
dashboard as of the cutoff, with the period's framework
(`<period-dir>/framework.yaml`). It is committed rather than regenerated, because
an as-of view drifts as later corrections enter the ledger (views/EXPLORER.md).

## 6. Verification model

Regression tests pin every mechanical guarantee above. Each part keeps its
tests in its own `tests/` directory:
- `core/tests/test_ledger.py`: ledger and snapshot, including replay idempotency,
  precedence, supersedes lineage and cycles, staleness digests, frozen
  snapshots and charts, shared driver draws and anchor gaps;
- `core/tests/test_guard.sh`: the write-scope guard; `core/tests/test_lock.sh`:
  the pipeline lock (§4a); `core/tests/test_review.sh`: assess.sh's review
  stage (fix, rollback, blocked and failed rounds, with stubbed stages);
  `core/tests/test_reader.sh`: its reader pass (text-only fix, rounding, discarded
  fixes; `core/textcheck.py`, which the editorial pass shares);
  `core/tests/test_editorial.sh`: the editorial pass end to end on a scratch clone
  of the data repo with a stub `pi` (only checked copies merge, the unread test);
- `core/tests/test_paths.py`: every `$ROOT/...` path and module the pipeline
  scripts use exists (a broken one inside a prompt heredoc fails silently),
  and every runnable script declares `pyyaml` in its PEP 723 block (`uv run`
  installs only what the script itself lists; the core reads framework.yaml);
- `gather/tests/test_collector*.py`: the collectors, on trimmed real fixtures
  (they read the metric registry, so they need the data repo);
- `gather/tests/test_sources.py`: the reference source lists match framework.yaml
  (every watch item has sources, no unknown tags or duplicate URLs);
- `views/tests/test_validate.py` (the bulletin and round-up gate) and
  `views/tests/test_explorer.py`.

Run them all (offline) with:

```sh
f=0; for t in */tests/test_*.py; do uv run "$t" >/dev/null || { echo "FAIL $t"; f=1; }; done
for t in core/tests/test_guard.sh core/tests/test_review.sh core/tests/test_reader.sh core/tests/test_editorial.sh; do sh "$t" >/dev/null || { echo "FAIL $t"; f=1; }; done; [ $f = 0 ]
```

Verification happens at ingest (step 4), so it is done once per fact rather
than once per report. Bulletins re-use verified facts, and their review becomes
editorial. The deterministic gates are `ledger.py check` (the ledger itself),
`kpi.py`/`validate.py` (views), and the regression tests of the checks
themselves.

## 7. Two repositories: mechanism and data

- **Mechanism** (this repo): the code, the pipeline scripts and their prompts,
  the endeavor framework (framework.yaml), the schemas (this file) and the status
  rubric (gather/RUBRIC.md). It is reviewed like code. Layout:

  ```
  README.md DESIGN.md TODO.md   pointer to the site, design, backlog
  framework.yaml                endeavor definitions (read by the pipeline and the dashboard)
  core/     ledger.py kpi.py lib.sh pipeline-lock.sh   shared by gather and views
            drivers.py anchoring.py                     shared ETA drivers, external anchors
  gather/   gather.sh assess.sh RUBRIC.md collectors/   grows the ledger
            sources/ sources.py                         reference sources per watch item
            collect.sh systemd/                         daily collectors (§4a)
            reverify_legacy.py reverify-judge*          legacy re-verification (§3)
  views/    bulletin.sh roundup.sh validate.py explore.py quickref.py
            EXPLORER.md newsletter-intro.md             reads the ledger
  */tests/  each part's regression tests
  ```
- **Data** (`$GE_DATA`, default `./data`, gitignored here; its own git repo,
  public at github.com/pasky/grand-endeavors-data; set up with
  `git clone https://github.com/pasky/grand-endeavors-data.git data`):
  `ledger/`, `metrics/` (registry + KPI assessment specs) and the period
  directories (bulletins, frozen snapshots, gaps, manifests). The pipeline
  commits here, one commit per stage. Its history before 2026-09-30 was
  extracted from this repo with git filter-repo.
- Scripts run with cwd = the data repo and call the code as `$ROOT/<dir>/<tool>`. The
  write-scope guard watches BOTH repos: agents may change only their allowed
  data paths, and nothing in the mechanism repo. Every manifest and state record
  stores `mechanism_commit` and `data_commit`, so any output can be traced to
  the exact code and prompts that produced it.
- Tests use temporary fixture ledgers (`ledger.DATA` is monkeypatched) and never
  touch the data repo.

Migration history (2026-09): the per-period `kpis/` vintages became
`ledger/observations`; the pilot-26H1 notes became verified events; the
pilot-2025 sections became `legacy` events and assessments; `generate.sh` was
retired.

Views of the ledger are described in **views/EXPLORER.md** (the dashboard vs Datasette).

## 8. Known limits / open questions

- Dedup is LLM-driven. The deterministic backstop is a warning heuristic
  over events dated within 7 days: claim word overlap (Jaccard) ≥ 0.6, or a
  reworded claim with a second signal (≥ 0.45 and a shared source URL; ≥ 0.3
  and the same figures, as magnitudes without bare years). Pairs with
  different figures or linked via relates/supersedes are skipped. `lint`
  prints the warnings that involve staged records, and the verifier must
  resolve each one (reject the duplicate, or link it). Duplicates found later
  are withdrawn with a tombstone, or merged with `supersedes`.
- The `rule`-basis publication date is an estimate. Revisions made before our
  first retrieval are invisible. `known_at` reconstructs public history; it is
  not proof of what we held at the time.
- Assessments: `made_at` is the evidence as-of date (the review suggested
  renaming it to `as_of` and adding a separate creation/version time; git
  history holds the creation time for now). Evidence-date checks cannot prove
  that the judgment itself is free of hindsight.
- The bulletin gate is lexical. Footnotes are tied to records (the label is
  the record id) and a cited sentence's numbers must occur in the cited
  records, but it does not prove that the record supports the sentence's
  wording; the edit stage's fidelity reviewer does that. Uncited text is only
  checked against the whole snapshot.
- Git as the database is fine at current volumes (thousands of records). The
  SQLite build is a derived artifact.
