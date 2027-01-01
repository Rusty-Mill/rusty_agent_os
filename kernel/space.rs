//! Fixed page tables; job writable mappings use E820-backed frames.
use core::arch::asm;

pub const PEER: usize = 0x1000;
pub const SERVICE: usize = 0x28000;
#[cfg(directory)]
pub const JOB: [usize; 4] = [0x2c000, 0x30000, 0x70000, 0x74000];
#[cfg(not(directory))]
pub const JOB: [usize; 2] = [0x2c000, 0x30000];

// Extend the supervisor direct map in 2 MiB leaves. The frame pool still
// checks the firmware map before touching any underlying physical memory.
fn extend(directory: usize) {
    for i in 1..super::memory::DIRECT_END / 0x200000 {
        // RW, NX, supervisor only.
        let entry = ((i as u64) << 21) | (1 << 63) | 0x83;
        // SAFETY: the boot CPU owns the directory, no concurrent walks.
        unsafe { (directory as *mut u64).add(i).write_volatile(entry) }
    }
}

pub fn init() {
    extend(0x3000);
    activate(PEER);
}

fn clear(page: usize) {
    // SAFETY: callers pass one reserved, aligned, inactive page.
    unsafe {
        for i in 0..512 {
            (page as *mut u64).add(i).write_volatile(0);
        }
    }
}

// Build an inactive four-level tree. All kernel mappings remain identical.
pub fn prepare(root: usize, stack: usize, image: usize, backing: usize) {
    clear(backing);
    // SAFETY: interrupts are off, each new tree owns four disjoint pages,
    // and only this CPU can publish it through CR3 after initialization.
    unsafe {
        for level in 0..3 {
            let table = root + level * 4096;
            clear(table);
            (table as *mut u64).write_volatile((table + 4096) as u64 | 7);
        }
        extend(root + 0x2000);
        let leaves = (root + 0x3000) as *mut u64;
        for i in 0..512 {
            let page = i * 4096;
            let entry = match page {
                0xd000 => image as u64 | 5, // user RX, CR0.WP set
                _ if page == stack => backing as u64 | 7 | (1 << 63),
                _ => page as u64 | 3, // supervisor only
            };
            leaves.add(i).write_volatile(entry);
        }
    }
}

pub fn scratch(slot: usize, index: usize, frame: usize) -> u64 {
    let va = 0x24000 + index * 4096;
    clear(frame);
    // SAFETY: map only this slot's fresh frame. Retire the old supervisor
    // translation on this CPU before returning to the calling job.
    unsafe {
        let leaves = (JOB[slot] + 0x3000) as *mut u64;
        leaves
            .add(va >> 12)
            .write_volatile((1 << 63) | frame as u64 | 7);
        asm!("invlpg [{}]", in(reg) va);
    }
    va as u64
}

#[cfg(loader)]
pub fn load(slot: usize, image: super::elf::Image<'_>, code: usize, data: usize) {
    // SAFETY: checked segment lengths fit their distinct fresh frames.
    // The slot is inactive. Zero the whole pages, including BSS and slack.
    for (frame, payload) in [(code, image.code), (data, image.data)] {
        clear(frame);
        for (index, &byte) in payload.iter().enumerate() {
            unsafe { (frame as *mut u8).add(index).write_volatile(byte) }
        }
    }
    // SAFETY: this slot's leaf table is initialized but not yet published.
    unsafe {
        let leaves = (JOB[slot] + 0x3000) as *mut u64;
        leaves.add(0x35).write_volatile((1 << 63) | data as u64 | 7);
    }
}

pub fn retire(slot: usize) {
    // SAFETY: the caller has switched away from this root (or never ran
    // it). Sever the tree before the backing can be assigned to a new job.
    unsafe { (JOB[slot] as *mut u64).write_volatile(0) }
}

pub fn activate(root: usize) {
    // SAFETY: only initialized roots, identical kernel text and kernel stacks.
    // No PCID or global translations; this flushes the old user mappings.
    unsafe { asm!("mov cr3, {}", in(reg) root, options(nostack, preserves_flags)) }
}

// Only after the directory has verified the request or reply relationship.
// Copy a fixed window of the other running job's private data frame. Never
// accept a pointer from either job. Both pages are pinned with IF clear.
#[cfg(files)]
pub fn file_window(client: usize, reply: bool) {
    unsafe {
        let leaf = ((JOB[client] + 0x3000) as *const u64)
            .add(0x35)
            .read_volatile();
        let frame = leaf as usize & 0x000f_ffff_ffff_f000;
        assert!((0x100000..super::memory::DIRECT_END).contains(&frame) && leaf & 7 == 7);
        let peer = (frame + 0x400) as *mut u64;
        let service = 0x35400 as *mut u64;
        let (src, dst) = if reply {
            (service, peer)
        } else {
            (peer, service)
        };
        for i in 0..136 {
            dst.add(i).write_volatile(src.add(i).read_volatile());
        }
    }
}
