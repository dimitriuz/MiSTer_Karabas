#!/usr/bin/env bash
# GHDL run of tb_video_phase (the Profi video line against the CPU clock enable):
# the real clock unit and the rewritten upstream profi_video. The last line is the
# verdict, `tb_video_phase: PASS` or `tb_video_phase: FAIL <reason>`. About a
# dozen simulated frames: budget 15 minutes.
#   sim/run_tb_video_phase.sh [--no-prepare]
set -euo pipefail
cd "$(dirname "$0")/.."
PREPARE=1
if [ "${1:-}" = "--no-prepare" ]; then PREPARE=0; shift; fi
if [ "$PREPARE" = 1 ] && command -v git >/dev/null 2>&1; then python3 tools/prepare_upstream.py; fi
if ! command -v ghdl >/dev/null 2>&1; then exec tools/sim.sh sim/run_tb_video_phase.sh --no-prepare "$@"; fi
UP=build/upstream/src/rtl
STD="--std=93c -fsynopsys"
WORK=build/sim
SRC="sim/models/pll_model.vhd rtl/clk/clkmux2.vhd rtl/clk/clkgate.vhd
     rtl/clk/clkdiv4.vhd rtl/replaced/clock.vhd $UP/video/profi_video.vhd
     sim/tb_video_phase.vhd"
LOG=""
verdict() {
    local code=$?
    if [ "$code" -ne 0 ]; then
        echo "tb_video_phase: FAIL (exit $code), see the lines above"
    fi
    [ -n "$LOG" ] && rm -f "$LOG"
    return $code
}
trap verdict EXIT
LOG=$(mktemp)
mkdir -p "$WORK"
# shellcheck disable=SC2086
ghdl -a $STD --workdir="$WORK" $SRC
# shellcheck disable=SC2086
ghdl -r $STD --workdir="$WORK" tb_video_phase --ieee-asserts=disable "$@" 2>&1 | tee "$LOG" || true
grep -q 'tb_video_phase: PASS' "$LOG"
echo "tb_video_phase: PASS"
