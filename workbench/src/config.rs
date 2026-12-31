//! File and identity checks for a dedicated, trusted Linux service account.
use std::fs;
use std::io::{self, Read};
use std::os::unix::fs::{FileTypeExt, MetadataExt};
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
