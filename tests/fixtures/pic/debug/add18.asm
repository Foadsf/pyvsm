        list p=18f452
f       equ 1
STATUS  equ 0xFD8
Z       equ 2
        global add_two
        extern total
        code
add_two: rcall add_one
        rcall add_one
        return
add_one: incf total, f, 0
        btfsc STATUS, Z, 0
        incf total+1, f, 0
        return
        end
