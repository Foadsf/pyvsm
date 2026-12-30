# Parts library

Pick Devices (Ctrl+P) finds parts by part number, by words and by category; the search box of the object list does the same. A part number places the kind of part that models it, with its values and its name. There are 151 kinds of part and 570 part numbers (287 logic packages, 24 AVR, 8 STM32, 7 MSP430 and 6 8051 chips, 10 EEPROM sizes, the rest analog).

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

The functions are those of the usual function tables and are written for this program. The electrical figures are rounded typical values at 25 C for the gates of each family. Both were entered from knowledge of the data sheets and have not been checked line by line against the current documents.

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
- Flip-flops, latches and counters start at zero with the ngspice of the Windows programs; with older versions, as in Ubuntu, one whose clock or enable is high at the start may begin at one. Real parts start at random, so use their reset input where the first state matters.
- The 4046 phase-locked loop is not there.
- Analog switches (4051, 4052, 4053, 4066) are resistances of 50 to 400 ohm with no charge injection and no voltage limit.

## Packages with several units

A chip that holds several independent parts is drawn part by part: `U1:A`, `U1:B` and so on are one package `U1`. This applies to the logic chips whose gates, buffers or flip-flops are independent of each other (the 74HC00 has four units, the 74HC04 six, the 74HC74 two), to the dual and quad op-amps (LM358, LM324, TL072, TL074, TL082, TL084, NE5532, LM833, OPA2134, LMV358, TLV2372) and to the comparators LM393, LM2903 and LM339.

![Units of several packages with some supply pins shown, and a group](renders/units_light.png)

- **Which unit is placed.** Placing a device takes the first free letter of an existing package of the same device, in the order of the references, and starts a new package only when there is none. So four NAND gates placed one after the other are `U1:A` to `U1:D`, the fifth is `U2:A`, and a unit that was deleted is used again first. The part on the mouse shows the name it will get.
- **One package, one set of values.** A change of the part number, a value or a supply net changes all units of the package, also those on other sheets.
- **Swapping.** **Change Unit To** in the right-click menu, or the *Unit* field in the properties, makes a unit another one; if that one is in use, the two swap their places.
- **Re-annotating.** **Design > Annotate References** numbers all parts anew, sheet by sheet from the top left, and fills the packages: units of the same device with the same values share a package. Sheet symbols, ground symbols, labels and power terminals keep their names.
- **Checks.** The circuit check lists the units of a package that are not placed, and reports a reference used both by a whole part and by units, and units of one package that differ.
- **Bill of materials.** A package is one part.

A logic chip without a unit letter (`U1`) stays one box with all its pins, as in projects made before. Placing from the window uses units where the chip has them.

## Hidden supply pins

A package drawn as units has no supply pins on the sheet. Its positive and negative supply join the nets of these names, as if a label stood on each pin:

| Device | Positive | Negative |
|---|---|---|
| 74 series | VCC | GND |
| CD4000 series | VDD | VSS |
| LM358, LM324, LMV358, TLV2372, the comparators | VCC | GND |
| Other op-amps | VCC | VEE |

`VSS` is ground if nothing on the sheet names a net `VSS`. The properties of a unit show the two nets and change them, and **Show the supply pins on the sheet** draws them, named, so that wires can be connected to them. The circuit check says so when nothing drives a supply net: place a power terminal of that name, or a source on a net with that label. On a child sheet the name of a label or a port of that sheet is the net of the instance.

## Analog parts by part number

The kinds below have a parameter `part`. Their figures are one table per family in `pyvsm/model/part_numbers.py`; Pick Devices shows the figures of the selected part. `pyvsm/netlist/analog_library.py` computes the SPICE model from them. All models are written for this program: no model of a manufacturer or of another program is copied. The figures are typical (where none is given, limit) values at 25 C, rounded. They were entered from knowledge of the data sheets and have not been checked line by line against the current documents; treat a figure that matters as something to verify. The tests (`tests/test_analog_parts.py`) compare what ngspice computes with the figures in the tables.

Where a kind existed before, its first choice (1N4148, 1N5819, red LED, 2N2222, 2N2907, 2N7000, BS250, generic Zener, op-amp and optocoupler) is still the earlier model, so saved projects simulate as before.

A placed part can be changed into another number of its kind. Its wires follow the pins by name; a change that would cut a connection, or that does not fit the supply voltage, is refused with the reason.

