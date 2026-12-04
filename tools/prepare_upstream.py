#!/usr/bin/env python3
"""prepare_upstream.py — make the Karabas Go upstream compile with Quartus 17.

Reads the read-only submodule `upstream/karabas-go-core-profi` (+ its `modules/`
submodule) and writes a generated tree (default `build/upstream/`):

  * a directory-preserving mirror: upstream `src/rtl/**` -> `<out>/src/rtl/**`,
    `modules/rtl/**` -> `<out>/modules/rtl/**` (nothing under upstream/ is edited);
  * the compize_proto rewrite: Quartus 17 cannot analyse a VHDL instantiation of
    `entity work.<verilog module>` across the VHDL/Verilog boundary the Vivado flow
    tolerates, so every such instantiation of a Verilog module becomes a component
    instantiation, with a generated `component` declaration (scalar Verilog
    parameters become generics with literals as defaults, vector parameters are
    omitted; every `in` port gets a VHDL default). Files that already declare the
    component (e.g. `opl2_top` in `profi.vhd`) keep theirs;
  * the three init-file rewrites (icons.bit, the VG93 microcode hex, the SAA1099
    compressor LUT) so the paths resolve from the profile's Quartus project dir;
  * the profi.vhd rewrites (core profile only, PROFI_REWRITES): Task 1's
    clock-port plumbing (CLK_VID buffer port, bus_phase/reset_mem signals,
    the U1 clock mappings) and Task 4's no-wait wiring (MEM_READY out to the
    top, cpu_ts/cpu_mc signals, the T80s TS_O/MC_O and the U3 BUS_PHASE/
    RESET_MEM/CPU_TS/CPU_MC/CPU_RESET_N/MEM_READY mappings). Stage 1's
    mem_wait rewrites are gone: cpu_wait and cpu_wait_n are upstream's
    again, no wait reaches the CPU;
  * the DS80 line alignment (core profile only: VIDEO_REWRITES,
    PROFI_VIDEO_REWRITES and three of PROFI_REWRITES): the Profi pixel counter
    wraps only where clock.vhd's VID_PHASE allows, so the picture keeps one
    position against the CPU clock enables;
  * OUT (C),0 outside the Profi mode (core profile only, the last PROFI_REWRITES entry):
    the G_T80s instance's OUT0 is DS80, so ED 71 writes 0 as on the NMOS Z80 of a
    Pentagon and 255 only in the Profi mode;
  * the T80s.vhd rewrites (core profile only, T80S_REWRITES): the exception
    to "never patch T80" — spec §5.2 requires the no-wait controller to see
    the T-state and M-cycle numbers, so T80s grows TS_O/MC_O output ports
    wired to its internal TState/MCycle registers (behaviour-neutral
    visibility);
  * `upstream.qip`: the file list of `src/karabas_go.prj` in prj order, as
    `set_global_assignment` lines whose paths are relative to the profile's Quartus
    project dir; `uart.v` goes to library `zxuno` (its Verilog `uart_tx`/`uart_rx`
    clash with the VHDL units of the same name in `work`), everything else to `work`;
  * `STAMP`: the two upstream commit hashes.

Profiles:
  core (default) — for the Karabas_Profi project at the repo root; the MiSTer top
      replaces the upstream clock, memory and sdram units (excluded here), and the
      HDMI/PCM5102/karabas_go_top units. Prefix: `build/upstream`.
  elab — for the `tools/elab_upstream.sh` gate in `build/elab/`: only the upstream
      clock and the top-level/HDMI units are replaced (by the gate's clock stub);
      memory/sdram stay. Prefix: `upstream`.

Rules are those of docs/superpowers/plans/stage1-assets/compize_proto.py, the
spike that made `quartus_map --analysis_and_elaboration` of `profi` pass in
raetro/quartus:17.0. A Verilog port the parser cannot read is an error naming the
module and the port text — never a silent skip.
"""
import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "upstream" / "karabas-go-core-profi"
PRJ = "src/karabas_go.prj"

PROFILES = {
    # canonical out (relative to repo root) and the path prefix of the generated
    # qip/init strings, relative to that profile's Quartus project directory.
    "core": {"out": "build/upstream", "prefix": "build/upstream"},
    "elab": {"out": "build/elab/upstream", "prefix": "upstream"},
}

# Excluded from every profile (MiSTer/the gate replaces these units):
EXCLUDED = {
    "src/rtl/clock/clock.vhd",
    "modules/rtl/clk/kg_pll.v",
    "src/rtl/karabas_go_top.vhd",
    "src/rtl/hdmi/hdmi_frame.v",
    "modules/rtl/audio/kg_pcm5102.v",
}
# Excluded only by the core profile (rtl/replaced/ provides them):
CORE_EXTRA = {"src/rtl/memory/memory.vhd", "src/rtl/memory/sdram.vhd"}

# uart.v's Verilog uart_tx/uart_rx clash with the VHDL units in work: library zxuno.
ZXUNO_FILES = {"src/rtl/uart/uart.v"}

INIT_REWRITES = [  # (out-relative file, exact old string, new init path suffix)
    ("src/rtl/osd/icons.vhd", '"rtl/osd/icons.bit"', "src/rtl/osd/icons.bit"),
    ("src/rtl/vg93/vg93_urom.v", '`define VG93_ROM_FILE "vg93-microcode-rom.hex"',
     "src/rtl/vg93/vg93-microcode-rom.hex"),
    ("src/rtl/sound/saa1099.v", '"saa1099_compressor_lut.hex"',
     "src/rtl/sound/saa1099_compressor_lut.hex"),
]
# The upstream selector process (verbatim, so a profi.vhd that changed here
# fails the anchor): generated with _DI_SELECTOR_OLD.replace below.
_DI_SELECTOR_OLD = (
    'process (selector, cpu_a_bus, gx0, serial_ms_do_bus, ram_do_bus, mc146818_do_bus, kb_do_bus, zc_do_bus, ts_do_bus, port_7ffd_reg, port_dffd_reg,' + "\n"
    '\t\t\tvid_attr, port_eff7_reg, joy_bus, ms_z, ms_b, ms_x, ms_y, port_xxC7_reg, port_008b_reg,' + "\n"
    '\t\t\tport_018b_reg, port_028b_reg, gs_do_bus, ide_do_bus, fdd_do_bus, TAPE_IN, ' + "\n"
    '\t\t\tzifi_do_bus, zxuno_uart_do_bus, zxuno_addr_to_cpu, opl3_port_cs, opl3_do_bus)' + "\n"
    'begin' + "\n"
    '\tcase selector is' + "\n"
    '\t\twhen x"00" => cpu_di_bus <= ram_do_bus;' + "\n"
    '\t\twhen x"01" => cpu_di_bus <= mc146818_do_bus;' + "\n"
    '\t\twhen x"02" => cpu_di_bus <= GX0 & not(TAPE_IN) & kb_do_bus;' + "\n"
    '\t\twhen x"03" => cpu_di_bus <= zc_do_bus;' + "\n"
    '\t\twhen x"04" => cpu_di_bus <= "11111100";\t' + "\n"
    '\t\twhen x"05" => cpu_di_bus <= joy_bus;' + "\n"
    '\t\twhen x"06" => cpu_di_bus <= ts_do_bus;' + "\n"
    '\t\twhen x"08" => cpu_di_bus <= port_dffd_reg;' + "\n"
    '\t\twhen x"09" => cpu_di_bus <= port_7ffd_reg;' + "\n"
    '\t\twhen x"0A" => cpu_di_bus <= ms_z(3 downto 0) & \'1\' & not(ms_b(2)) & not(ms_b(0)) & not(ms_b(1)); -- D0=right, D1 = left, D2 = middle, D3 = fourth, D4..D7 - wheel' + "\n"
    '\t\twhen x"0B" => cpu_di_bus <= ms_x;' + "\n"
    '\t\twhen x"0C" => cpu_di_bus <= ms_y;' + "\n"
    '\t\twhen x"0D" => cpu_di_bus <= x"FF"; -- zxuno uart 2 stub' + "\n"
    '\t\twhen x"0E" => cpu_di_bus <= serial_ms_do_bus;' + "\n"
    '\t\twhen x"0F" => cpu_di_bus <= zxuno_addr_to_cpu;' + "\n"
    '\t\twhen x"10" => cpu_di_bus <= zxuno_uart_do_bus;' + "\n"
    '\t\twhen x"11" => cpu_di_bus <= "0000" & port_xxC7_reg(3) & port_xxC7_reg(2) & \'1\' & \'0\';' + "\n"
    '\t\twhen x"12" => cpu_di_bus <= x"FF"; -- flash do bus stub' + "\n"
    '\t\twhen x"13" => cpu_di_bus <= port_008b_reg;' + "\n"
    '\t\twhen x"14" => cpu_di_bus <= port_018b_reg;' + "\n"
    '\t\twhen x"15" => cpu_di_bus <= port_028b_reg;' + "\n"
    '\t\twhen x"16" => cpu_di_bus <= zifi_do_bus;' + "\n"
    '\t\twhen x"17" => cpu_di_bus <= vid_attr;' + "\n"
    '\t\twhen x"18" => cpu_di_bus <= fdd_do_bus;' + "\n"
    '\t\twhen x"19" => cpu_di_bus <= ide_do_bus;' + "\n"
    '\t\twhen x"1A" => cpu_di_bus <= gs_do_bus;' + "\n"
    '\t\twhen x"1B" => cpu_di_bus <= opl3_do_bus;' + "\n"
    '\t\twhen x"1C" => cpu_di_bus <= nx_do;' + "\n"
    "\t\twhen others => cpu_di_bus <= (others => '1');" + "\n"
    '\tend case;' + "\n"
    'end process;' + "\n"
)


