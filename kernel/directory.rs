//! Four-party boot directory. The owner binds names to images, never the caller.
#[cfg(not(runtime))]
use super::profile;
use super::{elf, scheduler};
#[cfg(objects)]
const STORE: [u8; 4] = if cfg!(files) { *b"FILE" } else { *b"OBJS" };

#[derive(Clone, Copy)]
struct Entry {
    id: u8,
    limit: u8,
    mask: u8,
    name: u32,
    image: &'static [u8],
}

#[link_section = ".data"]
static mut TABLE: Option<[Entry; 4]> = None;

// SAFETY: invoked only once during explicit Launch boot. The four nonoverlapping
// snapshots lie between the boot image and peer stack, outside the frame pool.
pub unsafe fn init() {
    #[cfg(runtime)]
    let Some((m, images)) = (unsafe { super::storage::installed() }) else {
        return;
    };
    #[cfg(not(runtime))]
    let Some(m) = profile::manifest() else {
        return;
    };
    let persistent = cfg!(storage)
        && &m[..4]
            == if cfg!(agents) {
                b"AGT1"
            } else if cfg!(runtime) {
                b"RUN1"
            } else if cfg!(workspace) {
                b"WSP1"
            } else if cfg!(files) {
                b"FIL1"
            } else if cfg!(objects) {
                b"OBJ1"
            } else {
                b"STO1"
            };
    let live = persistent || &m[..4] == b"LIV1";
    if !live && &m[..4] != b"DIR1" {
        return;
    }
    let mut rows = [Entry {
        id: 0,
        limit: 0,
        mask: 0,
        name: 0,
        image: &[],
    }; 4];
    for (i, record) in m[4..].chunks_exact(8).enumerate() {
        let name = u32::from_be_bytes(record[4..].try_into().unwrap());
        let grant = if persistent {
            match &record[4..] {
                b"FILE" if cfg!(files) => 4,
                b"OBJS" if cfg!(objects) && !cfg!(files) => 3,
                b"LOGS" if !cfg!(objects) => 1,
                b"CONF" if !cfg!(objects) => 2,
                _ => 0,
            }
        } else {
            0
        };
        if record[0] == 0
            || !(1..=8).contains(&record[1])
            || record[3] != grant
            || rows[..i]
                .iter()
                .any(|old| old.id == record[0] || (name != 0 && name == old.name))
            || (name != 0
                && (record[2] != 0
                    || !record[4..]
                        .iter()
                        .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit())))
        {
            return;
        }
        #[cfg(not(runtime))]
        let key = [
            b"opt/raos/app0\0",
            b"opt/raos/app1\0",
            b"opt/raos/app2\0",
            b"opt/raos/app3\0",
        ][i];
        #[cfg(runtime)]
        let image = images[i];
        #[cfg(not(runtime))]
        let Some(image) = (unsafe { profile::snapshot(key, 0x10000 + i * 0x3000) }) else {
            return;
        };
        if !(cfg!(runtime) && i == 1 && image.is_empty()) && elf::parse(image).is_none() {
            return;
        }
        rows[i] = Entry {
            id: record[0],
            limit: record[1],
            mask: record[2],
            name,
            image,
        };
    }
    let mut providers = 0u8;
    for (i, row) in rows.iter().enumerate() {
        if row.name != 0 {
            providers |= 1 << i;
        }
    }
    if providers == 0 || providers == 15 || rows.iter().any(|row| row.mask & !providers != 0) {
        return;
    }
    #[cfg(objects)]
    if persistent
        && (!rows.iter().any(|r| r.name == u32::from_be_bytes(STORE)) || !super::storage::mount())
    {
        return;
    }
    #[cfg(all(storage, not(objects)))]
    if persistent
        && (!rows.iter().any(|r| r.name == u32::from_be_bytes(*b"LOGS"))
            || !rows.iter().any(|r| r.name == u32::from_be_bytes(*b"CONF"))
            || !super::storage::mount())
    {
        return;
    }
    unsafe {
        TABLE = Some(rows);
        LIVE = live;
    }
}

