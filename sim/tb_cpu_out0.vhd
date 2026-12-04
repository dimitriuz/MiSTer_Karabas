-------------------------------------------------------------------------------
-- tb_cpu_out0: OUT (C),0 (ED 71) writes 0 or 255 by the T80's OUT0 input
-------------------------------------------------------------------------------
-- Run with: tools/sim.sh sim/run_tb_cpu_out0.sh
--
-- profi.vhd wires OUT0 to ds80 (tools/prepare_upstream.py): 0 gives the NMOS
-- Z80 behaviour of the Pentagon and 48k modes, 1 the CMOS one of the Profi mode.
-- Two generated T80s run `LD BC,#00FE; OUT (C),0; OUT (C),A (A = #55); HALT`
-- with OUT0 = '0' and '1'; the bytes written to port #FE must be 0x00 / 0x55 and
-- 0xFF / 0x55 (the second write shows that the data path is the same otherwise).
library IEEE;
use IEEE.std_logic_1164.all;
use IEEE.numeric_std.all;
use std.textio.all;

entity tb_cpu_out0 is end tb_cpu_out0;

architecture sim of tb_cpu_out0 is
	signal clk : std_logic := '0';
	signal rst_n : std_logic := '0';
	signal done : boolean := false;
	type wr_t is array (0 to 1) of std_logic_vector(7 downto 0);
	type log_t is array (0 to 1) of wr_t;
	signal got : log_t := (others => (others => x"AA"));
	type rom_t is array (0 to 15) of std_logic_vector(7 downto 0);
	-- LD A,#55; LD BC,#00FE; OUT (C),0; OUT (C),A; HALT
	constant rom : rom_t := (x"3E", x"55", x"01", x"FE", x"00", x"ED", x"71", x"ED", x"79", x"76", others => x"00");
begin
	clk <= not clk after 10 ns when not done else '0';
	rst_n <= '0', '1' after 100 ns;

	cpus : for k in 0 to 1 generate
		signal iorq_n, wr_n, mreq_n, rd_n, m1_n : std_logic;
		signal a : std_logic_vector(15 downto 0);
		signal di, dout : std_logic_vector(7 downto 0);
		signal n : integer := 0;
		signal out0 : std_logic;
	begin
		out0 <= '1' when k = 1 else '0';
		cpu : entity work.T80s port map (
			RESET_n => rst_n, CLK => clk, CEN => '1', WAIT_n => '1', INT_n => '1', NMI_n => '1',
			BUSRQ_n => '1', M1_n => m1_n, MREQ_n => mreq_n, IORQ_n => iorq_n, RD_n => rd_n,
			WR_n => wr_n, RFSH_n => open, HALT_n => open, BUSAK_n => open, OUT0 => out0,
			A => a, DI => di, DO => dout, TS_O => open, MC_O => open);
		di <= rom(to_integer(unsigned(a(3 downto 0)))) when a(15 downto 4) = x"000" else x"00";
		-- one capture per write cycle: on the clock where WR_n rises, the data of the last low one
		process (clk)
			variable was_wr : std_logic := '0';
			variable last : std_logic_vector(7 downto 0) := x"00";
		begin
			if rising_edge(clk) then
				if iorq_n = '0' and wr_n = '0' then
					was_wr := '1'; last := dout;
				elsif was_wr = '1' then
					was_wr := '0';
					if n < 2 then
						got(k)(n) <= last;
						n <= n + 1;
					end if;
				end if;
			end if;
		end process;
	end generate;

	check : process
		variable l : line;
		variable bad : natural := 0;
		procedure expect(k, i : natural; v : std_logic_vector(7 downto 0)) is
		begin
			if got(k)(i) /= v then
				write(l, string'("tb_cpu_out0: BAD OUT0=") & integer'image(k) & " write " & integer'image(i) &
					" got " & integer'image(to_integer(unsigned(got(k)(i)))) & " want " & integer'image(to_integer(unsigned(v))));
				writeline(output, l);
				bad := bad + 1;
			end if;
		end procedure;
	begin
		wait for 20 us;
		expect(0, 0, x"00"); expect(0, 1, x"55");
		expect(1, 0, x"FF"); expect(1, 1, x"55");
		if bad = 0 then
			write(l, string'("tb_cpu_out0: PASS")); writeline(output, l);
		else
			write(l, string'("tb_cpu_out0: FAIL ") & integer'image(bad) & " checks"); writeline(output, l);
		end if;
		done <= true;
		assert false report "tb_cpu_out0: end of simulation" severity failure;
		wait;
	end process;
end sim;
