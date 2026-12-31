# SeaBIOS loads the entire flat image at physical 0x7c00.
.section .boot,"ax"
.code16
.global _start
_start:
    cli
    xor %ax, %ax
    mov %ax, %ds
    mov %ax, %es
    mov %ax, %ss
    mov $0x7c00, %sp
    cld

    # Fill 0x4000..0x4a00 with at most 128 legacy E820 records.
    # Pass zero records on any error, never a truncated map.
    xor %ebx, %ebx
    xor %bp, %bp
    mov $0x4000, %di
next:
    mov $0xe820, %eax
    mov $0x534d4150, %edx
    mov $20, %ecx
    int $0x15
    jc bad_map
    cmp $0x534d4150, %eax
    jne bad_map
    cmp $20, %ecx
    jne bad_map
    inc %bp
    add $20, %di
    test %ebx, %ebx
    jz enter
    cmp $128, %bp
    jb next
bad_map:
    xor %bp, %bp
enter:
    cli
    cld
    in $0x92, %al
    and $0xfe, %al
    or $2, %al                 # fast A20, no reset
    out %al, $0x92

    # PML4 -> PDPT -> PD -> one 2 MiB supervisor RW huge page.
    xor %eax, %eax
    mov $0x1000, %di
    mov $3072, %cx
    rep stosl
    movl $0x2003, 0x1000
    movl $0x3003, 0x2000
    movl $0x0083, 0x3000
    lgdt descriptor
    mov $0x20, %eax           # CR4.PAE
    mov %eax, %cr4
    mov $0x1000, %eax
    mov %eax, %cr3
    mov $0xc0000080, %ecx
    rdmsr
    or $0x100, %eax           # EFER.LME
    wrmsr
    mov %cr0, %eax
    or $0x80000001, %eax      # paging and protected mode
    mov %eax, %cr0
    ljmp $8, $long_mode

.balign 8
gdt:
    .quad 0, 0x00af9a000000ffff, 0x00cf92000000ffff
descriptor:
    .word descriptor - gdt - 1
    .long gdt

.code64
long_mode:
    mov $16, %ax
    mov %ax, %ss
    mov %ax, %ds
    mov %ax, %es
    mov $0x80000, %esp
    mov $0x4000, %edi
    movzwl %bp, %esi
    call kernel_main
