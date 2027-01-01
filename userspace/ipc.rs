use super::{send, serial};
use core::arch::asm;

fn ipc(mut op: u64) -> u64 {
    // SAFETY: INT 81h takes a scalar and preserves SysV callee saves.
    let residue: u64;
    unsafe {
        asm!("int 0x81", inout("rax") op, inout("r11") 0xface_u64 => residue, clobber_abi("C"))
    }
    if residue != 0 {
        panic!()
    }
    op
}

pub fn service(byte: u64) -> ! {
    // The bottom word is reserved for the reset probe, below these small frames.
    unsafe {
        let marker = 0x21000 as *mut u64;
        if marker.read_volatile() != 0 {
            panic!()
        }
        marker.write_volatile(1);
        if byte == 0 {
            // Deliberate CPL3 read of the peer's supervisor-only leaf.
            asm!("mov rax, [0x20000]", out("rax") _);
            panic!()
        }
    }
    // Intentional service exceptions: invalid opcode and privileged instruction.
    if byte == 254 {
        unsafe { asm!("ud2", options(noreturn)) }
    }
    if byte == 253 {
        unsafe { asm!("cli") }
        panic!()
    }
    if byte == 252 {
        serial(b'!'.into()); // Must terminate the invocation before UART access.
        panic!()
    }
    if byte == 255 {
        // No calls or yields. The timer trace must catch this specific loop.
        unsafe { asm!("2: pause", "jmp 2b", in("rax") 0x511ced_u64, options(noreturn)) }
    }
    if ipc(0x100) != 0x300 {
        panic!()
    }
    ipc(0x200 | (byte ^ 0xa5));
    panic!()
}

fn check_pages(used: u64) {
    if ipc(0xc00) != (0x1000 | used) {
        panic!()
    }
}

#[cfg(pressure)]
pub fn peer() -> ! {
    send(b"M1 READY\n");
    let seed = u64::from(serial(256));
    if ipc(0x600 | seed) != 0x300 {
        panic!()
    }
    check_pages(0);
    if ipc(0x800 | seed) != 0x401 || ipc(0x900 | seed) != 0x300 {
        panic!()
    }
    check_pages(1);
    if ipc(0x500) != 0x302 {
        panic!()
    }
    check_pages(0);
    send(b"ROLLBACK ");
    serial(seed);
    loop {
        core::hint::spin_loop();
    }
}

#[cfg(registry)]
fn outcome(result: u64, slot: usize) -> (u8, u8) {
    match (result >> (16 + slot * 2)) & 3 {
        1 => (b'E', (result >> (slot * 8)) as u8),
        2 => (b'F', 0),
        3 => (b'T', 0),
        _ => (b'D', 0),
    }
}

#[cfg(registry)]
fn check_live(state: &[(u8, u8); 2]) {
    let low = if state[0].0 == b'B' { 3 } else { 0 };
    let high = if state[1].0 == b'B' { 0x30 } else { 0 };
    check_pages(low | high);
}

#[cfg(registry)]
fn advance(state: &mut [(u8, u8); 2], handles: &mut [u8; 2], restart: &mut [Option<u8>; 2]) {
    let event = ipc(0x1200);
    if event >> 20 != 1 {
        panic!()
    }
    let i = ((event >> 19) & 1) as usize;
    state[i] = if event & 0x30000 == 0 {
        (b'B', event as u8)
    } else {
        outcome(event, 0)
    };
    check_live(state);
    if state[i].0 != b'B' {
        // Consume supervision before retrying. Never extend an expired CPU
        // budget or replay a request. Admission still requires kernel rights.
        if let (b'F', Some(seed)) = (state[i].0, restart[i].take()) {
            let result = ipc(0x1400 | ((i as u64) << 8) | u64::from(seed));
            if result >> 8 == 9 {
                handles[i] = result as u8;
                state[i] = (b'B', 0);
            }
            check_live(state);
        }
    }
}

