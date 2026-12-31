//! Offline review only. All filesystem arguments belong to the owner.
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    io::{self, Read, Write},
    os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt},
    path::{Component, Path, PathBuf},
};
type Tree = BTreeMap<String, String>;

fn check(ok: bool) -> io::Result<()> {
    if ok {
        Ok(())
    } else {
        Err(io::Error::other("invalid input"))
    }
}

fn read(path: &Path, limit: usize) -> io::Result<String> {
    let meta = fs::symlink_metadata(path)?;
    check(meta.is_file() && meta.nlink() == 1 && meta.len() <= limit as u64)?;
    let mut text = String::new();
    fs::File::open(path)?
        .take(limit as u64 + 1)
        .read_to_string(&mut text)?;
    check(text.len() <= limit && !text.contains('\0'))?;
    Ok(text)
}

// The owner must keep the inputs and output parent quiescent throughout.
fn checked(path: &Path) -> io::Result<PathBuf> {
    check(!path.as_os_str().is_empty())?;
    let mut current = env::current_dir()?;
    for part in path.components() {
        check(part != Component::ParentDir)?;
        current.push(part);
        check(!fs::symlink_metadata(&current)?.is_symlink())?;
    }
    Ok(current)
}

fn collect(dir: &Path, prefix: &str, tree: &mut Tree, budget: &mut usize) -> io::Result<()> {
    let before = tree.len();
    let mut seen = BTreeSet::new();
    for entry in fs::read_dir(dir)? {
        let e = entry?;
        let leaf = e
            .file_name()
            .into_string()
            .map_err(|_| io::Error::other("invalid name"))?;
        check(portable(&leaf) && seen.insert(leaf.to_ascii_lowercase()))?;
        let name = format!("{prefix}{leaf}");
        check(name.len() <= 256 && tree.len() < 256)?;
        if e.file_type()?.is_dir() {
            collect(&e.path(), &format!("{name}/"), tree, budget)?;
        } else {
            let text = read(&e.path(), (*budget).min(1 << 20))?;
            *budget -= text.len();
            tree.insert(name, text);
        }
    }
    check(tree.len() > before)
}

fn portable(name: &str) -> bool {
    let stem = name.split('.').next().unwrap().to_ascii_lowercase();
    !stem.is_empty()
        && name.len() <= 80
        && !name.ends_with('.')
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
        && !matches!(stem.as_str(), "con" | "prn" | "aux" | "nul")
        && !(stem.len() == 4
            && (stem.starts_with("com") || stem.starts_with("lpt"))
            && stem.as_bytes()[3].is_ascii_digit())
}

fn allowed(path: &str) -> bool {
    let Some(name) = path.strip_prefix("src/") else {
        return false;
    };
    portable(name)
        && name.ends_with(".rs")
        && !matches!(name.to_ascii_lowercase().as_str(), "build.rs" | "tests.rs")
}

fn number(s: &str) -> io::Result<usize> {
    check(s.bytes().all(|b| b.is_ascii_digit()) && (s == "0" || !s.starts_with('0')))?;
    s.parse().map_err(|_| io::Error::other("invalid length"))
}

fn parse(input: &str, allow: &[String]) -> io::Result<BTreeMap<String, (String, String)>> {
    check((1..=32).contains(&allow.len()) && allow.iter().all(|a| allowed(a)))?;
    let mut rest = input
        .strip_prefix("patchlab 1\n")
        .ok_or(io::Error::other("expected patchlab 1"))?;
    let mut records = BTreeMap::new();
    while !rest.is_empty() {
        let (header, payload) = rest
            .split_once('\n')
            .ok_or(io::Error::other("missing header"))?;
        check(header.len() <= 128)?;
        let fields: Vec<_> = header.split(' ').collect();
        let ["replace", path, m, n] = fields.as_slice() else {
            return Err(io::Error::other("invalid record"));
        };
        check(allow.iter().any(|a| a == path))?;
        let (old, tail) = payload
            .split_at_checked(number(m)?)
            .ok_or(io::Error::other("invalid preimage length"))?;
        let (new, next) = tail
            .split_at_checked(number(n)?)
            .ok_or(io::Error::other("invalid replacement length"))?;
        check(old != new)?;
        check(
            records
                .insert(path.to_string(), (old.into(), new.into()))
                .is_none(),
        )?;
        rest = next;
    }
    check(!records.is_empty())?;
    Ok(records)
}

