"""Tests for tools/prepare_upstream.py.

Run: python3 -m unittest discover -s tools/tests -v
They run the tool into temporary directories and assert on the generated tree.
The upstream submodule must be checked out (recursive) at its pinned commits.
"""
import atexit
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "prepare_upstream.py"
UPSTREAM = ROOT / "upstream" / "karabas-go-core-profi"

# The 19 Verilog modules that VHDL instantiates directly at the pinned upstream
# (kg_mcu2 in the link-v2 generate and kg_tape_monitor came with 2026-11-20).
NAMES = sorted("""
audio_mixer dot_matrix gs_top hdf_ata hrdy_fdc img_sdc kg_cursor kg_fifo kg_mcu
kg_mcu2 kg_pix_doubler kg_sdpram kg_soft_switches kg_sprom kg_tape_monitor
opl2_top saa1099 turbosound zc_spi
""".split())

# Excluded from every profile (brief Step 5 list, in output-relative form).
EXCLUDED_ALL = {
    "src/rtl/clock/clock.vhd",
    "src/rtl/memory/memory.vhd",
    "src/rtl/memory/sdram.vhd",
    "modules/rtl/clk/kg_pll.v",
    "src/rtl/karabas_go_top.vhd",
    "src/rtl/hdmi/hdmi_frame.v",
    "modules/rtl/audio/kg_pcm5102.v",
}
KEPT_BY_ELAB_ONLY = {"src/rtl/memory/memory.vhd", "src/rtl/memory/sdram.vhd"}

# Instantiated upstream but removed by the core profile's rewrites (stage 4b:
# the file mounter's sector engine is the MiSTer top's img_src now), so the
# prepared profi.vhd has no instantiation and gets no generated component.
# kg_mcu2 sits in the link-v2 generate that PROFI_CUTS removes whole.
DROPPED_BY_REWRITES = {"img_sdc", "kg_mcu2"}

# Init-path / qip path prefix per profile: relative to the profile's Quartus
# project dir (core: repo root with the tree in build/upstream; elab:
# build/elab with the tree in upstream).
PREFIX = {"core": "build/upstream", "elab": "upstream"}

QIP_LINE = re.compile(r'^set_global_assignment -library "(\w+)" -name (VHDL_FILE|VERILOG_FILE) (\S+)$')

_OUTS = {}
_TMP = tempfile.mkdtemp(prefix="karabas-prepare-tests-")


def _cleanup():
    shutil.rmtree(_TMP, ignore_errors=True)


atexit.register(_cleanup)


def prepared(profile):
    """Run the tool once per profile into a temp dir; return the out path."""
    if profile not in _OUTS:
        out = os.path.join(_TMP, profile)
        subprocess.run(
            [sys.executable, str(TOOL), "--profile", profile, "--out", out],
            check=True, cwd=ROOT, capture_output=True, text=True)
        _OUTS[profile] = Path(out)
    return _OUTS[profile]


def qip_entries(profile):
    """[(lib, kind, out_rel_path, raw_path)] of out/upstream.qip, in file order."""
    out = prepared(profile)
    entries = []
    for line in (out / "upstream.qip").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = QIP_LINE.match(line)
        assert m, f"unparsable qip line: {line!r}"
        lib, kind, path = m.groups()
        prefix = PREFIX[profile]
        assert path.startswith(prefix + "/"), f"qip path {path!r} not below {prefix}/"
        entries.append((lib, kind, path[len(prefix) + 1:], path))
    return entries


def prj_order():
    """[('vhdl'|'verilog', out_rel_path)] in karabas_go.prj order."""
    entries = []
    text = (UPSTREAM / "src" / "karabas_go.prj").read_text()
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r'^(vhdl|verilog) work "?([^"]+)"?$', line)
        assert m, f"unparsable prj line: {line!r}"
        kind, p = m.group(1), m.group(2)
        if p.startswith("../modules/"):
            rel = "modules/" + p[len("../modules/"):]
        else:
            rel = "src/" + p.lstrip("./")
        entries.append((kind, rel))
    return entries


def upstream_of(rel):
    """output-relative path -> file in the (read-only) upstream submodule."""
    return UPSTREAM / rel


def component_block(text, name):
    """The single generated `component <name> ... end component;` block in text."""
    m = re.search(rf'(?im)^[ \t]*component[ \t]+{name}[ \t]*\r?\n(.*?)^[ \t]*end[ \t]+component[ \t]*;',
                  text, re.S)
    return m.group(0) if m else None


