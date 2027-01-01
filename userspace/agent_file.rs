//! Shared fixed-size private FILE record, with distinct queue and receipt names.
use super::trap;
const WINDOW: *mut u32 = 0x35400 as *mut u32;
pub(super) type Records = [[u8; 8]; 8];
fn put(i: usize, x: u32) {
    unsafe { WINDOW.add(i).write_volatile(x) }
}
fn get(i: usize) -> u32 {
    unsafe { WINDOW.add(i).read_volatile() }
}
pub(super) fn find(name: [u8; 4]) -> Option<u64> {
    let r = trap((6 << 60) | u64::from(u32::from_be_bytes(name)));
    (r >> 16 == 1).then_some(r & 65535)
}
pub(super) struct Client {
    pub(super) tag: u64,
    pub(super) file: u64,
    pub(super) handle: u32,
}
impl Client {
    pub(super) fn call(&mut self, endpoint: u64, command: u32) -> Option<u32> {
        self.tag += 1;
        let route = (self.tag << 48) | (endpoint << 32);
        if trap((7 << 60) | route | u64::from(command)) != 0x320 {
            return None;
        }
        let r = trap((10 << 60) | 8);
        (r >> 32 == (9 << 28) | (route >> 32)).then_some(r as u32)
    }
    pub(super) fn load(&mut self, create: bool) -> Option<Records> {
        put(
            0,
            u32::from_le_bytes(if cfg!(receipt) { *b"rcpt" } else { *b"jobs" }),
        );
        put(1, 0);
        put(2, 0);
        let mut status = self.call(self.file, 0x103)?;
        let mut rows = [[0; 8]; 8];
        let missing = status == 0x80000003;
        if missing {
            if !create {
                return Some(rows);
            }
            status = self.call(self.file, 0x102)?;
        }
        if status != 4 {
            return None;
        }
        self.handle = get(16);
        put(11, self.handle);
        put(12, 0);
        put(13, 0);
        match self.call(self.file, 7)? {
            0 if !cfg!(receipt) || missing => return Some(rows),
            64 => (),
            _ => return None,
        }
        for (i, r) in rows.iter_mut().enumerate() {
            r[..4].copy_from_slice(&get(16 + 2 * i).to_le_bytes());
            r[4..].copy_from_slice(&get(17 + 2 * i).to_le_bytes());
        }
        if cfg!(receipt) && rows == [[0; 8]; 8] {
            return None;
        }
        Some(rows)
    }
    pub(super) fn save(&mut self, rows: &Records) -> bool {
        put(11, self.handle);
        put(12, 0);
        put(13, 64);
        for (i, r) in rows.iter().enumerate() {
            put(16 + 2 * i, u32::from_le_bytes(r[..4].try_into().unwrap()));
            put(17 + 2 * i, u32::from_le_bytes(r[4..].try_into().unwrap()));
        }
        self.call(self.file, 8) == Some(0)
    }
}
