#!/bin/bash
# measure_all.sh <clone> <outdir>
#
# Every development measurement of the paste path for one clone (EVALUATION.md section 2.18),
# with the "checked by DOI only" cap emptied (citeproof runs through
# citeproof_bench.devtools.full_reading), offline:
#   1. corpus-v1 dev + validation: strict replay of $V1_SNAP (gold paste-v1-gold3),
#      paste-diagnose, and the frozen scorer's score/report/gate --level paste;
#   2. v2-paste-dev: strict replay of $V2_SNAP (gold paste-v2, corpus-v2), the same;
#   3. stress set: citeproof-bench stress (stress-tune and stress-check, every style and noise),
#      and the unseen-shapes set (citeproof_bench.devtools.unseen: hand-written style rules,
#      made-up vocabulary, line / blank-line / hanging-indent layouts);
#   4. real-dev reader metrics when $REALDEV holds *.jsonl files, and the full verdict and
#      corrected-list run of real-dev (replay of its deposit, paste-diagnose, score) when
#      $REALDEV_SET is the real-dev folder (corpus/, paste/, snapshots/);
#   5. <outdir>/summary.md: one table per set, every internal target PASS/FAIL per style and noise,
#      with the registry requests a lenient replay did not find.
#
# Environment: DEPOSIT (required: the folder holding the corpus-v1 and v2 paste deposits and
# paste-build-v1/paste-v1-gold3, paste-build-v2/paste-v2), REALDEV (folder of real-dev *.jsonl
# files, optional), REALDEV_SET (the real-dev folder, optional; RD_REPLAY strict|lenient, default
# strict), PY (python with CiteProof's dependencies, default python3), JOBS (parallel
# replays and stress styles, default 8), REPLAY (strict|lenient, default strict; V1_REPLAY and
# V2_REPLAY override it per set), V1_SNAP (the corpus-v1 paste deposit inside DEPOSIT, default
# snapshots-paste-v1.5, a re-recording seeded from snapshots-paste-v1.2 that answers the requests
# a newer reader adds), V2_SNAP (default snapshots-paste-v2.2, seeded from snapshots-paste-v2.1,
# itself seeded from snapshots-paste-v2;
# V2_REPLAY=lenient instead counts a missed request as unavailable), SKIP_SCORE=1
# (no score/report/gate), STRESS_STYLES (comma-separated subset), DRY_RUN=1 (print the commands).
#
# The settings used for the development measurements of 0.2.0:
# V1_SNAP=snapshots-paste-v1.5 V1_REPLAY=strict V2_SNAP=snapshots-paste-v2.2 V2_REPLAY=strict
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
JOBS=${JOBS:-8}
REPLAY=${REPLAY:-strict}
V1_REPLAY=${V1_REPLAY:-$REPLAY}
V2_REPLAY=${V2_REPLAY:-$REPLAY}
V1_SNAP=${V1_SNAP:-snapshots-paste-v1.5}
V2_SNAP=${V2_SNAP:-snapshots-paste-v2.2}
REALDEV=${REALDEV:-}
X=""
if [ "${DRY_RUN:-0}" = "1" ]; then X=echo; fi
export PYTHONPATH=$CLONE/src:$CLONE/bench/src
mkdir -p "$OUT/runs"
cd "$CLONE" || exit 2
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

# Paste and docx tracks of the partitions (every style, noise and layout of the deposits).
TR=$(DEP=$DEP V1_SNAP=$V1_SNAP V2_SNAP=$V2_SNAP $PY - <<'EOF'
import json, os
tracks = set()
for rel in (os.environ["V1_SNAP"], os.environ["V2_SNAP"]):
    data = json.load(open(os.path.join(os.environ["DEP"], rel, "release.json")))
    for rec in (data.get("recordings") or {}).values():
        for pid in rec.get("partitions") or {}:
            track = pid.split(".", 1)[1]
            if track.startswith(("paste-", "docx-")):
                tracks.add(track)
print(",".join(sorted(tracks)))
EOF
)

replay() {  # name deposit split corpus pastebuild mode [tracks]
  local name=$1 dep=$2 split=$3 corpus=$4 build=$5 mode=$6 tracks=${7:-$TR}
  local log=$OUT/runs/$name.log
  if [ -f "$log" ] && grep -q "partition(s) replayed, 0 failed" "$log" && stamp_ok "$OUT/runs/$name.stamp"; then
    echo "[$name] replay kept ($(grep 'partition(s) replayed' "$log"))"
    return 0
  fi
  rm -rf "$OUT/runs/$name" "$OUT/runs/$name.stamp"
  echo "[$name] replay ($mode, $(basename "$dep")) ..."
  $X env CITEPROOF_BENCH_CORPUS=$corpus CITEPROOF_BENCH_PASTE=$build \
    $PY -m citeproof_bench.cli run --out "$OUT/runs/$name" --deposit "$dep" --split "$split" \
    --track "$tracks" --"$mode" --jobs "$JOBS" --keep-reports --citeproof "$WRAP" > "$log" 2>&1
  echo "[$name] replay exit $? ($(grep 'partition(s) replayed' "$log" | tail -n 1))"
  echo "$STAMP" > "$OUT/runs/$name.stamp"
}

