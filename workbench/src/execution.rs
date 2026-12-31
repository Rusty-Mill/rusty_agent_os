//! Internal fixed operation, called only by the authorized run controller.

use std::path::Path;
use std::time::{Duration, Instant};

#[cfg(test)]
mod tests;

#[derive(Debug, Eq, PartialEq, Clone, Copy)]
pub(crate) enum Phase {
    Preparing,
    Ready,
    Running,
}

#[derive(Debug, Eq, PartialEq, Clone, Copy)]
pub(crate) enum Stop {
    ControlLost,
    Revoked,
    Expired,
    TimedOut,
    Cancelled,
}

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Outcome {
    Denied,
    Unavailable,
    Busy,
    Stopped(Stop),
    Failed,
    Unknown,
    Edited(Vec<Vec<u8>>),
}

mod profile;
use profile::{MAX_BYTES, SUFFIX, USAGE};

#[derive(Clone, Copy)]
pub(crate) struct Comment([u8; 48]);
impl Comment {
    pub fn parse(text: &str) -> Option<Self> {
        let body = text.strip_suffix('.')?;
        if text.len() > 48
            || !body.starts_with(|c: char| c.is_ascii_uppercase())
            || !body.contains(' ')
            || !body
                .split(' ')
                .all(|word| !word.is_empty() && word.bytes().all(|b| b.is_ascii_alphabetic()))
        {
            return None;
        }
        let mut bytes = [0; 48];
        bytes[..text.len()].copy_from_slice(text.as_bytes());
        Some(Self(bytes))
    }
    pub fn line(&self) -> String {
        format!("// Workbench: {}\n", self.text())
    }
    pub fn text(&self) -> &str {
        std::str::from_utf8(&self.0).unwrap().trim_end_matches('\0')
    }
}

#[derive(Clone, Copy)]
pub(crate) enum Version {
    Long,
    Short,
}
impl Version {
    pub fn parse(value: &str) -> Option<Self> {
        [Self::Long, Self::Short]
            .into_iter()
            .find(|v| v.flag() == value)
    }
    pub fn flag(self) -> &'static str {
        match self {
            Self::Long => "--version",
            Self::Short => "-V",
        }
    }
}

#[derive(Clone, Copy)]
pub(crate) enum Edit {
    Version(Option<Version>),
    Note,
    Usage,
    Comment(Option<Comment>),
    Pair(Option<(Comment, Comment)>),
}
impl Edit {
    pub fn tool(self) -> &'static str {
        match self {
            Self::Note => "edit-note",
            Self::Usage => "edit-usage",
            Self::Version(_) => "edit-version",
            Self::Comment(_) => "edit-comment",
            Self::Pair(_) => "edit-pair",
        }
    }
    pub fn parse(tool: &str) -> Option<Self> {
        [
            Self::Note,
            Self::Usage,
            Self::Comment(None),
            Self::Pair(None),
            Self::Version(None),
        ]
        .into_iter()
        .find(|edit| edit.tool() == tool)
    }
    pub fn bind(self, text: Option<&str>) -> Option<Self> {
        match (self, text) {
            (Self::Version(None), Some(value)) => Some(Self::Version(Some(Version::parse(value)?))),
            (Self::Comment(None), Some(value)) => Some(Self::Comment(Some(Comment::parse(value)?))),
            (Self::Pair(None), Some(value)) => {
                // A period is legal only at the end of a sentence.
                let (main, rest) = value.split_at_checked(value.find('.')? + 1)?;
                Some(Self::Pair(Some((
                    Comment::parse(main)?,
                    Comment::parse(rest.strip_prefix(' ')?)?,
                ))))
            }
            (Self::Note | Self::Usage, None) => Some(self),
            _ => None,
        }
    }
    pub fn version(self) -> Option<Version> {
        match self {
            Self::Version(version) => version,
            _ => None,
        }
    }
    pub fn comments(self) -> Vec<Comment> {
        match self {
            Self::Comment(Some(main)) => vec![main],
            Self::Pair(Some((main, config))) => vec![main, config],
            _ => vec![],
        }
    }
    // The request is main first. All file operations use sorted path order.
    pub fn changes(self) -> Vec<Change> {
        match self {
            Self::Note => vec![Change::Note],
            Self::Usage => vec![Change::Usage],
            Self::Version(Some(v)) => vec![Change::Version(v)],
            Self::Comment(Some(main)) => vec![Change::Main(main)],
            Self::Pair(Some((main, config))) => vec![Change::Config(config), Change::Main(main)],
            _ => vec![],
        }
    }
}

