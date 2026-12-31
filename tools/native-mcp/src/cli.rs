use rusty_libc::{
    fd::{O_NOFOLLOW, O_NONBLOCK},
    process::geteuid,
};
use std::{
    fs::OpenOptions,
    io::{Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::PathBuf,
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant},
};

pub struct Agent {
    binary: PathBuf,
    root: PathBuf,
    key: String,
}

pub fn hex(s: &str, n: usize) -> bool {
    s.len() == n
        && s.bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

impl Agent {
    pub fn load() -> Option<Self> {
        let [binary, root, path]: [PathBuf; 3] = std::env::args_os()
            .skip(1)
            .map(PathBuf::from)
            .collect::<Vec<_>>()
            .try_into()
            .ok()?;
        if !binary.is_absolute() || !root.is_absolute() || !path.is_absolute() {
            return None;
        }
        let file = OpenOptions::new()
            .read(true)
            .custom_flags(O_NOFOLLOW | O_NONBLOCK)
            .open(path)
            .ok()?;
        let stat = file.metadata().ok()?;
        if !stat.is_file() || stat.uid() != geteuid() || stat.mode() & 0o077 != 0 {
            return None;
        }
        let mut key = String::new();
        file.take(66).read_to_string(&mut key).ok()?;
        if !hex(key.strip_suffix('\n')?, 64) {
            return None;
        }
        Some(Self { binary, root, key })
    }

    pub fn scope(&self) -> Option<(String, String)> {
        let text = self.cli("scope", &[])?;
        let fields = text
            .strip_suffix('\n')
            .unwrap_or(&text)
            .split(' ')
            .collect::<Vec<_>>();
        let ["scope", ws, head, profile] = fields[..] else {
            return None;
        };
        if !hex(ws, 32)
            || !hex(head, 32)
            || !matches!(
                profile,
                "edit-note" | "edit-usage" | "edit-comment" | "edit-pair" | "edit-version"
            )
        {
            return None;
        }
        Some((profile.to_owned(), text))
    }

    pub fn cli(&self, op: &str, args: &[String]) -> Option<String> {
        const MAX: u64 = 1024 * 1024;
        let mut child = Command::new(&self.binary)
            .arg(op)
            .arg(&self.root)
            .args(args)
            .env_clear()
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .ok()?;
        let output = (|| {
            child.stdin.take()?.write_all(self.key.as_bytes()).ok()?;
            let pipe = child.stdout.take()?;
            let reader = thread::Builder::new()
                .spawn(move || {
                    let mut text = String::new();
                    let n = pipe.take(MAX + 1).read_to_string(&mut text).ok()?;
                    (n as u64 <= MAX).then_some(text)
                })
                .ok()?;
            let start = Instant::now();
            loop {
                if let Some(status) = child.try_wait().ok()? {
                    if !status.success() {
                        return None;
                    }
                    if reader.is_finished() {
                        return reader.join().ok()?;
                    }
                }
                if start.elapsed() >= Duration::from_secs(10) {
                    return None;
                }
                thread::sleep(Duration::from_millis(2));
            }
        })();
        if output.is_none() {
            let _ = child.kill();
            let _ = child.wait();
        }
        output.filter(|s| !s.contains(self.key.trim_end()))
    }
}