| Kind | Part numbers | Model | Tested against | Left out |
| --- | --- | --- | --- | --- |
| Diodes, Schottky, bridges | 1N400x, 1N540x, 1N914, BAV21, UF4007, FR107, 1N581x, BAT54/85, SS14, MBR20100, W10M, DB107, KBP307, KBPC3510 | diode equation through two forward points | forward voltage at both currents | reverse leakage, surge ratings |
| Zener | 1N47xxA, BZX55C | breakdown with the test current and resistance | voltage at the test current | temperature coefficient |
| LED | 9 colours | diode through the voltage at 20 mA | that voltage | light output, reverse rating |
| Bipolar, Darlington | 2N, BC, BD, TIP, S80x0, MPSA14 | Gummel-Poon with hFE, VCE(sat), fT, capacitances | gain within 35 %, VCE(sat) | hFE over current, breakdown |
| MOSFET, JFET, IGBT | 2N7000 to IRF840, BF245, J201, IRG4PC40U, FGA25N120 | level 1 MOS, JFET, MOS plus PNP | RDS(on), threshold, IDSS, pinch-off, VCE(sat) | breakdown (except the body diode), safe area, gate charge curve |
| SCR, triac, diac | 2N5064, MCR100-6, BT151, TIC106D, BT136/139, BTA16, MAC97A6, DB3/4 | switch latched by gate or holding current | firing, holding, release, breakover | dv/dt, quadrants differ, turn-off time |
| Regulators | 78xx, 79xx, 78L, 79L, LM317, LM317L, LM337, LD1117, AMS1117, LM2940, LP2950, MCP1700, HT7333 | voltage, dropout, current limit, quiescent current | regulation, dropout, limit, divider formula | ripple rejection, thermal shutdown |
| Shunt regulators | TL431, TLV431 | reference and transconductance | divider formula | minimum cathode current |
| Op-amps | LM741, LM358/324, TL07x/08x, NE5532/4, OP07/27, LF356, CA3140, LM833, OPA2134, OPA340, MCP6001/601, LMV358, TLV2372 | one pole, slew limit, offset, bias current, swing, current limit | offset, swing, bandwidth, slew rate | input common-mode range, noise, second pole, load current from the supply pins |
| Comparators | LM311, LM339, LM393, LM2903, TLV3201, MCP6541 | decision, delay, open collector or push-pull | threshold, VOL, response time | offset, input range, LM311 strobe and balance |
| Instrumentation, multiplier | AD620, INA128, INA126, AD623, AD633, MPY634 | three-amplifier circuit; product with one pole | gain, product | gain-dependent bandwidth, slew rate, offset |
| 555 | NE555, LM555, SA555, NE556 (one half), TLC555, ICM7555, LMC555 | divider, comparators, latch, discharge source | astable frequency, monostable width, high level | discharge follows the latch 0.8 to 1 us late, so very fast oscillators are slow; the older `NE555` kind with a model file is unchanged |
| Optocouplers | 4N25, 4N35, PC817, CNY17-3, MCT6, 4N33 | current transfer ratio | ratio at 2 mA | ratio over current, speed |
| Darlington arrays | ULN2003A, ULN2803A | 2.7 k, two transistors, clamp diode | VCE(sat) at 100 and 350 mA | |
| Relays | SRD, G5V, G2R, reed; SPST, SPDT, DPDT | coil R and L, contacts with pull-in and drop-out | both voltages | bounce |
| Lamps, fuses | 6 V to 230 V lamps; F and T fuses | filament temperature; I squared t | rated and cold resistance, melting time within 25 % | lamp inrush curve, fuse curve at small overload |
| Varistors, thermistors, PTC, Pt100, KTY | S05K11 to S14K275, NTC, PTC, PT100/1000, KTY81 | breakdown pair; resistance by formula | voltage at 1 mA, resistance at temperatures | self-heating; temperature is the parameter `temp_c`, not the simulation temperature |
| Crystals, line, display | 32.768 kHz to 20 MHz; lossless line; common-anode 7-segment | RLC with holder capacitance; ngspice `T` | resonance, delay, lit segment | overtones, line loss |
| LM35 | LM35 | 10 mV per degree | output at temperatures | negative temperatures |

## Memory sizes

The I2C EEPROM kind takes `chip` 24C01 to 24C512. Chips up to 24C16 have one address byte and take the upper address bits from the device address, as their data sheets describe.

## Not there yet

4046 PLL; TRS232 and RS-485 line drivers; 25xx SPI and 93xx Microwire EEPROM, 23LC1024 SRAM; DS1302; PCF8575, PCA9555, MCP23008, MCP23S17; ADC0804/0808/0831, TLC549, PCF8591, ADS1110, MCP3421, MCP300x/320x other than the 3008 and 3208; DAC0808/0832, TLC5615, MCP4921, MCP48xx, AD5160; DS1621, TC74, TMP102, DS18S20, SHT21, BMP085; L298, A4988; ILI9341, ST7735, PCD8544, KS0108 displays, WS2812; joystick, rotary encoder, PIR and other analog sensors, microphone; AC meters; coupled inductors with more than two windings; photodiode, phototransistor, solar cell; OTA (LM13700), audio amplifiers (LM386), switching regulator ICs.