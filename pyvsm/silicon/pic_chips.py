"""What differs between the PICs: memories, register addresses, ports, analog inputs, interrupt flags and peripheral pins.

The figures follow Microchip's data sheets: PIC12F629/675, PIC12F683, PIC12F/16F1840, PIC16F630/676, PIC16F684,
PIC16F631/677/685/687/689/690, PIC16F84A, PIC16F627A/628A/648A, PIC16F818/819, PIC16F87/88, PIC16F7X, PIC16F87XA,
PIC16F882/883/884/886/887, PIC16F/LF1823 to 1829, PIC16F/LF1847, PIC18FXX2, PIC18F2420/2520/4420/4520 and
PIC18F2455/2550/4455/4550. `scripts/compare_gpsim.py --registers` compares the addresses with gpsim.

Registers of one function have one name here, whatever the data sheet calls them (GPIO is PORTA, SSP1BUF is SSPBUF,
BAUDCTL is BAUDCON, CVRCON is VRCON). Ports are named A to E; bit 3 of the port of an 8-pin chip is GP3.
"""
from __future__ import annotations

from dataclasses import dataclass, field


def _regs(text: str) -> dict[str, int]:
    """"0C PIR1 PIR2" names consecutive addresses; "-" leaves one out."""
    out: dict[str, int] = {}
    for line in text.strip().splitlines():
        first, *names = line.split()
        for k, name in enumerate(names):
            if name != "-":
                out[name] = int(first, 16) + k
    return out


@dataclass(frozen=True, eq=False)
class Chip:
    name: str
    family: str                                 # "mid", "enhanced" or "pic18"
    flash: int                                  # program words
    eeprom: int
    regs: dict[str, int]                        # name: data address
    ram: tuple[tuple[int, int], ...]            # (first, last) address of the general purpose memory
    ports: dict[str, int]                       # letter: existing bits
    pins: dict[str, str]                        # function: port pin, such as "RX": "C7"
    analog: tuple[str, ...]                     # port pin of AN0, AN1, ...; "" for a number the chip skips
    adc: str = ""                               # kind of converter, "" if there is none
    comparator: str = ""                        # "cm3", "cm1", "cm0" (CMxCON0), "cme" (enhanced) or ""
    flags: dict[str, tuple[int, int]] = field(default_factory=dict)     # interrupt flag: (PIR number, bit)
    config: str = ""                            # layout of the configuration words
    timers: tuple[int, ...] = (0, 1)            # 0, 1, 2, 3, 4, 6
    ccp: int = 0
    usart: bool = False
    mssp: bool = False
    i2c_master: bool = True
    open_drain: str = ""                        # port pin with an N-channel output only
    pull_ups: str = "B"                         # how weak pull-ups are switched: "B", "WPUA", "WPU"
    changes: str = "B"                          # interrupt on change: "B", "IOC" (mask registers) or "edges"
    masks: dict[str, int] = field(default_factory=dict)         # register: its implemented bits, where not all are
    cleared: tuple[str, ...] = ()               # registers that every reset clears, unlike on the other chips
    notes: tuple[str, ...] = ()

    @property
    def common(self) -> bool:
        return self.family != "pic18"


def _flags(*groups: str) -> dict[str, tuple[int, int]]:
    """One string per PIR register, "NAME:bit NAME:bit"."""
    return {name: (k, int(bit)) for k, text in enumerate(groups) for name, bit in (item.split(":") for item in text.split())}


def _pins(text: str) -> dict[str, str]:
    return dict(item.split(":") for item in text.split())


def _an(text: str) -> tuple[str, ...]:
    return tuple("" if name == "-" else name for name in text.split())


CHIPS: dict[str, Chip] = {}


def _add(name: str, **values) -> None:
    CHIPS[name] = Chip(name, **values)


def _variant(name: str, base: str, **values) -> None:
    old = CHIPS[base]
    CHIPS[name] = Chip(**{**{key: getattr(old, key) for key in old.__dataclass_fields__}, "name": name, **values})


_CORE = _regs("00 INDF TMR0 PCL STATUS FSR")
_CORE14 = {**_CORE, **_regs("0A PCLATH INTCON\n81 OPTION")}

