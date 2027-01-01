//! Fixed runnable slots. Only trap handlers on the boot CPU touch them.
use super::{memory, space};

static mut POOL: memory::Pool = memory::Pool::empty();

pub fn init(map: &[memory::Entry]) {
    space::init();
    // SAFETY: boot CPU only, before launch, after the scratch probe ends.
    unsafe { (*(&raw mut POOL)).init(map) }
}

pub fn usage() -> u64 {
    // SAFETY: kernel trap gates keep IF clear on the only CPU.
    unsafe { (*(&raw const POOL)).usage() }
}

fn release(slot: usize) {
    #[cfg(registry)]
    super::registry::disconnect(slot);
    space::retire(slot);
    // SAFETY: the slot is no longer active; no other CPU can allocate.
    unsafe { (*(&raw mut POOL)).release(slot) }
}

const COUNT: usize = space::JOB.len();
#[cfg(directory)]
pub(super) const TOP: [usize; 4] = [0x50000, 0x40000, 0x88000, 0x90000];
#[cfg(directory)]
const PAGE: [usize; 4] = [0x22000, 0x23000, 0x24000, 0x25000];
#[cfg(not(directory))]
const TOP: [usize; 2] = [0x50000, 0x40000];
#[cfg(not(directory))]
const PAGE: [usize; 2] = [0x22000, 0x23000];
const LIMIT: u8 = 8;

#[derive(Clone, Copy)]
enum State {
    Empty,
    Ready,
    Done(u8),
    Fault,
    Timeout,
}

#[derive(Clone, Copy)]
struct Job {
    limit: u8,
    ticks: u8,
    state: State,
}

const NEW: Job = Job {
    limit: LIMIT,
    ticks: 0,
    state: State::Empty,
};
// The flat loader does not initialize BSS. Reset all slots on batch start.
#[link_section = ".data"]
static mut JOBS: [Job; COUNT] = [NEW; COUNT];

// Low two bytes carry the two results. Above them each slot has a
// two-bit status: 0 absent, 1 done, 2 fault, 3 timeout. Even a valid
// completed batch can equal a stack address (two zero exits: 0x50000).
fn encode(state: State, slot: usize) -> u64 {
    let (tag, value) = match state {
        State::Empty => (0, 0),
        State::Ready => panic!(),
        State::Done(byte) => (1, byte),
        State::Fault => (2, 0),
        State::Timeout => (3, 0),
    };
    (tag << (16 + 2 * slot)) | (u64::from(value) << (8 * slot))
}

// Peer-only creation. A count is not a transferable task handle. The two
// image addresses are selected here, never supplied by the caller.
#[link_section = ".data"]
static mut PENDING: usize = 0;

pub fn cancel() {
    // SAFETY: only the peer can reach this path, with IF clear and no jobs running.
    unsafe {
        for slot in 0..PENDING {
            release(slot);
        }
        PENDING = 0;
        JOBS = [NEW; COUNT];
    }
}

#[cfg(all(loader, not(registry)))]
#[link_section = ".data"]
static mut APP: Option<&'static [u8]> = None;

#[cfg(all(loader, not(registry)))]
pub fn authorize(payload: Option<&'static [u8]>) {
    // SAFETY: only called from the explicit boot profile before task entry.
    unsafe { APP = payload }
}

#[cfg(all(loader, not(registry)))]
pub fn launch(seed: u8) -> u64 {
    // SAFETY: immutable after boot.
    launch_image(unsafe { APP }, seed, LIMIT)
}

#[cfg(all(loader, not(directory)))]
pub fn launch_image(payload: Option<&'static [u8]>, seed: u8, limit: u8) -> u64 {
    let Some(bytes) = payload else { return 0x300 };
    launch_set(&[(bytes, seed, limit)], false)
}

#[cfg(loader)]
pub fn launch_set(images: &[(&[u8], u8, u8)], background: bool) -> u64 {
    // SAFETY: a peer trap is serialized with all job execution on this CPU.
    // Prepare inactive roots only. No guest sees a partially admitted batch.
    unsafe {
        if PENDING != 0 || busy() || !(1..=COUNT).contains(&images.len()) {
            return 0x300;
        }
        JOBS = [NEW; COUNT];
        for (slot, &(bytes, seed, limit)) in images.iter().enumerate() {
            if prepare_image(slot, bytes, seed, limit).is_none() {
                for reserved in 0..=slot {
                    release(reserved);
                }
                JOBS = [NEW; COUNT];
                return 0x300;
            }
        }
    }
    if background {
        // SAFETY: all images are prepared and the peer still owns this trap.
        unsafe { NEXT = Some(0) };
        return 0x310;
    }
    space::activate(space::JOB[0]);
    TOP[0] as u64
}

