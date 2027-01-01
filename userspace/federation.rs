//! One owner-provisioned peer, four immutable job IDs per provider lifetime.
#![no_std]
#![no_main]
mod arithmetic;
mod directory_call;
use directory_call::{trap, VERSION};

struct Session {
    operands: [u8; 4],
    receipts: [u8; 4],
    ticks: u8,
    units: u8,
    executions: u8,
}

impl Session {
    fn request(&mut self, caller: u8, word: u32) -> u8 {
        if caller == 96 && cfg!(executor) {
            return match word {
                0 => self.executions,
                2 => self.units,
                1 => {
                    self.ticks = self.ticks.saturating_sub(1);
                    self.ticks
                }
                _ => 242,
            };
        }
        if caller != 83 || word > 255 {
            return 242;
        }
        let frame = word as u8;
        let id = (frame >> 4) & 7;
        if !(1..=4).contains(&id) {
            return 242;
        }
        let i = usize::from(id - 1);
        let prior = self.operands[i];
        let receipt = |n| 0x80 | (id << 4) | arithmetic::calculate(1, u32::from(n)) as u8;
        if frame & 128 != 0 {
            if !cfg!(issuer) || prior == 0 || receipt(prior) != frame {
                return 243;
            }
            self.receipts[i] = frame;
            return frame;
        }
        let n = frame & 15;
        if prior != 0 {
            if prior != n {
                return 244;
            }
            // Settled records remain readable after expiry; no re-execution.
            return if self.receipts[i] == 0 {
                frame
            } else {
                self.receipts[i]
            };
        }
        if !(1..=4).contains(&n) {
            return 240;
        }
        if cfg!(issuer) {
            self.operands[i] = n;
            return frame;
        }
        if self.ticks == 0 {
            return 241;
        }
        if self.units < n {
            return 245;
        }
        self.units -= n;
        self.executions += 1;
        self.operands[i] = n;
        self.receipts[i] = receipt(n);
        self.receipts[i]
    }
}

#[no_mangle]
#[link_section = ".start"]
extern "C" fn start() -> ! {
    if unsafe { (&raw const VERSION).read_volatile() } != 1 {
        panic!()
    }
    let mut state = Session {
        operands: [0; 4],
        receipts: [0; 4],
        ticks: 2,
        units: 4,
        executions: 0,
    };
    loop {
        let msg = trap(10 << 60);
        if msg >> 60 != 7 {
            panic!()
        }
        let answer = state.request((msg >> 40) as u8, msg as u32);
        let route = msg & 0xff_ffff_00000000;
        if !matches!(trap((9 << 60) | route | u64::from(answer)), 0x320 | 0x300) {
            panic!()
        }
    }
}