# ------------------------------------------------------------------ 8 and 14 pins
_F629 = {**_CORE14, **_regs("""
05 PORTA
0C PIR1 - TMR1L TMR1H T1CON
19 CMCON
85 TRISA
8C PIE1 - PCON - OSCCAL
95 WPUA IOCA
99 VRCON EEDATA EEADR EECON1 EECON2""")}
_add("PIC12F629", family="mid", flash=1024, eeprom=128, regs=_F629, ram=((0x20, 0x5F),), ports={"A": 0x3F},
     pins=_pins("INT:A2 T0CKI:A2 T1CKI:A5 MCLR:A3 C1P:A0 C1N:A1 COUT:A2"), analog=(), comparator="cm1",
     flags=_flags("TMR1:0 CM:3 EE:7"), config="f629", pull_ups="WPUA", changes="IOC")
_variant("PIC12F675", "PIC12F629", regs={**_F629, **_regs("1E ADRESH ADCON0\n9E ADRESL ANSEL")},
         analog=_an("A0 A1 A2 A4"), adc="f675", flags=_flags("TMR1:0 CM:3 AD:6 EE:7"))
_variant("PIC16F630", "PIC12F629", regs={**_F629, **_regs("07 PORTC\n87 TRISC")}, ports={"A": 0x3F, "C": 0x3F})
_variant("PIC16F676", "PIC12F675", regs={**_F629, **_regs("07 PORTC\n87 TRISC\n1E ADRESH ADCON0\n91 ANSEL\n9E ADRESL ADCON1")},
         ports={"A": 0x3F, "C": 0x3F}, analog=_an("A0 A1 A2 A4 C0 C1 C2 C3"), adc="f676")

_F683 = {**_CORE14, **_regs("""
05 PORTA
0C PIR1 - TMR1L TMR1H T1CON TMR2 T2CON CCPR1L CCPR1H CCP1CON
18 WDTCON CMCON CMCON1
1E ADRESH ADCON0
85 TRISA
8C PIE1 - PCON OSCCON OSCTUNE - PR2
95 WPUA IOCA
99 VRCON EEDATA EEADR EECON1 EECON2 ADRESL ANSEL""")}
_add("PIC12F683", family="mid", flash=2048, eeprom=256, regs=_F683, ram=((0x20, 0x7F), (0xA0, 0xBF)), ports={"A": 0x3F},
     pins=_pins("INT:A2 T0CKI:A2 T1CKI:A5 MCLR:A3 C1P:A0 C1N:A1 COUT:A2 CCP1:A2"), analog=_an("A0 A1 A2 A4"), adc="f683",
     comparator="cm1", flags=_flags("TMR1:0 TMR2:1 CM:3 CCP1:5 AD:6 EE:7"), config="f683", timers=(0, 1, 2), ccp=1,
     pull_ups="WPUA", changes="IOC")
_add("PIC16F684", family="mid", flash=2048, eeprom=256,
     regs={**_F683, **_regs("07 PORTC\n87 TRISC\n91 ANSEL\n9F ADCON1")}, ram=((0x20, 0x7F), (0xA0, 0xBF)),
     ports={"A": 0x3F, "C": 0x3F}, pins=_pins("INT:A2 T0CKI:A2 T1CKI:A5 MCLR:A3 C1P:A0 C1N:A1 COUT:A2 CCP1:C5"),
     analog=_an("A0 A1 A2 A4 C0 C1 C2 C3"), adc="f676", comparator="cm3", flags=_flags("TMR1:0 TMR2:1 CM:3 CCP1:5 AD:6 EE:7"),
     config="f683", timers=(0, 1, 2), ccp=1, pull_ups="WPUA", changes="IOC", notes=("the second comparator is not simulated",))

