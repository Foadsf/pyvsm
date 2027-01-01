        list p=18f452
        include <p18f452.inc>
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