# profi.vhd rewrites (core profile only). Stage 1's SDRAM-wait rewrites
# (mem_wait declared, mapped, fed to WAIT_CPU and cpu_wait_n) are gone with
# the no-wait controller: cpu_wait and cpu_wait_n are upstream's again.
# Stage 2 Task 4 adds the no-wait wiring: MEM_READY out to the top (from the
# replaced memory.vhd), cpu_ts/cpu_mc signals mapped on the T80s instance
# (its TS_O/MC_O ports, see T80S_REWRITES) and the U3 memory mappings of
# BUS_PHASE/RESET_MEM (Task 1's clock signals), CPU_TS/CPU_MC/CPU_RESET_N/
# MEM_READY. The elab profile keeps upstream's memory.vhd and T80s, so its
# profi.vhd stays untouched.
# Task 4 (stage 4b): the block the rewrites below remove, copied from
# upstream profi.vhd verbatim (tabs included) so prepare_upstream's
# byte-exact matching finds it.
_SDC_SIGNALS_OLD = (
    "-- SDC sector interface\n"
    "signal sdc_img_mounted    : std_logic_vector(7 downto 0);\n"
    "signal sdc_img_size       : std_logic_vector(63 downto 0);\n"
    "signal sdc_rd             : std_logic_vector(7 downto 0);\n"
    "signal sdc_wr             : std_logic_vector(7 downto 0);\n"
    "signal sdc_sector         : std_logic_vector(31 downto 0);\n"
    "signal sdc_busy           : std_logic;\n"
    "signal sdc_done           : std_logic;\n"
    "signal sdc_error          : std_logic;\n"
    "signal sdc_slot           : std_logic_vector(2 downto 0);\n"
    "signal sdc_byte_in_strobe : std_logic;\n"
    "signal sdc_byte_addr      : std_logic_vector(8 downto 0);\n"
    "signal sdc_byte_in_data   : std_logic_vector(7 downto 0);\n"
    "signal sdc_byte_out_data  : std_logic_vector(7 downto 0);\n"
    "signal sdc_active         : std_logic;\n"
)

_IMG_SDC_OLD = (
    "-- File mounter sector interface (karabas-go-modules img_sdc)\n"
    "u_img_sdc: entity work.img_sdc\n"
    "generic map(\n"
    "\tOUT_LATENCY => 3,\n"
    "\tTIMEOUT     => 5600000,\n"
    "\tRETRIES     => 3\n"
    ")\n"
    "port map (\n"
    "\tclk                => clk_bus,\n"
    "\treset              => areset,\n"
    "\n"
    "\timg_mounted        => mcu_img_mounted,\n"
    "\timg_size           => mcu_img_size,\n"
    "\timg_data_wr        => mcu_img_data_wr,\n"
    "\timg_data_addr      => mcu_img_data_addr,\n"
    "\timg_data           => mcu_img_data,\n"
    "\timg_result_wr      => mcu_img_result_wr,\n"
    "\timg_result         => mcu_img_result,\n"
    "\timg_sum            => mcu_img_sum,\n"
    "\timg_q_wr           => mcu_img_q_wr,\n"
    "\timg_q_di           => mcu_img_q_di,\n"
    "\timg_q_ack          => mcu_img_q_ack,\n"
    "\n"
    "\tsdc_img_mounted    => sdc_img_mounted,\n"
    "\tsdc_img_size       => sdc_img_size,\n"
    "\tsdc_rd             => sdc_rd,\n"
    "\tsdc_wr             => sdc_wr,\n"
    "\tsdc_sector         => sdc_sector,\n"
    "\tsdc_busy           => sdc_busy,\n"
    "\tsdc_done           => sdc_done,\n"
    "\tsdc_error          => sdc_error,\n"
    "\tsdc_slot           => sdc_slot,\n"
    "\tsdc_byte_in_strobe => sdc_byte_in_strobe,\n"
    "\tsdc_byte_addr      => sdc_byte_addr,\n"
    "\tsdc_byte_in_data   => sdc_byte_in_data,\n"
    "\tsdc_byte_out_data  => sdc_byte_out_data,\n"
    "\n"
    "\tactive             => sdc_active\n"
    ");\n"
)

