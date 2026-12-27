"""Clean-room open SPICE device model & subcircuit library (120+ standard semiconductor,
analog, power, thyristor, optocoupler, regulator, digital logic, and valve models).

All parameters are derived from public component datasheets and standard SPICE3f5 / ngspice
syntax — zero proprietary library content.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SpiceModelEntry:
    name: str
    category: str
    kind: str        # "model" | "subckt"
    pins: tuple[str, ...]
    spice: str
    description: str


def _m(name: str, cat: str, pins: tuple[str, ...], spice: str, desc: str) -> SpiceModelEntry:
    return SpiceModelEntry(name, cat, "model", pins, spice, desc)


def _s(name: str, cat: str, pins: tuple[str, ...], spice: str, desc: str) -> SpiceModelEntry:
    return SpiceModelEntry(name, cat, "subckt", pins, spice, desc)


def _opamp_subckt(name: str, gain: str, rin: str, rout: str, vdrop: str, desc: str) -> SpiceModelEntry:
    body = (
        f".subckt {name} inp inn out vp vn\n"
        f"Rin inp inn {rin}\n"
        f"Bout o 0 V = V(vn)+{vdrop} + max(V(vp)-V(vn)-2*{vdrop},0.1)*0.5*"
        f"(1+tanh({gain}*(V(inp)-V(inn))/(max(V(vp)-V(vn)-2*{vdrop},0.1)*0.5)))\n"
        f"Rout o out {rout}\n"
        f".ends {name}"
    )
    return _s(name, "Op-Amps", ("IN+", "IN-", "OUT", "V+", "V-"), body, desc)


def _comp_subckt(name: str, desc: str) -> SpiceModelEntry:
    body = (
        f".subckt {name} inp inn out vp vn\n"
        f"Rin inp inn 1Meg\n"
        f"Bcmp o 0 V = V(vn) + max(V(vp)-V(vn),0.1)*0.5*(1+tanh(2e4*(V(inp)-V(inn))))\n"
        f"Rout o out 50\n"
        f".ends {name}"
    )
    return _s(name, "Comparators", ("IN+", "IN-", "OUT", "V+", "V-"), body, desc)


def _reg_subckt(name: str, vout: float, vdrop: float, desc: str) -> SpiceModelEntry:
    body = (
        f".subckt {name} vin gnd vout\n"
        f"Rq vin gnd 2k\n"
        f"Breg o gnd V = min({vout:g}, max(V(vin,gnd)-{vdrop:g}, 0))\n"
        f"Rout o vout 0.05\n"
        f".ends {name}"
    )
    return _s(name, "Voltage Regulators", ("IN", "GND", "OUT"), body, desc)


def _gate2_subckt(name: str, expr: str, desc: str) -> SpiceModelEntry:
    body = (
        f".subckt {name} a b y\n"
        f"Ra a 0 10Meg\nRb b 0 10Meg\n"
        f"Bg o 0 V = 5.0 * ({expr})\n"
        f"Ro o y 50\n"
        f".ends {name}"
    )
    return _s(name, "Digital Logic", ("A", "B", "Y"), body, desc)


_ENTRIES: list[SpiceModelEntry] = [
    # --- Signal, Rectifier, Fast, Schottky, Zener & LED Diodes (28) ---
    _m("1N4148", "Diodes", ("A", "K"), ".model 1N4148 D(IS=2.52n RS=0.568 N=1.752 CJO=4p M=0.4 TT=20n BV=100 IBV=100u)", "Fast switching diode 100V 200mA"),
    _m("1N914", "Diodes", ("A", "K"), ".model 1N914 D(IS=2.52n RS=0.568 N=1.752 CJO=4p TT=20n BV=100 IBV=100u)", "Signal diode 100V"),
    _m("1N4001", "Diodes", ("A", "K"), ".model 1N4001 D(IS=14.1n RS=0.033 N=1.98 CJO=26p TT=4.8u BV=50 IBV=10u)", "Rectifier 50V 1A"),
    _m("1N4004", "Diodes", ("A", "K"), ".model 1N4004 D(IS=14.1n RS=0.033 N=1.98 CJO=26p TT=4.8u BV=400 IBV=10u)", "Rectifier 400V 1A"),
    _m("1N4007", "Diodes", ("A", "K"), ".model 1N4007 D(IS=14.1n RS=0.033 N=1.98 CJO=26p TT=4.8u BV=1000 IBV=10u)", "Rectifier 1000V 1A"),
    _m("1N5408", "Diodes", ("A", "K"), ".model 1N5408 D(IS=60n RS=0.015 N=1.95 CJO=60p TT=6u BV=1000 IBV=10u)", "Rectifier 1000V 3A"),
    _m("UF4007", "Diodes", ("A", "K"), ".model UF4007 D(IS=10n RS=0.04 N=1.8 CJO=17p TT=75n BV=1000 IBV=10u)", "Ultrafast rectifier 1000V 1A"),
    _m("FR107", "Diodes", ("A", "K"), ".model FR107 D(IS=12n RS=0.04 N=1.85 CJO=18p TT=500n BV=1000 IBV=10u)", "Fast recovery 1000V 1A"),
    _m("1N5817", "Schottky", ("A", "K"), ".model 1N5817 D(IS=31.6u RS=0.08 N=1.05 CJO=110p BV=20 IBV=1m)", "Schottky 20V 1A"),
    _m("1N5819", "Schottky", ("A", "K"), ".model 1N5819 D(IS=20u RS=0.10 N=1.05 CJO=110p BV=40 IBV=1m)", "Schottky 40V 1A"),
    _m("1N5822", "Schottky", ("A", "K"), ".model 1N5822 D(IS=50u RS=0.04 N=1.06 CJO=250p BV=40 IBV=2m)", "Schottky 40V 3A"),
    _m("SS14", "Schottky", ("A", "K"), ".model SS14 D(IS=22u RS=0.09 N=1.05 CJO=110p BV=40 IBV=1m)", "SMD Schottky 40V 1A"),
    _m("SS34", "Schottky", ("A", "K"), ".model SS34 D(IS=48u RS=0.045 N=1.06 CJO=220p BV=40 IBV=2m)", "SMD Schottky 40V 3A"),
    _m("BAT54", "Schottky", ("A", "K"), ".model BAT54 D(IS=1u RS=2.0 N=1.05 CJO=10p BV=30 IBV=100u)", "Small-signal Schottky 30V"),
    _m("BAT85", "Schottky", ("A", "K"), ".model BAT85 D(IS=0.5u RS=2.5 N=1.05 CJO=10p BV=30 IBV=100u)", "Small-signal Schottky 30V"),
    _m("BAV99", "Diodes", ("A", "K"), ".model BAV99 D(IS=2.5n RS=0.6 N=1.75 CJO=1.5p TT=4n BV=75 IBV=10u)", "High-speed switching diode 75V"),
    _m("1N4728A", "Zener", ("A", "K"), ".model 1N4728A D(IS=1e-14 RS=1.5 N=1.0 BV=3.3 IBV=20m)", "Zener 3.3V 1W"),
    _m("1N4732A", "Zener", ("A", "K"), ".model 1N4732A D(IS=1e-14 RS=1.2 N=1.0 BV=4.7 IBV=10m)", "Zener 4.7V 1W"),
    _m("1N4733A", "Zener", ("A", "K"), ".model 1N4733A D(IS=1e-14 RS=1.0 N=1.0 BV=5.1 IBV=10m)", "Zener 5.1V 1W"),
    _m("1N4735A", "Zener", ("A", "K"), ".model 1N4735A D(IS=1e-14 RS=1.0 N=1.0 BV=6.2 IBV=10m)", "Zener 6.2V 1W"),
    _m("1N4739A", "Zener", ("A", "K"), ".model 1N4739A D(IS=1e-14 RS=1.0 N=1.0 BV=9.1 IBV=10m)", "Zener 9.1V 1W"),
    _m("1N4742A", "Zener", ("A", "K"), ".model 1N4742A D(IS=1e-14 RS=1.0 N=1.0 BV=12.0 IBV=10m)", "Zener 12V 1W"),
    _m("1N4744A", "Zener", ("A", "K"), ".model 1N4744A D(IS=1e-14 RS=1.0 N=1.0 BV=15.0 IBV=10m)", "Zener 15V 1W"),
    _m("BZX55C5V1", "Zener", ("A", "K"), ".model BZX55C5V1 D(IS=1e-14 RS=2.0 N=1.0 BV=5.1 IBV=5m)", "Zener 5.1V 500mW"),
    _m("LED_RED", "LEDs", ("A", "K"), ".model LED_RED D(IS=1e-18 N=1.8 RS=5 CJO=20p)", "Red LED Vf~1.8V"),
    _m("LED_GREEN", "LEDs", ("A", "K"), ".model LED_GREEN D(IS=1e-20 N=2.0 RS=6 CJO=20p)", "Green LED Vf~2.1V"),
    _m("LED_BLUE", "LEDs", ("A", "K"), ".model LED_BLUE D(IS=1e-24 N=2.6 RS=8 CJO=20p)", "Blue LED Vf~3.0V"),
    _m("LED_WHITE", "LEDs", ("A", "K"), ".model LED_WHITE D(IS=1e-25 N=2.8 RS=8 CJO=20p)", "White LED Vf~3.2V"),

    # --- Bipolar Transistors: NPN / PNP / Power / Darlington (22) ---
    _m("2N2222", "BJT_NPN", ("C", "B", "E"), ".model 2N2222 NPN(IS=1e-14 BF=200 VAF=100 RB=10 RC=1 CJC=8p CJE=25p TF=0.4n)", "General purpose NPN 40V 800mA"),
    _m("2N3904", "BJT_NPN", ("C", "B", "E"), ".model 2N3904 NPN(IS=6.73f BF=300 VAF=74 RB=10 RC=1 CJC=3.6p CJE=4.5p TF=0.3n)", "Small-signal NPN 40V 200mA"),
    _m("BC547B", "BJT_NPN", ("C", "B", "E"), ".model BC547B NPN(IS=2.39f BF=290 VAF=63 RB=10 RC=1 CJC=3.5p CJE=11p TF=0.5n)", "European NPN 45V 100mA"),
    _m("BC548B", "BJT_NPN", ("C", "B", "E"), ".model BC548B NPN(IS=2.39f BF=290 VAF=63 RB=10 RC=1 CJC=3.5p CJE=11p TF=0.5n)", "European NPN 30V 100mA"),
    _m("BC337", "BJT_NPN", ("C", "B", "E"), ".model BC337 NPN(IS=1e-13 BF=250 VAF=80 RB=5 RC=0.5 CJC=15p CJE=40p TF=0.6n)", "Medium-power NPN 45V 800mA"),
    _m("S8050", "BJT_NPN", ("C", "B", "E"), ".model S8050 NPN(IS=5e-14 BF=220 VAF=60 RB=5 RC=0.5 CJC=12p CJE=35p TF=0.6n)", "NPN 25V 700mA"),
    _m("BD139", "BJT_NPN", ("C", "B", "E"), ".model BD139 NPN(IS=1e-12 BF=120 VAF=100 RB=2 RC=0.2 CJC=30p CJE=80p TF=1n)", "Power driver NPN 80V 1.5A"),
    _m("TIP31C", "BJT_NPN", ("C", "B", "E"), ".model TIP31C NPN(IS=5e-12 BF=80 VAF=100 RB=1 RC=0.1 CJC=60p CJE=150p TF=2n)", "Power NPN 100V 3A"),
    _m("TIP41C", "BJT_NPN", ("C", "B", "E"), ".model TIP41C NPN(IS=1e-11 BF=75 VAF=100 RB=0.8 RC=0.08 CJC=90p CJE=200p TF=3n)", "Power NPN 100V 6A"),
    _m("2N3055", "BJT_NPN", ("C", "B", "E"), ".model 2N3055 NPN(IS=5e-11 BF=50 VAF=80 RB=0.5 RC=0.05 CJC=200p CJE=500p TF=10n)", "Classic power NPN 60V 15A"),
    _m("TIP122", "BJT_NPN", ("C", "B", "E"), ".model TIP122 NPN(IS=1e-12 BF=1500 VAF=100 RB=5 RC=0.2 NF=1.8 CJC=100p TF=5n)", "NPN Darlington 100V 5A"),
    _m("2N2907", "BJT_PNP", ("C", "B", "E"), ".model 2N2907 PNP(IS=1e-14 BF=200 VAF=100 RB=10 RC=1 CJC=8p CJE=25p TF=0.4n)", "General purpose PNP 60V 600mA"),
    _m("2N3906", "BJT_PNP", ("C", "B", "E"), ".model 2N3906 PNP(IS=1.41f BF=200 VAF=60 RB=10 RC=1 CJC=4.5p CJE=8p TF=0.4n)", "Small-signal PNP 40V 200mA"),
    _m("BC557B", "BJT_PNP", ("C", "B", "E"), ".model BC557B PNP(IS=2e-15 BF=260 VAF=50 RB=10 RC=1 CJC=4.5p CJE=12p TF=0.5n)", "European PNP 45V 100mA"),
    _m("BC558B", "BJT_PNP", ("C", "B", "E"), ".model BC558B PNP(IS=2e-15 BF=260 VAF=50 RB=10 RC=1 CJC=4.5p CJE=12p TF=0.5n)", "European PNP 30V 100mA"),
    _m("BC327", "BJT_PNP", ("C", "B", "E"), ".model BC327 PNP(IS=1e-13 BF=220 VAF=60 RB=5 RC=0.5 CJC=18p CJE=45p TF=0.6n)", "Medium-power PNP 45V 800mA"),
    _m("S8550", "BJT_PNP", ("C", "B", "E"), ".model S8550 PNP(IS=5e-14 BF=200 VAF=50 RB=5 RC=0.5 CJC=15p CJE=40p TF=0.6n)", "PNP 25V 700mA"),
    _m("BD140", "BJT_PNP", ("C", "B", "E"), ".model BD140 PNP(IS=1e-12 BF=100 VAF=80 RB=2 RC=0.2 CJC=35p CJE=90p TF=1n)", "Power driver PNP 80V 1.5A"),
    _m("TIP32C", "BJT_PNP", ("C", "B", "E"), ".model TIP32C PNP(IS=5e-12 BF=75 VAF=80 RB=1 RC=0.1 CJC=70p CJE=160p TF=2n)", "Power PNP 100V 3A"),
    _m("TIP42C", "BJT_PNP", ("C", "B", "E"), ".model TIP42C PNP(IS=1e-11 BF=70 VAF=80 RB=0.8 RC=0.08 CJC=100p CJE=220p TF=3n)", "Power PNP 100V 6A"),
    _m("MJ2955", "BJT_PNP", ("C", "B", "E"), ".model MJ2955 PNP(IS=5e-11 BF=45 VAF=70 RB=0.5 RC=0.05 CJC=220p CJE=520p TF=12n)", "Complement to 2N3055 60V 15A"),
    _m("TIP127", "BJT_PNP", ("C", "B", "E"), ".model TIP127 PNP(IS=1e-12 BF=1400 VAF=80 RB=5 RC=0.2 NF=1.8 CJC=110p TF=5n)", "PNP Darlington 100V 5A"),

    # --- MOSFETs, JFETs, IGBT & Thyristors (24) ---
    _m("2N7000", "MOSFET_N", ("D", "G", "S", "B"), ".model 2N7000 NMOS(LEVEL=1 VTO=2.0 KP=0.15 LAMBDA=0.01 RD=1.5)", "Small-signal NMOS 60V 200mA"),
    _m("2N7002", "MOSFET_N", ("D", "G", "S", "B"), ".model 2N7002 NMOS(LEVEL=1 VTO=2.0 KP=0.14 LAMBDA=0.01 RD=2.0)", "SMD small-signal NMOS 60V"),
    _m("BS170", "MOSFET_N", ("D", "G", "S", "B"), ".model BS170 NMOS(LEVEL=1 VTO=2.1 KP=0.25 LAMBDA=0.01 RD=1.2)", "Small-signal NMOS 60V 500mA"),
    _m("AO3400", "MOSFET_N", ("D", "G", "S", "B"), ".model AO3400 NMOS(LEVEL=1 VTO=1.1 KP=25 LAMBDA=0.01 RD=0.025)", "Logic-level SMD NMOS 30V 5.8A"),
    _m("SI2302", "MOSFET_N", ("D", "G", "S", "B"), ".model SI2302 NMOS(LEVEL=1 VTO=0.9 KP=15 LAMBDA=0.01 RD=0.05)", "Logic-level SMD NMOS 20V 2.5A"),
    _m("IRF540N", "MOSFET_N", ("D", "G", "S", "B"), ".model IRF540N NMOS(LEVEL=1 VTO=3.2 KP=20 LAMBDA=0.01 RD=0.044)", "Power NMOS 100V 33A"),
    _m("IRFZ44N", "MOSFET_N", ("D", "G", "S", "B"), ".model IRFZ44N NMOS(LEVEL=1 VTO=3.0 KP=35 LAMBDA=0.01 RD=0.018)", "Power NMOS 55V 49A"),
    _m("IRLZ44N", "MOSFET_N", ("D", "G", "S", "B"), ".model IRLZ44N NMOS(LEVEL=1 VTO=1.6 KP=35 LAMBDA=0.01 RD=0.022)", "Logic-level power NMOS 55V 47A"),
    _m("IRF3205", "MOSFET_N", ("D", "G", "S", "B"), ".model IRF3205 NMOS(LEVEL=1 VTO=3.0 KP=60 LAMBDA=0.01 RD=0.008)", "High-current NMOS 55V 110A"),
    _m("IRF840", "MOSFET_N", ("D", "G", "S", "B"), ".model IRF840 NMOS(LEVEL=1 VTO=3.2 KP=8 LAMBDA=0.01 RD=0.85)", "High-voltage NMOS 500V 8A"),
    _m("STP55NF06", "MOSFET_N", ("D", "G", "S", "B"), ".model STP55NF06 NMOS(LEVEL=1 VTO=2.8 KP=40 LAMBDA=0.01 RD=0.018)", "ST Power NMOS 60V 50A"),
    _m("BS250", "MOSFET_P", ("D", "G", "S", "B"), ".model BS250 PMOS(LEVEL=1 VTO=-2.0 KP=0.10 LAMBDA=0.01 RD=3.0)", "Small-signal PMOS -45V 180mA"),
    _m("AO3401", "MOSFET_P", ("D", "G", "S", "B"), ".model AO3401 PMOS(LEVEL=1 VTO=-1.0 KP=18 LAMBDA=0.01 RD=0.05)", "Logic-level SMD PMOS -30V 4A"),
    _m("IRF9540N", "MOSFET_P", ("D", "G", "S", "B"), ".model IRF9540N PMOS(LEVEL=1 VTO=-3.2 KP=12 LAMBDA=0.01 RD=0.117)", "Power PMOS -100V 23A"),
    _m("IRF4905", "MOSFET_P", ("D", "G", "S", "B"), ".model IRF4905 PMOS(LEVEL=1 VTO=-3.0 KP=30 LAMBDA=0.01 RD=0.02)", "High-current PMOS -55V 74A"),
    _m("2N5457", "JFET", ("D", "G", "S"), ".model 2N5457 NJF(VTO=-1.5 BETA=1.3m LAMBDA=0.002 RD=10 RS=10 CGS=2.2p CGD=2.2p)", "N-channel JFET"),
    _m("J201", "JFET", ("D", "G", "S"), ".model J201 NJF(VTO=-0.8 BETA=1.2m LAMBDA=0.002 RD=10 RS=10 CGS=3p CGD=2p)", "Low-noise audio N-JFET"),
    _m("MPF102", "JFET", ("D", "G", "S"), ".model MPF102 NJF(VTO=-3.0 BETA=1.0m LAMBDA=0.003 RD=5 RS=5 CGS=2p CGD=1.5p)", "RF N-channel JFET"),
    _m("2N5460", "JFET", ("D", "G", "S"), ".model 2N5460 PJF(VTO=-2.0 BETA=0.8m LAMBDA=0.003 RD=10 RS=10 CGS=3p CGD=2p)", "P-channel JFET"),
    _s("IRG4BC20U", "IGBT", ("C", "G", "E"),
       ".subckt IRG4BC20U c g e\nM1 d g e e MIGBT\nD1 c d DIGBT\n.model MIGBT NMOS(LEVEL=1 VTO=4.2 KP=25 RD=0.08)\n.model DIGBT D(IS=1e-11 N=1.5 RS=0.05)\n.ends IRG4BC20U",
       "600V 13A UltraFast IGBT"),
    _s("2N5060", "Thyristors", ("A", "G", "K"),
       ".subckt 2N5060 a g k\nQ1 p n a QPNPs\nQ2 n g k QNPNs\nRgk g k 1k\nRsh p n 100k\n.model QPNPs PNP(BF=20)\n.model QNPNs NPN(BF=50)\n.ends 2N5060",
       "Sensitive-gate SCR 30V 0.8A"),
    _s("BT151", "Thyristors", ("A", "G", "K"),
       ".subckt BT151 a g k\nQ1 p n a QPNPt\nQ2 n g k QNPNt\nRgk g k 500\n.model QPNPt PNP(BF=15)\n.model QNPNt NPN(BF=40)\n.ends BT151",
       "Power SCR 500V 12A"),
    _s("BT136", "Thyristors", ("MT1", "MT2", "G"),
       ".subckt BT136 mt1 mt2 g\nRgk g mt1 500\nBtriac mt2 mt1 I = (V(mt2,mt1)/0.2)*0.5*(1+tanh(20*(abs(V(g,mt1))-0.8)))\nRoff mt2 mt1 10Meg\n.ends BT136",
       "600V 4A TRIAC"),
    _s("DB3", "Thyristors", ("A1", "A2"),
       ".subckt DB3 a1 a2\nBdiac a1 a2 I = (V(a1,a2)/50)*0.5*(1+tanh(2*(abs(V(a1,a2))-32)))\nRleak a1 a2 10Meg\n.ends DB3",
       "32V Bidirectional Trigger DIAC"),

    # --- Op-Amps & Comparators (14) ---
    _opamp_subckt("LM741", "2e5", "2Meg", "75", "1.5", "Classic general-purpose op-amp"),
    _opamp_subckt("LM358", "1e5", "2Meg", "50", "1.2", "Dual single-supply op-amp"),
    _opamp_subckt("LM324", "1e5", "2Meg", "50", "1.2", "Quad single-supply op-amp"),
    _opamp_subckt("TL072", "2e5", "1e12", "100", "1.5", "Low-noise JFET-input dual op-amp"),
    _opamp_subckt("TL082", "2e5", "1e12", "100", "1.5", "JFET-input dual op-amp"),
    _opamp_subckt("TL074", "2e5", "1e12", "100", "1.5", "Low-noise JFET-input quad op-amp"),
    _opamp_subckt("NE5532", "1e5", "300k", "30", "1.5", "Low-noise audio dual op-amp"),
    _opamp_subckt("OP07", "4e5", "50Meg", "60", "1.5", "Ultralow offset precision op-amp"),
    _opamp_subckt("MCP6002", "1e5", "1e12", "80", "0.05", "Rail-to-rail 1MHz CMOS op-amp"),
    _opamp_subckt("OPA2134", "3e5", "1e12", "40", "1.2", "High-performance audio FET op-amp"),
    _opamp_subckt("AD822", "2e5", "1e12", "60", "0.1", "Rail-to-rail JFET dual op-amp"),
    _comp_subckt("LM393", "Dual voltage comparator"),
    _comp_subckt("LM339", "Quad voltage comparator"),
    _comp_subckt("LM311", "High-speed voltage comparator"),

    # --- Voltage Regulators & References (10) ---
    _reg_subckt("LM7805", 5.0, 2.0, "5V 1A positive linear regulator"),
    _reg_subckt("LM7809", 9.0, 2.0, "9V 1A positive linear regulator"),
    _reg_subckt("LM7812", 12.0, 2.0, "12V 1A positive linear regulator"),
    _reg_subckt("LM7815", 15.0, 2.0, "15V 1A positive linear regulator"),
    _reg_subckt("LM78L05", 5.0, 1.7, "5V 100mA linear regulator"),
    _reg_subckt("AMS1117_3V3", 3.3, 1.1, "3.3V 1A LDO voltage regulator"),
    _reg_subckt("AMS1117_5V0", 5.0, 1.1, "5.0V 1A LDO voltage regulator"),
    _reg_subckt("MCP1700_3V3", 3.3, 0.2, "3.3V 250mA ultra-low-Iq LDO"),
    _s("LM317", "Voltage Regulators", ("IN", "ADJ", "OUT"),
       ".subckt LM317 vin adj vout\nBreg o adj V = min(1.25, max(V(vin,adj)-1.5, 0))\nRout o vout 0.05\nRbias vin adj 20k\n.ends LM317",
       "Adjustable positive regulator (Vref=1.25V)"),
    _s("TL431", "Voltage Regulators", ("K", "REF", "A"),
       ".subckt TL431 k ref a\nRref ref a 1Meg\nBshunt k a I = max(0, 0.1*tanh(50*(V(ref,a)-2.495)))\nRleak k a 100k\n.ends TL431",
       "2.495V programmable shunt voltage reference"),

    # --- Optocouplers & Drivers (6) ---
    _s("PC817", "Optocouplers", ("A", "K", "C", "E"),
       ".subckt PC817 a k c e\nDled a km DOPT\nVs km k 0\nBpt c e I = 1.0*max(I(Vs),0)*tanh(max(V(c,e),0)/0.2)\nRce c e 10Meg\n.model DOPT D(IS=1e-18 N=1.8 RS=5)\n.ends PC817",
       "Sharp PC817 phototransistor optocoupler (CTR=100%)"),
    _s("4N25", "Optocouplers", ("A", "K", "C", "E"),
       ".subckt 4N25 a k c e\nDled a km DOPT2\nVs km k 0\nBpt c e I = 0.5*max(I(Vs),0)*tanh(max(V(c,e),0)/0.2)\nRce c e 10Meg\n.model DOPT2 D(IS=1e-18 N=1.8 RS=5)\n.ends 4N25",
       "4N25 general purpose optocoupler (CTR=50%)"),
    _s("4N35", "Optocouplers", ("A", "K", "C", "E"),
       ".subckt 4N35 a k c e\nDled a km DOPT3\nVs km k 0\nBpt c e I = 1.0*max(I(Vs),0)*tanh(max(V(c,e),0)/0.2)\nRce c e 10Meg\n.model DOPT3 D(IS=1e-18 N=1.8 RS=5)\n.ends 4N35",
       "4N35 high-CTR optocoupler (CTR=100%)"),
    _s("MOC3021", "Optocouplers", ("A", "K", "MT1", "MT2"),
       ".subckt MOC3021 a k mt1 mt2\nDled a km DOPT4\nVs km k 0\nBtri mt1 mt2 I = (V(mt1,mt2)/10)*0.5*(1+tanh(200*(I(Vs)-5m)))\nRoff mt1 mt2 10Meg\n.model DOPT4 D(IS=1e-18 N=1.8 RS=5)\n.ends MOC3021",
       "Random-phase TRIAC driver optocoupler"),
    _s("ULN2003_CH", "Drivers", ("IN", "OUT", "GND"),
       ".subckt ULN2003_CH inp out gnd\nRin inp gnd 10k\nBsink out gnd I = 0.5*max(0, tanh(5*(V(inp,gnd)-1.4)))*tanh(max(V(out,gnd),0)/0.4)\nRoff out gnd 10Meg\n.ends ULN2003_CH",
       "One channel of ULN2003 50V 500mA Darlington sink array"),
    _s("L293D_HALF", "Drivers", ("IN", "EN", "OUT", "VS", "GND"),
       ".subckt L293D_HALF inp en out vs gnd\nRin inp gnd 100k\nRen en gnd 100k\nBo o gnd V = 0.5*(1+tanh(20*(V(en,gnd)-2)))*0.5*(1+tanh(20*(V(inp,gnd)-2)))*max(V(vs,gnd)-1.2,0)\nRo o out 2\n.ends L293D_HALF",
       "Half-bridge channel of L293D motor driver"),

    # --- 74HC / CD4000 Digital Logic Gates (14) ---
    _gate2_subckt("74HC00", "1 - (0.5*(1+tanh(10*(V(a)-2.5))))*(0.5*(1+tanh(10*(V(b)-2.5))))", "Quad 2-input NAND gate"),
    _gate2_subckt("74HC02", "1 - max(0.5*(1+tanh(10*(V(a)-2.5))), 0.5*(1+tanh(10*(V(b)-2.5))))", "Quad 2-input NOR gate"),
    _s("74HC04", "Digital Logic", ("A", "Y"),
       ".subckt 74HC04 a y\nRa a 0 10Meg\nBg o 0 V = 5.0*(1 - 0.5*(1+tanh(10*(V(a)-2.5))))\nRo o y 50\n.ends 74HC04",
       "Hex inverter"),
    _gate2_subckt("74HC08", "(0.5*(1+tanh(10*(V(a)-2.5))))*(0.5*(1+tanh(10*(V(b)-2.5))))", "Quad 2-input AND gate"),
    _s("74HC14", "Digital Logic", ("A", "Y"),
       ".subckt 74HC14 a y\nRa a 0 10Meg\nBg o 0 V = 5.0*(1 - 0.5*(1+tanh(20*(V(a)-2.5))))\nRo o y 50\n.ends 74HC14",
       "Hex Schmitt-trigger inverter"),
    _gate2_subckt("74HC32", "max(0.5*(1+tanh(10*(V(a)-2.5))), 0.5*(1+tanh(10*(V(b)-2.5))))", "Quad 2-input OR gate"),
    _gate2_subckt("74HC86", "abs(0.5*(1+tanh(10*(V(a)-2.5))) - 0.5*(1+tanh(10*(V(b)-2.5))))", "Quad 2-input XOR gate"),
    _gate2_subckt("CD4011", "1 - (0.5*(1+tanh(10*(V(a)-2.5))))*(0.5*(1+tanh(10*(V(b)-2.5))))", "CMOS 2-input NAND gate"),
    _gate2_subckt("CD4001", "1 - max(0.5*(1+tanh(10*(V(a)-2.5))), 0.5*(1+tanh(10*(V(b)-2.5))))", "CMOS 2-input NOR gate"),
    _gate2_subckt("CD4070", "abs(0.5*(1+tanh(10*(V(a)-2.5))) - 0.5*(1+tanh(10*(V(b)-2.5))))", "CMOS 2-input XOR gate"),
    _gate2_subckt("CD4071", "max(0.5*(1+tanh(10*(V(a)-2.5))), 0.5*(1+tanh(10*(V(b)-2.5))))", "CMOS 2-input OR gate"),
    _gate2_subckt("CD4081", "(0.5*(1+tanh(10*(V(a)-2.5))))*(0.5*(1+tanh(10*(V(b)-2.5))))", "CMOS 2-input AND gate"),
    _s("CD4066_SW", "Digital Logic", ("IN", "OUT", "CTRL"),
       ".subckt CD4066_SW inp out ctrl\nRc ctrl 0 10Meg\nS1 inp out ctrl 0 SW4066\n.model SW4066 SW(VT=2.5 VH=0.2 RON=80 ROFF=1G)\n.ends CD4066_SW",
       "CMOS quad bilateral analog switch"),
    _s("NE555_BEH", "Timers", ("GND", "TRIG", "OUT", "RESET", "CTRL", "THR", "DIS", "VCC"),
       ".subckt NE555_BEH gnd trig out reset ctrl thr dis vcc\nR1 vcc ctrl 5k\nR2 ctrl tdiv 5k\nR3 tdiv gnd 5k\n"
       "Bout o gnd V = max(V(vcc,gnd)-1.2,0)*0.5*(1+tanh(20*(V(tdiv,trig))))*0.5*(1+tanh(20*(V(reset,gnd)-0.7)))\n"
       "Ro o out 50\nRdis dis gnd 10Meg\n.ends NE555_BEH",
       "Behavioral 555 timer macro-model"),

    # --- Vacuum Tubes / Audio Valves (2) ---
    _s("12AX7", "Valves", ("P", "G", "K"),
       ".subckt 12AX7 p g k\n* Simplified Koren triode model (mu=100, Ip~1mA @ Vp=150V, Vg=-1V)\nRgk g k 10Meg\n"
       "Bp p k I = 4.0e-4 * pow(max(0, V(p,k)/100 + V(g,k) + 0.5), 1.5)\nRpk p k 10Meg\n.ends 12AX7",
       "Dual audio triode vacuum tube (ECC83 / 12AX7)"),
    _s("EL34", "Valves", ("P", "G2", "G1", "K"),
       ".subckt EL34 p g2 g1 k\nRg1 g1 k 10Meg\nRg2 g2 k 100k\n"
       "Bp p k I = 2.5e-4 * pow(max(0, V(g2,k)/11 + V(g1,k) + 2), 1.5) * tanh(max(V(p,k),0)/25)\nRpk p k 10Meg\n.ends EL34",
       "Power pentode audio vacuum tube (EL34)"),
]

SPICE_LIBRARY: dict[str, SpiceModelEntry] = {e.name: e for e in _ENTRIES}


def get_model(name: str) -> SpiceModelEntry:
    key = name.strip().upper()
    for k, v in SPICE_LIBRARY.items():
        if k.upper() == key:
            return v
    raise KeyError(f"unknown SPICE library model {name!r}")


def search_models(query: str = "", category: str = "") -> list[SpiceModelEntry]:
    q = query.strip().casefold()
    c = category.strip().casefold()
    return [
        e for e in SPICE_LIBRARY.values()
        if (not c or e.category.casefold() == c)
        and (not q or q in e.name.casefold() or q in e.description.casefold() or q in e.category.casefold())
    ]


def categories() -> list[str]:
    return sorted({e.category for e in SPICE_LIBRARY.values()})
