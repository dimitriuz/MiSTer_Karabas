# Profi (DS80) border against the paper (2026-12-03)

## Symptom

`prof_v12fin.trd` draws squares around the screen edge, partly in the border (`OUT (C),r`).
On the board the border squares usually sat one hi-res pixel left or right of the paper
squares. Nine launches gave two states only: four about +1 pixel, five about -1; stable
within a run and the same at the top and the bottom.

## Cause

In DS80 one CPU T state at 3 MHz is 8 `clk_bus`, 4 pixels. `profi_video`'s pixel counter
runs on the gated `clk_rgb` and nothing aligned it to `clock.vhd`'s `ena_cnt`, so the
distance from the frame INT to the first CPU enable depended on the machine's history. A
simulation of the unfixed units measured 3 or 7 `clk_bus` with CPU counts one apart, and
1 and 5 as well after turbo-speed histories.

## Fix

`clock.vhd` gives `VID_PHASE`, true on one of the four pixel edges in 8 `clk_bus`. The
rewritten `profi_video` wraps its line in DS80 only where `VID_PHASE` is 1, so the frame
INT falls 3 `clk_bus` before a CPU enable (first tried with 5, the midpoint of the two board states; see Board). After a
mode switch one line is up to 3 pixels longer, once; 768 = 0 mod 4 keeps the alignment.
Without DS80 the line wraps as before.

## Checks

| Check | Pass condition | Result |
|---|---|---|
| `tb_video_phase` without the fix | fails | 6 checks fail |
| `tb_video_phase` | INT -> CPU enable 3 `clk_bus` after every history; no line over 771 pixels | PASS |
| Python tests | all pass | 156 pass |
| `check_upstream`, `elab_upstream` | OK / exit 0 | OK / exit 0 |
| Build, seed 11 | `check_timing: OK` | FAIL, -0.109 ns setup on `pll_hdmi` |
| Build, seed 12 | `check_timing: OK` | FAIL, -1.318 ns setup, `vframe_gen` `c[1]` -> `vs` |
| Build, seed 13 | `check_timing: OK` | OK, worst slack +0.249 ns |
| `run_all` (lock 5 build) | 0 failed | 34 passed, 2 failed: `tb_jtopl_eg_rate`, `tb_mcu_input` (below) |
| Board, lock 5 | border squares line up over 7 launches | stable, but border 2 px (1 hi-res pixel) right of the paper in all 7 (yesterday's build: -3 / +2 in two states) |
| Build, lock 3, seed 13 | `check_timing: OK` | OK, worst slack +0.242 ns; `tb_video_phase`, `tb_clock`, unit tests pass |
| Build, lock 3 on main with the `.pro` merge, seed 13 | `check_timing: OK` | FAIL, -0.032 ns setup on `pll_hdmi` |
| Build, same tree, seed 14 | `check_timing: OK` | OK, worst slack +0.067 ns; not booted on the board (`.pro` image and border still to check) |
| Board, lock 3 | border squares line up | 6 of 6 launches: offset 0 px at top and bottom, three squares measured (1440x1080 screenshots) |

## Board, lock 5 (2026-12-04)

Seven launches of `prof_v12fin.trd` (9 planned, stopped after the 7th): the border squares sat
the same, 2 px right of the paper squares on the 1440x1080 screenshot (the free counter gave -3 or
+2). So the lock removed the two states but 5 is one hi-res pixel off; 3 clk_bus (2 clk_bus = 1
pixel) is the next try.

## Findings

- `tb_jtopl_eg_rate` fails under `tools/sim.sh sim/run_all.sh` only: its runner calls
  `prepare_upstream.py` inside the container, which has no `git`, and leaves a partial
  `build/upstream_jtopl` that has to be removed. Run on its own from the host it passes.
- `tb_mcu_input` fails (`frame 38 is 051400 expected fa0058`), also on a rerun from the
  host. Its testbench, runner and `rtl/host` sources are the ones of `origin/main`; not
  investigated here.
- The paths into the pixel counter, the one through `VID_PHASE` included, are not near the
  limit (+15.5 ns on the seed 12 netlist).
- `vframe_gen`'s `c` -> `vs` path depends heavily on placement: +0.224 ns or better on its
  clock with seed 11, -1.318 ns (9.8 ns of data delay in 8.9 ns) with seed 12. It is not
  changed here. A seed change that fails on it again is a reason to shorten it.