PROFI_REWRITES = [  # (out-relative file, exact old string, exact new string)
    # Task 1 (stage 2): clock.vhd grows CLK_VID (fixed 112.5 MHz), BUS_PHASE
    # and RESET_MEM; profi carries the video clock as a buffer port and the
    # other two as signals (Task 4 maps them on to U3 = memory).
    # (the dead clk_vid signal upstream would clash with the new port name)
    ("src/rtl/profi.vhd",
     "signal clk_vid \t\t\t: std_logic;",
     "-- signal clk_vid \t\t: std_logic; -- MiSTer Stage 2: profi gained the CLK_VID port"),
    ("src/rtl/profi.vhd",
     "\tCLK_SDR : buffer std_logic;",
     "\tCLK_SDR : buffer std_logic;\n\tCLK_VID : buffer std_logic;"),
    ("src/rtl/profi.vhd",
     "signal cpu_wait_n \t\t: std_logic := '1';",
     "signal cpu_wait_n \t\t: std_logic := '1';\n"
     "signal bus_phase : std_logic_vector(1 downto 0);\n"
     "signal reset_mem : std_logic;"),
    ("src/rtl/profi.vhd",
     "\tCLK_SDR  \t\t=> clk_sdr, -- 84",
     "\tCLK_SDR  \t\t=> clk_sdr, -- 84\n"
     "\tCLK_VID  \t\t=> CLK_VID,\n"
     "\tBUS_PHASE \t\t=> bus_phase,\n"
     "\tRESET_MEM \t\t=> reset_mem,"),
    # Task 4 (stage 2): the no-wait controller's wiring. MEM_READY out, the
    # binary T-state/M-cycle numbers of the T80s (Task 3's controller needs
    # them; the G_T80pa generate is left alone — the core selects USE_T80s=1),
    # and U3's new ports.
    ("src/rtl/profi.vhd",
     "\tCLK_12: buffer std_logic;",
     "\tCLK_12: buffer std_logic;\n\tMEM_READY : out std_logic;"),
    ("src/rtl/profi.vhd",
     "signal cpu_wait \t\t\t: std_logic;",
     "signal cpu_wait \t\t\t: std_logic;\n"
     "signal cpu_ts : std_logic_vector(2 downto 0);\n"
     "signal cpu_mc : std_logic_vector(2 downto 0);\n"
     "signal mem_wait : std_logic;"),
    # the one-T-state memory read wait at turbo 11 (memory.vhd MEM_WAIT): into
    # the CPU's WAIT_n through upstream's own wait condition
    ("src/rtl/profi.vhd",
     "cpu_wait_n <= '0' when zc_busy = '1' or",
     "cpu_wait_n <= '0' when mem_wait = '1' or zc_busy = '1' or"),
    # (the DO line below occurs in both CPU generates; the two-line context
    # with `-- memory manager` selects the G_T80s one)
    ("src/rtl/profi.vhd",
     "\tDO\t\t\t\t\t=> cpu_do_bus\n);\nend generate;\n\n\n-- memory manager",
     "\tDO\t\t\t\t\t=> cpu_do_bus,\n\tTS_O\t\t\t\t=> cpu_ts,\n"
     "\tMC_O\t\t\t\t=> cpu_mc\n);\nend generate;\n\n\n-- memory manager"),
    ("src/rtl/profi.vhd",
     "\tGS_WAIT_N \t\t=> gs_wait_n,",
     "\tGS_WAIT_N \t\t=> gs_wait_n,\n"
     "\tBUS_PHASE \t\t=> bus_phase,\n"
     "\tRESET_MEM \t\t=> reset_mem,\n"
     "\tCPU_TS \t\t\t=> cpu_ts,\n"
     "\tCPU_MC \t\t\t=> cpu_mc,\n"
     "\tCPU_RESET_N \t\t=> cpu_reset_n,\n"
     "\tMEM_WAIT \t\t=> mem_wait,\n"
     "\tMEM_READY \t\t=> MEM_READY,"),
    # Task 4 fix (build 20: the capture -> DI path lost clk_bus28 setup by
    # -1.087 through the selector tree). The process drives a renamed
    # cpu_di_mux; cpu_di_bus keeps the upstream value, because selector =
    # x"00" exactly when ram_oe_n = '0' (first, highest-priority branch of
    # selector <=). For the same reason the x"00" branch of the renamed
    # case must not read ram_do_bus (build 21: with the tree still on that
    # path, synthesis built capture -> tree -> bypass mux -> DI and closed
    # -1.907): it drives '1' instead and ram_do_bus leaves the sensitivity
    # list, so the only ram_do_bus consumer left is the final mux and
    # memory data reaches the T80 through one LUT - the one-clk_mem path
    # from the SDRAM capture register to the DI latch at turbo 8x. The
    # x"00" value of cpu_di_mux is never used (the final mux takes
    # ram_do_bus whenever selector could be x"00").
    ("src/rtl/profi.vhd",
     "signal cpu_di_bus\t\t\t: std_logic_vector(7 downto 0);",
     "signal cpu_di_bus\t\t\t: std_logic_vector(7 downto 0);\n"
     "signal cpu_di_mux\t\t\t: std_logic_vector(7 downto 0);"),
    ("src/rtl/profi.vhd", _DI_SELECTOR_OLD,
     _DI_SELECTOR_OLD.replace("cpu_di_bus", "cpu_di_mux")
     .replace("serial_ms_do_bus, ram_do_bus,", "serial_ms_do_bus,")
     .replace('when x"00" => cpu_di_mux <= ram_do_bus;',
              "when x\"00\" => cpu_di_mux <= (others => '1');")),
    ("src/rtl/profi.vhd",
     "\tend case;\nend process;\n\nselector <= ",
     "\tend case;\nend process;\n\n"
     "-- MiSTer Stage 2: memory reads bypass the selector tree (one LUT\n"
     "-- between the SDRAM capture and the T80 DI latch, the path with a\n"
     "-- one clk_mem budget at turbo 8x); x\"00\" == ram_oe_n = '0', and\n"
     "-- that branch of the case above drives '1' so the memory data\n"
     "-- cannot enter the tree.\n"
     "cpu_di_bus <= ram_do_bus when ram_oe_n = '0' else cpu_di_mux;\n\n"
     "selector <= "),
    # Task 6 (stage 2): register 15 is the MiSTer Mode item (Pentagon /
    # 48k). Upstream's Karabas Go layout has no OSD item for it and hard-wires
    # kb_screen_mode to "00" (pentagon_video: "00" is Pentagon, "01" the
    # classic 312-line frame with contention), so the core profile feeds
    # kb_screen_mode from register 15. Since upstream 2026-11-20 softsw_regs has
    # 21 registers and kg_soft_switches N = 21 (the tape monitor is register
    # 20; 15..19 are separators / menu entries of core.json, never read), so the
    # size patches of the earlier versions are gone. The Mini layout keeps its
    # register 6.
    ("src/rtl/profi.vhd",
     "\tkb_screen_mode <= \"00\";",
     "\tkb_screen_mode <= softsw_regs(15*8+1 downto 15*8);"),
    # Task 3 (stage 3): the GS memory is rtl/mem/gs_mem.sv at the MiSTer top
    # (64 KB BRAM + the rest of the 2 MB in the DDR3 behind DDRAM_*), not a
    # second SDRAM controller inside profi. profi therefore exposes the GS bus
    # (memory.vhd's GSM_* mirrors of GS_* and the wait/read data back), the
    # loader's GS bytes (GSL_*: memory.vhd's loader_b registers, to gs_mem's
    # toggle handshake) and clk_gs for gs_mem and the DDRAM_CLK.
    ("src/rtl/profi.vhd",
     "\tMEM_READY : out std_logic;",
     "\tMEM_READY : out std_logic;\n"
     "\tCLK_GS_O : out std_logic;\n"
     "\tGSM_A : out std_logic_vector(20 downto 0);\n"
     "\tGSM_DI : out std_logic_vector(7 downto 0);\n"
     "\tGSM_RD : out std_logic;\n"
     "\tGSM_WR : out std_logic;\n"
     "\tGSM_DO : in std_logic_vector(7 downto 0) := x\"FF\";\n"
     "\tGSM_WAIT_N : in std_logic := '1';\n"
     "\tGSL_A : out std_logic_vector(20 downto 0);\n"
     "\tGSL_D : out std_logic_vector(7 downto 0);\n"
     "\tGSL_TGL : out std_logic;"),
    ("src/rtl/profi.vhd",
     "\tMEM_READY \t\t=> MEM_READY,",
     "\tMEM_READY \t\t=> MEM_READY,\n"
     "\tGSM_A \t\t\t=> GSM_A,\n"
     "\tGSM_DI \t\t\t=> GSM_DI,\n"
     "\tGSM_RD \t\t\t=> GSM_RD,\n"
     "\tGSM_WR \t\t\t=> GSM_WR,\n"
     "\tGSM_DO \t\t\t=> GSM_DO,\n"
     "\tGSM_WAIT_N \t\t=> GSM_WAIT_N,\n"
     "\tGSL_A \t\t\t=> GSL_A,\n"
     "\tGSL_D \t\t\t=> GSL_D,\n"
     "\tGSL_TGL \t\t=> GSL_TGL,"),
    ("src/rtl/profi.vhd",
     "MIDI_RESET_N <= not reset;",
     "MIDI_RESET_N <= not reset;\n"
     "CLK_GS_O <= clk_gs;"),
    # Task 3 (stage 4a): the tape player's clock enable is the CPU's own
    # enable (one pulse per T-state at every turbo, clock.vhd's ENA_CPU), so
    # profi exposes it. The ZX core clocks its tape player the same way.
    ("src/rtl/profi.vhd",
     "\tGSL_TGL : out std_logic;",
     "\tGSL_TGL : out std_logic;\n\tENA_CPU_O : out std_logic;"),
    ("src/rtl/profi.vhd",
     "MIDI_RESET_N <= not reset;\nCLK_GS_O <= clk_gs;",
     "MIDI_RESET_N <= not reset;\nCLK_GS_O <= clk_gs;\n"
     "ENA_CPU_O <= ena_cpu;"),
    # Task 5 (stage 4c): the VG93 FDC's drive-swap bit (port 0x28 bit 3)
    # selects which of the two 5.25" drives answers; on MiSTer the drives
    # live at the top (rtl/disk/floppy.sv), so profi carries the signal out.
    ("src/rtl/profi.vhd",
     "\tGSL_TGL : out std_logic;\n\tENA_CPU_O : out std_logic;",
     "\tGSL_TGL : out std_logic;\n\tENA_CPU_O : out std_logic;\n"
     "\tFDC_SWAP_O : out std_logic;"),
    ("src/rtl/profi.vhd",
     "MIDI_RESET_N <= not reset;\nCLK_GS_O <= clk_gs;\n"
     "ENA_CPU_O <= ena_cpu;",
     "MIDI_RESET_N <= not reset;\nCLK_GS_O <= clk_gs;\n"
     "ENA_CPU_O <= ena_cpu;\nFDC_SWAP_O <= fdc_swap;"),
    # Task 4 (stage 4b): the file mounter's sector engine (img_sdc) leaves
    # profi. On the Karabas Go the MCU's file mounter served the SD card's
    # block requests and hdf_ata from inside the FPGA; on MiSTer hps_io is
    # the mounter, and the sector engine is the top's rtl/disk/img_src.sv
    # (slots 2/3 of hps_io = the two IDE images). profi keeps only what the
    # machine drives: it raises sdc_rd/sdc_wr/sdc_sector on SDC_* ports (the
    # Z-Controller talks to the real SD card on sd_card, not through this),
    # and the completion (busy/done/error) and the 512 strobe bytes come
    # back in. The SD card's own block interface (slot 1) is the top's
    # sys/sd_card.sv entirely.
    ("src/rtl/profi.vhd",
     "\tSD_DET_N : in  STD_LOGIC;",
     "\tSD_DET_N : in  STD_LOGIC;\n"
     "\n"
     "\t-- MiSTer stage 4b: the file mounter's sector engine (img_sdc) is on the\n"
     "\t-- MiSTer side; these are its ports (img_sdc's interface, indices 4 and 5).\n"
     "\tSDC_IMG_MOUNTED : in  STD_LOGIC_VECTOR(7 downto 0);\n"
     "\tSDC_IMG_SIZE    : in  STD_LOGIC_VECTOR(63 downto 0);\n"
     "\tSDC_RD          : out STD_LOGIC_VECTOR(7 downto 0);\n"
     "\tSDC_WR          : out STD_LOGIC_VECTOR(7 downto 0);\n"
     "\tSDC_SECTOR      : out STD_LOGIC_VECTOR(31 downto 0);\n"
     "\tSDC_BYTE_OUT_DATA : out STD_LOGIC_VECTOR(7 downto 0);\n"
     "\tSDC_BUSY        : in  STD_LOGIC;\n"
     "\tSDC_DONE        : in  STD_LOGIC;\n"
     "\tSDC_ERROR       : in  STD_LOGIC;\n"
     "\tSDC_SLOT        : in  STD_LOGIC_VECTOR(2 downto 0);\n"
     "\tSDC_BYTE_IN_STROBE : in  STD_LOGIC;\n"
     "\tSDC_BYTE_ADDR   : in  STD_LOGIC_VECTOR(8 downto 0);\n"
     "\tSDC_BYTE_IN_DATA : in  STD_LOGIC_VECTOR(7 downto 0);"),
    ("src/rtl/profi.vhd", _SDC_SIGNALS_OLD,
     "-- MiSTer stage 4b: sdc_* are profi's SDC_* ports now (img_sdc is the\n"
     "-- top's img_src).\n"),
    ("src/rtl/profi.vhd", _IMG_SDC_OLD,
     "\n-- MiSTer stage 4b: the sector engine is the top's img_src (the SDC_*\n"
     "-- ports); the MCU file mounter's img_* channel is unused on MiSTer.\n"),
    ("src/rtl/profi.vhd",
     "hdf_own <= '1' when sdc_slot(2 downto 1) = \"10\" else '0';\n"
     'sdc_rd <= "00" & hdf_rd & "0000";\n'
     'sdc_wr <= "00" & hdf_wr & "0000";\n'
     "sdc_sector <= hdf_sector;\n"
     "sdc_byte_out_data <= hdf_out_data;",
     "hdf_own <= '1' when SDC_SLOT(2 downto 1) = \"10\" else '0';\n"
     'SDC_RD <= "00" & hdf_rd & "0000";\n'
     'SDC_WR <= "00" & hdf_wr & "0000";\n'
     "SDC_SECTOR <= hdf_sector;\n"
     "SDC_BYTE_OUT_DATA <= hdf_out_data;"),
    ("src/rtl/profi.vhd",
     "hdf_sdc_busy <= sdc_busy and hdf_own;\n"
     "hdf_sdc_done <= sdc_done and hdf_own;\n"
     "hdf_sdc_byte_in_strobe <= sdc_byte_in_strobe and hdf_own;",
     "hdf_sdc_busy <= SDC_BUSY and hdf_own;\n"
     "hdf_sdc_done <= SDC_DONE and hdf_own;\n"
     "hdf_sdc_byte_in_strobe <= SDC_BYTE_IN_STROBE and hdf_own;"),
    ("src/rtl/profi.vhd",
     "\timg_mounted        => sdc_img_mounted(5 downto 4),\n"
     "\timg_size           => sdc_img_size,",
     "\timg_mounted        => SDC_IMG_MOUNTED(5 downto 4),\n"
     "\timg_size           => SDC_IMG_SIZE,"),
    ("src/rtl/profi.vhd",
     "\tsdc_error          => sdc_error,\n"
     "\tsdc_byte_in_strobe => hdf_sdc_byte_in_strobe,\n"
     "\tsdc_byte_addr      => sdc_byte_addr,\n"
     "\tsdc_byte_in_data   => sdc_byte_in_data,",
     "\tsdc_error          => SDC_ERROR,\n"
     "\tsdc_byte_in_strobe => hdf_sdc_byte_in_strobe,\n"
     "\tsdc_byte_addr      => SDC_BYTE_ADDR,\n"
     "\tsdc_byte_in_data   => SDC_BYTE_IN_DATA,"),
    # img_sdc drove kg_mcu's queue inputs IMG_Q_WR/IMG_Q_DI and its ack
    # output had no other consumer; with the engine gone they were the only
    # never-assigned signals left in profi.vhd (Quartus Warning (10541), which
    # tools/check_timing.py fails the build on: an undriven signal may let
    # the fitter prune the logic behind it). The three signals go, and the
    # port map ties the queue inputs to zero and leaves the ack open.
    ("src/rtl/profi.vhd",
     "signal mcu_img_q_wr       : std_logic;\n"
     "signal mcu_img_q_di       : std_logic_vector(23 downto 0);\n"
     "signal mcu_img_q_ack      : std_logic;\n",
     "-- MiSTer stage 4b: the mounter's queue channel (img_sdc) has no engine\n"
     "-- on the MiSTer side; kg_mcu's IMG_Q_* ports are tied below.\n"),
    ("src/rtl/profi.vhd",
     "\tIMG_Q_WR \t\t=> mcu_img_q_wr,\n"
     "\tIMG_Q_DI \t\t=> mcu_img_q_di,\n"
     "\tIMG_Q_ACK \t\t=> mcu_img_q_ack,\n",
     "\tIMG_Q_WR \t\t=> '0',\n"
     "\tIMG_Q_DI \t\t=> (others => '0'),\n"
     "\tIMG_Q_ACK \t\t=> open,\n"),
    # The SD card is hps_io's disk slot 1 (sys/sd_card.sv), not a file
    # mounter slot, so the CF LED no longer lights for it.
    ("src/rtl/profi.vhd",
     "STATUS_CF \t\t=> hdd_active or sdc_active or hdf_led,",
     "STATUS_CF \t\t=> hdd_active or hdf_led,"),
    # Stage 6 (rtl/host/fdc_trace.sv): the FDC bus cycle, out for the debug log.
    # The strobes are the hrdy_fdc's own selects; reg is A[6:5], q the chip's
    # answer. Read-only taps: nothing here changes what the machine does.
    ("src/rtl/profi.vhd",
     "\tFDC_SIDE_N : out  STD_LOGIC\n);\nend profi;",
     "\tFDC_SIDE_N : out  STD_LOGIC;\n"
     "\tDBG_FDC_WR : out std_logic;\n"
     "\tDBG_FDC_RD : out std_logic;\n"
     "\tDBG_FDC_FF : out std_logic;\n"
     "\tDBG_FDC_REG : out std_logic_vector(1 downto 0);\n"
     "\tDBG_FDC_D : out std_logic_vector(7 downto 0);\n"
     "\tDBG_FDC_Q : out std_logic_vector(7 downto 0);\n"
     "\tDBG_PC_FETCH : out std_logic;\n"
     "\tDBG_PC : out std_logic_vector(15 downto 0);\n"
     "\tDBG_PC_DI : out std_logic_vector(7 downto 0)\n);\nend profi;"),
    ("src/rtl/profi.vhd",
     "\n-- FDD controller\nG_FDD: if ENABLE_FDD=1 generate",
     "\nDBG_FDC_WR <= '1' when (cpu_iorq_n = '0' and cpu_wr_n = '0' and (fdd_cs_n = '0' or fdd_cs_pff_n = '0')) else '0';\n"
     "DBG_FDC_RD <= '1' when (cpu_iorq_n = '0' and cpu_rd_n = '0' and (fdd_cs_n = '0' or fdd_cs_pff_n = '0')) else '0';\n"
     "DBG_FDC_FF <= not fdd_cs_pff_n;\n"
     "DBG_FDC_REG <= cpu_a_bus(6 downto 5);\n"
     "DBG_FDC_D <= cpu_do_bus;\n"
     "DBG_FDC_Q <= fdd_do_bus;\n"
     "DBG_PC_FETCH <= '1' when (cpu_m1_n = '0' and cpu_mreq_n = '0') else '0';\n"
     "DBG_PC <= cpu_a_bus;\n"
     "DBG_PC_DI <= cpu_di_bus;\n"
     "\n-- FDD controller\nG_FDD: if ENABLE_FDD=1 generate"),
    # TR-DOS page for the M1 that enters it (#3Dxx in the 48 ROM). Upstream's dos_pre is
    # registered at the end of T1 and is on the SRAM address in T2; the SDRAM controller
    # (rtl/mem/sdram_nowait.vhd) latches the address and so the ROM page two clk_mem after T1
    # starts, one fetch before dos_pre arrives. The first opcode after `JP #3D30` then came
    # from the 48 ROM (00) instead of TR-DOS (C9 = the RET the AMS.fdi loader jumps through).
    # The same condition, combinationally from the T1 address and /M1, reaches the sample.
    ("src/rtl/profi.vhd",
     "dos_rom <= dos_act or (dos_pre and not cpu_mreq_n);",
     "dos_early <= '1' when (cpu_m1_n = '0' and hia = X\"3D\" and (rom14 = '1' or unlock_128 = '1') and port_dffd_reg(4) = '0') else '0';\n"
     "dos_rom <= dos_act or (dos_pre and not cpu_mreq_n) or dos_early;"),
    ("src/rtl/profi.vhd",
     "signal dos_pre\t\t\t\t: std_logic := '0';",
     "signal dos_pre\t\t\t\t: std_logic := '0';\nsignal dos_early\t\t\t: std_logic := '0';"),
    # the DS80 line alignment (see PROFI_VIDEO_REWRITES): clock.vhd's VID_PHASE
    # on to the video unit
    ("src/rtl/profi.vhd",
     "signal ds80 \t\t\t\t: std_logic := '0';",
     "signal ds80 \t\t\t\t: std_logic := '0';\n"
     "signal vid_phase : std_logic;"),
    ("src/rtl/profi.vhd",
     "\tENA_RGB \t\t\t=> ena_rgb,",
     "\tENA_RGB \t\t\t=> ena_rgb,\n"
     "\tVID_PHASE \t\t=> vid_phase,"),
    ("src/rtl/profi.vhd",
     "\tCLK \t\t\t\t=> clk_rgb,\t\t-- 7 / 12\n",
     "\tCLK \t\t\t\t=> clk_rgb,\t\t-- 7 / 12\n"
     "\tPHASE \t\t\t=> vid_phase,\n"),
    # OUT (C),0 (ED 71) writes 255 on a CMOS Z80 and 0 on an NMOS one (T80 OUT0 = 1 gives
    # 255). Upstream wires OUT0 to 1; the Pentagon and 48k modes are NMOS machines and
    # software for them (pent128.tap on the board, 2026-12-04) uses ED 71 as a black
    # border, so only the Profi mode (DS80) keeps 255. The G_T80s instance only: the
    # T80pa generate is unused, and its OUT0 line has the same text, so the TS_O
    # lines that the rewrite above gave the G_T80s instance select this one.
    ("src/rtl/profi.vhd",
     "\tOUT0\t\t\t\t=> '1',\n"
     "\tA\t\t\t\t\t=> cpu_a_bus,\n"
     "\tDI\t\t\t\t\t=> cpu_di_bus,\n"
     "\tDO\t\t\t\t\t=> cpu_do_bus,\n"
     "\tTS_O\t\t\t\t=> cpu_ts,\n",
     "\tOUT0\t\t\t\t=> ds80,\n"
     "\tA\t\t\t\t\t=> cpu_a_bus,\n"
     "\tDI\t\t\t\t\t=> cpu_di_bus,\n"
     "\tDO\t\t\t\t\t=> cpu_do_bus,\n"
     "\tTS_O\t\t\t\t=> cpu_ts,\n"),
]