/// One display-only hunk between the common line prefix and suffix.
fn review(out: &mut String, path: &str, old: &str, new: &str) {
    let a: Vec<_> = old.split_inclusive('\n').collect();
    let b: Vec<_> = new.split_inclusive('\n').collect();
    let start = a.iter().zip(&b).take_while(|(x, y)| x == y).count();
    let end = a[start..]
        .iter()
        .rev()
        .zip(b[start..].iter().rev())
        .take_while(|(x, y)| x == y)
        .count();
    out.push_str(&format!(
        "--- a/{path}\n+++ b/{path}\n@@ after {start} lines @@\n"
    ));
    for (sign, lines) in [('-', a), ('+', b)] {
        for line in &lines[start..lines.len() - end] {
            out.push(sign);
            for ch in line.chars() {
                match ch {
                    '\n' | ' '..='[' | ']'..='~' => out.push(ch),
                    _ => out.extend(ch.escape_default()),
                }
            }
            if !line.ends_with('\n') {
                out.push_str("\n\\ No newline at end of file\n");
            }
        }
    }
}

fn save(path: &Path, text: &str) -> io::Result<()> {
    fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)?
        .write_all(text.as_bytes())
}

/// Serialize publishers in one private parent; expose both outputs in one rename.
fn publish(out: &Path, tree: Tree, diff: &str) -> io::Result<()> {
    let stage = out.with_file_name(".patchlab-pending");
    check(stage != out)?;
    fs::DirBuilder::new().mode(0o700).create(&stage)?;
    let result = (|| {
        check(matches!(fs::symlink_metadata(out), Err(e) if e.kind() == io::ErrorKind::NotFound))?;
        save(&stage.join("review.diff"), diff)?;
        for (name, text) in tree {
            let file = stage.join("candidate").join(name);
            fs::DirBuilder::new()
                .recursive(true)
                .mode(0o700)
                .create(file.parent().unwrap())?;
            save(&file, &text)?;
        }
        fs::rename(&stage, out)
    })();
    if result.is_err() {
        let _ = fs::remove_dir_all(stage);
    }
    result
}

fn run() -> io::Result<()> {
    let args: Vec<_> = env::args().skip(1).collect();
    let [base, input, out, allow @ ..] = args.as_slice() else {
        return Err(io::Error::other("BASE PATCH OUTPUT ALLOW..."));
    };
    let base = checked(Path::new(base))?;
    let input = checked(Path::new(input))?;
    let out = Path::new(out);
    let leaf = out
        .file_name()
        .ok_or(io::Error::other("missing output name"))?;
    let parent = checked(
        out.parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new(".")),
    )?;
    check(
        !parent.starts_with(&base)
            && !input.starts_with(&base)
            && fs::metadata(&parent)?.mode() & 0o077 == 0,
    )?;
    let edits = parse(&read(&input, 1 << 20)?, allow)?;
    let mut tree = Tree::new();
    collect(&base, "", &mut tree, &mut (8 << 20))?;
    let mut unique = BTreeSet::new();
    check(
        allow
            .iter()
            .all(|path| tree.contains_key(path) && unique.insert(path)),
    )?;
    let mut diff = String::new();
    for (path, (old, new)) in edits {
        if tree.get(&path) != Some(&old) {
            return Err(io::Error::other(format!("preimage mismatch: {path}")));
        }
        review(&mut diff, &path, &old, &new);
        tree.insert(path, new);
    }
    publish(&parent.join(leaf), tree, &diff)
}

fn main() {
    if let Err(e) = run() {
        eprintln!("patchlab: {e}");
        std::process::exit(1)
    }
}
