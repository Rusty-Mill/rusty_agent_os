//! Single CPU, synchronous one-byte endpoint. No user pointers.
use super::space;
use core::sync::atomic::{AtomicBool, Ordering};

// One boot grant, held only by the peer. No regrant or transfer operation.
static CALL: AtomicBool = AtomicBool::new(true);

fn select_stack(service: bool) {
    if service {
        space::prepare(space::SERVICE, 0x21000, 0xd000, 0x21000);
        space::activate(space::SERVICE);
    } else {
        space::activate(space::PEER);
    }
}

#[no_mangle]
extern "C" fn abort_service() -> u64 {
    select_stack(false);
    0x301
}

// 0..255: resume peer with reply; 256..511: enter service;
// 0x50000 starts the job pair. Other larger values return to the caller.
#[no_mangle]
extern "C" fn dispatch(op: u64, rsp0: u64) -> u64 {
    #[cfg(registry)]
    if rsp0 == 0x70000 && op != 0xc00 {
        return super::registry::dispatch(op);
    }
    // The loader fixture has no service or built-in batch launch authority.
    #[cfg(loader)]
    if !matches!(op, 0x500 | 0xc00 | 0xd00..=0xdff) {
        return 0x300;
    }
    match (rsp0, op) {
        #[cfg(all(loader, not(registry)))]
        (0x70000, 0xd00..=0xdff) if CALL.load(Ordering::Relaxed) => {
            super::scheduler::launch(op as u8)
        }
        (0x70000, 0xc00) => {
            (if cfg!(directory) { 0x10000 } else { 0x1000 }) | super::scheduler::usage()
        }
        #[cfg(not(all(workspace, not(runtime))))]
        (0x70000, 0x600..=0x6ff | 0x800..=0xa00) if CALL.load(Ordering::Relaxed) => {
            super::scheduler::request(op)
        }
        (0x70000, 0x500) if CALL.swap(false, Ordering::Relaxed) => {
            super::scheduler::cancel();
            0x302
        }
        (0x70000, 0x100..=0x1ff) if CALL.load(Ordering::Relaxed) => {
            select_stack(true);
            op
        }
        (0x60000, 0x200..=0x2ff) => {
            select_stack(false);
            op & 255
        }
        _ => 0x300,
    }
}

#[cfg(registry)]
pub(super) fn poll_serial() -> u64 {
    // SAFETY: same peer-only COM1 access as INT 80h, without waiting.
    let mut value: u8;
    unsafe {
        core::arch::asm!("in al, dx", in("dx") 0x3fd_u16, out("al") value);
        if value & 1 == 0 {
            return 0x300;
        }
        core::arch::asm!("in al, dx", in("dx") 0x3f8_u16, out("al") value);
    }
    0x800 | u64::from(value)
}
