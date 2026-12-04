-- Replaces upstream src/rtl/clock/clock.vhd @ 01dcd6c (tools/upstream-pins.txt); keep the enable logic identical.
-------------------------------------------------------------------------------
-- Clocks
-------------------------------------------------------------------------------
-- Only the clock generation changes from the Xilinx original: the entity and its port
-- list are upstream's (the unisim library is simply gone) and so is every enable below
-- the ARESET line, which the machine is built around.
--
--   kg_pll  (IBUFG + PLL_BASE + BUFG) -> pll     (rtl/pll.v: one altera_pll, VCO 675
--                                                  MHz on the 50 MHz MiSTer clock)
--   BUFGMUX                           -> clkmux2 (rtl/clk/clkmux2.vhd)
--   BUFGCE                            -> clkgate (rtl/clk/clkgate.vhd)
--   (new, Stage 2)                    -> clkdiv4 (rtl/clk/clkdiv4.vhd)
--
-- The tree of Stage 2 (all four PLL outputs are phase 0 of the same 675 MHz VCO):
--
--   clk_28   28.125 MHz   -> CLK_GS only (General Sound runs at 28 MHz in both video
--                            modes, as in Stage 1; a second same-frequency output of
--                            the Xilinx PLL, which this one folds onto one)
--   (24.107142 MHz: the Xilinx bus frequency of the DS80 mode, no longer used by
--    anything - the request keeps the output, the fitter prunes the counter)
--   clk_112  112.5 MHz    -> CLK_VID (the fixed video clock) and branch 0 of clk_mem
--   clk_96   96.428571    -> clk_mem branch 1
--   clk_mem  = DS80 ? clk_96 : clk_112 (clkmux2 U9)  -> CLK_SDR (the SDRAM bridge)
--   clk_bus  = clk_mem / 4, 50 % duty (clkdiv4 U11)  -> CLK_BUS, CLK_VGA, clk_rgb
--
-- The bus clock is derived from the memory clock instead of coming from its own PLL
-- output, because the SDRAM controller of Task 3 places its bursts on the bus clock
-- and needs a fixed phase between the two (BUS_PHASE, in the clk_mem domain: "00" on
-- the clk_mem edge where a clk_bus rising edge is, then 01, 10, 11), and because one
-- clkmux2 then switches both clocks together on DS80: the phase cannot move across a
-- switch. The 50 % duty matters: the ena_cnt below ticks on the falling edge.
--
-- The sdc keeps clk_bus and clk_mem related (a divide-by-4) and cuts the fixed PLL
-- outputs general[0] (CLK_GS) and general[2] (CLK_VID) asynchronous against the two
-- {clk_mem, clk_bus} groups, so what crosses those cuts is synchronised by design:
-- the cdc_fifo handshake of the video CDC. What the Xilinx PLL
-- gave and this one does not:
--
--   clk_gs  = clk_28, not a second 28.125 MHz PLL output of the same frequency and
--             phase; it stays out of the memory mux, the General Sound part of the
--             machine runs at 28 MHz in both video modes
--   clk_sdr = 112.5 / 96.428571 MHz, not the 84.375 MHz of the Xilinx PLL: the SDRAM
--             side of this port runs at 4x the bus clock (the CPU at turbo 8x), and
--             clk_bus with it (the two DS80 settings move together)
--   clk_12, clk_8 = '0': profi.vhd has both declarations commented out and routes them
--             only to the MIDI clock and the FT812 clock pin drivers of the
--             karabas_go/mini tops, which this port does not use
--
-- Resets: ARESET = not locked, the upstream meaning. RESET_MEM stretches it in the
-- clk_mem domain (async assert, synchronous release, at least 16 clk_mem long) for
-- the memory-side logic, which needs its reset released on the clock it runs on.
--
-- VID_PHASE (an addition of this port too) keeps the Profi video line aligned to the
-- CPU enables in DS80; see the note at the ena counters.
--
-- clk_adc carries the pixel enable instead of the bus clock: a MiSTer core clocks its
-- video chain with one clock, so what it needs is the enable that the gated clk_rgb runs
-- on (profi.vhd: ADC_CLK <= clk_adc).
library IEEE;
use IEEE.std_logic_1164.all;
use IEEE.std_logic_arith.conv_integer;
use IEEE.numeric_std.all;
-- std_logic_unsigned for the "+" of the two counters below, not `all`: with all of it
-- visible, GHDL cannot choose between its "=" and std_logic_1164's for the
-- `turbo = "11"` comparisons of the enable logic (Quartus resolves them to
-- std_logic_1164's, and for these operands both are plain equality of the vectors).
use IEEE.std_logic_unsigned."+";

entity clock is
port (
	CLK			: in std_logic;
	DS80			: in std_logic;
	
	CLK_BUS		: buffer std_logic; -- 28 / 24 (= CLK_SDR / 4)
	CLK_8			: buffer std_logic; -- 8 (the FDC, the FT812 clock output)
	CLK_GS		: buffer std_logic; -- 28 in both video modes (General Sound)
	CLK_SDR		: buffer std_logic; -- clk_mem: 112.5 / 96.428571 (sdram)
	CLK_12      : buffer std_logic; -- 12
	CLK_RGB 		: buffer std_logic; -- 7 / 12
	CLK_VGA		: buffer std_logic; -- 28 / 24
	CLK_ADC		: buffer std_logic;
	
	ENA_DIV2		: buffer std_logic; -- 14 p
	ENA_DIV4		: buffer std_logic; -- 7 p
	ENA_DIV8		: buffer std_logic; -- 3.5 p 
	ENA_DIV16   : buffer std_logic; -- 1.75 p

	ENA_DIV2N	: buffer std_logic; -- 14 n
	ENA_DIV4N	: buffer std_logic; -- 7 n
	ENA_DIV8N	: buffer std_logic; -- 3.5 n
	ENA_DIV16N  : buffer std_logic; -- 1.75 n
	
	ENA_CPU 		: buffer std_logic; -- 3.5/7/14/28 / 3/6/12/24
	ENA_CPU_N	: buffer std_logic;
	ENA_RGB 		: buffer std_logic; -- 7/12
	
	CE_14			: buffer std_logic;
	CE_8			: buffer std_logic; -- 8 MHz on average (SAA1099)
	
	TURBO			: in std_logic_vector(1 downto 0);
	WAIT_CPU		: in std_logic;
	ARESET 		: out std_logic;

	-- Stage 2 additions (upstream maps none of them; profi's U1 does):
	CLK_VID		: out std_logic;    -- 112.5 fixed (the video clock)
	BUS_PHASE	: out std_logic_vector(1 downto 0); -- clk_bus phase, clk_mem domain
	RESET_MEM	: out std_logic;    -- not locked, stretched in clk_mem
	VID_PHASE	: out std_logic     -- the DS80 pixel counter may wrap here (see below)
);
end clock;

architecture rtl of clock is

signal ena_cnt : std_logic_vector(5 downto 0) := "000000";
signal locked : std_logic := '0';
signal not_locked : std_logic;
signal clk_28, clk_96 : std_logic;
signal clk_112 : std_logic;
signal clk_bus_i, clk_mem_i, clk_rgb_i : std_logic;  -- the mux, the divider and the gate, wired to the buffer ports
signal s1, s2 : std_logic := '1';        -- not_locked, synchronised into clk_mem
signal rm_cnt : std_logic_vector(3 downto 0) := "0000";  -- the >= 16 clk_mem stretch
signal r1, r2 : std_logic := '0';        -- two more clk_mem edges after rm_cnt is full
signal reset_mem_i : std_logic;
signal acc8 : std_logic_vector(16 downto 0) := (others => '0');

-- The Cyclone V units, declared as components rather than instantiated as
-- `entity work.`: Quartus 17 cannot bind a VHDL direct entity instantiation to a Verilog
-- module, and pll (rtl/pll.v) is Verilog. In the GHDL testbench the entity `pll` of
-- sim/models/pll_model.vhd binds to the component by default binding.
component pll is
port (
	refclk   : in  std_logic;
	rst      : in  std_logic;
	outclk_0 : out std_logic; -- 28.125
	outclk_1 : out std_logic; -- 24.107 (unconnected)
	outclk_2 : out std_logic; -- 112.5
	outclk_3 : out std_logic; -- 96.428571
	locked   : out std_logic
);
end component;

component clkdiv4 is
port (
	clk_in  : in  std_logic;
	rst     : in  std_logic;
	clk_out : out std_logic;
	phase   : out std_logic_vector(1 downto 0)
);
end component;

component clkmux2 is
port (
	clk0    : in  std_logic;
	clk1    : in  std_logic;
	sel     : in  std_logic;
	clk_out : out std_logic
);
end component;

component clkgate is
port (
	clk  : in  std_logic;
	en   : in  std_logic;
	gclk : out std_logic
);
end component;

begin

-- 50 MHz -> 28.125 / 24.107142 (unused) / 112.5 / 96.428571 MHz (rtl/pll.v: one
-- altera_pll, VCO 675 MHz, the counters resolved by Quartus at build time; the open
-- 24.107 MHz output makes the fitter prune its counter). The 28.125 MHz branch feeds
-- only CLK_GS, the two fast ones the clkmux2 of clk_mem, which clkdiv4 divides by 4
-- into the bus clock - the fixed phase between the two clocks and the reason for the
-- divider are in the header.
U2: pll port map (
	refclk   => CLK,
	rst      => '0',
	outclk_0 => clk_28,
	outclk_1 => open,
	outclk_2 => clk_112,
	outclk_3 => clk_96,
	locked   => locked
);
CLK_GS  <= clk_28;
CLK_SDR <= clk_mem_i;
CLK_VID <= clk_112;

U9 : clkmux2 port map (clk0 => clk_112, clk1 => clk_96, clk_out => clk_mem_i, sel => ds80);
U11: clkdiv4 port map (clk_in => clk_mem_i, rst => reset_mem_i, clk_out => clk_bus_i, phase => BUS_PHASE);
U10: clkgate port map(clk => clk_bus_i, gclk => clk_rgb_i, en => ena_rgb);
clk_bus <= clk_bus_i;
clk_rgb <= clk_rgb_i;
clk_vga <= clk_bus;
clk_adc <= ena_rgb; -- the pixel enable, not a clock: see the note at the top
clk_12 <= '0';
clk_8 <= '0';

ARESET <= not locked;

-- RESET_MEM: `not locked` for the memory side of the port. The two sample FFs are the
-- classic asynchronous-assert / synchronous-release synchroniser on clk_mem; rm_cnt (a
-- clk_mem clock enable away from being freed) and the two-edge chain r1, r2 behind it
-- stretch the release, so RESET_MEM falls only 17 clk_mem edges (more than 16 whole
-- periods) after `locked` rose, and always on a clk_mem rising edge. The whole chain
-- clears asynchronously while the PLL is unlocked, so a re-lock always restarts the
-- full stretch. clkdiv4 holds its counter at "11" (bus clock held low) while
-- this is high.
not_locked <= not locked;
synchroniser: process (clk_mem_i, not_locked)
begin
	if not_locked = '1' then
		s1 <= '1';
		s2 <= '1';
		rm_cnt <= "0000";
		r1 <= '0';
		r2 <= '0';
	elsif rising_edge(clk_mem_i) then
		s1 <= '0';
		s2 <= s1;
		if rm_cnt /= "1111" then
			rm_cnt <= rm_cnt + 1;
		end if;
		r1 <= rm_cnt(3) and rm_cnt(2) and rm_cnt(1) and rm_cnt(0);
		r2 <= r1;
	end if;
end process;
reset_mem_i <= s2 or not (r1 and r2);
RESET_MEM <= reset_mem_i;

-- 8 MHz clock enable on clk_bus for the SAA1099 (8 MHz is its clock in the SAM Coupe): a phase accumulator,
-- 8 / 28.125 * 2^16 = 18641, 8 / 24.107 * 2^16 = 21748 (7.99997 / 7.99993 MHz on average, one clk_bus of jitter).
-- The SAA1099 ran on clk_8 before, with the CPU writes and its output crossing to clk_bus unsynchronised.
process (clk_bus)
begin
	if rising_edge(clk_bus) then
		if ds80 = '1' then
			acc8 <= ('0' & acc8(15 downto 0)) + 21748;
		else
			acc8 <= ('0' & acc8(15 downto 0)) + 18641;
		end if;
	end if;
end process;
CE_8 <= acc8(16);

-- The alignment of the Profi (DS80) video line to the CPU enables. There a CPU T
-- state at 3 MHz is 4 pixels, and profi_video wraps its line only on a pixel edge
-- where VID_PHASE is 1, i.e. one of 4: the line then starts at a fixed point of
-- ena_cnt, with the frame INT 3 clk_bus ahead of the first ENA_CPU
-- (sim/tb_video_phase.vhd). The value is fixed by the board (2026-12-04): a free
-- counter put a border effect one pixel left or right of the paper, and a lock at
-- 5 clk_bus held it one pixel right (2 clk_bus = 1 pixel). Combinational on
-- purpose: ena_cnt moves on the falling edge, so it is stable at the pixel edges.
VID_PHASE <= '1' when ena_cnt(2 downto 1) = "00" else '0';

-- ena counters
process (clk_bus)
begin
	if falling_edge(clk_bus) then
		ena_cnt <= ena_cnt + 1;
	end if;
end process;

process (clk_bus)
begin
	if rising_edge(clk_bus) then
		ENA_DIV2 <= ena_cnt(0);
		ENA_DIV4 <= ena_cnt(1) and ena_cnt(0);
		ENA_DIV8 <= ena_cnt(2) and ena_cnt(1) and ena_cnt(0);
		ENA_DIV16 <= ena_cnt(3) and ena_cnt(2) and ena_cnt(1) and ena_cnt(0);

		ENA_DIV2N <= not ena_cnt(0);
		ENA_DIV4N <= not ena_cnt(1) and not ena_cnt(0);
		ENA_DIV8N <= not ena_cnt(2) and not ena_cnt(1) and not ena_cnt(0);
		ENA_DIV16N <= not ena_cnt(3) and not ena_cnt(2) and not ena_cnt(1) and not ena_cnt(0);
		
		if (ds80 = '1') then
			ENA_RGB <= ena_cnt(0); -- 12
		else
			ENA_RGB <= ena_cnt(0) and ena_cnt(1); -- 7
		end if;
		
		CE_14 <= ena_cnt(0);

		if (WAIT_CPU = '1') then 
			ENA_CPU <= '0';
			ENA_CPU_N <= '0';
		elsif turbo = "11" then -- 28
			ENA_CPU <= '1';
			ENA_CPU_N <= '1';
		elsif turbo = "10" then -- 14
			ENA_CPU <= ena_cnt(0);
			ENA_CPU_N <= not(ena_cnt(0));
		elsif turbo = "01" then -- 7
			ENA_CPU <= ena_cnt(1) and ena_cnt(0);
			ENA_CPU_N <= not(ena_cnt(1)) and not(ena_cnt(0));
		else
			ENA_CPU <= ena_cnt(2) and ena_cnt(1) and ena_cnt(0); -- 3.5
			ENA_CPU_N <= not(ena_cnt(2)) and not(ena_cnt(1)) and not(ena_cnt(0));
		end if;
	end if;
end process;

end rtl;