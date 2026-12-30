# Six editable PDF exercises

The builders in `pyvsm/model/pdf_mwes.py` adapt six distinct exercises; **Samples** lists them under "PDF: ...". Physical PDF page numbers count from 1. The source mapping, with page citations, is in the companion [pyvsm-workbench](https://github.com/Foadsf/pyvsm-workbench) repository (developed locally as OpenVSM) at `docs/mwe-sources/SOURCE-MAPPING.md`. The PDFs themselves are third-party documents and are not included. These are educational circuit adaptations, not claims of Proteus device-model equivalence. Saved copies are in `pyvsm/examples/pdf_mwes/`.

## 1. exp-6.pdf p9, Example 1: function generator and oscilloscope

Retained: the generator's + output into R1 = 10k, R2 = 2k to ground, generator − to ground, oscilloscope channel A on the generator output and channel B on the divider tap; C and D unused. The generator's waveform, amplitude and frequency are **not stated** in the PDF; this adaptation chooses a 1 V-amplitude, 1 kHz sine (a `V_SOURCE` SIN card). The oscilloscope is the new `OSCILLOSCOPE` virtual instrument: four inputs referenced to ground, each stamped as 1 GΩ to ground, and a DSO window that opens on Run and plots the captured native node voltages of the nets wired to A–D. Independent expectation: B/A = 2k/12k = 1/6 at every instant and 1 kHz on both channels.

## 2. exp-6.pdf p9, Example 2: 555 astable

Retained: 555 pin connections, 39k and 68k timing resistors, 10u timing capacitor, two opposed LED loads with 220 ohm series resistors. Pin 5 remains unconnected as drawn. Chosen: 5 V supply, because the source shows only a supply connector, and ordinary LED models in place of the source's unspecified LED-BIBY optical model. Numerical predictions are independent: T = ln(2)·(39k + 2·68k)·10u = 1.2130 s; duty = 107/175 = 61.14 %. The first startup interval need not match steady state. Current probes demonstrate sourcing and sinking on opposite phases.

The timer uses the installed Qucs-S `TLC555ng` CMOS macro (see `MWE_MODELS.md`), run from a zero (UIC) initial state. The installed bipolar `NE555_bipolar` macro is still selectable, but it fails the active-low RESET check (OUT stays near 3.5 V with RESET grounded), so it is not the default. With TLC555ng, grounding RESET holds OUT below 0.5 V (measured maximum 0.263 V after 0.1 s).

## 3. PROTEUS-d.pdf pp5-8: full-wave bridge with smoothing

Retained: two series sine sources with grounded midpoint, four bridge diodes, load across floating rectifier output, 500u smoothing capacitor from p8's final edit. Crucially, rectifier negative and source midpoint remain different nets. The p6 source dialog shows amplitude 6V even though its component-value label says 12; this adaptation uses 6V peak on each same-phase source, yielding 12V peak across the bridge. Frequency 50Hz follows the p6 edit; the later p8 return to 0.2Hz is an optional slow demonstration, not the default saved analysis. Generic installed diode models replace unspecified source DIODE models.

The source's lamp rating/model is missing. This adaptation explicitly substitutes a **24 ohm resistor**: the p5 snapshot shows approximately 10.0 V / 417 mA, whose ratio is about 24 ohm. This is a resistive educational load, not a reconstructed incandescent thermal model. Use the differential VOUT probe. The source's instantaneous meter readings are not acceptance targets. Independent expectations are unipolar differential voltage, two charging events per 50Hz cycle, and lower ripple with the smoothing capacitor. Removing one diode must eliminate one charging half-cycle.

## 4. PROTEUS-d.pdf pp10-13 (figure 20): PIC16F84A LED blinker

Retained: U1 = PIC16F84A at 4 MHz (p13 "PROCESSOR CLOCK FREQUENCY 4 MHz"); RB0 → R2 = 1k → D1 LED → ground; RB1 → R1 = 1k → push-button → ground. The firmware is an **original program written for PyVSM** (`pyvsm/examples/pdf_mwes/pic16f84a_led/LED.asm`, GPL-3.0-or-later, assembled with gpasm into `LED.hex`), not the PDF's listing. It reproduces the listing's observable behaviour: RB0 set, three-level 3 × 256 × 256 delay, RB0 cleared, the same delay, repeat, with the same oscillator/watchdog/power-up/protection configuration (word 0x3FF2, as in the p14 debugger screenshot). The firmware does not read RB1; the button is present because figure 20 draws it.

Chosen: a 5 V supply on VDD/VSS, which Proteus hides and the PDF never states; MCLR and the oscillator pins are not modelled (Proteus also simulates the figure with them unconnected). The button is the existing latching `SWITCH`, left open; Proteus's BUTTON is momentary. gpsim ships a PIC16F84 core but no separate 16F84A model. The PDF's own source begins `list p=16f84`, and the two parts share the instruction set, SFR map, RAM and ports this program uses. The part therefore runs on gpsim `p16f84`, labelled as such. Coupling is the existing sampled GPIO feedback (2 ms intervals by default), not cycle-exact lockstep.

Independent expectation: the delay (3 outer passes, 256 × 256 inner passes, three-cycle `decfsz/goto` loops) takes about 591 k instruction cycles, so RB0 toggles every 0.59 s at 1 MIPS. The PDF names its delay routine for 500 ms, but its code (like this one) gives about 0.59 s, so 0.59 s is the expected value, not a defect.

## 5. vsmtut.pdf pp40-51: reconstructed single-supply 741 amplifier

Source text on p40 says single 5 V supply, 741, bias R1/R2/C1, and gain about 10. Later text establishes R1=R2=470k and a 10mV stimulus. However, p41 illustrates a cropped **different** +/-12V circuit; the intended full schematic is missing. Exact reproduction therefore remains **NOT PROVEN**.

This explicit reconstruction chooses input coupling C1=15n, R3=1k and feedback R4=10k, for AC gain approximately 11. A chosen C2=100u is in series with R3 to ground. C2 gives unity DC feedback so the 470k divider can establish a midrail operating point without multiplying its DC bias by 11. This added capacitor is necessary to define a viable reconstructed topology and is **not claimed to appear in the source**. Finite 741 input bias currents can shift the divider voltage from exactly 2.5 V.

The source says pulse width 0.5s, conflicting with its 10kHz, 100us graph, and high/low measurements at tens of microseconds. This adaptation explicitly chooses period 100us, width 50us, delay 10us and edge times 100ns. It records 2ms to allow repeated measurements. The 10mV-to-about-110mV response, midrail operation, and approximately 10uA feedback-current step are educational targets. Exact fall time, bandwidth, noise and DC-bias-current fidelity are separate device-model qualifications and are not claimed by these MWEs.

## 6. exp-6.pdf p10, Example 3: 0-99 counter

Source-exact (see SOURCE-MAPPING.md section 6): U1 = 4518 as two sections, U1:A units (CLK from a DCLOCK terminal) and U1:B tens; both E pins on the DC terminal R2(1); both MR pins grounded; U2 (units) and U4 (tens) 7448 decoders, QA..QG to the segments in order, BI/RBO, RBI and LT left open; two displays whose single common terminal is grounded; Q1 = 2N2222A with R1 = 1k from units Q3 to the base, R2 = 1k from the supply to the collector, collector to the tens CLK. The drawing shows Q1 as an **inverting carry**, not a reset network on MR: the tens advance when the units fall from 9 to 0. The builder follows the drawing.

Chosen, because the page does not state them: DCLOCK = 10 Hz, 0/5 V, low for the first half period (first rising edge at 0.05 s); R2(1) = 5 V (a `V_SOURCE` named VCC); common-cathode displays; the hidden logic supply is 5 V. The two MR pins go to ground through separate ground symbols; this is the same net as the drawn joined MR line. Capture 10.5 s at 10 ms maximum step: ten samples per clock period, and the run shows 00..99, the wrap, and 00..05. Refs are `U1_A` and `U1_B` because PyVSM references cannot contain colons.

New parts (all in the Devices palette, editable and saveable):

- `DCLOCK`: one-terminal clock generator, `PULSE(0 high T/2 tr tr T/2−tr T)` with tr = min(1 µs, T/1000); frequency and high level editable.
- `CD4518`: one counter section as an XSPICE gate network from ngspice's own `digital.cm` (`d_dff`, `d_and`, `d_or`, `d_xor`), with `adc_bridge` inputs (2.4/2.6 V) and `dac_bridge` outputs through 200 Ω. It counts on a rising CLK with E high, or a falling E with CLK low (one rising edge of CLK + /E); MR high clears asynchronously. Inputs have 10 MΩ to ground so an open pin is a defined low.
- `SN7448`: 4-to-16 minterm decoder ORed into the seven segments of the SN7448 function table, including the '48's 6 without a top bar, 9 without a bottom bar and the 10..15 symbols. TTL inputs (1.3/1.5 V) have 10 kΩ pull-ups so open BI/RBO, RBI and LT read high; LT low lights all segments, BI low or RBI low at input 0 blanks. BI/RBO is modelled as the BI input only (its RBO output is not driven). Outputs are a 2 kΩ Thevenin source, standing in for the '48's internal 2 kΩ pull-ups. The ERC does not flag the three open control pins.
- `SEVEN_SEG`: seven LEDs (the existing DLED model) from segment pins A..G to COM. On the schematic, a segment is lit when V(segment) − V(COM) > 1.0 V at the capture-timeline instant; the DLED conducts at about 1.7 V and 1.6 mA here. It animates with the existing timeline and Animate control.

`libngspice` now also loads `digital.cm` beside `analog.cm` and `xtradev.cm`; the ngspice CLI loads it through its own spinit. Both KiCad 10 and Qucs-S ship it. These are gate-level logic models with stated levels, thresholds and output resistances, not manufacturer-qualified 4518/7448 macromodels: propagation delays are nominal (20-50 ns), and supply current, fan-out and input clamp behaviour are not modelled.

Independent expectation: after the k-th rising clock edge, at (k − 0.5)/f, the displays read k mod 100; the carry (Q1 collector) rises at 0.95, 1.95, …, 9.95 s. A sample taken inside the decoder's ~100 ns propagation can show a hazard pattern for one sample (as real hardware glitches); the test discards readings held for less than 5 ms and requires each new reading within 2 ms after its edge.

## Measurements (15 Oct 2026, this host, `tests/test_pdf_mwes.py`)

Saved log: [full-acceptance-mwes.log](full-acceptance-mwes.log), the whole suite with native MCU integration (219 passed, 373 s, after the 0-99 counter was added). Each analog check runs on both libngspice (KiCad 10) and the ngspice CLI (Qucs-S).

The 555 exercise's default max step is 0.2 ms. With Codex's original 2 ms, halving C1 to 5u made OUT chatter: 74 threshold crossings in 6 s, with "periods" of about 1 ms. The TLC555 macro's internal latch was being stepped over. At 1 ms, 0.5 ms and 0.2 ms the period was identical (0.609 s); C1 = 2u failed the same way at 2 ms. Both the native test and the UI test now require chatter-free OUT and the halved period.

| Exercise | Measured | Independent expectation | Falsifier (must change) |
|---|---|---|---|
| Generator + scope | A = 1.99992 Vpp, 1 kHz; B/A = 0.1666664 | 1/6 | R2 = 10k → B/A = 0.4999975 |
| 555 astable | period 1.216418 s, duty 0.61114 | 1.213008 s, 0.6114 | C1 = 20u → 2.430 s; C1 = 5u → 0.6095 s; RESET low → OUT ≤ 0.263 V |
| Bridge rectifier | ripple 3.848 V (with C1), charging at 100 Hz | lower than bare | no C1 → 9.822 V; open D1 → 50 Hz charging |
| PIC16F84A blinker | RB0 edges 0.592, 1.184, 1.776 s; LED 2.94 mA when on | 0.59 s half period | outer count 1 rebuilt → 0.198 s; RB0 wire cut → LED 0 A |
| 741 amplifier | gain 11.018, bias 2.482 V, feedback step 10.02 µA | ≈ 11, ≈ 2.5 V, ≈ 10 µA | R4 = 4.7k → gain 5.71; zero input → 3.5 nV ripple |
| 0-99 counter | displays read 00..99, 00..05; wrap at 9.95 s; carry rises at 0.95 … 9.95 s | k mod 100 after edge k; wrap at 99.5/f | 20 Hz → wrap at 4.975 s; carry wire cut → units 0-9 repeating, tens 0; U4 LT grounded → tens shows 8 |

These are measurements from the installed models and native backends, not PDF values.