# T80s.vhd rewrites (core profile only). The exception to "never patch T80":
# spec §5.2 requires the no-wait controller to see the T-state and M-cycle
# numbers, so T80s grows two output ports wired to its internal TState/MCycle
# registers. Behaviour-neutral visibility: no existing signal changes.
T80S_REWRITES = [  # (out-relative file, exact old string, exact new string)
    ("src/rtl/t80se/T80s.vhd",
     "\t\tDO      : out std_logic_vector(7 downto 0)\n\t);",
     "\t\tDO      : out std_logic_vector(7 downto 0);\n"
     "\t\tTS_O    : out std_logic_vector(2 downto 0);\n"
     "\t\tMC_O    : out std_logic_vector(2 downto 0)\n\t);"),
    ("src/rtl/t80se/T80s.vhd",
     "\tsignal TState\t\t: std_logic_vector(2 downto 0);\n\nbegin\n",
     "\tsignal TState\t\t: std_logic_vector(2 downto 0);\n\nbegin\n\n"
     "\tTS_O <= TState;\n\tMC_O <= MCycle;\n"),
]

# serial_mouse.vhd rewrite (core profile only). Upstream's chip select is
# `not A(6) or p4 or ds80`, which keeps the 8251-style serial mouse (ports #D3
# data, #F3 status/control, the CP/M mouse driver's) deselected whenever
# ds80 = 1, while its output enable (`OE_N <= '0' when ds80 = '1' and ...`),
# the CPU bus mux in profi.vhd (`serial_ms_oe_n = '0' and ds80 = '1'`) and
# hw_int.vhd all require ds80 = 1: no value of ds80 lets the CPU read the
# chip, so a CP/M mouse driver never sees a byte. The stated aim of the ds80
# terms is to keep the chip off the bus while General Sound is mapped
# (ds80 = 0), so the select is the one place that has the wrong sense.
# Board 2026-11-18; upstream master carries the same lines.
# sim/tb_serial_mouse.vhd runs the rewritten file.
SERIAL_MOUSE_REWRITES = [  # (out-relative file, exact old string, exact new string)
    ("src/rtl/mouse/serial_mouse.vhd",
     "vv51_cs      <= not A(6) or p4 or ds80;",
     "vv51_cs      <= not A(6) or p4 or (not ds80);"),
]


