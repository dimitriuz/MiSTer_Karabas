#!/usr/bin/env bash
# GHDL run of tb_cpu_out0 (OUT (C),0 against the T80's OUT0 input), the T80 from the
# generated upstream tree. The last line is `tb_cpu_out0: PASS` or `tb_cpu_out0: FAIL ...`.
#   sim/run_tb_cpu_out0.sh [--no-prepare]
set -euo pipefail
cd "$(dirname "$0")/.."
PREPARE=1
if [ "${1:-}" = "--no-prepare" ]; then PREPARE=0; shift; fi
if [ "$PREPARE" = 1 ] && command -v git >/dev/null 2>&1; then python3 tools/prepare_upstream.py >/dev/null; fi
if ! command -v ghdl >/dev/null 2>&1; then exec tools/sim.sh sim/run_tb_cpu_out0.sh --no-prepare "$@"; fi
T80=build/upstream/src/rtl/t80se
STD="--std=93c -fsynopsys -fexplicit"
WORK=build/sim/cpu_out0
LOG=$(mktemp)
trap 'rm -f "$LOG"' EXIT
rm -rf "$WORK"; mkdir -p "$WORK"
# shellcheck disable=SC2086
ghdl -a $STD --workdir="$WORK" $T80/T80_Pack.vhd $T80/T80_MCode.vhd $T80/T80_ALU.vhd $T80/T80_Reg.vhd \
    $T80/T80.vhd $T80/T80s.vhd sim/tb_cpu_out0.vhd 2>&1 | grep -i 'error' || true
# shellcheck disable=SC2086
ghdl -r $STD --workdir="$WORK" tb_cpu_out0 --ieee-asserts=disable 2>&1 | tee "$LOG" || true
if grep -q 'tb_cpu_out0: PASS' "$LOG"; then echo "tb_cpu_out0: PASS"; else echo "tb_cpu_out0: FAIL (see above)"; exit 1; fi