#[derive(Clone, Copy)]
pub(crate) enum Change {
    Version(Version),
    Note,
    Usage,
    Main(Comment),
    Config(Comment),
}
impl Change {
    pub fn target(self) -> &'static str {
        match self {
            Self::Note => "note",
            Self::Usage | Self::Main(_) | Self::Version(_) => "src/main.rs",
            Self::Config(_) => "src/config.rs",
        }
    }
    pub fn replacement(self) -> Vec<u8> {
        match self {
            Self::Note => SUFFIX.to_vec(),
            Self::Usage => USAGE.to_vec(),
            Self::Version(Version::Long) => profile::VERSION_LONG.to_vec(),
            Self::Version(Version::Short) => profile::VERSION_SHORT.to_vec(),
            Self::Main(comment) | Self::Config(comment) => comment.line().into_bytes(),
        }
    }
    // Source stays in the supervisor. Only the bounded replacement span needs
    // a write-only worker projection; keep the same 4 KiB file limit.
    pub fn span(self, input: &[u8]) -> Option<std::ops::Range<usize>> {
        match self {
            Self::Note => {
                (input.len() <= MAX_BYTES - SUFFIX.len()).then_some(input.len()..input.len())
            }
            Self::Version(_) => {
                const SOURCE: &str = include_str!("main.rs");
                const ANCHOR: &str = "\n    let op = args.next().ok_or_else(usage)?;\n";
                if input != SOURCE.as_bytes() || SOURCE.matches(ANCHOR).count() != 1 {
                    return None;
                }
                let start = SOURCE.find(ANCHOR)? + ANCHOR.len();
                Some(start..start)
            }
            Self::Main(_) | Self::Config(_) => {
                // A literal anchor alone might be inside a raw string, macro or block comment.
                let (source, anchor) = if matches!(self, Self::Main(_)) {
                    (include_str!("main.rs"), "\nfn main() -> ExitCode {\n")
                } else {
                    (
                        include_str!("config.rs"),
                        "\npub fn validate_root(root: &Path) -> io::Result<()> {\n",
                    )
                };
                if input != source.as_bytes()
                    || source.contains("// Workbench:")
                    || source.matches(anchor).count() != 1
                {
                    return None;
                }
                let start = source.find(anchor)? + 1;
                Some(start..start)
            }
            Self::Usage => {
                const ANCHOR: &str = "usage: raosd serve|status|stop|list PRIVATE_DIR";
                if input.len() > 1 << 20 {
                    return None;
                }
                let text = std::str::from_utf8(input).ok()?;
                let mut hits = text.match_indices(ANCHOR);
                let (start, _) = hits.next()?;
                (hits.next().is_none() && !text.contains("Rusty Agent OS Workbench"))
                    .then_some(start..start + ANCHOR.len())
            }
        }
    }
}
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::os::unix::process::CommandExt;
use std::process::{Child, Command, Stdio};

unsafe extern "C" {
    fn memfd_create(name: *const std::ffi::c_char, flags: u32) -> i32;
    fn fcntl(fd: i32, cmd: i32, ...) -> i32;
    fn prctl(option: i32, ...) -> i32;
    fn syscall(number: i64, ...) -> i64;
    safe fn getppid() -> i32;
}

// A one-file revision projection. Never open a path from a request, even
// beneath a trusted root. Pre-size and seal before handing out write access.
fn copy(input: &[u8], size: usize) -> io::Result<(File, File)> {
    // SAFETY: constant C string, MFD_CLOEXEC | MFD_ALLOW_SEALING. A successful
    // call returns a new owned descriptor, transferred to File exactly once.
    let fd = unsafe { memfd_create(c"note".as_ptr(), 3) };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    let mut file = unsafe { File::from_raw_fd(fd) };
    file.write_all(input)?;
    file.set_len((input.len() + size) as u64)?;
    const SEALS: i32 = 1 | 2 | 4; // SEAL | SHRINK | GROW
    // SAFETY: fcntl on a live descriptor, F_ADD_SEALS followed by F_GET_SEALS.
    if unsafe { fcntl(fd, 1033, SEALS) != 0 || fcntl(fd, 1034) != SEALS } {
        return Err(io::Error::other("unsealed copy"));
    }
    let mut output = OpenOptions::new()
        .write(true)
        .open(crate::import::handle(&file))?;
    output.seek(SeekFrom::Start(input.len() as u64))?;
    Ok((file, output))
}

