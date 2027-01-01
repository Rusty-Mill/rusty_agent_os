#![no_std]
#![no_main]

extern crate alloc;
mod heap;

use alloc::{boxed::Box, string::String, vec::Vec};
use core::arch::asm;
use core::panic::PanicInfo;

#[panic_handler]
fn panic(_: &PanicInfo) -> ! {
    // Intentional invalid opcode: terminate only this job.
    unsafe { asm!("ud2", options(noreturn)) }
}

fn exit(op: u64) -> ! {
    // SAFETY: jobs never return from the scalar syscall gate.
    unsafe { asm!("int 0x81", in("rax") op, options(noreturn)) }
}

fn allocate() -> u64 {
    let mut op = 0xb00_u64;
    // SAFETY: scalar syscall; kernel preserves SysV callee saves.
    unsafe { asm!("int 0x81", inout("rax") op, clobber_abi("C")) }
    op
}

// The image, not the assigned slot, determines the transformation.
#[cfg(alpha)]
const MASK: u64 = 0x12;
#[cfg(beta)]
const MASK: u64 = 0x34;

#[no_mangle]
#[link_section = ".start"]
extern "C" fn supervisor(seed: u64, page: usize) -> ! {
    for index in 0..4 {
        if allocate() != 0x24000 + index * 4096 {
            panic!()
        }
    }
    if allocate() != 0x300 {
        panic!()
    }
    let scratch = 0x24000 as *mut u64;
    let marker = page as u64 | seed;
    // SAFETY: four successful calls map consecutive private writable pages.
    unsafe {
        for i in 0..2048 {
            if scratch.add(i).read_volatile() != 0 {
                panic!()
            }
            if i < 512 {
                scratch.add(i).write_volatile(marker);
            }
        }
    }
    if seed == 251 {
        // CPL3 protection probes. The direct physical alias must be supervisor
        // only. Heap instruction fetch must fault before reaching UD2.
        #[cfg(alpha)]
        unsafe {
            asm!("mov rax, [0x200000]", out("rax") _);
            panic!()
        }
        #[cfg(beta)]
        unsafe {
            (0x25100 as *mut u16).write_volatile(0x0b0f);
            asm!("jmp rax", in("rax") 0x25100_u64, options(noreturn))
        }
    }
    if seed == 252 {
        // Deliberate user-mode probes: alpha must not see beta's physical
        // alias, and beta must not be able to write its own RX entry.
        unsafe {
            #[cfg(alpha)]
            asm!("mov rax, [0xf000]", out("rax") _);
            #[cfg(beta)]
            asm!("mov byte ptr [0xd000], 0");
        }
        panic!()
    }
    if seed == 0 && page == 0x23000 {
        // Intentional CPL3 read of the other runnable job's private page.
        unsafe { asm!("mov rax, [0x22000]", out("rax") _) }
        panic!()
    }
    if seed == 254 && page == 0x22000 {
        exit(0x100); // A job must not inherit the peer's service grant.
    }
    if (seed == 255 && page == 0x22000) || (seed == 253 && page == 0x23000) {
        loop {
            core::hint::spin_loop();
        }
    }
    let mut bytes = Vec::<u8>::new();
    if bytes.try_reserve_exact(6000).is_err() {
        panic!()
    }
    for i in 0..6000 {
        bytes.push((i as u8) ^ seed as u8);
    }
    let text = String::from("task");
    let boxed = Box::new(marker);
    if bytes.try_reserve_exact(16384).is_ok() {
        panic!()
    }
    // SAFETY: the low two words in this private stack page are reserved for
    // the tick mirror and progress counter. No yield or syscall in the loop.
    unsafe {
        asm!(
            "xor eax, eax",
            "2: inc rax",
            "inc qword ptr [{base} + 8]",
            "pause",
            "cmp qword ptr [{base}], 4",
            "jb 2b",
            "cmp rax, qword ptr [{base} + 8]",
            "je 3f",
            "ud2",
            "3:",
            base = in(reg) page,
            out("rax") _,
        );
    }
    // Both scheduled tasks use the same scratch VA across timer switches.
    for i in 0..512 {
        if unsafe { scratch.add(i).read_volatile() } != marker {
            panic!()
        }
    }
    if *boxed != marker || text != "task" || bytes.len() != 6000 {
        panic!()
    }
    for (i, &byte) in bytes.iter().enumerate() {
        if byte != (i as u8) ^ seed as u8 {
            panic!()
        }
    }
    // A second large allocation fits only after the first Vec is dropped.
    let mut replacement = Vec::<u8>::new();
    if replacement.try_reserve_exact(6000).is_ok() {
        panic!()
    }
    let previous = bytes.as_ptr() as usize;
    drop(bytes);
    if replacement.try_reserve_exact(6000).is_err() {
        panic!()
    }
    // SAFETY: scalar exit. Additional registers are observed only by QEMU.
    unsafe {
        asm!("int 0x81", in("rax") 0x700 | (seed ^ MASK),
             in("r8") previous, in("rdx") replacement.as_ptr(), in("rsi") text.as_ptr(), in("rdi") &*boxed,
             options(noreturn))
    }
}