#[cfg(loader)]
#[link_section = ".data"]
static mut NEXT: Option<usize> = None;

#[cfg(loader)]
pub fn busy() -> bool {
    // SAFETY: serialized peer or scheduler access with interrupts disabled.
    unsafe { matches!(NEXT, Some(_)) }
}

#[cfg(registry)]
pub fn start(slot: usize, bytes: &[u8], seed: impl Into<u16>, limit: u8) -> bool {
    // SAFETY: serialized peer trap. Preserve the sibling's parked frame,
    // current tick count and place in the rotation even on partial failure.
    unsafe {
        if matches!(JOBS[slot].state, State::Ready) {
            return false;
        }
        if prepare_image(slot, bytes, seed, limit).is_none() {
            release(slot);
            return false;
        }
        if !busy() {
            NEXT = Some(slot);
        }
    }
    true
}

#[cfg(registry)]
pub fn running(slot: usize) -> bool {
    // SAFETY: same serialized interrupt gate as step and stop.
    unsafe { matches!(JOBS[slot].state, State::Ready) }
}

#[cfg(registry)]
pub fn stop(slot: usize) -> bool {
    // SAFETY: peer-only trap. A stopped frame is parked, not executing.
    // Remove it from rotation before releasing any of its mappings.
    unsafe {
        if !matches!(JOBS[slot].state, State::Ready) {
            return false;
        }
        JOBS[slot] = NEW;
        release(slot);
        // Re-evaluate waiters: retirement can wake a caller or withdraw work.
        NEXT = (1..=COUNT)
            .map(|n| (slot + n) % COUNT)
            .find(|&i| running(i) && !super::registry::sleeping(i));
        true
    }
}

#[cfg(registry)]
pub fn step() -> u64 {
    // SAFETY: only the trusted peer can resume an admitted context.
    let Some(slot) = (unsafe { NEXT }) else {
        return 0x300;
    };
    space::activate(space::JOB[slot]);
    if let Some(result) = super::registry::resume(slot) {
        // SAFETY: the parked INT 81h frame has a reserved word at RSP0-96.
        // Only a kernel-selected, previously parked slot can take this path.
        unsafe { ((TOP[slot] - 96) as *mut u64).write_volatile(result) };
        return TOP[slot] as u64 | 1;
    }
    TOP[slot] as u64
}

#[cfg(loader)]
fn prepare_image(slot: usize, bytes: &[u8], seed: impl Into<u16>, limit: u8) -> Option<()> {
    if !(1..=LIMIT).contains(&limit) {
        return None;
    }
    let image = super::elf::parse(bytes)?;
    // SAFETY: launch_set owns both slots until the first context switch.
    unsafe {
        let code = (*(&raw mut POOL)).take(slot)?;
        let data = (*(&raw mut POOL)).take(slot)?;
        if !create(slot, code, seed.into()) {
            return None;
        }
        JOBS[slot].limit = limit;
        space::load(slot, image, code, data);
    }
    Some(())
}

#[cfg(not(all(workspace, not(runtime))))]
pub fn request(op: u64) -> u64 {
    // SAFETY: peer trap handlers cannot reenter. While jobs run the peer is parked.
    unsafe {
        match op {
            0x600..=0x6ff if PENDING == 0 => {
                if !create(0, 0xe000, op as u8) {
                    return 0x300;
                }
                if !create(1, 0xf000, op as u8) {
                    release(0);
                    JOBS = [NEW; COUNT];
                    return 0x300;
                }
            }
            0x800..=0x9ff if PENDING < 2 => {
                let image = if op < 0x900 { 0xe000 } else { 0xf000 };
                if PENDING == 0 {
                    JOBS = [NEW; COUNT];
                }
                if !create(PENDING, image, op as u8) {
                    return 0x300;
                }
                PENDING += 1;
                return 0x400 + PENDING as u64;
            }
            0xa00 if PENDING != 0 => PENDING = 0,
            _ => return 0x300,
        }
    }
    space::activate(space::JOB[0]);
    TOP[0] as u64
}

