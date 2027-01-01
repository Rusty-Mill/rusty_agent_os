//! WSP2 append-only private checkpoints. The FILE provider supplies the
//! stamped principal. Neither clients nor providers supply sector addresses.
use super::{checksum, crc, Sector, STATE};

// Only device errors poison the serialized storage channel. Structural
// rejection of a revision must not disable unrelated owners in this boot.
fn transfer(lba: u8, command: u8, buf: &mut Sector) -> Option<()> {
    let result = super::transfer(lba, command, buf);
    if result.is_none() {
        unsafe { super::FAILED = true };
    }
    result
}

const EXISTS: u32 = 0x80000004;
const MAGIC: u32 = u32::from_le_bytes(*b"SNP2");

// SAFETY: fixed reply area in the authenticated provider's IPC page.
// Only a successful response authorizes the client to receive these bytes.
fn export(sector: &Sector) {
    unsafe { (0x35440 as *mut Sector).write(*sector) }
}

fn read(lba: u8) -> Option<Sector> {
    let mut sector = [0; 128];
    transfer(lba, 0x20, &mut sector)?;
    Some(sector)
}

fn publish(lba: u8, sector: &mut Sector) -> Option<()> {
    transfer(lba, 0x30, sector)?;
    (read(lba)? == *sector).then_some(())
}

#[link_section = ".history"]
#[inline(never)]
pub(super) fn request(owner: u8, slot: u8, part: u8) -> Option<u32> {
    let bank = match owner {
        83 => 0,
        96 => 1,
        97 => 2,
        _ => return None,
    };
    if !(1..=3).contains(&slot) || read(0)?[1] != u32::from_le_bytes(*b"WSP2") {
        return None;
    }
    if part == 11 {
        let mut reply = [0; 128];
        let mut n = 0;
        for pair in unsafe { STATE[0] }.audit.chunks_exact(2) {
            if pair[1] >> 8 == u32::from(owner) {
                reply[n] = pair[0];
                reply[n + 1] = pair[1] & 255;
                n += 2;
            }
        }
        export(&reply);
        return Some(n as u32 * 4);
    }
    let base = 32 + 10 * (bank * 3 + slot - 1);
    let mut header = read(base)?;
    let twin = read(base + 1)?;
    let empty = header.iter().all(|&w| w == 0) && header == twin;
    let identity = [MAGIC, owner.into(), slot.into()];
    if part == 0 {
        if !empty {
            return Some(EXISTS);
        }
        header[..3].copy_from_slice(&identity);
        // Serialized storage trap: the validated live mapping cannot move.
        let live = unsafe { STATE[0] };
        for (row, current) in header[3..75]
            .chunks_exact_mut(12)
            .zip(live.words.chunks_exact(12))
        {
            if current[4] as u8 == owner {
                row.copy_from_slice(current);
            }
        }
        header[75] = header[3..75].chunks_exact(12).map(|r| r[3]).max()?;
    } else {
        if empty {
            return Some(0x80000003);
        }
        if header != twin
            || header[..3] != identity
            || header[127] != crc(&header)
            || header[76..127].iter().any(|&w| w != 0)
        {
            return None;
        }
        super::workspace_mask(header[3..76].try_into().ok()?)?;
    }
    let mut next = 0u8;
    for row in header[3..75].chunks_exact_mut(12) {
        if row[3] == 0 {
            continue;
        }
        if row[4] as u8 != owner {
            return None;
        }
        let size = row[4] >> 16;
        if size == 65535 {
            continue;
        }
        let map = row[5];
        row[5] = 0;
        for j in 0..size.div_ceil(512) as usize {
            let index = ((map >> (4 * j)) & 15) as u8;
            if next >= 8 || (part != 0 && index != next) {
                return None;
            }
            let dst = base + 2 + next;
            let mut block = read(if part == 0 { 5 + index } else { dst })?;
            if checksum(&block) != row[6 + j] {
                return None;
            }
            if part == 0 {
                publish(dst, &mut block)?;
            } else if part == next + 2 {
                export(&block);
            }
            row[5] |= u32::from(next) << (4 * j);
            next += 1;
        }
    }
    if part != 0 {
        if part == 10 {
            return restore(&header, base, next);
        }
        if part == 1 {
            export(&header);
        }
        return Some(if part <= next + 1 { 512 } else { 0x80000001 });
    }
    header[127] = crc(&header);
    publish(base, &mut header)?;
    #[cfg(storage_cut)]
    {
        crate::serial(b"CUT AFTER DATA\n");
        crate::halt()
    }
    #[cfg(not(storage_cut))]
    {
        publish(base + 1, &mut header)?;
        Some(0)
    }
}
#[link_section = ".history"]
#[inline(never)]
pub(super) fn valid_audit(state: &super::Snapshot) -> bool {
    let mut counts = [0; 3];
    let mut prior = 1;
    for pair in state.audit.chunks_exact(2) {
        if pair == [0, 0] {
            prior = u32::MAX;
        } else if pair[0] <= prior || pair[0] > state.seq || !(1..=3).contains(&(pair[1] & 255)) {
            return false;
        } else {
            let bank = match pair[1] >> 8 {
                83 => 0,
                96 => 1,
                97 => 2,
                _ => return false,
            };
            counts[bank] += 1;
            if counts[bank] > 8 {
                return false;
            }
            prior = pair[0];
        }
    }
    true
}

