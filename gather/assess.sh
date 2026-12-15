#!/bin/sh
# Grand Endeavors — ASSESS: (re)judge KPI/milestone/challenge status under RUBRIC.md.
# =============================================================================
# Normally called by gather.sh for targets with new evidence (ledger.py stale).
# Standalone uses: re-assessment after a rubric change, or backfilling statuses.
#
# USAGE:  gather/assess.sh <section>
# ENV:    UNTIL=YYYY-MM-DD   assessment as-of date = made_at (default: today UTC)
#         FORCE=1            assess ALL targets (kpi, milestones, challenges), not just stale ones
#         CORRECTION=1       records are rubric corrections (RUBRIC.md rule 4:
#                            once per target per rubric version, no new-evidence claim)
#         DEFCHANGE=<commit> the framework.yaml definition of the targets changed in that
#                            mechanism commit (RUBRIC.md rule 6)
#         ONLY="milestone:x kpi"   restrict to these targets
#         AUDIT=<audit id>   the ETA audit in ledger/audits/<audit id>/ whose findings the assessor
#                            must address; records set audit_correction (RUBRIC.md rules 7, 8).
#                            Usually with FORCE=1 ONLY="<milestones>" (the audited targets are not stale)
#         REVIEW=0           skip the review stage (default: on when milestones are assessed)
#         ASSESS_REVIEW_MODE the reviewer's pi mode (default deep)
#         REVIEW_FIX_ROUNDS  fix + re-review rounds while MAJOR findings remain (default 3)
#         REVIEW_EXISTING=1  no new assessment: review the COMMITTED current milestone/challenge
#                            records (all, or ONLY=...; they must share one made_at, which becomes
#                            UNTIL) with their notes, fix rounds as usual, and append the result as
#                            new records (same made_at; by = this run). For findings left by an
#                            earlier review, or a newer review model. It is an audit (RUBRIC.md rule 8):
#                            ledger/audits/review-<section>-<run>/, and the records of targets with
#                            MAJOR findings set audit_correction (may re-judge a status). Refuses
#                            targets with newer evidence (re-assess those), AUDIT= and a failed review
#         READER=0           skip the reader pass (labels and rationales read as a reader; default on)
#         ASSESS_READER_MODE the reader reviewer's pi mode (default best; oracle when best is the
#                            assessor's own model)
#         ALLOW_DIRTY=1      skip the clean-worktree preflight
# =============================================================================
SECTION="${1:?usage: assess.sh <section>}"
RUBRIC=v7  # current gather/RUBRIC.md version (= ledger.RUBRIC; checked by core/tests/test_paths.py)
. "$(dirname "$0")/../core/lib.sh"
require_section "$SECTION"
require_clean
UNTIL_GIVEN="${UNTIL:-}"
UNTIL="${UNTIL:-$(date -u +%Y-%m-%d)}"
case "$UNTIL" in *[!0-9-]*) echo "ERROR: UNTIL must be YYYY-MM-DD" >&2; exit 1 ;; esac
if [ "${REVIEW_EXISTING:-}" = 1 ]; then  # the current records' made_at becomes UNTIL; their targets ONLY
	[ -z "${AUDIT:-}" ] || { echo "ERROR: REVIEW_EXISTING is an audit of its own; do not combine it with AUDIT=" >&2; exit 1; }
	RX="$(cd "$ROOT/core" && uv run python - "$SECTION" "$UNTIL" "${ONLY:-}" <<'PY'
import datetime as dt, sys, ledger
sec, until, only = sys.argv[1], dt.date.fromisoformat(sys.argv[2]), sys.argv[3].split()
cur = ledger.assessment_as_of(sec, until)
recs = [a for t, a in sorted(cur.items()) if t.startswith(("milestone:", "challenge:")) and (not only or t in only)]
if not recs:
    sys.exit("ERROR: REVIEW_EXISTING: no committed milestone or challenge assessment to review")
dates = sorted({a["made_at"] for a in recs})
if len(dates) != 1:
    sys.exit(f"ERROR: REVIEW_EXISTING: the current records were made at different dates ({', '.join(dates)}); pick one date's targets with ONLY=")
print(dates[0])
print(" ".join(a["target"] for a in recs))
PY
)"
	RX_DATE="$(printf '%s\n' "$RX" | sed -n 1p)"
	[ -z "$UNTIL_GIVEN" ] || [ "$UNTIL_GIVEN" = "$RX_DATE" ] \
		|| { echo "ERROR: REVIEW_EXISTING: the records were made at $RX_DATE, not UNTIL=$UNTIL_GIVEN" >&2; exit 1; }
	UNTIL="$RX_DATE"; ONLY="$(printf '%s\n' "$RX" | sed -n 2p)"
fi
# --- model helpers (core/tests/test_reader.sh loads them with the reader pass) ---
bare_model() {  # provider/model[:thinking] -> provider/model (the thinking level does not make another model)
	echo "${1%%:*}"
}
assessor_model() {  # the model the assessor runs on: PI_MODEL, else pi's default (settings.json)
	if [ -n "${PI_MODEL:-}" ]; then echo "$PI_MODEL"; return; fi
	python3 -c 'import json, sys
s = json.load(open(sys.argv[1]))
print(s.get("defaultProvider", "?") + "/" + s.get("defaultModel", "?"))' "$AGENT_DIR/settings.json" 2>/dev/null || echo "?/?"
}
# --- end model helpers ---
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
RUN_NAME="assess-$SECTION-$RUN_ID"
STAGE="ledger/staging/assess-$SECTION-$RUN_ID"
SESS_DIR="ledger/.sessions"
NOTES_DIR="ledger/assessments/notes"  # = ledger.NOTES_DIR (checked by core/tests/test_paths.py)
NOTES="$NOTES_DIR/$SECTION/$RUN_ID.md"  # the run's ETA working, committed with its records (by = assess:$RUN_ID[:mode])
ALLOWED="$STAGE/"
mkdir -p "$STAGE"

TARGETS="$(uv run $ROOT/core/ledger.py stale "$SECTION" --until "$UNTIL" $( [ "${FORCE:-}" = 1 ] || [ "${REVIEW_EXISTING:-}" = 1 ] && echo --force ))"
if [ -n "${ONLY:-}" ]; then  # restrict to the given targets (space-separated)
	TARGETS="$(printf '%s\n' "$TARGETS" | while IFS='|' read -r t id; do
		case " $ONLY " in *" $t "*) echo "$t|$id" ;; esac; done)"
