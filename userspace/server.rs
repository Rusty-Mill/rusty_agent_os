#![no_std]
#![no_main]
mod service;
use service::*;

fn dispatch(payload: u32) -> u32 {
    let [method, reserved, a, b] = payload.to_be_bytes();
    if reserved != 0 {
        return UNKNOWN;
    }
    match method {
        ADD => u32::from(a) + u32::from(b),
        MULTIPLY => u32::from(a) * u32::from(b),
        DIVIDE if b == 0 => ZERO_DIVISOR,
        DIVIDE => u32::from(a / b),
        _ => UNKNOWN,
    }
}

#[no_mangle]
#[link_section = ".start"]
extern "C" fn start(seed: u64, stack: usize) -> ! {
    if seed == 3 {
        panic!()
    }
    let peer = discover(stack);
    if seed == 4 {
        // Delayed dequeue fixture: first request expires while still queued.
        for _ in 0..3 {
            next_tick(stack);
        }
    }
    let mut count = 0u8;
    loop {
        let (tag, request) = match receive(REQUEST, peer, 0) {
            Ok(pair) => pair,
            Err(CLOSED) => exit(count),
            Err(_) => exit(0xe1),
        };
        if seed == 2 && tag == 1 {
            panic!()
        }
        // Deliberately exceed the first call's budget in the deadline fixture.
        if seed == 1 && tag == 1 {
            for _ in 0..3 {
                next_tick(stack);
            }
            if send(REPLY, peer, tag, dispatch(request)) != 0x300 {
                exit(0xeb);
            }
            continue;
        }
        if send(REPLY, peer, tag, dispatch(request)) != 0x320 {
            exit(0xe2);
        }
        count = count.saturating_add(1);
    }
}
