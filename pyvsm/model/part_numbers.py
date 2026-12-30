"""Analog parts by part number: the data-sheet figures that their SPICE models are fitted to.

The figures are typical (or, where a data sheet has no typical value, limit) values at 25 C as the
makers publish them, rounded; `pyvsm.netlist.analog_library` computes the model parameters from them.
No vendor or third-party model is copied. Units are V, A, ohm, F, Hz, s unless a field says otherwise.
"""

from __future__ import annotations

p, n, u, m, k, meg = 1e-12, 1e-9, 1e-6, 1e-3, 1e3, 1e6


def _rows(fields: str, table: str) -> dict[str, dict]:
    """One part per line: name | the values of `fields` | description."""
    names, out = fields.split(), {}
    scale = {"p": p, "n": n, "u": u, "m": m, "k": k, "M": meg}
    for line in table.strip().splitlines():
        name, values, text = (s.strip() for s in line.split("|"))
        row = {"text": text}
        for field, value in zip(names, values.split(), strict=True):
            try:
                row[field] = float(value[:-1]) * scale[value[-1]] if value[-1] in scale else float(value)
            except ValueError:
                row[field] = value
        out[name] = row
    return out


# Forward voltage v1 at i1 and v2 at i2, series resistance, junction capacitance, reverse recovery time, reverse voltage.
DIODES = _rows("i1 v1 i2 v2 rs cj trr vr", """
1N4001 | 0.1 0.80 1 0.95 0.08 15p 2u 50 | rectifier 1 A 50 V
1N4004 | 0.1 0.80 1 0.95 0.08 15p 2u 400 | rectifier 1 A 400 V
1N4007 | 0.1 0.80 1 0.95 0.08 15p 2u 1000 | rectifier 1 A 1000 V
1N5401 | 0.3 0.78 3 0.95 0.03 30p 2u 100 | rectifier 3 A 100 V
1N5408 | 0.3 0.78 3 0.95 0.03 30p 2u 1000 | rectifier 3 A 1000 V
1N914 | 1m 0.62 10m 0.72 0.6 2p 4n 100 | small signal switching
BAV21 | 1m 0.66 100m 0.95 0.6 1.5p 50n 250 | small signal 250 V
UF4007 | 0.1 1.05 1 1.35 0.15 17p 75n 1000 | ultrafast rectifier
FR107 | 0.1 0.90 1 1.15 0.1 15p 250n 1000 | fast recovery rectifier
""")
SCHOTTKY = _rows("i1 v1 i2 v2 rs cj trr vr", """
1N5817 | 0.1 0.30 1 0.45 0.07 110p 0 20 | Schottky 1 A 20 V
1N5822 | 0.3 0.34 3 0.52 0.035 350p 0 40 | Schottky 3 A 40 V
BAT54 | 1m 0.29 30m 0.45 2 10p 0 30 | small signal Schottky 30 V
BAT85 | 1m 0.30 30m 0.50 3 10p 0 30 | small signal Schottky 30 V
SS14 | 0.1 0.35 1 0.50 0.08 80p 0 40 | SMD Schottky 1 A 40 V
MBR20100 | 1 0.65 10 0.80 0.012 500p 0 100 | Schottky 20 A 100 V
""")
# Zener voltage at the test current iz, differential resistance there.
ZENERS = _rows("vz iz rz", """
1N4728A | 3.3 76m 10 | 1 W Zener 3.3 V
1N4732A | 4.7 53m 8 | 1 W Zener 4.7 V
1N4733A | 5.1 49m 7 | 1 W Zener 5.1 V
1N4734A | 5.6 45m 5 | 1 W Zener 5.6 V
1N4735A | 6.2 41m 2 | 1 W Zener 6.2 V
1N4737A | 7.5 34m 4 | 1 W Zener 7.5 V
1N4739A | 9.1 28m 5 | 1 W Zener 9.1 V
1N4742A | 12 21m 9 | 1 W Zener 12 V
1N4744A | 15 17m 14 | 1 W Zener 15 V
1N4749A | 24 10.5m 25 | 1 W Zener 24 V
BZX55C2V4 | 2.4 5m 85 | 0.5 W Zener 2.4 V
BZX55C3V3 | 3.3 5m 85 | 0.5 W Zener 3.3 V
BZX55C5V1 | 5.1 5m 35 | 0.5 W Zener 5.1 V
BZX55C10 | 10 5m 15 | 0.5 W Zener 10 V
""")
# Forward voltage at 20 mA; the colour is how the part is drawn.
LEDS = _rows("vf colour", """
red | 2.0 #ff3b30 | standard red LED
orange | 2.05 #ff9500 | standard orange LED
yellow | 2.1 #ffd60a | standard yellow LED
green | 2.2 #34c759 | standard green LED
pure_green | 3.1 #00e676 | InGaN green LED
blue | 3.1 #2f80ff | blue LED
white | 3.1 #f4f7ff | white LED
infrared | 1.35 #7a1f2b | infrared LED 940 nm (TSAL6200)
ultraviolet | 3.4 #8a4dff | UV LED 395 nm
""")

