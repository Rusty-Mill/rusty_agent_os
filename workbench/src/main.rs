#[cfg(not(target_os = "linux"))]
compile_error!("The Workbench service requires Linux");

use config::{check_socket, timeout, validate_root};
use std::env;
use std::fs;
use std::io::{self, Read, Write};
use std::net::Shutdown;
use std::os::unix::fs::{FileTypeExt, MetadataExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::Path;
use std::process::ExitCode;
use std::time::{Duration, Instant};

mod config;
mod execution;
mod import;
mod workspace;

struct OwnerKey([u8; 65]);

impl OwnerKey {
    fn read() -> io::Result<Self> {
        let mut bytes = Vec::new();
        io::stdin().take(66).read_to_end(&mut bytes)?;
        if bytes.len() != 65 || bytes[64] != b'\n' || !bytes[..64].iter().all(u8::is_ascii_hexdigit)
        {
            return Err(io::Error::other(
                "expected owner key on stdin (64 hex digits, newline, EOF)",
            ));
        }
        Ok(Self(bytes.try_into().unwrap()))
    }

    fn authenticate<'a>(&self, frame: &'a [u8]) -> Option<&'a [u8]> {
        let (key, command) = frame.split_at_checked(self.0.len())?;
        // Check all bytes instead of stopping at the first difference.
        let mut diff = 0u8;
        for (actual, expected) in key.iter().zip(&self.0) {
            diff |= std::hint::black_box(actual ^ expected);
        }
        (diff == 0).then_some(command)
    }
}

// One frame per connection, delimited by a write half-close. Recompute the
// remaining budget on every read so a trickle cannot renew the deadline.
fn frame(stream: &mut UnixStream, budget: Duration, limit: usize) -> io::Result<Vec<u8>> {
    let deadline = Instant::now() + budget;
    let mut data = vec![0; limit];
    let mut used = 0;
    while used < data.len() {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        stream.set_read_timeout(Some(left))?;
        let n = stream.read(&mut data[used..])?;
        if n == 0 {
            data.truncate(used);
            return Ok(data);
        }
        used += n;
    }
    Err(io::ErrorKind::InvalidData.into())
}

fn serve(root: &Path, budget: Duration, owner: OwnerKey) -> io::Result<()> {
    let path = &root.join("control.sock");
    // Serialize recovery and publication even if the socket name was lost.
    let guard = fs::File::open(root)?;
    guard.try_lock()?;
    let store = workspace::Store::open(root)?;
    let mut controller = workspace::runs::Controller::open(&store)?;
    let listener = UnixListener::bind(path)?;
    fs::set_permissions(path, fs::Permissions::from_mode(0o600))?;
    let bound = fs::symlink_metadata(path)?;
    writeln!(io::stdout(), "ready")?;
    loop {
        controller.poll(&store);
        listener.set_nonblocking(controller.active())?;
        let (mut stream, _) = match listener.accept() {
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                std::thread::sleep(Duration::from_millis(5));
                continue;
            }
            other => other?,
        };
        let Ok(request) = frame(&mut stream, budget, 240) else {
            continue;
        };
        // Keep the original frame bound except for multi-ID commands.
        let body = request.get(owner.0.len()..).unwrap_or_default();
        if request.len() >= 192 && !body.starts_with(b"run ") {
            continue;
        }
        if request.len() >= 128
            && !matches!(
                body.split(|b| *b == b' ').next(),
                Some(
                    b"snapshot"
                        | b"diff"
                        | b"branch"
                        | b"restore"
                        | b"promote"
                        | b"run"
                        | b"accept"
                        | b"reject"
                )
            )
        {
            continue;
        }
        let result;
        let reply: &[u8] = match owner.authenticate(&request) {
            None => {
                result = controller.agent(&store, &request);
                result.as_bytes()
            }
            Some(b"status") if controller.quarantine || controller.ready(&store).is_err() => {
                b"enforcement_unavailable\n"
            }
            Some(b"status") => b"running\n",
            Some(b"stop") => {
                controller.shutdown(&store);
                let current = fs::symlink_metadata(path)?;
                if !current.file_type().is_socket()
                    || (bound.dev(), bound.ino()) != (current.dev(), current.ino())
                {
                    return Err(io::Error::other(
                        "management socket replaced; refusing cleanup",
                    ));
                }
                fs::remove_file(path)?;
                let _ = stream.write_all(b"stopping\n");
                return Ok(());
            }
            Some(command) => {
                result = controller.owner(&store, command, &owner);
                result.as_bytes()
            }
        };
        // A disconnected client is not a listener failure.
        if stream.set_write_timeout(Some(budget)).is_ok() {
            let _ = stream.write_all(reply);
        }
    }
}