#[cfg(registry)]
pub fn peer() -> ! {
    send(b"REG1 ");
    let ids = [ipc(0xe00), ipc(0xe01)];
    for value in ids {
        serial(value & 255);
    }
    let mut state = [(b'I', 0u8); 2];
    let mut handles = [0u8; 2];
    let mut restart = [None; 2];
    loop {
        // At most one command between slices, even with continuous input.
        if state.iter().any(|s| s.0 == b'B') {
            advance(&mut state, &mut handles, &mut restart);
        }
        let mut request = [0; 3];
        for byte in &mut request {
            loop {
                if !state.iter().any(|s| s.0 == b'B') {
                    *byte = serial(256);
                    break;
                }
                let value = ipc(0x1201);
                if value >> 8 == 8 {
                    *byte = value as u8;
                    break;
                }
                advance(&mut state, &mut handles, &mut restart);
            }
        }
        let [op, id, seed] = request;
        if op == b'A' {
            let result = ipc(0x30000 | u64::from(id) | (u64::from(seed) << 8));
            if result == 0x310 {
                restart = [None; 2];
                handles = [0; 2];
                state = [(b'B', 0); 2];
                check_live(&state);
                send(b"B\0B\0");
            } else {
                send(b"D\0D\0");
            }
            continue;
        }
        if op == b'P' {
            let result = ipc(0x20000 | u64::from(id) | (u64::from(seed) << 8));
            check_live(&state);
            let pair = [outcome(result, 0), outcome(result, 1)];
            if pair.iter().all(|item| item.0 != b'D') {
                restart = [None; 2];
                handles = [0; 2];
                state = pair;
            }
            for (status, byte) in pair {
                send(&[status, byte]);
            }
            continue;
        }
        let mut reply = (b'D', 0);
        if let Some(i) = ids.iter().position(|&entry| id != 0 && entry as u8 == id) {
            match op {
                b'G' if seed == 0 && handles[i] != 0 => reply = (b'H', handles[i]),
                b'V' if (ipc(0xe00 | i as u64) >> 12) & 3 != 3 => {}
                b'N' | b'V' => {
                    let result = ipc(0x1400 | ((i as u64) << 8) | u64::from(seed));
                    if result >> 8 == 9 {
                        restart[i] = (op == b'V').then_some(seed);
                        handles[i] = result as u8;
                        state[i] = (b'B', 0);
                        reply = (b'H', handles[i]);
                    }
                    check_live(&state);
                }
                b'S' if seed == handles[i] => {
                    reply = state[i];
                    if reply.0 == b'B' && ipc(0x1220 | i as u64) == 0x324 {
                        reply.0 = b'W';
                    }
                }
                b'M' if seed == 0 => {
                    let metadata = ipc(0xe00 | i as u64);
                    if metadata >> 16 == 1 && metadata as u8 == id {
                        reply = (b'M', (metadata >> 8) as u8);
                    }
                }
                b'C' | b'R' if handles[i] == 0 && seed != 0 => {}
                b'C' if ipc((u64::from(seed) << 24) | 0x1210 | i as u64) == 0x311 => {
                    restart[i] = None;
                    reply = (b'C', 0);
                    state[i] = reply;
                    check_live(&state);
                }
                b'R' if ipc((u64::from(seed) << 24) | 0xf00 | i as u64) == 0x302 => {
                    restart[i] = None;
                    reply = (b'R', 0);
                    let active = state[i].0 == b'B';
                    state[i] = reply;
                    if active {
                        check_live(&state);
                    }
                }
                b'L' => {
                    let result = ipc(0x1000 | ((i as u64) << 8) | u64::from(seed));
                    check_live(&state);
                    reply = outcome(result, 0);
                    if reply.0 != b'D' {
                        handles[i] = 0;
                        state[i] = reply;
                    }
                }
                _ => {}
            }
        }
        send(&[reply.0, reply.1]);
    }
}

#[cfg(all(loader, not(registry)))]
pub fn peer() -> ! {
    send(b"ELF READY\n");
    for _ in 0..7 {
        let seed = u64::from(serial(256));
        let result = ipc(0xd00 | seed);
        check_pages(0);
        match result {
            0x300 => {
                send(b"DENIED\n");
                break;
            }
            0x10000..=0x100ff => {
                serial(result & 255);
            }
            0x20000 => send(b"FAULT\n"),
            0x30000 => send(b"TIMEOUT\n"),
            _ => panic!(),
        }
    }
    if ipc(0x500) != 0x302 || ipc(0xd00) != 0x300 {
        panic!()
    }
    check_pages(0);
    send(b"REVOKED\n");
    loop {
        core::hint::spin_loop();
    }
}

