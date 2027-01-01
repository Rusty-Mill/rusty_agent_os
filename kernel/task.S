# Included in .boot by entry.S for userspace images.
.balign 16
tss:
    .long 0
    .quad 0x70000             # RSP0: separate kernel stack for INT
    .zero 90
    .word 104                 # no I/O permissions bitmap within TSS limit

.balign 16
idt:
.ifdef m1
    .zero 6 * 16
    .word service_invalid, 8
    .byte 0, 0x8e             # invalid opcode (no error word)
    .zero 10
    .zero (13 - 7) * 16
    .word service_fault, 8
    .byte 0, 0x8e             # general protection
    .zero 10
    .word service_fault, 8
    .byte 0, 0x8e             # hardware page fault only
    .zero 10
    .zero (32 - 15) * 16
    .word service_tick, 8
    .byte 0, 0x8e             # IRQ0 only; not callable via user INT
    .zero 10
    .zero (128 - 33) * 16
.else
    .zero 128 * 16
.endif
    .word serial_gate, 8
    .byte 0, 0xee             # present, DPL3, 64-bit interrupt gate
    .zero 10
.ifdef m1
    .word ipc_gate, 8
    .byte 0, 0xee
    .zero 10
.endif
idtr:
    .word idtr - idt - 1
    .quad idt

.global launch_task
launch_task:
.ifdef m1
    # The last RX page extends past the 32 KiB BIOS payload. Clear its
    # uncovered tail before any job can read stale firmware bytes.
    push %rdi
    mov $0xfc00, %edi
    mov $128, %ecx
    xor %eax, %eax
    rep stosq
    pop %rdi
    call init_timer
    # No FPU context switching in this integer-only fixture.
    mov %cr0, %rax
    or $8, %rax
    mov %rax, %cr0
.endif
    # RDI holds the boot argument. Clear the initial writable user page.
    mov %rdi, %rsi
    mov $0x20000, %edi
    mov $512, %ecx
    xor %eax, %eax
    rep stosq
    mov %rsi, %rdi
    mov $40, %ax
    ltr %ax
    lidt idtr(%rip)
    mov $0x1b, %ax
    mov %ax, %ds
    mov %ax, %es
    mov %ax, %fs
    mov %ax, %gs
    # Pass only RDI, not stale general registers from firmware or Rust.
    xor %eax, %eax
    xor %ebx, %ebx
    xor %edx, %edx
    xor %esi, %esi
    xor %ebp, %ebp
    xor %r8d, %r8d
    xor %r9d, %r9d
    xor %r10d, %r10d
    xor %r11d, %r11d
    xor %r12d, %r12d
    xor %r13d, %r13d
    xor %r14d, %r14d
    xor %r15d, %r15d
    pushq $0x1b
    pushq $0x20ff8            # SysV entry alignment; supervisor never returns
    pushq $2                  # IF=0, IOPL=0
    pushq $0x23
    pushq $0xd000
    iretq

# Interrupt frame: RIP, CS, RFLAGS, RSP, SS. Only accept task calls.
# No user pointers, port selection or user-controlled kernel stack.
serial_gate:
    cmpw $0x23, 8(%rsp)
    jne fail
.ifdef m1
    cmpq $0x70000, tss+4(%rip)
    jne service_denied
.endif
    push %rdx
    mov $0x3fd, %dx
    cmp $256, %rax
    je receive
    ja fail
    push %rax
1:
    in %dx, %al
    test $0x20, %al
    jz 1b
    pop %rax
    mov $0x3f8, %dx
    out %al, %dx
    pop %rdx
    iretq
receive:
    in %dx, %al
    test $1, %al
    jz receive
    mov $0x3f8, %dx
    in %dx, %al
    movzbl %al, %eax
    pop %rdx
    iretq
fail:
    cli
    hlt
    jmp fail

.ifdef m1
    .include "kernel/ipc.S"
    .ifndef history
    .section .alpha,"a"
    .incbin "alpha.bin"
    .section .beta,"a"
    .incbin "beta.bin"
    .endif
.endif
.section .task,"ax"
    .incbin "worker.bin"
