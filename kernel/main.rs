#![no_std]
#![no_main]

#[cfg(loader)]
mod elf;
#[cfg(m1)]
mod ipc;
mod memory;
#[cfg(worker)]
mod profile;
#[cfg(registry)]
#[cfg_attr(directory, path = "directory.rs")]
mod registry;
#[cfg(m1)]
mod scheduler;
#[cfg(m1)]
mod space;
#[cfg(storage)]
mod storage;

#[cfg(worker)]
extern "C" {
    fn launch_task(profile: u64) -> !;
}

use core::arch::asm;
use core::panic::PanicInfo;

const COM1: u16 = 0x3f8;

fn write(register: u16, byte: u8) {
    // SAFETY: the kernel exclusively owns the PC UART; interrupts are off.
    unsafe { asm!("out dx, al", in("dx") COM1 + register, in("al") byte) }
}

fn serial(bytes: &[u8]) {
    for &byte in bytes {
        loop {
            let status: u8;
            // SAFETY: COM1 line status is readable at CPL0.
            unsafe { asm!("in al, dx", in("dx") COM1 + 5, out("al") status) }
            if status & 0x20 != 0 {
                break;
            }
        }
        write(0, byte);
    }
}

fn halt() -> ! {
    loop {
        // SAFETY: CPL0, no interrupts or other tasks to service.
        unsafe { asm!("cli", "hlt") }
    }
}

#[panic_handler]
fn panic(_: &PanicInfo) -> ! {
    serial(b"K0 PANIC\n");
    halt()
}

#[no_mangle]
unsafe extern "C" fn kernel_main(entries: *const memory::Entry, count: usize) -> ! {
    write(1, 0); // disable UART interrupts
    write(3, 0x80); // divisor latch
    write(0, 1); // 115200 baud
    write(1, 0);
    write(3, 3); // 8N1

    // SAFETY: entry.S passes 0..128 initialized packed records at 0x4000.
    let map = unsafe { core::slice::from_raw_parts(entries, count) };
    let Some(address) = memory::frame(map) else {
        serial(b"raos: no usable frame\n");
        halt()
    };
    // SAFETY: this exclusive aligned frame is usable and identity mapped.
    let word = address as *mut u64;
    unsafe {
        word.write_volatile(0x52414f53);
        if word.read_volatile() != 0x52414f53 {
            panic!();
        }
        word.write_volatile(0);
    }
    #[cfg(m1)]
    scheduler::init(map);
    serial(b"raos: rust64 memory ok\n");
    #[cfg(panic_fixture)]
    panic!("boot fixture");
    #[cfg(worker)]
    {
        // Enable and clear UART FIFOs before the first request.
        write(2, 7);
        let profile = profile::argument();
        #[cfg(loader)]
        if profile == u64::from_le_bytes(*b"Launch\x01\0") {
            // SAFETY: sole boot-time read, before the first task is launched.
            #[cfg(not(registry))]
            scheduler::authorize(unsafe { profile::app() });
            #[cfg(registry)]
            unsafe { registry::init() };
        }
        // SAFETY: the worker loader mapped the task and reserved its stacks.
        unsafe { launch_task(profile) }
    }
    #[cfg(not(any(worker, panic_fixture)))]
    halt()
}
