//! Separate OBJS service and register-only command client.
#![no_std]
#![no_main]
mod directory_call;
use directory_call::{trap, VERSION};

#[cfg(probe)]
#[repr(C)]
struct Script {
    magic: [u8; 8],
    count: u32,
    pairs: [[u32; 2]; 48],
}
#[cfg(probe)]
static mut SCRIPT: Script = Script {
    magic: *b"RAOSOPS1",
    count: 0,
    pairs: [[0; 2]; 48],
};

#[cfg(probe)]
fn run(seed: u64) -> u8 {
    if seed == 3 {
        for op in [12 << 60, 13 << 60, 14 << 60] {
            if trap(op) != 0x300 {
                panic!()
            }
        }
        return 3;
    }
    let count = unsafe { (&raw const SCRIPT.count).read_volatile() } as usize;
    if !(1..=48).contains(&count) {
        panic!()
    }
    let endpoint = trap((6 << 60) | u64::from(u32::from_be_bytes(*b"OBJS")));
    if endpoint >> 16 != 1 {
        return 0xfe;
    }
    let (first, last) = match seed {
        1 => (0, 1),
        2 => (1, count),
        _ => (0, count),
    };
    let mut limit = last;
    for i in first..last {
        let [command, expected] = unsafe { (&raw const SCRIPT.pairs[i]).read_volatile() };
        let route = ((i as u64 + 1) << 48) | ((endpoint & 65535) << 32);
        if trap((7 << 60) | route | u64::from(command)) != 0x320 {
            panic!()
        }
        let reply = trap((10 << 60) | 6);
        if reply >> 32 != (9 << 28) | (route >> 32) {
            panic!()
        }
        let value = reply as u32;
        if seed == 4 {
            // Interactive host reads the QEMU trace; stop at errors or EOF.
            if value >= 0xfffffff1 {
                return (i + 1) as u8;
            }
            if i == 0 && matches!(command >> 24, 10 | 11) {
                limit = 1 + (value as u8) as usize;
            }
            if i + 1 == limit {
                return limit as u8;
            }
        } else if value != expected {
            return 128 + i as u8;
        }
    }
    (last - first) as u8
}

#[no_mangle]
#[link_section = ".start"]
extern "C" fn start(seed: u64) -> ! {
    if unsafe { (&raw const VERSION).read_volatile() } != 1 {
        panic!()
    }
    let status = run(seed);
    unsafe { core::arch::asm!("int 0x81", in("rax") 0x700 | u64::from(status), options(noreturn)) }
}

#[cfg(objects)]
mod store {
    use super::trap;
    const BAD: u32 = 0xfffffff1;
    const DENIED: u32 = 0xfffffff2;
    const MISSING: u32 = 0xfffffff3;
    const EXISTS: u32 = 0xfffffff4;
    const QUOTA: u32 = 0xfffffff5;
    const FULL: u32 = 0xfffffff6;
    const CONFLICT: u32 = 0xfffffff7;
    const IO: u32 = 0xfffffff8;
    const OK: u64 = 1 << 32;
    type Image = [u32; 45];

    #[derive(Clone, Copy)]
    struct Draft {
        sender: u16,
        key: u16,
        base: u32,
        len: u8,
        used: u8,
        data: [u8; 16],
    }
    const EMPTY: Draft = Draft {
        sender: 0,
        key: 0,
        base: 0,
        len: 0,
        used: 0,
        data: [0; 16],
    };

    fn persist(image: &mut Image, next: Image) -> bool {
        for (i, &word) in next.iter().enumerate() {
            if trap((13 << 60) | ((i as u64) << 32) | u64::from(word)) != OK {
                return false;
            }
        }
        if trap(14 << 60) != OK {
            return false;
        }
        *image = next;
        true
    }