# jtopl rewrites (core profile only): jotego/jtopl ff18c47 (2026-11-15, "Correct envelope rates and
# key scaling") for the three envelope files, plus the decay increment of jtopl's earlier "OPL ref
# increments by 1" change that the vendored copy still lacks (its fast-rate table and default step
# only match the fixed key-scale shift together). sim/run_tb_jtopl_eg_rate.sh runs jtopl's own
# eg_rate test (sim/tb_jtopl_eg_rate.v) on the rewritten files.
JTOPL_REWRITES = [  # (out-relative file, exact old string, exact new string)
    ("src/rtl/sound/jtopl/jtopl_eg_ctrl.v",
     "base_rate   = {rrate,1'b1};",
     "base_rate   = {rrate,1'b0};"),
    ("src/rtl/sound/jtopl/jtopl_eg_pure.v",
     "        4'b1100: dr_sum = 4'h2; // 12\n"
     "        4'b1101: dr_sum = 4'h4; // 13\n"
     "        4'b1110: dr_sum = 4'h8; // 14\n"
     "        4'b1111: dr_sum = 4'hf;// 15\n"
     "        default: dr_sum = { 2'b0, step, 1'b0 };",
     "        4'b1100: dr_sum = step ? 4'd2 : 4'd1;\n"
     "        4'b1101: dr_sum = step ? 4'd4 : 4'd2;\n"
     "        4'b1110: dr_sum = step ? 4'd8 : 4'd4;\n"
     "        4'b1111: dr_sum = 4'd8;\n"
     "        default: dr_sum = { 3'b0, step };"),
    ("src/rtl/sound/jtopl/jtopl_eg_step.v",
     "assign shby = ksr ? 2'd1 : 2'd3;",
     "assign shby = ksr ? 2'd0 : 2'd2;"),
    # a YM3812 status read has bits 4:0 clear (#C0 after a timer 1 overflow); the 5'd6 is the
    # YMF262 value. The esxdos VGM player detects the chip by comparing against #C0.
    ("src/rtl/sound/jtopl/jtopl.v",
     "assign          dout    = { ~irq_n, flag_A, flag_B, 5'd6 };",
     "assign          dout    = { ~irq_n, flag_A, flag_B, (OPL_TYPE==2) ? 5'd0 : 5'd6 };"),
]


