//! Shared scalar gate for freestanding directory applications.
use core::arch::asm;

pub static mut VERSION: u8 = 1;

pub fn trap(mut op: u64) -> u64 {
    unsafe { asm!("int 0x81", inout("rax") op, clobber_abi("C")) }
    op
}

#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! {
    unsafe { asm!("ud2", options(noreturn)) }
}
