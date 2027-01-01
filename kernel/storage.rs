//! One QEMU PC primary IDE master. No caller-supplied ports, LBAs or pointers.
use core::arch::asm;
const WORDS: usize = if cfg!(workspace) {
    73
} else if cfg!(files) {
    32
} else if cfg!(objects) {
    45
} else {
    4
};
const AREAS: usize = if cfg!(objects) { 1 } else { 2 };
type Sector = [u32; 128];
const DATA: u32 = u32::from_le_bytes(*b"DAT1");
const COMMIT: u32 = u32::from_le_bytes(*b"END1");
const OK: u64 = 1 << 32;
const ERROR: u64 = 0x327;

fn out(port: u16, byte: u8) {
    // SAFETY: exclusive primary channel at boot and in serialized job traps.
    unsafe { asm!("out dx, al", in("dx") port, in("al") byte) }
}
fn ready(data: bool) -> Option<()> {
    // A writethrough IDE backend can remain busy across a host flush.
    // Bound polling, not retries: never reissue an ambiguous command.
    for _ in 0..2_000_000 {
        let state: u8;
        unsafe { asm!("in al, dx", in("dx") 0x1f7u16, out("al") state) }
        if state & 0x80 != 0 {
            continue;
        }
        if state & 0x21 != 0 || state == 0 {
            return None;
        }
        if state & 0x40 != 0 && (state & 8 != 0) == data {
            return Some(());
        }
    }
    None
}

fn transfer(lba: u8, command: u8, buf: &mut Sector) -> Option<()> {
    out(0x1f6, 0xe0);
    ready(false)?;
    out(0x1f2, 1);
    out(0x1f3, lba);
    out(0x1f4, 0);
    out(0x1f5, 0);
    out(0x1f7, command);
    ready(true)?;
    // SAFETY: exactly one sector, little-endian x86, DF clear in both entry paths.
    unsafe {
        if command == 0x30 {
            asm!("rep outsw", in("dx") 0x1f0u16, inout("rsi") buf.as_ptr() => _, inout("rcx") 256usize => _);
        } else {
            asm!("rep insw", in("dx") 0x1f0u16, inout("rdi") buf.as_mut_ptr() => _, inout("rcx") 256usize => _);
        }
    }
    ready(false)?;
    if command == 0x30 {
        out(0x1f7, 0xe7);
        ready(false)?;
    }
    Some(())
}

// IEEE CRC-32 detects accidental errors; not authentication.
fn crc(block: &Sector) -> u32 {
    checksum(&block[..127])
}
fn checksum(block: &[u32]) -> u32 {
    let mut c = !0u32;
    for word in block {
        c ^= *word;
        for _ in 0..32 {
            c = (c >> 1) ^ (0xedb88320 & (0u32.wrapping_sub(c & 1)));
        }
    }
    !c
}

#[derive(Clone, Copy, PartialEq)]
struct Snapshot {
    seq: u32,
    words: [u32; WORDS],
    #[cfg(all(workspace, not(runtime)))]
    audit: [u32; 48],
}
const EMPTY: Snapshot = Snapshot {
    seq: 0,
    words: [0; WORDS],
    #[cfg(all(workspace, not(runtime)))]
    audit: [0; 48],
};
#[link_section = ".data"]
static mut STATE: [Snapshot; AREAS] = [EMPTY; AREAS];
#[link_section = ".data"]
static mut FAILED: bool = false;

fn pair(area: u8, index: u8) -> u8 {
    1 + (area - 1) * 4 + index * 2
}

#[cfg(not(objects))]
fn valid_words(area: u8, words: [u32; WORDS]) -> bool {
    if area == 2 {
        return words.into_iter().all(|v| v == 0 || v >> 16 == 1);
    }
    let mut started = false;
    for word in words {
        if word == 0 && !started {
            continue;
        }
        if word >> 24 == 0 || (word >> 16) as u8 == 0 {
            return false;
        }
        started = true;
    }
    true
}