struct Worker(Child);
impl Worker {
    fn stop(&mut self, result: Outcome) -> Outcome {
        // SIGKILL may race a natural exit. Only wait confirms containment.
        let _ = self.0.kill();
        if self.0.wait().is_ok() {
            result
        } else {
            Outcome::Unknown
        }
    }
}
impl Drop for Worker {
    fn drop(&mut self) {
        // Also cover early return and unwinding in trusted controller code.
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn spawn(install: &Path, output: File) -> io::Result<Worker> {
    crate::config::validate_root(install)?;
    // Pin the service-installed, trusted helper without opening devices.
    const PIN: i32 = 0o10000000 | 0o400000; // O_PATH | O_NOFOLLOW
    let helper = OpenOptions::new()
        .read(true)
        .custom_flags(PIN)
        .open(install.join("raos-edit"))?;
    let meta = helper.metadata()?;
    if !meta.is_file()
        || meta.uid() != install.metadata()?.uid()
        || meta.nlink() != 1
        || meta.mode() & 0o7022 != 0
        || meta.mode() & 0o100 == 0
    {
        return Err(io::Error::other("untrusted worker"));
    }
    let mut cmd = Command::new(crate::import::handle(&helper));
    cmd.env_clear()
        .current_dir("/")
        .stdin(Stdio::piped())
        .stdout(output)
        .stderr(Stdio::piped());
    let parent = std::process::id() as i32;
    // SAFETY: pre_exec uses only raw Linux operations, no locks or allocation.
    // Mark non-stdio descriptors CLOEXEC (including Rust's exec error pipe);
    // the pinned executable is still resolvable during execve. Arm parent
    // death before checking for the race between fork and prctl.
    unsafe {
        cmd.pre_exec(move || {
            const PR_SET_NO_NEW_PRIVS: i32 = 38;
            const PR_SET_PDEATHSIG: i32 = 1;
            const CLOSE_RANGE_CLOEXEC: u32 = 4;
            if prctl(PR_SET_NO_NEW_PRIVS, 1usize, 0usize, 0usize, 0usize) != 0
                || prctl(PR_SET_PDEATHSIG, 9usize, 0usize, 0usize, 0usize) != 0
                || getppid() != parent
                || syscall(436, 3u32, u32::MAX, CLOSE_RANGE_CLOEXEC) != 0
            {
                return Err(io::Error::from_raw_os_error(1));
            }
            Ok(())
        });
    }
    Ok(Worker(cmd.spawn()?))
}

fn nonblocking(child: &Worker) -> io::Result<()> {
    let ready = child.0.stderr.as_ref().unwrap();
    // SAFETY: F_SETFL O_NONBLOCK on the parent's readiness pipe only.
    if unsafe { fcntl(ready.as_raw_fd(), 4, 0o4000i32) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

/// Execute a previously authorized plan on copied values. The
/// caller owns admission, protected host headroom, live checks and publication;
/// `Edited` alone is not run success. See docs/workbench/execution.md.
pub(crate) fn execute(
    edit: Edit,
    inputs: &[Vec<u8>],
    wall: Duration,
    check: impl FnMut(Phase) -> Option<Stop>,
) -> Outcome {
    let Ok(exe) = std::env::current_exe() else {
        return Outcome::Unavailable;
    };
    let Some(install) = exe.parent() else {
        return Outcome::Unavailable;
    };
    execute_edit(install, edit, inputs, wall, check)
}

#[cfg(test)]
fn execute_in(
    install: &Path,
    tool: &str,
    target: &str,
    input: &[u8],
    wall: Duration,
    check: impl FnMut(Phase) -> Option<Stop>,
) -> Outcome {
    let Some(edit) = Edit::parse(tool) else {
        return Outcome::Denied;
    };
    if !matches!(edit.changes().as_slice(), [change] if change.target() == target) {
        return Outcome::Denied;
    }
    execute_edit(install, edit, &[input.to_vec()], wall, check)
}

fn execute_edit(
    install: &Path,
    edit: Edit,
    inputs: &[Vec<u8>],
    wall: Duration,
    mut check: impl FnMut(Phase) -> Option<Stop>,
) -> Outcome {
    let changes = edit.changes();
    if inputs.is_empty()
        || changes.len() != inputs.len()
        || !(Duration::from_millis(1)..=Duration::from_secs(5)).contains(&wall)
    {
        return Outcome::Denied;
    }
    let mut spans = Vec::new();
    let mut replacement = Vec::new();
    for (change, input) in changes.iter().zip(inputs) {
        let Some(span) = change.span(input) else {
            return Outcome::Denied;
        };
        let start = replacement.len();
        replacement.extend(change.replacement());
        spans.push((span, start..replacement.len()));
    }
    if !cfg!(all(
        target_os = "linux",
        target_arch = "x86_64",
        target_pointer_width = "64"
    )) {
        return Outcome::Unavailable;
    }
    // One dedicated service per host. Never queue inside this adapter; an
    // uncertain exit or a poisoned lock permanently closes this instance.
    use std::sync::{Mutex, TryLockError};
    static QUARANTINED: Mutex<bool> = Mutex::new(false);
    let mut slot = match QUARANTINED.try_lock() {
        Ok(slot) if !*slot => slot,
        Err(TryLockError::WouldBlock) => return Outcome::Busy,
        _ => return Outcome::Unavailable,
    };
    let (prefix, dispatch) = match edit {
        Edit::Note => (inputs[0].as_slice(), b'G'),
        Edit::Usage => (&[][..], b'U'),
        Edit::Version(Some(Version::Long)) => (&[][..], b'V'),
        Edit::Version(Some(Version::Short)) => (&[][..], b'v'),
        Edit::Version(None) => return Outcome::Denied,
        Edit::Comment(_) | Edit::Pair(_) => (&[][..], b'C'),
    };
    // One projection and one exact readback check, even for two spans.
    let result = supervise(
        install,
        prefix,
        &replacement,
        dispatch,
        wall,
        &mut check,
        |bytes| {
            inputs
                .iter()
                .zip(spans)
                .map(|(input, (span, range))| {
                    [&input[..span.start], &bytes[range], &input[span.end..]].concat()
                })
                .collect()
        },
    );
    *slot = result == Outcome::Unknown;
    result
}

fn supervise(
    install: &Path,
    input: &[u8],
    replacement: &[u8],
    dispatch: u8,
    wall: Duration,
    check: &mut impl FnMut(Phase) -> Option<Stop>,
    assemble: impl FnOnce(&[u8]) -> Vec<Vec<u8>>,
) -> Outcome {
    let deadline = Instant::now() + wall;
    let mut stop = |phase| {
        let requested = check(phase);
        match requested {
            Some(Stop::ControlLost | Stop::Revoked | Stop::Expired) => requested,
            _ if Instant::now() >= deadline => Some(Stop::TimedOut),
            _ => requested,
        }
    };
    match stop(Phase::Preparing) {
        Some(Stop::ControlLost) => return Outcome::Unavailable,
        Some(cause) => return Outcome::Stopped(cause),
        None => (),
    }
    let Ok((mut file, output)) = copy(input, replacement.len()) else {
        return Outcome::Unavailable;
    };
    let Ok(mut worker) = spawn(install, output) else {
        return Outcome::Unavailable;
    };
    if nonblocking(&worker).is_err() {
        return worker.stop(Outcome::Unavailable);
    }
    let mut phase = Phase::Preparing;
    loop {
        if phase == Phase::Preparing {
            let mut byte = [0u8];
            match worker.0.stderr.as_mut().unwrap().read(&mut byte) {
                Ok(1) if byte == *b"R" => phase = Phase::Ready,
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => (),
                _ => return worker.stop(Outcome::Unavailable),
            }
        }
        if let Some(cause) = stop(phase) {
            return worker.stop(Outcome::Stopped(cause));
        }
        if phase == Phase::Ready {
            let mut message = vec![dispatch];
            if dispatch == b'C' {
                message.extend_from_slice(replacement);
            }
            if worker.0.stdin.take().unwrap().write_all(&message).is_err() {
                return worker.stop(Outcome::Unavailable);
            }
            phase = Phase::Running;
            continue;
        }
        match worker.0.try_wait() {
            Ok(Some(status)) if phase == Phase::Running && status.success() => break,
            Ok(Some(_)) if phase == Phase::Preparing => return Outcome::Unavailable,
            Ok(Some(_)) => return Outcome::Failed,
            Ok(None) => std::thread::sleep(
                Duration::from_millis(5).min(deadline.saturating_duration_since(Instant::now())),
            ),
            Err(_) => return Outcome::Unknown,
        }
    }
    let mut result = Vec::new();
    if file.rewind().is_err()
        || file
            .take(MAX_BYTES as u64)
            .read_to_end(&mut result)
            .is_err()
        || result.strip_suffix(replacement) != Some(input)
    {
        return Outcome::Failed;
    }
    if let Some(cause) = stop(phase) {
        return Outcome::Stopped(cause);
    }
    Outcome::Edited(assemble(&result[input.len()..]))
}