fi
warn_drivers() {  # KNOWN GAP (TODO.md, deferred): cross-section ETA drivers are not tracked by `ledger.py stale`
	uv run $ROOT/core/ledger.py drivers "$SECTION" | while IFS='|' read -r t s m; do
		echo "WARN: $SECTION $t: its ETA rests on $s/$m, but a new $m observation will NOT re-assess it (cross-section staleness is not implemented, TODO.md)" >&2
	done
}
[ -n "$TARGETS" ] || { warn_drivers; echo ">>> [$RUN_NAME] nothing to assess"; exit 0; }
SPEC="$(awk -F, -v s="$SECTION" 'NR==1 || $1==s' metrics/kpi-assessment.csv)"
case "$SPEC" in *"
$SECTION,"*) : ;; *) SPEC="(no KPI spec for $SECTION: do NOT assess its 'kpi' target; skip it)" ;; esac
CORR=""
[ -n "${DEFCHANGE:-}" ] && CORR="The framework.yaml definition of these targets changed in mechanism commit $DEFCHANGE
(see: git -C $ROOT show $DEFCHANGE -- framework.yaml). Set \"definition_change\": \"$DEFCHANGE\"
on every record and judge the evidence against the NEW wording only (RUBRIC.md rule 6)."
[ "${CORRECTION:-}" = 1 ] && CORR="Set \"rubric_correction\": \"$RUBRIC\" on every record: these re-judge the existing
evidence under the new rubric (no new-evidence claim). The change_note must
say what the previous assessment got wrong under RUBRIC.md."
AUD=""
if [ -n "${AUDIT:-}" ]; then
	[ -d "ledger/audits/$AUDIT" ] || { echo "ERROR: AUDIT=$AUDIT: no directory ledger/audits/$AUDIT" >&2; exit 1; }
	AUD="An audit of the current assessments found problems: read every report in ledger/audits/$AUDIT/.
Address each finding about your targets, and each rubric-wide or cross-section finding that
applies to them: fix it, or say in the change_note which findings you fixed and why any other
does not hold (RUBRIC.md rules 7 (d) and 8). Set \"audit_correction\": \"$AUDIT\" on every record.
DEFINITION findings await an owner decision: keep the most natural reading, state it in
basis.path, and model the alternative reading as a sensitivity."
fi
# every registered series, all sections: milestone ETAs may rest on a driver from another section
METRICS="$(for f in metrics/*.csv; do s="$(basename "$f" .csv)"; [ "$s" = kpi-assessment ] && continue
	printf '    %s: %s\n' "$s" "$(awk -F, 'NR>1{printf "%s%s", (n++ ? ", " : ""), $1}' "$f")"; done)"
# shared ETA drivers (data drivers.yaml) and external anchors (framework.yaml) of this section's milestones
# (plain assignments: a failing ledger.py aborts under set -e; a pipeline would hide it)
DRIVERS="$(uv run $ROOT/core/ledger.py driver-draws --section "$SECTION")"
DRIVERS="$(printf '%s\n' "${DRIVERS:-(none used by $SECTION milestones)}" | sed 's/^/    /')"
PRECURSORS="$(uv run $ROOT/core/ledger.py precursors "$SECTION")"
PRECURSORS="$(printf '%s\n' "${PRECURSORS:-(none for $SECTION milestones)}" | sed 's/^/    /')"
ANCHORS="$(uv run $ROOT/core/ledger.py anchors "$SECTION")"
ANCHORS="$(printf '%s\n' "${ANCHORS:-(none for $SECTION milestones)}" | sed 's/^/    /')"
AS="$STAGE/assessments.jsonl"