def load_tool_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("prepare_upstream", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestPrepareUpstream(unittest.TestCase):
    # ---- component rewrite (Step 3 rules) ------------------------------------

    def test_component_rewrite(self):
        # The set of names VHDL instantiates directly, computed from the prj-kept
        # files the same way the tool does it, is exactly NAMES.
        profile = "core"
        kept = {rel for _, _, rel, _ in qip_entries(profile)}
        vmods, vhd_ents = set(), set()
        for kind, rel in prj_order():
            if rel not in kept:
                continue
            s = upstream_of(rel).read_text(errors="replace")
            s_nc = re.sub(r'/\*.*?\*/', '', s, flags=re.S)
            s_nc = re.sub(r'//[^\n]*', '', s_nc)
            if rel.endswith(".v"):
                vmods |= {m.group(1).lower() for m in re.finditer(r'\bmodule\s+(\w+)', s_nc)}
            elif rel.endswith(".vhd"):
                vhd_ents |= {m.group(1).lower()
                             for m in re.finditer(r'^\s*entity\s+(\w+)\s+is', s, re.I | re.M)}
        used = set()
        inst_in = {}  # kept vhdl rel -> names it instantiates (from the original)
        for kind, rel in prj_order():
            if rel not in kept or not rel.endswith(".vhd"):
                continue
            s = upstream_of(rel).read_text(errors="replace")
            names = {m.group(1).lower() for m in re.finditer(r'entity\s+work\.(\w+)', s, re.I)
                     if m.group(1).lower() in vmods and m.group(1).lower() not in vhd_ents}
            if names:
                inst_in[rel] = names
                used |= names
        self.assertEqual(used, set(NAMES), "instantiated-Verilog set differs from NAMES")

        out = prepared(profile)
        for rel, names in inst_in.items():
            otext = (out / rel).read_text(errors="replace")
            for name in names - DROPPED_BY_REWRITES:
                # no `entity work.<name>` survived the rewrite
                self.assertNotRegex(otext, rf'(?i)entity\s+work\.{name}\b',
                                    f"{rel} still instantiates entity work.{name}")
                # and it carries exactly one declaration (own or generated)
                n = len(re.findall(rf'(?im)^[ \t]*component[ \t]+{name}[ \t]*($|\r?\n)', otext))
                self.assertEqual(n, 1, f"{rel} has {n} component {name} declarations")
        # img_sdc: the rewrite removed the instantiation, so the prepared
        # profi.vhd keeps neither `entity work.img_sdc` nor a component
        otext = (out / "src/rtl/profi.vhd").read_text(errors="replace")
        self.assertNotRegex(otext, r'(?i)entity\s+work\.img_sdc\b')
        self.assertIsNone(component_block(otext, "img_sdc"))
        # kg_mcu2 (link v2): the generate is cut, no instantiation, no component
        self.assertNotRegex(otext, r'(?i)entity\s+work\.kg_mcu2\b')
        self.assertIsNone(component_block(otext, "kg_mcu2"))
        self.assertNotRegex(
            otext, r'(?im)^[ \t]*component[ \t]+img_sdc[ \t]*($|\r?\n)')
        # the brief's example: profi.vhd keeps its own opl2_top and gets no second
        ptext = (out / "src/rtl/profi.vhd").read_text(errors="replace")
        self.assertEqual(
            len(re.findall(r'(?im)^[ \t]*component[ \t]+opl2_top[ \t]*($|\r?\n)', ptext)), 1)

    def test_component_ports_have_defaults(self):
        profile = "core"
        out = prepared(profile)
        generated = []  # (out_vhdl_file, name) pairs where the tool generated the decl
        for kind, rel in prj_order():
            if not rel.endswith(".vhd"):
                continue
            src = upstream_of(rel).read_text(errors="replace")
            otext = (out / rel).read_text(errors="replace")
            for name in NAMES:
                was_declared = re.search(rf'(?im)^[ \t]*component[ \t]+{name}[ \t]*($|\r?\n)', src)
                block = component_block(otext, name)
                if block and not was_declared:
                    generated.append((rel, name, block))
        self.assertTrue(generated, "no generated components found in the output")
        for rel, name, block in generated:
            # The port clause runs to the `);` directly before `end component` —
            # a lazy `\);` would stop inside `(others => '0');` and only check
            # the ports before the first vector default.
            ports = re.search(r'(?is)port[ \t]*\((.*?)\n[ \t]*\);[ \t]*\r?\nend[ \t]+component',
                              block)
            self.assertIsNotNone(ports, f"component {name} in {rel} has no port clause")
            for entry in ports.group(1).split(";\n"):
                entry = entry.strip()
                if not entry or not re.match(r'\w+[ \t]*:[ \t]*in\b', entry):
                    continue
                self.assertIn(":=", entry,
                              f"in port without default: {rel} {name} :: {entry!r}")
        # If a Verilog input port has an explicit all-ones default, the generated
        # VHDL default must be (others => '1') / '1'. (The pinned upstream has no
        # such input port, so this loop is a pass-through there; the mapping rule
        # itself is unit-tested in test_default_mapping_helpers.)
        byname = {}
        for kind, rel in prj_order():
            if not rel.endswith(".v"):
                continue
            s = upstream_of(rel).read_text(errors="replace")
            s = re.sub(r'/\*.*?\*/', '', s, flags=re.S)
            s = re.sub(r'//[^\n]*', '', s)
            for mm in re.finditer(r'\bmodule\s+(\w+)\s*(#\s*\((.*?)\)\s*)?\((.*?)\)\s*;',
                                  s, re.S):
                byname[mm.group(1).lower()] = mm.group(4)
        for rel, name, block in generated:
            ports_text = byname.get(name.lower())
            if not ports_text:
                continue
            for p in re.finditer(
                    r'input\s+(?:wire|reg)?\s*(?:signed\s+)?(\[[^\]]*\])?\s*(\w+)\s*=\s*([^\s,]+)',
                    ports_text):
                vec, port, val = p.group(1), p.group(2), p.group(3)
                if not self._is_all_ones(val):
                    continue
                vhdl = re.search(rf'^[ \t]*{port}[ \t]*:[ \t]*in\b.*', block, re.M)
                self.assertIsNotNone(vhdl, f"{name}.{port}: not an in port of the generated block")
                if vec:
                    self.assertIn("(others => '1')", vhdl.group(0),
                                  f"{name}.{port} = {val} must become (others => '1')")
                else:
                    self.assertIn("'1'", vhdl.group(0),
                                  f"{name}.{port} = {val} must become '1'")
    @staticmethod
    def _is_all_ones(val):
        m = re.fullmatch(r"(\d*)'([bBhHdD])([0-9a-fA-F_]+)", val)
        if m:
            digits = m.group(3).replace("_", "").lower()
            if m.group(2) == "b":
                return set(digits) == {"1"}
            if m.group(2) == "h":
                return set(digits) == {"f"}
            return False
        return bool(re.fullmatch(r"\{\w+\{1'b1\}\}", val))

    def test_sized_literal_generics(self):
        out = prepared("core")
        ptext = (out / "src/rtl/profi.vhd").read_text(errors="replace")
        blk = component_block(ptext, "hdf_ata")
        self.assertIsNotNone(blk, "hdf_ata component was not generated into profi.vhd")
        self.assertIn("DEF_HEADS : integer := 16", blk)
        self.assertIn("DEF_SPT : integer := 63", blk)
        # vector-typed Verilog parameters are omitted
        blk = component_block(ptext, "kg_soft_switches")
        self.assertIsNotNone(blk, "kg_soft_switches component was not generated")
        self.assertNotRegex(blk, r'\bINIT\b')

    # ---- qip contents ----------------------------------------------------------

    def test_uart_library(self):
        entries = qip_entries("core")
        zxuno = [rel for lib, _, rel, _ in entries if lib == "zxuno"]
        self.assertEqual(zxuno, ["src/rtl/uart/uart.v"],
                         "uart.v must be the only -library zxuno file")
        for lib, _, rel, _ in entries:
            if rel != "src/rtl/uart/uart.v":
                self.assertEqual(lib, "work", f"{rel} is not in library work")

    def test_init_paths(self):
        out = prepared("core")
        p = "build/upstream/src/rtl/osd/icons.bit"
        self.assertIn(f'INIT_FILE => "{p}"',
                      (out / "src/rtl/osd/icons.vhd").read_text(errors="replace"))
        p = "build/upstream/src/rtl/vg93/vg93-microcode-rom.hex"
        self.assertIn(f'`define VG93_ROM_FILE "{p}"',
                      (out / "src/rtl/vg93/vg93_urom.v").read_text(errors="replace"))
        p = "build/upstream/src/rtl/sound/saa1099_compressor_lut.hex"
        self.assertIn(f'"{p}"',
                      (out / "src/rtl/sound/saa1099.v").read_text(errors="replace"))
        for f in ("src/rtl/osd/icons.bit", "src/rtl/vg93/vg93-microcode-rom.hex",
                  "src/rtl/sound/saa1099_compressor_lut.hex"):
            self.assertTrue((out / f).is_file(), f"{f} missing from the output")
        # elab profile: prefix relative to its project dir (build/elab/)
        el = prepared("elab")
        self.assertIn('INIT_FILE => "upstream/src/rtl/osd/icons.bit"',
                      (el / "src/rtl/osd/icons.vhd").read_text(errors="replace"))
        self.assertIn('`define VG93_ROM_FILE "upstream/src/rtl/vg93/vg93-microcode-rom.hex"',
                      (el / "src/rtl/vg93/vg93_urom.v").read_text(errors="replace"))

    def test_core_profile_excludes(self):
        core = {rel for _, _, rel, _ in qip_entries("core")}
        for rel in EXCLUDED_ALL:
            self.assertNotIn(rel, core, f"core qip must exclude {rel}")
        elab = {rel for _, _, rel, _ in qip_entries("elab")}
        for rel in KEPT_BY_ELAB_ONLY:
            self.assertIn(rel, elab, f"elab qip must keep {rel}")
        for rel in EXCLUDED_ALL - KEPT_BY_ELAB_ONLY:
            self.assertNotIn(rel, elab, f"elab qip must exclude {rel}")

    def test_file_order(self):
        expected = [(kind, rel) for kind, rel in prj_order()]
        kept = [e for e in expected if e[1] not in EXCLUDED_ALL]
        qip = [(kind, rel) for _, kind, rel, _ in qip_entries("core")]
        qip = [("vhdl" if k == "VHDL_FILE" else "verilog", rel) for k, rel in qip]
        self.assertEqual(qip, kept)
        elab_keep = EXCLUDED_ALL - KEPT_BY_ELAB_ONLY
        qip = [(kind, rel) for _, kind, rel, _ in qip_entries("elab")]
        qip = [("vhdl" if k == "VHDL_FILE" else "verilog", rel) for k, rel in qip]
        self.assertEqual(qip, [e for e in expected if e[1] not in elab_keep])

    def test_stamp_and_mirror(self):
        out = prepared("core")
        stamp = (out / "STAMP").read_text()
        for sub in ("", "modules"):
            h = subprocess.run(["git", "-C", str(UPSTREAM / sub if sub else UPSTREAM),
                                "rev-parse", "HEAD"],
                               capture_output=True, text=True, check=True).stdout.strip()
            self.assertIn(h, stamp, f"STAMP missing {sub or 'core-profi'} hash")
        # directory-preserving mirror
        self.assertTrue((out / "src/rtl/profi.vhd").is_file())
        self.assertTrue((out / "modules/rtl/mcu/kg_mcu.v").is_file())

    # ---- pure helpers (rules taken from the compize_proto spike) ----------------

    def test_default_mapping_helpers(self):
        m = load_tool_module()
        self.assertEqual(m.default_clause("16'd0", True), " := (others => '0')")
        self.assertEqual(m.default_clause("0", False), " := '0'")
        self.assertEqual(m.default_clause("{W{1'b0}}", True), " := (others => '0')")
        self.assertEqual(m.default_clause("1'b1", False), " := '1'")
        self.assertEqual(m.default_clause("4'b1111", True), " := (others => '1')")
        self.assertEqual(m.default_clause("8'hFF", True), " := (others => '1')")
        self.assertEqual(m.default_clause("{N{1'b1}}", True), " := (others => '1')")
        with self.assertRaises(ValueError):
            m.default_clause("4'b1010", True)

    def test_unparsable_port_is_a_named_error(self):
        m = load_tool_module()
        with self.assertRaises(m.PortParseError) as ctx:
            m.component_declaration("nosuchmodule", "", "input wire ok, this is nonsense p")
        msg = str(ctx.exception)
        self.assertIn("nosuchmodule", msg)
        self.assertIn("this is nonsense p", msg)

    def test_typed_integer_parameter_is_a_generic(self):
        # `parameter integer X = 1` (kg_tape_monitor) is a plain integer generic
        m = load_tool_module()
        block = m.component_declaration(
            "kg_tape_monitor",
            "parameter integer CLK_HZ = 28000000, parameter integer HOLD_US = 37000",
            "input wire clk")
        self.assertIn("CLK_HZ : integer := 28000000", block)
        self.assertIn("HOLD_US : integer := 37000", block)

    def test_unparsable_parameter_fragment_is_a_named_error(self):
        m = load_tool_module()
        # `#(parameter A=1, B=2)`: the comma-elided second declaration `B=2` must
        # not be silently skipped.
        with self.assertRaises(m.PortParseError) as ctx:
            m.component_declaration("nosuchmodule", "parameter A=1, B=2", "input wire ok")
        msg = str(ctx.exception)
        self.assertIn("nosuchmodule", msg)
        self.assertIn("B=2", msg)

    # ---- profi.vhd rewrites (Task 9 wait removed, Task 4 no-wait) ------------

    PROFIS = "src/rtl/profi.vhd"

    def upstream_profi(self):
        return (UPSTREAM / "src/rtl/profi.vhd").read_text(errors="replace")

    def test_profi_rewrites_on_real_text(self):
        # Every new string lands exactly once; the stage-1 mem_wait strings
        # are gone and upstream's own `cpu_wait <= '0';` stands again (with
        # its two comment lines).
        m = load_tool_module()
        out = m.apply_profi_rewrites(self.upstream_profi())
        for _rel, _old, new in m.PROFI_REWRITES:
            self.assertEqual(out.count(new), 1)
        self.assertEqual(out.count("cpu_wait <= '0';"), 1)
        self.assertEqual(
            out.count("-- wait always disabled\n"
                      "-- actual wait signal is controlled by ena_cpu\n"), 1)
        # the turbo-11 read wait (memory.vhd MEM_WAIT): the signal, its U3 mapping
        # and its term in upstream's cpu_wait_n
        self.assertEqual(out.count("mem_wait"), 3)

    def test_profi_rewrites_anchor_missing(self):
        m = load_tool_module()
        with self.assertRaises(SystemExit) as ctx:
            m.apply_profi_rewrites("-- some other file\n")
        msg = str(ctx.exception)
        self.assertIn(self.PROFIS, msg)
        self.assertIn("signal clk_vid", msg)

    def test_profi_rewrites_anchor_duplicated(self):
        m = load_tool_module()
        line = "signal cpu_wait \t\t\t: std_logic;"
        text = self.upstream_profi().replace(line, line + "\n" + line)
        with self.assertRaises(SystemExit) as ctx:
            m.apply_profi_rewrites(text)
        msg = str(ctx.exception)
        self.assertIn(self.PROFIS, msg)
        self.assertIn("signal cpu_wait", msg)

    def test_profi_rewrites_each_anchor_missing(self):
        # Every rewrite's old string is required exactly once at the point it
        # is applied; later rewrites anchor on text the earlier ones produce
        # (the GS ports on the MEM_READY line), so the text is built up in
        # order. Removing any one anchor raises, naming the file and the
        # string.
        m = load_tool_module()
        text = self.upstream_profi()
        for i, (_rel, old, _new) in enumerate(m.PROFI_REWRITES):
            self.assertEqual(text.count(old), 1)
            broken = text.replace(old, "", 1)
            with self.assertRaises(SystemExit) as ctx:
                m.apply_rewrites(broken, m.PROFI_REWRITES[i:])
            self.assertIn(self.PROFIS, str(ctx.exception))
            text = m.apply_rewrites(text, [m.PROFI_REWRITES[i]])
        text = m.cut_blocks(text, m.PROFI_CUTS, self.PROFIS)
        self.assertEqual(text, m.apply_profi_rewrites(self.upstream_profi()))

    def test_profi_link_v2_blocks_are_cut(self):
        # the LINK = 2 generates name signals the core profile removes (sdc_*),
        # so they must not survive; the LINK = 1 ones stay
        m = load_tool_module()
        out = m.apply_profi_rewrites(self.upstream_profi())
        for gone in ("G_OVERLAY2", "G_MCU2", "work.kg_mcu2", "sdc_active"):
            self.assertEqual(out.count(gone), 0, gone)
        for kept in ("G_OVERLAY1: if LINK = 1 generate", "G_MCU1: if LINK = 1 generate",
                     "G_SOFTSW1: if LINK = 1 generate"):
            self.assertEqual(out.count(kept), 1, kept)

    def test_profi_cut_markers_must_be_unique(self):
        m = load_tool_module()
        with self.assertRaises(SystemExit):
            m.cut_blocks("a\nb\n", [("nosuchfirst", "b")], "x")

    def test_profi_rewrites_each_anchor_duplicated(self):
        m = load_tool_module()
        text = self.upstream_profi()
        for i, (_rel, old, _new) in enumerate(m.PROFI_REWRITES):
            dup = text.replace(old, old + "\n" + old, 1)
            self.assertNotEqual(dup, text)
            with self.assertRaises(SystemExit) as ctx:
                m.apply_rewrites(dup, m.PROFI_REWRITES[i:])
            self.assertIn(self.PROFIS, str(ctx.exception))
            text = m.apply_rewrites(text, [m.PROFI_REWRITES[i]])

    def test_profi_rewrites_clocktree_strings(self):
        # Task 1: CLK_VID port, bus_phase/reset_mem signals and the U1
        # mappings must each appear exactly once in the core profi, and the
        # port addition must sit right below CLK_SDR's.
        m = load_tool_module()
        out = m.apply_profi_rewrites(self.upstream_profi())
        self.assertEqual(out.count("\tCLK_VID : buffer std_logic;"), 1)
        self.assertEqual(
            out.count("\tCLK_SDR : buffer std_logic;\n"
                      "\tCLK_VID : buffer std_logic;"), 1)
        self.assertEqual(
            out.count("signal bus_phase : std_logic_vector(1 downto 0);"), 1)
        self.assertEqual(out.count("signal reset_mem : std_logic;"), 1)
        self.assertEqual(
            out.count("\tCLK_SDR  \t\t=> clk_sdr, -- 84\n"
                      "\tCLK_VID  \t\t=> CLK_VID,\n"
                      "\tBUS_PHASE \t\t=> bus_phase,\n"
                      "\tRESET_MEM \t\t=> reset_mem,"), 1)
        # the dead upstream clk_vid signal must be gone (port name clash)
        self.assertEqual(out.count("\nsignal clk_vid "), 0)
        self.assertEqual(
            out.count("-- signal clk_vid \t\t: std_logic;"), 1)

    def test_profi_rewrites_nowait_strings(self):
        # Task 4: MEM_READY port, cpu_ts/cpu_mc signals, the G_T80s TS_O/MC_O
        # mapping and the U3 no-wait mappings, each exactly once with the
        # documented adjacency.
        m = load_tool_module()
        out = m.apply_profi_rewrites(self.upstream_profi())
        self.assertEqual(
            out.count("\tCLK_12: buffer std_logic;\n"
                      "\tMEM_READY : out std_logic;"), 1)
        self.assertEqual(
            out.count("signal cpu_wait \t\t\t: std_logic;\n"
                      "signal cpu_ts : std_logic_vector(2 downto 0);\n"
                      "signal cpu_mc : std_logic_vector(2 downto 0);\n"
                      "signal mem_wait : std_logic;"), 1)
        # the one-T-state memory read wait joins upstream's own wait condition
        self.assertEqual(
            out.count("cpu_wait_n <= '0' when mem_wait = '1' or zc_busy = '1' or"), 1)
        self.assertEqual(
            out.count("\tDO\t\t\t\t\t=> cpu_do_bus,\n"
                      "\tTS_O\t\t\t\t=> cpu_ts,\n"
                      "\tMC_O\t\t\t\t=> cpu_mc\n"
                      ");\nend generate;\n\n\n-- memory manager"), 1)
        # the T80pa instance (the other DO => cpu_do_bus) stays untouched
        self.assertEqual(out.count("\tDO\t\t\t\t\t=> cpu_do_bus\n);"), 1)
        self.assertEqual(
            out.count("\tGS_WAIT_N \t\t=> gs_wait_n,\n"
                      "\tBUS_PHASE \t\t=> bus_phase,\n"
                      "\tRESET_MEM \t\t=> reset_mem,\n"
                      "\tCPU_TS \t\t\t=> cpu_ts,\n"
                      "\tCPU_MC \t\t\t=> cpu_mc,\n"
                      "\tCPU_RESET_N \t\t=> cpu_reset_n,\n"
                      "\tMEM_WAIT \t\t=> mem_wait,\n"
                      "\tMEM_READY \t\t=> MEM_READY,"), 1)

    def test_profi_rewrites_gs_strings(self):
        # Task 3: the GS memory is rtl/mem/gs_mem.sv at the top (BRAM + the
        # MiSTer DDR3), so profi exposes the GS bus, the loader's GS-byte
        # path and the GS clock for gs_mem; each block once, right after its
        # anchor.
        m = load_tool_module()
        out = m.apply_profi_rewrites(self.upstream_profi())
        self.assertEqual(
            out.count("\tMEM_READY : out std_logic;\n"
                      "\tCLK_GS_O : out std_logic;\n"
                      "\tGSM_A : out std_logic_vector(20 downto 0);\n"
                      "\tGSM_DI : out std_logic_vector(7 downto 0);\n"
                      "\tGSM_RD : out std_logic;\n"
                      "\tGSM_WR : out std_logic;\n"
                      "\tGSM_DO : in std_logic_vector(7 downto 0) := x\"FF\";\n"
                      "\tGSM_WAIT_N : in std_logic := '1';\n"
                      "\tGSL_A : out std_logic_vector(20 downto 0);\n"
                      "\tGSL_D : out std_logic_vector(7 downto 0);\n"
                      "\tGSL_TGL : out std_logic;"), 1)
        # Each GS port maps onto profi's own port of the same name. gs_mem_a
        # and gs_mem_di are gs_top's internal signals; mapping them here
        # would drive them twice and leave GSM_A/GSM_DI unassigned (Quartus
        # pruned gs_mem, build 36).
        u3 = out[out.index("U3: entity work.memory"):]
        u3 = u3[:u3.index("\n);")]
        for name in ("GSM_A", "GSM_DI", "GSM_RD", "GSM_WR", "GSM_DO",
                     "GSM_WAIT_N", "GSL_A", "GSL_D", "GSL_TGL"):
            self.assertEqual(
                len(re.findall(r"^\t%s\s+=>\s+%s,?$" % (name, name),
                               u3, re.M)),
                1, "%s does not map onto itself in the U3 port map:\n%s"
                % (name, u3))
        self.assertEqual(out.count("MIDI_RESET_N <= not reset;\n"
                                   "CLK_GS_O <= clk_gs;"), 1)

    def test_profi_rewrites_ena_cpu_strings(self):
        # Task 3 (stage 4a): the tape player's ce is the CPU's ENA_CPU, so
        # profi carries it out as its own port. The port sits directly below
        # GSL_TGL and the assignment directly below CLK_GS_O.
        m = load_tool_module()
        out = m.apply_profi_rewrites(self.upstream_profi())
        self.assertEqual(
            out.count("\tGSL_TGL : out std_logic;\n"
                      "\tENA_CPU_O : out std_logic;"), 1)
        self.assertEqual(
            out.count("MIDI_RESET_N <= not reset;\n"
                      "CLK_GS_O <= clk_gs;\n"
                      "ENA_CPU_O <= ena_cpu;"), 1)
        self.assertEqual(out.count("ENA_CPU_O"), 2)

    def test_profi_sdc_ports(self):
        # Task 4 (stage 4b): img_sdc (the MCU file mounter's sector engine)
        # leaves profi. The engine is the MiSTer top's img_src now, so profi
        # carries its 13 ports (SDC_*) and no longer has the lowercase
        # sdc_* signals or the instantiation. The HDF devices keep raising
        # sdc_rd/sdc_wr/sdc_sector on those ports; only the names change.
        m = load_tool_module()
        out = m.apply_profi_rewrites(self.upstream_profi())
        self.assertEqual(
            out.count("\tSD_DET_N : in  STD_LOGIC;\n"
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
                      "\tSDC_BYTE_IN_DATA : in  STD_LOGIC_VECTOR(7 downto 0);"), 1)
        # gone: the declarations, the instantiation and every lowercase use
        self.assertEqual(out.count("signal sdc_"), 0)
        self.assertEqual(out.count("work.img_sdc"), 0)
        self.assertEqual(out.count("sdc_active"), 0)
        # the HDF coupling drives the ports
        self.assertEqual(
            out.count('SDC_RD <= "00" & hdf_rd & "0000";\n'
                      'SDC_WR <= "00" & hdf_wr & "0000";\n'
                      'SDC_SECTOR <= hdf_sector;\n'
                      'SDC_BYTE_OUT_DATA <= hdf_out_data;'), 1)
        self.assertEqual(
            out.count("hdf_sdc_busy <= SDC_BUSY and hdf_own;\n"
                      "hdf_sdc_done <= SDC_DONE and hdf_own;\n"
                      "hdf_sdc_byte_in_strobe <= SDC_BYTE_IN_STROBE and hdf_own;"), 1)
        self.assertEqual(
            out.count("\timg_mounted        => SDC_IMG_MOUNTED(5 downto 4),\n"
                      "\timg_size           => SDC_IMG_SIZE,"), 1)
        self.assertEqual(
            out.count("\tsdc_error          => SDC_ERROR,\n"
                      "\tsdc_byte_in_strobe => hdf_sdc_byte_in_strobe,\n"
                      "\tsdc_byte_addr      => SDC_BYTE_ADDR,\n"
                      "\tsdc_byte_in_data   => SDC_BYTE_IN_DATA,"), 1)
        self.assertEqual(out.count("SDC_SLOT(2 downto 1)"), 1)

    def test_profi_fdc_swap_port(self):
        # Task 5 (stage 4c): the VG93 drive-swap line (port 0x28 bit 3,
        # profi's own fdc_swap signal) leaves to the MiSTer top, where the
        # two floppy drives read it. The port sits directly below ENA_CPU_O.
        m = load_tool_module()
        out = m.apply_profi_rewrites(self.upstream_profi())
        self.assertEqual(
            out.count("\tGSL_TGL : out std_logic;\n"
                      "\tENA_CPU_O : out std_logic;\n"
                      "\tFDC_SWAP_O : out std_logic;"), 1)
        self.assertEqual(out.count("FDC_SWAP_O"), 2)

    def test_profi_fdc_swap_assign(self):
        # Task 5 (stage 4c): the assignment sits directly below ENA_CPU_O's,
        # next to the CLK_GS_O one it was appended to in stage 3 and 4a.
        m = load_tool_module()
        out = m.apply_profi_rewrites(self.upstream_profi())
        self.assertEqual(
            out.count("MIDI_RESET_N <= not reset;\nCLK_GS_O <= clk_gs;\n"
                      "ENA_CPU_O <= ena_cpu;\nFDC_SWAP_O <= fdc_swap;"), 1)

    def test_profi_status_cf(self):
        # Task 4 (stage 4b): the SD card is no file-mounter slot any more
        # (hps_io's own disk slot 1 is behind it), so STATUS_CF lights only
        # for the HDD.
        m = load_tool_module()
        out = m.apply_profi_rewrites(self.upstream_profi())
        self.assertEqual(
            out.count("\tSTATUS_CF \t\t=> hdd_active or hdf_led,"), 1)
        self.assertEqual(out.count("sdc_active"), 0)

    def test_profi_rewrites_di_bypass(self):
        # Task 4 fix (build 20/21): the selector process drives cpu_di_mux
        # and cpu_di_bus gets ram_do_bus directly when ram_oe_n = '0'
        # (selector x"00"), so memory data reaches the T80 through one LUT.
        # The x"00" branch must not read ram_do_bus and ram_do_bus must
        # leave the sensitivity list: otherwise synthesis keeps the
        # capture -> selector tree -> bypass mux -> DI path (build 21:
        # -1.907) instead of capture -> bypass mux -> DI.
        m = load_tool_module()
        out = m.apply_profi_rewrites(self.upstream_profi())
        self.assertEqual(
            out.count("signal cpu_di_bus\t\t\t: std_logic_vector(7 downto 0);\n"
                      "signal cpu_di_mux\t\t\t: std_logic_vector(7 downto 0);"), 1)
        self.assertEqual(out.count("cpu_di_mux <="), 29)   # 27 cases + the 1C Next I2C + others
        self.assertEqual(
            out.count("when x\"00\" => cpu_di_mux <= (others => '1');"), 1)
        self.assertEqual(out.count(
            "cpu_di_bus <= ram_do_bus when ram_oe_n = '0' else cpu_di_mux;"), 1)
        # the only cpu_di_bus driver left is the bypass
        self.assertEqual(out.count("cpu_di_bus <="), 1)
        # nothing of the case process reads ram_do_bus or drives cpu_di_bus
        proc = out[out.index("process (selector"):]
        proc = proc[:proc.index("end process;")]
        self.assertNotIn("ram_do_bus", proc)
        self.assertNotIn("cpu_di_bus", proc)
        # ram_do_bus left in the file: declaration, U3 DO, the bypass mux
        self.assertEqual(out.count("ram_do_bus"), 3)
        # the selector chain and the DI consumers are untouched
        self.assertEqual(
            out.count("selector <= \n"
                      "\tx\"00\" when (ram_oe_n = '0') else -- ram / rom"), 1)
        self.assertEqual(
            out.count("cpu_di_bus = x\"DB\" or cpu_di_bus = x\"D3\""), 1)
        self.assertEqual(out.count("DI\t\t\t\t\t=> cpu_di_bus,"), 2)

    def test_profi_rewrites_mode_strings(self):
        # Task 6: register 15 is the MiSTer Mode item (Pentagon / 48k).
        # Upstream's Go layout has no OSD item for it and hard-wires "00"
        # (pentagon_video: "00" is Pentagon, "01" the classic 312-line
        # frame), so the core profile grows softsw_regs to 16 registers,
        # tells kg_soft_switches N = 16 and feeds kb_screen_mode from
        # register 15.
        m = load_tool_module()
        out = m.apply_profi_rewrites(self.upstream_profi())
        # upstream's own 21 registers (tape monitor = 20) already cover register 15
        self.assertEqual(
            out.count("signal softsw_regs\t\t: std_logic_vector(21*8-1 downto 0);"), 1)
        self.assertEqual(out.count("\tN \t\t\t\t\t=> 21\n)\nport map ("), 1)
        self.assertEqual(
            out.count('\tkb_screen_mode <= softsw_regs(15*8+1 downto 15*8);'), 1)
        # upstream's hard-wired value is gone
        self.assertEqual(out.count('\tkb_screen_mode <= "00";'), 0)
        # the Mini layout keeps its own register 6, untouched
        self.assertEqual(
            out.count("\tkb_screen_mode <= softsw_regs(6*8+1 downto 6*8);"), 1)

    def test_profi_rewrites_core_only(self):
        # The rewritten profi.vhd maps the no-wait ports of the replaced
        # memory.vhd and the T80s TS_O/MC_O ports, so only the core profile
        # may carry the rewrites; the elab profile keeps upstream's
        # memory.vhd/T80s and profi.vhd as is.
        m = load_tool_module()
        core = (prepared("core") / "src/rtl/profi.vhd").read_text(errors="replace")
        elab = (prepared("elab") / "src/rtl/profi.vhd").read_text(errors="replace")
        for _rel, _old, new in m.PROFI_REWRITES:
            self.assertEqual(core.count(new), 1)
            self.assertEqual(elab.count(new), 0)
        self.assertEqual(elab.count("cpu_wait <= '0';"), 1)

    # ---- T80s.vhd TS_O/MC_O rewrites (Task 4; the recorded exception to
    # "never patch T80": spec §5.2 needs the T-state/M-cycle visibility) ------

    T80S = "src/rtl/t80se/T80s.vhd"

    def upstream_t80s(self):
        return (UPSTREAM / "src/rtl/t80se/T80s.vhd").read_text(errors="replace")

    def test_t80s_rewrites_on_real_text(self):
        m = load_tool_module()
        out = m.apply_t80s_rewrites(self.upstream_t80s())
        for _rel, _old, new in m.T80S_REWRITES:
            self.assertEqual(out.count(new), 1)
        # the ports keep the list legal: DO gains its semicolon, MC_O ends
        # without one, the assignments are concurrent statements after begin
        self.assertEqual(
            out.count("\t\tDO      : out std_logic_vector(7 downto 0);\n"
                      "\t\tTS_O    : out std_logic_vector(2 downto 0);\n"
                      "\t\tMC_O    : out std_logic_vector(2 downto 0)\n"
                      "\t);"), 1)
        self.assertEqual(
            out.count("begin\n\n\tTS_O <= TState;\n\tMC_O <= MCycle;\n"), 1)

    def test_t80s_rewrites_anchor_missing(self):
        m = load_tool_module()
        with self.assertRaises(SystemExit) as ctx:
            m.apply_t80s_rewrites("-- some other file\n")
        msg = str(ctx.exception)
        self.assertIn(self.T80S, msg)
        self.assertIn("DO      : out std_logic_vector(7 downto 0)", msg)

    def test_t80s_rewrites_each_anchor_missing(self):
        m = load_tool_module()
        for _rel, old, _new in m.T80S_REWRITES:
            text = self.upstream_t80s().replace(old, "", 1)
            self.assertNotEqual(text, self.upstream_t80s())
            with self.assertRaises(SystemExit) as ctx:
                m.apply_t80s_rewrites(text)
            self.assertIn(self.T80S, str(ctx.exception))

    def test_t80s_rewrites_each_anchor_duplicated(self):
        m = load_tool_module()
        for _rel, old, _new in m.T80S_REWRITES:
            text = self.upstream_t80s().replace(old, old + "\n" + old, 1)
            with self.assertRaises(SystemExit) as ctx:
                m.apply_t80s_rewrites(text)
            self.assertIn(self.T80S, str(ctx.exception))

    def test_t80s_rewrites_core_only(self):
        m = load_tool_module()
        core = (prepared("core") / "src/rtl/t80se/T80s.vhd").read_text(errors="replace")
        elab = (prepared("elab") / "src/rtl/t80se/T80s.vhd").read_text(errors="replace")
        for _rel, _old, new in m.T80S_REWRITES:
            self.assertEqual(core.count(new), 1)
            self.assertEqual(elab.count(new), 0)


    # ---- serial_mouse.vhd select (CP/M mouse; board 2026-11-18) -------------

    SMOUSE = "src/rtl/mouse/serial_mouse.vhd"

    def upstream_smouse(self):
        return (UPSTREAM / self.SMOUSE).read_text(errors="replace")

    def test_serial_mouse_rewrite_on_real_text(self):
        m = load_tool_module()
        out = m.apply_serial_mouse_rewrites(self.upstream_smouse())
        self.assertEqual(out.count("vv51_cs      <= not A(6) or p4 or (not ds80);"), 1)
        self.assertEqual(out.count("or ds80;"), 0)
        # the output enable keeps its upstream form
        self.assertEqual(
            out.count("OE_N <= '0' when ds80 = '1' and ((vv51_cs = '0' AND RD_N = '0')"), 1)

    def test_serial_mouse_rewrite_anchor_missing(self):
        m = load_tool_module()
        with self.assertRaises(SystemExit) as ctx:
            m.apply_serial_mouse_rewrites("-- some other file\n")
        self.assertIn(self.SMOUSE, str(ctx.exception))

    def test_serial_mouse_rewrite_anchor_duplicated(self):
        m = load_tool_module()
        for _rel, old, _new in m.SERIAL_MOUSE_REWRITES:
            text = self.upstream_smouse().replace(old, old + "\n" + old, 1)
            with self.assertRaises(SystemExit):
                m.apply_serial_mouse_rewrites(text)

    def test_serial_mouse_rewrite_core_only(self):
        m = load_tool_module()
        core = (prepared("core") / self.SMOUSE).read_text(errors="replace")
        elab = (prepared("elab") / self.SMOUSE).read_text(errors="replace")
        for _rel, _old, new in m.SERIAL_MOUSE_REWRITES:
            self.assertEqual(core.count(new), 1)
            self.assertEqual(elab.count(new), 0)


    # ---- the DS80 line alignment (board 2026-12-03: border off by a pixel) ---

    VIDEO = "src/rtl/video/video.vhd"
    PVIDEO = "src/rtl/video/profi_video.vhd"

    def upstream_text(self, rel):
        return (UPSTREAM / rel).read_text(errors="replace")

    def video_cases(self):
        m = load_tool_module()
        return ((self.VIDEO, m.VIDEO_REWRITES, m.apply_video_rewrites),
                (self.PVIDEO, m.PROFI_VIDEO_REWRITES, m.apply_profi_video_rewrites))

    def test_profi_video_wraps_only_on_phase_in_ds80(self):
        m = load_tool_module()
        out = m.apply_profi_video_rewrites(self.upstream_text(self.PVIDEO))
        self.assertEqual(out.count("PHASE\t: in std_logic := '1';"), 1)
        self.assertEqual(
            out.count("if (h_cnt = pcpm_h_end) then\n"
                      "\t\t\tif ds80 = '0' or PHASE = '1' then\n"
                      "\t\t\t\th_cnt <= (others => '0');\n"
                      "\t\t\tend if;\n"
                      "\t\telse\n"
                      "\t\t\th_cnt <= h_cnt + 1;"), 1)

    def test_video_phase_is_wired_through(self):
        m = load_tool_module()
        video = m.apply_video_rewrites(self.upstream_text(self.VIDEO))
        self.assertEqual(video.count("PHASE\t\t: in std_logic := '1';"), 1)
        self.assertEqual(video.count("\t\tPHASE => PHASE,"), 1)
        profi = m.apply_profi_rewrites(self.upstream_profi())
        self.assertEqual(profi.count("signal vid_phase : std_logic;"), 1)
        self.assertEqual(profi.count("\tVID_PHASE \t\t=> vid_phase,"), 1)
        self.assertEqual(profi.count("\tPHASE \t\t\t=> vid_phase,"), 1)

    def test_video_rewrites_anchor_missing(self):
        for rel, _rewrites, apply in self.video_cases():
            with self.assertRaises(SystemExit) as ctx:
                apply("-- some other file\n")
            self.assertIn(rel, str(ctx.exception))

    def test_video_rewrites_anchor_duplicated(self):
        for rel, rewrites, apply in self.video_cases():
            for _rel, old, _new in rewrites:
                text = self.upstream_text(rel).replace(old, old + "\n" + old, 1)
                with self.assertRaises(SystemExit):
                    apply(text)

    def test_video_rewrites_core_only(self):
        for rel, rewrites, _apply in self.video_cases():
            core = (prepared("core") / rel).read_text(errors="replace")
            elab = (prepared("elab") / rel).read_text(errors="replace")
            for _rel, _old, new in rewrites:
                self.assertEqual(core.count(new), 1)
                self.assertEqual(elab.count(new), 0)

    # ---- OUT (C),0 outside the Profi mode (board 2026-12-04: pent128.tap) ------

    def test_out0_follows_ds80(self):
        # ED 71 writes 255 on a CMOS Z80 (T80 OUT0 = 1) and 0 on an NMOS one. The
        # Pentagon and 48k modes are NMOS machines: OUT0 is DS80 on the T80s
        # instance, the one the core uses; the unused T80pa generate keeps upstream's.
        m = load_tool_module()
        profi = m.apply_profi_rewrites(self.upstream_profi())
        self.assertEqual(profi.count("\tOUT0\t\t\t\t=> ds80,"), 1)
        self.assertEqual(profi.count("\tOUT0\t\t\t\t=> '1',"), 1)
        t80s = profi[profi.index("G_T80s: if USE_T80s=1 generate"):]
        self.assertLess(t80s.index("OUT0\t\t\t\t=> ds80,"), t80s.index("end generate;"))

    def test_out0_rewrite_is_core_only(self):
        core = (prepared("core") / "src/rtl/profi.vhd").read_text(errors="replace")
        elab = (prepared("elab") / "src/rtl/profi.vhd").read_text(errors="replace")
        self.assertEqual(core.count("OUT0\t\t\t\t=> ds80,"), 1)
        self.assertEqual(elab.count("OUT0\t\t\t\t=> ds80,"), 0)


if __name__ == "__main__":
    unittest.main()
