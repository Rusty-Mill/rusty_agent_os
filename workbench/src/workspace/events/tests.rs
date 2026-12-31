use super::jobs::*;
use super::*;

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let dir = std::env::temp_dir().join(fresh_id().unwrap());
        import::private_dir(&dir).unwrap();
        Self(dir)
    }
    fn open(&self) -> Journal {
        Journal::open(&self.0).unwrap()
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

const WID: &str = "11111111111111111111111111111111";
const REV: &str = "22222222222222222222222222222222";
const RUN: &str = "33333333333333333333333333333333";
fn start(run: &str) -> Start<'_> {
    Start {
        workspace: WID,
        run,
        subject: "agent-a",
        grant: "grant-a",
        cancel: "cancel-a",
        until_ms: 1000,
        tool: "check",
        comments: vec![],
        version: None,
        revision: REV,
        wall_ms: 200,
    }
}

const EMPTY: &[u8] = b"v1 0 14695981039346656037\n";

thread_local! {
    pub(super) static LOSE_ANCHOR_AFTER_ACCEPT: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}

#[test]
fn failed_launch_without_terminal_record_quarantines_live_daemon() {
    use std::net::Shutdown;
    use std::os::unix::net::UnixStream;
    use std::time::{Duration, Instant};

    let f = Fixture::new();
    let root = f.0.clone();
    import::private_dir(&root.join("approved")).unwrap();
    import::private_dir(&root.join("approved/sample")).unwrap();
    seed(&f, "approved/sample/note", b"input");
    let owner = format!("{}{}\n", fresh_id().unwrap(), fresh_id().unwrap());
    let key = crate::OwnerKey(owner.as_bytes().try_into().unwrap());
    let server = std::thread::spawn(move || {
        LOSE_ANCHOR_AFTER_ACCEPT.set(true);
        crate::serve(&root, Duration::from_secs(2), key).unwrap();
    });
    let request = |key: &str, cmd: &str| {
        let end = Instant::now() + Duration::from_secs(3);
        let mut stream = loop {
            if let Ok(stream) = UnixStream::connect(f.0.join("control.sock")) {
                break stream;
            }
            assert!(Instant::now() < end, "daemon not ready");
            std::thread::sleep(Duration::from_millis(5));
        };
        stream
            .set_read_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        stream.write_all(key.as_bytes()).unwrap();
        stream.write_all(cmd.as_bytes()).unwrap();
        stream.shutdown(Shutdown::Write).unwrap();
        let mut reply = String::new();
        stream.read_to_string(&mut reply).unwrap();
        reply
    };
    let created = request(&owner, "create sample");
    let mut fields = created.split_whitespace().skip(1);
    let wid = fields.next().unwrap();
    let head = fields.next().unwrap();
    let granted = request(&owner, &format!("grant {wid} 60"));
    let agent = granted.strip_suffix("ok\n").unwrap();
    let start = format!("run {wid} {head} 5000");
    let first = request(agent, &start);
    // Both snapshot preparation and the attempt to record Failed saw
    // the missing anchor. Restore it without restarting the service.
    fs::rename(f.0.join("held.head"), f.0.join(HEAD)).unwrap();
    let page = request(&owner, &format!("events {wid} 0"));
    let run = field(&page, "run=").unwrap();
    let status = request(&owner, &format!("status-run {run}"));
    let health = request(&owner, "status");
    let snapshot = request(&owner, &format!("snapshot {wid} {head}"));
    let retry = request(agent, &start);
    let history = request(&owner, &format!("history {wid}"));
    request(&owner, "stop");
    server.join().unwrap();
    assert!(page.contains("result=accepted"));
    assert_eq!(status, format!("status {run} unknown\nok\n"));
    for reply in [first, health, snapshot, retry] {
        assert_eq!(reply, "enforcement_unavailable\n");
    }
    assert_eq!(history, "ok\n");
}

