#!/bin/bash
# measure_all.sh <clone> <outdir>
#
# Every development measurement of the paste path for one clone (EVALUATION.md section 2.18),
# with the "checked by DOI only" cap emptied (citeproof runs through
# citeproof_bench.devtools.full_reading), offline:
#   1. corpus-v1 dev + validation: strict replay of $V1_SNAP (gold paste-v1-gold3);
#   2. v2-paste-dev: strict replay of $V2_SNAP (gold paste-v2, corpus-v2);
#   3. v3-paste-dev: strict replay of $V3_SNAP (gold paste-v3, corpus-v3; every style, noise
#      and layout), and test-real: strict replay of $TR_SNAP (the 25 real lists of
#      bench/data/realstrings-v3/test-real); both are development data from 0.2.2 on;
#   4. real-dev ($REALDEV_SET) and real-dev-2 ($REALDEV2_SET): strict replays of their deposits
#      (when they have snapshots/; a deposit recorded only with OpenAlex answering nothing, profile
#      a5-gap-openalex, is replayed with the variant openalex-gap), and the reader-only metrics of their strings
#      ($REALDEV and $REALDEV2_SET/real-dev-input), which also give the grammar of each list;
#   5. stress set: citeproof-bench stress (stress-tune and stress-check, every style and noise),
#      the unseen-shapes set (citeproof_bench.devtools.unseen), the house-styles set
#      (citeproof_bench.devtools.house_styles) and the more-styles set
#      (citeproof_bench.devtools.more_styles);
#   6. for every replay: paste-diagnose (per-reference listings: field differences, reasons,
#      verdicts, harmful changes) and, unless SKIP_SCORE=1, the scorer's score/report/gate
#      --level paste for v1, v2 and v3;
#   7. <outdir>/summary.md: every internal target PASS/FAIL per set, style, noise profile and
#      failing style x noise cell, with the registry requests a lenient replay did not find.
#
# The replays run at the same time, each with JOBS parallel partitions; the stress set runs
# beside them. Each set can be left out: SETS (comma-separated subset of
# v1,v2,v3,test-real,real-dev,real-dev-2,stress,unseen,house,more; default all).
#
# Environment: DEPOSIT (required: the folder holding the paste deposits and
# paste-build-v1/paste-v1-gold3, paste-build-v2/paste-v2, paste-build-v3/paste-v3), REALDEV
# (folder of real-dev *.jsonl files, optional), REALDEV_SET and REALDEV2_SET (the real-dev and
# real-dev-2 folders, optional; RD_REPLAY strict|lenient, default strict), PY (python with
# CiteProof's dependencies, default python3), JOBS (parallel partitions per replay and stress
# styles, default 6), REPLAY (strict|lenient, default strict; V1_REPLAY, V2_REPLAY, V3_REPLAY
# and TR_REPLAY override it per set), V1_SNAP (default snapshots-paste-v1.6, a full re-recording
# seeded from snapshots-paste-v1.5 that answers the requests the 0.2.2 reader adds), V2_SNAP
# (default snapshots-paste-v2.3, likewise over snapshots-paste-v2.2), V3_SNAP (default
# snapshots-paste-v3.1, over snapshots-paste-v3), TR_SNAP (default snapshots-test-real.1, over
# snapshots-test-real; EVALUATION.md section 13.31), SKIP_SCORE=1 (no score/report/gate), STRESS_STYLES (comma-separated
# subset), SUMMARY_PY (a measure_summary.py file to run instead of the clone's module),
# DRY_RUN=1 (print the commands).
#
# Resumable: a replay whose log ends with "0 failed" and a stress folder with cells.json are kept
# when they were made from the same code: each carries a stamp (the clone's HEAD and a hash of
# its uncommitted changes); an output with another stamp is measured again.
set -u
if [ $# -ne 2 ]; then echo "usage: $0 <clone> <outdir>" >&2; exit 2; fi
CLONE=$(realpath "$1")
OUT=$(realpath -m "$2")
if [ -z "${DEPOSIT:-}" ]; then echo "set DEPOSIT to the deposit folder" >&2; exit 2; fi
DEP=$(realpath "$DEPOSIT")
PY=${PY:-python3}
JOBS=${JOBS:-6}
REPLAY=${REPLAY:-strict}
V1_REPLAY=${V1_REPLAY:-$REPLAY}
V2_REPLAY=${V2_REPLAY:-$REPLAY}
V3_REPLAY=${V3_REPLAY:-$REPLAY}
TR_REPLAY=${TR_REPLAY:-$REPLAY}
V1_SNAP=${V1_SNAP:-snapshots-paste-v1.6}
V2_SNAP=${V2_SNAP:-snapshots-paste-v2.3}
V3_SNAP=${V3_SNAP:-snapshots-paste-v3.1}
TR_SNAP=${TR_SNAP:-snapshots-test-real.1}
REALDEV=${REALDEV:-}
REALDEV_SET=${REALDEV_SET:-}
REALDEV2_SET=${REALDEV2_SET:-}
RD_REPLAY=${RD_REPLAY:-strict}
SETS=,${SETS:-v1,v2,v3,test-real,real-dev,real-dev-2,stress,unseen,house,more},
want() { case "$SETS" in *,"$1",*) return 0 ;; *) return 1 ;; esac; }
X=""
if [ "${DRY_RUN:-0}" = "1" ]; then X=echo; fi
export PYTHONPATH=$CLONE/src:$CLONE/bench/src
mkdir -p "$OUT/runs"
cd "$CLONE" || exit 2
START=$(date +%s)
# The code an output was made from: HEAD and a hash of the uncommitted changes to tracked files
# and of the contents of untracked files (a new module changes the stamp too).
STAMP="$(git -C "$CLONE" rev-parse HEAD 2>/dev/null)+$( { git -C "$CLONE" diff HEAD 2>/dev/null; \
  git -C "$CLONE" ls-files -z --others --exclude-standard 2>/dev/null | sort -z | \
  (cd "$CLONE" && xargs -0 -r sha256sum); } | sha256sum | cut -c1-16)"
