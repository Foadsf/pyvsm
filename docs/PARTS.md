# Parts library

Pick Devices (Ctrl+P) finds parts by part number, by words and by category; the search box of the object list does the same. A part number places the kind of part that models it, with its values and its name.

## 74 and 4000 series logic

One kind of part (`LOGIC_IC`) holds every package; the parameter `device` chooses it (`74HC138`, `74LS47`, `CD4017`, ...) and `vcc` sets the supply. There are no supply pins: the supply is hidden, as is usual for logic symbols. Active-low pins carry an overline. The packages run in every analysis and in the live simulation, because they are XSPICE elements (`pyvsm/netlist/logic_families.py`) built from tables of functions (`pyvsm/model/logic_parts.py`).

| Group | Numbers | Families |
| --- | --- | --- |
| Gates, buffers, drivers | 00 02 04 05 06 07 08 10 11 14 20 21 27 30 32 86 125 126 132 240 244 245 | 74HC, 74HCT, 74LS |
| Decoders, multiplexers | 42 138 139 147 148 151 153 154 157 158 | 74HC, 74HCT, 74LS |
| Seven-segment decoders | 47 48 | 74LS |
| Flip-flops, latches, registers | 73 74 75 76 107 109 112 173 174 175 273 373 374 573 574 595 164 165 166 194 299 | 74HC, 74HCT, 74LS |
| Counters | 160 161 162 163 168 169 190 191 192 193 390 393 | 74HC, 74HCT, 74LS |
| Counters | 90 92 93 | 74LS |
| Arithmetic | 83 85 180 181 280 283 | 74HC, 74HCT, 74LS |
| Monostables | 121 122 123 221 | 74HC, 74HCT, 74LS |
| Gates | 4001 4011 4012 4023 4025 4049 4050 4068 4069 4070 4071 4072 4073 4075 4077 4078 4081 4082 4093 40106 | CD4000B |
| Flip-flops, latches, decoders, arithmetic | 4008 4013 4027 4028 4043 4044 4098 | CD4000B |
| Counters, registers, display drivers, switches | 4017 4020 4040 4060 4094 4511 4518 4520 4538 4051 4052 4053 4066 | CD4000B and 74HC |
| Counters | 4026 4029 4510 4516 | CD4000B |

Every family version of a number is listed, also where no maker offers it (for example 74HC83); the function is that of the number.

### Origin of the figures

The functions follow the function tables of the public data sheets (TI, Nexperia, ON Semiconductor) and are written for this program. The electrical figures are typical values at 25 C, rounded, taken from the data sheets of the gates of each family.

| Family | Input threshold | Schmitt inputs (rising / falling) | Output high / low | Output resistance | Gate delay | Supply |
| --- | --- | --- | --- | --- | --- | --- |
| 74HC | 0.5 Vcc | 0.52 / 0.31 Vcc | Vcc / 0 V | 40 ohm at 4.5 V | 9 ns at 4.5 V | 2..6 V |
| 74HCT | 1.4 V | 1.6 / 0.9 V | Vcc / 0 V | 40 ohm | 10 ns | 4.5..5.5 V |
| 74LS | 1.3 V, open inputs read high (20 kohm) | 1.6 / 0.8 V | Vcc - 1.6 V / 0.2 V | 100 ohm | 10 ns | 4.75..5.25 V |
| CD4000B | 0.5 Vdd | 0.58 / 0.39 Vdd | Vdd / 0 V | 400 ohm at 5 V, 133 ohm at 15 V | 125 ns at 5 V, 42 ns at 15 V | 3..18 V |

Larger functions take 1.6 to 3 gate delays. Monostable pulses are K R C with K = 0.7 (74x121, 74x221), 0.37 (74LS122/123), 0.45 (74HC122/123), 1.0 (CD4538) and 0.5 (CD4098). The oscillator of the 4060 runs at about 1 / (2.3 R C).

### Simplifications

- One input threshold and one delay per gate level; no setup and hold checks, no clamp diodes, no supply current.
- Plain inverters (04, 4049, 4069) and the oscillator of the 4060 are analog stages with a gain of about 15, so that R-C and crystal oscillators work. All other inputs switch at one voltage without hysteresis: a slow edge on a clock input can count more than once, so use a Schmitt-trigger part there.
- The `BI/RBO` pin of the 47/48 is two pins, `BI` and `RBO`.
- Flip-flops and counters start at zero; real parts start at random.
- The 4046 phase-locked loop is not there.
- Analog switches (4051, 4052, 4053, 4066) are resistances of 50 to 400 ohm with no charge injection and no voltage limit.
