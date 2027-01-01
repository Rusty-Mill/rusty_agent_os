ENTRY(start)
PHDRS {
    code PT_LOAD FLAGS(5);
    data PT_LOAD FLAGS(6);
}
SECTIONS {
    . = 0xd000;
    .text : { KEEP(*(.start)) *(.text .text.* .rodata .rodata.*) } :code
    ASSERT(start == 0xd000 && . <= 0xe000, "invalid code range")
    . = 0x35000;
    .data : { *(.data .data.* .got .got.*) } :data
    .bss (NOLOAD) : { *(.bss .bss.* COMMON) } :data
    ASSERT(. <= 0x36000, "data exceeds one page")
    /DISCARD/ : { *(.eh_frame* .comment .note*) }
}
