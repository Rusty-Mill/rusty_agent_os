//! Boot-only slot bindings. Discovery never grants execution rights.
use super::{elf, profile, scheduler};

#[derive(Clone, Copy)]
struct Slot {
    id: u8,
    generation: u8,
    rights: u8,
    mail: u8,
    rpc: bool,
    limit: u8,
    payload: &'static [u8],
}

#[link_section = ".data"]
static mut TABLE: Option<[Slot; 2]> = None;

// SAFETY: boot CPU only, exactly once, before user entry.
pub unsafe fn init() {
    let Some(m) = profile::manifest() else { return };
    let rpc = &m[..4] == b"RQP1";
    let messaging = rpc || &m[..4] == b"RMQ1";
    if (!messaging && &m[..4] != b"RAR1") || m[4] == 0 || m[8] == 0 || m[4] == m[8] {
        return;
    }
    let max_mail = if messaging { 3 } else { 0 };
    for record in m[4..].chunks_exact(4) {
        if !matches!(record[1], 0 | 1 | 3) || !(1..=8).contains(&record[2]) || record[3] > max_mail
        {
            return;
        }
    }
    let Some(a) = (unsafe { profile::snapshot(b"opt/raos/app0\0", 0x10000) }) else {
        return;
    };
    let Some(b) = (unsafe { profile::snapshot(b"opt/raos/app1\0", 0x13000) }) else {
        return;
    };
    if elf::parse(a).is_none() || elf::parse(b).is_none() {
        return;
    }
    unsafe {
        TABLE = Some([
            Slot {
                id: m[4],
                generation: 0,
                rights: m[5],
                mail: m[7],
                rpc,
                limit: m[6],
                payload: a,
            },
            Slot {
                id: m[8],
                generation: 0,
                rights: m[9],
                mail: m[11],
                rpc,
                limit: m[10],
                payload: b,
            },
        ])
    };
}

// Nonzero handles are never recycled within a boot.
#[link_section = ".data"]
static mut LAST: u8 = 0;

pub fn dispatch(op: u64) -> u64 {
    // SAFETY: peer-only trap with interrupts off on one CPU.
    let Some(mut slots) = (unsafe { TABLE }) else {
        return 0x300;
    };
    // Only cancel/revoke accept a generation. Zero identifies legacy starts.
    let control = op & 0xff_ffff;
    let op = if matches!(control, 0xf00..=0xf01 | 0x1210..=0x1211) {
        if op >> 24 != u64::from(slots[(control & 1) as usize].generation) {
            return 0x300;
        }
        control
    } else {
        op
    };
    match op {
        0xe00..=0xe01 => {
            let slot = slots[(op & 1) as usize];
            0x10000 | (u64::from(slot.rights << 4 | slot.limit) << 8) | u64::from(slot.id)
        }
        0xf00..=0xf01 => {
            let slot = &mut slots[(op & 1) as usize];
            if !scheduler::stop((op & 1) as usize) && slot.rights == 0 {
                return 0x300;
            }
            slot.rights = 0;
            unsafe { TABLE = Some(slots) };
            0x302
        }
        0x1210..=0x1211 if scheduler::stop((op & 1) as usize) => 0x311,
        0x1400..=0x15ff => {
            let i = ((op >> 8) & 1) as usize;
            let slot = &mut slots[i];
            // SAFETY: this peer trap is the only writer, with IF clear.
            let Some(next) = (unsafe { LAST }).checked_add(1) else {
                return 0x300;
            };
            if !matches!(slot.rights, 1 | 3)
                || !scheduler::start(i, slot.payload, op as u8, slot.limit)
            {
                return 0x300;
            }
            slot.generation = next;
            if slot.rights == 1 {
                slot.rights = 0;
            }
            unsafe {
                LAST = next;
                TABLE = Some(slots);
            }
            0x900 | u64::from(next)
        }
        0x1220..=0x1221 if sleeping((op & 1) as usize) => 0x324,
        0x1200 => scheduler::step(),
        0x1201 if scheduler::busy() => super::ipc::poll_serial(),
        0x20000..=0x3ffff => {
            if slots.iter().any(|slot| !matches!(slot.rights, 1 | 3)) {
                return 0x300;
            }
            let result = scheduler::launch_set(
                &[
                    (slots[0].payload, op as u8, slots[0].limit),
                    (slots[1].payload, (op >> 8) as u8, slots[1].limit),
                ],
                op >= 0x30000,
            );
            if result != 0x300 {
                for slot in &mut slots {
                    slot.generation = 0;
                    if slot.rights == 1 {
                        slot.rights = 0;
                    }
                }
                unsafe { TABLE = Some(slots) };
            }
            result
        }
        0x1000..=0x11ff => {
            let slot = &mut slots[((op >> 8) & 1) as usize];
            if !matches!(slot.rights, 1 | 3) {
                return 0x300;
            }
            let result = scheduler::launch_image(Some(slot.payload), op as u8, slot.limit);
            // Commit a one-shot grant only after the scheduler accepted it,
            // before IRET. A fault or timeout cannot restore that grant.
            if result != 0x300 {
                slot.generation = 0;
                if slot.rights == 1 {
                    slot.rights = 0;
                }
                unsafe { TABLE = Some(slots) };
            }
            result
        }
        _ => 0x300,
    }
}

