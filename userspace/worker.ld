ENTRY(supervisor)
SECTIONS {
    . = 0xd000;
    .text : { KEEP(*(.start)) *(.text .text.*) }
    .rodata : { *(.rodata .rodata.* .got .got.*) }
    .mutable : { *(.data .data.* .bss .bss.* COMMON) }
    ASSERT(supervisor == 0xd000, "unexpected task entry")
    ASSERT(SIZEOF(.mutable) == 0, "task must use only stack for mutable storage")
    ASSERT(. <= 0xe000, "task exceeds one RX page")
    /DISCARD/ : { *(.eh_frame* .comment .note*) }
}