# Polarity, typical hFE, VCE(sat) at ic with ib = ic/10, transition frequency, output and input capacitance, VBE(on) at ic, max VCE.
BJTS = _rows("type hfe vcesat ic ft cob cib vbe vceo", """
2N2222A | NPN 200 0.3 150m 300M 8p 25p 0.75 40 | general purpose 600 mA
2N3904 | NPN 200 0.2 50m 300M 4p 8p 0.75 40 | general purpose 200 mA
2N5551 | NPN 120 0.15 10m 100M 6p 20p 0.68 160 | high voltage 160 V
BC547B | NPN 290 0.2 100m 300M 4p 9p 0.70 45 | low noise small signal
BC337-40 | NPN 400 0.3 500m 100M 12p 40p 0.90 45 | 800 mA driver
BC846B | NPN 290 0.2 100m 300M 4p 9p 0.70 65 | SMD small signal
S8050 | NPN 200 0.3 500m 150M 9p 40p 0.90 25 | 500 mA driver
BD135 | NPN 100 0.25 500m 190M 12p 70p 0.85 45 | 1.5 A medium power
BD139 | NPN 100 0.25 500m 190M 12p 70p 0.85 80 | 1.5 A medium power
TIP31C | NPN 50 0.5 3 3M 100p 500p 1.3 100 | 3 A power
2N3055 | NPN 45 1.0 4 1M 300p 800p 1.2 60 | 15 A power
2N2907A | PNP 200 0.4 150m 200M 8p 30p 0.75 60 | general purpose 600 mA
2N3906 | PNP 180 0.25 50m 250M 4.5p 10p 0.75 40 | general purpose 200 mA
2N5401 | PNP 120 0.2 10m 100M 6p 20p 0.68 150 | high voltage 150 V
BC557B | PNP 290 0.3 100m 150M 6p 10p 0.70 45 | low noise small signal
BC327-40 | PNP 400 0.4 500m 80M 17p 60p 0.90 45 | 800 mA driver
BC856B | PNP 290 0.3 100m 150M 6p 10p 0.70 65 | SMD small signal
S8550 | PNP 200 0.35 500m 150M 15p 50p 0.90 25 | 500 mA driver
BD136 | PNP 100 0.3 500m 160M 20p 90p 0.85 45 | 1.5 A medium power
BD140 | PNP 100 0.3 500m 160M 20p 90p 0.85 80 | 1.5 A medium power
TIP32C | PNP 50 0.5 3 3M 150p 500p 1.3 100 | 3 A power
MJ2955 | PNP 45 1.1 4 2.5M 400p 900p 1.2 60 | 15 A power
""")
# Darlington transistors: polarity, total hFE, VCE(sat) at ic, max VCE.
DARLINGTONS = _rows("type hfe vcesat ic vceo", """
TIP120 | NPN 2500 1.2 3 60 | Darlington 5 A 60 V
TIP122 | NPN 2500 1.2 3 100 | Darlington 5 A 100 V
TIP125 | PNP 2500 1.2 3 60 | Darlington 5 A 60 V
TIP127 | PNP 2500 1.2 3 100 | Darlington 5 A 100 V
MPSA14 | NPN 20000 0.9 100m 30 | small Darlington
""")
# Channel, gate threshold, RDS(on) at vgs, input and reverse transfer capacitance, max VDS.
MOSFETS = _rows("type vth rds vgs ciss crss vds", """
2N7000 | N 2.1 1.8 10 20p 4p 60 | small signal 200 mA
BS170 | N 2.1 1.2 10 24p 4p 60 | small signal 500 mA
BSS138 | N 1.3 1.6 10 27p 6p 50 | logic level 220 mA
AO3400 | N 1.0 22m 10 630p 50p 30 | logic level 5.8 A
IRLZ44N | N 1.6 22m 10 1700p 150p 55 | logic level power 47 A
FQP30N06L | N 1.8 27m 10 800p 70p 60 | logic level power 32 A
STP16NF06 | N 3.0 80m 10 350p 30p 60 | power 16 A
IRF520 | N 3.0 0.20 10 360p 34p 100 | power 9.2 A
IRF530N | N 3.0 90m 10 920p 110p 100 | power 17 A
IRF540N | N 3.0 44m 10 1960p 40p 100 | power 33 A
IRFZ44N | N 3.0 17.5m 10 1470p 63p 55 | power 49 A
IRF840 | N 3.0 0.85 10 1300p 120p 500 | high voltage 8 A
BS250 | P -2.0 9 10 30p 5p 45 | small signal 230 mA
BSS84 | P -1.6 5 10 45p 7p 50 | small signal 130 mA
AO3401 | P -0.9 42m 10 930p 75p 30 | logic level 4 A
IRF9Z34N | P -3.0 0.10 10 620p 120p 55 | power 19 A
IRF9540N | P -3.0 0.117 10 1300p 240p 100 | power 23 A
""")
# Channel, IDSS, pinch-off voltage (magnitude), input and reverse transfer capacitance.
JFETS = _rows("type idss vp ciss crss", """
2N3819 | N 10m 3.0 3.5p 1.6p | RF amplifier
BF245A | N 4m 1.8 4p 1.1p | general purpose, IDSS group A
BF245B | N 10m 3.5 4p 1.1p | general purpose, IDSS group B
BF245C | N 17m 5.5 4p 1.1p | general purpose, IDSS group C
2N5457 | N 3m 1.5 4.5p 1.5p | general purpose
J201 | N 0.6m 0.8 4p 1p | low cut-off voltage
J310 | N 40m 4 4p 2p | VHF amplifier
2N5460 | P 3m 2.0 5p 1p | general purpose
J175 | P 30m 4.5 10p 5p | analog switch
""")
# Gate threshold, VCE(sat) at ic with 15 V on the gate, input capacitance, turn-off time, max VCE.
IGBTS = _rows("vth vcesat ic cies toff vces", """
IRG4PC40U | 4.5 1.72 20 2100p 200n 600 | 600 V 40 A ultrafast
STGP7NC60HD | 4.8 1.85 7 720p 150n 600 | 600 V 7 A with diode
FGA25N120 | 5.5 2.0 25 3200p 400n 1200 | 1200 V 25 A
""")
# Gate trigger current, holding current, on-state voltage at it, repetitive peak voltage.
SCRS = _rows("igt ih vt it vdrm", """
2N5064 | 30u 1m 1.2 0.8 200 | sensitive gate 0.8 A
MCR100-6 | 40u 2m 1.2 1 400 | sensitive gate 0.8 A
BT151-500R | 2m 7m 1.3 10 500 | 12 A thyristor
TIC106D | 60u 5m 1.3 5 400 | sensitive gate 5 A
2N6507 | 9m 18m 1.5 25 400 | 25 A thyristor
""")
TRIACS = _rows("igt ih vt it vdrm", """
BT136-600 | 11m 5m 1.3 4 600 | 4 A triac
BT139-600 | 15m 10m 1.3 16 600 | 16 A triac
BTA16-600B | 25m 25m 1.3 16 600 | 16 A insulated triac
MAC97A6 | 2m 2m 1.4 0.6 400 | 0.6 A logic triac
TIC206D | 4m 2m 1.4 4 400 | 4 A sensitive triac
""")
# Breakover voltage, holding current, on-state voltage after breakover.
DIACS = _rows("vbo ih von", """
DB3 | 32 1m 25 | 32 V trigger diac
DB4 | 40 1m 32 | 40 V trigger diac
""")

