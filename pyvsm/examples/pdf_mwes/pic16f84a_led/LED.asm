; PyVSM example firmware: PIC16F84A LED blinker on RB0.
; SPDX-License-Identifier: GPL-3.0-or-later
; Copyright (C) 2026 Foad S. Farimani
;
; Written for PyVSM. It gives the behaviour of the PROTEUS-d.pdf exercise (an
; LED on RB0, about 0.59 s on and 0.59 s off at 4 MHz) without using that
; listing. Build with gpasm: gpasm LED.asm -> LED.hex
;
; Half period = HALF_PERIOD_COUNT x 256 x (256 x 3 + 2) instruction cycles,
; about 591 k cycles = 0.591 s at 1 MIPS for a count of 3.

        processor 16f84a
        #include <p16f84a.inc>
        __config _HS_OSC & _WDT_OFF & _PWRTE_ON & _CP_OFF

HALF_PERIOD_COUNT equ d'3'      ; outer passes of the 256 x 256 delay

        cblock 0x0C
            fine
            coarse
            passes
        endc

        org     0x000
reset   bcf     STATUS, RP0
        clrf    PORTB           ; LED off before the pin becomes an output
        bsf     STATUS, RP0     ; bank 1: every port pin is an output
        clrf    TRISA
        clrf    TRISB
        bcf     STATUS, RP0

blink   bsf     PORTB, 0        ; LED on
        movlw   HALF_PERIOD_COUNT
        call    pause
        bcf     PORTB, 0        ; LED off
        movlw   HALF_PERIOD_COUNT
        call    pause
        goto    blink

; pause: W x 65536 passes of a three-cycle decrement loop
pause   movwf   passes
        clrf    coarse
        clrf    fine
spin    decfsz  fine, f
        goto    spin
        decfsz  coarse, f
        goto    spin
        decfsz  passes, f
        goto    spin
        return

        end
