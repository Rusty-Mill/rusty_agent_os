//! Independently linked launch probe. Each invocation must see pristine data.
#![no_std]
#![no_main]

use core::arch::asm;
use core::panic::PanicInfo;

#[cfg(not(companion))]
static mut KEY: u64 = 0x5a;
#[cfg(companion)]
static mut KEY: u64 = 0x37;
static mut CALLS: u64 = 0;

#[panic_handler]
fn panic(_: &PanicInfo) -> ! {
    unsafe { asm!("ud2", options(noreturn)) }
}

#[no_mangle]
#[link_section = ".start"]
extern "C" fn start(seed: u64, stack: usize) -> ! {
    // SAFETY: both words are private to this single-threaded instance.
    unsafe {
        let key = (&raw mut KEY).read_volatile();
        let calls = (&raw mut CALLS).read_volatile();
        if calls != 0 || !(1..=255).contains(&key) {
            panic!()
        }
        (&raw mut KEY).write_volatile(0);
        (&raw mut CALLS).write_volatile(1);
        // Both executables use identical virtual addresses for private data.
        if seed == 255 {
            let tag = key | stack as u64;
            (&raw mut CALLS).write_volatile(tag);
            asm!(
                "xor eax, eax",
                "2: inc rax",
                "pause",
                "cmp qword ptr [{stack}], 4",
                "jb 2b",
                stack = in(reg) stack,
                out("rax") _,
            );
            if (&raw mut CALLS).read_volatile() != tag {
                panic!()
            }
        }
        // Intentional ring-3 permission and liveness probes.
        match seed {
            #[cfg(companion)]
            249 => asm!("mov rax, [0x22000]", out("rax") _),
            250 => asm!("mov byte ptr [0xd000], 0"),
            251 => {
                (0x35000 as *mut u16).write_volatile(0x0b0f);
                asm!("jmp rax", in("rax") 0x35000_u64, options(noreturn))
            }
            252 => asm!("int 0x81", in("rax") 0xd00_u64, options(noreturn)),
            253 => loop {
                core::hint::spin_loop();
            },
            254 => {
                let result: u64;
                asm!("int 0x81", inout("rax") 0xb00_u64 => result, clobber_abi("C"));
                if result == 0x300 {
                    asm!("int 0x81", in("rax") 0x7fd_u64, options(noreturn))
                }
                panic!()
            }
            _ => {}
        }
        #[cfg(not(companion))]
        let result = seed ^ key;
        #[cfg(companion)]
        let result = (seed + key) & 255;
        asm!("int 0x81", in("rax") 0x700 | result, options(noreturn))
    }
}