# Output voltage (of an adjustable part: the reference), dropout, current limit, quiescent current, what kind.
REGULATORS = _rows("kind vout dropout ilim iq", """
7805 | pos 5 2.0 2.2 5m | +5 V 1 A
7806 | pos 6 2.0 2.2 5m | +6 V 1 A
7808 | pos 8 2.0 2.2 5m | +8 V 1 A
7809 | pos 9 2.0 2.2 5m | +9 V 1 A
7812 | pos 12 2.0 2.2 5m | +12 V 1 A
7815 | pos 15 2.0 2.2 5m | +15 V 1 A
7824 | pos 24 2.0 2.2 5m | +24 V 1 A
78L05 | pos 5 1.7 0.14 3m | +5 V 100 mA
78L12 | pos 12 1.7 0.14 3m | +12 V 100 mA
7905 | neg 5 1.1 2.2 2m | -5 V 1 A
7912 | neg 12 1.1 2.2 2m | -12 V 1 A
7915 | neg 15 1.1 2.2 2m | -15 V 1 A
79L05 | neg 5 1.7 0.14 2m | -5 V 100 mA
LM317 | adj 1.25 2.0 2.2 50u | adjustable +1.25..37 V 1.5 A
LM317L | adj 1.25 2.0 0.2 50u | adjustable 100 mA
LM337 | nadj 1.25 2.0 2.2 65u | adjustable negative 1.5 A
LD1117V33 | pos 3.3 1.0 1.0 5m | +3.3 V LDO 800 mA
AMS1117-3.3 | pos 3.3 1.1 1.1 5m | +3.3 V LDO 1 A
AMS1117-5.0 | pos 5 1.1 1.1 5m | +5 V LDO 1 A
LM2940-5.0 | pos 5 0.5 1.6 10m | +5 V LDO 1 A
LP2950-5.0 | pos 5 0.38 0.16 75u | +5 V micropower LDO
MCP1700-3.3 | pos 3.3 0.18 0.25 1.6u | +3.3 V micropower LDO
HT7333 | pos 3.3 0.09 0.25 4u | +3.3 V low quiescent LDO
""")
# Reference voltage and dynamic resistance of adjustable shunt regulators.
SHUNTS = _rows("vref rz imax", """
TL431 | 2.495 0.2 100m | adjustable shunt regulator 2.5..36 V
TLV431 | 1.24 0.25 15m | low voltage adjustable shunt regulator
""")