fn run() -> io::Result<()> {
    let mut args = env::args_os().skip(1);
    let usage = || {
        io::Error::other(
            "usage: raosd serve|status|stop|list PRIVATE_DIR or \
             raosd create|inspect|history|evidence PRIVATE_DIR ID or raosd branch PRIVATE_DIR ID REV or \
             raosd events PRIVATE_DIR ID AFTER or raosd snapshot PRIVATE_DIR ID HEAD or raosd diff PRIVATE_DIR ID FROM TO or \
             raosd restore PRIVATE_DIR ID HEAD REV or raosd promote PRIVATE_DIR PARENT CHILD REV or \
             raosd grant|grant-usage|grant-comment|grant-pair|grant-version PRIVATE_DIR ID TTL_SECONDS or raosd revoke PRIVATE_DIR ID or raosd scope PRIVATE_DIR or \
             raosd run PRIVATE_DIR ID HEAD WALL_MS [FLAG | MAIN_TEXT [CONFIG_TEXT]] or raosd status-run|cancel|result|preview PRIVATE_DIR RUNID or \
             raosd accept|reject PRIVATE_DIR RUNID TARGET_REV OUTPUT_REV",
        )
    };
    let op = args.next().ok_or_else(usage)?;
    let root = args.next().ok_or_else(usage)?;
    let root = Path::new(&root);
    validate_root(root)?;
    let path = root.join("control.sock");
    match op.to_str() {
        Some("serve") if args.next().is_none() => serve(root, timeout(root)?, OwnerKey::read()?),
        Some(
            cmd @ ("status" | "stop" | "list" | "create" | "inspect" | "history" | "snapshot"
            | "diff" | "branch" | "evidence" | "restore" | "promote" | "events" | "grant"
            | "revoke" | "scope" | "run" | "status-run" | "result" | "preview" | "cancel"
            | "accept" | "reject" | "grant-usage" | "grant-comment" | "grant-pair"
            | "grant-version"),
        ) => {
            let mut command = cmd.to_owned();
            for (index, arg) in args.enumerate() {
                let arg = arg.to_str().ok_or_else(usage)?;
                if matches!(cmd, "status" | "stop")
                    || (arg.contains(' ') && !(cmd == "run" && index >= 3))
                    || (cmd == "run"
                        && index >= 3
                        && (index > 4
                            || (execution::Comment::parse(arg).is_none()
                                && !(index == 3 && execution::Version::parse(arg).is_some()))))
                {
                    return Err(usage());
                }
                command.push(' ');
                command.push_str(arg);
            }
            if !matches!(cmd, "status" | "stop") && !workspace::valid_command(&command) {
                return Err(usage());
            }
            let key = OwnerKey::read()?;
            check_socket(&path)?;
            let mut stream = UnixStream::connect(path)?;
            config::check_peer(&stream, root)?;
            stream.write_all(&key.0)?;
            stream.write_all(command.as_bytes())?;
            stream.shutdown(Shutdown::Write)?;
            let data = frame(
                &mut stream,
                Duration::from_secs(60),
                if cmd == "diff" {
                    workspace::DIFF_LIMIT
                } else {
                    workspace::RESPONSE_LIMIT
                },
            )?;
            let reply = std::str::from_utf8(&data).unwrap_or_default();
            match (cmd, reply) {
                (
                    "create" | "list" | "inspect" | "history" | "snapshot" | "diff" | "branch"
                    | "evidence" | "restore" | "promote" | "events" | "grant" | "revoke" | "scope"
                    | "run" | "status-run" | "result" | "preview" | "cancel" | "accept" | "reject"
                    | "grant-usage" | "grant-comment" | "grant-pair" | "grant-version",
                    response,
                ) if response == "ok\n" || response.ends_with("\nok\n") => {
                    print!("{}", &response[..response.len() - 3]);
                    Ok(())
                }
                (_, "invalid_request\n") => Err(io::Error::other("invalid_request")),
                (_, "forbidden\n") => Err(io::Error::other("forbidden")),
                (_, "busy\n") => Err(io::Error::other("busy")),
                (_, "stale_revision\n") => Err(io::Error::other("stale_revision")),
                (_, "enforcement_unavailable\n") => {
                    Err(io::Error::other("enforcement_unavailable"))
                }
                ("create" | "branch" | "restore" | "promote" | "accept", "commit_unknown\n") => {
                    Err(io::Error::other("commit_unknown: list before retrying"))
                }
                ("snapshot", "commit_unknown\n") => Err(io::Error::other(
                    "commit_unknown: check history before retrying",
                )),
                ("reject", "commit_unknown\n") => Err(io::Error::other(
                    "commit_unknown: check events before retrying",
                )),
                ("status", "running\n") | ("stop", "stopping\n") => {
                    print!("{reply}");
                    Ok(())
                }
                _ => Err(io::Error::other("management request rejected")),
            }
        }
        _ => Err(usage()),
    }
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("raosd: {error}");
            ExitCode::FAILURE
        }
    }
}