prompt() {  # the assess prompt; $BY names the run (and the fallback mode, if used)
cat <<EOF
Assess the status of these "$SECTION" targets as of $UNTIL under the status rubric
in $ROOT/gather/RUBRIC.md (read it fully; it is binding). Targets (target|assessment id to use):
$TARGETS

Inputs:
- $ROOT/framework.yaml: the "$SECTION" KPI, milestone and challenge definitions (their literal wording).
- KPI spec (fixed; do not choose your own metric, window or benchmark):
$SPEC
- Evidence: the effective events in ledger/events/$SECTION.jsonl with published <= $UNTIL.
  Records superseded via "supersedes" do not count. Legacy (unverified) records may
  inform context but cannot establish 'achieved'. Observations: use
      uv run $ROOT/core/ledger.py series $SECTION <metric> --as-of $UNTIL
  to compute window statistics exactly (show the numbers in basis.window).
- Previous assessments: ledger/assessments/$SECTION.jsonl (the latest per target
  with made_at <= $UNTIL is "prev"), and prev's working notes $NOTES_DIR/$SECTION/<run id>.md,
  where prev.by is "assess:<run id>" or "assess:<run id>:<mode>". RUBRIC.md rule 7: start
  from prev's model and inputs and update them; do not re-derive the forecast from scratch.
- Other sections, for milestone ETAs (RUBRIC.md §4.1 step 2: a driver trend may live
  elsewhere, e.g. AI task horizons in robots-software): ledger/events/<section>.jsonl,
  and the registered series (same "series <section> <metric>" command):
$METRICS
  Cite such data in basis.eta.calc (metric, values, event ids); the evidence list holds
  only $SECTION event ids.
- Shared drivers (RUBRIC.md §4.1 step 2; $D/drivers.yaml has their fits), driver|used_by|params:
$DRIVERS
  A milestone in a driver's used_by samples its draws and never refits it: draw i of
      uv run $ROOT/core/ledger.py driver-draws <driver> --as-of $UNTIL   (CSV; canonical seed and n)
  goes into draw i of your simulation; name the driver id in basis.eta.calc. The mapping onto the
  milestone stays yours (§4.1 step 3). A driver fit you think wrong: say so in the notes, still use it.
- Precursor series (framework.yaml precursors:), target|metric ids: registered series of the
  best achievement so far on the milestone's own scale (its ladder; "series $SECTION <metric>").
  Their new values re-open the milestone like its events do; use them where the mapping onto a
  driver is calibrated (§4.1 step 3), and cite the metric ids and values in basis.eta.calc:
$PRECURSORS
- External anchors (RUBRIC.md §4.1 step 4), target|source|id|relation|deadline|metric ids|note:
$ANCHORS
  For a milestone with anchors, finish its forecast first and write a line "pre-anchor p50: YYYY
  (p10-p90 ..., p_achieved ...)" in its notes section BEFORE reading any anchor series. Then read
  them (series $SECTION <metric> --as-of $UNTIL --with-note: the note gives forecasters=n and the
  question), compare, and explain each gap in
  basis.eta.calc (the crux, citing the anchor's metric id); do not close a gap without a reason
  you would accept without the anchor.
- Every failure scenario of 10% or more names its reference class with counts, or says why no class
  can be counted (then it is a disclosed judgment with a sensitivity) (§4.1 step 5).
$CORR
$AUD
Judge each milestone on its OWN quantity as the framework wording defines it (e.g.
total greenhouse-gas emissions, not CO2 alone). If only a proxy has data, name
the proxy and why it tracks the target in basis.path, and let that uncertainty
show in the ETA.
Milestone ETAs: follow RUBRIC.md §4.1 step by step for EACH milestone, from all the data
above, before choosing its status. Do the arithmetic (uv run python is fine) and write
your working per milestone to $STAGE/eta-notes.md, one section per milestone headed
"## milestone:<slug>": the gap, every data point used, the growth model and why, the
time-to-target calculation, the input register with each input's sensitivity (RUBRIC.md
§4.1 step 7: measured / sourced / assumed), the cross-checks (reference class, discounted
proponent dates, prev ETA), the cruxes, and what changed against prev and why (rule 7);
for an achieved or unknown milestone, briefly why. The pipeline commits this file next to
the records as $NOTES, the audit trail of basis.eta: make it self-contained (inline the
numbers, the final version of any script you ran and its output; other staged files are
not kept). Put the result in basis.eta
{p_achieved, p10, p50, p90, method, calc, cruxes} (RUBRIC.md §4.1 step 5: unconditional
quantiles, null past 2100, so a milestone that probably fails has p50 null) and quote the
median in the label ("ETA ~2034"), or without one the chance ("P(by 2100) 20%").
A gap since a series' last point is unmeasured, not flat; and check a faster-reporting series
of the same outcome when the milestone's own series lags (RUBRIC.md §4.1 step 3).
Do not restate a status band ("5-10 years") as an ETA, and do not answer "not estimable"
or ">10 years" for lack of a series: tie the milestone to a driver or a reference class.
Exponential quantities must be extrapolated exponentially.
A milestone with an "assumes:" entry in framework.yaml is judged as if that assumption held
(RUBRIC.md §4.2): the gate never blocks it, basis.eta.assumes repeats it, the label says
"ETA ~YYYY*" (or "P(by 2100) NN%*" without a median), and basis.blockers reports the gate's real state.
Open challenges (targets challenge:<slug>): follow RUBRIC.md §7, not the ETA steps (no eta-notes
section, no forecast): list the window's advances (each marked corroborated and substantive, or not)
and setbacks in basis (setbacks are reversals with the same evidence bar as advances, sought among
all the section's events; say in each advance's "what" what corroborates it), choose the status they imply, and write the label and rationale as current status
and prospects. Judge results, never the number of events.
If the rubric cannot judge a target (e.g. its KPI series does not cover the
window), write status "unknown" with the label "Unassessed: <reason>" and the
basis keys rule, reason, prev and change_note (evidence may be empty). Never
leave a listed target out.

Write $AS: one JSON object per line with fields exactly: id (EXACTLY as given),
target, status (green|yellow|red, or achieved for milestones), label
("<Verdict>: ..." per RUBRIC.md, at most 100 chars), made_at "$UNTIL", rationale
(2-4 sentences for a general reader, consistent with basis: RUBRIC.md §6), evidence [event ids], by
"$BY", rubric "$RUBRIC", basis (the keys $ROOT/DESIGN.md §3 "Assessment" lists for
KPI, milestone or challenge targets)$( [ "${CORRECTION:-}" = 1 ] && echo ", rubric_correction \"$RUBRIC\"" ).
Validate until 0 errors, and fix the WARN lines it prints about your records (an unexplained
anchor gap, an unnamed shared driver):
    uv run $ROOT/core/ledger.py lint $SECTION --assessments $AS
Never run git add/commit (the pipeline commits; a commit by you aborts the run).
Work only in $STAGE: do not read other runs' files under ledger/staging/ or ledger/.sessions/,
and of $NOTES_DIR/ only your targets' prev working (notes are not evidence).
EOF
}
# complete = one record per target with its given id (target|id pairs) AND lint-clean
as_complete() {
	[ -s "$AS" ] || { echo "ERROR: assess wrote no $AS" >&2; return 1; }
	want_ids="$(printf '%s\n' "$TARGETS" | sort)"
	got_ids="$(uv run python -c 'import json,sys; [print(r.get("target"), r.get("id"), sep="|") for r in map(json.loads, filter(str.strip, open(sys.argv[1])))]' "$AS" | sort)" || return 1
	[ "$want_ids" = "$got_ids" ] || { printf 'ERROR: %s target|id pairs differ from the targets:\nwant:\n%s\ngot:\n%s\n' "$AS" "$want_ids" "$got_ids" >&2; return 1; }
	# by names THIS attempt's run (and mode): it is the link to the committed $NOTES
	bad_by="$(uv run python -c 'import json,sys; [print(r.get("target"), r.get("by")) for r in map(json.loads, filter(str.strip, open(sys.argv[1]))) if r.get("by") != sys.argv[2]]' "$AS" "$BY")" || return 1
	[ -z "$bad_by" ] || { printf 'ERROR: %s records with by other than "%s":\n%s\n' "$AS" "$BY" "$bad_by" >&2; return 1; }
	uv run $ROOT/core/ledger.py lint "$SECTION" --assessments "$AS" || { echo "ERROR: $AS does not lint clean" >&2; return 1; }
	case "$TARGETS" in *milestone:*)  # milestone ETAs need their working (RUBRIC.md §4.1), kept as $NOTES
		[ -s "$STAGE/eta-notes.md" ] || { echo "ERROR: assess wrote no $STAGE/eta-notes.md (the ETA working)" >&2; return 1; } ;;
	esac
}
# Provider-side false-positive blocks ("This request was blocked ...") hit some runs at random
# points. Salvage a complete file; otherwise retry fresh once, then once more in the fallback
# mode (ASSESS_FALLBACK_MODE, default "deep", resolved via modes.json). Other failures abort.
FALLBACK_MODE="${ASSESS_FALLBACK_MODE:-deep}"
NOTE=""
if [ "${REVIEW_EXISTING:-}" = 1 ]; then
	# stage copies of the committed records (new ids, by = this run, audit_correction = this review;
	# the one-shot markers of the originals dropped) and their committed working
	BY="assess:$RUN_ID"; PI_MODEL=""; NOTE=" (review of the committed records)"
	# records with evidence the reviewed ones never saw need a real re-assessment, not a review
	stale_now="$(uv run $ROOT/core/ledger.py stale "$SECTION" --until "$(date -u +%Y-%m-%d)")"
	stale_rx="$(printf '%s\n' "$stale_now" | cut -d'|' -f1 | while read -r t; do
		case " $ONLY " in *" $t "*) echo "$t" ;; esac; done)"
	[ -z "$stale_rx" ] || { echo "ERROR: REVIEW_EXISTING: these targets have evidence newer than their records; re-assess them instead: $(echo $stale_rx)" >&2; exit 1; }
	# the review is an audit of the committed records (RUBRIC.md rule 8): its fixes may re-judge them,
	# status included, without new evidence; the audit directory points at the review file
	AUDIT="review-$SECTION-$RUN_ID"; RX_AUDIT_DIR="ledger/audits/$AUDIT"
	mkdir -p "$RX_AUDIT_DIR"
	# an abort anywhere before the commit must not leave it untracked (require_clean would stop every later run)
	trap '[ -n "${RX_DONE:-}" ] || rm -rf "$RX_AUDIT_DIR"' EXIT
	printf '# Review of the committed %s records as of %s (REVIEW_EXISTING, run %s)\n\nThe findings, fix rounds and the models behind them: %s/%s/%s.review.md. The corrected records set "audit_correction": "%s".\n' \
		"$SECTION" "$UNTIL" "$RUN_ID" "$NOTES_DIR" "$SECTION" "$RUN_ID" "$AUDIT" > "$RX_AUDIT_DIR/README.md"
	runs="$(cd "$ROOT/core" && uv run python - "$SECTION" "$UNTIL" "$BY" "$D/$AS" "$TARGETS" "$AUDIT" <<'PY'
