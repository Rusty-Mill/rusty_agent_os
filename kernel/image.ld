ENTRY(_start)
SECTIONS {
    . = 0x7c00;
    .boot : { KEEP(*(.boot)) }
    .text : { *(.text .text.*) }
    .rodata : { *(.rodata .rodata.*) }
    .data : { *(.data .data.* .got .got.*) }
    .bss : { *(.bss .bss.* COMMON) }
    ASSERT(SIZEOF(.bss) == 0, "loader does not initialize BSS")
    ASSERT(. <= 0xfc00, "kernel exceeds 32 KiB El Torito load")
    /DISCARD/ : { *(.eh_frame* .comment .note*) }
}
