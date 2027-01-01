//! Job-local arena. Its first block contains the allocation bitmap.
use core::alloc::{GlobalAlloc, Layout};
use core::ptr::null_mut;
use core::sync::atomic::{AtomicU64, Ordering};

const BASE: usize = 0x25000;
const BLOCK: usize = 256;
const BLOCKS: usize = 3 * 4096 / BLOCK;

struct Heap;

#[global_allocator]
static HEAP: Heap = Heap;

fn span(size: usize) -> Option<(usize, u64)> {
    if size == 0 || size > (BLOCKS - 1) * BLOCK {
        return None;
    }
    let count = size.div_ceil(BLOCK);
    Some((count, (1u64 << count) - 1))
}

// SAFETY: only installed in the single-threaded job image. Before any
// allocation the job maps three zeroed pages, private even across IRQs.
// The bitmap is never part of a returned range. No panics or heap calls.
unsafe impl GlobalAlloc for Heap {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        let Some((count, bits)) = span(layout.size()) else {
            return null_mut();
        };
        let bitmap = unsafe { AtomicU64::from_ptr(BASE as *mut u64) };
        for start in 1..=BLOCKS - count {
            let address = BASE + start * BLOCK;
            let mask = bits << start;
            if address & (layout.align() - 1) != 0 {
                continue;
            }
            let mut old = bitmap.load(Ordering::Relaxed);
            while old & mask == 0 {
                match bitmap.compare_exchange_weak(
                    old,
                    old | mask,
                    Ordering::Acquire,
                    Ordering::Relaxed,
                ) {
                    Ok(_) => return address as *mut u8,
                    Err(current) => old = current,
                }
            }
        }
        null_mut()
    }

    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        // GlobalAlloc requires the live pointer and original layout.
        let start = (ptr as usize - BASE) / BLOCK;
        if let Some((_, bits)) = span(layout.size()) {
            let bitmap = unsafe { AtomicU64::from_ptr(BASE as *mut u64) };
            bitmap.fetch_and(!(bits << start), Ordering::Release);
        }
    }
}
