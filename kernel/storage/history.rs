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
