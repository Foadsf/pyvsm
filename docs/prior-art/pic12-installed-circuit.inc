* Breadboard PoC: PIC12F629 USB cable tester (Downloads\20260920\breadboard_poc_pic12f629\README.md)
* Included by mcu_poc_*.cir, which set the cable conductors rvbus/rgnd/rdp/rdm (0.1 = intact, 1e12 = open).
* Node names follow the README: J1 is the tester-side breakout (VBUS = battery, D+ -> GP4, D- -> GP5),
* J2 the far end (R4 100k VBUS pull-down, R5 1k VBUS->D+, R6 1k D- -> J2 GND), GP3 wired to J2 VBUS.
VBAT vbat 0 DC 3
XU1 vbat gp5 gp4 j2vbus gp2 gp1 gp0 0 PIC12F629
* LED anode on the pin, 330 ohm ballast from cathode to GND, as built (R1-R3)
D1 gp0 k1 LED_GENERIC
R1 k1 0 330
D2 gp1 k2 LED_GENERIC
R2 k2 0 330
D3 gp2 k3 LED_GENERIC
R3 k3 0 330
* the cable under test: four conductors J1 -> J2
RCV vbat j2vbus {rvbus}
RCG 0 j2gnd {rgnd}
RCP gp4 j2dp {rdp}
RCM gp5 j2dm {rdm}
* far-end network
R4 j2vbus 0 100k
R5 j2vbus j2dp 1k
R6 j2dm j2gnd 1k
* S1 (GP5 to GND) is not pressed: tester.asm never waits for it
.include ../ngspice_cosim/pic12f629.lib
.MODEL LED_GENERIC D (IS=93.1P RS=42M N=4.61 BV=4 IBV=10U CJO=2.97P VJ=.75 M=.333 TT=4.32U)
