delay:  movlw 3
        movwf d1
d_outer: call inner
        decfsz d1, f
        goto d_outer
        return
inner:  movlw 20
        movwf d1+1
d_inner: decfsz d1+1, f
        goto d_inner
        return