_F690 = {**_CORE14, **_regs("""
05 PORTA PORTB PORTC
0C PIR1 PIR2 TMR1L TMR1H T1CON TMR2 T2CON SSPBUF SSPCON CCPR1L CCPR1H CCP1CON RCSTA TXREG RCREG
1E ADRESH ADCON0
85 TRISA TRISB TRISC
8C PIE1 PIE2 PCON OSCCON OSCTUNE - PR2 SSPADD SSPSTAT WPUA IOCA WDTCON TXSTA SPBRG SPBRGH BAUDCON
9E ADRESL ADCON1
10C EEDATA EEADR EEDATH EEADRH
115 WPUB IOCB
118 VRCON CM1CON0 CM2CON0 CM2CON1
11E ANSEL ANSELH
18C EECON1 EECON2""")}
_add("PIC16F690", family="mid", flash=4096, eeprom=256, regs=_F690, ram=((0x20, 0x7F), (0xA0, 0xEF), (0x120, 0x16F)),
     ports={"A": 0x3F, "B": 0xF0, "C": 0xFF},
     pins=_pins("INT:A2 T0CKI:A2 T1CKI:A5 MCLR:A3 CCP1:C5 RX:B5 TX:B7 SCK:B6 SDI:B4 SDO:C7 SS:C6 SCL:B6 SDA:B4 C1P:A0 COUT:A2"),
     analog=_an("A0 A1 A2 A4 C0 C1 C2 C3 C6 C7 B4 B5"), adc="f690", comparator="cm0",
     flags=_flags("TMR1:0 TMR2:1 CCP1:2 SSP:3 TX:4 RC:5 AD:6", "EE:4 C1:5 C2:6"), config="f683", timers=(0, 1, 2),
     ccp=1, usart=True, mssp=True, i2c_master=False, pull_ups="AB", changes="IOC")

# ------------------------------------------------------------------ 18 pins
_add("PIC16F84A", family="mid", flash=1024, eeprom=64,
     regs={**_CORE14, **_regs("05 PORTA PORTB\n08 EEDATA EEADR\n85 TRISA TRISB\n88 EECON1 EECON2")}, ram=((0x0C, 0x4F),),
     ports={"A": 0x1F, "B": 0xFF}, pins=_pins("INT:B0 T0CKI:A4"), analog=(), config="f84", timers=(0,), open_drain="A4")

_F628 = {**_CORE14, **_regs("""
05 PORTA PORTB
0C PIR1 - TMR1L TMR1H T1CON TMR2 T2CON
15 CCPR1L CCPR1H CCP1CON RCSTA TXREG RCREG
1F CMCON
85 TRISA TRISB
8C PIE1 - PCON
92 PR2
98 TXSTA SPBRG EEDATA EEADR EECON1 EECON2 - VRCON""")}
_add("PIC16F628A", family="mid", flash=2048, eeprom=128, regs=_F628, ram=((0x20, 0x7F), (0xA0, 0xEF), (0x120, 0x14F)),
     ports={"A": 0xFF, "B": 0xFF},
     pins=_pins("INT:B0 T0CKI:A4 T1CKI:B6 MCLR:A5 CCP1:B3 RX:B1 TX:B2 C1P:A2 COUT:A3 C2OUT:A4"),
     analog=(), comparator="cm3", flags=_flags("TMR1:0 TMR2:1 CCP1:2 TX:4 RC:5 CM:6 EE:7"), config="f628",
     timers=(0, 1, 2), ccp=1, usart=True, open_drain="A4")
_variant("PIC16F627A", "PIC16F628A", flash=1024)
_variant("PIC16F648A", "PIC16F628A", flash=4096, eeprom=256, ram=((0x20, 0x7F), (0xA0, 0xEF), (0x120, 0x16F)))

_F819 = {**_CORE14, **_regs("""
05 PORTA PORTB
0C PIR1 PIR2 TMR1L TMR1H T1CON TMR2 T2CON SSPBUF SSPCON CCPR1L CCPR1H CCP1CON
1E ADRESH ADCON0
85 TRISA TRISB
8C PIE1 PIE2 PCON OSCCON OSCTUNE - PR2 SSPADD SSPSTAT
9E ADRESL ADCON1
10C EEDATA EEADR EEDATH EEADRH
18C EECON1 EECON2""")}
_add("PIC16F819", family="mid", flash=2048, eeprom=256, regs=_F819, ram=((0x20, 0x7F), (0xA0, 0xEF), (0x120, 0x16F)),
     ports={"A": 0xFF, "B": 0xFF},
     pins=_pins("INT:B0 T0CKI:A4 T1CKI:B6 MCLR:A5 CCP1:B2 SCK:B4 SDI:B1 SDO:B2 SS:B5 SCL:B4 SDA:B1"),
     analog=_an("A0 A1 A2 A3 A4"), adc="f877", flags=_flags("TMR1:0 TMR2:1 CCP1:2 SSP:3 AD:6", "EE:4"), config="f628",
     timers=(0, 1, 2), ccp=1, mssp=True, i2c_master=False)    # an SSP, no I2C master
