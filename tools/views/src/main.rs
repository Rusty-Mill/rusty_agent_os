//! Trusted Linux guest supervisor. Never invoked on the host.
#![forbid(unsafe_code)]

use rusty_fuse_linux::{mount_ro, DirectMount, MountError, MountOptions, Mounter};
use rusty_fuse_passthrough::PassthroughFs;
use rusty_libc::mount::{MS_NODEV, MS_NOSUID, MS_RDONLY};
use rusty_libc::{fd, mount::mount, process};
use std::ffi::CString;
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Write},
    os::{fd::AsRawFd, unix::fs::MetadataExt},
    path::Path,
    sync::Arc,
    time::{Duration, Instant},
};

#[derive(Debug, PartialEq, Eq)]
struct View {
    id: u32,
    backing: &'static str,
    point: &'static str,
}

fn select(args: &[String]) -> Option<View> {
    let [slot] = args else { return None };
    match slot.as_str() {
        "a" => Some(View {
            id: 1001,
            backing: "/backing/a",
            point: "/views/a",
        }),
        "b" => Some(View {
            id: 1002,
            backing: "/backing/b",
            point: "/views/b",
        }),
        _ => None,
    }
}

fn options(id: u32, fd: i32) -> (u64, CString) {
    // Linux UAPI; not exported by rusty_libc.
    const MS_NOEXEC: u64 = 8;
    let data = CString::new(format!("fd={fd},rootmode=40000,user_id={id},group_id={id}"))
        .expect("numeric fields cannot contain NUL");
    (MS_RDONLY | MS_NODEV | MS_NOSUID | MS_NOEXEC, data)
}

impl Mounter for View {
    fn mount(&self, point: &Path, opts: MountOptions) -> Result<File, MountError> {
        if !opts.read_only || point != Path::new(self.point) {
            return Err(MountError::Path(io::ErrorKind::PermissionDenied.into()));
        }
        let target = CString::new(self.point).expect("fixed mount path");
        let device = OpenOptions::new()
            .read(true)
            .write(true)
            .open("/dev/fuse")
            .map_err(MountError::Device)?;
        let (flags, data) = options(self.id, device.as_raw_fd());
        mount(
            Some(c"rusty_fuse"),
            &target,
            Some(c"fuse.rusty_fuse"),
            flags,
            Some(&data),
        )
        .map_err(|errno| MountError::Sys {
            what: "mount",
            errno,
        })?;
        Ok(device)
    }

    fn unmount(&self, point: &Path) -> Result<(), MountError> {
        // Strict umount2(0), never lazy detach: open handles must fail the gate.
        DirectMount.unmount(point)
    }
}

type ResultBox = Result<(), Box<dyn std::error::Error>>;

// One trusted control pipe; a partial command never extends the deadline.
type Cause = Result<&'static str, Box<dyn std::error::Error>>;

fn wait(input: i32, deadline: Instant) -> Cause {
    let mut fds = [fd::PollFd::new(input, fd::POLLIN)];
    for &expected in b"REVOKE\n" {
        let ms = deadline
            .saturating_duration_since(Instant::now())
            .as_millis() as i32;
        if ms == 0 || fd::poll(&mut fds, ms)? == 0 {
            return Ok("deadline");
        }
        let mut byte = [0];
        if fd::read(input, &mut byte)? == 0 {
            return Ok("owner_eof");
        }
        if byte[0] != expected {
            return Err("invalid revoke command".into());
        }
    }
    Ok("revoke")
}

fn supervise(
    input: i32,
    out: &mut impl Write,
    limit: Duration,
    unmount: impl FnOnce() -> Result<(), MountError>,
) -> ResultBox {
    let deadline = Instant::now() + limit;
    let control = (|| -> Cause {
        out.write_all(b"READY\n")?;
        out.flush()?;
        wait(input, deadline)
    })();
    // Even on control failure, attempt a strict unmount. On EBUSY exit
    // nonzero, closing the FUSE connection; the host must destroy the VM.
    unmount()?;
    writeln!(out, "UNMOUNTED {}", control?)?;
    out.flush()?;
    Ok(())
}

fn trusted(uid: u32, mode: u32) -> bool {
    uid == 0 && mode & 0o170000 == 0o040000 && mode & 0o022 == 0
}

