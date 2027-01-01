; Built with gputils 1.5.2:  gpasm -c main18.asm && gpasm -c add18.asm && gplink -o two18.hex main18.o add18.o
        list p=18f452
        include <p18f452.inc>
        global total
        extern add_two
        udata_acs
total   res 2
RST     code 0x0000
        goto main
        code
main:   clrf total, 0
        clrf total+1, 0
loop:   call add_two
        movff total, PORTB
        goto loop
        end