import datetime as dt, json, sys, ledger
sec, until, by, out, targets, audit = sys.argv[1], dt.date.fromisoformat(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6]
ids = dict(l.split("|") for l in targets.split("\n") if l.strip())
cur = ledger.assessment_as_of(sec, until)
runs = []
with open(out, "w") as f:
    for t, aid in ids.items():
        a = {k: v for k, v in cur[t].items()
             if k not in ("_line", "audit_correction", "rubric_correction", "definition_change")}  # (the digest stays: same evidence)
        r = ledger.assess_run(a)
        if r and r not in runs:
            runs.append(r)
        a.update(id=aid, by=by, audit_correction=audit)
        f.write(json.dumps(a, ensure_ascii=False) + "\n")
print("\n".join(runs))
PY
)"
	: > "$STAGE/eta-notes.md"
	for r in $runs; do
		if [ -s "$NOTES_DIR/$SECTION/$r.md" ]; then
			{ printf '# Working of run %s (committed with the records under review)\n\n' "$r"; cat "$NOTES_DIR/$SECTION/$r.md"; echo; } >> "$STAGE/eta-notes.md"
		fi
	done
	[ -s "$STAGE/eta-notes.md" ] || rm -f "$STAGE/eta-notes.md"
else
attempt=1
while :; do
	BY="assess:$RUN_ID"; PI_MODEL=""
	if [ "$attempt" = 3 ]; then PI_MODEL="$(pi_mode_model "$FALLBACK_MODE")"; BY="assess:$RUN_ID:$FALLBACK_MODE"; fi
	rm -f "$AS" "$STAGE/eta-notes.md"   # a fresh attempt never inherits a half-written file or another attempt's working
	PI_SOFT_FAIL=1
	pi_run "assess-$attempt" "$(prompt)"
	PI_SOFT_FAIL=
	[ "$PI_RC" = 0 ] && break
	[ -n "$PI_BLOCKED" ] && NOTE="$NOTE (attempt $attempt blocked by the provider)"   # recorded whatever follows
	if as_complete 2>/dev/null; then
		echo "WARN: assess agent failed (pi exit $PI_RC) after staging a complete, lint-clean $AS: salvaged" >&2
		NOTE="$NOTE (attempt $attempt salvaged: the agent exited $PI_RC after staging a complete, lint-clean file)"
		break
	fi
	if [ -z "$PI_BLOCKED" ] || [ "$attempt" = 3 ]; then
		echo "ERROR: assess failed (pi exit $PI_RC, attempt $attempt$( [ -n "$PI_BLOCKED" ] && echo ', provider block'))" >&2
		exit 1
	fi
	echo "WARN: assess attempt $attempt blocked by the provider; retrying$( [ "$attempt" = 2 ] && echo " in mode $FALLBACK_MODE")" >&2
	attempt=$((attempt + 1))
done
if [ "$attempt" = 3 ]; then NOTE="$NOTE (fallback mode $FALLBACK_MODE: $PI_MODEL)"; fi
fi
as_complete || exit 1
ASSESSOR_MODEL="$(assessor_model)"   # (recorded with the notes, review and commit)

