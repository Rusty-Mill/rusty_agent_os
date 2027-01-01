//! Tiny installed FILE consumer. Seed zero reads; nonzero replaces one byte.
#![no_std]
#![no_main]
mod directory_call;
use directory_call::{trap, VERSION};
const WINDOW: *mut u32 = 0x35400 as *mut u32;
fn put(i: usize, x: u32) {
    unsafe { WINDOW.add(i).write_volatile(x) }
}
fn result() -> u32 {
    unsafe { WINDOW.add(16).read_volatile() }
}
fn run(seed: u8) -> u8 {
    let endpoint = trap((6 << 60) | u64::from(u32::from_be_bytes(*b"FILE")));
    if endpoint >> 16 != 1 {
        return 0xfe;
    }
    let mut tag = 0;
    let mut call = |cmd: u64| {
        tag += 1u64;
        let route = (tag << 48) | ((endpoint & 65535) << 32);
        if trap((7 << 60) | route | cmd) != 0x320 {
            panic!()
        }
        let reply = trap((10 << 60) | 8);
        if reply >> 32 != (9 << 28) | (route >> 32) {
            panic!()
        }
        reply as u32
    };
    put(0, u32::from_le_bytes(*b"note"));
    put(1, 0);
    put(2, 0);
    let mut status = call(0x103);
    if status == 0x80000003 {
        if seed == 0 {
            return 0;
        }
        status = call(0x102);
    }
    if status != 4 {
        panic!()
    }
    put(11, result());
    put(12, 0);
    put(13, 0);
    let previous = match call(7) {
        0 => 0,
        1 => result() as u8,
        _ => panic!(),
    };
    if seed != 0 {
        put(13, 1);
        put(16, u32::from(seed));
        if call(8) != 0 {
            panic!()
        }
        // Revision two acknowledges a write with its new value, not the old one.
        #[cfg(journal2)]
        return seed;
    }
    previous
}
#[no_mangle]
#[link_section = ".start"]
extern "C" fn start(seed: u64) -> ! {
    if unsafe { (&raw const VERSION).read_volatile() } != 1 {
        panic!()
    }
    let value = run(seed as u8);
    unsafe { core::arch::asm!("int 0x81",in("rax") 0x700|u64::from(value),options(noreturn)) }
}
