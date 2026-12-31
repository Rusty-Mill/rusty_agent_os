use super::*;

const W: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const R: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";

fn attach(m: &mut Monitor, now: Instant) -> (String, String) {
    let reply = m.request(&format!("attach {W} {R}"), now);
    let fields: Vec<_> = reply.split(' ').collect();
    assert_eq!(fields.len(), 4, "{reply}");
    assert_eq!((fields[0], fields[3]), ("ok", "0"));
    for id in &fields[1..3] {
        assert_eq!(id.len(), 32);
        assert!(
            id.bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
        );
    }
    (fields[1].into(), fields[2].into())
}

#[test]
fn tabs_share_a_block_but_not_handles() {
    let mut m = Monitor::default();
    let now = Instant::now();
    let (a, b) = attach(&mut m, now);
    let (other, same) = attach(&mut m, now);
    assert_ne!(a, other);
    assert_eq!(b, same);
    assert_eq!(
        m.request(&format!("poll {W} {R} {a}"), now),
        format!("ok {a} {b} 0")
    );
}

#[test]
fn lease_is_exclusive_and_authorizes_only_its_holder() {
    let mut m = Monitor::default();
    let now = Instant::now();
    let (a, b) = attach(&mut m, now);
    assert_eq!(
        m.request(&format!("grant {W} {R} {a}"), now),
        format!("ok {a} {b} 30")
    );
    let (other, _) = attach(&mut m, now);
    let mut ask = |action: &str, h: &str| m.request(&format!("{action} {W} {R} {h}"), now);
    for op in ["grant", "status", "history", "revoke"] {
        assert_eq!(ask(op, &other), "denied");
    }
    for op in ["status", "history"] {
        assert_eq!(ask(op, &a), format!("ok {a} {b} 30"));
    }
    assert_eq!(ask("revoke", &a), format!("ok {a} {b} 0"));
    assert_eq!(ask("history", &a), "denied");
    assert_eq!(ask("grant", &other), format!("ok {other} {b} 30"));
}

#[test]
fn lease_expires_despite_polling_or_duplicate_grant() {
    let mut m = Monitor::default();
    let now = Instant::now();
    let (a, b) = attach(&mut m, now);
    let (other, _) = attach(&mut m, now);
    let mut ask = |op: &str, ms| {
        m.request(
            &format!("{op} {W} {R} {a}"),
            now + std::time::Duration::from_millis(ms),
        )
    };
    assert_eq!(ask("grant", 0), format!("ok {a} {b} 30"));
    assert_eq!(ask("poll", 1000), format!("ok {a} {b} 29"));
    assert_eq!(ask("grant", 2000), format!("ok {a} {b} 28"));
    assert_eq!(ask("status", 29999), format!("ok {a} {b} 1"));
    assert_eq!(ask("history", 30000), "denied");
    assert_eq!(ask("poll", 30000), format!("ok {a} {b} 0"));
    assert_eq!(
        m.request(
            &format!("grant {W} {R} {other}"),
            now + std::time::Duration::from_secs(30)
        ),
        format!("ok {other} {b} 30")
    );
}

#[test]
fn detach_frees_lease_and_last_disconnect_retires_block() {
    let mut m = Monitor::default();
    let now = Instant::now();
    let (a, b) = attach(&mut m, now);
    let (other, _) = attach(&mut m, now);
    for h in [a, other] {
        assert_eq!(
            m.request(&format!("grant {W} {R} {h}"), now),
            format!("ok {h} {b} 30")
        );
        assert_eq!(m.request(&format!("detach {W} {R} {h}"), now), "detached");
        assert_eq!(m.request(&format!("poll {W} {R} {h}"), now), "denied");
    }
    assert_ne!(attach(&mut m, now).1, b);
}

#[test]
fn capacity_is_global_and_only_active_tabs_survive_idle_timeout() {
    let mut m = Monitor::default();
    let now = Instant::now();
    let (a, b) = attach(&mut m, now);
    let (idle, _) = attach(&mut m, now);
    for _ in 2..64 {
        attach(&mut m, now);
    }
    assert_eq!(m.request(&format!("attach {R} {W}"), now), "denied");
    let at = |s| now + std::time::Duration::from_secs(s);
    assert_eq!(
        m.request(&format!("poll {W} {R} {a}"), at(44)),
        format!("ok {a} {b} 0")
    );
    assert_eq!(m.request(&format!("poll {W} {R} {idle}"), at(45)), "denied");
    assert_eq!(attach(&mut m, at(45)).1, b);
    assert_ne!(attach(&mut m, at(90)).1, b);
}

#[test]
fn exact_wire_ids_and_attachment_required_even_after_restart() {
    let mut m = Monitor::default();
    let now = Instant::now();
    let (a, b) = attach(&mut m, now);
    for bad in [
        "A".repeat(32),
        "g".repeat(32),
        "0".repeat(31),
        "0".repeat(33),
        "é".repeat(16),
    ] {
        for request in [format!("attach {bad} {R}"), format!("attach {W} {bad}")] {
            assert_eq!(m.request(&request, now), "denied");
        }
    }
    for request in [
        format!("grant {W} {W} {a}"),
        format!("grant {R} {R} {a}"),
        format!("grant {W} {R} {b}"),
        format!("attach {W} {R} {a}"),
        format!("grant {W} {R} {a} extra"),
        format!("shell {W} {R} {a}"),
    ] {
        assert_eq!(m.request(&request, now), "denied");
    }
    assert_eq!(
        m.request(&format!("grant {W} {R} {a}"), now),
        format!("ok {a} {b} 30")
    );
    let mut fresh = Monitor::default();
    let (new, block) = attach(&mut fresh, now);
    assert_ne!(block, b);
    assert_ne!(a, new);
    for h in [a, new] {
        assert_eq!(fresh.request(&format!("status {W} {R} {h}"), now), "denied");
    }
}

#[test]
fn framing_denies_invalid_lines_without_executing_a_suffix() {
    let valid = format!("attach {W} {R}");
    let mut input = vec![0xff, b'\n'];
    input.extend_from_slice(
        format!("{}{valid}\n{valid}\r\n{valid}\n{valid}", "x".repeat(4096)).as_bytes(),
    );
    let mut output = Vec::new();
    serve(&input[..], &mut output).unwrap();
    let text = String::from_utf8(output).unwrap();
    let lines: Vec<_> = text.lines().collect();
    assert_eq!(lines.len(), 5);
    assert_eq!(&lines[..3], &["denied"; 3]);
    assert!(lines[3].starts_with("ok "));
    assert_eq!(lines[4], "denied");
}
