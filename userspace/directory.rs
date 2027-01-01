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

pub fn service(_: u64) -> ! {
    panic!()
}

#[cfg(runtime)]
pub fn installed() -> bool {
    ipc(0xe10) == 0x332
}

pub fn peer() -> ! {
    match ipc(0xe10) {
        0x330 => live(b"LIV1 "),
        0x332 => live(if cfg!(agents) {
            b"AGT1 "
        } else if cfg!(runtime) {
            b"RUN1 "
        } else if cfg!(workspace) {
            b"WSP1 "
        } else if cfg!(files) {
            b"FIL1 "
        } else if cfg!(objects) {
            b"OBJ1 "
        } else {
            b"STO1 "
        }),
        _ => (),
    }
    send(b"DIR1 ");
    for i in 0..4 {
        serial(ipc(0xe00 + i) & 255);
    }
    loop {
        let seeds = u32::from_le_bytes(core::array::from_fn(|_| serial(256)));
        if ipc(0x100000000 | u64::from(seeds)) != 0x310 {
            if ipc(0xc00) != 0x10000 {
                panic!()
            }
            send(b"DENIED\n");
            continue;
        }
        if ipc(0xc00) != 0x13333 {
            panic!()
        }
        let mut results = [(0u8, 0u8); 4];
        let mut active = 4;
        while active != 0 {
            let event = ipc(0x1200);
            if event >> 22 != 1 {
                panic!()
            }
            let slot = ((event >> 19) & 3) as usize;
            let status = match (event >> 16) & 3 {
                1 => b'E',
                2 => b'F',
                3 => b'T',
                _ => continue,
            };
            if results[slot].0 != 0 {
                panic!()
            }
            results[slot] = (status, event as u8);
            active -= 1;
        }
        if ipc(0xc00) != 0x10000 {
            panic!()
        }
        for (status, value) in results {
            send(&[status, value]);
        }
    }
}

#[derive(Clone, Copy)]
struct Process {
    handle: u8,
    state: u8,
    value: u8,
    retry: Option<u8>,
    faults: u8,
    restarts: u8,
    timeouts: u8,
}

fn start(i: usize, job: &mut Process, seed: u8, supervise: bool) -> [u8; 2] {
    admit(
        job,
        seed,
        supervise,
        0x2000 | ((i as u64) << 8) | u64::from(seed),
    )
}
fn admit(job: &mut Process, seed: u8, supervise: bool, op: u64) -> [u8; 2] {
    let result = ipc(op);
    if result >> 8 != 9 {
        return [b'D', 0];
    }
    *job = Process {
        handle: result as u8,
        state: b'B',
        value: 0,
        retry: supervise.then_some(seed),
        ..*job
    };
    [b'H', job.handle]
}

fn advance(jobs: &mut [Process; 4]) {
    let event = ipc(0x1200);
    if event == 0x300 {
        return;
    }
    if event >> 22 != 1 {
        panic!()
    }
    let i = ((event >> 19) & 3) as usize;
    let job = &mut jobs[i];
    job.value = event as u8;
    job.state = match (event >> 16) & 3 {
        1 if cfg!(agents) && event & (1 << 18) != 0 => b'Y',
        1 => b'E',
        2 => b'F',
        3 => b'T',
        _ => return,
    };
    match job.state {
        b'F' => job.faults = job.faults.saturating_add(1),
        b'T' => job.timeouts = job.timeouts.saturating_add(1),
        _ => (),
    }
    if let (b'F', Some(seed)) = (job.state, job.retry.take()) {
        if start(i, job, seed, false)[0] == b'H' {
            job.restarts = job.restarts.saturating_add(1);
        }
    }
}

fn live(banner: &[u8]) -> ! {
    send(banner);
    let ids: [u8; 4] = core::array::from_fn(|i| ipc(0xe00 + i as u64) as u8);
    send(&ids);
    let mut jobs = [Process {
        handle: 0,
        state: b'I',
        value: 0,
        retry: None,
        faults: 0,
        restarts: 0,
        timeouts: 0,
    }; 4];
    loop {
        advance(&mut jobs);
        let [op, id, arg] = core::array::from_fn(|_| loop {
            let byte = ipc(0x1201);
            if byte == 0x301 {
                break serial(256);
            }
            if byte >> 8 == 8 {
                break byte as u8;
            }
            advance(&mut jobs);
        });
        let mut reply = [b'D', 0];
        if let Some(i) = ids.iter().position(|&item| item == id) {
            // Bounded conditional cancellation. Never follow a restart into
            // the replacement generation, or cancel a task that did not park.
            let mut op = op;
            if op == b'K' {
                for _ in 0..32 {
                    if arg != jobs[i].handle || jobs[i].state != b'B' {
                        break;
                    }
                    if ipc(0x2800 | i as u64) == 0x324 {
                        op = b'C';
                        break;
                    }
                    advance(&mut jobs);
                }
            }
            let job = &mut jobs[i];
            let current = arg != 0 && arg == job.handle;
            reply = match op {
                b'V' if ipc(0xe20 + i as u64) != 0x331 => reply,
                #[cfg(agents)]
                b'X' if i == 1 && arg < 64 => admit(job, arg, false, 0x2900 | u64::from(arg)),
                b'N' | b'V' => start(i, job, arg, op == b'V'),
                #[cfg(runtime)]
                b'M' if arg == 0 => [op, ipc(0xe30 + i as u64) as u8],
                #[cfg(runtime)]
                b'P' if i == 1 && arg < 4 => {
                    let part = ipc(0xe40 + arg as u64);
                    if part >> 8 == 5 {
                        [op, part as u8]
                    } else {
                        reply
                    }
                }
                b'G' if arg == 0 && job.handle != 0 => [b'H', job.handle],
                b'F' if arg == 0 => [op, job.faults],
                b'T' if arg == 0 => [op, job.timeouts],
                b'J' if arg == 0 => [op, job.restarts],
                _ if (op == b'A' && arg == 0)
                    || (current && (op == b'S' || (cfg!(agents) && op == b'Q'))) =>
                {
                    let status = if ipc(0x2800 | i as u64) == 0x324 {
                        b'W'
                    } else if cfg!(agents) && job.state == b'Y' && op != b'Q' {
                        b'E' // Preserve the original A/S interface.
                    } else {
                        job.state
                    };
                    [status, if op == b'A' { job.handle } else { job.value }]
                }
                b'C' | b'R'
                    if current && {
                        let (base, ok) = if op == b'R' {
                            (0x2c00, 0x312)
                        } else {
                            (0x2400, 0x311)
                        };
                        ipc(base | ((i as u64) << 8) | u64::from(arg)) == ok
                    } =>
                {
                    job.state = op;
                    job.value = 0;
                    job.retry = None;
                    [op, 0]
                }
                _ => reply,
            };
        }
        let expected = jobs.iter().enumerate().fold(0x10000, |n, (i, j)| {
            if j.state == b'B' {
                n | (3 << (i * 4))
            } else {
                n
            }
        });
        if ipc(0xc00) != expected {
            panic!()
        }
        send(&reply);
    }
}
