// BIOS E820, legacy 20-byte records. Access packed fields by value.
#[derive(Clone, Copy)]
#[repr(C, packed)]
pub struct Entry {
    base: u64,
    length: u64,
    kind: u32,
}

// Reserve the low MiB and never hand out frames beyond the initial map.
const BASE: usize = 0x100000;
const PAGE: usize = 4096;
const BOOT_COUNT: usize = 256;
#[cfg(any(m1, test))]
pub const DIRECT_END: usize = 0x800000;
#[cfg(any(m1, test))]
const COUNT: usize = (DIRECT_END - BASE) / PAGE;

fn usable(map: &[Entry], index: usize) -> bool {
    let start = (BASE + index * PAGE) as u64;
    let end = start + PAGE as u64;
    let mut covered = false;
    for entry in map {
        let Some(limit) = entry.base.checked_add(entry.length) else {
            return false;
        };
        if entry.kind == 1 {
            covered |= entry.base <= start && limit >= end;
        } else if entry.length != 0 && entry.base < end && limit > start {
            return false;
        }
    }
    covered
}

pub fn frame(map: &[Entry]) -> Option<u64> {
    (0..BOOT_COUNT)
        .find(|&i| usable(map, i))
        .map(|i| (BASE + i * PAGE) as u64)
}

#[cfg(any(m1, test))]
pub struct Pool {
    // Slots below OWNERS own pages. Other values are not caller identities.
    owner: [u8; COUNT],
}

#[cfg(any(m1, test))]
const OWNERS: usize = if cfg!(directory) { 4 } else { 2 };

#[cfg(any(m1, test))]
impl Pool {
    pub const QUOTA: usize = 5; // stack and four writable data pages
    const FREE: u8 = 254;
    const RESERVED: u8 = 255;

    pub const fn empty() -> Self {
        Self {
            owner: [Self::RESERVED; COUNT],
        }
    }

    pub fn init(&mut self, map: &[Entry]) {
        for (i, owner) in self.owner.iter_mut().enumerate() {
            *owner = if usable(map, i) {
                Self::FREE
            } else {
                Self::RESERVED
            };
        }
        // Test-only ISOs: constrain the actual E820 pool, never invent frames.
        #[cfg(any(pressure, pair_pressure, directory_pressure))]
        {
            let mut remaining = if cfg!(directory_pressure) {
                11
            } else if cfg!(pair_pressure) {
                5
            } else {
                1
            };
            for owner in &mut self.owner {
                if *owner == Self::FREE {
                    if remaining == 0 {
                        *owner = Self::RESERVED;
                    } else {
                        remaining -= 1;
                    }
                }
            }
        }
    }

    pub fn used(&self, slot: usize) -> usize {
        self.owner.iter().filter(|&&v| v == slot as u8).count()
    }

    pub fn take(&mut self, slot: usize) -> Option<usize> {
        if slot >= OWNERS || self.used(slot) >= Self::QUOTA {
            return None;
        }
        // Exercise the extended mapping first, retaining low frames as fallback.
        let i = (BOOT_COUNT..COUNT)
            .chain(0..BOOT_COUNT)
            .find(|&i| self.owner[i] == Self::FREE)?;
        self.owner[i] = slot as u8;
        Some(BASE + i * PAGE)
    }

    pub fn usage(&self) -> u64 {
        self.owner
            .iter()
            .map(|v| match v {
                0 => 1,
                1 => 16,
                2 => 256,
                3 => 4096,
                _ => 0,
            })
            .sum()
    }

    pub fn release(&mut self, slot: usize) {
        for owner in &mut self.owner {
            if slot < OWNERS && *owner == slot as u8 {
                *owner = Self::FREE;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry(base: u64, length: u64, kind: u32) -> Entry {
        Entry { base, length, kind }
    }

    #[test]
    fn pool_respects_holes_quota_exhaustion_and_reuse() {
        let mut pool = Pool::empty();
        pool.init(&[entry(0x100000, 7 * 4096, 1), entry(0x101fff, 1, 2)]);
        assert_eq!(pool.take(0), Some(0x100000));
        for page in 2..=5 {
            assert_eq!(pool.take(0), Some(0x100000 + page * 4096));
        }
        assert_eq!(pool.take(0), None);
        assert_eq!(pool.take(1), Some(0x106000));
        assert_eq!(pool.take(1), None);
        assert_eq!(pool.usage(), 0x15);
        pool.release(0);
        pool.release(0);
        assert_eq!(pool.usage(), 0x10);
        assert_eq!(pool.take(1), Some(0x100000));
        pool.release(1);
        assert_eq!(pool.usage(), 0);
    }

    #[test]
    fn pool_denies_invalid_owner_and_overflowing_map() {
        let mut pool = Pool::empty();
        pool.init(&[entry(0, u64::MAX, 1), entry(1, u64::MAX, 2)]);
        assert_eq!(pool.take(0), None);
        pool.init(&[entry(0, u64::MAX, 1)]);
        assert_eq!(pool.take(2), None);
        assert_eq!(pool.take(0), Some(0x200000));
    }

    #[test]
    fn high_frames_stop_at_direct_map_and_skip_reserved_overlaps() {
        let mut pool = Pool::empty();
        pool.init(&[entry(0x7fe000, 0x4000, 1), entry(0x7fefff, 1, 2)]);
        assert_eq!(pool.take(0), Some(0x7ff000));
        assert_eq!(pool.take(1), None);
        assert_eq!(frame(&[entry(0x7ff000, 4096, 1)]), None);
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
