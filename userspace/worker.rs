#![no_std]
#![no_main]

#[cfg(m1)]
#[cfg_attr(directory, path = "directory.rs")]
mod ipc;
use core::arch::asm;
use core::panic::PanicInfo;

// INT 80h: 0..255 send one byte; 256 receives one byte. No pointers.
fn serial(mut value: u64) -> u8 {
    // SAFETY: the task gate preserves every register except RAX and uses
    // a dedicated kernel stack. Only the peer has UART access.
    unsafe { asm!("int 0x80", inout("rax") value) }
    value as u8
}

fn send(bytes: &[u8]) {
    for &byte in bytes {
        serial(byte.into());
    }
}

#[panic_handler]
fn panic(_: &PanicInfo) -> ! {
    send(b"K0 PANIC\n");
    loop {
        core::hint::spin_loop();
    }
}

// Only accept complete LF or CRLF framed requests. Discard overlong
// records through LF; never treat a valid suffix as a new command.
fn request() -> [u8; 26] {
    let mut line = [0; 26];
    loop {
        let mut len = 0usize;
        let mut cr = false;
        loop {
            let byte = serial(256);
            if byte == b'\n' {
                break;
            }
            if len < line.len() {
                line[len] = byte;
            } else {
                cr = len == line.len() && byte == b'\r';
            }
            len = len.saturating_add(1);
        }
        if (len == line.len() || cr)
            && line.starts_with(b"K0 STATUS ")
            && line[10..].iter().all(u8::is_ascii_hexdigit)
        {
            return line;
        }
    }
}

#[no_mangle]
#[link_section = ".start"]
extern "C" fn supervisor(profile: u64, _role: u64) -> ! {
    #[cfg(m1)]
    if _role == 1 {
        ipc::service(profile);
    }
    #[cfg(loader)]
    if profile == u64::from_le_bytes(*b"Launch\x01\0") {
        // Only a fully admitted runtime may start the directory protocol.
        #[cfg(runtime)]
        if !ipc::installed() {
            send(b"K0 ERROR invalid-installation\n");
            status(b"Recovery");
        }
        ipc::peer();
    }
    let mode: &[u8] = if profile == 0 || profile == u64::from_le_bytes(*b"Worker\x01\0") {
        b"Worker"
    } else {
        send(b"K0 ERROR invalid-profile\n");
        b"Recovery"
    };
    #[cfg(m1)]
    if mode == b"Worker" {
        ipc::peer();
    }
    status(mode)
}

fn status(mode: &[u8]) -> ! {
    send(b"K0 READY ");
    send(mode);
    send(b"\n");
    loop {
        send(&request());
        send(b" ");
        send(mode);
        // K0 has no resident launch path; the start count cannot increase.
        send(b" executions=0\n");
    }
}
