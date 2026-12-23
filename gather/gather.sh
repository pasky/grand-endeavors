#!/bin/sh
# Grand Endeavors — GATHER: grow the ledger for one section ($ROOT/DESIGN.md §4).
# =============================================================================
# Data gathering runs on its own schedule, independent of bulletins. Each run
# covers a publication window [SINCE, UNTIL] and:
#   1. collect  deterministic collectors (collectors/<section>.py), if any
#   2. intake   one web-capable pi agent per watch item (KPI, every framework.yaml
#               milestone and challenge, and an open-ended "beyond" sweep) stages
#               candidate events/observations, deduplicated against the ledger
#   3. verify   a FRESH agent re-checks every staged record against its source:
#               verified / corrected / rejected (plus any registry edits)
#   4. merge    ledger.py merge (deterministic, atomic): admitted -> ledger,
#               rejected -> ledger/rejected/
#   5. assess   re-judge milestone/KPI status for targets touched by the run
#               (made_at = UNTIL; evidence must be public by then)
#   6. state    ledger/state/<section>.json: per-watch-item watermarks
#   7. editorial every section's current KPI label and rationale read side by side
#               (gather/editorial.sh; runs only when one of them is new)
# Windows OVERLAP (default: each item's last UNTIL - 3 days) because articles
# get published/indexed late; dedup + idempotent merges make overlap safe.
# Assessment triggers are stateless (ledger.py stale: evidence newer than the
# latest assessment), so a run that failed before assessing is caught up later.
# Agents never write the ledger directly: they write staging files
# (ledger/staging/, gitignored) and the write-scope guard enforces it.
#
# USAGE:  gather/gather.sh <section>
# ENV:    UNTIL=YYYY-MM-DD   window end (default: today, UTC)
#         SINCE=YYYY-MM-DD   window start for ALL items (default per item: its
#                            last UNTIL - OVERLAP_DAYS; never gathered: UNTIL - 7 days)
#         OVERLAP_DAYS=3
#         ITEMS="kpi milestone:the-bend beyond"   restrict watch items (cost control)
#         SKIP_COLLECT=1     skip deterministic collectors
#         FOCUS="..."        extra research brief for every intake agent (a targeted
#                            run, e.g. quantitative data an ETA needs; still windowed)
#         SKIP_ASSESS=1      stop after merge (a later assess.sh run judges the new
#                            evidence: stale triggers are stateless)
#         EDITORIAL=0        skip the editorial pass (step 7)
#         RESUME=<run id>    continue an aborted run (e.g. a write-scope guard abort mid-intake)
#                            in its staging dir ledger/staging/<section>-<run id>: items whose
#                            events file is there and lints clean are not gathered again, and
#                            verify/merge/state cover them. Pass the same UNTIL/SINCE/ITEMS/FOCUS.
#                            Assumes those files are complete (true after a guard abort: it
#                            runs after the agent finished; not after a killed agent)
#         ALLOW_DIRTY=1      skip the clean-worktree preflight
# =============================================================================
SECTION="${1:?usage: gather.sh <section>}"
. "$(dirname "$0")/../core/lib.sh"
require_section "$SECTION"
require_clean

TODAY="$(date -u +%Y-%m-%d)"
UNTIL="${UNTIL:-$TODAY}"
OVERLAP_DAYS="${OVERLAP_DAYS:-3}"
case "${SINCE:-}$UNTIL$OVERLAP_DAYS" in *[!0-9-]*) echo "ERROR: SINCE/UNTIL must be YYYY-MM-DD" >&2; exit 1 ;; esac
if [ -n "${SINCE:-}" ] && [ "$UNTIL" \< "$SINCE" ]; then echo "ERROR: SINCE $SINCE after UNTIL $UNTIL" >&2; exit 1; fi
item_since() {  # window start for one watch item
	if [ -n "${SINCE:-}" ]; then echo "$SINCE"; return; fi
	last="$(uv run $ROOT/core/ledger.py state "$SECTION" --get-item "$1")"
	if [ -n "$last" ]; then date -u -d "$last - $OVERLAP_DAYS days" +%Y-%m-%d
	else date -u -d "$UNTIL - 7 days" +%Y-%m-%d; fi
}

