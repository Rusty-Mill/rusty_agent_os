//! Directory fixtures, separately linked provider and consumer roles.
#![no_std]
#![no_main]
use core::arch::asm;

mod directory_call;
use directory_call::{trap, VERSION};

fn tick(stack: usize) {
    unsafe {
        let clock = stack as *const u64;
        let start = clock.read_volatile();
        while clock.read_volatile() == start {
            core::hint::spin_loop();
        }
    }
}

#[cfg(provider)]
fn run(seed: u64, stack: usize) -> u8 {
    if seed == 14 {
        panic!()
    }
    // Leave time to cancel queued work before the first dequeue.
    if seed == 15 {
        for _ in 0..6 {
            tick(stack);
        }
    }
    let mut served = 0;
    loop {
        let msg = trap(if seed >= 10 { 10 << 60 } else { 8 << 60 });
        if msg == 0x322 {
            tick(stack);
            continue;
        }
        if msg >> 60 != 7 {
            panic!()
        }
        if seed == 4 || (seed == 12 && msg as u8 == 12) {
            panic!()
        }
        let value = msg as u8;
        let result = if !matches!(seed, 2 | 11) {
            value.wrapping_add(7)
        } else {
            value.wrapping_mul(3)
        };
        let response = (9 << 60) | (msg & 0xff_ffff_00000000) | u64::from(result);
        if seed == 13 && served == 0 {
            for _ in 0..3 {
                tick(stack);
            }
            if trap(response) != 0x300 {
                panic!()
            }
            served += 1;
            continue;
        }
        if trap(response) != 0x320 {
            panic!()
        }
        served += 1;
        if seed < 10 && (seed != 3 || served == 2) {
            return served;
        }
    }
}

#[cfg(consumer)]
fn run(seed: u64, stack: usize) -> u8 {
    if seed == 252 {
        unsafe { asm!("mov rax, [0x24000]", out("rax") _) }
    }
    let mut selected = 0;
    for name in [*b"PLUS", *b"TIM3"] {
        let handle = trap((6 << 60) | u64::from(u32::from_be_bytes(name)));
        if handle >> 16 == 1 && (selected == 0 || seed >= 128) {
            selected = handle & 65535;
        }
    }
    if seed == 250 && (selected != 0 || trap(0x7000290100000001) != 0x300) {
        panic!()
    }
    if seed == 251 && trap(0x7000290100000005) != 0x300 {
        panic!()
    }
    let seed = if seed == 251 { 5 } else { seed };
    if selected == 0 {
        return 0xd0;
    }
    // Live mode requires a nonzero request tag. Probe the receive mode
    // before issuing a call; batch mode rejects this operation.
    let live = trap(11 << 60) == 0x330;
    let tag = if live { 1 << 48 } else { 0 };
    if live && seed == 240 {
        let request = (7 << 60) | (selected << 32);
        if trap(request | tag | 12) != 0x320
            || trap((10 << 60) | 2) != 0x326
            || trap(request | tag | 12) != 0x300
            || trap(request | (2 << 48) | 2) != 0x320
        {
            panic!()
        }
        let reply = trap((10 << 60) | 5);
        if reply != (9 << 60) | (2 << 48) | (selected << 32) | 9 {
            panic!()
        }
        return reply as u8;
    }
    if trap((7 << 60) | tag | (selected << 32) | (seed & 127)) != 0x320 {
        panic!()
    }
    loop {
        let msg = trap(if live { (10 << 60) | 5 } else { 8 << 60 });
        if msg == 0x322 {
            tick(stack);
            continue;
        }
        if msg == 0x323 {
            return 0xd1;
        }
        if msg >> 32 != (9 << 28) | (tag >> 32) | selected {
            panic!()
        }
        return msg as u8;
    }
}

#[no_mangle]
#[link_section = ".start"]
extern "C" fn start(seed: u64, stack: usize) -> ! {
    if unsafe { (&raw const VERSION).read_volatile() } != 1 {
        panic!()
    }
    let code = run(seed, stack);
    unsafe { asm!("int 0x81", in("rax") 0x700 | u64::from(code), options(noreturn)) }
}