_add("PIC16F88", family="mid", flash=4096, eeprom=256,
     regs={**_F819, **_regs("18 RCSTA TXREG RCREG\n98 TXSTA SPBRG - ANSEL CMCON VRCON\n105 WDTCON")},
     ram=((0x20, 0x7F), (0xA0, 0xEF), (0x110, 0x16F), (0x190, 0x1EF)), ports={"A": 0xFF, "B": 0xFF},
     pins=_pins("INT:B0 T0CKI:A4 T1CKI:B6 MCLR:A5 CCP1:B0 RX:B2 TX:B5 SCK:B4 SDI:B1 SDO:B2 SS:B5 SCL:B4 SDA:B1 "
                "C1P:A2 COUT:A3 C2OUT:A4"),
     analog=_an("A0 A1 A2 A3 A4 B6 B7"), adc="f88", comparator="cm3",
     flags=_flags("TMR1:0 TMR2:1 CCP1:2 SSP:3 TX:4 RC:5 AD:6", "EE:4 CM:6"), config="f628", timers=(0, 1, 2),
     ccp=1, usart=True, mssp=True, i2c_master=False)

# ------------------------------------------------------------------ 28 and 40 pins, mid-range
_F877 = {**_CORE14, **_regs("""
05 PORTA PORTB PORTC PORTD PORTE
0C PIR1 PIR2 TMR1L TMR1H T1CON TMR2 T2CON SSPBUF SSPCON CCPR1L CCPR1H CCP1CON RCSTA TXREG RCREG CCPR2L CCPR2H CCP2CON
1E ADRESH ADCON0
85 TRISA TRISB TRISC TRISD TRISE
8C PIE1 PIE2 PCON
91 SSPCON2 PR2 SSPADD SSPSTAT
98 TXSTA SPBRG
9C CMCON VRCON ADRESL ADCON1
10C EEDATA EEADR EEDATH EEADRH
18C EECON1 EECON2""")}
_PINS40 = _pins("INT:B0 T0CKI:A4 T1CKI:C0 CCP1:C2 CCP2:C1 TX:C6 RX:C7 SCK:C3 SDI:C4 SDO:C5 SS:A5 SCL:C3 SDA:C4 "
                "C1P:A3 COUT:A4 C2OUT:A5")
_add("PIC16F877A", family="mid", flash=8192, eeprom=256, regs=_F877,
     ram=((0x20, 0x7F), (0xA0, 0xEF), (0x110, 0x16F), (0x190, 0x1EF)),
     ports={"A": 0x3F, "B": 0xFF, "C": 0xFF, "D": 0xFF, "E": 0x07}, pins=_PINS40, analog=_an("A0 A1 A2 A3 A5 E0 E1 E2"),
     adc="f877", comparator="cm3", flags=_flags("TMR1:0 TMR2:1 CCP1:2 SSP:3 TX:4 RC:5 AD:6", "CCP2:0 BCL:3 EE:4 CM:6"),
     config="f877", timers=(0, 1, 2), ccp=2, usart=True, mssp=True, open_drain="A4")
_variant("PIC16F876A", "PIC16F877A", ports={"A": 0x3F, "B": 0xFF, "C": 0xFF}, analog=_an("A0 A1 A2 A3 A5"))
_variant("PIC16F874A", "PIC16F877A", flash=4096, eeprom=128, ram=((0x20, 0x7F), (0xA0, 0xFF)))
_variant("PIC16F873A", "PIC16F876A", flash=4096, eeprom=128, ram=((0x20, 0x7F), (0xA0, 0xFF)))

_F77 = {name: value for name, value in _F877.items() if name not in ("CMCON", "VRCON", "ADRESL", "ADRESH", "EECON2", "SSPCON2")}
_F77 |= _regs("1E ADRES")
_variant("PIC16F77", "PIC16F877A", regs=_F77, eeprom=0, adc="f77", comparator="", config="f77", i2c_master=False,
         flags=_flags("TMR1:0 TMR2:1 CCP1:2 SSP:3 TX:4 RC:5 AD:6", "CCP2:0"),
         notes=("the SSP of this chip has no I2C master; only SPI is simulated",))
