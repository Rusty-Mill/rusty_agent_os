//! Linux adapter for owner-staged, quiescent trees on a trusted local mount.
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{self, Read};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

fn invalid() -> io::Error {
    io::Error::other("unsafe or changing source")
}

// Resolve one directory entry at a time through the pinned parent. O_PATH
// obtains a handle without ever opening a device, FIFO or socket for I/O.
// O_NOFOLLOW makes a link itself the object inspected (and rejected).
fn pin(path: &Path) -> io::Result<File> {
    // These flag values are for the x86-64 Linux ABI only.
    if !cfg!(target_arch = "x86_64") {
        return Err(invalid());
    }
    const O_PATH: i32 = 0o10000000;
    const O_NOFOLLOW: i32 = 0o400000;
    OpenOptions::new()
        .read(true)
        .custom_flags(O_PATH | O_NOFOLLOW)
        .open(path)
}

fn handle(file: &File) -> PathBuf {
    PathBuf::from(format!("/proc/self/fd/{}", file.as_raw_fd()))
}

// st_dev alone would accept bind mounts of other trees on the same device.
fn mount(file: &File) -> io::Result<u64> {
    fs::read_to_string(format!("/proc/self/fdinfo/{}", file.as_raw_fd()))?
        .lines()
        .find_map(|line| line.strip_prefix("mnt_id:"))
        .and_then(|s| s.trim().parse().ok())
        .ok_or_else(invalid)
}

pub fn private_dir(path: &Path) -> io::Result<()> {
    fs::DirBuilder::new().mode(0o700).create(path)
}

pub fn private_file(path: &Path) -> io::Result<File> {
    OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)
}

pub struct Pending<'a> {
    source: &'a Source,
    entries: Vec<(File, Metadata)>,
    bytes: u64,
}

fn stamp(meta: &Metadata) -> (u64, u64, u64, i64, i64, i64, i64) {
    (
        meta.dev(),
        meta.ino(),
        meta.len(),
        meta.ctime(),
        meta.ctime_nsec(),
        meta.mtime(),
        meta.mtime_nsec(),
    )
}

impl Pending<'_> {
    fn copy(&mut self, source: File, dest: &Path, depth: usize) -> io::Result<()> {
        let before = source.metadata()?;
        if depth > 64
            || self.entries.len() + depth >= 8192
            || mount(&source)? != self.source.mount
            || before.uid() != self.source.uid
            || before.mode() & 0o022 != 0
        {
            return Err(invalid());
        }
        let path = handle(&source);
        if before.is_dir() {
            private_dir(dest)?;
            for entry in fs::read_dir(&path)? {
                let name = entry?.file_name();
                let child = pin(&path.join(&name))?;
                self.copy(child, &dest.join(name), depth + 1)?;
            }
            File::open(dest)?.sync_all()?;
        } else if depth > 0 && before.is_file() && before.nlink() == 1 {
            self.bytes = self.bytes.checked_sub(before.len()).ok_or_else(invalid)?;
            let mut input = File::open(path)?.take(before.len() + 1);
            let mut output = private_file(dest)?;
            if io::copy(&mut input, &mut output)? != before.len() {
                return Err(invalid());
            }
            output.sync_all()?;
        } else {
            return Err(invalid());
        }
        if stamp(&before) != stamp(&source.metadata()?) {
            return Err(invalid());
        }
        self.entries.push((source, before));
        Ok(())
    }

    pub fn check(&self) -> io::Result<()> {
        // A write to an early file does not change its parent's timestamps.
        // Retain the observed objects until commit; FD exhaustion fails closed.
        for (file, before) in &self.entries {
            if stamp(before) != stamp(&file.metadata()?) {
                return Err(invalid());
            }
        }
        self.source.check()
    }
}

pub struct Source {
    dir: File,
    path: PathBuf,
    mount: u64,
    uid: u32,
}

impl Source {
    pub fn register(root: &Path, path: PathBuf) -> io::Result<Self> {
        let dir = pin(&path)?;
        let mount = mount(&pin(root)?)?;
        let uid = root.metadata()?.uid();
        let source = Self {
            dir,
            path,
            mount,
            uid,
        };
        source.check()?;
        Ok(source)
    }

    pub fn check(&self) -> io::Result<()> {
        crate::config::validate_root(self.path.parent().ok_or_else(invalid)?)?;
        let current = pin(&self.path)?;
        let meta = current.metadata()?;
        if !meta.is_dir()
            || meta.uid() != self.uid
            || meta.mode() & 0o022 != 0
            || mount(&current)? != self.mount
            || mount(&self.dir)? != self.mount
            || self.dir.metadata()?.ino() != meta.ino()
        {
            return Err(invalid());
        }
        Ok(())
    }

    pub fn copy(&self, dest: &Path) -> io::Result<Pending<'_>> {
        let mut pending = Pending {
            source: self,
            entries: Vec::new(),
            bytes: 64 << 20,
        };
        pending.copy(self.dir.try_clone()?, dest, 0)?;
        Ok(pending)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recheck_already_copied_files_before_publication() -> io::Result<()> {
        let root = std::env::temp_dir().join(format!("raos-copy-{}", std::process::id()));
        private_dir(&root)?;
        let tree = root.join("sample");
        private_dir(&tree)?;
        let file = tree.join("data");
        private_file(&file)?.set_len(4)?;
        let source = Source::register(&root, tree)?;
        let staged = source.copy(&root.join("staged"))?;
        staged.check()?;
        fs::write(file, b"changed")?;
        let check = staged.check();
        fs::remove_dir_all(root)?;
        assert!(check.is_err());
        Ok(())
    }
}