// A transport error is not evidence of corruption. Abort instead of rolling
// back to an older state when either copy could not be read.
#[cfg_attr(all(workspace, not(runtime)), link_section = ".history", inline(never))]
fn load(area: u8, index: u8, extended: bool) -> Option<Snapshot> {
    let mut result = EMPTY;
    for part in 0..2 {
        let mut b = [0; 128];
        transfer(pair(area, index) + part, 0x20, &mut b)?;
        let value = Snapshot {
            seq: b[2],
            words: b[3..3 + WORDS].try_into().unwrap(),
            #[cfg(all(workspace, not(runtime)))]
            audit: b[76..124].try_into().unwrap(),
        };
        if b[0] != (if part == 0 { DATA } else { COMMIT })
            || b[1] != u32::from(area)
            || value.seq == 0
            || (value.seq - 1) & 1 != u32::from(index)
            || b[if extended { 124 } else { 3 + WORDS }..127]
                .iter()
                .any(|&v| v != 0)
            || b[127] != crc(&b)
            || (part == 1 && value != result)
        {
            return Some(EMPTY);
        }
        #[cfg(all(workspace, not(runtime)))]
        if !history::valid_audit(&value) {
            return Some(EMPTY);
        }
        result = value;
    }
    #[cfg(files)]
    if !verify_files(&result.words)? {
        return Some(EMPTY);
    }
    Some(if valid_words(area, result.words) {
        result
    } else {
        EMPTY
    })
}

fn recover() -> Option<[Snapshot; AREAS]> {
    let mut b = [0; 128];
    transfer(0, 0xec, &mut b)?;
    let extended = cfg!(all(workspace, not(runtime))) && b[30] == 128;
    if b[30]
        != if extended {
            128
        } else if cfg!(runtime) {
            224
        } else if cfg!(files) {
            32
        } else {
            16
        }
    {
        return None;
    }
    transfer(0, 0x20, &mut b)?;
    if b[0] != u32::from_le_bytes(*b"RAOS")
        || b[1]
            != u32::from_le_bytes(if cfg!(agents) {
                *b"AGT1"
            } else if cfg!(runtime) {
                *b"RUN1"
            } else if extended {
                *b"WSP2"
            } else if cfg!(workspace) {
                *b"WSP1"
            } else if cfg!(files) {
                *b"FIL1"
            } else if cfg!(objects) {
                *b"OBJ1"
            } else {
                *b"VOL1"
            })
        || b[2..].iter().any(|&v| v != 0)
    {
        return None;
    }
    let mut states = [EMPTY; AREAS];
    for area in 1..=AREAS as u8 {
        let a = load(area, 0, extended)?;
        let b = load(area, 1, extended)?;
        let state = if a.seq > b.seq { a } else { b };
        if state.seq == 0 {
            return None;
        }
        // An older queue could still say "queued" for work already executed.
        // Outside the pristine installation, never mount a degraded pair.
        #[cfg(agents)]
        if a.seq.abs_diff(b.seq) != 1 {
            return None;
        }
        // Two intact WSP1 checkpoints must be successive publications.
        // A single survivor is still usable after an interrupted replacement.
        #[cfg(workspace)]
        if a.seq != 0 && b.seq != 0 && a.seq.abs_diff(b.seq) != 1 {
            return None;
        }
        #[cfg(all(workspace, not(runtime)))]
        if extended && a.seq != 0 && b.seq != 0 {
            let prior = if a.seq > b.seq { &b } else { &a };
            for (old, new) in prior.audit.chunks_exact(2).zip(state.audit.chunks_exact(2)) {
                if old != new && (old[0] != 0 || new[0] != state.seq) {
                    return None;
                }
            }
        }
        states[area as usize - 1] = state;
        // A damaged newer copy could have revoked access. Keep only owner
        // access on degraded mounts. A subsequent commit persists that policy.
        #[cfg(all(objects, not(workspace)))]
        if a.seq == 0 || b.seq == 0 {
            #[cfg(files)]
            for record in states[0].words.chunks_exact_mut(8) {
                record[5] &= !0xff00;
            }
            #[cfg(not(files))]
            for record in states[0].words[1..].chunks_exact_mut(11) {
                record[0] &= 0x00ff_ffff;
            }
        }
    }
    #[cfg(workspace)]
    if generation(false)? < states[0].words[72] {
        return None;
    }
    Some(states)
}

pub fn mount() -> bool {
    let Some(states) = recover() else {
        return false;
    };
    // SAFETY: boot CPU before starting the peer.
    unsafe {
        STATE = states;
    }
    true
}

