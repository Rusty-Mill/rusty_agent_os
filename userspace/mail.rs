//! Small ring-3 mailbox acceptance program. No host services.
#![no_std]
#![no_main]

use core::arch::asm;

#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! {
    unsafe { asm!("ud2", options(noreturn)) }
}

static mut BYTE: u8 = 0x41;

fn trap(mut op: u64) -> u64 {
    unsafe { asm!("int 0x81", inout("rax") op, clobber_abi("C")) }
    op
}

fn check(actual: u64, expected: u64) {
    if actual != expected {
        panic!()
    }
}

fn wait(stack: usize, ticks: u64) {
    while unsafe { (stack as *const u64).read_volatile() } < ticks {
        core::hint::spin_loop();
    }
}

#[no_mangle]
#[link_section = ".start"]
extern "C" fn start(seed: u64, stack: usize) -> ! {
    let byte = unsafe { (&raw const BYTE).read_volatile() as u64 };
    match seed {
        1 | 12 => {
            wait(stack, 5);
            for value in byte..byte + 2 {
                let id = if seed == 1 { 72 } else { 93 };
                check(trap(0x1600), 0x1000000 | (id << 16) | (2 << 8) | value);
            }
            check(trap(0x1600), 0x322);
        }
        2 => {
            check(trap(0x1000100 | byte), 0x320);
            check(trap(0x1000100 | (byte + 1)), 0x320);
            check(trap(0x1000100 | (byte + 2)), 0x321);
            wait(stack, 7);
        }
        3 => {
            wait(stack, 7);
            check(trap(0x1600), 0x322);
        }
        4 => check(trap(0x1000100 | byte), 0x320),
        5 | 9 => {
            check(trap(0x1000100 | byte), 0x320);
            if seed == 9 {
                panic!()
            }
            wait(stack, 9);
        }
        6 => check(trap(0x1000100 | byte), 0x300),
        7 => check(trap(0x1600), 0x300),
        8 => wait(stack, 9),
        10 => {
            check(trap(0x1000000 | byte), 0x300);
            check(trap(0x1000300 | byte), 0x300);
            check(trap(0x1000100 | byte), 0x300);
        }
        11 => check(trap(0x1600), 0x322),
        20 => {
            wait(stack, 4);
            check(trap(0x1610), 0x14802);
            check(trap(0x1611), 0x4048_022a_dead_beef);
            check(trap(0x5000_022a_1234_5678), 0x320);
            wait(stack, 7);
        }
        21 => {
            let endpoint = trap(0x1610);
            check(endpoint, 0x12901);
            check(
                trap(0x4000_002a_dead_beef | ((endpoint & 255) << 40)),
                0x320,
            );
            check(trap(0x1612), 0x5029_012a_1234_5678);
        }
        22 => {
            wait(stack, 5);
            check(trap(0x1611), 0x4048_022a_dead_beef);
            check(trap(0x5000_022a_1234_5678), 0x320);
            wait(stack, 7);
        }
        23 => {
            check(trap(0x4000_012a_dead_beef), 0x320);
            check(trap(0x1612), 0x5029_012a_1234_5678);
        }
        24 => {
            wait(stack, 5);
            check(trap(0x5000_022a_1234_5678), 0x300);
            check(trap(0x1612), 0x4048_022a_dead_beef);
            check(trap(0x5000_022b_1234_5678), 0x300);
            check(trap(0x5000_022a_1234_5678), 0x320);
            check(trap(0x5000_022a_1234_5678), 0x300);
            wait(stack, 7);
        }
        25 => {
            check(trap(0x4000_0100_dead_beef), 0x300);
            check(trap(0x4001_012a_dead_beef), 0x300);
            check(trap(0x4000_022a_dead_beef), 0x300);
            check(trap(0x4000_012a_dead_beef), 0x320);
            check(trap(0x4000_012b_dead_beef), 0x300);
            check(trap(0x1612), 0x5029_012a_1234_5678);
            check(trap(0x4000_012a_dead_beef), 0x300);
        }
        26 => check(trap(0x1612), 0x323),
        27 => {
            wait(stack, 5);
            check(trap(0x1612), 0x325);
        }
        28 => {
            check(trap(0x1610), 0x300);
            check(trap(0x1612), 0x300);
            check(trap(0x4000_012a_dead_beef), 0x300);
        }
        29 => {
            check(trap(0x1610), 0x323);
            check(trap(0x1612), 0x323);
        }
        30 => {
            wait(stack, 4);
            check(trap(0x1612), 0x4048_022a_dead_beef);
            check(trap(0x5000_022a_1234_5678), 0x320);
            check(trap(0x1612), 0x323);
        }
        31 => {
            wait(stack, 4);
            check(trap(0x4000_012a_dead_beef), 0x320);
            check(trap(0x1612), 0x5029_012a_1234_5678);
        }
        _ => panic!(),
    }
    unsafe { asm!("int 0x81", in("rax") 0x700 | seed, options(noreturn)) }
}