// Two nonzero packed records per inbox. No user pointers or heap allocation.
#[link_section = ".data"]
static mut INBOX: [[u64; 2]; 2] = [[0; 2]; 2];

// Indexed by requester. A reply is legal only after actual request delivery.
#[derive(Clone, Copy)]
struct Exchange {
    tag: u8,
    pending: bool,
    delivered: bool,
}
const IDLE: Exchange = Exchange {
    tag: 0,
    pending: false,
    delivered: false,
};
#[link_section = ".data"]
static mut REQUEST: [Exchange; 2] = [IDLE; 2];

// A parked syscall owns a short interrupt frame, not a timer frame.
const PARKED: u64 = 0x324;
const CLOSED: u64 = 0x323;
const EXPIRED: u64 = 0x326;
#[link_section = ".data"]
static mut REMAINING: [u8; 2] = [0; 2];
#[link_section = ".data"]
static mut WAIT: [u64; 2] = [0; 2];

// SAFETY: scheduler calls only from the serialized interrupt gate.
pub fn sleeping(slot: usize) -> bool {
    unsafe { WAIT[slot] == PARKED && INBOX[slot][0] == 0 }
}

// Charge only delivered ticks on the peer while the caller is parked.
// A queued response wins. Expiry withdraws an unread request or invalidates
// its reply right, retaining the high-water tag to prevent reuse.
pub fn tick(current: usize) {
    let client = 1 - current;
    // SAFETY: IRQ0 is serialized with mailbox calls and task retirement.
    unsafe {
        if REMAINING[client] == 0 || !sleeping(client) {
            return;
        }
        REMAINING[client] -= 1;
        if REMAINING[client] != 0 {
            return;
        }
        WAIT[client] = EXPIRED;
        REQUEST[client].pending = false;
        REQUEST[client].delivered = false;
        let [a, b] = INBOX[current];
        INBOX[current] = if a >> 60 == 4 {
            [b, 0]
        } else if b >> 60 == 4 {
            [a, 0]
        } else {
            [a, b]
        };
    }
}

pub fn resume(slot: usize) -> Option<u64> {
    unsafe {
        let status = WAIT[slot];
        if status == 0 {
            return None;
        }
        WAIT[slot] = 0;
        REMAINING[slot] = 0;
        Some(if status != PARKED {
            status
        } else {
            receive(slot)
        })
    }
}

// With exactly two endpoints every message involves the retiring slot.
// SAFETY: called only on the serialized release path, before frame reuse.
pub fn disconnect(slot: usize) {
    unsafe {
        INBOX = [[0; 2]; 2];
        REQUEST = [IDLE; 2];
        WAIT[slot] = 0;
        REMAINING = [0; 2];
        if WAIT[1 - slot] == PARKED {
            WAIT[1 - slot] = CLOSED;
        }
    }
}

