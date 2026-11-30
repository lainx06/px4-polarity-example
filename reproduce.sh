#!/usr/bin/env bash
# Reproduce the six runs of the PX4 fmu-v6x polarity example.
#
# Requirements:
#   python3 (3.12 used)    PyYAML (6.0.1 used)    cbmc 5.95.1
#   curl, patch, sha256sum, diff   (network access to raw.githubusercontent.com for the one download)
#
# Usage:  ./reproduce.sh            writes reproduced/ and compares it with the committed runs-v3/
#         OUT=runs-v3 ./reproduce.sh  regenerates runs-v3/ itself (what the maintainer does after an edit)
set -u
cd "$(dirname "$0")"
OUT="${OUT:-reproduced}"
COMMIT=e48509bc6a51e23b3830d41aa9b407568e816791
URL="https://raw.githubusercontent.com/PX4/PX4-Autopilot/$COMMIT/boards/px4/fmu-v6x/src/board_config.h"
SHA_H=63b29b5f400fd1ed4e79dc2c62adad84f366f6693293e9e1e82fddd774bd59f2
SHA_V=2fceea05616a0660cba5645e7fc780d2e33b61ecfc09b7699b60c42ade8f7198
fail() { echo "reproduce.sh: $*" >&2; exit 1; }

for t in python3 cbmc curl patch sha256sum diff; do command -v "$t" >/dev/null || fail "missing tool: $t"; done
python3 -I -c 'import yaml' 2>/dev/null || fail "missing Python module: PyYAML"
cbmc --version | grep -q '^5\.95\.1' || echo "warning: cbmc is $(cbmc --version), the committed runs used 5.95.1"
echo "tools: $(cbmc --version | head -1); $(python3 --version); PyYAML $(python3 -I -c 'import yaml;print(yaml.__version__)')"

echo "== download board_config.h (PX4 $COMMIT)"
curl -fsSL --proto '=https' --tlsv1.2 -o inputs/board_config.h "$URL" </dev/null || fail "download failed"
[ "$(sha256sum inputs/board_config.h | cut -d' ' -f1)" = "$SHA_H" ] || fail "board_config.h sha256 differs from $SHA_H"
echo "sha256 ok: $SHA_H"

echo "== build the no-bang variant"
patch -s -o inputs/board_config.variant-no-bang.h inputs/board_config.h -i inputs/board_config.variant-no-bang.diff </dev/null || fail "patch failed"
[ "$(sha256sum inputs/board_config.variant-no-bang.h | cut -d' ' -f1)" = "$SHA_V" ] || fail "variant sha256 differs from $SHA_V"
echo "sha256 ok: $SHA_V"

echo "== unit tests"
python3 -I check/test_a02check.py </dev/null 2>&1 | tail -4 || true
python3 -I check/test_a02check.py </dev/null >/dev/null 2>&1 || fail "unit tests failed"

echo "== six runs into $OUT/"
rm -rf "$OUT"; mkdir -p "$OUT"
: > "$OUT/all-runs-stdout.txt"
SIG=VDD_5V_HIPOWER_nOC
NAMES=(x sidecar-run1-no-polarity sidecar-run2-active-low sidecar-run2-active-low sidecar-run4-COUNTERFACTUAL-active-high sidecar-run5-unsourced-level sidecar-run6-no-pull-fact)
HDRS=(x board_config board_config board_config.variant-no-bang board_config board_config board_config)
EXPECT=(x UNKNOWN PROVEN VIOLATED VIOLATED UNKNOWN UNKNOWN)
GOT=()
bad=0
for n in 1 2 3 4 5 6; do
  cmd="python3 -I check/a02check.py --board-header inputs/${HDRS[$n]}.h --sidecar inputs/${NAMES[$n]}.yaml --signal $SIG --gpio-macro GPIO_$SIG --read-macro BOARD_ADC_HIPOWER_5V_OC --out $OUT/run$n --label run$n-v3"
  {
    echo "################ RUN $n (v3)"
    echo "\$ $cmd"
    rc=0; $cmd </dev/null 2>&1 || rc=$?
    echo "[exit code: $rc]"
  } > "$OUT/stdout-run$n.txt"
  cat "$OUT/stdout-run$n.txt" >> "$OUT/all-runs-stdout.txt"
  v=$(grep -m1 '^VERDICT: ' "$OUT/stdout-run$n.txt" | cut -d' ' -f2)
  GOT[$n]="$v"
  [ "$v" = "${EXPECT[$n]}" ] || bad=1
done

echo
echo "== verdicts (run: facts file / code -> verdict, expected)"
printf '%s\n' \
 "1: no polarity / unmodified            -> ${GOT[1]} (expected ${EXPECT[1]})" \
 "2: active_level low / unmodified       -> ${GOT[2]} (expected ${EXPECT[2]})" \
 "3: active_level low / '!' removed      -> ${GOT[3]} (expected ${EXPECT[3]})" \
 "4: active_level high (wrong, control)  -> ${GOT[4]} (expected ${EXPECT[4]})" \
 "5: no source for active_level          -> ${GOT[5]} (expected ${EXPECT[5]})" \
 "6: no external pull-up fact            -> ${GOT[6]} (expected ${EXPECT[6]})"

if [ "$OUT" != runs-v3 ]; then
  echo
  echo "== comparison with the committed runs-v3/ (reports and harnesses, byte for byte)"
  same=1
  for n in 1 2 3 4 5 6; do
    for f in report.txt harness.c; do
      [ -e "runs-v3/run$n/$f" ] || continue
      if diff -q "runs-v3/run$n/$f" "$OUT/run$n/$f" >/dev/null; then echo "run$n/$f identical"; else echo "run$n/$f DIFFERS"; same=0; fi
    done
  done
  [ $same = 1 ] || bad=1
fi
[ $bad = 0 ] && echo "ALL MATCH" || { echo "MISMATCH"; exit 1; }
