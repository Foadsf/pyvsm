; Built with gpasm 1.5.2:  gpasm -o blink.hex blink.asm
        list p=16f877a
        include <p16f877a.inc>
        __CONFIG _HS_OSC & _WDT_OFF & _LVP_OFF
        cblock 0x20
        count, ticks, d1:2
        endc
        cblock 0x70
        w_save
        endc
toggle  macro
        movlw 1
        xorwf PORTB, f
        endm
        org 0
        goto start
        org 4
        movwf w_save
        incf ticks, f
        bcf INTCON, T0IF
        swapf w_save, f
        swapf w_save, w
        retfie
start:  banksel TRISB
        bcf TRISB, 0
        movlw 0x08
        movwf OPTION_REG
        banksel PORTB
        movlw 0xA0
        movwf INTCON
main:   toggle
        toggle
        call delay
        incf count, f
        goto main
        include "delay.inc"
        org 0x2100
        de 1, 2, 3, 4
        end