pub fn dispatch(op: u64) -> u64 {
    // AGT1 owner-only extended dispatcher launch shares normal admission.
    let pipe = cfg!(agents) && (0x2900..=0x293f).contains(&op);
    let op = if pipe { 0x2100 | (op & 63) } else { op };
    // SAFETY: trusted peer trap, serialized on one CPU with IF clear.
    let Some(rows) = (unsafe { TABLE }) else {
        return 0x300;
    };
    match op {
        0xe00..=0xe03 => 0x400 | u64::from(rows[(op & 3) as usize].id),
        #[cfg(runtime)]
        0xe40..=0xe43 if !rows[1].image.is_empty() => {
            0x500 | u64::from(super::storage::journal_version().to_le_bytes()[(op & 3) as usize])
        }
        #[cfg(runtime)]
        0xe30..=0xe33 => {
            let r = rows[(op & 3) as usize];
            if r.image.is_empty() {
                return 0x40;
            }
            u64::from(r.limit) | (u64::from(r.mask) << 4) | (u64::from(r.name != 0) << 7)
        }
        0x1200 => scheduler::step(),
        #[cfg(storage)]
        0xe10 if super::storage::mounted() => 0x332,
        0xe10 if unsafe { LIVE } => 0x330,
        0xe20..=0xe23 if rows[(op & 3) as usize].name != 0 => 0x331,
        0x1201 if scheduler::busy() => super::ipc::poll_serial(),
        0x1201 => 0x301,
        0x2c00..=0x2fff if unsafe { LIVE } => {
            let i = ((op >> 8) & 3) as usize;
            unsafe {
                if op as u8 == 0 || op as u8 != GEN[i] || REVOKED & (1 << i) != 0 {
                    return 0x300;
                }
                REVOKED |= 1 << i;
                scheduler::stop(i);
                0x312
            }
        }
        0x2000..=0x2803 if unsafe { LIVE } => {
            let i = if op >= 0x2800 {
                (op & 3) as usize
            } else {
                ((op >> 8) & 3) as usize
            };
            unsafe {
                if REVOKED & (1 << i) != 0 {
                    return 0x300;
                }
                if op >= 0x2800 {
                    return if sleeping(i) { 0x324 } else { 0x300 };
                }
                if op >= 0x2400 {
                    return if op as u8 == GEN[i] && scheduler::stop(i) {
                        0x311
                    } else {
                        0x300
                    };
                }
                if rows[i].image.is_empty() {
                    return 0x300;
                }
                let Some(next) = EPOCH.checked_add(1) else {
                    return 0x300;
                };
                if !scheduler::start(
                    i,
                    rows[i].image,
                    u16::from(op as u8) | (u16::from(pipe) << 8),
                    rows[i].limit,
                ) {
                    return 0x300;
                }
                GEN[i] = next;
                EPOCH = next;
                TAG[i] = 0;
                0x900 | u64::from(next)
            }
        }
        0x100000000..=0x1ffffffff if !unsafe { LIVE } => {
            let inputs: [(&[u8], u8, u8); 4] =
                core::array::from_fn(|i| (rows[i].image, (op >> (8 * i)) as u8, rows[i].limit));
            let Some(next) = (unsafe { EPOCH }).checked_add(1) else {
                return 0x300;
            };
            let result = scheduler::launch_set(&inputs, true);
            if result == 0x310 {
                unsafe {
                    EPOCH = next;
                    GEN = [next; 4]
                };
            }
            result
        }
        _ => 0x300,
    }
}

// One outstanding call per consumer. Only an accepted reply survives
// provider exit, and only until its original consumer collects it.
#[derive(Clone, Copy)]
enum Call {
    Idle,
    Queued(usize, u32),
    Delivered(usize),
    Reply(u64),
    Closed,
    Expired,
}
#[link_section = ".data"]
static mut CALLS: [Call; 4] = [Call::Idle; 4];
#[link_section = ".data"]
static mut EPOCH: u8 = 0;

pub fn disconnect(slot: usize) {
    // SAFETY: retire runs with interrupts masked on the boot CPU.
    unsafe {
        #[cfg(objects)]
        if TABLE.is_some_and(|rows| rows[slot].name == u32::from_be_bytes(STORE)) {
            super::storage::discard();
        }
        WAIT[slot] = 0;
        CALLS[slot] = Call::Idle;
        for call in &mut *(&raw mut CALLS) {
            if matches!(*call, Call::Queued(i, _) | Call::Delivered(i) if i == slot) {
                *call = Call::Closed;
            }
        }
    }
}