RUN_ID="${RESUME:-$(date -u +%Y%m%dT%H%M%SZ)}"
RUN_NAME="gather-$SECTION-$RUN_ID"
STAGE="ledger/staging/$SECTION-$RUN_ID"
if [ -n "${RESUME:-}" ] && [ ! -d "$STAGE" ]; then echo "ERROR: RESUME: no staging dir $STAGE" >&2; exit 1; fi
SESS_DIR="ledger/.sessions"
REGISTRY="metrics/$SECTION.csv"
LEDGER_PATHS="ledger/events/$SECTION.jsonl ledger/observations/$SECTION.csv ledger/assessments/$SECTION.jsonl ledger/rejected/$SECTION.jsonl ledger/state/$SECTION.json $REGISTRY"
ALLOWED="$STAGE/ $REGISTRY"   # agents: staging + (audited) registry additions only
APPEND_ONLY="$REGISTRY"        # guard: registry rows accepted before this run can never change
mkdir -p "$STAGE"
APPEND_ONLY_BASE="$STAGE/append-only-base"   # run-start baseline (verifier may drop intake additions)
mkdir -p "$APPEND_ONLY_BASE"
# (a resumed run keeps the original run-start baseline)
[ -f "$REGISTRY" ] && [ ! -f "$APPEND_ONLY_BASE/$(echo "$REGISTRY" | tr / _)" ] \
	&& cp "$REGISTRY" "$APPEND_ONLY_BASE/$(echo "$REGISTRY" | tr / _)"
echo ">>> [$RUN_NAME] until $UNTIL, staging $STAGE"
RUN_START="$(git rev-parse HEAD)"

# --- 1. collect (deterministic) -------------------------------------------------
collector="$ROOT/gather/collectors/$(echo "$SECTION" | tr - _).py"
if [ -f "$collector" ] && [ -z "${SKIP_COLLECT:-}" ]; then
	echo ">>> [$RUN_NAME] collect ($collector)"
	sh "$ROOT/gather/collectors/run.sh" "$SECTION"
	commit "gather $SECTION: collect ($collector, $TODAY)" $LEDGER_PATHS
fi

# --- 2. intake (one agent per watch item) ------------------------------------------
RECENT="$(uv run $ROOT/core/ledger.py recent "$SECTION" --limit 250)"
REG_TEXT="$(uv run $ROOT/core/kpi.py registry "$SECTION")"
# (an assignment, not inline in the prompt heredoc: a failure must abort under set -e)
OBS_HEADER="$(cd "$ROOT/core" && uv run python -c 'import ledger; print(",".join(ledger.OBS_COLUMNS))')"
# Open questions logged by bulletins' edit stage ($ROOT/DESIGN.md §5): input for intake.
GAPS_TEXT="$(cat */gaps/"$SECTION".md 2>/dev/null | grep -E '^[-*] ' | tail -40 || true)"
uv run $ROOT/core/ledger.py items "$SECTION" > "$STAGE/items.txt"
uv run $ROOT/core/ledger.py precursors "$SECTION" > "$STAGE/precursors.txt"
DONE_ITEMS=""
while IFS='|' read -r topic name desc <&3; do
	if [ -n "${ITEMS:-}" ]; then case " $ITEMS " in *" $topic "*) : ;; *) continue ;; esac; fi
	slug="$(printf '%s' "$topic" | tr ':' '-')"
	ISINCE="$(item_since "$topic")"
	if [ "$UNTIL" \< "$ISINCE" ]; then
		echo "ERROR: window for $topic would run backwards ($ISINCE > UNTIL $UNTIL); set SINCE explicitly" >&2; exit 1
	fi
	DONE_ITEMS="$DONE_ITEMS $topic"
	ev="$STAGE/$slug.events.jsonl"; ob="$STAGE/$slug.obs.csv"
	if [ -n "${RESUME:-}" ] && [ -f "$ev" ]; then
		lint_obs=""; [ -f "$ob" ] && lint_obs="--obs $ob"
		if uv run $ROOT/core/ledger.py lint "$SECTION" --events "$ev" $lint_obs >/dev/null; then
			echo ">>> [$RUN_NAME] intake-$slug: staged by the aborted run, kept (RESUME)"; continue
		fi
		echo ">>> [$RUN_NAME] intake-$slug: the aborted run's files do not lint; gathering it again (RESUME)"
	fi
	SRC_TEXT="$(uv run $ROOT/gather/sources.py list "$SECTION" "$topic")"   # (assignment: aborts on error)
	PRE="$(awk -F'|' -v t="$topic" '$1==t{print $2}' "$STAGE/precursors.txt")"
	INTAKE_PROMPT="$(cat <<EOF
You are a news-intake researcher for "Grand Endeavors", a live tracker of
humanity's progress. Section "$SECTION", watch item "$topic" ($name):
  $desc
Read $ROOT/framework.yaml (the "$SECTION" endeavor) and $ROOT/DESIGN.md §2-3 (ledger time
semantics and the event schema; ledger.py check_event is the validator).