#[no_mangle]
extern "C" fn mailbox(op: u64, top: usize) -> u64 {
    let me = match top {
        0x50000 => 0,
        0x40000 => 1,
        _ => return 0x300,
    };
    // SAFETY: single CPU, interrupt gate with IF clear, no concurrent access.
    unsafe {
        let Some(slots) = TABLE else { return 0x300 };
        let sender = slots[me];
        if sender.generation == 0 || !scheduler::running(me) {
            return 0x300;
        }
        if sender.rpc {
            return structured(op, me, slots);
        }
        if op != 0x1600 && !(0x1000000..=0x100ffff).contains(&op) {
            return 0x300;
        }
        if op == 0x1600 {
            if sender.mail & 2 == 0 {
                return 0x300;
            }
            let [first, second] = INBOX[me];
            INBOX[me] = [second, 0];
            return if first == 0 { 0x322 } else { first };
        }
        let other = 1 - me;
        let target = slots[other];
        if sender.mail & 1 == 0
            || target.mail & 2 == 0
            || !scheduler::running(other)
            || target.generation == 0
            || target.generation != (op >> 8) as u8
        {
            return 0x300;
        }
        let index = usize::from(INBOX[other][0] != 0);
        if INBOX[other][index] != 0 {
            return 0x321;
        }
        INBOX[other][index] = 0x1000000
            | (u64::from(sender.id) << 16)
            | (u64::from(sender.generation) << 8)
            | (op & 255);
        0x320
    }
}

// SAFETY: all queue operations run inside serialized interrupt gates.
fn receive(me: usize) -> u64 {
    unsafe {
        let [first, second] = INBOX[me];
        if first == 0 {
            return 0x322;
        }
        INBOX[me] = [second, 0];
        if first >> 60 == 4 {
            REQUEST[1 - me].delivered = true;
        } else {
            REQUEST[me].pending = false;
        }
        first
    }
}

fn structured(op: u64, me: usize, slots: [Slot; 2]) -> u64 {
    let other = 1 - me;
    let here = slots[me];
    let peer = slots[other];
    // Both directions are required: even the response is a checked send.
    if here.mail != 3 || peer.mail != 3 {
        return 0x300;
    }
    if op == 0x1611 {
        return receive(me);
    }
    if !scheduler::running(other) || peer.generation == 0 {
        return 0x323;
    }
    if op == 0x1612 || (0x1621..=0x1628).contains(&op) {
        let ticks = if op == 0x1612 { 0 } else { op as u8 - 0x20 };
        if ticks != 0 && !unsafe { REQUEST[me].pending } {
            return 0x300;
        }
        let message = receive(me);
        if message != 0x322 {
            return message;
        }
        if sleeping(other) {
            return 0x325; // no runnable producer would remain
        }
        // SAFETY: peer cannot retire or enqueue between the check and park.
        unsafe {
            WAIT[me] = PARKED;
            REMAINING[me] = ticks;
        }
        return PARKED;
    }
    if op == 0x1610 {
        return 0x10000 | (u64::from(peer.id) << 8) | u64::from(peer.generation);
    }
    let kind = op >> 60;
    let tag = (op >> 32) as u8;
    if !matches!(kind, 4 | 5)
        || op & 0x0fff_0000_0000_0000 != 0
        || (op >> 40) as u8 != peer.generation
        || tag == 0
    {
        return 0x300;
    }
    // SAFETY: the job trap holds exclusive access until it returns.
    unsafe {
        let index = usize::from(INBOX[other][0] != 0);
        if INBOX[other][index] != 0 {
            return 0x321;
        }
        if kind == 4 {
            if REQUEST[me].pending || tag <= REQUEST[me].tag {
                return 0x300;
            }
            REQUEST[me] = Exchange {
                tag,
                pending: true,
                delivered: false,
            };
        } else {
            let request = REQUEST[other];
            if !request.pending || !request.delivered || request.tag != tag {
                return 0x300;
            }
            REQUEST[other].delivered = false;
        }
        INBOX[other][index] = (kind << 60)
            | (u64::from(here.id) << 48)
            | (u64::from(here.generation) << 40)
            | (op & 0xff_ffff_ffff);
    }
    0x320
}
