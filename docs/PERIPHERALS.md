# Peripheral parts

60 sensors, converters, memories, clocks, displays, controls and communication parts answer the firmware of a controller in the circuit. They are in **Pick Devices** (`Ctrl+P`) and in the DEVICES list; type `sensors` or `BME280` to find them. Four samples show them with firmware and its C source (`pyvsm/examples/peripherals`): **Samples > ATmega328P Weather Station**, **Signal Generator**, **LCD Thermometer** and **Colour Mixer**.

## Use

- Connect VCC and GND, the bus and, for I2C, a pull-up resistor on SCL and on SDA. A bus without a pull-up does not work here either, and the controller's message says so.
- Double-click a part to set its address, the measured quantity or its contents. This also works during a run: give a BME280 another temperature and the firmware reads it at its next conversion. The part keeps its registers.
- During a run the part shows its state below the symbol, and displays show their picture. A supply that is too low or too high for the part is reported there in red.
- A double-click on a memory or an SD card lets you choose a file with its contents. The file is only read; what the firmware writes is gone after the run. Without a file an SD card holds an empty FAT16 volume of 32 MB.
- During a run the mouse wheel turns the rotary encoder and changes the temperature of a TMP36 and the light on an LDR. A click presses the encoder. Drag the joystick to move it; it springs back, and a click presses it. A click on the HC-SR501 starts and ends the motion. Ctrl+click holds a button down.
- Parts also work without a controller: a GPS receiver on a Virtual Terminal, or an HC-SR04 on a pulse source.

## Parts

| Group | Parts |
|---|---|
| Converters | ADS1115, ADS1015, MCP3008, MCP3208, HX711 (ADC); MCP4725, MCP4728, MCP4922 (DAC); AD9833 (waveform generator); AD5241, MCP41010 (digital potentiometers); PCF8591 (ADC and DAC); INA219, INA260, PAC1921 (power monitors) |
| Sensors | BME280, BMP280, BMP180, LM75, MCP9808, DS18B20, DHT22/DHT11, SHT31, MAX31855, HC-SR04, CAP1188, TMP102, BH1750 (light), MPU-6050 (acceleration and rotation), HC-SR501 (motion) |
| Controls | rotary encoder (KY-040), joystick (KY-023) |
| Clocks, memory, I/O | DS1307, DS3231, PCF8563, 24C256, W25Q32, SD card (SPI mode), MCP23017, PCF8574, PCA9685, 25LC010 to 25LC1024, 23LC1024, DS1302, MCP23S17, MCP23008, PCF8575 |
| Displays | SSD1306 OLED (I2C), HD44780 character LCD from 16x1 to 40x2 with 4 or 8 data lines, MAX7219 (digits or matrix), TM1637, KS0108 128x64 graphic LCD (parallel), PCD8544 (Nokia 5110), ST7735 128x160 and ILI9341 240x320 colour TFT (SPI), WS2812B LEDs (up to 256 in a part, parts can be chained) |
| Communication | GPS receiver, RFID reader (serial), DMX512 receiver, MCP2515 with CAN transceiver |

## Buses of the controllers

| Controller | I2C | SPI |
|---|---|---|
| ATmega328P, built-in core (the other ATmega on their own TWI and SPI pins) | TWI on PC4, PC5 | SPI on PB3, PB4, PB5 |
| ATtiny25/45/85 | USI: SDA PB0, SCL PB2 | USI: DO PB1, DI PB0, clock PB2 |
| ATtiny24/44/84 | USI: SDA PA6, SCL PA4 | USI: DO PA5, DI PA6, clock PA4 |
| STM32F407 | I2C1 on PB6/PB7 (AF4) | SPI1 on PA5/PA6/PA7 or PB3/PB4/PB5 (AF5), 8 and 16 bits |
| MSP430G2553 | USCI_B0 on P1.6, P1.7 | USCI_B0 on P1.5, P1.6, P1.7; USCI_A0 on P1.4, P1.1, P1.2 |
| PIC with MSSP (16F87x, 16F88x, 16F1xxx, PIC18F) | MSSP on its SCL and SDA pins (16F877A, 18F452: RC3, RC4) | MSSP on SCK, SDI, SDO (16F877A, 18F452: RC3, RC4, RC5) |
| AT89C51 | by software | by software |

