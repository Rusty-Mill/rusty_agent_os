//! Register-only service transport shared by two independently linked ELFs.
use core::arch::asm;

pub const CLOSED: u64 = 0x323;
pub const REQUEST: u64 = 4 << 60;
pub const REPLY: u64 = 5 << 60;

// Keep a nonempty initialized data segment for the bounded ELF loader.
static mut VERSION: u8 = 1;

pub fn trap(mut word: u64) -> u64 {
    unsafe { asm!("int 0x81", inout("rax") word, clobber_abi("C")) }
    word
}

pub fn exit(code: u8) -> ! {
    unsafe { asm!("int 0x81", in("rax") 0x700 | u64::from(code), options(noreturn)) }
}

#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! {
    unsafe { asm!("ud2", options(noreturn)) }
}

pub fn discover(stack: usize) -> u64 {
    if unsafe { (&raw const VERSION).read_volatile() } != 1 {
        exit(0xef);
    }
    loop {
        let endpoint = trap(0x1610);
        if endpoint >> 16 == 1 {
            return endpoint & 0xffff;
        }
        if endpoint != CLOSED {
            exit(0xe0);
        }
        next_tick(stack);
    }
}

pub fn next_tick(stack: usize) {
    // The first word of the private stack page mirrors delivered ticks.
    unsafe {
        let counter = stack as *const u64;
        let before = counter.read_volatile();
        while counter.read_volatile() == before {
            core::hint::spin_loop();
        }
    }
}

pub fn send(kind: u64, endpoint: u64, tag: u8, payload: u32) -> u64 {
    trap(kind | ((endpoint & 255) << 40) | (u64::from(tag) << 32) | u64::from(payload))
}

pub fn receive(kind: u64, endpoint: u64, ticks: u8) -> Result<(u8, u32), u64> {
    let word = trap(match ticks {
        0 => 0x1612,
        1..=8 => 0x1620 + u64::from(ticks),
        _ => return Err(0x300),
    });
    if word >> 40 != (kind >> 40) | endpoint {
        return Err(word);
    }
    Ok(((word >> 32) as u8, word as u32))
}

pub const ADD: u8 = 1;
pub const MULTIPLY: u8 = 2;
pub const DIVIDE: u8 = 3;
pub const UNKNOWN: u32 = 1 << 24;
pub const ZERO_DIVISOR: u32 = 2 << 24;