# DC gain (V/V), gain-bandwidth, slew rate (V/s), offset, input bias current (negative: it leaves the input), input
# resistance, output resistance, how close the output gets to V+ and to V-, short circuit current, supply current per amplifier.
OPAMPS = _rows("aol gbw sr vos ib rin rout high low isc icc", """
LM741 | 200k 1M 0.5M 1m 80n 2M 75 1.0 1.0 25m 1.7m | general purpose, +-15 V
LM358 | 100k 1.1M 0.5M 2m -45n 10M 100 1.5 0.02 40m 0.35m | dual, single supply
LM324 | 100k 1.2M 0.5M 2m -45n 10M 100 1.5 0.02 40m 0.25m | quad, single supply
TL071 | 200k 3M 13M 3m 65p 1000000M 120 1.5 1.5 26m 1.4m | low noise JFET
TL072 | 200k 3M 13M 3m 65p 1000000M 120 1.5 1.5 26m 1.4m | dual low noise JFET
TL074 | 200k 3M 13M 3m 65p 1000000M 120 1.5 1.5 26m 1.4m | quad low noise JFET
TL081 | 200k 3M 13M 3m 30p 1000000M 120 1.5 1.5 26m 1.4m | JFET input
TL082 | 200k 3M 13M 3m 30p 1000000M 120 1.5 1.5 26m 1.4m | dual JFET input
TL084 | 200k 3M 13M 3m 30p 1000000M 120 1.5 1.5 26m 1.4m | quad JFET input
NE5532 | 100k 10M 9M 0.5m 200n 300k 50 1.5 1.5 38m 4m | dual low noise audio
NE5534 | 100k 10M 13M 0.5m 500n 100k 50 1.5 1.5 38m 4m | low noise audio
OP07 | 400k 0.6M 0.3M 60u 1.8n 30M 60 1.5 1.5 30m 2.5m | precision, low offset
OP27 | 1.8M 8M 2.8M 30u 15n 4M 70 1.5 1.5 30m 3m | precision, low noise
LF356 | 200k 5M 12M 3m 30p 1000000M 100 2.0 2.0 25m 5m | JFET input, fast
CA3140 | 100k 4.5M 9M 5m 10p 1500000M 60 2.2 0.15 40m 4m | MOSFET input
LM833 | 300k 15M 7M 0.3m 500n 1M 40 1.3 1.3 40m 2m | dual audio
OPA2134 | 1M 8M 20M 0.5m 5p 10000000M 10 1.2 1.2 40m 4m | dual audio JFET
MCP6001 | 400k 1M 0.6M 1m 1p 10000000M 200 0.025 0.025 23m 0.1m | rail to rail, 1.8..6 V
MCP601 | 300k 2.8M 2.3M 0.7m 1p 10000000M 100 0.025 0.02 22m 0.23m | rail to rail output
LMV358 | 100k 1M 1M 1.7m -15n 10M 100 0.1 0.1 40m 0.1m | dual low voltage, rail to rail output
TLV2372 | 300k 3M 2.4M 2m 1p 1000000M 100 0.07 0.07 40m 0.55m | rail to rail in and out
OPA340 | 1M 5.5M 6M 0.15m 0.2p 10000000M 60 0.005 0.005 50m 0.75m | rail to rail in and out
""")
# Output stage (oc: open collector to V-; pp: push-pull), response time, offset, VOL at 4 mA, supply current.
COMPARATORS = _rows("out tpd vos vol icc", """
LM311 | oc 200n 2m 0.23 5.1m | single, open collector
LM393 | oc 1.3u 2m 0.13 0.4m | dual, open collector
LM339 | oc 1.3u 2m 0.13 0.2m | quad, open collector
LM2903 | oc 1.3u 2m 0.13 0.4m | dual, open collector, automotive
TLV3201 | pp 40n 1m 0.1 40u | rail to rail, push-pull
MCP6541 | pp 4u 1.5m 0.2 1u | micropower, push-pull
""")
# Gain = g0 + rg_factor / RG.
INAMPS = _rows("g0 factor gbw sr head", """
AD620 | 1 49.4k 1M 1.2M 1.2 | instrumentation amplifier, G = 1 + 49.4k/RG
INA128 | 1 50k 1.3M 4M 1.2 | instrumentation amplifier, G = 1 + 50k/RG
INA126 | 5 80k 0.9M 0.4M 0.9 | micropower, G = 5 + 80k/RG
AD623 | 1 100k 0.8M 0.3M 0.2 | rail to rail, G = 1 + 100k/RG
""")
# W = (X1 - X2)(Y1 - Y2)/scale + Z.
MULTIPLIERS = _rows("scale bw head", """
AD633 | 10 1M 2.0 | analog multiplier, W = XY/10 V + Z
MPY634 | 10 10M 2.0 | wide band multiplier
""")
# Bipolar or CMOS, drop of a high output, resistance of a low output, supply current, delay.
TIMERS = _rows("type drop rlow icc tpd", """
NE555 | bipolar 1.4 10 3m 100n | bipolar timer
LM555 | bipolar 1.4 10 3m 100n | bipolar timer
SA555 | bipolar 1.4 10 3m 100n | bipolar timer, industrial range
NE556 | bipolar 1.4 10 3m 100n | one section of the dual timer
TLC555 | cmos 0.05 15 170u 80n | CMOS timer
ICM7555 | cmos 0.05 30 60u 100n | CMOS timer
LMC555 | cmos 0.05 20 100u 60n | CMOS timer, 3 MHz
""")
# Current transfer ratio (collector current / LED current).
OPTOCOUPLERS = _rows("ctr", """
4N25 | 0.5 | phototransistor, CTR 50 %
4N35 | 1.0 | phototransistor, CTR 100 %
PC817 | 1.2 | phototransistor, CTR 120 %
CNY17-3 | 1.5 | phototransistor, CTR 150 %
MCT6 | 0.6 | dual phototransistor, one channel
4N33 | 5.0 | photodarlington
""")
# Bridge rectifiers: the diode of one arm as above.
BRIDGES = _rows("i1 v1 i2 v2 rs cj vr", """
W10M | 0.1 0.80 1.5 1.0 0.07 15p 1000 | 1.5 A 1000 V
DB107 | 0.1 0.85 1 1.05 0.1 25p 1000 | 1 A 1000 V, DIL
KBP307 | 0.3 0.80 3 1.05 0.05 30p 1000 | 3 A 1000 V
KBPC3510 | 3 0.85 17.5 1.1 0.008 200p 1000 | 35 A 1000 V
""")
# Coil resistance, pull-in and drop-out voltage, coil inductance, operate time.
RELAYS = _rows("contacts coil pull drop l time", """
SRD-05VDC | SPDT 70 3.75 0.5 80m 7m | 5 V coil, 10 A contact
SRD-12VDC | SPDT 400 9.0 1.2 450m 7m | 12 V coil, 10 A contact
G5V-1-5V | SPDT 167 4.0 0.5 0.15 5m | 5 V signal relay
G5V-2-5V | DPDT 50 3.75 0.5 60m 7m | 5 V coil, two changeovers
G5V-2-12V | DPDT 288 9.0 1.2 0.35 7m | 12 V coil, two changeovers
G2R-24V | SPDT 1100 16.8 3.6 3.2 8m | 24 V coil power relay
REED-5V-NO | SPST-NO 500 3.5 0.8 20m 0.5m | 5 V reed relay, normally open
REED-5V-NC | SPST-NC 500 3.5 0.8 20m 0.5m | 5 V reed relay, normally closed
""")
LAMPS = _rows("volts watts", """
6V-0.3A | 6 1.8 | torch bulb
12V-2W | 12 2 | indicator bulb
12V-5W | 12 5 | automotive bulb
12V-21W | 12 21 | automotive bulb
24V-5W | 24 5 | indicator bulb
230V-40W | 230 40 | mains filament lamp
230V-100W | 230 100 | mains filament lamp
""")
# Rated current and melting integral of fuses.
FUSES = _rows("amps i2t", """
F100mA | 0.1 0.01 | quick blow 100 mA
F250mA | 0.25 0.08 | quick blow 250 mA
F500mA | 0.5 0.4 | quick blow 500 mA
F1A | 1 1.6 | quick blow 1 A
F2A | 2 8 | quick blow 2 A
F5A | 5 60 | quick blow 5 A
T1A | 1 8 | time lag 1 A
T3.15A | 3.15 100 | time lag 3.15 A
""")
# Voltage at 1 mA.
VARISTORS = _rows("v1ma", """
S05K11 | 18 | 11 Vrms varistor
S07K25 | 39 | 25 Vrms varistor
S10K130 | 205 | 130 Vrms varistor
S14K275 | 430 | 275 Vrms varistor
""")
# NTC: resistance at 25 C and B constant.
NTCS = _rows("r25 beta", """
NTC-1k | 1k 3500 | NTC 1 kohm, B 3500
NTC-10k | 10k 3950 | NTC 10 kohm, B 3950
NTC-100k | 100k 3950 | NTC 100 kohm, B 3950
MF52-10k | 10k 3435 | NTC bead 10 kohm, B 3435
""")
# PTC: resistance at the temperature `at`, then either a linear coefficient (curie 0) or a switching temperature.
PTCS = _rows("ohms at alpha curie", """
PT100 | 100 0 0.00385 0 | platinum thermometer 100 ohm
PT1000 | 1k 0 0.00385 0 | platinum thermometer 1 kohm
KTY81-110 | 1k 25 0.0079 0 | silicon temperature sensor
PTC-60 | 100 25 0.005 60 | switching PTC, 60 C
PTC-90 | 50 25 0.005 90 | switching PTC, 90 C
""")
# Series resistance, motional capacitance and parallel capacitance of quartz crystals.
CRYSTALS = _rows("freq esr c1 c0", """
32.768kHz | 32768 35k 0.0035p 1.1p | watch crystal
1MHz | 1M 250 0.012p 4p | quartz crystal
4MHz | 4M 80 0.015p 4p | quartz crystal
8MHz | 8M 50 0.018p 5p | quartz crystal
11.0592MHz | 11.0592M 40 0.018p 5p | quartz crystal for UARTs
12MHz | 12M 40 0.018p 5p | quartz crystal
16MHz | 16M 30 0.018p 5p | quartz crystal
20MHz | 20M 30 0.018p 5p | quartz crystal
""")