# divmmc_map.vhd rewrite (core profile only). AUTOMAP reaches the memory unit in the first
# clock of /MREQ, after the SDRAM controller has latched the page (2 clk_mem after T1 starts):
# the fetch that maps (#3Dxx, immediate) read the main ROM and every delayed map (#0000, #0008,
# #0038, #0066, #04C6, #0562) took effect one fetch late. Before /MREQ the value the fetch
# will get is already a function of the T1 address and the map condition of the fetches
# before it, so the output follows that while /M1 is low and the fetch has not started.
# sim/tb_rom_entry.vhd runs the rewritten file.
DIVMMC_MAP_REWRITES = [  # (out-relative file, exact old string, exact new string)
    ("src/rtl/bus/divmmc_map.vhd",
     "AUTOMAP <= '0' when blk_r = '1' else automap_next_r when fetch_start = '1' else automap_r;",
     "AUTOMAP <= '0' when blk_r = '1' else automap_next_r when fetch_start = '1' else\n"
     "\t(mapcond_r or map3DXX) when (M1_N = '0' and fetch = '0' and fetch_r = '0') else automap_r;"),
]


# profi_video.vhd rewrites (core profile only). In DS80 a CPU T state at 3 MHz is 4 pixels
# and nothing aligned the pixel counter to the CPU enables, so a border effect sat one pixel
# left or right of the paper depending on the machine's history (board 2026-12-03). The line
# now wraps only where clock.vhd's VID_PHASE allows it: after a mode switch the counter waits
# at 767 for up to 3 pixels, once, and 768 = 0 mod 4 keeps it there. sim/tb_video_phase.vhd.
PROFI_VIDEO_REWRITES = [  # (out-relative file, exact old string, exact new string)
    ("src/rtl/video/profi_video.vhd",
     "\t\tCLK\t\t: in std_logic; -- 12\n",
     "\t\tCLK\t\t: in std_logic; -- 12\n"
     "\t\tPHASE\t: in std_logic := '1'; -- the line may wrap (DS80)\n"),
    ("src/rtl/video/profi_video.vhd",
     "\t\tif (h_cnt = pcpm_h_end) then\n"
     "\t\t\th_cnt <= (others => '0');\n"
     "\t\telse\n",
     "\t\tif (h_cnt = pcpm_h_end) then\n"
     "\t\t\tif ds80 = '0' or PHASE = '1' then\n"
     "\t\t\t\th_cnt <= (others => '0');\n"
     "\t\t\tend if;\n"
     "\t\telse\n"),
]


# video.vhd rewrites (core profile only): VID_PHASE through to profi_video.
VIDEO_REWRITES = [  # (out-relative file, exact old string, exact new string)
    ("src/rtl/video/video.vhd",
     "\t\tCLK \t\t: in std_logic; -- 7 / 12 MHz\n",
     "\t\tCLK \t\t: in std_logic; -- 7 / 12 MHz\n"
     "\t\tPHASE\t\t: in std_logic := '1'; -- the DS80 line may wrap\n"),
    ("src/rtl/video/video.vhd",
     "\t\tCLK => CLK, -- 12\n",
     "\t\tCLK => CLK, -- 12\n"
     "\t\tPHASE => PHASE,\n"),
]