_variant("PIC16F76", "PIC16F77", ports={"A": 0x3F, "B": 0xFF, "C": 0xFF}, analog=_an("A0 A1 A2 A3 A5"))
_variant("PIC16F74", "PIC16F77", flash=4096, ram=((0x20, 0x7F), (0xA0, 0xFF)))
_variant("PIC16F73", "PIC16F76", flash=4096, ram=((0x20, 0x7F), (0xA0, 0xFF)))

_F887 = {name: value for name, value in _F877.items() if name not in ("CMCON", "VRCON")}
_F887 |= _regs("""
8F OSCCON OSCTUNE
95 WPUB IOCB VRCON
9A SPBRGH
105 WDTCON - CM1CON0 CM2CON0 CM2CON1
187 BAUDCON ANSEL ANSELH""")
_add("PIC16F887", family="mid", flash=8192, eeprom=256, regs=_F887,
     ram=((0x20, 0x7F), (0xA0, 0xEF), (0x110, 0x16F), (0x190, 0x1EF)),
     ports={"A": 0xFF, "B": 0xFF, "C": 0xFF, "D": 0xFF, "E": 0x0F},
     pins=_PINS40 | {"MCLR": "E3", "C1P": "A3", "COUT": "A4", "C2OUT": "A5"},
     analog=_an("A0 A1 A2 A3 A5 E0 E1 E2 B2 B3 B1 B4 B0 B5"), adc="f887", comparator="cm0",
     flags=_flags("TMR1:0 TMR2:1 CCP1:2 SSP:3 TX:4 RC:5 AD:6", "CCP2:0 BCL:3 EE:4 C1:5 C2:6"), config="f683",
     timers=(0, 1, 2), ccp=2, usart=True, mssp=True, changes="IOC")
_variant("PIC16F886", "PIC16F887", ports={"A": 0xFF, "B": 0xFF, "C": 0xFF, "E": 0x08},
         analog=_an("A0 A1 A2 A3 A5 - - - B2 B3 B1 B4 B0 B5"))
_variant("PIC16F884", "PIC16F887", flash=4096, ram=((0x20, 0x7F), (0xA0, 0xEF), (0x120, 0x16F)))
_variant("PIC16F883", "PIC16F886", flash=4096, ram=((0x20, 0x7F), (0xA0, 0xEF), (0x120, 0x16F)))

# ------------------------------------------------------------------ enhanced mid-range
_E = _regs("""
00 INDF0 INDF1 PCL STATUS FSR0L FSR0H FSR1L FSR1H BSR WREG PCLATH INTCON
0C PORTA
11 PIR1 PIR2
15 TMR0 TMR1L TMR1H T1CON T1GCON TMR2 PR2 T2CON
8C TRISA
91 PIE1 PIE2
95 OPTION PCON WDTCON OSCTUNE OSCCON OSCSTAT ADRESL ADRESH ADCON0 ADCON1
10C LATA
111 CM1CON0 CM1CON1
116 BORCON FVRCON DACCON0 DACCON1
11D APFCON
18C ANSELA
191 EEADR EEADRH EEDATA EEDATH EECON1 EECON2
199 RCREG TXREG SPBRG SPBRGH RCSTA TXSTA BAUDCON
20C WPUA
211 SSPBUF SSPADD SSPMSK SSPSTAT SSPCON SSPCON2 SSPCON3
291 CCPR1L CCPR1H CCP1CON
391 IOCAP IOCAN IOCAF
FE4 STATUS_SHAD WREG_SHAD BSR_SHAD PCLATH_SHAD FSR0L_SHAD FSR0H_SHAD FSR1L_SHAD FSR1H_SHAD
FED STKPTR TOSL TOSH""")


def _linear(size: int) -> tuple[tuple[int, int], ...]:
    """The 80-byte blocks of the banks; the 16 common bytes are counted in `size`."""
    left, out, bank = size - 16, [], 0
    while left > 0:
        start = bank * 128 + 0x20
        out.append((start, start + min(left, 80) - 1))
        left, bank = left - 80, bank + 1
    return tuple(out)


