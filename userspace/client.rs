#![no_std]
#![no_main]
mod service;
use service::*;

fn call(endpoint: u64, tag: u8, method: u8, a: u8, b: u8) -> u32 {
    let args = u32::from_be_bytes([method, 0, a, b]);
    if send(REQUEST, endpoint, tag, args) != 0x320 {
        exit(0xe3);
    }
    match receive(REPLY, endpoint, 5) {
        Ok((id, result)) if id == tag => result,
        _ => exit(0xe4),
    }
}

#[no_mangle]
#[link_section = ".start"]
extern "C" fn start(seed: u64, stack: usize) -> ! {
    let peer = discover(stack);
    if seed == 0xe1 {
        if send(REQUEST, peer, 1, 0x01000705) != 0x320 || receive(REPLY, peer, 5) != Err(CLOSED) {
            exit(0xe7);
        }
        // Never replay the ambiguous operation. Bind explicitly for a new one.
        let replacement = discover(stack);
        if replacement == peer {
            exit(0xe8);
        }
        exit(call(replacement, 2, MULTIPLY, 7, 3) as u8);
    }
    if seed == 0xe0 {
        if send(REQUEST, peer, 1, 0x01000705) != 0x320 || receive(REPLY, peer, 2) != Err(0x326) {
            exit(0xe6);
        }
        exit(call(peer, 2, DIVIDE, 18, 2) as u8);
    }
    let a = seed as u8;
    let sum = call(peer, 1, ADD, a, 5);
    if call(peer, 2, MULTIPLY, a, 5) != u32::from(a) * 5
        || call(peer, 3, DIVIDE, a, 0) != ZERO_DIVISOR
        || call(peer, 4, 255, a, 5) != UNKNOWN
    {
        exit(0xe5);
    }
    exit(sum as u8)
}