def apply_rewrites(text, rewrites):
    """(file, old, new) rewrites over the text; every old string must occur
    exactly once; anything else is an error naming the file and the string."""
    for rel, old, new in rewrites:
        n = text.count(old)
        if n != 1:
            raise SystemExit(f"{rel}: expected exactly one {old!r}, found {n}")
        text = text.replace(old, new)
    return text


# The link-v2 generate blocks of upstream (2026-11-14, `LINK : integer := 1`): they
# are only elaborated for LINK = 2 (kg_mcu2, the bitmap OSD, the icons), which the
# core never selects, but VHDL analyses them anyway and they name signals the core
# profile removes (sdc_* are ports now, no img_sdc). Cut whole, from the line that
# opens the generate to the line that closes it; both markers must be unique.
PROFI_CUTS = [  # (first line contains, last line contains)
    ("G_OVERLAY2: if LINK = 2 generate", "end generate G_OVERLAY2;"),
    ("G_MCU2: if LINK = 2 generate", "end generate G_MCU2;"),
]


def cut_blocks(text, cuts, label):
    for first, last in cuts:
        if text.count(first) != 1 or text.count(last) != 1:
            sys.exit(f"{label}: cut markers {first!r} / {last!r} must each occur "
                     f"exactly once (found {text.count(first)} / {text.count(last)})")
        i = text.index(first)
        i = text.rfind("\n", 0, i) + 1          # from the start of the opening line
        j = text.index(last) + len(last)
        j = text.index("\n", j) + 1 if "\n" in text[j:] else len(text)
        if j <= i:
            sys.exit(f"{label}: cut markers {first!r} / {last!r} are out of order")
        text = text[:i] + text[j:]
    return text


def apply_profi_rewrites(text):
    """PROFI_REWRITES over the text of src/rtl/profi.vhd, then PROFI_CUTS."""
    return cut_blocks(apply_rewrites(text, PROFI_REWRITES), PROFI_CUTS,
                      "src/rtl/profi.vhd")


def apply_t80s_rewrites(text):
    """T80S_REWRITES over the text of src/rtl/t80se/T80s.vhd."""
    return apply_rewrites(text, T80S_REWRITES)


def apply_jtopl_rewrites(text, rel):
    """JTOPL_REWRITES of one file (rel is the out-relative path)."""
    return apply_rewrites(text, [r for r in JTOPL_REWRITES if r[0] == rel])


def apply_divmmc_map_rewrites(text):
    """DIVMMC_MAP_REWRITES over the text of src/rtl/bus/divmmc_map.vhd."""
    return apply_rewrites(text, DIVMMC_MAP_REWRITES)


def apply_video_rewrites(text):
    """VIDEO_REWRITES over the text of src/rtl/video/video.vhd."""
    return apply_rewrites(text, VIDEO_REWRITES)


def apply_profi_video_rewrites(text):
    """PROFI_VIDEO_REWRITES over the text of src/rtl/video/profi_video.vhd."""
    return apply_rewrites(text, PROFI_VIDEO_REWRITES)


def apply_serial_mouse_rewrites(text):
    """SERIAL_MOUSE_REWRITES over the text of src/rtl/mouse/serial_mouse.vhd."""
    return apply_rewrites(text, SERIAL_MOUSE_REWRITES)


class PortParseError(ValueError):
    """A module-header fragment (port or parameter) the parser cannot read."""


def strip_comments(s):
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    return re.sub(r"//[^\n]*", "", s)


def default_clause(value, is_vector):
    """VHDL default for a Verilog input default literal (compize_proto rules)."""
    value = value.strip()
    mm = re.fullmatch(r"(\d*)'([bdh])([0-9a-fA-F_]+)", value)
    num = None
    if mm:
        num = int(mm.group(3).replace("_", ""), {"b": 2, "d": 10, "h": 16}[mm.group(2)])
    zero = value == "0" or num == 0 or re.fullmatch(r"\{\w+\{1'b0\}\}", value)
    ones = bool(mm and ((mm.group(2) == "b" and set(mm.group(3)) == {"1"})
                        or (mm.group(2) == "h" and set(mm.group(3).lower()) == {"f"}))) \
        or re.fullmatch(r"\{\w+\{1'b1\}\}", value)
    if zero:
        return " := (others => '0')" if is_vector else " := '0'"
    if ones:
        return " := (others => '1')" if is_vector else " := '1'"
    raise ValueError(f"cannot map default {value!r}")


PORT_RE = re.compile(
    r"\s*(input|output|inout)\s+(wire|reg)?\s*(signed)?\s*(\[[^\]]*\])?\s*(\w+)\s*(=\s*(.*))?$",
    re.S)
# `parameter integer NAME = ...` (kg_tape_monitor, 2026-11) is the same as `parameter NAME = ...`
PARAM_RE = re.compile(
    r"\s*parameter\s+(?:(?:integer|int)\s+)?(\[[^\]]*\]\s*)?(\w+)\s*=\s*(.*)", re.S)


def split_args(text):
    """Split on top-level commas; skip over (), [], {} and "..." runs.

    A Verilog sized-literal apostrophe (5'd16) is NOT a string delimiter; only
    double quotes are, exactly as in the compize_proto spike's comma split.
    """
    out, depth, cur, q = [], 0, "", None
    for ch in text:
        if q:
            cur += ch
            if ch == '"':
                q = None
        elif ch == '"':
            q = ch
            cur += ch
        elif ch in "([{":
            depth += 1
            cur += ch
        elif ch in ")]}":
            depth -= 1
            cur += ch
        elif ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    return out


def parse_ports(ports_text, module_name):
    """[(vhdl_dir, range|None, name, default_literal|None)]; PortParseError else."""
    ports = []
    for p in split_args(ports_text):
        m = PORT_RE.match(p.strip())
        if not m:
            raise PortParseError(
                f"cannot parse port {p.strip()!r} of module {module_name}")
        dr = {"input": "in", "output": "out", "inout": "inout"}[m.group(1)]
        rng = None
        if m.group(4):
            a, b = m.group(4).strip()[1:-1].split(":")
            rng = f"({a.strip()} downto {b.strip()})"
        ports.append((dr, rng, m.group(5), m.group(7)))
    return ports


def generic_clauses(params_text, module_name):
    """Generics from Verilog parameter declarations: integer/string, vectors skipped.

    A parameter-list fragment that is not a `parameter` declaration raises
    naming the module and the fragment, so `#(parameter A=1, B=2)` fails loudly
    instead of silently dropping the generic B.
    """
    gens = []
    for p in split_args(params_text or ""):
        frag = p.strip()
        m = PARAM_RE.match(frag)
        if not m:
            raise PortParseError(
                f"cannot parse parameter fragment {frag!r} of module {module_name}")
        if m.group(1):  # vector-typed parameter: no VHDL generic
            continue
        v = m.group(3).strip()
        name = m.group(2)
        if v.startswith('"'):
            gens.append(f"{name} : string := {v}")
        elif re.fullmatch(r"-?\d+", v):
            gens.append(f"{name} : integer := {v}")
        elif re.fullmatch(r"\d*'[bdh][0-9a-fA-F_]+", v):
            b, x = v.split("'")[1][0], v.split("'")[1][1:].replace("_", "")
            gens.append(f"{name} : integer := {int(x, {'b': 2, 'd': 10, 'h': 16}[b])}")
        else:
            gens.append(f"{name} : integer")
    return gens


