//! LOGS, CONF and their client; optional per-provider snapshots. One role per executable.
#![no_std]
#![no_main]
mod directory_call;
use directory_call::{trap, VERSION};

const BAD: u32 = 1;
const DENIED: u32 = 2;
const MISSING: u32 = 3;

#[cfg(not(agent))]
fn snapshot() -> Option<[u32; 4]> {
    let mut words = [0; 4];
    for (i, word) in words.iter_mut().enumerate() {
        let value = trap((12 << 60) | ((i as u64) << 32));
        if i == 0 && value == 0x300 {
            return None;
        }
        if value >> 32 != 1 {
            panic!()
        }
        *word = value as u32;
    }
    Some(words)
}

#[cfg(logger)]
fn run(reader: u8) -> u8 {
    let mut records = [0u32; 4];
    let mut head = 0;
    let mut count = 0usize;
    let disk = snapshot();
    if let Some(saved) = disk {
        for value in saved {
            if value != 0 {
                records[count] = value;
                count += 1;
            }
        }
        head = count % 4;
    }
    serve(|sender, request| {
        match request {
            0x01000000..=0x0100ffff => {
                // Only the gate supplies the high half (ID and generation).
                let event = (u32::from(sender) << 16) | (request & 65535);
                if disk.is_some() && trap((14 << 60) | u64::from(event)) != 1 << 32 {
                    return 0x104;
                }
                records[head] = event;
                head = (head + 1) % 4;
                count = (count + 1).min(4);
                count as u32
            }
            0x01010000..=0x01ffffff => 0x100 | BAD,
            _ if (sender >> 8) as u8 != reader => 0x100 | DENIED,
            0x02000000 => count as u32,
            0x03000000..=0x03000003 => {
                let index = request as u8 as usize;
                if index >= count {
                    0x100 | MISSING
                } else {
                    records[(head + 4 - count + index) % 4]
                }
            }
            _ => 0x100 | BAD,
        }
    })
}

#[cfg(settings)]
fn run(writer: u8) -> u8 {
    let disk = snapshot();
    let mut slots = disk
        .unwrap_or([0; 4])
        .map(|word| (word != 0).then_some(word as u16));
    serve(|sender, request| {
        let [op, key, hi, lo] = request.to_be_bytes();
        let Some(slot) = slots.get_mut(key as usize) else {
            return BAD << 24;
        };
        match op {
            1 if hi == 0 && lo == 0 => slot.map_or(MISSING << 24, u32::from),
            2 | 3 if (sender >> 8) as u8 != writer => DENIED << 24,
            2 | 3 if op == 2 || (hi == 0 && lo == 0) => {
                let value = (op == 2).then_some(u16::from_be_bytes([hi, lo]));
                let encoded = value.map_or(0, |n| 65536 | u64::from(n));
                if disk.is_some() && trap((13 << 60) | (u64::from(key) << 32) | encoded) != 1 << 32
                {
                    return 4 << 24;
                }
                *slot = value;
                0
            }
            _ => BAD << 24,
        }
    })
}

#[cfg(not(agent))]
fn serve(mut handler: impl FnMut(u16, u32) -> u32) -> ! {
    loop {
        let msg = trap(10 << 60);
        if msg >> 60 != 7 {
            panic!()
        }
        let result = handler((msg >> 32) as u16, msg as u32);
        // A caller can retire or expire during processing. Drop the reply;
        // never rerun the operation or redirect it to another generation.
        let ack = trap((9 << 60) | (msg & 0xff_ffff_00000000) | u64::from(result));
        if !matches!(ack, 0x320 | 0x300) {
            panic!()
        }
    }
}

#[cfg(agent)]
fn run(seed: u8) -> u8 {
    let mut tag = 0u64;
    let mut call = |name: &[u8; 4], payload: u32| {
        let endpoint = trap((6 << 60) | u64::from(u32::from_be_bytes(*name)));
        if endpoint >> 16 != 1 {
            return 0xfe000000;
        }
        tag += 1;
        let route = (tag << 48) | ((endpoint & 65535) << 32);
        if trap((7 << 60) | route | u64::from(payload)) != 0x320 {
            panic!()
        }
        let reply = trap((10 << 60) | 5);
        if reply >> 32 != (9 << 28) | (route >> 32) {
            panic!()
        }
        reply as u32
    };
    match seed {
        206 => {
            for op in [12 << 60, (13 << 60) | 65537, (14 << 60) | 0x53030001] {
                if trap(op) != 0x300 {
                    panic!()
                }
            }
            211
        }
        207 => {
            if call(b"CONF", 0x01030000) != MISSING << 24 {
                panic!()
            }
            call(b"CONF", 0x01000000) as u8
        }
        205 => {
            if call(b"LOGS", 0x01535303) != 0x100 | BAD {
                panic!()
            }
            call(b"LOGS", 0x01005303) as u8
        }
        203 => {
            let result = call(b"LOGS", 0x03000000);
            if result != 0x100 | DENIED {
                panic!()
            }
            DENIED as u8
        }
        204 => {
            for (request, expected) in [
                (0x02000011, 0),
                (0x0203ffff, 0),
                (0x01030000, 65535),
                (0x02040001, BAD << 24),
                (0x01000001, BAD << 24),
                (0x03030000, 0),
                (0x01030000, MISSING << 24),
            ] {
                if call(b"CONF", request) != expected {
                    panic!()
                }
            }
            call(b"CONF", 0x01000000) as u8
        }
        202 => {
            let n = call(b"LOGS", 0x02000000);
            if n > 4 {
                panic!()
            }
            for i in 0..n {
                if call(b"LOGS", 0x03000000 | i) >> 16 == 0 {
                    panic!()
                }
            }
            n as u8
        }
        201 => {
            let value = call(b"CONF", 0x01010000);
            if value > 255 {
                return (value >> 24) as u8;
            }
            if call(b"LOGS", 0x01000200 | value) > 4 {
                panic!()
            }
            value as u8
        }
        _ => {
            let result = call(b"CONF", 0x02010000 | u32::from(seed));
            if result != 0 {
                return (result >> 24) as u8;
            }
            if call(b"LOGS", 0x01000100 | u32::from(seed)) > 4 {
                panic!()
            }
            seed
        }
    }
}

#[no_mangle]
#[link_section = ".start"]
extern "C" fn start(seed: u64) -> ! {
    if unsafe { (&raw const VERSION).read_volatile() } != 1 || trap(11 << 60) != 0x330 {
        panic!()
    }
    let code = run(seed as u8);
    unsafe { core::arch::asm!("int 0x81", in("rax") 0x700 | u64::from(code), options(noreturn)) }
}