#[no_mangle]
extern "C" fn mailbox(op: u64, top: usize) -> u64 {
    const DENY: u64 = 0x300;
    let Some(me) = scheduler::TOP.iter().position(|&t| t == top) else {
        return DENY;
    };
    // SAFETY: the caller is executing inside its job gate; no scheduling
    // or mutable table access until this gate returns.
    unsafe {
        let Some(rows) = TABLE else { return DENY };
        #[cfg(objects)]
        if op >> 60 >= 12 {
            if rows[me].name != u32::from_be_bytes(STORE) {
                return DENY;
            }
            return super::storage::object_call(op);
        }
        #[cfg(all(storage, not(objects)))]
        if op >> 60 >= 12 {
            let area = match rows[me].name.to_be_bytes() {
                b if &b == b"LOGS" => 1,
                b if &b == b"CONF" => 2,
                _ => return DENY,
            };
            return super::storage::call(area, op);
        }
        let handle = |i: usize| (u64::from(rows[i].id) << 8) | u64::from(GEN[i]);
        let visible =
            |i: usize| rows[me].mask & (1 << i) != 0 && rows[i].name != 0 && scheduler::running(i);
        let destination = (op >> 32) & 65535;
        let word = |kind: u64| (kind << 60) | (handle(me) << 32) | u64::from(op as u32);
        let tag = (op >> 48) as u8;
        if op & 0x0f00_0000_0000_0000 != 0 || (tag != 0 && (!LIVE || !matches!(op >> 60, 7 | 9))) {
            return DENY;
        }
        match op >> 60 {
            11 if LIVE && op == 11 << 60 => 0x330,
            6 if destination == 0 => {
                for i in 0..4 {
                    if visible(i) && rows[i].name == op as u32 {
                        return 0x10000 | handle(i);
                    }
                }
                DENY
            }
            7 if matches!(CALLS[me], Call::Idle) && (!LIVE || tag > TAG[me]) => {
                for i in 0..4 {
                    if visible(i) && handle(i) == destination {
                        TAG[me] = tag;
                        CALLS[me] = Call::Queued(i, op as u32);
                        return 0x320;
                    }
                }
                DENY
            }
            8 if op == 8 << 60 && rows[me].name != 0 => {
                for i in 0..4 {
                    if let Call::Queued(target, value) = CALLS[i] {
                        if target == me {
                            #[cfg(files)]
                            if super::storage::mounted()
                                && rows[me].name == u32::from_be_bytes(STORE)
                            {
                                super::space::file_window(i, false);
                            }
                            CALLS[i] = Call::Delivered(me);
                            return (7 << 60)
                                | (u64::from(TAG[i]) << 48)
                                | (handle(i) << 32)
                                | u64::from(value);
                        }
                    }
                }
                0x322
            }
            8 if op == 8 << 60 => {
                let result = match CALLS[me] {
                    Call::Reply(value) => value,
                    Call::Closed => 0x323,
                    Call::Expired => 0x326,
                    _ => return 0x322,
                };
                CALLS[me] = Call::Idle;
                result
            }
            10 if LIVE && (op & !(15 | (10 << 60))) == 0 => {
                let ticks = op as u8;
                if rows[me].name != 0 {
                    if ticks != 0
                        || CALLS
                            .into_iter()
                            .any(|c| matches!(c, Call::Delivered(i) if i == me))
                    {
                        return DENY;
                    }
                } else if !(1..=8).contains(&ticks) || matches!(CALLS[me], Call::Idle) {
                    return DENY;
                }
                WAIT[me] = if ticks == 0 { 255 } else { ticks };
                if sleeping(me) {
                    return 0x324;
                }
                WAIT[me] = 0;
                mailbox(8 << 60, top)
            }
            9 => {
                for i in 0..4 {
                    if handle(i) == destination
                        && tag == TAG[i]
                        && matches!(CALLS[i], Call::Delivered(j) if j == me)
                    {
                        #[cfg(files)]
                        if super::storage::mounted()
                            && rows[me].name == u32::from_be_bytes(STORE)
                            && op as u32 <= 1024
                        {
                            super::space::file_window(i, true);
                        }
                        CALLS[i] = Call::Reply(word(9) | (u64::from(tag) << 48));
                        return 0x320;
                    }
                }
                DENY
            }
            _ => DENY,
        }
    }
}

// Single CPU, IF clear in mailbox, dispatch and scheduler callbacks.
#[link_section = ".data"]
static mut LIVE: bool = false;
#[link_section = ".data"]
static mut REVOKED: u8 = 0;
#[link_section = ".data"]
static mut GEN: [u8; 4] = [0; 4];
#[link_section = ".data"]
static mut TAG: [u8; 4] = [0; 4];
#[link_section = ".data"]
static mut WAIT: [u8; 4] = [0; 4];

pub fn sleeping(slot: usize) -> bool {
    unsafe {
        match WAIT[slot] {
            0 => false,
            255 => !CALLS
                .into_iter()
                .any(|call| matches!(call, Call::Queued(i, _) if i == slot)),
            _ => matches!(CALLS[slot], Call::Queued(..) | Call::Delivered(_)),
        }
    }
}

pub fn resume(slot: usize) -> Option<u64> {
    unsafe {
        if WAIT[slot] == 0 {
            return None;
        }
        WAIT[slot] = 0;
        Some(mailbox(8 << 60, scheduler::TOP[slot]))
    }
}

// Charge only the target provider's delivered timer interrupts.
pub fn tick(provider: usize) {
    unsafe {
        for i in 0..4 {
            if matches!(CALLS[i], Call::Queued(j,_) | Call::Delivered(j) if j == provider)
                && WAIT[i] != 0
            {
                if WAIT[i] == 1 {
                    // Retain the short-frame marker until resume consumes Expired.
                    CALLS[i] = Call::Expired;
                } else {
                    WAIT[i] -= 1;
                }
            }
        }
    }
}