# REVIEW: the ETA audit (2026-10-14 rounds, data ledger/audits/) as a permanent stage. A fresh agent in
# another mode (ASSESS_REVIEW_MODE, default deep; the same mode as a deep-fallback assessor, which is
# then not "another" model) audits the staged milestone and challenge records + notes (challenges since
# 2026-10-28, after an audit of their first assessments changed 4 of 21 colours); while MAJOR findings
# remain, the assessor fixes and the reviewer re-reviews, REVIEW_FIX_ROUNDS times at most (default 3).
# What remains is committed with the run: the accepted review rounds (each naming its reviewer's model),
# then the findings left: a "MAJOR <target>: <n>" line per reviewed target and a final
# "MAJOR: <n>" = their total (both from the last accepted round; a fix whose re-review failed keeps
# the previous round's counts; a round whose per-target lines do not list exactly the reviewed targets or do not
# sum to its total contributes the total only); ledger.py check warns per current target while its
# count (else the total) is > 0. A failed or blocked review is noted, never
# fatal; the one fatal case is a reviewer that edits what it reviews. REVIEW=0 skips the stage.
# --- review stage (core/tests/test_review.sh runs this block with stubs) ---
REVIEW_FILE="$NOTES_DIR/$SECTION/$RUN_ID.review.md"  # = ledger.review_path
REVIEW_TARGETS="$(printf '%s\n' "$TARGETS" | awk -F'|' '$1 ~ /^(milestone|challenge):/ {print $1}' | LC_ALL=C sort)"
review_prompt() {  # $1 = output file, $2 = the previous round's report (re-review after a fix)
cat <<EOF2
Audit the milestone (ETA) and open-challenge (momentum) assessments that another agent just staged for
"$SECTION" as of $UNTIL, before they are committed. Records: $AS; the milestones' working notes:
$STAGE/eta-notes.md (none when only challenges are assessed). Do NOT modify either file;
write only $1 and scratch files under $STAGE/review-work/. Read $ROOT/gather/RUBRIC.md fully
(binding) and the milestones' wording in $ROOT/framework.yaml (description + details). Comparison:
the previous record per target in ledger/assessments/$SECTION.jsonl and its notes
$NOTES_DIR/$SECTION/<run id>.md (prev.by = "assess:<run id>[:mode]"). Evidence: effective events in
ledger/events/<section>.jsonl; series:
    uv run $ROOT/core/ledger.py series <section> <metric> --as-of $UNTIL
$( [ "${REVIEW_EXISTING:-}" = 1 ] && printf '%s\n' "The staged records are copies of the COMMITTED current records (new ids; by = this run): review
them as they stand. For the comparison and check (6), \"previous record\" means the one BEFORE the reviewed
record (the reviewed one is the last for its target in ledger/assessments/$SECTION.jsonl).")
$( [ -n "${2:-}" ] && printf '%s\n' "This is a RE-REVIEW after the assessor's fix: read $2 first. For each of its MAJOR findings say
whether it is fixed or soundly rebutted in the notes' '## Review response' (an unresolved one stays
MAJOR), then check the revised files afresh for regressions.")
For each milestone record check: (1) right quantity for the framework wording and details;
(2) data recency, measurement gaps unmeasured not flat; (3) spot-check 2-3 key numbers against the
ledger; (4) rerun the notes' script and confirm the stored numbers: copy it under
$STAGE/review-work/, inspect array sizes first, batch anything large and cap the process memory
(e.g. ulimit -v 2000000); (5) input register: measured / sourced / assumed labels true,
sensitivities for assumed inputs that matter; (6) RUBRIC.md rule 7: every move vs prev (p10/p50/p90
by a year or more or year<->null, p_achieved by 0.05 or more) attributed, and truly; (7) effective
records only; (8) consistency across milestones sharing a driver; (9) shared drivers: a milestone in a
drivers.yaml used_by samples the driver's draws (ledger.py driver-draws <driver> --as-of $UNTIL) as its
script shows, with no private refit of the driver; (10) anchors (ledger.py anchors $SECTION): the notes
state a pre-anchor p50 before the anchors are read, and each gap (RUBRIC.md §4.1 step 4 thresholds) is
explained in calc with its crux and the anchor's metric id (for a "similar" anchor: how much of it the
wording differences account for), not closed by an unattributed move; (11)
every failure scenario of 10% or more names its reference class with counts, or argues why no class
can be counted and gives a sensitivity (RUBRIC.md §4.1 step 5).
For each challenge record (RUBRIC.md §7; look up every event in basis.advances and basis.setbacks) check:
(a) each advance is on the challenge as framework.yaml words it (description and details), not a
neighbouring problem; a demonstrated result, not an announcement or plan (nor a model, unless the
challenge's goal is itself a model or theory); marked corroborated
only if it rests on more than its proponent's word; marked substantive only if also a step change,
not a refinement; and its key finding first became public in the window (RUBRIC.md §7; a
result_date must be set where the claim dates the finding apart from the event); (b) each setback is a material
reversal (not a measurement that the problem is still unsolved) reported by a third party or by the
party it hurts, and significant ones are not missing, including ones tagged with other topics of the
section; minor setbacks without a corroborated advance make Stalled, not Setback; (c) the status follows
§7 from what survives; (d) the label and rationale match the cited events' numbers and claim no more.
SEVERITY: MAJOR = a factual error vs the ledger, a superseded or corrected claim relied on, the
wrong quantity, arithmetic that does not reproduce, an unattributed or falsely attributed move,
an assumed input labelled measured, a shared driver refitted instead of sampled, an anchor gap left
unexplained or closed without a reason, a failure scenario of 10% or more with neither reference-class
counts nor an argued reason why none can be counted, or another broken RUBRIC.md rule that changes a number (e.g. an optional adjustment without
evidence in the median), or a challenge status that §7 does not support. NOT major: a disclosed assumption with its
sensitivity, an incomplete minor sensitivity, wording.

Write $1: per MAJOR finding the target, what is wrong (with numbers / ids) and what would fix it;
then minor findings briefly. Paraphrase the notes, never copy long passages. End $1 with one line
per reviewed target, "MAJOR <target>: <its MAJOR count>", for exactly these targets:
$(printf '%s\n' "$REVIEW_TARGETS" | sed 's/^/    /')
e.g. "MAJOR milestone:<slug>: 0" or "MAJOR challenge:<slug>: 0", and then the LAST line of $1 must be exactly "MAJOR: <count>"
(the total, = the sum of the per-target counts).
Never run git add/commit: the pipeline commits your report (a commit by you aborts the run).
EOF2
}
review_sums() {  # the records and, if any, the notes (a reviewer must change neither, nor create notes)
	cksum "$AS"; if [ -e "$STAGE/eta-notes.md" ]; then cksum "$STAGE/eta-notes.md"; fi
}
per_target() {  # $1 = report: "<target> <n>" per "MAJOR <target>: <n>" line right before its last line
	awk 'NF { l[++n] = $0 } END { for (i = n - 1; i > 0 && l[i] ~ /^MAJOR [^ ]+: [0-9]+$/; i--) {
		k = l[i]; sub(/^MAJOR /, "", k); sub(/: [0-9]+$/, "", k); v = l[i]; sub(/^.*: /, "", v); print k, v + 0 } }' "$1" | LC_ALL=C sort
}
run_review() {  # $1 = round, $2 = previous report; sets REV_MAJOR (empty = the review failed) and
	# REV_TARGETS ("<target> <n>" lines; empty when they do not cover exactly the milestone targets or sum to REV_MAJOR)
	rev="$STAGE/review-$1.md"; rm -f "$rev"; REV_MAJOR=""; REV_TARGETS=""
	if ! PI_MODEL="$(pi_mode_model "$REVIEW_MODE")"; then
		PI_MODEL="$ASSESS_MODEL"; echo "WARN: review $1 failed: no pi mode '$REVIEW_MODE'" >&2; return 0
	fi
	printf '%s (pi mode %s)\n' "$PI_MODEL" "$REVIEW_MODE" > "$STAGE/review-$1.by"   # provenance, in review.md
	sums="$(review_sums)"
	PI_SOFT_FAIL=1
	pi_run "review-$1" "$(review_prompt "$rev" "${2:-}")"
	PI_SOFT_FAIL=; PI_MODEL="$ASSESS_MODEL"
	[ "$(review_sums)" = "$sums" ] || { echo "ERROR: the reviewer modified $AS or the notes" >&2; exit 1; }
	REV_MAJOR="$(tail -n 1 "$rev" 2>/dev/null | sed -n 's/^MAJOR: 0*\([0-9][0-9]*\)$/\1/p')"
	if [ "$PI_RC" != 0 ] || [ -n "${PI_BLOCKED:-}" ] || [ -z "$REV_MAJOR" ]; then
		echo "WARN: review $1 failed (pi exit $PI_RC$( [ -n "${PI_BLOCKED:-}" ] && echo ', provider block'), or no 'MAJOR: <n>' last line)" >&2
		REV_MAJOR=""; if [ -f "$rev" ]; then mv "$rev" "$rev.rejected"; fi   # a failed round is never committed
		return 0
	fi
	REV_TARGETS="$(per_target "$rev")"
	if [ "$(printf '%s\n' "$REV_TARGETS" | cut -d' ' -f1)" != "$REVIEW_TARGETS" ] \
		|| [ "$(printf '%s\n' "$REV_TARGETS" | awk '{s += $2} END {print s + 0}')" -ne "$REV_MAJOR" ]; then
		echo "WARN: review $1: its 'MAJOR <target>: <n>' lines do not list exactly the reviewed targets or do not sum to 'MAJOR: $REV_MAJOR'; only the total counts" >&2
		REV_TARGETS=""
	fi
}
fix_intro() {  # what the assessor is asked to revise
	if [ "${REVIEW_EXISTING:-}" = 1 ]; then
		echo "$AS holds copies of the committed records under review (new ids; by = this run), and, for
milestones, $STAGE/eta-notes.md their committed working: revise those, do not start over. Keep each
record's basis.change_note account of the move from the previous assessment (for these copies, \"prev\" above
is the record BEFORE the reviewed one) and add what this review fix changed. They set audit_correction
\"$AUDIT\" (RUBRIC.md rule 8): a finding may change a status without new evidence. Keep their
audit_correction and evidence_digest fields as they are."
	else
		echo "You already staged $AS (and, for milestones, $STAGE/eta-notes.md) in this run (your draft: do not
