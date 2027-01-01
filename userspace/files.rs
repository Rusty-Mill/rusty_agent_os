//! FIL1 client and FILE service. One request per client launch.
#![no_std]
#![no_main]
mod directory_call;
use directory_call::{trap, VERSION};

const WINDOW: *mut u32 = 0x35400 as *mut u32;
#[cfg(fileprobe)]
static mut INPUT: [u8; 1096] = {
    let mut v = [0; 1096];
    v[0] = 0xab;
    v[1] = 0x73;
    v[2] = 0xc1;
    v[3] = 0x34;
    v
};

#[cfg(fileprobe)]
fn run() -> u8 {
    // Copy initialized input from the beginning of the data page backwards
    // into the shared ABI window; the two ranges may overlap.
    for i in (0..1088).rev() {
        unsafe {
            WINDOW
                .cast::<u8>()
                .add(i)
                .write_volatile((&raw const INPUT[i + 8]).read_volatile());
        }
    }
    let cmd = unsafe { WINDOW.add(10).read_volatile() };
    let endpoint = trap((6 << 60) | u64::from(u32::from_be_bytes(*b"FILE")));
    if endpoint >> 16 != 1 {
        return 30;
    }
    let route = (1 << 48) | ((endpoint & 65535) << 32);
    if trap((7 << 60) | route | u64::from(cmd)) != 0x320 {
        return 31;
    }
    let reply = trap((10 << 60) | 8);
    if reply >> 32 != (9 << 28) | (route >> 32) {
        return 32;
    }
    let n = reply as u32;
    if n > 1024 {
        return n as u8;
    }
    // Trace-only export of bytes already delivered into this client's page.
    for i in 0..(n as usize + 3) / 4 {
        let w = unsafe { WINDOW.add(16 + i).read_volatile() };
        if trap((15 << 60) | ((i as u64) << 32) | u64::from(w)) != 0x300 {
            panic!()
        }
    }
    0
}

#[cfg(workspace)]
#[path = "workspace.rs"]
mod service;
#[cfg(all(files, not(workspace)))]
mod service {
    use super::{trap, WINDOW};
    const BAD: u32 = 0x80000001;
    const DENIED: u32 = BAD + 1;
    const MISSING: u32 = BAD + 2;
    const EXISTS: u32 = BAD + 3;
    const QUOTA: u32 = BAD + 4;
    const FULL: u32 = BAD + 5;
    const IO: u32 = BAD + 6;
    const OK: u64 = 1 << 32;
    type Entry = [u32; 8];
    type Directory = [Entry; 4];