    fn request(image: &mut Image, draft: &mut Draft, sender: u16, cmd: u32) -> u32 {
        let id = (sender >> 8) as u8;
        let [op, a, b, arg] = cmd.to_be_bytes();
        if op == 3 {
            if draft.sender != sender || draft.used >= draft.len {
                return CONFLICT;
            }
            let n = usize::from(draft.len - draft.used).min(3);
            let part = [a, b, arg];
            if part[n..].iter().any(|&byte| byte != 0) {
                return BAD;
            }
            for &byte in &part[..n] {
                draft.data[draft.used as usize] = byte;
                draft.used += 1;
            }
            return 0;
        }
        let key = if op == 4 {
            if cmd != 4 << 24 || sender != draft.sender || draft.used != draft.len {
                return CONFLICT;
            }
            draft.key
        } else {
            u16::from_be_bytes([a, b])
        };
        let mut index = 0;
        let mut free = 0;
        let mut owned = 0;
        let mut used = 0;
        for i in (1..45).step_by(11) {
            let entry = image[i];
            if entry == 0 {
                if free == 0 {
                    free = i;
                }
                continue;
            }
            used += 1;
            if (entry >> 16) as u8 == id {
                owned += 1;
            }
            if entry as u16 == key {
                index = i;
            }
        }
        if cmd == 5 << 24 {
            return ((4 - used) << 8) | (2 - owned);
        }
        if !key.to_be_bytes().iter().all(|v| v.is_ascii_uppercase()) {
            return BAD;
        }
        let owner = index != 0 && (image[index] >> 16) as u8 == id;
        let shared = index != 0 && (image[index] >> 24) as u8 == id;
        if index != 0 && !owner && !(shared && matches!(op, 6 | 10)) {
            return DENIED;
        }
        let version = if index == 0 { 0 } else { image[index + 1] >> 8 };
        if op == 1 || op == 2 {
            if arg > 16 {
                return BAD;
            }
            if op == 1 && index != 0 {
                return EXISTS;
            }
            if op == 2 && index == 0 {
                return MISSING;
            }
            if index == 0 && owned >= 2 {
                return QUOTA;
            }
            if index == 0 && free == 0 {
                return FULL;
            }
            *draft = Draft {
                sender,
                key,
                base: version,
                len: arg,
                ..EMPTY
            };
            return 0;
        }
        if op == 4 {
            if draft.base != version {
                return CONFLICT;
            }
            if index == 0 && owned >= 2 {
                return QUOTA;
            }
            if index == 0 && free == 0 {
                return FULL;
            }
            if image[0] >= 0xffffff {
                return FULL;
            }
            let mut next = *image;
            next[0] += 1;
            if index == 0 {
                index = free;
                next[index] = u32::from(key) | (u32::from(id) << 16);
            }
            for j in 1..=5 {
                next[index + j + 5] = image[index + j];
            }
            next[index + 1] = (next[0] << 8) | u32::from(draft.len);
            for j in 0..4 {
                next[index + 2 + j] =
                    u32::from_le_bytes(draft.data[4 * j..4 * j + 4].try_into().unwrap());
            }
            *draft = EMPTY;
            return if persist(image, next) { image[0] } else { IO };
        }
        if index == 0 {
            return MISSING;
        }
        match op {
            6 | 7 | 10 | 11 => {
                let offset = index + if op & 1 == 0 { 1 } else { 6 };
                let info = image[offset];
                if info == 0 {
                    return MISSING;
                }
                if op >= 10 {
                    return if arg == 0 { info } else { BAD };
                }
                if arg >= info as u8 {
                    return BAD;
                }
                (image[offset + 1 + arg as usize / 4] >> ((arg % 4) * 8)) & 255
            }
            8 | 9 => {
                let mut next = *image;
                if op == 8 {
                    next[index] = (image[index] & 0xffffff) | (u32::from(arg) << 24);
                } else if arg == 0 {
                    next[index..index + 11].fill(0);
                } else {
                    return BAD;
                }
                if persist(image, next) {
                    0
                } else {
                    IO
                }
            }
            _ => BAD,
        }
    }

    pub fn run(_: u64) -> u8 {
        let mut image = [0u32; 45];
        for (i, word) in image.iter_mut().enumerate() {
            let result = trap((12 << 60) | ((i as u64) << 32));
            if result >> 32 != 1 {
                panic!()
            }
            *word = result as u32;
        }
        let mut drafts = [EMPTY; 3];
        loop {
            let msg = trap(10 << 60);
            if msg >> 60 != 7 {
                panic!()
            }
            let sender = (msg >> 32) as u16;
            // At most three client bindings. A new generation never inherits a draft.
            let i = drafts
                .iter()
                .position(|d| d.sender >> 8 == sender >> 8)
                .or_else(|| drafts.iter().position(|d| d.sender == 0))
                .unwrap();
            if drafts[i].sender != sender {
                drafts[i] = EMPTY;
            }
            let result = request(&mut image, &mut drafts[i], sender, msg as u32);
            let ack = trap((9 << 60) | (msg & 0xff_ffff_00000000) | u64::from(result));
            if !matches!(ack, 0x300 | 0x320) {
                panic!()
            }
        }
    }
}
#[cfg(objects)]
use store::run;