start over)."
	fi
}
review_stage() {  # updates NOTE; writes $STAGE/review.md (nothing when round 1 failed)
	REVIEW_MODE="${ASSESS_REVIEW_MODE:-deep}"; ASSESS_MODEL="${PI_MODEL:-}"
	max_fix="${REVIEW_FIX_ROUNDS:-3}"
	rm -f "$STAGE/review.md"
	run_review 1
	if [ -z "$REV_MAJOR" ]; then NOTE="$NOTE (review failed)"; return 0; fi
	left="$REV_MAJOR"; left_targets="$REV_TARGETS"; tail_note=""; trail="$REV_MAJOR"; r=1
	# fix, then re-review, while MAJOR findings remain (REVIEW_FIX_ROUNDS times at most); round r's
	# report is review-r.md, fix r answers it
	while [ "$left" -gt 0 ] && [ "$r" -le "$max_fix" ]; do
		cp "$AS" "$AS.draft"; if [ -e "$STAGE/eta-notes.md" ]; then cp "$STAGE/eta-notes.md" "$STAGE/eta-notes.md.draft"; fi
		PI_SOFT_FAIL=1
		pi_run "fix-$r" "$(prompt)

$(fix_intro) An independent review found $left MAJOR problem(s): read $STAGE/review-$r.md$( [ "$r" -gt 1 ] && echo " (its round $r; the earlier rounds and your answers to them are in review-1.md ... review-$((r - 1)).md and the notes)"). Revise them in
place: fix each MAJOR finding, or rebut it with evidence in a final '## Review response' section of
$STAGE/eta-notes.md (create it if this run has none; add to it in later rounds). Change only what a finding requires (RUBRIC.md rule 7 applies to your own draft too)."
		PI_SOFT_FAIL=
		if [ "$PI_RC" = 0 ] && [ -z "${PI_BLOCKED:-}" ] && as_complete; then
			rm -f "$AS.draft" "$STAGE/eta-notes.md.draft"
			echo "${ASSESSOR_MODEL:-?}" > "$STAGE/fix-$r.by"
			run_review $((r + 1)) "$STAGE/review-$r.md"
			if [ -z "$REV_MAJOR" ]; then
				trail="$trail, re-review failed"
				tail_note="The re-review after fix $r failed: that fix is unverified, so round $r's counts stand."; break
			fi
			r=$((r + 1)); left="$REV_MAJOR"; left_targets="$REV_TARGETS"; trail="$trail, $REV_MAJOR"
		else  # a failed, blocked or broken fix never replaces the complete draft
			mv "$AS.draft" "$AS"
			if [ -e "$STAGE/eta-notes.md.draft" ]; then mv "$STAGE/eta-notes.md.draft" "$STAGE/eta-notes.md"; else rm -f "$STAGE/eta-notes.md"; fi
			echo "WARN: fix $r failed (pi exit $PI_RC$( [ -n "${PI_BLOCKED:-}" ] && echo ', provider block'), or incomplete); committing the draft reviewed in round $r" >&2
			trail="$trail, fix failed"
			tail_note="Fix $r failed; the draft reviewed in round $r was committed unchanged."; break
		fi
	done
	if [ "$left" -gt 0 ] && [ -z "$tail_note" ]; then tail_note="Stopped after $max_fix fix round(s) (REVIEW_FIX_ROUNDS)."; fi
	if [ "$trail" = 0 ]; then NOTE="$NOTE (review: 0 MAJOR)"; else NOTE="$NOTE (review MAJOR by round: $trail)"; fi
	{
		k=1
		while [ -s "$STAGE/review-$k.md" ]; do
			printf '# Review round %s\n\n' "$k"
			if [ "$k" -gt 1 ] && [ -s "$STAGE/fix-$((k - 1)).by" ]; then printf 'Fix %s by the assessor: %s\n' "$((k - 1))" "$(cat "$STAGE/fix-$((k - 1)).by")"; fi
			if [ -s "$STAGE/review-$k.by" ]; then printf 'Reviewer: %s\n' "$(cat "$STAGE/review-$k.by")"; fi
			echo; cat "$STAGE/review-$k.md"; echo
			k=$((k + 1))
		done
		printf '# Remaining\n\n%s\n' "$tail_note"
		if [ -n "$left_targets" ]; then printf '%s\n' "$left_targets" | awk '{print "MAJOR " $1 ": " $2}'; fi
		printf 'MAJOR: %s\n' "$left"
	} > "$STAGE/review.md"
	if [ "$left" -gt 0 ]; then
		echo "WARN: $left MAJOR review finding(s) remain$( [ -n "$left_targets" ] && printf '%s\n' "$left_targets" | awk '$2 > 0 {printf "%s %s", (n++ ? "," : " in"), $1}'); see $REVIEW_FILE" >&2
	fi
}
# --- end review stage ---
case "$TARGETS" in *milestone:*|*challenge:*) if [ "${REVIEW:-1}" != 0 ]; then review_stage; fi ;; esac
if [ "${REVIEW_EXISTING:-}" = 1 ]; then
	# nothing reviewed, or a fix no reviewer checked: never commit (the trap removes the audit directory)
	[ -s "$STAGE/review.md" ] || { echo "ERROR: REVIEW_EXISTING: the review failed or was skipped; nothing committed" >&2; exit 1; }
	case "$NOTE" in *"re-review failed"*) echo "ERROR: REVIEW_EXISTING: the last fix is unverified (re-review failed); nothing committed" >&2; exit 1 ;; esac
	# audit_correction (the licence to re-judge without new evidence) only on targets with MAJOR findings
	# in an accepted round (all of them when a round's per-target lines were unusable); elsewhere it goes,
	# so the hysteresis check catches a status flip no finding asked for
	flagged=""
	for f in "$STAGE"/review-[0-9]*.md; do
		[ -s "$f" ] || continue
		tot="$(tail -n 1 "$f" | sed -n 's/^MAJOR: 0*\([0-9][0-9]*\)$/\1/p')"
		[ "${tot:-0}" -gt 0 ] || continue
		pt="$(per_target "$f")"
		if [ -z "$pt" ] || [ "$(printf '%s\n' "$pt" | cut -d' ' -f1)" != "$REVIEW_TARGETS" ]; then flagged="$flagged $REVIEW_TARGETS"
		else flagged="$flagged $(printf '%s\n' "$pt" | awk '$2 > 0 {print $1}' | tr '\n' ' ')"; fi
	done
	uv run python - "$AS" "$AUDIT" $flagged <<'PY'