pub fn mounted() -> bool {
    unsafe { STATE[0].seq != 0 }
}

#[cfg_attr(all(workspace, not(runtime)), link_section = ".history", inline(never))]
fn save(area: u8, state: Snapshot) -> Option<()> {
    let index = ((state.seq - 1) & 1) as u8;
    for part in 0..2 {
        let mut b = [0; 128];
        b[0] = if part == 0 { DATA } else { COMMIT };
        b[1] = area.into();
        b[2] = state.seq;
        b[3..3 + WORDS].copy_from_slice(&state.words);
        #[cfg(all(workspace, not(runtime)))]
        b[76..124].copy_from_slice(&state.audit);
        b[127] = crc(&b);
        transfer(pair(area, index) + part, 0x30, &mut b)?;
        #[cfg(all(storage_cut, any(not(files), workspace)))]
        if part == 0 {
            super::serial(b"CUT AFTER DATA\n");
            super::halt()
        }
    }
    #[cfg(all(workspace, not(runtime)))]
    let extended = state.audit[0] != 0;
    #[cfg(not(all(workspace, not(runtime))))]
    let extended = false;
    (load(area, index, extended)? == state).then_some(())
}

#[cfg(not(objects))]
pub fn call(area: u8, op: u64) -> u64 {
    if !mounted() {
        return 0x300;
    }
    // SAFETY: caller selected by RSP0. IF is clear until the entire operation
    // finishes. Halt further access after uncertain I/O until a fresh mount.
    unsafe {
        if FAILED {
            return ERROR;
        }
        let mut s = STATE[area as usize - 1];
        let word = op as u32;
        let i = ((op >> 32) & 3) as usize;
        if op == (12 << 60) | ((i as u64) << 32) {
            return OK | u64::from(s.words[i]);
        }
        match area {
            1 if op >> 32 == 14 << 28 && word >> 16 != 0 => {
                s.words.rotate_left(1);
                s.words[3] = word;
            }
            2 if op >> 32 == (13 << 28) | i as u64 && (word == 0 || word >> 16 == 1) => {
                s.words[i] = word;
            }
            _ => return 0x300,
        }
        if !valid_words(area, s.words) {
            return 0x300;
        }
        let Some(next) = s.seq.checked_add(1) else {
            return ERROR;
        };
        s.seq = next;
        if save(area, s).is_none() {
            FAILED = true;
            return ERROR;
        }
        STATE[area as usize - 1] = s;
        OK
    }
}

// OBJS owns a single opaque checkpoint. Every replacement must supply all
// words in order. Retiring the provider invalidates unfinished transfers.
#[cfg(objects)]
#[link_section = ".data"]
static mut STAGE: [u32; WORDS] = [0; WORDS];
#[cfg(objects)]
#[link_section = ".data"]
static mut POSITION: usize = 0;
#[cfg(objects)]
pub fn discard() {
    unsafe {
        POSITION = 0;
    }
}
#[cfg(all(objects, not(files)))]
fn valid_words(_: u8, words: [u32; WORDS]) -> bool {
    if words[0] > 0xffffff {
        return false;
    }
    let records = words[1..].chunks_exact(11);
    for (i, r) in records.clone().enumerate() {
        if r[0] == 0 {
            if r.iter().any(|&word| word != 0) {
                return false;
            }
            continue;
        }
        let id = (r[0] >> 16) as u8;
        if id == 0
            || !(r[0] as u16)
                .to_le_bytes()
                .iter()
                .all(u8::is_ascii_uppercase)
            || records.clone().take(i).any(|p| p[0] as u16 == r[0] as u16)
            || records.clone().filter(|p| (p[0] >> 16) as u8 == id).count() > 2
            || r[1] >> 8 == 0
            || r[1] >> 8 > words[0]
            || r[6] >> 8 >= r[1] >> 8
        {
            return false;
        }
        for offset in [1, 6] {
            let n = r[offset] as u8 as usize;
            if n > 16 || (r[offset] >> 8 == 0 && n != 0) {
                return false;
            }
            for j in n..16 {
                if (r[offset + 1 + j / 4] >> ((j % 4) * 8)) as u8 != 0 {
                    return false;
                }
            }
        }
    }
    true
}
#[cfg(objects)]
pub fn object_call(op: u64) -> u64 {
    if !mounted() {
        return 0x300;
    }
    // SAFETY: serialized OBJS gate only, with IF clear on the boot CPU.
    unsafe {
        if FAILED {
            return ERROR;
        }
        #[cfg(files)]
        if op >> 60 == 15 {
            return file_io(op);
        }
        let i = ((op >> 32) & 255) as usize;
        if op == (12 << 60) | ((i as u64) << 32) && i < WORDS {
            return OK | u64::from(STATE[0].words[i]);
        }
        if op >> 32 == (13 << 28) | i as u64 && i < WORDS && (i == 0 || i == POSITION) {
            STAGE[i] = op as u32;
            POSITION = i + 1;
            return OK;
        }
        if op != 14 << 60 || POSITION != WORDS {
            return 0x300;
        }
        POSITION = 0;
        let Some(seq) = STATE[0].seq.checked_add(1) else {
            return ERROR;
        };
        let next = Snapshot {
            seq,
            words: STAGE,
            #[cfg(all(workspace, not(runtime)))]
            audit: STATE[0].audit,
        };
        if !valid_words(1, next.words) {
            return 0x300;
        }
        #[cfg(files)]
        if verify_files(&next.words) != Some(true) {
            FAILED = true;
            return ERROR;
        }
        if save(1, next).is_none() {
            FAILED = true;
            return ERROR;
        }
        STATE[0] = next;
        OK
    }
}