#[cfg(not(any(pressure, loader)))]
pub fn peer() -> ! {
    send(b"M1 READY\n");
    let byte = u64::from(serial(256));
    // Keep the original nonce on the peer stack across a service fault.
    let mut saved = 0u64;
    unsafe { core::ptr::write_volatile(&mut saved, byte) };
    let reply = ipc(0x100 | byte);
    if reply > 255 {
        panic!()
    }
    serial(reply);
    if ipc(0x400 | byte) != 0x300 {
        panic!()
    }
    send(b"DENIED\n");
    if ipc(0x100) != 0x301 {
        panic!()
    }
    send(b"FAULT\n");
    if ipc(0x1fe) != 0x301 || ipc(0x1fd) != 0x301 || ipc(0x1fc) != 0x301 {
        panic!()
    }
    send(b"CONTAINED\n");
    for _ in 0..2 {
        if ipc(0x1ff) != 0x303 {
            panic!()
        }
    }
    send(b"PREEMPTED\n");
    let next = u64::from(serial(256));
    let restarted = ipc(0x100 | next);
    if restarted > 255 {
        panic!()
    }
    send(b"RESTART ");
    serial(restarted);
    serial(unsafe { core::ptr::read_volatile(&saved) });
    let pair = ipc(0x600 | next);
    check_pages(0);
    if pair >> 16 != 5 {
        panic!()
    }
    send(b"ROTATED ");
    serial(pair & 255);
    serial((pair >> 8) & 255);
    let fault = ipc(0x600);
    check_pages(0);
    let timeout = ipc(0x6ff);
    check_pages(0);
    if fault >> 8 != 0x0900 || timeout & 0xff00ff != 0x070000 {
        panic!()
    }
    send(b"SURVIVED ");
    serial(fault & 255);
    serial((timeout >> 8) & 255);
    let denied = ipc(0x6fe);
    check_pages(0);
    let expired = ipc(0x6fd);
    check_pages(0);
    if denied & 0xff00ff != 0x060000 || expired >> 8 != 0x0d00 {
        panic!()
    }
    send(b"REVERSED ");
    serial((denied >> 8) & 255);
    serial(expired & 255);
    // Empty queue, unknown image, reverse placement, full queue, then reuse.
    if ipc(0xa00) != 0x300
        || ipc(0xb00) != 0x300
        || ipc(0x900 | byte) != 0x401
        || ipc(0x600 | byte) != 0x300
        || ipc(0x800 | next) != 0x402
        || ipc(0x800) != 0x300
    {
        panic!()
    }
    check_pages(0x11);
    let reversed = ipc(0xa00);
    check_pages(0);
    if reversed >> 16 != 5 || ipc(0x900 | next) != 0x401 {
        panic!()
    }
    let single = ipc(0xa00);
    check_pages(0);
    if single >> 8 != 0x100 || ipc(0xa00) != 0x300 {
        panic!()
    }
    send(b"IMAGES ");
    serial(reversed & 255);
    serial((reversed >> 8) & 255);
    serial(single & 255);
    if ipc(0x8fc) != 0x401
        || ipc(0x9fc) != 0x402
        || ipc(0xa00) != 0xa0000
        || ipc(0x8fb) != 0x401
        || ipc(0x9fb) != 0x402
        || ipc(0xa00) != 0xa0000
        || ipc(0x800 | byte) != 0x401
    {
        panic!()
    }
    check_pages(1);
    send(b"PROTECTED\n");
    if ipc(0x500) != 0x302
        || ipc(0x100 | byte) != 0x300
        || ipc(0x600 | next) != 0x300
        || ipc(0xa00) != 0x300
        || ipc(0x800 | next) != 0x300
    {
        panic!()
    }
    check_pages(0);
    send(b"FRAMES FREE\n");
    send(b"REVOKED\n");
    loop {
        core::hint::spin_loop();
    }
}