_EFLAGS = _flags("TMR1:0 TMR2:1 CCP1:2 SSP:3 TX:4 RC:5 AD:6", "BCL:3 EE:4 C1:5")
_add("PIC12F1840", family="enhanced", flash=4096, eeprom=256, regs=_E, ram=_linear(256), ports={"A": 0x3F},
     pins=_pins("INT:A2 T0CKI:A2 T1CKI:A5 MCLR:A3 CCP1:A2 TX:A0 RX:A1 SCK:A1 SCL:A1 SDI:A2 SDA:A2 SDO:A0 SS:A3 C1P:A0 COUT:A2"),
     analog=_an("A0 A1 A2 A4"), adc="f1840", comparator="cme", flags=_EFLAGS, config="enhanced", timers=(0, 1, 2), ccp=1,
     usart=True, mssp=True, pull_ups="WPU", changes="edges")
_E14 = {**_E, **_regs("0E PORTC\n8E TRISC\n10E LATC\n18E ANSELC\n20E WPUC\n113 CM2CON0 CM2CON1")}
_add("PIC16F1823", family="enhanced", flash=2048, eeprom=256, regs=_E14, ram=_linear(128), ports={"A": 0x3F, "C": 0x3F},
     pins=_pins("INT:A2 T0CKI:A2 T1CKI:A5 MCLR:A3 CCP1:C5 TX:C4 RX:C5 SCK:C0 SCL:C0 SDI:C1 SDA:C1 SDO:C2 SS:C3 C1P:A0 COUT:A2"),
     analog=_an("A0 A1 A2 A4 C0 C1 C2 C3"), adc="f1840", comparator="cme", flags=_EFLAGS, config="enhanced",
     timers=(0, 1, 2), ccp=1, usart=True, mssp=True, pull_ups="WPU", changes="edges",
     notes=("the second comparator is not simulated",))
_E25 = {**_E14, **_regs("13 PIR3\n93 PIE3\n298 CCPR2L CCPR2H CCP2CON\n29E CCPTMRS\n415 TMR4 PR4 T4CON\n41C TMR6 PR6 T6CON")}
_EFLAGS2 = _flags("TMR1:0 TMR2:1 CCP1:2 SSP:3 TX:4 RC:5 AD:6", "CCP2:0 BCL:3 EE:4 C1:5", "TMR4:1 TMR6:3")
_variant("PIC16F1825", "PIC16F1823", flash=8192, regs=_E25, ram=_linear(1024), flags=_EFLAGS2, timers=(0, 1, 2, 4, 6), ccp=2,
         pins=CHIPS["PIC16F1823"].pins | {"CCP2": "C3"})
_add("PIC16F1847", family="enhanced", flash=8192, eeprom=256,
     regs={**_E25, **{k: v for k, v in _regs("0D PORTB\n8D TRISB\n10D LATB\n18D ANSELB\n20D WPUB\n394 IOCBP IOCBN IOCBF").items()}},
     ram=_linear(1024), ports={"A": 0xFF, "B": 0xFF},
     pins=_pins("INT:B0 T0CKI:A4 T1CKI:B6 MCLR:A5 CCP1:B3 CCP2:B6 TX:B2 RX:B1 SCK:B4 SCL:B4 SDI:B1 SDA:B1 SDO:B2 SS:B5 C1P:A3 COUT:A3"),
     analog=_an("A0 A1 A2 A3 A4 B6 B7 B5 B4 B3 B2 B1"), adc="f1840", comparator="cme", flags=_EFLAGS2, config="enhanced",
     timers=(0, 1, 2, 4, 6), ccp=2, usart=True, mssp=True, pull_ups="WPU", changes="edges",
     notes=("the second comparator, the second MSSP and CCP3/CCP4 are not simulated",))
for _name in ("IOCAP", "IOCAN", "IOCAF", "PORTC", "TRISC", "LATC", "ANSELC", "WPUC"):
    CHIPS["PIC16F1847"].regs.pop(_name, None)       # interrupt on change is on port B only

