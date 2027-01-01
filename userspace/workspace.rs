//! Private workspace roots. Row = name[3], generation, size/parent/owner,
//! packed block numbers and six independent content checksums.
use super::{trap, WINDOW};
const BAD: u32 = 0x80000001;
const DENIED: u32 = BAD + 1;
const MISSING: u32 = BAD + 2;
const EXISTS: u32 = BAD + 3;
const QUOTA: u32 = BAD + 4;
const FULL: u32 = BAD + 5;
const IO: u32 = BAD + 6;
const STALE: u32 = BAD + 7;
const BUSY: u32 = BAD + 8;
const DIR: u32 = 65535;
const OK: u64 = 1 << 32;
#[derive(Clone, Copy)]
struct Directory {
    rows: [[u32; 12]; 6],
    high: u32,
}
fn input(i: usize) -> u32 {
    unsafe { WINDOW.add(i).read_volatile() }
}
fn output(i: usize, w: u32) {
    unsafe { WINDOW.add(16 + i).write_volatile(w) }
}
fn save(dir: &Directory) -> bool {
    for (i, &w) in dir
        .rows
        .iter()
        .flatten()
        .chain(core::iter::once(&dir.high))
        .enumerate()
    {
        if trap((13 << 60) | ((i as u64) << 32) | u64::from(w)) != OK {
            return false;
        }
    }
    trap(14 << 60) == OK
}
fn request(dir: &mut Directory, id: u8, cmd: u32) -> u32 {
    let op = cmd as u8;
    let depth = cmd >> 8;
    let mut next = *dir;
    let mut response = 0;
    let mut parent = u32::from(id);
    if depth > 3 {
        return BAD;
    }
    if op == 4 || matches!(op, 1..=3 | 5) && depth != 0 {
        for j in 0..depth as usize {
            let name = [input(3 * j), input(3 * j + 1), input(3 * j + 2)];
            let found = dir
                .rows
                .iter()
                .position(|r| r[4] & 65535 == parent && r[..3] == name);
            if j + 1 == depth as usize && op != 4 {
                if op <= 2 {
                    if found.is_some() {
                        return EXISTS;
                    }
                    let Some(r) = next.rows.iter_mut().find(|r| r[3] == 0) else {
                        return FULL;
                    };
                    let reserved = trap((15 << 60) | 32);
                    let gen = reserved as u32;
                    if reserved >> 32 != 1 || gen <= dir.high {
                        return IO;
                    }
                    next.high = gen;
                    r[..3].copy_from_slice(&name);
                    r[3] = gen;
                    r[4] = parent;
                    if op == 1 {
                        r[4] |= DIR << 16;
                    } else {
                        output(0, gen);
                        response = 4;
                    }
                } else {
                    let Some(i) = found else {
                        return MISSING;
                    };
                    if op == 3 {
                        if dir.rows[i][4] >> 16 == DIR {
                            return BAD;
                        }
                        output(0, dir.rows[i][3]);
                        return 4;
                    }
                    if dir.rows.iter().any(|r| ((r[4] >> 8) & 255) == i as u32 + 1) {
                        return BUSY;
                    }
                    next.rows[i] = [0; 12];
                }
                break;
            }
            let Some(i) = found else {
                return MISSING;
            };
            if dir.rows[i][4] >> 16 != DIR {
                return BAD;
            }
            parent = u32::from(id) | ((i as u32 + 1) << 8);
        }
        if op == 4 {
            let mut n = 0;
            for r in &dir.rows {
                if r[4] & 65535 == parent {
                    for &w in &r[..3] {
                        output(n, w);
                        n += 1;
                    }
                }
            }
            return n as u32 * 4;
        }
    } else if matches!(cmd, 10..=14) {
        let slot = input(11);
        if !(1..=3).contains(&slot) {
            return BAD;
        }
        // Owner comes from the authenticated message, never the request body.
        let key = (15 << 60) | (1 << 32) | (u64::from(id) << 16) | (u64::from(slot) << 8);
        let part = match cmd {
            10 => 0,
            11 => 1,
            13 => 10,
            14 => 11,
            _ if input(12) < 8 => input(12) + 2,
            _ => return BAD,
        };
        let reply = trap(key | u64::from(part));
        if cmd == 13 && reply == OK {
            *dir = load();
        }
        return if reply >> 32 == 1 { reply as u32 } else { IO };
    } else if cmd == 9 {
        let mut pair = [0; 2];
        for (j, index) in pair.iter_mut().enumerate() {
            let handle = input(11 + j);
            let Some(i) = dir.rows.iter().position(|r| handle != 0 && r[3] == handle) else {
                return STALE;
            };
            if dir.rows[i][4] as u8 != id {
                return DENIED;
            }
            if dir.rows[i][4] >> 16 == DIR {
                return BAD;
            }
            *index = i;
        }
        let [a, b] = pair;
        if a == b {
            return BAD;
        }
        // Exchange length, block map and CRCs in one directory publication.
        for (dst, src) in [(a, b), (b, a)] {
            next.rows[dst][4] = (dir.rows[dst][4] & 65535) | (dir.rows[src][4] & !65535);
            next.rows[dst][5..].copy_from_slice(&dir.rows[src][5..]);
        }
    } else if cmd == 6 || cmd == 7 || cmd == 8 {
        return content(dir, id, op);
    } else {
        return BAD;
    }
    if !save(&next) {
        return IO;
    }
    *dir = next;
    response
}
fn content(dir: &mut Directory, id: u8, op: u8) -> u32 {
    let mut used = 0u32;
    let (mut nodes, mut bytes, mut blocks) = (0, 0, 0);
    for r in &dir.rows {
        let own = r[4] as u8 == id;
        if own {
            nodes += 1;
        }
        let len = r[4] >> 16;
        if len == DIR {
            continue;
        }
        let count = len.div_ceil(512);
        if own {
            bytes += len;
            blocks += count;
        }
        for j in 0..count {
            used |= 1 << ((r[5] >> (4 * j)) & 15);
        }
    }
    if op == 6 {
        for (i, v) in [nodes, bytes, blocks, 16 - used.count_ones()]
            .into_iter()
            .enumerate()
        {
            output(i, v);
        }
        return 16;
    }
    let h = input(11);
    let Some(index) = dir.rows.iter().position(|r| r[3] == h && h != 0) else {
        return STALE;
    };
    let r = &dir.rows[index];
    if r[4] as u8 != id {
        return DENIED;
    }
    let len = r[4] >> 16;
    let offset = input(12);
    let n = input(13);
    if len == DIR || offset > len {
        return BAD;
    }
    let inside = offset % 512;
    let j = (offset / 512) as usize;
    if op == 7 && offset == len {
        return 0;
    }
    if j >= 6 || op == 8 && (n == 0 || n > 512 - inside) {
        return BAD;
    }
    let allocated = j < len.div_ceil(512) as usize;
    if allocated {
        let block = (r[5] >> (j * 4)) & 15;
        if trap((15 << 60) | u64::from(block)) != OK | u64::from(r[6 + j]) {
            return IO;
        }
    } else if blocks >= 8 {
        return QUOTA;
    }
    // Request and sector scratch occupy disjoint halves of the fixed payload.
    let buf = WINDOW.cast::<u8>();
    unsafe {
        let data = buf.add(64);
        let sector = data.add(512);
        if !allocated {
            for k in 0..512 {
                sector.add(k).write_volatile(0);
            }
        }
        let at = sector.add(inside as usize);
        if op == 7 {
            let take = (len - offset).min(512 - inside);
            for k in 0..take as usize {
                data.add(k).write_volatile(at.add(k).read_volatile());
            }
            return take;
        }
        for k in 0..n as usize {
            at.add(k).write_volatile(data.add(k).read_volatile());
        }
    }
    // Reserve a spare so even a full logical pool permits replacement.
    if !allocated && used.count_ones() >= 15 {
        return FULL;
    }
    let block = used.trailing_ones();
    if block >= 16 {
        return FULL;
    }
    let reply = trap((15 << 60) | 16 | u64::from(block));
    if reply >> 32 != 1 {
        return IO;
    }
    let mut next = *dir;
    let entry = &mut next.rows[index];
    entry[4] = (r[4] & 65535) | (len.max(offset + n) << 16);
    entry[5] = (r[5] & !(15 << (4 * j))) | (block << (4 * j));
    entry[6 + j] = reply as u32;
    if !save(&next) {
        return IO;
    }
    *dir = next;
    0
}
fn load() -> Directory {
    let mut dir = Directory {
        rows: [[0; 12]; 6],
        high: 0,
    };
    for (i, word) in dir
        .rows
        .iter_mut()
        .flatten()
        .chain(core::iter::once(&mut dir.high))
        .enumerate()
    {
        let result = trap((12 << 60) | ((i as u64) << 32));
        if result >> 32 != 1 {
            panic!()
        }
        *word = result as u32;
    }
    dir
}
pub fn run() -> u8 {
    let mut dir = load();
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