stamp_ok() { [ -f "$1" ] && [ "$(cat "$1")" = "$STAMP" ]; }

# The citeproof executable of this clone, reading every list in full.
WRAP=$OUT/citeproof-full
cat > "$WRAP" <<EOF
#!/bin/sh
PYTHONPATH=$CLONE/src:$CLONE/bench/src exec $PY -m citeproof_bench.devtools.full_reading "\$@"
EOF
chmod +x "$WRAP"

# Paste and docx tracks of a deposit's partitions (every style, noise and layout).
tracks_of() {
  DEPFOLDER=$1 $PY - <<'EOF'
import json, os
tracks = set()
data = json.load(open(os.path.join(os.environ["DEPFOLDER"], "release.json")))
for rec in (data.get("recordings") or {}).values():
    for pid in rec.get("partitions") or {}:
        track = pid.split(".", 1)[1]
        if track.startswith(("paste-", "docx-")):
            tracks.add(track)
print(",".join(sorted(tracks)))
EOF
}

# The variant that replays a deposit: the public recording, or for a deposit recorded only with
# OpenAlex answering nothing (profile a5-gap-openalex) the variant openalex-gap.
variant_of() {
  DEPFOLDER=$1 $PY - <<'EOF'
import json, os
recs = json.load(open(os.path.join(os.environ["DEPFOLDER"], "release.json"))).get("recordings") or {}
print("openalex-gap" if "public" not in recs and "a5-gap-openalex" in recs else "default")
EOF
}

replay() {  # name deposit split corpus pastebuild mode tracks
  local name=$1 dep=$2 split=$3 corpus=$4 build=$5 mode=$6 tracks=$7 variant=default
  if [ -f "$dep/release.json" ]; then variant=$(variant_of "$dep"); fi
  local log=$OUT/runs/$name.log t0
  if [ -f "$log" ] && grep -q "partition(s) replayed, 0 failed" "$log" && stamp_ok "$OUT/runs/$name.stamp"; then
    echo "[$name] replay kept ($(grep 'partition(s) replayed' "$log"))"
    return 0
  fi
  rm -rf "$OUT/runs/$name" "$OUT/runs/$name.stamp"
  echo "[$name] replay ($mode, $(basename "$dep")) ..."
  t0=$(date +%s)
  $X env CITEPROOF_BENCH_CORPUS=$corpus CITEPROOF_BENCH_PASTE=$build \
    $PY -m citeproof_bench.cli run --out "$OUT/runs/$name" --deposit "$dep" --split "$split" \
    --track "$tracks" --variant "$variant" --"$mode" --jobs "$JOBS" --keep-reports --citeproof "$WRAP" \
    > "$log" 2>&1
  echo "[$name] replay exit $? in $(( $(date +%s) - t0 ))s ($(grep 'partition(s) replayed' "$log" | tail -n 1))"
  echo "$STAMP" > "$OUT/runs/$name.stamp"
}