# Darlington sink drivers: channels, series resistor at each input.
DRIVER_ARRAYS = _rows("channels rin", """
ULN2003A | 7 2.7k | 7 Darlington drivers 500 mA with clamp diodes
ULN2803A | 8 2.7k | 8 Darlington drivers 500 mA with clamp diodes
""")

# Which table a kind of part takes its part numbers from, and what stands for the model of the earlier versions.
TABLES: dict[str, tuple[tuple[dict, ...], str]] = {
    "DIODE": ((DIODES,), "1N4148"), "SCHOTTKY": ((SCHOTTKY,), "1N5819"), "ZENER": ((ZENERS,), "generic"),
    "LED": ((LEDS,), "red"), "NPN": ((BJTS, DARLINGTONS), "2N2222"), "PNP": ((BJTS, DARLINGTONS), "2N2907"),
    "NMOS": ((MOSFETS,), "2N7000"), "PMOS": ((MOSFETS,), "BS250"), "OPAMP": ((OPAMPS,), "generic"),
    "OPTOCOUPLER": ((OPTOCOUPLERS,), "generic"), "NJFET": ((JFETS,), ""), "PJFET": ((JFETS,), ""),
    "IGBT": ((IGBTS,), ""), "SCR": ((SCRS,), ""), "TRIAC": ((TRIACS,), ""), "DIAC": ((DIACS,), ""),
    "REGULATOR": ((REGULATORS,), ""), "SHUNT_REF": ((SHUNTS,), ""), "COMPARATOR": ((COMPARATORS,), ""),
    "INAMP": ((INAMPS,), ""), "MULTIPLIER": ((MULTIPLIERS,), ""), "TIMER555": ((TIMERS,), ""),
    "BRIDGE": ((BRIDGES,), ""), "RELAY": ((RELAYS,), ""), "LAMP": ((LAMPS,), ""), "FUSE": ((FUSES,), ""),
    "DRIVER_ARRAY": ((DRIVER_ARRAYS,), ""), "VARISTOR": ((VARISTORS,), ""), "NTC": ((NTCS,), ""), "PTC": ((PTCS,), ""), "CRYSTAL": ((CRYSTALS,), ""),
}
_POLARITY = {"NPN": "NPN", "PNP": "PNP", "NMOS": "N", "PMOS": "P", "NJFET": "N", "PJFET": "P"}


def parts_of(kind: str) -> dict[str, dict]:
    """The part numbers that a kind can be, with their figures."""
    tables, _default = TABLES[kind]
    wanted = _POLARITY.get(kind)
    return {name: row for table in tables for name, row in table.items() if not wanted or row["type"] == wanted}


def choices(kind: str) -> tuple[str, ...]:
    default = TABLES[kind][1]
    names = tuple(parts_of(kind))
    return names if not default or default in names else (default, *names)


def figures(kind: str, part: str) -> str:
    """The figures behind the model of a part as text."""
    row = parts_of(kind).get(part)
    if row is None:
        return ""
    return ", ".join(f"{key} {value:g}" if isinstance(value, float) else f"{key} {value}" for key, value in row.items() if key != "text")
