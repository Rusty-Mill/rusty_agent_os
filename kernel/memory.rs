// BIOS E820, legacy 20-byte records. Access packed fields by value.
#[derive(Clone, Copy)]
#[repr(C, packed)]
pub struct Entry {
    base: u64,
    length: u64,
    kind: u32,
}

// Reserve the entire low MiB. Only the first 2 MiB are identity mapped.
// Select one scratch frame, not a reusable allocator.
pub fn frame(map: &[Entry]) -> Option<u64> {
    const PAGE: u64 = 4096;
    for start in (0x100000..0x200000).step_by(PAGE as usize) {
        let end = start + PAGE;
        let mut usable = false;
        let mut reserved = false;
        for entry in map {
            let limit = entry.base.checked_add(entry.length)?;
            if entry.kind == 1 {
                usable |= entry.base <= start && limit >= end;
            } else if entry.length != 0 && entry.base < end && limit > start {
                reserved = true;
            }
        }
        if usable && !reserved {
            return Some(start);
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry(base: u64, length: u64, kind: u32) -> Entry {
        Entry { base, length, kind }
    }

    #[test]
    fn excludes_boot_storage_holes_and_unmapped_memory() {
        assert_eq!(frame(&[]), None);
        let all = entry(0, u64::MAX, 1);
        let hole = entry(0x100fff, 2, 2);
        assert_eq!(frame(&[all, hole]), Some(0x102000));
        assert_eq!(frame(&[hole, all]), Some(0x102000));
        assert_eq!(frame(&[all, entry(0x100000, 0x100000, 99)]), None);
        assert_eq!(frame(&[entry(0x200000, 4096, 1)]), None);
    }

    #[test]
    fn requires_one_complete_aligned_usable_page() {
        assert_eq!(frame(&[entry(0x110001, 4096, 1)]), None);
        assert_eq!(frame(&[entry(0x110001, 8191, 1)]), Some(0x111000));
        assert_eq!(frame(&[entry(0x1ff000, 4096, 1)]), Some(0x1ff000));
        assert_eq!(frame(&[entry(0x100000, u64::MAX, 1)]), None);
    }
}
