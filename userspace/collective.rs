//! One provider generation, three owner-provisioned identities, no pooling.
#![no_std]
#![no_main]
mod arithmetic;
mod directory_call;
use directory_call::{trap, VERSION};

const DENIED: u8 = 242;
const LIMIT: u8 = 241;
const BAD: u8 = 240;
const ACCEPTED: u8 = 200;

#[derive(Clone, Copy)]
enum Link {
    Unused,
    Root,
    Parent(usize),
    Retired,
}

struct Pool {
    links: [Link; 3],
    units: [u8; 3],
}

impl Pool {
    fn request(&mut self, caller: u8, command: u32) -> u8 {
        let me = match caller {
            83 => 0,
            96 => 1,
            97 => 2,
            _ => return DENIED,
        };
        // Build a bounded path before changing any counters. A broken link
        // anywhere invalidates the full path, including retired ancestors.
        let mut path = [me; 3];
        let mut depth = 0;
        let mut available = self.units[me];
        loop {
            match self.links[path[depth]] {
                Link::Root => break,
                Link::Parent(p) if depth < 2 => {
                    depth += 1;
                    path[depth] = p;
                    available = available.min(self.units[p]);
                }
                _ => return DENIED,
            }
        }
        match command {
            0 => available,
            1..=4 => {
                if command > u32::from(available) {
                    return LIMIT;
                }
                for &i in &path[..=depth] {
                    self.units[i] -= command as u8;
                }
                arithmetic::calculate(1, command) as u8
            }
            0x11..=0x1a | 0x21..=0x2a => {
                let target = (command >> 4) as usize;
                if depth >= 2 || !matches!(self.links[target], Link::Unused) {
                    return DENIED;
                }
                let ceiling = (command & 15) as u8;
                if ceiling > available {
                    return LIMIT;
                }
                self.links[target] = Link::Parent(me);
                self.units[target] = ceiling;
                ACCEPTED
            }
            0x31..=0x32 => {
                let target = (command & 15) as usize;
                if !matches!(self.links[target],Link::Parent(p) if p==me) {
                    return DENIED;
                }
                self.links[target] = Link::Retired;
                ACCEPTED
            }
            _ => BAD,
        }
    }
}

#[no_mangle]
#[link_section = ".start"]
extern "C" fn start() -> ! {
    if unsafe { (&raw const VERSION).read_volatile() } != 1 {
        panic!()
    }
    let mut pool = Pool {
        links: [Link::Root, Link::Unused, Link::Unused],
        units: [10, 0, 0],
    };
    loop {
        let msg = trap(10 << 60);
        // A provider cannot sleep while an unanswered call is outstanding.
        if cfg!(drop_reply) && msg == 0x300 {
            continue;
        }
        if msg >> 60 != 7 {
            panic!()
        }
        let result = pool.request((msg >> 40) as u8, msg as u32);
        // Test-only lost reply after successful computation and charging.
        if cfg!(drop_reply) && msg as u32 == 4 && result == 10 {
            continue;
        }
        let route = msg & 0xff_ffff_00000000;
        if !matches!(trap((9 << 60) | route | u64::from(result)), 0x320 | 0x300) {
            panic!()
        }
    }
}