fn seed(f: &Fixture, name: &str, data: &[u8]) {
    let mut file = import::private_file(&f.0.join(name)).unwrap();
    file.write_all(data).unwrap();
    file.sync_all().unwrap();
}

#[test]
fn initialize_restarts_at_each_first_publication_boundary() {
    // No marker until the empty log and empty head are both durable.
    for files in [
        vec![],
        vec![(LOG, &b""[..])],
        vec![(LOG, b""), (STAGE, b"")],
        vec![(LOG, b""), (STAGE, &EMPTY[..8])],
        vec![(LOG, b""), (STAGE, EMPTY)],
        vec![(LOG, b""), (HEAD, EMPTY)],
        vec![(LOG, b""), (HEAD, EMPTY), (MARKER, b"")],
    ] {
        let f = Fixture::new();
        for (name, bytes) in &files {
            seed(&f, name, bytes);
        }
        let journal = Journal::open(&f.0).unwrap_or_else(|e| panic!("{files:?}: {e}"));
        assert_eq!(fs::read(f.0.join(HEAD)).unwrap(), EMPTY);
        assert_eq!(private(&f.0, MARKER).unwrap().len(), 0);
        assert!(!f.0.join(STAGE).exists());
        journal.accept(start(RUN)).unwrap();
        drop(journal);
        assert!(f.open().page(WID, 0).unwrap().contains("seq=1 "));
    }
}

#[test]
fn initialize_never_resets_corrupt_or_installed_files() {
    for files in [
        vec![(LOG, &b"unanchored"[..])],
        vec![(LOG, b"not empty"), (HEAD, EMPTY)],
        vec![(LOG, b""), (HEAD, b"v1 0 42\n")],
        vec![(LOG, b""), (STAGE, b"not an empty anchor")],
        vec![(MARKER, b"")],
        vec![(MARKER, b""), (LOG, b"")],
        vec![(MARKER, b""), (HEAD, EMPTY)],
    ] {
        let f = Fixture::new();
        for (name, bytes) in &files {
            seed(&f, name, bytes);
        }
        assert!(Journal::open(&f.0).is_err(), "{files:?}");
        assert_eq!(fs::read_dir(&f.0).unwrap().count(), files.len());
        for (name, bytes) in files {
            assert_eq!(fs::read(f.0.join(name)).unwrap(), bytes);
        }
    }
    for name in [LOG, HEAD, STAGE, MARKER] {
        let f = Fixture::new();
        std::os::unix::fs::symlink("missing", f.0.join(name)).unwrap();
        assert!(Journal::open(&f.0).is_err());
        assert!(f.0.join(name).is_symlink());
        assert_eq!(fs::read_dir(&f.0).unwrap().count(), 1);
    }
}

#[test]
fn captured_checkpoint_survives_failed_outcome_anchor_without_abort() {
    use crate::workspace::{Store, history};

    let f = Fixture::new();
    import::private_dir(&f.0.join("approved")).unwrap();
    import::private_dir(&f.0.join("approved/sample")).unwrap();
    let store = Store::open(&f.0).unwrap();
    let created = store.request(b"create sample");
    let wid = created.split_whitespace().nth(1).unwrap();
    let state = store.state(wid).unwrap();
    let source = state.source().unwrap();
    let history = state.dir.join("history");
    import::private_dir(&history).unwrap();
    let parent = File::open(&history).unwrap();
    let outcome = store
        .events
        .publication("snapshot", wid, REV, "", &parent, || {
            let captured = history::capture(&source, &state, &history, REV, 1)?;
            // The checkpoint rename has committed. Block the next anchor creation.
            seed(&f, STAGE, b"");
            Ok(captured)
        })
        .unwrap();
    assert!(outcome.is_none());
    assert!(history.join(REV).is_file());
    assert!(store.events.ready().is_err());
    drop(store);
    let restarted = Store::open(&f.0).unwrap();
    let page = restarted.request(format!("events {wid} 1").as_bytes());
    assert!(page.contains("result=committed "));
    assert!(page.contains(&format!("revision={REV}")));
    assert!(page.ends_with("next 2\nok\n"));
    assert!(
        !fs::read_to_string(f.0.join(LOG))
            .unwrap()
            .contains("result=aborted")
    );
}