# ------------------------------------------------------------------ PIC18
_P18 = _regs("""
F80 PORTA PORTB PORTC PORTD PORTE
F89 LATA LATB LATC LATD LATE
F92 TRISA TRISB TRISC TRISD TRISE
F9D PIE1 PIR1 IPR1 PIE2 PIR2 IPR2
FA6 EECON1 EECON2 EEDATA EEADR
FAB RCSTA TXSTA TXREG RCREG SPBRG
FB1 T3CON TMR3L TMR3H
FBA CCP2CON CCPR2L CCPR2H CCP1CON CCPR1L CCPR1H
FC1 ADCON1 ADCON0 ADRESL ADRESH SSPCON2 SSPCON SSPSTAT SSPADD SSPBUF T2CON PR2 TMR2 T1CON TMR1L TMR1H
FD0 RCON WDTCON LVDCON OSCCON
FD5 T0CON TMR0L TMR0H STATUS FSR2L FSR2H PLUSW2 PREINC2 POSTDEC2 POSTINC2 INDF2 BSR
FE1 FSR1L FSR1H PLUSW1 PREINC1 POSTDEC1 POSTINC1 INDF1 WREG FSR0L FSR0H PLUSW0 PREINC0 POSTDEC0 POSTINC0 INDF0
FF0 INTCON3 INTCON2 INTCON PRODL PRODH TABLAT TBLPTRL TBLPTRH TBLPTRU PCL PCLATH PCLATU STKPTR TOSL TOSH TOSU""")
_PINS18 = _pins("INT:B0 INT1:B1 INT2:B2 T0CKI:A4 T1CKI:C0 CCP1:C2 CCP2:C1 TX:C6 RX:C7 SCK:C3 SDI:C4 SDO:C5 SS:A5 SCL:C3 SDA:C4")
_add("PIC18F452", family="pic18", flash=16384, eeprom=256, regs=_P18, ram=((0, 0x5FF),),
     ports={"A": 0x7F, "B": 0xFF, "C": 0xFF, "D": 0xFF, "E": 0x07}, pins=_PINS18, analog=_an("A0 A1 A2 A3 A5 E0 E1 E2"),
     adc="f877", flags=_flags("TMR1:0 TMR2:1 CCP1:2 SSP:3 TX:4 RC:5 AD:6", "CCP2:0 TMR3:1 BCL:3 EE:4"), config="f452",
     timers=(0, 1, 2, 3), ccp=2, usart=True, mssp=True, open_drain="A4")
_variant("PIC18F252", "PIC18F452", ports={"A": 0x7F, "B": 0xFF, "C": 0xFF}, analog=_an("A0 A1 A2 A3 A5"))
_variant("PIC18F442", "PIC18F452", flash=8192, ram=((0, 0x2FF),))
_variant("PIC18F242", "PIC18F252", flash=8192, ram=((0, 0x2FF),))

_P2520 = {**_P18, **_regs("F9B OSCTUNE\nFB0 SPBRGH\nFB4 CMCON VRCON ECCP1AS PWM1CON BAUDCON\nFC0 ADCON2")}
_add("PIC18F4520", family="pic18", flash=16384, eeprom=256, regs=_P2520, ram=((0, 0x5FF),),
     ports={"A": 0xFF, "B": 0xFF, "C": 0xFF, "D": 0xFF, "E": 0x0F},
     pins=_PINS18 | {"MCLR": "E3", "C1P": "A3", "COUT": "A4", "C2OUT": "A5"},
     analog=_an("A0 A1 A2 A3 A5 E0 E1 E2 B2 B3 B1 B4 B0"), adc="f2520", comparator="cm3",
     flags=_flags("TMR1:0 TMR2:1 CCP1:2 SSP:3 TX:4 RC:5 AD:6", "CCP2:0 TMR3:1 BCL:3 EE:4 CM:6"), config="f2520",
     timers=(0, 1, 2, 3), ccp=2, usart=True, mssp=True)
_variant("PIC18F2520", "PIC18F4520", ports={"A": 0xFF, "B": 0xFF, "C": 0xFF, "E": 0x08},
         analog=_an("A0 A1 A2 A3 A5 - - - B2 B3 B1 B4 B0"))
_USB = ("the USB module is not simulated",)
_variant("PIC18F4550", "PIC18F4520", ram=((0, 0x7FF),), config="f2550", notes=_USB,
         ports={"A": 0x7F, "B": 0xFF, "C": 0xF7, "D": 0xFF, "E": 0x0F},
         pins=CHIPS["PIC18F4520"].pins | {"SCK": "B1", "SCL": "B1", "SDI": "B0", "SDA": "B0", "SDO": "C7"})
_variant("PIC18F2550", "PIC18F4550", ports={"A": 0x7F, "B": 0xFF, "C": 0xF7, "E": 0x08},
         analog=_an("A0 A1 A2 A3 A5 - - - B2 B3 B1 B4 B0"))

