//! Disk-installed deterministic workers and their separate persistent dispatcher.
#![no_std]
#![no_main]
mod directory_call;
use directory_call::{trap, VERSION};

fn calculate(role: u32, n: u32) -> u32 {
    if role == 1 {
        (1..=n).sum()
    } else {
        (2..=n).filter(|&v| (2..v).all(|d| v % d != 0)).count() as u32
    }
}

#[cfg(not(dispatch))]
fn run(_: u16) -> u8 {
    let kind = if cfg!(sum) { 1u32 } else { 2 };
    loop {
        let msg = trap(10 << 60);
        if msg >> 60 != 7 || (msg >> 40) as u8 != 83 {
            panic!()
        }
        let input = msg as u32;
        let n = input & 63;
        let answer = if input == 0 {
            0xa6000000 | kind
        } else if input >> 24 != 0xd2 || (input >> 16) & 255 != kind || n == 0 {
            0xffffffff
        } else {
            if cfg!(worker_fault) {
                panic!()
            }
            let value = calculate(kind, n);
            let value = if cfg!(worker_bad) { 65535 } else { value };
            0xd3000000 | (input & 0xff00) << 8 | value
        };
        if !matches!(
            trap((9 << 60) | (msg & 0xff_ffff_00000000) | u64::from(answer)),
            0x320 | 0x300
        ) {
            panic!()
        }
    }
}

