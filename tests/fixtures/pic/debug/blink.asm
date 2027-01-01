; Built with gpasm 1.5.2:  gpasm -o blink.hex blink.asm
        list p=16f877a
; The few names it needs stand here: with the device header of the assembler its symbols would be in blink.cod.
w       equ 0
f       equ 1
PORTB   equ 0x06
INTCON  equ 0x0B
OPTION_REG equ 0x81
TRISB   equ 0x86
T0IF    equ 2
        __CONFIG 0x3F7A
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