    fn name(offset: usize) -> Option<[u32; 5]> {
        let words: [u32; 5] =
            core::array::from_fn(|i| unsafe { WINDOW.add(offset + i).read_volatile() });
        let mut end = false;
        if !(words[0] as u8).is_ascii_alphanumeric() {
            return None;
        }
        for word in words {
            for byte in word.to_le_bytes() {
                if byte == 0 {
                    end = true;
                } else if end
                    || !(byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'-' | b'_'))
                {
                    return None;
                }
            }
        }
        Some(words)
    }
    fn sectors(slot: usize, entry: &mut Entry, write: bool) -> bool {
        for half in 0..2 {
            let result =
                trap((15 << 60) | ((write as u64) << 3) | ((slot as u64) << 1) | half as u64);
            if result >> 32 != 1 {
                return false;
            }
            if write {
                entry[6 + half] = result as u32;
            } else if entry[6 + half] != result as u32 {
                return false;
            }
        }
        true
    }
    fn save(dir: &Directory) -> bool {
        for (i, w) in dir.iter().flatten().enumerate() {
            if trap((13 << 60) | ((i as u64) << 32) | u64::from(*w)) != OK {
                return false;
            }
        }
        trap(14 << 60) == OK
    }
    fn request(dir: &mut Directory, owner: u8, cmd: u32) -> u32 {
        let op = cmd as u8;
        let arg = cmd >> 8;
        let view = |entry: &Entry| entry[5] as u8 == owner || (entry[5] >> 8) as u8 == owner;
        if cmd == 4 {
            let mut n = 0;
            for row in dir.iter().filter(|r| view(r)) {
                for word in &row[..6] {
                    unsafe { WINDOW.add(16 + n).write_volatile(*word) };
                    n += 1;
                }
            }
            return (n * 4) as u32;
        }
        let Some(src) = name(0) else { return BAD };
        let found = dir.iter().position(|r| r[..5] == src);
        let mut next = *dir;
        let mut dest = src;
        if op == 5 || op == 6 {
            let Some(new) = name(5) else { return BAD };
            dest = new;
        }
        if op != 1 {
            let Some(i) = found else { return MISSING };
            if dir[i][5] as u8 != owner && !(op == 3 && view(&dir[i])) {
                return DENIED;
            }
            match op {
                3 if arg == 0 => {
                    if !sectors(i, &mut next[i], false) {
                        return IO;
                    }
                    return (dir[i][5] >> 16) & 32767;
                }
                5 if arg == 0 => {
                    if dir.iter().any(|r| r[..5] == dest) {
                        return EXISTS;
                    }
                    next[i][..5].copy_from_slice(&dest);
                }
                7 if arg == 0 => next[i] = [0; 8],
                8 if arg <= 255 => next[i][5] = (next[i][5] & !0xff00) | (arg << 8),
                2 | 6 => (),
                _ => return BAD,
            }
        }
        if matches!(op, 1 | 2 | 6) {
            let mut len = arg;
            let idx = if op == 2 {
                found.unwrap()
            } else {
                if dir.iter().any(|r| r[..5] == dest) {
                    return EXISTS;
                }
                if dir.iter().filter(|r| r[5] as u8 == owner).count() >= 2 {
                    return QUOTA;
                }
                let Some(empty) = dir.iter().position(|r| r[5] == 0) else {
                    return FULL;
                };
                empty
            };
            if op == 6 {
                let i = found.unwrap();
                if arg != 0 || !sectors(i, &mut next[i], false) {
                    return IO;
                }
                len = (dir[i][5] >> 16) & 32767;
            }
            if len > 1024 {
                return BAD;
            }
            for j in len as usize..1024 {
                unsafe { WINDOW.cast::<u8>().add(64 + j).write_volatile(0) }
            }
            next[idx][..5].copy_from_slice(&dest);
            next[idx][5] =
                ((dir[idx][5] ^ 0x80000000) & 0x8000ff00) | (len << 16) | u32::from(owner);
            if !sectors(idx, &mut next[idx], true) {
                return IO;
            }
        }
        if !save(&next) {
            return IO;
        }
        *dir = next;
        0
    }
    pub fn run() -> u8 {
        let mut dir = [[0; 8]; 4];
        for (i, word) in dir.iter_mut().flatten().enumerate() {
            let result = trap((12 << 60) | ((i as u64) << 32));
            if result >> 32 != 1 {
                panic!()
            }
            *word = result as u32;
        }
        loop {
            let msg = trap(10 << 60);
            if msg >> 60 != 7 {
                panic!()
            }
            let answer = request(&mut dir, (msg >> 40) as u8, msg as u32);
            let result = trap((9 << 60) | (msg & 0xff_ffff_00000000) | u64::from(answer));
            if !matches!(result, 0x320 | 0x300) {
                panic!()
            }
        }
    }
}
#[cfg(files)]
use service::run;
#[no_mangle]
#[link_section = ".start"]
extern "C" fn start() -> ! {
    // VERSION may lie inside the fixed transfer window. Read it only at entry.
    if unsafe { (&raw const VERSION).read_volatile() } != 1 {
        panic!()
    }
    let code = run();
    unsafe { core::arch::asm!("int 0x81",in("rax") 0x700 | u64::from(code),options(noreturn)) }
}