measure() {  # name corpus pastebuild deposit [score]
  local name=$1 corpus=$2 build=$3 dep=$4 score=${5:-score}
  $X $PY -m citeproof_bench.cli paste-diagnose "$OUT/runs/$name" --paste "$build" --gold "$corpus" \
    --out "$OUT/$name-diag" > "$OUT/$name-diag.log" 2>&1
  echo "[$name] paste-diagnose exit $? ($(tail -n 1 "$OUT/$name-diag.log"))"
  if [ "${SKIP_SCORE:-0}" = "1" ] || [ "$score" != "score" ]; then return 0; fi
  $X env CITEPROOF_BENCH_CORPUS=$corpus $PY -m citeproof_bench.cli score "$OUT/runs/$name" --paste "$build" \
    --gold "$corpus" --out "$OUT/$name-score.json" > "$OUT/$name-score.log" 2>&1
  echo "[$name] score exit $?"
  $X env CITEPROOF_BENCH_CORPUS=$corpus $PY -m citeproof_bench.cli report --score "$OUT/$name-score.json" \
    --out "$OUT/$name-report" --deposit "$dep" --runs "$OUT/runs/$name" > "$OUT/$name-report.log" 2>&1
  echo "[$name] report exit $?"
  $X env CITEPROOF_BENCH_CORPUS=$corpus $PY -m citeproof_bench.cli gate "$OUT/$name-report/bench-report.json" \
    --level paste --paste-build "$build" > "$OUT/$name-gate.txt" 2>&1
  echo "[$name] gate --level paste exit $? (the held-out gates; see $name-gate.txt)"
}

V1B=$DEP/paste-build-v1/paste-v1-gold3
V2B=$DEP/paste-build-v2/paste-v2
V3B=$DEP/paste-build-v3/paste-v3
TRD=$CLONE/bench/data/realstrings-v3/test-real
DIAG=() RUNS=() STRESS=() READER=() RAN=" "

# 1-4: the replays, at the same time
if want v1; then RAN+="v1 "; replay v1 "$DEP/$V1_SNAP" dev,validation "$CLONE/bench/data/corpus" "$V1B" "$V1_REPLAY" \
  "$(tracks_of "$DEP/$V1_SNAP")" & fi
if want v2; then RAN+="v2 "; replay v2 "$DEP/$V2_SNAP" test "$CLONE/bench/data/corpus-v2" "$V2B" "$V2_REPLAY" \
  "$(tracks_of "$DEP/$V2_SNAP")" & fi
if want v3; then RAN+="v3 "; replay v3 "$DEP/$V3_SNAP" test "$CLONE/bench/data/corpus-v3" "$V3B" "$V3_REPLAY" \
  "$(tracks_of "$DEP/$V3_SNAP")" & fi
if want test-real; then RAN+="tr "; replay tr "$DEP/$TR_SNAP" test "$TRD/corpus" "$TRD/paste" "$TR_REPLAY" paste-real & fi
if want real-dev && [ -n "$REALDEV_SET" ] && [ -d "$REALDEV_SET/snapshots" ]; then
  RAN+="rd "; replay rd "$REALDEV_SET/snapshots" dev "$REALDEV_SET/corpus" "$REALDEV_SET/paste" "$RD_REPLAY" paste-real &
fi
if want real-dev-2 && [ -n "$REALDEV2_SET" ] && [ -d "$REALDEV2_SET/snapshots" ]; then
  RAN+="rd2 "; replay rd2 "$REALDEV2_SET/snapshots" dev "$REALDEV2_SET/corpus" "$REALDEV2_SET/paste" "$RD_REPLAY" paste-real &
fi

# 5: the stress set beside the replays
if want stress; then
  if [ -f "$OUT/stress/cells.json" ] && stamp_ok "$OUT/stress/stamp"; then
    echo "[stress] kept"
  else
    (
      echo "[stress] running ..."
      t0=$(date +%s)
      STYLE_ARG=()
      if [ -n "${STRESS_STYLES:-}" ]; then STYLE_ARG=(--style "$STRESS_STYLES"); fi
      rm -rf "$OUT/stress"
      $X $PY -m citeproof_bench.cli stress --out "$OUT/stress" --jobs "$JOBS" "${STYLE_ARG[@]}" > "$OUT/stress.log" 2>&1
      echo "[stress] exit $? in $(( $(date +%s) - t0 ))s ($(tail -n 1 "$OUT/stress.log"))"
      echo "$STAMP" > "$OUT/stress/stamp"
    ) &
  fi
  STRESS+=(--stress "$OUT/stress")
fi
if want unseen; then
  # the unseen-shapes set (hand-written style rules, made-up vocabulary, three layouts; reader only)
  ( $X $PY -m citeproof_bench.devtools.unseen --out "$OUT/unseen" > "$OUT/unseen.log" 2>&1
    echo "[unseen] exit $? ($(tail -n 1 "$OUT/unseen.log"))" ) &
  STRESS+=(--stress "$OUT/unseen")