#[test]
fn accepted_run_and_bounded_output_resume_without_raw_data() {
    let f = Fixture::new();
    let journal = f.open();
    let request = journal.accept(start(RUN)).unwrap();
    assert!(journal.accept(start(RUN)).is_err());
    assert!(
        journal
            .accept(Start {
                tool: "check result=verified",
                ..start(REV)
            })
            .is_err()
    );
    journal.record(RUN, JobEvent::Running).unwrap();
    drop(journal);
    let journal = f.open();
    assert!(journal.record(WID, JobEvent::Running).is_err());
    let secret = b"SECRET=do-not-store\n".repeat(500);
    journal
        .record(
            RUN,
            JobEvent::Output {
                stream: Stream::Stdout,
                bytes_seen: secret.len() as u64,
            },
        )
        .unwrap();
    journal
        .record(
            RUN,
            JobEvent::Output {
                stream: Stream::Stderr,
                bytes_seen: 10,
            },
        )
        .unwrap();
    let page = journal.page(WID, 0).unwrap();
    for key in [
        format!("request_id={request}"),
        format!("run={RUN}"),
        format!("revision={REV}"),
        "tool=check".into(),
        "subject=agent-a".into(),
        "grant=grant-a".into(),
    ] {
        assert_eq!(page.matches(&key).count(), 4);
    }
    assert!(page.contains("result=accepted"));
    assert!(page.contains("stream=stdout bytes=4096 truncated=true redacted=true"));
    assert!(page.contains("stream=stderr bytes=10 truncated=false redacted=true"));
    assert!(
        !fs::read_to_string(f.0.join(LOG))
            .unwrap()
            .contains("SECRET")
    );
    assert_eq!(journal.page(REV, 0).unwrap(), "next 0\nok\n");
}
#[test]
fn exit_publication_and_independent_verification_are_different_facts() {
    let f = Fixture::new();
    let journal = f.open();
    journal.accept(start(RUN)).unwrap();
    journal.record(RUN, JobEvent::Running).unwrap();
    let finish = || JobEvent::Completed { revision: WID };
    let verify = || JobEvent::Verification {
        verifier: "reviewer",
        passed: true,
    };
    assert!(journal.record(RUN, finish()).is_err());
    journal.record(RUN, JobEvent::Exit(0)).unwrap();
    assert!(journal.record(RUN, verify()).is_err());
    journal.record(RUN, finish()).unwrap();
    let page = journal.page(WID, 2).unwrap();
    assert!(page.contains("kind=exit result=exited status=0"));
    assert!(page.contains(&format!(
        "kind=lifecycle result=succeeded output_revision={WID}"
    )));
    assert!(!page.contains("verified"));
    drop(journal);
    let journal = f.open();
    assert!(journal.record(RUN, JobEvent::Failed).is_err());
    assert!(
        journal
            .record(
                RUN,
                JobEvent::Verification {
                    verifier: "agent-a",
                    passed: true
                }
            )
            .is_err()
    );
    journal.record(RUN, verify()).unwrap();
    let page = journal.page(WID, 4).unwrap();
    assert!(page.contains("kind=verification result=verified verifier=reviewer"));
    assert!(page.contains(&format!("output_revision={WID}")));
}
#[test]
fn cancel_ack_is_not_terminal_and_failures_cannot_be_success() {
    let f = Fixture::new();
    let journal = f.open();
    let request = journal.accept(start(RUN)).unwrap();
    journal.record(RUN, JobEvent::Running).unwrap();
    assert!(
        journal
            .record(
                RUN,
                JobEvent::CancelRequested {
                    subject: "agent-a",
                    grant: "grant-a"
                }
            )
            .is_err()
    );
    journal
        .record(
            RUN,
            JobEvent::CancelRequested {
                subject: "agent-a",
                grant: "cancel-a",
            },
        )
        .unwrap();
    let page = journal.page(WID, 2).unwrap();
    assert!(page.contains("op=cancel"));
    assert!(page.contains("grant=cancel-a"));
    assert!(page.contains("result=stopping"));
    assert!(!page.contains(&format!(" request_id={request}")));
    assert!(!page.contains("result=cancelled"));
    drop(journal);
    let journal = f.open();
    assert!(
        journal
            .record(RUN, JobEvent::Completed { revision: REV })
            .is_err()
    );
    journal.record(RUN, JobEvent::Stopped).unwrap();
    assert!(journal.record(RUN, JobEvent::Stopped).is_err());
    assert!(journal.page(WID, 3).unwrap().contains("result=cancelled"));
    journal.accept(start(REV)).unwrap();
    journal.record(REV, JobEvent::Running).unwrap();
    journal.record(REV, JobEvent::Exit(3)).unwrap();
    assert!(
        journal
            .record(REV, JobEvent::Completed { revision: REV })
            .is_err()
    );
    journal.record(REV, JobEvent::Failed).unwrap();
    assert!(journal.page(WID, 4).unwrap().contains("result=failed"));
    for (cause, result) in [
        (StopCause::Timeout, "timed_out"),
        (StopCause::Revoked, "revoked"),
        (StopCause::Expired, "expired"),
        (StopCause::ControlLost, "failed"),
    ] {
        let run = fresh_id().unwrap();
        journal.accept(start(&run)).unwrap();
        journal.record(&run, JobEvent::Stopping(cause)).unwrap();
        journal.record(&run, JobEvent::Stopped).unwrap();
        let page = journal.page(WID, 0).unwrap();
        assert!(
            page.lines().any(|row| row.contains(&format!("run={run}"))
                && row.contains(&format!("result={result}")))
        );
    }
}
#[test]
fn stream_summary_is_once_per_run_even_across_restart() {
    let f = Fixture::new();
    let journal = f.open();
    journal.accept(start(RUN)).unwrap();
    journal.record(RUN, JobEvent::Running).unwrap();
    let output = || JobEvent::Output {
        stream: Stream::Stdout,
        bytes_seen: u64::MAX,
    };
    journal.record(RUN, output()).unwrap();
    drop(journal);
    let journal = f.open();
    assert!(journal.record(RUN, output()).is_err());
    assert_eq!(
        journal.page(WID, 0).unwrap().matches("kind=output").count(),
        1
    );
}
#[test]
fn rejected_job_never_reserves_a_run_or_a_sequence() {
    let f = Fixture::new();
    let journal = f.open();
    for reason in [
        Denial::Forbidden,
        Denial::StaleRevision,
        Denial::Busy,
        Denial::EnforcementUnavailable,
    ] {
        journal
            .reject("agent-a", JobOp::Start, Some(WID), Some("grant-a"), reason)
            .unwrap();
    }
    journal
        .reject("agent-b", JobOp::Cancel, None, None, Denial::Forbidden)
        .unwrap();
    assert!(
        journal
            .reject(
                "agent-b",
                JobOp::Start,
                Some("secret=value"),
                None,
                Denial::Forbidden
            )
            .is_err()
    );
    assert_eq!(journal.page(WID, 0).unwrap(), "next 0\nok\n");
    let audit = fs::read_to_string(f.0.join(LOG)).unwrap();
    assert!(audit.contains("subject=agent-a op=start"));
    assert!(audit.contains("subject=agent-b op=cancel kind=decision result=forbidden"));
    assert!(!audit.contains("secret"));
    journal.accept(start(RUN)).unwrap();
    assert!(journal.page(WID, 0).unwrap().contains("seq=1 "));
}
