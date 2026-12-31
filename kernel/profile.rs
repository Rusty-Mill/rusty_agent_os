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

// Zero for absent, tagged six-byte payload for the only supported length,
// all ones for malformed input. A present all-zero value is NOT absence.
pub fn argument() -> u64 {
    const INVALID: u64 = u64::MAX;
    select(0);
    if read::<4>() != *b"QEMU" {
        return INVALID;
    }
    select(0x19);
    let count = u32::from_be_bytes(read());
    if !(1..=256).contains(&count) {
        return INVALID;
    }
    let mut file = None;
    for _ in 0..count {
        let size = u32::from_be_bytes(read());
        let key = u16::from_be_bytes(read());
        let _reserved = read::<2>();
        let name = read::<56>();
        if !(0x20..0x4000).contains(&key) || name[0] == 0 || !name.contains(&0) {
            return INVALID;
        }
        if name.starts_with(b"opt/raos/profile\0") {
            if size != 6 || file.is_some() {
                return INVALID;
            }
            file = Some(key);
        }
    }
    match file {
        None => 0,
        Some(key) => {
            select(key);
            let [a, b, c, d, e, f] = read();
            u64::from_le_bytes([a, b, c, d, e, f, 1, 0])
        }
    }
}
