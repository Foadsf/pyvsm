; Minimal native firmware, using the installed PIC12F629 gpasm conventions.
    list p=12f629
    include <p12f629.inc>
    __CONFIG _INTRC_OSC_NOCLKOUT & _WDT_OFF & _PWRTE_OFF & _MCLRE_OFF & _CP_OFF & _CPD_OFF
    org 0
    movlw 7
    movwf CMCON
    bsf STATUS, RP0
    movlw 0x3e
    movwf TRISIO
    bcf STATUS, RP0
loop:
    btfsc GPIO, 1
    goto drive_low
    bsf GPIO, 0
    goto loop
drive_low:
    bcf GPIO, 0
    goto loop
    end
