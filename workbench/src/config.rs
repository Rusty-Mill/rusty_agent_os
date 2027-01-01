//! File and identity checks for a dedicated, trusted Linux service account.
use std::fs;
use std::io::{self, Read};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{FileTypeExt, MetadataExt};
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::time::Duration;

// Linux uid_t is unsigned int. Both calls are infallible and take no pointers.
unsafe extern "C" {
    safe fn getuid() -> u32;
    safe fn geteuid() -> u32;
}

fn check_account(uid: u32, effective: u32) -> io::Result<()> {
    if uid == 0 || uid != effective {
        return Err(io::Error::other(
            "use a dedicated non-root account, not setuid",
        ));
    }
    Ok(())
}

pub fn validate_root(root: &Path) -> io::Result<()> {
    let uid = getuid();
    check_account(uid, geteuid())?;
    if !root.is_absolute()
        || root
            .components()
            .any(|c| c == std::path::Component::ParentDir)
    {
        return Err(io::Error::other(
            "configuration: expected absolute directory without ..",
        ));
    }
    let mut path = std::path::PathBuf::new();
    for part in root.components() {
        path.push(part);
        let meta = fs::symlink_metadata(&path)
            .map_err(|e| io::Error::other(format!("configuration: directory: {e}")))?;
        // A sticky shared ancestor (e.g. /tmp) protects the next owned component.
        if !meta.is_dir()
            || (meta.uid() != uid && meta.uid() != 0)
            || (meta.mode() & 0o022 != 0 && meta.mode() & 0o1000 == 0)
        {
            return Err(io::Error::other(
                "configuration: untrusted directory component",
            ));
        }
        if path == root && (meta.uid() != uid || meta.mode() & 0o777 != 0o700) {
            return Err(io::Error::other(
                "configuration: directory must be owner-only (0700)",
            ));
        }
    }
    Ok(())
}

pub fn check_socket(path: &Path) -> io::Result<()> {
    let meta = fs::symlink_metadata(path)?;
    if !meta.file_type().is_socket()
        || meta.uid() != getuid()
        || meta.mode() & 0o777 != 0o600
        || meta.nlink() != 1
    {
        return Err(io::Error::other("untrusted management socket"));
    }
    Ok(())
}

// Linux SO_PEERCRED describes the listener on this connected socket, not
// whichever process happens to own the pathname when the client checks it.
#[repr(C)]
#[derive(Default)]
struct Credentials {
    pid: i32,
    uid: u32,
    gid: u32,
}

fn peer_matches(stream: &UnixStream, root: &Path) -> io::Result<bool> {
    const SOL_SOCKET: i32 = 1;
    const SO_PEERCRED: i32 = 17;
    unsafe extern "C" {
        fn getsockopt(fd: i32, level: i32, opt: i32, value: *mut Credentials, len: *mut u32)
        -> i32;
    }
    let mut peer = Credentials::default();
    let mut len = size_of::<Credentials>() as u32;
    // SAFETY: the connected stream stays open; both writable buffers have
    // the Linux ucred and socklen_t layouts, with the exact supplied size.
    let status = unsafe {
        getsockopt(
            stream.as_raw_fd(),
            SOL_SOCKET,
            SO_PEERCRED,
            &mut peer,
            &mut len,
        )
    };
    if status != 0
        || len as usize != size_of::<Credentials>()
        || peer.pid <= 0
        || peer.uid != getuid()
    {
        return Ok(false);
    }
    let process = Path::new("/proc").join(peer.pid.to_string());
    let same = |a: &fs::Metadata, b: &fs::Metadata| a.dev() == b.dev() && a.ino() == b.ino();
    if !same(
        &fs::metadata("/proc/self/exe")?,
        &fs::metadata(process.join("exe"))?,
    ) {
        return Ok(false);
    }
    // serve() holds the state directory open for its lifetime. A socket
    // moved from another live instance of this build must not receive a key.
    let state = fs::metadata(root)?;
    let pid = peer.pid.to_string();
    for entry in fs::read_dir(process.join("fd"))? {
        let entry = entry?;
        if !fs::metadata(entry.path()).is_ok_and(|file| same(&state, &file)) {
            continue;
        }
        let info = fs::read_to_string(process.join("fdinfo").join(entry.file_name()))?;
        if info.lines().any(|line| {
            let fields: Vec<_> = line.split_ascii_whitespace().collect();
            matches!(fields.as_slice(), ["lock:", _, "FLOCK", "ADVISORY", "WRITE", holder, _, "0", "EOF"] if *holder == pid)
        }) {
            return Ok(true);
        }
    }
    Ok(false)
}

pub fn check_peer(stream: &UnixStream, root: &Path) -> io::Result<()> {
    if peer_matches(stream, root).unwrap_or(false) {
        Ok(())
    } else {
        Err(io::Error::other("untrusted management peer"))
    }
}

pub fn timeout(root: &Path) -> io::Result<Duration> {
    let path = root.join("workbench.conf");
    let problem = |e| io::Error::other(format!("configuration: workbench.conf: {e}"));
    let meta = fs::symlink_metadata(&path).map_err(problem)?;
    if !meta.is_file()
        || meta.uid() != getuid()
        || meta.mode() & 0o777 != 0o600
        || meta.nlink() != 1
        || meta.len() > 64
    {
        return Err(io::Error::other(
            "configuration: workbench.conf must be a small, private regular file (0600)",
        ));
    }
    let mut data = String::new();
    fs::File::open(path)
        .map_err(problem)?
        .take(65)
        .read_to_string(&mut data)
        .map_err(problem)?;
    parse_timeout(&data)
}

fn parse_timeout(data: &str) -> io::Result<Duration> {
    let millis = data
        .strip_suffix('\n')
        .unwrap_or(data)
        .strip_prefix("request_timeout_ms=")
        .filter(|s| s.len() <= 4 && s.bytes().all(|c| c.is_ascii_digit()))
        .and_then(|s| s.parse().ok())
        .filter(|n| (100..=5000).contains(n))
        .ok_or_else(|| {
            io::Error::other("configuration: workbench.conf: expected request_timeout_ms=100..5000")
        })?;
    Ok(Duration::from_millis(millis))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reject_root_and_setuid_without_running_privileged() {
        assert!(check_account(1000, 1000).is_ok());
        for (real, effective) in [(0, 0), (1000, 0), (0, 1000), (1000, 1001)] {
            assert!(check_account(real, effective).is_err());
        }
    }

    #[test]
    fn timeout_bounds_are_inclusive_and_syntax_is_closed() {
        assert_eq!(
            parse_timeout("request_timeout_ms=100").unwrap(),
            Duration::from_millis(100)
        );
        assert_eq!(
            parse_timeout("request_timeout_ms=5000\n").unwrap(),
            Duration::from_secs(5)
        );
        for value in [
            "99",
            "5001",
            "+100",
            " 100",
            "1e3",
            "100\n\n",
            "100\nrequest_timeout_ms=100",
        ] {
            assert!(parse_timeout(&format!("request_timeout_ms={value}")).is_err());
        }
    }
}