#[cfg(dispatch)]
mod queue {
    use super::trap;
    const WINDOW: *mut u32 = 0x35400 as *mut u32;
    const MISSING: u8 = 240;
    const UNAVAILABLE: u8 = 241;
    const FULL: u8 = 242;
    const INVALID: u8 = 243;
    const IO: u8 = 244;
    type Records = [[u8; 8]; 8];
    fn put(i: usize, x: u32) {
        unsafe { WINDOW.add(i).write_volatile(x) }
    }
    fn get(i: usize) -> u32 {
        unsafe { WINDOW.add(i).read_volatile() }
    }
    fn find(name: [u8; 4]) -> Option<u64> {
        let r = trap((6 << 60) | u64::from(u32::from_be_bytes(name)));
        (r >> 16 == 1).then_some(r & 65535)
    }
    struct Client {
        tag: u64,
        file: u64,
        handle: u32,
    }
    impl Client {
        fn call(&mut self, endpoint: u64, command: u32) -> Option<u32> {
            self.tag += 1;
            let route = (self.tag << 48) | (endpoint << 32);
            if trap((7 << 60) | route | u64::from(command)) != 0x320 {
                return None;
            }
            let r = trap((10 << 60) | 8);
            (r >> 32 == (9 << 28) | (route >> 32)).then_some(r as u32)
        }
        fn agent(&mut self, kind: u8) -> Option<u64> {
            let endpoint = find(if kind == 1 { *b"SUM1" } else { *b"PRIM" })?;
            if endpoint >> 8 != 95 + u64::from(kind)
                || self.call(endpoint, 0)? != 0xa6000000 | u32::from(kind)
            {
                return None;
            }
            Some(endpoint)
        }
        fn load(&mut self, create: bool) -> Option<Records> {
            put(0, u32::from_le_bytes(*b"jobs"));
            put(1, 0);
            put(2, 0);
            let mut status = self.call(self.file, 0x103)?;
            let mut rows = [[0; 8]; 8];
            if status == 0x80000003 {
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
                0 => return Some(rows),
                64 => (),
                _ => return None,
            }
            for (i, r) in rows.iter_mut().enumerate() {
                r[..4].copy_from_slice(&get(16 + 2 * i).to_le_bytes());
                r[4..].copy_from_slice(&get(17 + 2 * i).to_le_bytes());
            }
            Some(rows)
        }
        fn save(&mut self, rows: &Records) -> bool {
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
    // Each row carries its own compact append-only state history. Up to
    // three attempts fit: queued, running, queued, running, queued, running, done.
    fn transition(r: &mut [u8; 8], state: u8) {
        let history = u32::from_le_bytes([r[5], r[6], r[7], 0]);
        r[5..].copy_from_slice(&((history << 3) | u32::from(state)).to_le_bytes()[..3]);
        r[1] = (r[1] & 0x78) | state;
    }
    fn kind(spec: u8) -> u8 {
        1 + ((spec >> 6) & 1)
    }
    // Read-only verification of the selected result and its dependency chain.
    // Only strictly earlier predecessors are legal, so at most eight visits.
    fn replay(rows: &Records, task: u8) -> u8 {
        let mut id = task;
        let mut before = 9;
        loop {
            let r = rows[usize::from(id - 1)];
            if r[0] == 0 && id == task {
                return MISSING;
            }
            let n = r[0] & 63;
            let parent = (r[1] >> 3) & 7;
            let attempts = r[2] & 3;
            let order = (r[2] >> 2) & 15;
            let cond = r[2] >> 6;
            let piped = r[0] & 128 != 0;
            if n == 0
                || r[1] & 135 != 3
                || attempts == 0
                || order == 0
                || order >= before
                || parent >= id
                || cond == 3
                || (!piped && cond != 0)
            {
                return INVALID;
            }
            let mut history = 1u32;
            for attempt in 1..=attempts {
                history = (history << 6) | 16 | if attempt == attempts { 3 } else { 1 };
            }
            if history != u32::from_le_bytes([r[5], r[6], r[7], 0])
                || super::calculate(u32::from(kind(r[0])), u32::from(n))
                    != u32::from(u16::from_le_bytes([r[3], r[4]]))
            {
                return INVALID;
            }
            if parent == 0 {
                return if piped { INVALID } else { task };
            }
            let prev = rows[usize::from(parent - 1)];
            if piped && (prev[3] != n || prev[4] != 0 || (cond != 0 && n & 1 != cond - 1)) {
                return INVALID;
            }
            before = order;
            id = parent;
        }
    }
    pub fn run(command: u16) -> u8 {
        let seed = command as u8;
        let Some(file) = find(*b"FILE") else {
            return IO;
        };
        let mut client = Client {
            tag: 0,
            file,
            handle: 0,
        };
        if (304..312).contains(&command) {
            return match client.load(false) {
                Some(rows) => replay(&rows, (seed & 7) + 1),
                None => IO,
            };
        }
        if command >= 256 {
            let source = seed & 7;
            if source == 0 || seed >= 48 {
                return INVALID;
            }
            let Some(mut rows) = client.load(false) else {
                return IO;
            };
            if rows[source as usize - 1][0] == 0 {
                return MISSING;
            }
            let Some(i) = rows.iter().position(|r| r[0] == 0) else {
                return FULL;
            };
            if i < source as usize {
                return INVALID;
            }
            let spec = 128 | ((seed & 8) << 3);
            if client.agent(kind(spec)).is_none() {
                return UNAVAILABLE;
            }
            rows[i] = [spec, 1 | (source << 3), (seed >> 4) << 6, 0, 0, 1, 0, 0];
            return if client.save(&rows) { i as u8 + 1 } else { IO };
        }
        if seed == 0 {
            return u8::from(client.agent(1).is_some())
                | (u8::from(client.agent(2).is_some()) << 1);
        }
        let submit = seed < 128 && seed & 63 != 0;
        if submit && client.agent(kind(seed)).is_none() {
            return UNAVAILABLE;
        }
        // Test-only dispatcher: fail the first, result and final reads of
        // three different tasks, leaving all preceding reads intact.
        if cfg!(cut) && matches!(seed, 144 | 155 | 167) {
            return IO;
        }
        let Some(mut rows) = client.load(submit) else {
            return IO;
        };
        if (144..208).contains(&seed) {
            let row = rows[((seed - 144) / 8) as usize];
            if row[0] == 0 {
                return MISSING;
            }
            // A byte can equal any status, including IO. Tag successful reads.
            super::exit(0x800 | u64::from(row[(seed & 7) as usize]));
        }
        if submit {
            let Some(i) = rows.iter().position(|r| r[0] == 0) else {
                return FULL;
            };
            rows[i] = [seed, 1, 0, 0, 0, 1, 0, 0];
            return if client.save(&rows) { i as u8 + 1 } else { IO };
        }
        if (136..144).contains(&seed) || (208..216).contains(&seed) {
            let i = (seed & 7) as usize;
            let r = &mut rows[i];
            if r[0] == 0 {
                return MISSING;
            }
            if seed < 144 && matches!(r[1] & 7, 1 | 2) {
                transition(r, 4);
            } else if seed >= 208 && r[1] & 7 == 2 && r[2] & 3 < 3 {
                transition(r, 1);
            } else {
                return INVALID;
            }
            return if client.save(&rows) { i as u8 + 1 } else { IO };
        }
        // Four control ranges fit in the original one-byte launch ABI.
        // An edge can point only to an earlier ID, so cycles are impossible.
        if seed != 128 && seed < 252 {
            let (i, bit) = match seed {
                64 => (0, 64),
                129..=135 => ((seed - 128) as usize, 64),
                216..=223 => ((seed - 216) as usize, 128),
                224..=251 => {
                    let mut child = 1;
                    let mut parent = (seed - 224) as usize;
                    while parent >= child {
                        parent -= child;
                        child += 1;
                    }
                    if rows[parent][0] == 0 {
                        return MISSING;
                    }
                    (child, ((parent + 1) << 3) as u8)
                }
                _ => return INVALID,
            };
            let r = &mut rows[i];
            if r[0] == 0 {
                return MISSING;
            }
            if r[1] & 7 != 1 {
                return INVALID;
            }
            if bit < 64 {
                if r[1] & 56 != 0 || r[2] != 0 {
                    return INVALID;
                }
                r[1] |= bit;
            } else {
                r[1] ^= bit;
            }
            return if client.save(&rows) { i as u8 + 1 } else { IO };
        }
        let batch = seed != 128;
        let limit = if batch { seed - 251 } else { 1 };
        let mut receipt = 0;
        let mut skipped = 0;
        for _ in 0..limit {
            let mut best = None;
            for (i, r) in rows.iter().enumerate() {
                let parent = ((r[1] >> 3) & 7) as usize;
                if r[1] & 135 != 1 || skipped & (1 << kind(r[0])) != 0 {
                    continue;
                }
                if parent > 0 && rows[parent - 1][1] & 7 != 3 {
                    continue;
                }
                if best.is_none() {
                    best = Some(i);
                }
                if r[1] & 64 != 0 {
                    best = Some(i);
                    break;
                }
            }
            let Some(i) = best else {
                return if batch { receipt } else { 245 };
            };
            if rows[i][0] & 128 != 0 {
                let parent = ((rows[i][1] >> 3) & 7) as usize;
                if parent == 0 || parent > i {
                    return INVALID;
                }
                let prev = rows[parent - 1];
                let n = u16::from_le_bytes([prev[3], prev[4]]);
                // Validate before narrowing, even for a false branch.
                let condition = rows[i][2] >> 6;
                if !(1..=63).contains(&n) || (condition != 0 && n & 1 != u16::from(condition - 1)) {
                    transition(&mut rows[i], if (1..=63).contains(&n) { 5 } else { 6 });
                    if !client.save(&rows) {
                        return IO;
                    }
                    if !batch {
                        return i as u8 + 1;
                    }
                    continue;
                }
                rows[i][0] = (rows[i][0] & 192) | n as u8;
            }
            let role = kind(rows[i][0]);
            let Some(agent) = client.agent(role) else {
                if !batch {
                    return UNAVAILABLE;
                }
                skipped |= 1 << role;
                continue;
            };
            rows[i][2] += 1;
            transition(&mut rows[i], 2);
            if !client.save(&rows) {
                return IO;
            }
            let token = ((i as u32 + 1) << 4) | u32::from(rows[i][2] & 3);
            let cmd =
                0xd2000000 | (u32::from(role) << 16) | (token << 8) | u32::from(rows[i][0] & 63);
            let answer = client.call(agent, cmd);
            // Validate a reply before allowing its value into another request.
            let n = cmd & 63;
            let Some(answer) = answer.filter(|w| {
                let value = w & 65535;
                w >> 16 == 0xd300 | token
                    && if role == 1 {
                        value == n * (n + 1) / 2
                    } else if n == 1 {
                        value == 0
                    } else {
                        (1..=(n + 1) / 2).contains(&value)
                    }
            }) else {
                if !batch {
                    return 246;
                }
                skipped |= 1 << role;
                receipt += 8;
                continue;
            };
            if cfg!(cut) {
                panic!()
            }
            let order = 1 + rows.iter().filter(|r| r[1] & 7 == 3).count() as u8;
            rows[i][2] |= order << 2;
            rows[i][3..5].copy_from_slice(&(answer as u16).to_le_bytes());
            transition(&mut rows[i], 3);
            if !client.save(&rows) {
                return 246;
            }
            if !batch {
                return i as u8 + 1;
            }
            receipt += 1;
        }
        receipt
    }
}
#[cfg(dispatch)]
use queue::run;
#[no_mangle]
#[link_section = ".start"]
extern "C" fn start(seed: u64) -> ! {
    if unsafe { (&raw const VERSION).read_volatile() } != 1 {
        panic!()
    }
    let code = run(seed as u16);
    exit(0x700 | u64::from(code))
}

fn exit(word: u64) -> ! {
    unsafe { core::arch::asm!("int 0x81",in("rax") word,options(noreturn)) }
}
