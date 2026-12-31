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
    Edited(Vec<u8>),
}

mod profile;
use profile::{MAX_BYTES, SUFFIX};

pub(crate) fn fits(input: &[u8]) -> bool {
    input.len() <= MAX_BYTES - SUFFIX.len()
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
fn copy(input: &[u8]) -> io::Result<(File, File)> {
    // SAFETY: constant C string, MFD_CLOEXEC | MFD_ALLOW_SEALING. A successful
    // call returns a new owned descriptor, transferred to File exactly once.
    let fd = unsafe { memfd_create(c"note".as_ptr(), 3) };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    let mut file = unsafe { File::from_raw_fd(fd) };
    file.write_all(input)?;
    file.write_all(&[0; SUFFIX.len()])?;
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

/// Execute a previously authorized plan on one copied `note` value. The
/// caller owns admission, protected host headroom, live checks and publication;
/// `Edited` alone is not run success. See docs/workbench/execution.md.
pub(crate) fn execute(
    tool: &str,
    target: &str,
    input: &[u8],
    wall: Duration,
    check: impl FnMut(Phase) -> Option<Stop>,
) -> Outcome {
    let Ok(exe) = std::env::current_exe() else {
        return Outcome::Unavailable;
    };
    let Some(install) = exe.parent() else {
        return Outcome::Unavailable;
    };
    execute_in(install, tool, target, input, wall, check)
}

fn execute_in(
    install: &Path,
    tool: &str,
    target: &str,
    input: &[u8],
    wall: Duration,
    mut check: impl FnMut(Phase) -> Option<Stop>,
) -> Outcome {
    if tool != "edit-note"
        || target != "note"
        || !fits(input)
        || !(Duration::from_millis(1)..=Duration::from_secs(5)).contains(&wall)
    {
        return Outcome::Denied;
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
    let result = supervise(install, input, wall, &mut check);
    *slot = result == Outcome::Unknown;
    result
}

fn supervise(
    install: &Path,
    input: &[u8],
    wall: Duration,
    check: &mut impl FnMut(Phase) -> Option<Stop>,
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
    let Ok((mut file, output)) = copy(input) else {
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
            if worker.0.stdin.take().unwrap().write_all(b"G").is_err() {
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
        || result.strip_suffix(SUFFIX) != Some(input)
    {
        return Outcome::Failed;
    }
    if let Some(cause) = stop(phase) {
        return Outcome::Stopped(cause);
    }
    Outcome::Edited(result)
}
