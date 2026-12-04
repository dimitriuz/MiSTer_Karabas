-------------------------------------------------------------------------------
-- tb_video_phase: the Profi (DS80) video line against the CPU clock enable
-------------------------------------------------------------------------------
-- Run with: sim/run_tb_video_phase.sh
--
-- The real clock unit (rtl/replaced/clock.vhd) and the REWRITTEN upstream
-- profi_video, wired as profi.vhd wires them. In DS80 one CPU T state at 3 MHz
-- is 4 pixels, so the pixel counter has 4 possible alignments against the CPU
-- enable. Left free it keeps whatever the machine's history gave it (board,
-- 2026-12-03: a border effect one pixel left or right of the paper). The
-- counter must lock to the alignment where the frame INT falls 3 clk_bus before
-- the first ENA_CPU, whatever happened before (5 was tried on the board and left
-- the border one pixel right).
--
-- Cases, each printing its own lines:
--   line_spectrum  DS80 = '0': the profi INT period is 768*312*4 clk_bus
--   lock           DS80 entries after different histories (CPU counts one apart at
--                  3.5 MHz, odd counts at 7 and 14 MHz): INT fall -> first ENA_CPU
--                  is 3 clk_bus
--   realign        in the first lines after a switch no line exceeds 771 pixels and
--                  at most one differs from 768
--   line_ds80      once locked, the INT period is 768*312*2 clk_bus and the next
--                  frame measures 3 again
library IEEE;
use IEEE.std_logic_1164.all;
use std.textio.all;

entity tb_video_phase is end tb_video_phase;

architecture sim of tb_video_phase is
	signal clk50    : std_logic := '0';
	signal ds80     : std_logic := '0';
	signal turbo    : std_logic_vector(1 downto 0) := "00";
	signal clk_bus, clk_rgb, ena_cpu, areset, vid_phase : std_logic;
	signal int_n, hsync : std_logic;
	signal vmode    : std_logic_vector(3 downto 0);
	signal done     : boolean := false;
begin
	clk50 <= not clk50 after 10 ns when not done else '0';
	vmode <= ds80 & "000";

	U_CLK : entity work.clock port map (
		CLK => clk50, DS80 => ds80, TURBO => turbo, WAIT_CPU => '0',
		CLK_BUS => clk_bus, CLK_RGB => clk_rgb, ENA_CPU => ena_cpu, ARESET => areset,
		CLK_8 => open, CLK_GS => open, CLK_SDR => open, CLK_12 => open, CLK_VGA => open, CLK_ADC => open,
		ENA_DIV2 => open, ENA_DIV4 => open, ENA_DIV8 => open, ENA_DIV16 => open,
		ENA_DIV2N => open, ENA_DIV4N => open, ENA_DIV8N => open, ENA_DIV16N => open,
		ENA_CPU_N => open, ENA_RGB => open, CE_14 => open, CE_8 => open,
		CLK_VID => open, BUS_PHASE => open, RESET_MEM => open, VID_PHASE => vid_phase);

	U_VID : entity work.profi_video port map (
		CLK => clk_rgb, PHASE => vid_phase, VMODE => vmode, INTA => '1', INT => int_n,
		BORDER => "0000", DI => x"00", HSYNC => hsync,
		A => open, VID_RD => open, RGB => open, I => open, pFF_CS => open, ATTR_O => open,
		BLANK => open, ACTIVE => open, LOCK => open, VSYNC => open);

	main : process
		variable errors : natural := 0;
		variable l : line;
		procedure say(s : string) is
		begin
			write(l, string'("tb_video_phase: ") & s); writeline(output, l);
		end procedure;
		procedure check(ok : boolean; s : string) is
		begin
			if ok then
				say("ok   " & s);
			else
				say("BAD  " & s); errors := errors + 1;
			end if;
		end procedure;
		-- n CPU T states: the clk_bus edges the CPU is enabled on
		procedure cpu(n : natural) is
		begin
			for i in 1 to n loop
				loop
					wait until rising_edge(clk_bus);
					exit when ena_cpu = '1';
				end loop;
			end loop;
		end procedure;
		-- clk_bus edges from the INT fall to the first CPU enable
		procedure measure(d : out natural) is
			variable k : natural := 0;
		begin
			wait until falling_edge(int_n);
			loop
				wait until rising_edge(clk_bus);
				exit when ena_cpu = '1';
				k := k + 1;
			end loop;
			d := k;
		end procedure;
		-- clk_bus edges from one INT fall to the next
		procedure int_period(n : out natural) is
			variable k : natural := 0;
			variable was : std_logic;
		begin
			wait until falling_edge(int_n);
			was := '0';
			loop
				wait until rising_edge(clk_bus);
				k := k + 1;
				-- int_n changes on clk_rgb edges, a few deltas after clk_bus
				wait until falling_edge(clk_bus);
				exit when was = '1' and int_n = '0';
				was := int_n;
				assert k < 2000000 report "tb_video_phase: no second INT" severity failure;
			end loop;
			n := k;
		end procedure;
		-- pixel edges from one HSYNC fall to the next
		procedure hline(n : out natural) is
			variable k : natural := 0;
			variable was : std_logic;
		begin
			was := hsync;
			loop
				wait until rising_edge(clk_rgb);
				wait until falling_edge(clk_bus);
				k := k + 1;
				exit when was = '1' and hsync = '0';
				was := hsync;
				assert k < 5000 report "tb_video_phase: no HSYNC" severity failure;
			end loop;
			n := k;
		end procedure;

		-- one DS80 entry: `before` CPU T states at `speed` outside DS80, the switch
		-- on a CPU edge (a port #DFFD write), then 3.5 MHz again
		procedure enter(name : string; speed : std_logic_vector(1 downto 0); before : natural) is
			variable n, odd, longest : natural := 0;
		begin
			ds80 <= '0';
			turbo <= speed;
			cpu(before);
			ds80 <= '1';
			cpu(1);
			turbo <= "00";
			hline(n);                       -- up to the first HSYNC: not a whole line
			for i in 1 to 4 loop
				hline(n);
				if n /= 768 then odd := odd + 1; end if;
				if n > longest then longest := n; end if;
			end loop;
			check(longest <= 771 and odd <= 1, "realign " & name & ": longest line " &
				integer'image(longest) & " pixels, lines other than 768: " & integer'image(odd));
			measure(n);
			check(n = 3, "lock " & name & ": INT -> CPU enable " & integer'image(n) &
				" clk_bus, want 3");
		end procedure;

		variable n : natural;
	begin
		wait until areset = '0';
		cpu(20);
		int_period(n);
		check(n = 768*312*4, "line_spectrum: INT period " & integer'image(n) & " clk_bus");

		enter("turbo 00, 1000 T", "00", 1000);
		enter("turbo 00, 1001 T", "00", 1001);
		enter("turbo 00, 1002 T", "00", 1002);
		enter("turbo 00, 1003 T", "00", 1003);
		enter("turbo 01, 1001 T", "01", 1001);
		enter("turbo 10, 1003 T", "10", 1003);

		int_period(n);
		check(n = 768*312*2, "line_ds80: INT period " & integer'image(n) & " clk_bus");
		measure(n);
		check(n = 3, "line_ds80: next frame INT -> CPU enable " & integer'image(n) & " clk_bus");

		if errors = 0 then
			say("PASS");
		else
			say("FAIL " & integer'image(errors) & " checks");
		end if;
		done <= true;
		-- the PLL model keeps clocking, so the run has to be stopped
		assert false report "tb_video_phase: end of simulation" severity failure;
		wait;
	end process;
end sim;
