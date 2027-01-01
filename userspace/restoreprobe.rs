//! Test-only client. Keep one provider alive across a restore and a mutation.
#![no_std]
#![no_main]
mod directory_call;
use directory_call::{trap, VERSION};

const WINDOW: *mut u32 = 0x35400 as *mut u32;

fn request(route: u64, op: u32, expected: u32) {
    if trap((7 << 60) | route | u64::from(op)) != 0x320
        || trap((10 << 60) | 8) != ((9 << 60) | route | u64::from(expected))
    {
        panic!()
    }
}

#[no_mangle]
#[link_section = ".start"]
extern "C" fn start() -> ! {
    let endpoint = trap((6 << 60) | u64::from(u32::from_be_bytes(*b"FILE")));
    if endpoint >> 16 != 1 {
        panic!()
    }
    let route = (endpoint & 65535) << 32;
    // SAFETY: offsets in this client's fixed writable IPC page only.
    unsafe {
        if (&raw const VERSION).read_volatile() != 1 {
            panic!()
        }
        WINDOW.add(11).write_volatile(1);
        request(route | (1 << 48), 13, 0);
        WINDOW.write_volatile(u32::from_le_bytes(*b"file"));
        WINDOW.add(1).write_volatile(0);
        WINDOW.add(2).write_volatile(0);
        request(route | (2 << 48), 0x103, 4);
        let handle = WINDOW.add(16).read_volatile();
        if handle <= 1 {
            panic!()
        }
        WINDOW.add(11).write_volatile(handle);
        WINDOW.add(12).write_volatile(0);
        request(route | (3 << 48), 7, 4);
        if WINDOW.add(16).read_volatile() != u32::from_le_bytes(*b"old!") {
            panic!()
        }
        WINDOW.add(11).write_volatile(handle);
        WINDOW.add(12).write_volatile(0);
        WINDOW.add(13).write_volatile(4);
        WINDOW.add(16).write_volatile(u32::from_le_bytes(*b"next"));
        request(route | (4 << 48), 8, 0);
        core::arch::asm!("int 0x81",in("rax") 0x700u64,options(noreturn))
    }
}