#[cfg(all(files, not(workspace)))]
fn valid_words(_: u8, words: [u32; WORDS]) -> bool {
    let rows = words.chunks_exact(8);
    for (i, r) in rows.clone().enumerate() {
        let owner = r[5] as u8;
        if owner == 0 {
            if r.iter().any(|&n| n != 0) {
                return false;
            }
            continue;
        }
        let mut ended = false;
        for byte in r[..5].iter().flat_map(|w| w.to_le_bytes()) {
            if byte == 0 {
                ended = true;
            } else if ended || !(byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'-' | b'_'))
            {
                return false;
            }
        }
        if !(r[0] as u8).is_ascii_alphanumeric()
            || (r[5] >> 16) & 32767 > 1024
            || rows.clone().take(i).any(|old| old[..5] == r[..5])
            || rows.clone().filter(|row| row[5] as u8 == owner).count() > 2
        {
            return false;
        }
    }
    true
}

#[cfg(all(files, not(workspace)))]
fn verify_files(words: &[u32; WORDS]) -> Option<bool> {
    let mut buf = [0; 128];
    for (slot, row) in words.chunks_exact(8).enumerate() {
        if row[5] == 0 {
            continue;
        }
        for half in 0..2 {
            let lba = 5 + 4 * slot + 2 * (row[5] >> 31) as usize + half;
            transfer(lba as u8, 0x20, &mut buf)?;
            if checksum(&buf) != row[6 + half] {
                return Some(false);
            }
        }
    }
    Some(true)
}

// Only FILE can access a sector. The kernel selects the active bank for
// reads and the opposite bank for writes. No raw port, LBA or address ABI.
#[cfg(all(files, not(workspace)))]
fn file_io(op: u64) -> u64 {
    if op & !15 != 15 << 60 {
        return 0x300;
    }
    let slot = (op as usize >> 1) & 3;
    let half = op as usize & 1;
    let write = op & 8 != 0;
    // SAFETY: fixed 1024-byte window of the running provider, no references
    // into guest storage retained beyond the synchronous transfer.
    unsafe {
        let bank = (STATE[0].words[slot * 8 + 5] >> 31) as usize ^ write as usize;
        let lba = (5 + 4 * slot + 2 * bank + half) as u8;
        let buffer = &mut *((0x35440 + half * 512) as *mut Sector);
        if transfer(lba, if write { 0x30 } else { 0x20 }, buffer).is_none() {
            FAILED = true;
            return ERROR;
        }
        #[cfg(storage_cut)]
        if write && half == 0 {
            super::serial(b"CUT AFTER BLOCK\n");
            super::halt()
        }
        OK | u64::from(checksum(buffer))
    }
}