fn directory(path: &str) -> io::Result<u32> {
    let meta = fs::symlink_metadata(path)?;
    if !trusted(meta.uid(), meta.mode()) {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    Ok(meta.mode())
}

fn main() -> ResultBox {
    if process::getuid() != 0 || process::geteuid() != 0 {
        return Err("guest root required".into());
    }
    let args = std::env::args_os()
        .skip(1)
        .take(2)
        .map(|s| s.into_string())
        .collect::<Result<Vec<_>, _>>()
        .map_err(|_| "invalid slot")?;
    let view = select(&args).ok_or("usage: /guard/raos-view a|b")?;
    // The trusted guest image supplies an immutable tree. Require a private
    // directory on the direct path, independently of FUSE's identity check.
    let parent = directory("/backing")?;
    let slot = directory(view.backing)?;
    if parent & 0o077 != 0 && slot & 0o077 != 0 {
        return Err("backing is not private".into());
    }
    directory("/views")?;
    directory(view.point)?;
    if fs::read_dir(view.point)?.next().is_some() {
        return Err("mount point not empty".into());
    }
    let fs = PassthroughFs::new(view.backing)
        .map_err(|e: rusty_fuse::Errno| format!("backing: {e:?}"))?;
    let mounted = mount_ro(Arc::new(fs), Path::new(view.point), view)?;
    supervise(0, &mut io::stdout().lock(), Duration::from_secs(60), || {
        mounted.unmount()
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::net::UnixStream;

    #[test]
    fn only_root_owned_non_writable_by_others() {
        assert!(trusted(0, 0o40755));
        assert!(trusted(0, 0o40700));
        assert!(!trusted(1001, 0o40700));
        assert!(!trusted(0, 0o40775));
        assert!(!trusted(0, 0o40707));
        assert!(!trusted(0, 0o120777));
    }

    #[test]
    fn command_eof_and_stalled_partial_line_revoke() {
        for bytes in [b"REVOKE\n".as_slice(), b"", b"REV", b"REVOKE\r\n"] {
            let (reader, mut writer) = UnixStream::pair().unwrap();
            writer.write_all(bytes).unwrap();
            if bytes.is_empty() {
                writer.shutdown(std::net::Shutdown::Write).unwrap();
            }
            let mut output = Vec::new();
            let mut revoked = false;
            let start = Instant::now();
            let result = supervise(
                reader.as_raw_fd(),
                &mut output,
                Duration::from_millis(100),
                || {
                    revoked = true;
                    Ok(())
                },
            );
            assert!(revoked);
            if bytes == b"REV" {
                assert!(start.elapsed() >= Duration::from_millis(90));
            }
            if bytes == b"REVOKE\r\n" {
                assert!(result.is_err());
                assert_eq!(output, b"READY\n");
            } else {
                result.unwrap();
                let cause = match bytes {
                    b"REV" => "deadline",
                    b"" => "owner_eof",
                    _ => "revoke",
                };
                assert_eq!(output, format!("READY\nUNMOUNTED {cause}\n").as_bytes());
            }
        }
    }

    #[test]
    fn busy_never_acknowledges() {
        let (reader, mut writer) = UnixStream::pair().unwrap();
        writer.write_all(b"REVOKE\n").unwrap();
        let mut output = Vec::new();
        assert!(supervise(
            reader.as_raw_fd(),
            &mut output,
            Duration::from_secs(1),
            || Err(MountError::Sys {
                what: "umount2",
                errno: rusty_libc::Errno(16)
            })
        )
        .is_err());
        assert_eq!(output, b"READY\n");
    }

    #[test]
    fn mount_restricts_one_identity_and_denies_execution() {
        let (flags, data) = options(1002, 9);
        assert_eq!(flags, MS_RDONLY | MS_NOSUID | MS_NODEV | 8);
        assert_eq!(
            data.as_bytes(),
            b"fd=9,rootmode=40000,user_id=1002,group_id=1002"
        );
    }

    #[test]
    fn only_two_fixed_views() {
        for (slot, id) in [("a", 1001), ("b", 1002)] {
            let v = select(&[slot.to_owned()]).unwrap();
            assert_eq!(v.id, id);
            assert_eq!(v.backing, format!("/backing/{slot}"));
            assert_eq!(v.point, format!("/views/{slot}"));
        }
        assert!(select(&[]).is_none());
        assert!(select(&["a".into(), "b".into()]).is_none());
        for bad in ["", "A", "../a", "b/", "c"] {
            assert!(select(&[bad.into()]).is_none());
        }
    }
}
