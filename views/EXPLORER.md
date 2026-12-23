# Explorer guide

The explorer is a set of read-only **views of the ledger** (the data repo in
`./data`). Nothing in it is canonical. Everything is rebuilt from the ledger
on demand into `build/`, which is gitignored and is the published site
(pasky.or.cz/grand-endeavors/ is a symlink to the main checkout's `build/`).
There are two views over the same data:

| | Dashboard (`build/index.html`) | Datasette (`build/ledger.sqlite`) |
|---|---|---|
| What it is | One curated, self-contained HTML page: the project's front page (plus a per-endeavor event log) | A browsable database with a web UI |
| Best for | A first-time visitor; "where do we stand?" at a glance; sharing | Digging, auditing, ad-hoc questions, exports |
| Needs | Any browser; works offline; email it or host it anywhere | A local server (`uvx datasette ...`) |
| Interaction | Read; rows open to their detail, level by level | Filter, facet, sort, run SQL, export CSV/JSON |
| Shows | The *current* picture: effective records only | Everything, incl. superseded records and legacy rows, with flags |

## Setup (once)

```sh
git clone https://github.com/pasky/grand-endeavors.git && cd grand-endeavors
git clone https://github.com/pasky/grand-endeavors-data.git data   # or set GE_DATA=/path/to/data
```

## Dashboard

```sh
uv run views/explore.py site                            # -> build/: index.html, event logs, period pages, ledger.sqlite (gather.sh runs this)
uv run views/explore.py dashboard --as-of 2026-07-14    # just the pages (+ event logs), as the ledger knew the world on that date
(cd data && uv run ../views/explore.py period pilot-26H1)  # freeze a period page (roundup.sh runs this)
```

The page is the **maximal source of truth** for a reader: it carries the framework itself
(`framework.yaml`: manifesto, every endeavor's intro, KPI, milestone and challenge definitions),
so a first-time visitor needs nothing else. But it shows little of that at once.

### Depth levels

The design rule is iterative deepening: each level answers one question and offers the next.
New material goes to the deepest level whose question it answers.

| Level | Reader's question | Shows |
|---|---|---|
| 1. Home | How are the five endeavors doing? | the scoreboard, the next milestones, the latest major news |
| 2. Endeavor | Where does this one stand? | the KPI, its verdict and history; a row per milestone and challenge; 5 news items |
| 3. Opened row | What is this and why this status? | the definition and the rationale; for a milestone, the closest anyone has come |
| 4. Folds in it | How do you know? | exact criteria, how it was judged, every cited event |
| 5. Event log | What is the source? | the whole claim, source links, corrections and follow-ups |

Four readers to check a change against: a stranger with 30 seconds (level 1, no jargon), a returning
follower (what is new: home and News), someone who knows the field (levels 2 and 3), and a skeptic
who audits one claim (levels 4 and 5; every step there is a click, none is a search).

### Views

One view shows at a time, switched by the URL fragment in pure CSS (`:target`, `:has()`; the page
has no JavaScript). Every view and target has a URL (`#robots-software`, `#climate`, `#news`, `#about`, `#t-climate-milestone-the-bend`,
`#t-climate-kpi`). A target's anchor sits *inside* its fold, so the browser opens the row when it
is linked to. A browser without `:has()` shows all views one below another.

- **Top bar**: home, AI, Robots, Space, Energy, Health, Climate, News, About. The supplemental sections are
  linked from the home page only.
- **Home**: title and tagline, then the *scoreboard*, a row per section: what is measured, the trend, the
  latest value, the pace (the first words of the KPI's assessment label). Robots and Automation is one
  endeavor in two sections, AI and Robots: each has its own row and view, so that neither is buried under the
  other. Then the *next milestones* (each section's soonest one by median year), the *latest news* (the newest
  significance-3 event of five sections) and links to the supplemental sections.
- **Endeavor**: title, the question it comes down to, "Why it matters" (the framework intro; AI and Robots share
  their endeavor's, and tabs above the title join them; `#robots-and-automation` leads to AI), then:
  - **KPI**: one number (`headline_metric`: the first required metric with data), the verdict with its
    reason and the series. The chart's end values show only when the series ends at the headline
    value (a coarser series can end before it). One fold holds everything else: the rationale; what exactly
    we measure (the framework definition, then `kpi_about`: markdown, or
    `{sections: [{title, text, chart, metrics}]}`, each titled section a fold with its
    `views/kpi_charts.py` chart and metric tiles); a counting KPI's cases; how it was judged; the
    evidence; all of the section's other metrics.
  - **Milestones**: a row each: name and gloss, the forecast on a shared time axis (dot = median year,
    hollow after 2100; bar = 80% range; coloured by status) and the status mark with the year, or the chance by 2100 when
    the median is later. An asterisk marks a forecast that rests on an assumption (rubric §4.2), stated in the
    opened row. The axis runs from the as-of date to 2100, compressed (log of 1 + years from
    now / 2). A sequence (`milestones_order: sequence`) keeps the framework's order; independent ones are
    sorted soonest first. A phone drops the axis and keeps the year.
  - **Open challenges** (or fusion's Tech Tree): a row each: name and gloss, and the momentum over the
    last 12 months (gather/RUBRIC.md §7) as a pill.
  - **Latest news**: 5 events (major ones of the last 90 days, topped up with the newest notable ones, then any),
    and the link to the event log.
- A **supplemental section** without a KPI shows its indicators instead, a row each (`metric_rows`); series that only feed another
  one (`_inputs` in metric-labels.yaml) fold below them.
- **News**: the 100 most recently *published* events, the real status changes of the same span and each
  section's latest major event, by day. It shows major events (significance 3) and status changes; a checkbox adds the rest, and a chip per
  section filters (radio buttons and `:has()`). A first
  assessment is our bookkeeping, not news, and a same-day flip back is not a change.
- **About**: the manifesto, how to read the statuses, the record counts, downloads, earlier
  **period pages** and the metric **gaps** (overdue or never observed; never hidden).

**Short labels** are in `views/site-copy.yaml`: each section's short name (top bar, badges) and question, what
its KPI number is, and a gloss of a few words per milestone and challenge. They are display only; the
definitions stay in framework.yaml. A target without a gloss shows its framework description.
A gloss may leave conditions out, but must not describe something easier, harder or different.

**Metric tiles** (deeper levels): the name (`views/metric-labels.yaml`; hover: id and full definition),
the latest value in readable units (`show_value`), its period (hover: publication date, next update),
source links, a `legacy` badge for unverified 2025 values, the change vs the same month a year earlier for a
monthly series, the series (hover: a point's value and date) and "update overdue since …". A ladder
metric (`_levels`) shows its rung. A metric without a label is shown by the first clause of its definition
and `explore.py` warns: add a label when registering a metric.

**Events** outside the logs are one line: the date and the event's `headline` (DESIGN.md §3, gather/HEADLINES.md),
linked to the log entry. A record without one (`gather/headlines.py` fills them) shows its claim, cut
(`clip_claim()`). Where several sections' items are listed together, a badge names each one's section; news also has
a badge for its kind (achievement, announcement, forecast, setback, …). Cited evidence is never capped; a since-corrected or withdrawn record is flagged and keeps its
original claim and sources in a fold, as the logs hold effective records only.

**Event logs** (`events-<section>.html`, next to the page): every effective event of the section, newest
first, grouped by topic in framework order, including "Beyond the framework" and events under no current topic
(tags the framework no longer lists; never silently dropped). An event is shown in full (headline, claim, sources) under its first
topic, with its `#ev-<section>-<id>` anchor, and as a one-line link under later ones. Lifecycle links
(`relates`, `supersedes`) land there, or say "withdrawn".

**Look**: `views/site.css`, inlined into every page (views/STYLE.md has the rules).

**`--as-of`** applies the ledger's time rule: only records *published* by that
date are included, and "overdue" is judged against that date. Two people
building the same as-of date from the same data commit get the same page.
That makes it the right way to answer "what did we know on date X?"

### Period pages

`explore.py period <period-dir>` freezes `<period-dir>/index.html` and its event
logs in the data repo (published as `build/<period-dir>/`): the dashboard as of the
period's cutoff, rendered with the framework in force for that period
(`<period-dir>/framework.yaml`, copied from the mechanism repo on the first run
and kept). An existing page is never replaced silently: a re-run of roundup.sh
keeps it, and `--force` (with a `--note` saying why) regenerates it. Sections without a bulletin in that period are marked "not
covered". The page is frozen because a regenerated as-of view drifts: later
corrections of facts that were public by the cutoff, and assessments written
retrospectively, enter it. pilot-2025 and pilot-26H1 were reconstructed this
way on 2026-10-02 (with the framework of 2026-01-05) and say so; they predate
the event logs (one page, every event under each topic). W38, a pipeline test
run, has no page.

Size: the front page is about 2 MB (500 KB gzipped) and the event logs about 4 MB together (December 2026).
Consecutive weeks differ little, so git stores period pages as deltas (measured before the redesign, on
smaller pages: twelve weekly ones took 9.4 MB on disk and 240 KB packed). Keep both as plain text; gzip would defeat the deltas.

## Datasette

```sh
uv run views/explore.py build                             # -> build/ledger.sqlite + metadata.json
uvx datasette build/ledger.sqlite -m build/metadata.json  # http://127.0.0.1:8001
```

The `--as-of` flag works for `build` too. Useful starting points:
- **Canned queries** (front page):
  - *KPI dashboard*: latest value, change with comparability flag, year-ago
    change and schedule per metric;
  - *Events by milestone*: e.g. topic `milestone:the-bend`;
  - *Lifecycle threads*: event pairs linked via `relates` (update, delay,
    retraction …) or `supersedes` (corrections);
  - *Legacy vs verified*: how much of each section rests on unverified
    legacy records;
  - *Overdue metrics*.
- **Views**:
  - `current_events` / `current_obs`: effective records only, i.e. what the
    dashboard shows;
  - `latest_kpi`, `milestone_status` (latest assessment and its predecessor),
    `recent_events`, `gaps`.
- **Tables**:
  - `events`: all records, incl. superseded ones. `effective=0` and
    `superseded_by` show the correction trail; JSON columns keep nested
    fields.
  - `event_topics`, `event_sources`, `event_relates`, `event_supersedes`;
  - `observations`: every row incl. revisions and legacy values;
    `tier`/`effective` show which row wins;
  - `assessments`: the full history, incl. pre-rubric records;
  - `metrics`: the registry, with `next_expected`/`overdue`;
  - `sections`, `topics`.
- **Click-throughs**: click a column value to facet (e.g. `verification_status`
  or `kind`); use "View and edit SQL" for anything else. Every result has
  CSV/JSON export links.

Example SQL:

```sql
-- What re-verification changed in climate (old claim -> new claim)
SELECT s.event_id AS new, s.superseded_id AS old, n.verification_status, o.claim AS old_claim, n.claim AS new_claim
FROM event_supersedes s JOIN events n ON n.section = s.section AND n.id = s.event_id
JOIN events o ON o.section = s.section AND o.id = s.superseded_id
WHERE s.section = 'climate';

-- Major verified news published in September 2026, all endeavors
SELECT section, date, claim FROM current_events
WHERE significance = 3 AND verification_status != 'legacy' AND known_at >= '2026-09-01'
ORDER BY known_at DESC;
```

(Column names are in each table's page header; `explore.py` holds the schema.)

## Which one when

- A weekly look, or sending someone "where are we": **dashboard**.
- "Why is The Bend yellow?", "what did re-verification correct?", "which
  sources do we lean on most?", or exporting a series: **Datasette**.
- "What did we know when the 26H1 bulletin was cut?": either, with
  `--as-of 2026-07-14`.
- Bulletins (`data/pilot-*/<section>.md`) are the third, narrative view, cut
  at a fixed date with a frozen snapshot; the period page is the dashboard at
  that cutoff.

## Publishing

- `explore.py site` (run by gather.sh after each gather) rewrites `build/`,
  which is the published directory; the old `dashboard.html` URL redirects to
  the new front page.
- **Previews** (side-agent worktrees): after a change visible on the site, run
  `uv run views/explore.py site` in your worktree; the preview is at
  `https://pasky.or.cz/grand-endeavors/<slot>/` (`<slot>` = the worktree directory
  name minus `<repo>-agent-`, e.g. `worktree-0002`). Give the owner that URL. The
  side-agent start/finish scripts create the link and remove it after the merge,
  then rebuild the published site.
- Datasette can be published read-only with `datasette publish` (Cloud Run,
  Fly, Vercel); not set up yet (TODO).