# ------------------------------------------------------------------ unimplemented bits
# From the register and reset tables of the data sheets named; only the chips of the sheets that were compared.
def _masks(names: str, cleared: str = "", **groups: str) -> None:
    """`groups`: m3F="T1CON CCP1CON" says that these registers have the bits 0x3F."""
    masks = {name: int(key[1:], 16) for key, text in groups.items() for name in text.split()}
    for name in names.split():
        _variant(name, name, masks=masks, cleared=tuple(cleared.split()))


# DS39582 tables 2-1 and 14-6.
_masks("PIC16F877A PIC16F876A PIC16F874A PIC16F873A", mFD="ADCON0", mCF="ADCON1", m3F="CCP1CON CCP2CON T1CON TRISA",
       m8F="EECON1", m03="PCON", m59="PIE2 PIR2", m7F="T2CON", mF7="TRISE TXSTA", mEF="VRCON")
# DS40044 tables 4-3 to 4-6 and 14-7.
_masks("PIC16F627A PIC16F628A PIC16F648A", m3F="CCP1CON T1CON", m0F="EECON1", m0B="PCON", mF7="PIE1 PIR1 TXSTA", m7F="T2CON",
       mEF="VRCON")
# DS35007 tables 2-1 and 6-4.
_masks("PIC16F84A", m1F="TRISA EECON1")
# DS41190 tables 2-1 and 9-7.
_masks("PIC12F629", "EEADR EEDATA", m5F="CMCON", m7F="EEADR T1CON", m0F="EECON1", mFC="OSCCAL", m03="PCON", mC9="PIE1 PIR1",
       mAF="VRCON", m3F="TRISA", m37="WPUA")
_masks("PIC12F675", "EEADR EEDATA", m5F="CMCON", m7F="EEADR T1CON ANSEL", m0F="EECON1", mFC="OSCCAL", m03="PCON",
       mC9="PIE1 PIR1", mAF="VRCON", m3F="TRISA", m37="WPUA", mCF="ADCON0")
# DS39564 tables 3-3 and 4-2.
_masks("PIC18F452 PIC18F442 PIC18F252 PIC18F242", "EEADR EEDATA", mFD="ADCON0", mCF="ADCON1", m3F="CCP1CON CCP2CON LVDCON TBLPTRU",
       mDF="EECON1", mF5="INTCON2", mDB="INTCON3", m1F="IPR2 PIE2 PIR2 PCLATU", m01="OSCCON WDTCON", m9F="RCON", mBF="T1CON",
       m7F="T2CON TRISA", mF7="TRISE TXSTA")
# DS39631 tables 4-4 and 5-2.
_P18_MASKS = dict(m3F="ADCON0 ADCON1 CCP2CON TBLPTRU", mBF="ADCON2 LVDCON", mFB="BAUDCON", mDF="EECON1 IPR2 PIE2 PIR2 OSCTUNE RCON",
                  mF5="INTCON2", mDB="INTCON3", m1F="PCLATU", m7F="T2CON", mF7="TRISE", m07="LATE", m01="WDTCON")
_masks("PIC18F4520", "EEADR EEDATA FSR0H FSR1H FSR2H", **_P18_MASKS)
_masks("PIC18F2520", "EEADR EEDATA FSR0H FSR1H FSR2H", **{**_P18_MASKS, "m3F": _P18_MASKS["m3F"] + " CCP1CON"})
# DS41453 table 3-8.
_masks("PIC16F1847", "EEADR EEADRH FSR0H FSR1H", m7F="ADCON0 EEADRH T2CON T4CON T6CON", mF7="ADCON1 CM1CON0 CM2CON0",
       m1F="ANSELA DACCON1", mFE="ANSELB", mDB="BAUDCON", m81="BORCON", mF3="CM1CON1 CM2CON1", mED="DACCON0", m3F="EEDATH OSCTUNE WDTCON",
       mDF="LATA", mFB="OSCCON", mCF="PCON", mF9="PIE2 PIR2", m3A="PIE3 PIR3", mFD="T1CON", m20="WPUA")

# A port that the package does not have has no registers.
for _chip in list(CHIPS):
    _gone = {kind + letter for letter in "ABCDE" if letter not in CHIPS[_chip].ports for kind in ("PORT", "TRIS", "LAT")}
    if _gone & CHIPS[_chip].regs.keys():
        _variant(_chip, _chip, regs={name: at for name, at in CHIPS[_chip].regs.items() if name not in _gone})