WINDOW: developments whose source was PUBLISHED between $ISINCE and $UNTIL
(inclusive). Use your web search and web fetch tools; prefer PRIMARY
sources (agencies, papers, companies, official data) and deep links. VISIT every
source to confirm it states the claim. Stay strictly on this watch item.$( [ "$topic" = beyond ] && printf '\n"beyond" = significant developments for this endeavor that fit NONE of the framework milestones/challenges.\nSkip what another section of framework.yaml covers (another endeavor, or a supplemental section such as\nexobrain: brain-computer interfaces, AI wearables, silent input): its own gather records it.' )

REFERENCE SOURCES curated for this item ($ROOT/gather/sources/$SECTION.yaml). Check
them for releases in the window, especially those whose cadence makes one due, and
cite the specific release or article (deep link), not the listing page. They are a
starting point, NOT a limit: search the open web as well. Sources marked "partly
fetched by the section collector" feed some registered metrics automatically (the
collector's values are in the ledger): do not re-stage those series; their other
content (projections, other figures, announcements) is fair game.
$SRC_TEXT

THE LEDGER ALREADY CONTAINS these $SECTION events (id [kind; topics; verification] claim):
$RECENT

Do NOT re-record anything already there (windows overlap on purpose). A genuine
status change of a known thread (delay, retraction, confirmation, update with new
numbers) is a NEW event with "relates": [{"id": <existing id>, "rel":
update|retraction|confirmation|delay|followup}]. To CORRECT a known event, or to
add a better/primary source to it, stage a replacement record (new id, e.g.
<old id>-r2, full corrected content) with "supersedes": ["<old id>"].

Metric registry (for optional "metrics" links and observations):
$REG_TEXT
$( [ -n "$PRE" ] && printf '\nPRECURSOR SERIES of this milestone (framework.yaml precursors: %s): the best achievement so\nfar on its ladder. When you find a value beyond the latest one in the ledger (ledger.py series), stage\nan observation for it, exactly per the metric definition and with the primary source, as well as the event.\n' "$PRE" )

OPEN GAPS reported by recent bulletins (fill them if they concern this item and
the window; otherwise ignore):
${GAPS_TEXT:-(none)}
$( [ -n "${FOCUS:-}" ] && printf '\nFOCUS OF THIS RUN (prioritize it, still within the window and this watch item):\n%s\n' "$FOCUS" )