#[cfg(any(
    restore_cut = "reserved",
    restore_cut = "copied",
    restore_cut = "committed"
))]
fn interrupt(marker: &[u8]) {
    crate::serial(marker);
    crate::halt()
}

// Allocate against the OLD live mask, never just the surviving peer rows.
// Only the final directory pair can make any new row or audit entry visible.
#[link_section = ".history"]
#[inline(never)]
fn restore(header: &Sector, base: u8, count: u8) -> Option<u32> {
    const FULL: u32 = 0x80000006;
    let mut state = unsafe { STATE[0] };
    let owner = header[1];
    let mut used = super::workspace_mask(&state.words)?;
    if used.count_ones() + u32::from(count) > 16 {
        return Some(FULL);
    }
    state.seq = state.seq.checked_add(1)?;
    let Some(record) = state.audit.chunks_exact_mut(2).find(|p| p[0] == 0) else {
        return Some(FULL);
    };
    record.copy_from_slice(&[state.seq, (owner << 8) | header[2]]);
    if !valid_audit(&state) {
        return Some(FULL);
    }
    let words = &mut state.words;
    let mut peers = 0;
    for row in words.chunks_exact_mut(12) {
        if row[4] & 255 == owner {
            row.fill(0);
        } else if row[3] != 0 && row[4] >> 16 != 65535 {
            peers += (row[4] >> 16).div_ceil(512);
        }
    }
    if peers + u32::from(count) >= 16 {
        return Some(FULL);
    }
    // Derive all relocated indices before rewriting any parent, including
    // parents that were allocated after their child slot became available.
    let mut indices = [0usize; 7];
    let mut free = words
        .chunks_exact(12)
        .enumerate()
        .filter(|(_, r)| r[3] == 0);
    let rows = header[3..75]
        .chunks_exact(12)
        .enumerate()
        .filter(|(_, r)| r[3] != 0);
    for (i, _) in rows.clone() {
        let Some((dest, _)) = free.next() else {
            return Some(FULL);
        };
        indices[i + 1] = dest + 1;
    }
    for (i, source) in rows {
        let Some(generation) = super::generation(true).filter(|&n| n > words[72]) else {
            // Do not continue after an uncertain high-water reservation.
            unsafe { super::FAILED = true };
            return None;
        };
        #[cfg(restore_cut = "reserved")]
        interrupt(b"CUT reserved\n");
        words[72] = generation;
        let offset = (indices[i + 1] - 1) * 12;
        let row = &mut words[offset..offset + 12];
        row.copy_from_slice(source);
        row[3] = generation;
        let parent = (row[4] >> 8) as u8;
        row[4] = (row[4] & !0xff00) | ((indices[parent as usize] as u32) << 8);
        let size = row[4] >> 16;
        if size == 65535 {
            continue;
        }
        row[5] = 0;
        for j in 0..size.div_ceil(512) as usize {
            let block = used.trailing_ones();
            let index = ((source[5] >> (4 * j)) & 15) as u8;
            let mut data = read(base + 2 + index)?;
            if block >= 16 || checksum(&data) != source[6 + j] {
                return None;
            }
            publish(5 + block as u8, &mut data)?;
            used |= 1 << block;
            row[5] |= block << (4 * j);
        }
    }
    #[cfg(restore_cut = "copied")]
    interrupt(b"CUT copied\n");
    if super::verify_files(words) != Some(true) || super::save(1, state).is_none() {
        unsafe { super::FAILED = true };
        return None;
    }
    #[cfg(restore_cut = "committed")]
    interrupt(b"CUT committed\n");
    // SAFETY: the provider trap is serialized with all other store calls.
    unsafe {
        STATE[0] = state;
        super::discard();
    }
    Some(0)
}
