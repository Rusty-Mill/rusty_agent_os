use super::*;
use std::{fs, process::Command};

// The production adapter intentionally refuses concurrent jobs.
static SERIAL: std::sync::Mutex<()> = std::sync::Mutex::new(());
struct Fixture(
    std::path::PathBuf,
    #[expect(dead_code, reason = "serializes worker fixtures until drop")]
    std::sync::MutexGuard<'static, ()>,
);

impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "edit-{}-{}",
            std::process::id(),
            std::thread::current().name().unwrap()
        ));
        crate::import::private_dir(&root).unwrap();
        Self(root, SERIAL.lock().unwrap())
    }

    fn build(&self, cfg: &str) {
        let status = Command::new("rustc")
            .args([
                "--edition=2024",
                "-O",
                "-Cpanic=abort",
                "--cfg",
                cfg,
                "src/execution/worker.rs",
                "-o",
            ])
            .arg(self.0.join("raos-edit"))
            .status()
            .unwrap();
        assert!(status.success());
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

#[test]
fn edits_only_an_independent_copy() {
    let f = Fixture::new();
    f.build("normal");
    let original = b"original\n".to_vec();
    let mut running = false;
    let result = execute_in(
        &f.0,
        "edit-note",
        "note",
        &original,
        Duration::from_secs(3),
        |phase| {
            running |= phase == Phase::Running;
            None
        },
    );
    assert_eq!(
        result,
        Outcome::Edited(vec![b"original\nedited by Workbench\n".to_vec()])
    );
    assert!(running);
    assert_eq!(original, b"original\n");
}

#[test]
fn usage_worker_inserts_only_the_literal_escape_at_one_anchor() {
    let f = Fixture::new();
    f.build("normal");
    let anchor = "usage: raosd serve|status|stop|list PRIVATE_DIR";
    let marker = r"Rusty Agent OS Workbench\n";
    let run = |input: &str| {
        execute_in(
            &f.0,
            "edit-usage",
            "src/main.rs",
            input.as_bytes(),
            Duration::from_secs(3),
            |_| None,
        )
    };
    let pad = " ".repeat(9000);
    assert_eq!(
        run(&format!("{pad}{anchor} or ...")),
        Outcome::Edited(vec![format!("{pad}{marker}{anchor} or ...").into_bytes()])
    );
    for bad in [
        String::new(),
        format!("{anchor}{anchor}"),
        format!("{marker}{anchor}"),
        format!("{anchor} ... Rusty Agent OS Workbench"),
        format!("{anchor}{}", " ".repeat(1 << 20)),
    ] {
        assert_eq!(run(&bad), Outcome::Denied);
    }
}

#[test]
fn denies_other_tools_paths_and_excessive_budgets_before_setup() {
    let f = Fixture::new();
    let too_long = [0u8; MAX_BYTES - SUFFIX.len() + 1];
    for (tool, path, bytes, ms) in [
        ("edit-note", "../note", &[][..], 100),
        ("edit-note", "/note", &[], 100),
        ("edit-note", "note/other", &[], 100),
        ("unlisted", "note", &[], 100),
        ("edit-note", "note", &too_long, 100),
        ("edit-note", "note", &[], 0),
        ("edit-note", "note", &[], 5001),
    ] {
        assert_eq!(
            execute_in(
                &f.0,
                tool,
                path,
                bytes,
                Duration::from_millis(ms),
                |_| panic!("not admitted")
            ),
            Outcome::Denied
        );
    }
}

fn worker_pid() -> u32 {
    let tid = fs::read_link("/proc/thread-self").unwrap();
    let children = fs::read_to_string(Path::new("/proc").join(tid).join("children")).unwrap();
    children.trim().parse().unwrap()
}

#[test]
fn running_stops_are_reaped_before_return() {
    let f = Fixture::new();
    f.build("normal");
    for cause in [
        Stop::Cancelled,
        Stop::Revoked,
        Stop::Expired,
        Stop::ControlLost,
        Stop::TimedOut,
    ] {
        let wall = if cause == Stop::TimedOut {
            Duration::from_millis(180)
        } else {
            Duration::from_secs(3)
        };
        let mut pid = None;
        let result = execute_in(&f.0, "edit-note", "note", b"original", wall, |phase| {
            if phase == Phase::Running {
                pid.get_or_insert_with(worker_pid);
                if cause != Stop::TimedOut {
                    return Some(cause);
                }
            }
            None
        });
        assert_eq!(result, Outcome::Stopped(cause));
        assert!(!Path::new(&format!("/proc/{}", pid.unwrap())).exists());
    }
}

#[test]
fn rechecks_after_kernel_setup_before_dispatch() {
    let f = Fixture::new();
    f.build("normal");
    let mut seen = false;
    let result = execute_in(
        &f.0,
        "edit-note",
        "note",
        b"",
        Duration::from_secs(2),
        |phase| {
            assert_ne!(phase, Phase::Running);
            if phase == Phase::Ready {
                seen = true;
                Some(Stop::Revoked)
            } else {
                None
            }
        },
    );
    assert_eq!(result, Outcome::Stopped(Stop::Revoked));
    assert!(seen);
}

#[test]
fn unavailable_controls_cannot_dispatch() {
    let f = Fixture::new();
    let run = || {
        execute_in(
            &f.0,
            "edit-note",
            "note",
            b"",
            Duration::from_secs(2),
            |phase| {
                assert_eq!(phase, Phase::Preparing);
                None
            },
        )
    };
    assert_eq!(run(), Outcome::Unavailable); // No installed helper.
    f.build("reject_filter");
    assert_eq!(run(), Outcome::Unavailable); // Actual kernel rejection.
    fs::rename(f.0.join("raos-edit"), f.0.join("worker")).unwrap();
    std::os::unix::fs::symlink("worker", f.0.join("raos-edit")).unwrap();
    assert_eq!(run(), Outcome::Unavailable);
}

#[test]
fn kernel_denies_outside_open_and_process_and_network_apis() {
    use std::os::unix::process::ExitStatusExt;
    let f = Fixture::new();
    for probe in [
        "outside_open",
        "new_socket",
        "new_process",
        "inspect_parent",
    ] {
        f.build(probe);
        let (mut copy, output) = copy(b"unchanged", SUFFIX.len()).unwrap();
        let mut worker = spawn(&f.0, output).unwrap();
        wait_ready(&mut worker);
        worker.0.stdin.take().unwrap().write_all(b"G").unwrap();
        let status = wait_exit(&mut worker);
        assert_eq!(status.signal(), Some(31), "expected SIGSYS: {probe}");
        copy.rewind().unwrap();
        let mut data = Vec::new();
        copy.read_to_end(&mut data).unwrap();
        assert_eq!(data, [b"unchanged".as_slice(), &[0; SUFFIX.len()]].concat());
    }
}

#[test]
fn concurrent_admission_never_consumes_a_second_slot() {
    let f = Fixture::new();
    f.build("normal");
    let result = execute_in(
        &f.0,
        "edit-note",
        "note",
        b"a",
        Duration::from_secs(2),
        |phase| {
            if phase == Phase::Running {
                assert_eq!(
                    execute_in(
                        &f.0,
                        "edit-note",
                        "note",
                        b"b",
                        Duration::from_secs(1),
                        |_| None
                    ),
                    Outcome::Busy
                );
                Some(Stop::Cancelled)
            } else {
                None
            }
        },
    );
    assert_eq!(result, Outcome::Stopped(Stop::Cancelled));
}

#[test]
fn missing_capacity_refuses_before_bootstrap() {
    let _f = Fixture::new();
    let mut phases = vec![];
    let result = execute(Edit::Note, &[vec![]], Duration::from_secs(1), |phase| {
        phases.push(phase);
        Some(Stop::ControlLost)
    });
    assert_eq!(phases, [Phase::Preparing]);
    assert_eq!(result, Outcome::Unavailable);
}

#[test]
fn loss_of_launching_thread_kills_blocked_worker() {
    use std::os::unix::process::ExitStatusExt;
    let f = Fixture::new();
    f.build("normal");
    let (_copy, output) = copy(b"note", SUFFIX.len()).unwrap();
    let install = f.0.clone();
    // Keep dispatch pipe open in this thread: only the kernel parent-death
    // signal, not EOF or the ordinary stop path, should end the helper.
    let mut worker = std::thread::spawn(move || {
        let mut worker = spawn(&install, output).unwrap();
        wait_ready(&mut worker);
        worker
    })
    .join()
    .unwrap();
    let pid = worker.0.id();
    let status = wait_exit(&mut worker);
    assert_eq!(status.signal(), Some(9));
    assert!(!Path::new(&format!("/proc/{pid}")).exists());
}
fn wait_ready(worker: &mut Worker) {
    nonblocking(worker).unwrap();
    let end = Instant::now() + Duration::from_secs(3);
    let mut ready = [0];
    loop {
        match worker.0.stderr.as_mut().unwrap().read(&mut ready) {
            Ok(1) => break,
            Err(e) if e.kind() == io::ErrorKind::WouldBlock && Instant::now() < end => {
                std::thread::sleep(Duration::from_millis(5))
            }
            other => panic!("unexpected readiness: {other:?}"),
        }
    }
    assert_eq!(ready, *b"R");
}
fn wait_exit(worker: &mut Worker) -> std::process::ExitStatus {
    let end = Instant::now() + Duration::from_secs(3);
    loop {
        if let Some(status) = worker.0.try_wait().unwrap() {
            break status;
        }
        assert!(Instant::now() < end);
        std::thread::sleep(Duration::from_millis(5));
    }
}

#[test]
fn private_copy_is_write_only_and_cannot_grow_or_shrink() {
    let input = vec![b'x'; MAX_BYTES - SUFFIX.len()];
    let (file, mut edit) = copy(&input, SUFFIX.len()).unwrap();
    assert_eq!(file.metadata().unwrap().len(), MAX_BYTES as u64);
    assert!(edit.read_exact(&mut [0]).is_err());
    assert!(edit.set_len(1).is_err());
    edit.write_all(SUFFIX).unwrap();
    assert!(edit.write_all(b"x").is_err());
    assert_eq!(file.metadata().unwrap().len(), MAX_BYTES as u64);
}