measure() {  # name corpus pastebuild deposit
  local name=$1 corpus=$2 build=$3 dep=$4
  $X $PY -m citeproof_bench.cli paste-diagnose "$OUT/runs/$name" --paste "$build" --gold "$corpus" \
    --out "$OUT/$name-diag" > "$OUT/$name-diag.log" 2>&1
  echo "[$name] paste-diagnose exit $? ($(tail -n 1 "$OUT/$name-diag.log"))"
  if [ "${SKIP_SCORE:-0}" = "1" ]; then return 0; fi
  $X env CITEPROOF_BENCH_CORPUS=$corpus $PY -m citeproof_bench.cli score "$OUT/runs/$name" --paste "$build" \
    --gold "$corpus" --out "$OUT/$name-score.json" > "$OUT/$name-score.log" 2>&1
  echo "[$name] score exit $?"
  $X env CITEPROOF_BENCH_CORPUS=$corpus $PY -m citeproof_bench.cli report --score "$OUT/$name-score.json" \
    --out "$OUT/$name-report" --deposit "$dep" --runs "$OUT/runs/$name" > "$OUT/$name-report.log" 2>&1
  echo "[$name] report exit $?"
  $X env CITEPROOF_BENCH_CORPUS=$corpus $PY -m citeproof_bench.cli gate "$OUT/$name-report/bench-report.json" \
    --level paste --paste-build "$build" > "$OUT/$name-gate.txt" 2>&1
  echo "[$name] gate --level paste exit $? (official held-out gates; see $name-gate.txt)"
}

V1B=$DEP/paste-build-v1/paste-v1-gold3
V2B=$DEP/paste-build-v2/paste-v2
REALDEV_SET=${REALDEV_SET:-}
RD_REPLAY=${RD_REPLAY:-strict}
replay v1 "$DEP/$V1_SNAP" dev,validation "$CLONE/bench/data/corpus" "$V1B" "$V1_REPLAY" &
replay v2 "$DEP/$V2_SNAP" test "$CLONE/bench/data/corpus-v2" "$V2B" "$V2_REPLAY" &
if [ -n "$REALDEV_SET" ] && [ -d "$REALDEV_SET/snapshots" ]; then
  replay rd "$REALDEV_SET/snapshots" dev "$REALDEV_SET/corpus" "$REALDEV_SET/paste" "$RD_REPLAY" paste-real &
fi
wait
measure v1 "$CLONE/bench/data/corpus" "$V1B" "$DEP/$V1_SNAP" &
measure v2 "$CLONE/bench/data/corpus-v2" "$V2B" "$DEP/$V2_SNAP" &
DIAG_RD=()
if [ -n "$REALDEV_SET" ] && [ -d "$OUT/runs/rd" ]; then
  SKIP_SCORE=1 measure rd "$REALDEV_SET/corpus" "$REALDEV_SET/paste" "$REALDEV_SET/snapshots" &
  DIAG_RD=(--diag "real-dev-full=$OUT/rd-diag" --runs "real-dev-full=$OUT/runs/rd")
fi

if [ -f "$OUT/stress/cells.json" ] && stamp_ok "$OUT/stress/stamp"; then
  echo "[stress] kept"
else
  echo "[stress] running ..."
  STYLE_ARG=()
  if [ -n "${STRESS_STYLES:-}" ]; then STYLE_ARG=(--style "$STRESS_STYLES"); fi
  rm -rf "$OUT/stress"
  $X $PY -m citeproof_bench.cli stress --out "$OUT/stress" --jobs "$JOBS" "${STYLE_ARG[@]}" > "$OUT/stress.log" 2>&1
  echo "[stress] exit $? ($(tail -n 1 "$OUT/stress.log"))"
  echo "$STAMP" > "$OUT/stress/stamp"
fi
wait

# the unseen-shapes set (hand-written style rules, made-up vocabulary, three layouts; reader only)
$X $PY -m citeproof_bench.devtools.unseen --out "$OUT/unseen" > "$OUT/unseen.log" 2>&1
echo "[unseen] exit $? ($(tail -n 1 "$OUT/unseen.log"))"

RD_ARG=()
if [ -n "$REALDEV" ] && [ -d "$REALDEV" ] && ls "$REALDEV"/*.jsonl > /dev/null 2>&1; then
  $X $PY -m citeproof_bench.cli real-dev --input "$REALDEV" --out "$OUT/real-dev" > "$OUT/real-dev.log" 2>&1
  echo "[real-dev] exit $? ($(tail -n 1 "$OUT/real-dev.log"))"
  RD_ARG=(--real-dev "$OUT/real-dev")
else
  echo "[real-dev] not present ($REALDEV): skipped"
fi

$X $PY -m citeproof_bench.devtools.measure_summary --out "$OUT/summary.md" \
  --diag "v1=$OUT/v1-diag" --diag "v2-paste-dev=$OUT/v2-diag" --stress "$OUT/stress" --stress "$OUT/unseen" "${RD_ARG[@]}" \
  "${DIAG_RD[@]}" --runs "v1=$OUT/runs/v1" --runs "v2-paste-dev=$OUT/runs/v2"
echo "[summary] exit $? -> $OUT/summary.md"