fn create(i: usize, image: usize, seed: impl Into<u16>) -> bool {
    // SAFETY: only reached from peer dispatch with IF clear.
    let Some(frame) = (unsafe { (*(&raw mut POOL)).take(i) }) else {
        return false;
    };
    space::prepare(space::JOB[i], PAGE[i], image, frame);
    // SAFETY: IF is clear and this slot is idle. Match restore_job: 15 GPRs
    // followed by the IRET frame. No state survives slot reuse.
    unsafe {
        JOBS[i] = Job {
            limit: LIMIT,
            state: State::Ready,
            ticks: 0,
        };
        let frame = (TOP[i] - 160) as *mut u64;
        for slot in 0..15 {
            frame.add(slot).write_volatile(0);
        }
        frame.add(8).write_volatile(u64::from(seed.into())); // RDI
        frame.add(9).write_volatile(PAGE[i] as u64); // RSI
        frame.add(15).write_volatile(0xd000);
        frame.add(16).write_volatile(0x23);
        frame.add(17).write_volatile(0x202);
        frame.add(18).write_volatile((PAGE[i] + 0xff8) as u64);
        frame.add(19).write_volatile(0x1b);
    }
    true
}

#[no_mangle]
extern "C" fn allocate_page(top: usize) -> u64 {
    // The external-image fixture grants only code, private data and stack.
    if cfg!(loader) {
        return 0x300;
    }
    let slot = match top {
        0x50000 => 0,
        0x40000 => 1,
        _ => return 0x300,
    };
    // SAFETY: interrupt gate on the single CPU. The stack counts first;
    // user pages then grow monotonically until the entire slot retires.
    let pool = unsafe { &mut *(&raw mut POOL) };
    let used = pool.used(slot);
    if !(1..memory::Pool::QUOTA).contains(&used) {
        return 0x300;
    }
    match pool.take(slot) {
        Some(frame) => space::scratch(slot, used - 1, frame),
        None => 0x300,
    }
}

// 0: IRQ0, 1: fault or denied trap, 2: parked receive, 0x7xx: exit,
// AGT1 only: 0x8xx exits with data rather than a status code.
#[no_mangle]
extern "C" fn rotate(top: usize, event: u64) -> u64 {
    let current = TOP.iter().position(|&value| value == top).unwrap();
    // SAFETY: interrupt gates exclude reentry. Only the kernel decides the
    // caller, quota and next frame. The user tick mirror is never read here.
    unsafe {
        let mut jobs = JOBS;
        if event == 0 {
            #[cfg(registry)]
            super::registry::tick(current);
            jobs[current].ticks += 1;
            if jobs[current].ticks >= jobs[current].limit {
                jobs[current].state = State::Timeout;
            } else {
                (PAGE[current] as *mut u64).write_volatile(jobs[current].ticks.into());
            }
        } else if event == 2 {
            // Blocking receive: leave the job live without charging a tick.
        } else if event == 1 {
            jobs[current].state = State::Fault;
        } else {
            jobs[current].state = State::Done(event as u8);
        }
        JOBS = jobs;
        if !matches!(jobs[current].state, State::Ready) {
            space::activate(space::PEER);
            release(current);
        }
        #[cfg(registry)]
        if busy() {
            space::activate(space::PEER);
            NEXT = (1..=COUNT).map(|n| (current + n) % COUNT).find(|&slot| {
                if !matches!(jobs[slot].state, State::Ready) {
                    return false;
                }
                if super::registry::sleeping(slot) {
                    return false;
                }
                true
            });
            // Tagged peer notification, never a kernel stack selector.
            let report = match jobs[current].state {
                State::Ready => u64::from(jobs[current].ticks),
                state => encode(state, 0),
            };
            let data = cfg!(agents) && event >= 0x800;
            return (if cfg!(directory) { 0x400000 } else { 0x100000 })
                | ((current as u64) << 19)
                | (u64::from(data) << 18)
                | report;
        }
        for next in [1 - current, current] {
            if matches!(jobs[next].state, State::Ready) {
                space::activate(space::JOB[next]);
                // Only rotate's stack selectors set bit 63; peer replies stay intact.
                return (1 << 63) | TOP[next] as u64;
            }
        }
        encode(jobs[0].state, 0) | encode(jobs[1].state, 1)
    }
}