// Workspace: six entries followed by an allocation-generation high water mark.
// Packed logical-to-physical mappings index a 16-sector pool, never an LBA.
#[cfg(workspace)]
fn valid_words(_: u8, words: [u32; WORDS]) -> bool {
    workspace_mask(&words).is_some()
}
#[cfg(workspace)]
fn workspace_mask(w: &[u32; WORDS]) -> Option<u32> {
    let mut mask = 0;
    let entries = w.chunks_exact(12);
    for (i, r) in entries.clone().enumerate() {
        if r[3] == 0 {
            if r.iter().any(|&v| v != 0) {
                return None;
            }
            continue;
        }
        if r[3] > w[72] || r[4] as u8 == 0 || !(r[0] as u8).is_ascii_alphanumeric() {
            return None;
        }
        let mut end = false;
        for c in r[..3].iter().flat_map(|v| v.to_le_bytes()) {
            if c == 0 {
                end = true;
            } else if end || !(c.is_ascii_alphanumeric() || matches!(c, b'.' | b'-' | b'_')) {
                return None;
            }
        }
        if entries
            .clone()
            .take(i)
            .any(|p| p[3] == r[3] || (p[4] as u16 == r[4] as u16 && p[..3] == r[..3]))
        {
            return None;
        }
        let mut parent = (r[4] >> 8) as u8;
        for _ in 0..2 {
            if parent == 0 {
                break;
            }
            let p = entries.clone().nth(parent as usize - 1)?;
            if p[4] >> 16 != 65535 || p[4] as u8 != r[4] as u8 {
                return None;
            }
            parent = (p[4] >> 8) as u8;
        }
        if parent != 0 {
            return None;
        }
        let len = r[4] >> 16;
        let owned: u32 = entries
            .clone()
            .filter(|p| p[4] as u8 == r[4] as u8 && p[4] >> 16 != 65535)
            .map(|p| (p[4] >> 16).div_ceil(512))
            .sum();
        if owned > 8 {
            return None;
        }
        let count = if len == 65535 { 0 } else { len.div_ceil(512) };
        if count > 6 || r[5] >> (4 * count) != 0 || r[6 + count as usize..].iter().any(|&v| v != 0)
        {
            return None;
        }
        for j in 0..count {
            let bit = 1 << ((r[5] >> (4 * j)) & 15);
            if mask & bit != 0 {
                return None;
            }
            mask |= bit;
        }
    }
    (mask != 65535).then_some(mask)
}
#[cfg(workspace)]
fn verify_files(w: &[u32; WORDS]) -> Option<bool> {
    if workspace_mask(w).is_none() {
        return Some(false);
    }
    let mut buf = [0; 128];
    for r in w.chunks_exact(12) {
        let len = r[4] >> 16;
        if len == 65535 {
            continue;
        }
        for j in 0..len.div_ceil(512) as usize {
            transfer(5 + ((r[5] >> (4 * j)) & 15) as u8, 0x20, &mut buf)?;
            if checksum(&buf) != r[6 + j] {
                return Some(false);
            }
        }
    }
    Some(true)
}
#[cfg(workspace)]
fn file_io(op: u64) -> u64 {
    #[cfg(not(runtime))]
    if op >> 24 == (15 << 36) | (1 << 8) {
        // A bad slot is local to history, not a failed live volume.
        return history::request((op >> 16) as u8, (op >> 8) as u8, op as u8)
            .map_or(ERROR, |n| OK | u64::from(n));
    }
    if op == (15 << 60) | 32 {
        if let Some(n) = generation(true) {
            return OK | u64::from(n);
        }
        unsafe {
            FAILED = true;
        }
        return ERROR;
    }
    if op & !31 != 15 << 60 {
        return 0x300;
    }
    let block = op as u8 & 15;
    let write = op & 16 != 0;
    // SAFETY: fixed FILE scratch at offset 512 in the authenticated provider's
    // payload. Refuse writes into the committed allocation and reads of free space.
    unsafe {
        let words = STATE[0].words;
        let Some(mask) = workspace_mask(&words) else {
            return ERROR;
        };
        if (mask & (1 << block) != 0) == write {
            return 0x300;
        }
        let buf = &mut *(0x35640 as *mut Sector);
        if transfer(5 + block, if write { 0x30 } else { 0x20 }, buf).is_none() {
            FAILED = true;
            return ERROR;
        }
        #[cfg(storage_cut)]
        if write {
            super::serial(b"CUT AFTER BLOCK\n");
            super::halt()
        }
        OK | u64::from(checksum(buf))
    }
}

