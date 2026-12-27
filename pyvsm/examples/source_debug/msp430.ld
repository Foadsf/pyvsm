ENTRY(reset)
MEMORY {
  RAM (rwx) : ORIGIN = 0x0200, LENGTH = 512
  FLASH (rx) : ORIGIN = 0xC000, LENGTH = 0x3FE0
  TIMER_VECTOR (r) : ORIGIN = 0xFFF2, LENGTH = 2
  RESET_VECTOR (r) : ORIGIN = 0xFFFE, LENGTH = 2
}
SECTIONS {
  .text : { KEEP(*(.reset)) *(.text*) *(.rodata*) } > FLASH
  .timer_vector : { KEEP(*(__interrupt_vector_9)) } > TIMER_VECTOR
  .reset_vector : { KEEP(*(.resetvec)) } > RESET_VECTOR
  .bss (NOLOAD) : { _sbss = .; *(.bss*) *(COMMON) . = ALIGN(2); _ebss = .; } > RAM
}
