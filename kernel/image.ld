ENTRY(_start)
SECTIONS {
    . = 0x7c00;
    .boot : { KEEP(*(.boot)) }
    .text : { *(.text .text.*) }
    .rodata : { *(.rodata .rodata.*) }
    .data : { *(.data .data.* .got .got.*) }
    .bss : { *(.bss .bss.* COMMON) }
    ASSERT(SIZEOF(.bss) == 0, "loader does not initialize BSS")
    ASSERT(. <= 0xd000, "kernel overlaps task page")
    .task 0xd000 : { KEEP(*(.task)) }
    ASSERT(SIZEOF(.task) <= 4096, "task exceeds RX page")
    /* WSP2 uses supervisor pages instead of unreachable built-in jobs. */
    .history 0xe000 : { *(.history) }
    ASSERT(SIZEOF(.history) <= 7168, "history exceeds boot payload")
    .alpha 0xe000 : { KEEP(*(.alpha)) }
    .beta 0xf000 : { KEEP(*(.beta)) }
    ASSERT(SIZEOF(.history) == 0 || (SIZEOF(.alpha) == 0 && SIZEOF(.beta) == 0), "cannot share history with built-in jobs")
    ASSERT(SIZEOF(.alpha) <= 4096, "alpha exceeds one page")
    ASSERT(SIZEOF(.beta) <= 3072, "beta exceeds remaining boot payload")
    ASSERT(. <= 0xfc00, "kernel exceeds 32 KiB El Torito load")
    /DISCARD/ : { *(.eh_frame* .comment .note*) }
}
