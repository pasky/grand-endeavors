#!/bin/sh
# Grand Endeavors — REASSESS: the scheduled re-assessment of whatever is stale (DESIGN.md §4a).
# =============================================================================
# Assessments are otherwise made only by gather runs (started by hand). This catches what no
# gather brought: new collector observations of a KPI's metrics or a milestone's precursor
# series, late-found events, and open challenges whose advance or setback left the 12-month
# window (gather/RUBRIC.md §7). For every section with a target that `ledger.py stale` lists
# as of today, it runs gather/assess.sh (current rubric, review and reader passes); then, when
# any section was assessed, the editorial pass (gather/editorial.sh: KPI texts side by side),
# then the site refresh and the data push. A failing section does not stop the others, but
# the script exits non-zero. No news is gathered: that stays gather.sh's (TODO.md).
# Run weekly by gather/systemd/grand-endeavors-reassess.timer; holds the pipeline lock.
#
# USAGE:  gather/reassess.sh [section...]   (default: every section)
# ENV:    NO_PUSH=1   do not push the data repo (and allow a branch other than main)
#         DRY_RUN=1   only list the stale targets per section
# =============================================================================
. "$(dirname "$0")/../core/lib.sh"   # set -eu, cwd = the data repo ($D), pipeline lock
TODAY="$(date -u +%Y-%m-%d)"
if [ -z "${NO_PUSH:-}${DRY_RUN:-}" ] && [ "$(git symbolic-ref --short -q HEAD || true)" != main ]; then
	echo "ERROR: data repo $D is not on main (set NO_PUSH=1 to reassess without pushing)" >&2
	exit 1
fi
clean() { [ -z "$(git status --porcelain)" ] && [ -z "$(git -C "$ROOT" status --porcelain)" ]; }
# a failed assessment may leave merged, uncommitted records: never publish or push those
dirty_stop() { echo "ERROR: $1; not publishing (fix by hand, then rerun)" >&2; git status --short >&2; exit 1; }
clean || dirty_stop "a repo has uncommitted or untracked files"
[ $# -gt 0 ] || set -- $SECTIONS
failed=""; assessed=""
for s in "$@"; do
	require_section "$s"
	if ! raw="$(uv run "$ROOT/core/ledger.py" stale "$s" --until "$TODAY")"; then
		echo "ERROR: ledger.py stale $s failed" >&2; failed="$failed $s"; continue
	fi
	stale="$(printf '%s\n' "$raw" | cut -d'|' -f1 | tr '\n' ' ' | sed 's/ *$//')"
	if [ -z "$stale" ]; then echo ">>> $s: nothing stale"; continue; fi
	echo ">>> $s: $stale"
	[ -z "${DRY_RUN:-}" ] || continue
	if UNTIL="$TODAY" sh "$ROOT/gather/assess.sh" "$s"; then assessed="$assessed $s"
	else echo "ERROR: assess $s failed (see above)" >&2; failed="$failed $s"; fi
	clean || dirty_stop "assess $s left uncommitted changes"
done
if [ -n "${DRY_RUN:-}" ]; then
	if [ -n "$failed" ]; then echo "FAILED:$failed" >&2; exit 1; fi
	exit 0
fi
if [ -n "$assessed" ]; then
	SITE=0 sh "$ROOT/gather/editorial.sh" || failed="$failed editorial"   # does nothing unless a KPI text is new
	clean || dirty_stop "the editorial pass left uncommitted changes"
fi
echo ">>> site"
uv run "$ROOT/views/explore.py" site >/dev/null || failed="$failed site"
if [ -z "${NO_PUSH:-}" ]; then
	echo ">>> push data"
	git push -q origin main || failed="$failed push"
fi
if [ -n "$failed" ]; then
	echo "FAILED:$failed" >&2
	exit 1
fi
echo ">>> done: reassess${assessed:- (nothing stale)} ($TODAY)"
