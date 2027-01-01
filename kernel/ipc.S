# Legacy QEMU PC, one CPU. Remap the two PICs with IF clear. Only
# IRQ0 can reach the CPU. Preserve RDI (the boot argument).
init_timer:
    mov $0x11, %al
    out %al, $0x20
    out %al, $0xa0
    mov $0x20, %al
    out %al, $0x21
    mov $0x28, %al
    out %al, $0xa1
    mov $4, %al
    out %al, $0x21
    mov $2, %al
    out %al, $0xa1
    mov $1, %al
    out %al, $0x21
    out %al, $0xa1
    mov $0xff, %al
    out %al, $0xa1
    mov $0xfe, %al
    out %al, $0x21
    # PIT channel zero, rate generator, divisor 11932 (~100 Hz).
    mov $0x34, %al
    out %al, $0x43
    mov $11932, %ax
    out %al, $0x40
    mov %ah, %al
    out %al, $0x40
    ret

ticks_left: .byte 0
service_tick:
    cmpq $0x23, 8(%rsp)
    jne fail
    push %rax
    mov $0x20, %al
    out %al, $0x20            # EOI before resuming either task
    pop %rax
    cmpq $0x60000, tss+4(%rip)
    jne job_tick
    decb ticks_left(%rip)
    jz expired
    iretq
expired:
    # Drop the incomplete invocation. The IRQ frame has no error word.
    cld
    sub $8, %rsp
    call abort_service
    mov $0x303, %eax
    jmp resume_peer

# The timer can interrupt any instruction. Save all 15 integer registers;
# hardware already saved RIP, CS, RFLAGS, RSP and SS. No red zone here.
job_tick:
    cld
    push %rax
    push %rbx
    push %rcx
    push %rdx
    push %rbp
    push %rsi
    push %rdi
    push %r8
    push %r9
    push %r10
    push %r11
    push %r12
    push %r13
    push %r14
    push %r15
    xor %esi, %esi
    jmp schedule
job_exit:
    # Owner is selected by the TSS, never by a user-supplied ID.
.ifdef registry
    mov %rax, %rcx
    shr $60, %rcx
.ifdef directory
    cmp $6, %ecx
    jae mail_call
.endif
    cmp $4, %ecx
    je mail_call
    cmp $5, %ecx
    je mail_call
    cmp $0x1610, %rax
    jb byte_mail
    cmp $0x1612, %rax
    jbe mail_call
    cmp $0x1621, %rax
    jb byte_mail
    cmp $0x1628, %rax
    jbe mail_call
byte_mail:
    cmp $0x1600, %rax
    je mail_call
    cmp $0x1000000, %rax
    jb not_mail
    cmp $0x100ffff, %rax
    ja not_mail
mail_call:
    call mailbox
    cmp $0x324, %rax
    jne restore
    mov $2, %esi
    jmp schedule
not_mail:
.endif
    cmp $0xb00, %rax
    jne check_exit
    mov %rsi, %rdi
    call allocate_page
    jmp restore
check_exit:
    cmp $0x700, %rax
    jb job_failed
.ifdef agents
    cmp $0x8ff, %rax              # 0x8xx: successful record byte
.else
    cmp $0x7ff, %rax
.endif
    ja job_failed
    mov %rax, %rsi
schedule:
    mov tss+4(%rip), %rdi
    call rotate
    btr $63, %rax                 # strip rotate's stack selector tag
    jnc resume_peer
restore_job:
    mov %rax, tss+4(%rip)
    lea -160(%rax), %rsp
    pop %r15
    pop %r14
    pop %r13
    pop %r12
    pop %r11
    pop %r10
    pop %r9
    pop %r8
    pop %rdi
    pop %rsi
    pop %rbp
    pop %rdx
    pop %rcx
    pop %rbx
    pop %rax
    iretq

# INT 81h. Save the SysV nonvolatile registers below the hardware frame.
# The caller declares all volatile registers clobbered. RSP0 identifies
# the current task; the peer frame stays parked while the service runs.
ipc_gate:
    cmpq $0x23, 8(%rsp)
    jne fail
    cld
    push %rbx
    push %rbp
    push %r12
    push %r13
    push %r14
    push %r15
    sub $8, %rsp
    mov %rax, %rdi
    mov tss+4(%rip), %rsi
.ifdef directory
    cmp $0x88000, %rsi
    je job_exit
    cmp $0x90000, %rsi
    je job_exit
.endif
    cmp $0x50000, %rsi
    je job_exit
    cmp $0x40000, %rsi
    je job_exit
    call dispatch
.ifdef directory
    cmp $0x88001, %rax
    je resume_receive
    cmp $0x90001, %rax
    je resume_receive
    cmp $0x88000, %rax
    je restore_job
    cmp $0x90000, %rax
    je restore_job
.endif
.ifdef registry
    cmp $0x40001, %rax
    je resume_receive
    cmp $0x50001, %rax
    jne ordinary_dispatch
resume_receive:
    dec %rax
    mov %rax, tss+4(%rip)
    lea -96(%rax), %rsp
    mov (%rsp), %rax
    jmp restore
ordinary_dispatch:
.endif
    cmp $0x40000, %rax
    je restore_job
    cmp $0x50000, %rax
    je restore_job
    cmp $0x100, %rax
    jb resume_peer
    cmp $0x200, %rax
    jae restore
    # Fresh service invocation: no peer registers, private zeroed stack.
    movq $0x60000, tss+4(%rip)
    movzbl %al, %edi
    mov $1, %esi
    xor %eax, %eax
    xor %ebx, %ebx
    xor %ecx, %ecx
    xor %edx, %edx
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
    pushq $0x21ff8
    movb $3, ticks_left(%rip)
    pushq $0x202              # CPL3 service, IOPL zero
    pushq $0x23
    pushq $0xd000
    iretq
service_denied:
service_invalid:
    pushq $0                  # normalize #UD to the #GP / #PF layout
# #GP and #PF push an additional error word. Never resume a kernel fault or
# mistake a peer fault for a service failure. Discard the entire frame.
service_fault:
    cmpq $0x23, 16(%rsp)
    jne fail
    cmpq $0x60000, tss+4(%rip)
    je abort_active
.ifdef directory
    cmpq $0x88000, tss+4(%rip)
    je job_failed
    cmpq $0x90000, tss+4(%rip)
    je job_failed
.endif
    cmpq $0x50000, tss+4(%rip)
    je job_failed
    cmpq $0x40000, tss+4(%rip)
    jne fail
job_failed:
    cld
    mov $1, %esi
    jmp schedule
abort_active:
    cld
    call abort_service
resume_peer:
    movq $0x70000, tss+4(%rip)
    mov $0x70000-96, %esp
restore:
    # Do not expose service or kernel scratch registers to the caller.
    xor %edi, %edi
    xor %esi, %esi
    xor %ecx, %ecx
    xor %edx, %edx
    xor %r8d, %r8d
    xor %r9d, %r9d
    xor %r10d, %r10d
    xor %r11d, %r11d
    add $8, %rsp
    pop %r15
    pop %r14
    pop %r13
    pop %r12
    pop %rbp
    pop %rbx
    iretq