def component_declaration(name, params_text, ports_text):
    """The VHDL component block for a Verilog module."""
    ports = parse_ports(ports_text, name)
    pl = []
    for dr, rng, pname, dv in ports:
        clause = (f"{pname} : {dr} std_logic_vector{rng}" if rng
                  else f"{pname} : {dr} std_logic")
        if dr == "in":
            clause += default_clause(dv, bool(rng)) if dv is not None \
                else (" := (others => '0')" if rng else " := '0'")
        pl.append(clause)
    gens = generic_clauses(params_text, name)
    g = ("  generic (\n    " + ";\n    ".join(gens) + "\n  );\n") if gens else ""
    return f"component {name}\n{g}  port (\n    " + ";\n    ".join(pl) + "\n  );\nend component;\n"


def scan_prj():
    """[('vhdl'|'verilog', out_rel)] in prj order."""
    entries = []
    for line in (UPSTREAM / PRJ).read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r'^(vhdl|verilog) work "?([^"]+)"?$', line)
        if not m:
            raise SystemExit(f"{PRJ}: unparsable line {line!r}")
        kind, p = m.group(1), m.group(2)
        if p.startswith("../modules/"):
            rel = "modules/" + p[len("../modules/"):]
        else:
            rel = "src/" + p.lstrip("./")
        entries.append((kind, rel))
    return entries


def git_head(path):
    return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"],
                          capture_output=True, text=True,
                          check=True).stdout.strip()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--profile", choices=sorted(PROFILES), default="core")
    ap.add_argument("--out", default=None,
                    help="output dir (default: the profile's canonical location)")
    args = ap.parse_args()
    prof = PROFILES[args.profile]
    prefix = prof["prefix"]
    out = Path(args.out) if args.out else (ROOT / prof["out"])

    excluded = set(EXCLUDED) | (set(CORE_EXTRA) if args.profile == "core" else set())
    entries = scan_prj()
    kept = [(k, rel) for k, rel in entries if rel not in excluded]

    # ---- mirror copy ----------------------------------------------------------
    # Never overwrite a directory that is not ours: absent, empty, or a previous
    # run's output (a STAMP file is present) are the only accepted states.
    if out.exists() and any(out.iterdir()) and not (out / "STAMP").is_file():
        raise SystemExit(
            f"{out}: refusing to replace a non-empty directory that has no STAMP "
            "file (not a prepare_upstream output); pass a fresh --out")
    if out.exists():
        shutil.rmtree(out)
    for src_rel in ("src/rtl", "modules/rtl"):
        shutil.copytree(UPSTREAM / src_rel, out / src_rel)

    # ---- init-file path rewrites (relative to the profile's project dir) ------
    for rel, old, suffix in INIT_REWRITES:
        p = out / rel
        s = p.read_text(errors="replace")
        path = f'"{prefix}/{suffix}"'
        new = f'`define VG93_ROM_FILE {path}' if old.startswith("`define") else path
        if s.count(old) != 1:
            raise SystemExit(f"{rel}: expected exactly one {old!r}, found {s.count(old)}")
        p.write_text(s.replace(old, new))

    # ---- the profi.vhd and T80s.vhd rewrites (core profile only) -------------
    if args.profile == "core":
        p = out / "src/rtl/profi.vhd"
        p.write_text(apply_profi_rewrites(p.read_text(errors="replace")))
        p = out / "src/rtl/t80se/T80s.vhd"
        p.write_text(apply_t80s_rewrites(p.read_text(errors="replace")))
        p = out / "src/rtl/video/video.vhd"
        p.write_text(apply_video_rewrites(p.read_text(errors="replace")))
        p = out / "src/rtl/video/profi_video.vhd"
        p.write_text(apply_profi_video_rewrites(p.read_text(errors="replace")))
        p = out / "src/rtl/mouse/serial_mouse.vhd"
        p.write_text(apply_serial_mouse_rewrites(p.read_text(errors="replace")))
        p = out / "src/rtl/bus/divmmc_map.vhd"
        p.write_text(apply_divmmc_map_rewrites(p.read_text(errors="replace")))
        for rel in sorted({r[0] for r in JTOPL_REWRITES}):
            p = out / rel
            p.write_text(apply_jtopl_rewrites(p.read_text(errors="replace"), rel))
    else:
        # elab profile: profi.vhd stays upstream's except that the link-v2 generates
        # go too (kg_mcu2's vector generics, e.g. CAPS, cannot be mapped through the
        # generated component; the generates are dead for LINK = 1 anyway)
        p = out / "src/rtl/profi.vhd"
        p.write_text(cut_blocks(p.read_text(errors="replace"), PROFI_CUTS,
                                "src/rtl/profi.vhd"))

    # ---- the compize_proto rewrite over the compiled (qip-kept) VHDL ----------
    vmods, vhd_ents = {}, set()
    for kind, rel in kept:
        s = strip_comments((out / rel).read_text(errors="replace"))
        if rel.endswith(".v"):
            for m in re.finditer(r'\bmodule\s+(\w+)\s*(#\s*\((.*?)\)\s*)?\((.*?)\)\s*;',
                                 s, re.S):
                vmods[m.group(1).lower()] = (m.group(1), m.group(3) or "", m.group(4))
        elif rel.endswith(".vhd"):
            for m in re.finditer(r'^\s*entity\s+(\w+)\s+is', s, re.I | re.M):
                vhd_ents.add(m.group(1).lower())
    rewritten = 0
    for kind, rel in kept:
        if not rel.endswith(".vhd"):
            continue
        p = out / rel
        s = p.read_text(errors="replace")
        used = [m.group(1) for m in re.finditer(r'entity\s+work\.(\w+)', s, re.I)
                if m.group(1).lower() in vmods and m.group(1).lower() not in vhd_ents]
        if not used:
            continue
        names = sorted(set(u.lower() for u in used))
        declared = {m.group(1).lower()
                    for m in re.finditer(r'^\s*component\s+(\w+)', s, re.I | re.M)}
        for u in names:
            s = re.sub(r'entity\s+work\.' + u + r'\b', vmods[u][0], s, flags=re.I)
        try:
            decl = "".join(component_declaration(vmods[u][0], vmods[u][1], vmods[u][2])
                           for u in names if u not in declared)
        except ValueError as e:
            raise SystemExit(f"{rel}: {e}")
        s, c = re.subn(r'(architecture\s+\w+\s+of\s+\w+\s+is\s*\n)',
                       lambda m: m.group(1) + decl, s, count=1, flags=re.I)
        assert c == 1, f"{rel}: no single 'architecture X of Y is' line"
        p.write_text(s)
        rewritten += 1

    # ---- upstream.qip ---------------------------------------------------------
    lines = ["# generated by tools/prepare_upstream.py — do not edit; the file "
             "order is src/karabas_go.prj"]
    for kind, rel in kept:
        lib = "zxuno" if rel in ZXUNO_FILES else "work"
        vkind = "VHDL_FILE" if kind == "vhdl" else "VERILOG_FILE"
        lines.append(f'set_global_assignment -library "{lib}" -name {vkind} '
                     f'{prefix}/{rel}')
    (out / "upstream.qip").write_text("\n".join(lines) + "\n")

    # ---- STAMP ------------------------------------------------------------------
    (out / "STAMP").write_text(
        f"karabas-go-core-profi {git_head(UPSTREAM)}\n"
        f"modules {git_head(UPSTREAM / 'modules')}\n")

    print(f"prepare_upstream: profile {args.profile}, out {out}, "
          f"{len(kept)} files in qip, {rewritten} VHDL files rewritten")
    return 0


if __name__ == "__main__":
    sys.exit(main())
