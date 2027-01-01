//! One accepted scalar job per dedicated volume. Only the owner may create it.
use super::agent_file::{find, Client, Records};

fn record(n: u8) -> Records {
    let mut rows = [[0; 8]; 8];
    let answer = super::calculate(1, u32::from(n)) as u8;
    rows[0] = [b'F', b'E', b'D', 1, 83, 16 + n, 0x90 + answer, 4 - n];
    rows
}

pub(super) fn run(command: u16) -> u8 {
    let (grant, n) = match command {
        17..=20 => (false, command as u8 - 16),
        312..=315 => (true, (command - 311) as u8),
        _ => return 240,
    };
    let Some(file) = find(*b"FILE") else {
        return 246;
    };
    let mut client = Client {
        file,
        tag: 0,
        handle: 0,
    };
    let Some(rows) = client.load(grant) else {
        return 246;
    };
    if rows == [[0; 8]; 8] {
        if !grant {
            return 241;
        }
        // Qualification only: FILE creation committed, no receipt published.
        if cfg!(receipt_early) {
            panic!()
        }
        let next = record(n);
        if !client.save(&next) {
            return 246;
        }
        if cfg!(cut) {
            panic!()
        }
        return next[0][6];
    }
    let prior = rows[0][5];
    if !(17..=20).contains(&prior) || record(prior - 16) != rows {
        return 246;
    }
    if prior != 16 + n {
        return 244;
    }
    rows[0][6]
}