import json, sys
path, audit, flagged = sys.argv[1], sys.argv[2], set(sys.argv[3:])
recs = [json.loads(l) for l in open(path) if l.strip()]
for r in recs:
    r.pop("audit_correction", None)
    if r["target"] in flagged:
        r["audit_correction"] = audit
open(path, "w").write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs))
PY
	if [ -n "$(echo $flagged)" ]; then
		printf '# Review of the committed %s records as of %s (REVIEW_EXISTING, run %s)\n\nThe findings, fix rounds and the models behind them: %s/%s/%s.review.md. The records of targets with MAJOR findings (%s) set "audit_correction": "%s".\n' \
			"$SECTION" "$UNTIL" "$RUN_ID" "$NOTES_DIR" "$SECTION" "$RUN_ID" "$(printf '%s\n' $flagged | sort -u | paste -sd' ' -)" "$AUDIT" > "$RX_AUDIT_DIR/README.md"
	else rm -rf "$RX_AUDIT_DIR"; RX_AUDIT_DIR=""; fi   # a clean review corrects nothing: no audit
fi

# READER PASS: the label and rationale are the dashboard's answer to "where are we, and why?"; a
# reviewer on ANOTHER MODEL than the assessor (ASSESS_READER_MODE, default best; oracle when best is the
# assessor's own model) reads only those, as a reader (gather/RUBRIC.md §6: every sentence must tell a
# general reader something, the words must match the numbers). Records it would change get ONE fix by
# the assessor, limited to label and rationale: the verdict word stays, every number in the new text
# occurs in the record as drafted or rounds one of its numbers (core/textcheck.py: a number may go or be
# rounded, none may appear), and nothing else in the staged files changes; else the fix is discarded. Never fatal, except a reviewer that edits any staged
# file; READER=0 skips it. Added 2026-10-18 after an editorial review (best, oracle) caught run bookkeeping
# ("no new measurements have arrived since the previous assessment") that the ETA review had passed.
# --- reader pass (core/tests/test_reader.sh runs this block with stubs) ---
READER_FILE="$NOTES_DIR/$SECTION/$RUN_ID.reader.md"
reader_prompt() {  # $1 = output file
cat <<EOF3
Read, as a general reader of the dashboard, the status label and rationale of each assessment record
another agent just staged for "$SECTION" in $AS (one JSON object per line). Do NOT modify any file in
$STAGE; write only $1.
What the dashboard shows: the KPI's name and definition ($ROOT/framework.yaml), its label and, always
visible, its rationale; a milestone's or challenge's name, definition and label, with its rationale
shown once the reader opens it. The reader is smart and technical but not a specialist; the numbers'
derivation (basis) is folded away. Writing rules: $ROOT/gather/RUBRIC.md §6 (label, rationale; challenges also §7).
First read each record whole, as an editor: does it tell this reader what the level means in the
world, how fast it moves, and why that earns its status? Is it the text they would want to read?
Then ask of every sentence and label clause what it tells this reader, and whether they would miss
it if it were gone. Flag: sentences about how the status is computed rather than what was found (the
rule, windows, halves: "the status asks whether it keeps its own pace"); a caveat explained away
(keep an uncertainty that matters for the level, drop the explaining-away), or one that could not
change what the reader takes away; a level the reader cannot picture;
precision the data cannot support; run or process bookkeeping ("no new measurements since the previous
assessment", "since the last assessment, two deployments were found"); internal ids, file or metric
names, rubric terms, commit hashes, statistics jargon; restating the definition shown just above;
words that claim more than the numbers in the record's basis support (e.g. "accelerating" when the
halves' rate intervals overlap); and anything a reader cannot understand from what is on the page.
You may restructure a rationale completely and drop any sentence or slot that §6 does not require
(the caveat included). Keep the level, the pace and why it has its status (a clause can be enough).
Shorter is better when nothing is lost, but do not cut what the reader needs to read the status.
Never change the status or the verdict word. Every number must come from the record, its basis
included, as is or rounded (7.9 -> 8, 1.79 -> 1.8); never a figure computed from them (a ratio, a
conversion), which the pipeline rejects.
For each record you would change, write a section "## <target>" with the exact current text, your
proposed label and/or rationale (full text), and one line why. Records you would leave as they are: list
them in one line. The LAST line of $1 must be exactly "EDITS: <the number of records you would change>".
Never run git add/commit.
EOF3
}
fix_prompt() {
cat <<EOF4
You staged the assessment records $AS for "$SECTION" in this run. A reader review ($STAGE/reader.md)
proposes better labels and rationales for the dashboard. Rewrite ONLY the "label" and "rationale" fields
of the records it names, adopting each proposal where it is right under $ROOT/gather/RUBRIC.md §6
(restructuring is fine; correct a proposal that misstates what a number means). Keep each label's
verdict word (the text before its first colon) and at most 100 characters; every number must occur in
the record as drafted, as is or rounded to fewer decimals (an ETA year, a level, a rate: dropping one is
fine, computing a new one is not); change nothing else in $AS and no other file. Then validate:
    uv run $ROOT/core/ledger.py lint $SECTION --assessments $AS
Never run git add/commit.
EOF4
}
staged_sums() {  # every staged file the run commits (a reviewer or a fix must not touch the others)
	for f in "$AS" "$STAGE/eta-notes.md" "$STAGE/review.md"; do [ -e "$f" ] && cksum "$f"; done; true
}
text_fix_ok() {  # $1 = draft, $2 = fixed records: only label/rationale changed, verdict words kept, no
	# number that the drafted record lacks (rounding allowed); prints the number of records whose text changed
	uv run python "$ROOT/core/textcheck.py" "$1" "$2"
}
reader_pass() {  # updates NOTE; writes $STAGE/reader.md (nothing when the review failed)
	ASSESS_MODEL="${PI_MODEL:-}"
	amodel="$(bare_model "$(assessor_model)")"
	READER_MODE="${ASSESS_READER_MODE:-}"
	if [ -z "$READER_MODE" ]; then
		for m in best oracle; do
			if mm="$(pi_mode_model "$m" 2>/dev/null)" && [ "$(bare_model "$mm")" != "$amodel" ]; then READER_MODE="$m"; break; fi
		done
	fi
	rm -f "$STAGE/reader.md"
	if [ -z "$READER_MODE" ] || ! PI_MODEL="$(pi_mode_model "$READER_MODE")"; then
		PI_MODEL="$ASSESS_MODEL"; echo "WARN: reader pass skipped: no pi mode '${READER_MODE:-}' on a model other than the assessor's ($amodel)" >&2
		NOTE="$NOTE (reader pass failed)"; return 0
	fi
	[ "$(bare_model "$PI_MODEL")" != "$amodel" ] || echo "WARN: the reader reviewer runs the assessor's own model ($amodel)" >&2
	READER_BY="$PI_MODEL (pi mode $READER_MODE)"   # provenance, in the committed reader file
	sums="$(staged_sums)"
	PI_SOFT_FAIL=1
	pi_run reader "$(reader_prompt "$STAGE/reader.md")"
	PI_SOFT_FAIL=; PI_MODEL="$ASSESS_MODEL"
	[ "$(staged_sums)" = "$sums" ] || { echo "ERROR: the reader reviewer modified the staged records, notes or review" >&2; exit 1; }
	edits="$(tail -n 1 "$STAGE/reader.md" 2>/dev/null | sed -n 's/^EDITS: 0*\([0-9][0-9]*\)$/\1/p')"
	if [ "$PI_RC" != 0 ] || [ -n "${PI_BLOCKED:-}" ] || [ -z "$edits" ]; then
		echo "WARN: reader pass failed (pi exit $PI_RC, or no 'EDITS: <n>' last line)" >&2
		rm -f "$STAGE/reader.md"; NOTE="$NOTE (reader pass failed)"; return 0
	fi
	if [ "$edits" = 0 ]; then NOTE="$NOTE (reader: 0 edits)"; return 0; fi
	mkdir -p "$STAGE/reader-draft"
	for f in "$AS" "$STAGE/eta-notes.md" "$STAGE/review.md"; do [ -e "$f" ] && cp "$f" "$STAGE/reader-draft/"; done
	PI_SOFT_FAIL=1
	pi_run reader-fix "$(fix_prompt)"
	PI_SOFT_FAIL=
	others="$(staged_sums | grep -v " $AS\$" || true)"
	if [ "$PI_RC" = 0 ] && [ -z "${PI_BLOCKED:-}" ] && as_complete \
		&& [ "$others" = "$(printf '%s\n' "$sums" | grep -v " $AS\$" || true)" ] \
		&& changed="$(text_fix_ok "$STAGE/reader-draft/$(basename "$AS")" "$AS")"; then
		NOTE="$NOTE (reader: $edits suggested, $changed record(s) reworded)"; READER_FIXED=1
	else  # a failed fix, or one that changed more than label/rationale text, never replaces the draft
		for f in "$STAGE/reader-draft/"*; do cp "$f" "$STAGE/$(basename "$f")"; done
		echo "WARN: the reader fix failed or changed more than label/rationale text; committing the draft unchanged" >&2
		NOTE="$NOTE (reader: $edits suggested, fix discarded)"
	fi
	rm -rf "$STAGE/reader-draft"
}
# --- end reader pass ---
if [ "${READER:-1}" != 0 ]; then reader_pass; fi

for t in $(echo "$TARGETS" | cut -d'|' -f1 | grep '^milestone:' || true); do
	grep -qE "^## $t([^a-z0-9-]|\$)" "$STAGE/eta-notes.md" || echo "WARN: $STAGE/eta-notes.md has no '## $t' section" >&2
done
uv run $ROOT/core/ledger.py merge "$SECTION" --assessments "$AS"
# provenance: the model behind each committed file (a model switch shows in the data); the review
# file names its reviewer per round (review_stage)
if [ -s "$STAGE/eta-notes.md" ]; then mkdir -p "$NOTES_DIR/$SECTION"
	if [ "${REVIEW_EXISTING:-}" = 1 ]; then
		if ls "$STAGE"/fix-*.by >/dev/null 2>&1; then head="Review fixes by the assessor: $ASSESSOR_MODEL (run $RUN_ID)"; else head="Reviewed without fixes (run $RUN_ID)"; fi
		head="$head; the working below is copied from the reviewed run(s), whose notes name their own models."
	else head="Assessor: $ASSESSOR_MODEL (run $RUN_ID)"; fi
	{ printf '%s\n\n' "$head"; cat "$STAGE/eta-notes.md"; } > "$NOTES"; fi
if [ -s "$STAGE/review.md" ]; then mkdir -p "$NOTES_DIR/$SECTION"; cp "$STAGE/review.md" "$REVIEW_FILE"; fi
if [ -s "$STAGE/reader.md" ]; then mkdir -p "$NOTES_DIR/$SECTION"
	{ printf 'Reader: %s%s\n\n' "${READER_BY:-?}" "$( [ -n "${READER_FIXED:-}" ] && echo "; its rewording by the assessor: $ASSESSOR_MODEL")"; cat "$STAGE/reader.md"; } > "$READER_FILE"; fi
# (if-statements, not "$(test && echo)": an assignment takes its last substitution's status, fatal under set -e)
if [ "${REVIEW_EXISTING:-}" != 1 ]; then MODELS="assessor $ASSESSOR_MODEL"
elif ls "$STAGE"/fix-*.by >/dev/null 2>&1; then MODELS="fixes $ASSESSOR_MODEL"; else MODELS="no fixes"; fi
reviewers="$(for f in "$STAGE"/review-[0-9]*.md; do [ -s "$f" ] && [ -s "${f%.md}.by" ] && sed 's/ (pi mode.*//' "${f%.md}.by"; done | sort -u | paste -sd/ -)"
if [ -n "$reviewers" ]; then MODELS="$MODELS; reviewer $reviewers"; fi
if [ -n "${READER_BY:-}" ]; then MODELS="$MODELS; reader ${READER_BY% (pi mode*}"; fi
uv run $ROOT/core/ledger.py check "$SECTION"
commit "assess $SECTION as of $UNTIL$( [ "${CORRECTION:-}" = 1 ] && echo " (rubric $RUBRIC correction)"): $(echo "$TARGETS" | cut -d'|' -f1 | tr '\n' ' ')$NOTE$( [ -n "${AUDIT:-}" ] && echo " (audit: $AUDIT)") (models: $MODELS)" \
	"ledger/assessments/$SECTION.jsonl" "$NOTES" "$REVIEW_FILE" "$READER_FILE" ${RX_AUDIT_DIR:+"$RX_AUDIT_DIR"}
RX_DONE=1
warn_drivers
echo ">>> done: assess $SECTION as of $UNTIL"