OUTPUT (write only these files; any helper scripts or downloaded pages go under
$D/$STAGE/scratch/ (this absolute path), since a file anywhere else, in this repo or in
$ROOT, aborts the run):
1. $ev: one JSON object per line (write via a small python script with
   json.dumps; create the file even if empty). Fields exactly: id
   ("YYYY-MM-DD-slug", date prefix = event date), date, published (YYYY-MM-DD),
   published_basis ("source" if the source states its date, else "seen" =
   today), retrieved ("$TODAY"), kind (achievement|announcement|projection|setback|
   data|analysis|policy|retraction), topics (valid tags: \`uv run $ROOT/core/ledger.py topics $SECTION\`;
   include "$topic"), claim (ONE self-contained sentence, numbers WITH their exact
   metric scope; distinguish achieved vs announced vs projected), headline (the
   claim in one plain line, at most 100 characters, no final full stop: rules in
   $ROOT/gather/HEADLINES.md), sources
   [{url,title,primary}], significance (1 minor, 2 notable, 3 major; skip trivia),
   optional metrics [{metric,obs,value}], optional relates, optional supersedes,
   optional deployment (only when a registered metric's definition asks for deployment
   cases: its fields and counting rules are in that definition), verification
   {"status":"unverified","by":"intake:$RUN_ID","at":"$TODAY"},
   collector "gather:$SECTION/$slug@$RUN_ID".
2. OPTIONAL $ob: observations of REGISTERED metrics that the sources report
   (header exactly: $OBS_HEADER),
   verification "unverified", collector as above, published_basis
   source|rule|seen per $ROOT/DESIGN.md §2. A genuinely new measure needs a new
   row in $REGISTRY with a precise definition (never edit existing rows).
Validate until 0 errors:
    uv run $ROOT/core/ledger.py lint $SECTION --events $ev $( [ -f "$ob" ] && echo "--obs $ob" )
(if you wrote $ob, add --obs $ob). Finally list what you recorded, and anything
important you saw that was published OUTSIDE the window. Never run git add/commit (the
pipeline commits; a commit by you aborts the run).
EOF
)"
	# a provider-side block/refusal (lib.sh PI_BLOCKED; 2026-12-10: health's in-vivo-rejuvenation intake
	# refused twice in a row) is retried once in GATHER_FALLBACK_MODE (default deep); other failures abort
	rm -f "$ev" "$ob"   # (RESUME re-gathers an item whose files did not lint)
	PI_SOFT_FAIL=1; pi_run "intake-$slug" "$INTAKE_PROMPT"; PI_SOFT_FAIL=
	if [ "$PI_RC" != 0 ] && [ -n "$PI_BLOCKED" ]; then
		FB="${GATHER_FALLBACK_MODE:-deep}"
		echo "WARN: intake $topic blocked by the provider; retrying in mode $FB" >&2
		rm -f "$ev" "$ob"
		PI_MODEL="$(pi_mode_model "$FB")"; PI_SOFT_FAIL=1
		pi_run "intake-$slug-$FB" "$INTAKE_PROMPT"
		PI_SOFT_FAIL=; PI_MODEL=""
	fi
	[ "$PI_RC" = 0 ] || { echo "ERROR: stage 'intake-$slug' failed (pi exit $PI_RC$( [ -n "$PI_BLOCKED" ] && echo ', provider block'))" >&2; exit "$PI_RC"; }
	[ -f "$ev" ] || : > "$ev"
	lint_obs=""; [ -f "$ob" ] && lint_obs="--obs $ob"   # (lint validates as if merged)
	uv run $ROOT/core/ledger.py lint "$SECTION" --events "$ev" $lint_obs \
		|| { echo "ERROR: intake $topic staged invalid records ($ev)" >&2; exit 1; }
done 3< "$STAGE/items.txt"

# --- 3. verify (fresh agent) -----------------------------------------------------------
staged_ev="$(find "$STAGE" -maxdepth 1 -name '*.events.jsonl' -size +0 | sort)"
staged_ob="$(find "$STAGE" -maxdepth 1 -name '*.obs.csv' | sort)"
REG_DIFF="$(git diff "$RUN_START" -- "$REGISTRY"; git diff -- "$REGISTRY")"
if [ -n "$staged_ev$staged_ob$REG_DIFF" ]; then
	pi_run verify "$(cat <<EOF
You are an independent VERIFIER for the "$SECTION" ledger. You did not stage any
of this. Staged candidate records from this gather run (windows up to $UNTIL):
$staged_ev $staged_ob
Registry changes in this run (may be empty):
$REG_DIFF

For EVERY staged record: VISIT its source URL(s) and check that the source really
states the claim: the numbers, the metric scope, the event date, the published
date (and basis), the kind (achieved vs announced vs projected), and that it
falls in its item's window (published <= $UNTIL). Check it is not a duplicate of an existing ledger event
(\`uv run $ROOT/core/ledger.py recent $SECTION\`) or of another staged record: lint prints a
"WARN ... duplicate?" line for each likely pair. Resolve every one: reject the
staged duplicate (note: "duplicate of <id>"), or, if it is a genuine status
change or correction, make sure it carries relates/supersedes. Then edit the staged file in place and set
verification to {"status": "verified"|"corrected"|"rejected", "by":
"verify:$RUN_ID", "at": "$TODAY", "note": what you checked, what you corrected,
or why you rejected it}. For observation CSV rows, set the verification column
to verified|corrected|rejected. Corrections must be supported by the source;
otherwise reject. Do not add new records. Every field (numbers, dates, names,
kind) must be stated by a cited source. Background knowledge never counts: an
unsupported detail must be removed or corrected from the source, or the record
rejected. The headline must say no more than the (corrected) claim and follow
$ROOT/gather/HEADLINES.md: fix it where it does not. A "deployment" case must meet the counting rules in its metric's registry
definition (\`uv run $ROOT/core/kpi.py registry $SECTION\`) and its autonomy quote must be
the source's words; correct the case, or remove the field (the event can stay) if it does not.
For registry changes: the definition must be precise and must not duplicate or
rename an existing metric. Existing rows must be unchanged. Revert invalid
additions and reject the rows that use them.
Helper scripts or downloaded pages go under $D/$STAGE/scratch/ (this absolute path; a file
anywhere else, in this repo or in $ROOT, aborts the run).
Validate until 0 errors (no "unverified" may remain):
    uv run $ROOT/core/ledger.py lint $SECTION --final --events $staged_ev $( [ -n "$staged_ob" ] && echo "--obs $staged_ob" )
Report counts: verified / corrected / rejected (with reasons). Never run git add/commit
(the pipeline commits; a commit by you aborts the run).
EOF
)"
	# parsed check (not grep): every staged record must now be verified/corrected/rejected
	uv run $ROOT/core/ledger.py lint "$SECTION" --final --events $staged_ev $( [ -n "$staged_ob" ] && echo "--obs $staged_ob" ) \
		|| { echo "ERROR: verify left unverified or invalid records in $STAGE" >&2; exit 1; }
fi

# --- 4. merge (deterministic) -------------------------------------------------------------
# ONE merge of all staged files: the whole proposed state is validated first,
# nothing is written on error, and a re-run after a crash is a no-op replay.
if [ -n "$staged_ev$staged_ob" ]; then
	uv run $ROOT/core/ledger.py merge "$SECTION" --events $staged_ev $( [ -n "$staged_ob" ] && echo "--obs $staged_ob" )
fi
uv run $ROOT/core/ledger.py check "$SECTION"
commit "gather $SECTION: merge verified intake (until $UNTIL)" $LEDGER_PATHS
# a collector may derive series from intake-staged records (knowledge-beyond's Q-Day gap from
# observations, robots-hardware's deployment cases from events): re-run it once intake merged
# them, so they reach the derived series now
if [ -f "$collector" ] && [ -z "${SKIP_COLLECT:-}" ] && [ -n "$staged_ev$staged_ob" ]; then
	echo ">>> [$RUN_NAME] re-collect after intake ($collector)"
	sh "$ROOT/gather/collectors/run.sh" "$SECTION"
	uv run $ROOT/core/ledger.py check "$SECTION"
	commit "gather $SECTION: re-collect after intake ($collector, $TODAY)" $LEDGER_PATHS
fi

# --- 5. assess (stateless trigger: evidence newer than the latest assessment) -------
# assess.sh applies RUBRIC.md (current rubric version) to targets that `ledger.py stale` reports.
if [ -z "${SKIP_ASSESS:-}" ]; then UNTIL="$UNTIL" ALLOW_DIRTY=1 sh "$ROOT/gather/assess.sh" "$SECTION"
else echo ">>> [$RUN_NAME] assess skipped (SKIP_ASSESS); run gather/assess.sh $SECTION"; fi

# --- 6. state ------------------------------------------------------------------------------------
n_ev="$(cat $staged_ev /dev/null | grep -c . || true)"
items_json="$(printf '%s\n' $DONE_ITEMS | sed 's/.*/"&"/' | paste -sd, -)"
uv run $ROOT/core/ledger.py state "$SECTION" --record "$(printf '{"run": "%s", "since": "%s", "until": "%s", "items": [%s], "staged_events": %s, "spec_commit": "%s", "pi": "%s"}' \
	"$RUN_ID" "${SINCE:-per-item}" "$UNTIL" "$items_json" "$n_ev" "$RUN_START" "$(pi --version 2>&1 | head -1)")"
uv run $ROOT/core/ledger.py check "$SECTION"
commit "gather $SECTION: state (until $UNTIL, run $RUN_ID)" $LEDGER_PATHS
# --- 7. editorial: every section's KPI text side by side (editorial.sh; done at once unless one is
# unread). The run is committed whatever it does; a failure fails this run, after the site refresh.
ed_rc=0
if [ -z "${SKIP_ASSESS:-}" ] && [ "${EDITORIAL:-1}" != 0 ]; then ALLOW_DIRTY=1 SITE=0 sh "$ROOT/gather/editorial.sh" || ed_rc=$?; fi
# refresh the published site, $ROOT/build/ (derived; best effort: the ledger is already committed)
uv run $ROOT/views/explore.py site >/dev/null || echo "WARN: site refresh failed (see above); the ledger is fine" >&2
# KNOWN GAP (TODO.md, deferred): milestones of OTHER sections whose ETA rests on this section's
# series are not re-assessed by this run's new observations; say so, every run
for s in $SECTIONS; do
	[ "$s" = "$SECTION" ] && continue
	uv run $ROOT/core/ledger.py drivers "$s" | while IFS='|' read -r t ds m; do
		if [ "$ds" = "$SECTION" ]; then  # (if, not &&: a false test must not fail the loop under set -e)
			echo "WARN: $s $t: its ETA rests on $SECTION/$m, which this run may have updated; it is NOT re-assessed automatically (cross-section staleness, TODO.md)" >&2
		fi
	done
done
[ "$ed_rc" = 0 ] || { echo "ERROR: the editorial pass failed (exit $ed_rc, see above); the gather itself is committed" >&2; exit "$ed_rc"; }
echo ">>> done: gather $SECTION until $UNTIL"
