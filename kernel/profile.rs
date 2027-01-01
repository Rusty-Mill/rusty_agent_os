//! Read one bounded boot argument from the QEMU PC fw_cfg directory.
use core::arch::asm;

fn select(key: u16) {
    // SAFETY: the boot CPU exclusively owns the fw_cfg selector at CPL0.
    unsafe { asm!("out dx, ax", in("dx") 0x510u16, in("ax") key) }
}

fn read<const N: usize>() -> [u8; N] {
    core::array::from_fn(|_| {
        let byte: u8;
        // SAFETY: each read advances the selected item's byte cursor.
        unsafe { asm!("in al, dx", in("dx") 0x511u16, out("al") byte) }
        byte
    })
}

fn lookup(target: &[u8]) -> Result<Option<(u16, u32)>, ()> {
    select(0);
    if read::<4>() != *b"QEMU" {
        return Err(());
    }
    select(0x19);
    let count = u32::from_be_bytes(read());
    if !(1..=256).contains(&count) {
        return Err(());
    }
    let mut file = None;
    for _ in 0..count {
        let size = u32::from_be_bytes(read());
        let key = u16::from_be_bytes(read());
        let _reserved = read::<2>();
        let name = read::<56>();
        if !(0x20..0x4000).contains(&key) || name[0] == 0 || !name.contains(&0) {
            return Err(());
        }
        if name.starts_with(target) {
            if file.is_some() {
                return Err(());
            }
            file = Some((key, size));
        }
    }
    Ok(file)
}

// Zero for absent, tagged six-byte payload for the only supported length.
pub fn argument() -> u64 {
    match lookup(b"opt/raos/profile\0") {
        Ok(None) => 0,
        Ok(Some((key, 6))) => {
            select(key);
            let [a, b, c, d, e, f] = read();
            u64::from_le_bytes([a, b, c, d, e, f, 1, 0])
        }
        _ => u64::MAX,
    }
}

#[cfg(all(loader, not(registry)))]
/// # Safety
/// Only once, during boot, before publishing any application mappings.
pub unsafe fn app() -> Option<&'static [u8]> {
    unsafe { snapshot(b"opt/raos/app\0", 0x10000) }
}

#[cfg(all(directory, not(runtime)))]
pub fn manifest() -> Option<[u8; 36]> {
    let (key, 36) = lookup(b"opt/raos/directory\0").ok()?? else {
        return None;
    };
    select(key);
    Some(read())
}

#[cfg(all(registry, not(directory)))]
pub fn manifest() -> Option<[u8; 12]> {
    let (key, 12) = lookup(b"opt/raos/registry\0").ok()?? else {
        return None;
    };
    select(key);
    Some(read())
}

#[cfg(all(loader, not(runtime)))]
// SAFETY: caller reserves a unique 12 KiB region until shutdown.
pub(super) unsafe fn snapshot(name: &[u8], address: usize) -> Option<&'static [u8]> {
    let (key, size) = lookup(name).ok()??;
    if !(176..=12288).contains(&size) {
        return None;
    }
    select(key);
    // SAFETY: called once per slot. The loader reserves 0x10000..0x1c000
    // outside the boot payload, stacks and frame pool. User mappings exclude it.
    unsafe {
        let base = address as *mut u8;
        for i in 0..size as usize {
            base.add(i).write_volatile(read::<1>()[0]);
        }
        Some(core::slice::from_raw_parts(base, size as usize))
    }
}
