//! LIV1 session: authorize by stamped process identity, never message data.
#![no_std]
#![no_main]
#[cfg(quota)]
mod arithmetic;
mod directory_call;
use directory_call::{trap, VERSION};

#[cfg(quota)]
fn run(_: u64) -> u8 {
    let mut resident_units = 9;
    let mut external_units = 6;
    loop {
        let msg = trap(10 << 60);
        if msg >> 60 != 7 {
            panic!()
        }
        let operand = msg as u32;
        let answer = match (msg >> 40) as u8 {
            83 => authorize(operand, 6, &mut resident_units),
            96 => authorize(operand, 4, &mut external_units),
            _ => 242,
        };
        let route = msg & 0xff_ffff_00000000;
        if !matches!(trap((9 << 60) | route | u64::from(answer)), 0x320 | 0x300) {
            panic!()
        }
    }
}

#[cfg(quota)]
fn authorize(n: u32, maximum: u32, units: &mut u32) -> u32 {
    if !(1..=maximum).contains(&n) {
        return 240;
    }
    if n > *units {
        return 241;
    }
    // Charge before computation. A lost response never refunds the request.
    *units -= n;
    arithmetic::calculate(1, n)
}

#[cfg(not(quota))]
fn run(seed: u64) -> u8 {
    let service = if cfg!(member) {
        *b"POOL"
    } else if cfg!(peer) {
        *b"FED1"
    } else {
        *b"SUM1"
    };
    let endpoint = trap((6 << 60) | u64::from(u32::from_be_bytes(service)));
    if endpoint >> 16 != 1 {
        return 243;
    }
    let call = |tag: u64, n: u8| {
        let route = (tag << 48) | ((endpoint & 65535) << 32);
        if trap((7 << 60) | route | u64::from(n)) != 0x320 {
            panic!()
        }
        let ticks = if cfg!(drop_reply) && n == 4 { 2 } else { 8 };
        let reply = trap((10 << 60) | ticks);
        if cfg!(drop_reply) && reply == 0x326 {
            return 249;
        }
        if reply >> 32 != (9 << 28) | (route >> 32) || reply as u32 > 255 {
            panic!()
        }
        reply as u8
    };
    let first = call(1, seed as u8);
    #[cfg(resident)]
    if first < 240 {
        return call(2, first);
    }
    first
}

#[no_mangle]
#[link_section = ".start"]
extern "C" fn start(seed: u64) -> ! {
    if unsafe { (&raw const VERSION).read_volatile() } != 1 {
        panic!()
    }
    let code = run(seed);
    unsafe { core::arch::asm!("int 0x81",in("rax") 0x700 | u64::from(code),options(noreturn)) }
}