fi
if want house; then
  # the house-styles set (about forty journal and house styles by rule, books and chapters; reader only)
  ( $X $PY -m citeproof_bench.devtools.house_styles --out "$OUT/house" > "$OUT/house.log" 2>&1
    echo "[house] exit $? ($(tail -n 1 "$OUT/house.log"))" ) &
  STRESS+=(--stress "$OUT/house")
fi
if want more; then
  # the more-styles set (42 styles and shapes with a vocabulary shared with no other set; reader only)
  ( $X $PY -m citeproof_bench.devtools.more_styles --out "$OUT/more" > "$OUT/more.log" 2>&1
    echo "[more] exit $? ($(tail -n 1 "$OUT/more.log"))" ) &
  STRESS+=(--stress "$OUT/more")
fi
# reader-only metrics of the real strings (they also give each list's grammar)
reader() {  # name input
  $X $PY -m citeproof_bench.cli real-dev --input "$2" --out "$OUT/$1" > "$OUT/$1.log" 2>&1
  echo "[$1] exit $? ($(tail -n 1 "$OUT/$1.log"))"
}
if want real-dev && [ -n "$REALDEV" ] && [ -d "$REALDEV" ] && ls "$REALDEV"/*.jsonl > /dev/null 2>&1; then
  reader real-dev "$REALDEV" &
  READER+=(--real-dev "real-dev=$OUT/real-dev")
fi
if want real-dev-2 && [ -n "$REALDEV2_SET" ] && ls "$REALDEV2_SET"/real-dev-input/*.jsonl > /dev/null 2>&1; then
  reader real-dev-2 "$REALDEV2_SET/real-dev-input" &
  READER+=(--real-dev "real-dev-2=$OUT/real-dev-2")
fi
wait

# 6: listings and scores of every replay that ran
ran() { case "$RAN" in *" $1 "*) return 0 ;; *) return 1 ;; esac; }
if ran v1; then measure v1 "$CLONE/bench/data/corpus" "$V1B" "$DEP/$V1_SNAP" & fi
if ran v2; then measure v2 "$CLONE/bench/data/corpus-v2" "$V2B" "$DEP/$V2_SNAP" & fi
if ran v3; then measure v3 "$CLONE/bench/data/corpus-v3" "$V3B" "$DEP/$V3_SNAP" & fi
if ran tr; then measure tr "$TRD/corpus" "$TRD/paste" "$DEP/$TR_SNAP" noscore & fi
if ran rd; then measure rd "$REALDEV_SET/corpus" "$REALDEV_SET/paste" "$REALDEV_SET/snapshots" noscore & fi
if ran rd2; then measure rd2 "$REALDEV2_SET/corpus" "$REALDEV2_SET/paste" "$REALDEV2_SET/snapshots" noscore & fi
wait

# The summary takes every set measured in this folder, also by an earlier call with another
# SETS; a set measured from other code is named.
for pair in v1:v1 v2:v2-paste-dev v3:v3-paste-dev tr:test-real rd:real-dev-full rd2:real-dev-2; do
  short=${pair%%:*} name=${pair#*:}
  if [ -f "$OUT/$short-diag/summary.json" ] || ran "$short"; then
    DIAG+=(--diag "$name=$OUT/$short-diag"); RUNS+=(--runs "$name=$OUT/runs/$short")
    case $short in tr|rd|rd2) DIAG+=(--real-set "$name") ;; esac
    if ! ran "$short" && ! stamp_ok "$OUT/runs/$short.stamp"; then
      echo "[$short] note: kept from an earlier call on other code ($(cat "$OUT/runs/$short.stamp" 2>/dev/null))"
    fi
  fi
done
if [ -f "$OUT/stress/cells.json" ] && ! want stress; then STRESS+=(--stress "$OUT/stress"); fi
if [ -f "$OUT/unseen/cells.json" ] && ! want unseen; then STRESS+=(--stress "$OUT/unseen"); fi
if [ -f "$OUT/house/cells.json" ] && ! want house; then STRESS+=(--stress "$OUT/house"); fi
if [ -f "$OUT/more/cells.json" ] && ! want more; then STRESS+=(--stress "$OUT/more"); fi
for name in real-dev real-dev-2; do
  if [ -f "$OUT/$name/summary.json" ] && ! want "$name"; then READER+=(--real-dev "$name=$OUT/$name"); fi
done

# 7: the summary
SUMMARY=(-m citeproof_bench.devtools.measure_summary)
if [ -n "${SUMMARY_PY:-}" ]; then SUMMARY=("$SUMMARY_PY"); fi
$X $PY "${SUMMARY[@]}" --out "$OUT/summary.md" \
  "${DIAG[@]}" "${STRESS[@]}" "${READER[@]}" "${RUNS[@]}"
echo "[summary] exit $? -> $OUT/summary.md (all sets in $(( $(date +%s) - START ))s)"