#[cfg(all(workspace, not(runtime)))]
mod history;

// Separately flushed high water mark: a rolled-back directory cannot issue
// the same handle for a different file. A torn counter fails closed.
#[cfg(workspace)]
fn generation(reserve: bool) -> Option<u32> {
    let mut sector = [0; 128];
    transfer(21, 0x20, &mut sector)?;
    if sector[0] != u32::from_le_bytes(*b"GEN1") || crc(&sector) != sector[127] {
        return None;
    }
    if reserve {
        sector[1] = sector[1].checked_add(1)?;
        sector[127] = crc(&sector);
        transfer(21, 0x30, &mut sector)?;
        let mut check = [0; 128];
        transfer(21, 0x20, &mut check)?;
        if check != sector {
            return None;
        }
    }
    Some(sector[1])
}

// Only the Launch path may populate the reserved boot snapshots. No guest
// syscall accepts a catalog sector or an executable address.
#[cfg(runtime)]
pub unsafe fn installed() -> Option<([u8; 36], [&'static [u8]; 4])> {
    let mut header = None;
    for lba in [22, 23] {
        let mut b = [0; 128];
        transfer(lba, 0x20, &mut b)?;
        if crc(&b) != b[127] {
            continue;
        }
        if header.is_some_and(|old| old != b) {
            return None;
        }
        header = Some(b);
    }
    let b = header?;
    let m: [u8; 36] = core::array::from_fn(|i| b[i / 4].to_le_bytes()[i % 4]);
    #[cfg(agents)]
    if &m[..12] != b"AGT1\x29\x08\x00\x04FILE"
        || m[12] != 83
        || m[13] != 8
        || !matches!(m[14], 1 | 5 | 9 | 13)
        || m[15..20] != [0; 5]
        || &m[20..] != b"\x60\x08\x00\x00SUM1\x61\x08\x00\x00PRIM"
        || b[17..127].iter().any(|&x| x != 0)
    {
        return None;
    }
    #[cfg(not(agents))]
    if &m[..4] != b"RUN1"
        || m[4..12] != [41, 8, 0, 4, 70, 73, 76, 69]
        || m[14] > 1
        || [83, 96, 97].iter().enumerate().any(|(i, &id)| {
            let row = &m[12 + i * 8..20 + i * 8];
            row[0] != id || (i != 0 && row[2] != 0) || row[3..] != [0; 5]
        })
        || b[18] > 1
        || (b[18] == 1 && (b[17] == 0 || m[14] != 0 || b[11] != 0 || b[12] != 0))
        || b[19..127].iter().any(|&w| w != 0)
    {
        return None;
    }
    let mut images: [&'static [u8]; 4] = [&[]; 4];
    for i in 0..4 {
        // Only a canonical removal record may leave a slot empty.
        if i == 1 && b[18] == 1 {
            continue;
        }
        let n = b[9 + i * 2] as usize;
        if !(176..=12288).contains(&n) {
            return None;
        }
        let base = (0x10000 + i * 0x3000) as *mut u32;
        let mut valid = false;
        for bank in [32, 128] {
            for j in 0..24 {
                let sector = unsafe { &mut *base.add(j * 128).cast::<Sector>() };
                transfer((bank + i * 24 + j) as u8, 0x20, sector)?;
            }
            if checksum(unsafe { core::slice::from_raw_parts(base, 3072) }) == b[10 + i * 2] {
                valid = true;
                break;
            }
        }
        if !valid {
            return None;
        }
        images[i] = unsafe { core::slice::from_raw_parts(base.cast(), n) };
    }
    // Published only after the complete table passes the directory gate.
    unsafe {
        JOURNAL_VERSION = b[17].max(1);
    }
    Some((m, images))
}

#[cfg(runtime)]
#[link_section = ".data"]
static mut JOURNAL_VERSION: u32 = 1;
#[cfg(runtime)]
pub fn journal_version() -> u32 {
    // SAFETY: immutable after early, single-CPU boot.
    unsafe { JOURNAL_VERSION }
}