Every core can also move the bits by software. A controller can also be the target of another one, see [LIVE_SIMULATION.md](LIVE_SIMULATION.md#controllers-that-talk-to-each-other); there is no arbitration between several controllers of one bus. The PIC chips work as the controller only. The STM32F103 and STM32F4 parts move data by DMA as well. The parts need a built-in core; simavr and gpsim (the parameter *Core*) exchange their pins every few milliseconds, too late for an answer, and the window says so.

## How it works

- Every pin of a part is in the ngspice circuit like that of a controller: resistances to its supply, a voltage source behind 1 ohm for an analog output, 10 Mohm for an input. Measured voltages come from the circuit.
- The answer to a clock edge is needed within a fraction of a microsecond. So the levels of the nets between controllers and parts are also worked out directly, from the pins and resistors on the net. The two agree as long as nothing but pins, resistors, capacitors and instruments is on the net. With other parts on it, the level that ngspice found last counts, which is up to 1 ms old: an I2C level shifter with a MOSFET does not work at normal bus speeds.
- A bus that nobody looks at is not solved by ngspice, and whole bytes are exchanged at their real time. A probe, an instrument or a net breakpoint on the bus brings its waveform back, and it then costs time: 20 parts on a bus of 400 kHz run about eight times slower. The firmware reads the same in both cases; the tests compare them.
- A picture for a TFT is many bytes. With the compiled core an AVR passes them on in bulk: the Colour Mixer sample draws its screen in about real time, where single bytes gave 0.04 simulated seconds per second of processor time. Three things prevent that: an instrument or a probe on the bus, an SPI interrupt for every byte, and a run without the compiled core. Firmware that raises chip select or switches D/C for every pixel gains less, for the queue ends there.
- An analog input of a part follows the circuit with a delay of up to 1 ms, like the ADC of a controller. Firmware that sets a DAC and reads an ADC within microseconds gets the previous voltage.

## Limits

- The supply current is that of a constant resistance, not of the operating state. Outputs have fixed resistances.
- Not modelled: the alert pins of ADS1115, MCP9808 and SHT31, the fault queue of the LM75, averaging and conversion time of the INA219, gain and analog output of the PAC1921, filter and standby time of the BME280, the alarms of the DS3231 and PCF8563 with the timer and clock output of the PCF8563 (firmware that waits for an alarm on SQW or INT waits forever), scrolling of the SSD1306, error counters, sleep and one-shot mode of the MCP2515, the motion processor (DMP), the auxiliary bus and the self-test of the MPU-6050, the interrupt mode and the fault queue of the TMP102, reading the picture memory of the TFTs (and their ID with command 04), the busy time of the KS0108, the write-protect and hold pins of the SPI memories, dual and quad modes of the 23LC1024, the minute of warming up of the HC-SR501, contact bounce of the controls.
- A TFT keeps 16 bits per pixel; 18-bit colours lose their lowest bit. A command that comes too soon after a reset or after waking gives a message: 120 ms on the ST7735, 5 ms on the ILI9341. The glass is mounted as on the usual modules: MADCTL 0xC0 is upright for the ST7735 and 0x48 for the ILI9341. Modules whose picture is shifted by a few dots need the offset 2,1.
- The reset pin of a display has to be high: connect it to the controller or to the supply. A part that is held in reset says so.
- WS2812B: a pulse longer than 0.55 us is a one, and a pause of 50 us shows the colours; newer batches of the real part want 280 us.
- CAN frames pass between the MCP2515 parts on one CANH net with their duration but without stuff bits and without a waveform. A frame that nobody acknowledges is repeated and reported.
- The STM32F407 symbol has four more pins than before (PA6, PA7, PB6, PB7) and the MSP430G2553 two (P1.6, P1.7), below the old ones. A wire of an older project that ran through these places is now connected to the pin: move the wire.
- Capacitances on a bus slow the edges in the waveform but not the exchange of data: a bus that would be too slow because of weak pull-ups still works here.

## How it was checked

The tests run C firmware on the ATmega328P, STM32F407 and MSP430G2553 and hand-written code on the AT89C51 (`tests/test_parts.py`, `tests/fixtures/parts`). The programs use the registers and formulas of the data sheets, for example the integer compensation of the BME280, 1-Wire search, FAT16 boot sector, CAN filters and the busy flag of the LCD, and the results are compared with the values set at the parts. Firmware talked to 57 of the 60 parts; ADS1015, BMP180 and the RFID reader were only run without firmware. The start-up sequences and orientations of the TFTs are those of the usual libraries, written anew; no library itself was run (`tests/test_more_parts.py`). Firmware and models have the same author, so a misread data sheet could be in both. No published driver library and no real part was used for comparison.