//! Compare two complete images, never the mutable working copy.
use super::{PATH_BUDGET, corrupt};
use crate::import::{MAX_BYTES, MAX_DEPTH, MAX_ENTRIES};
use std::collections::{BTreeMap, HashMap};
use std::fmt::Write;
use std::io::{self, Read};

// Intern both trees together, bottom up. Equality checks the actual bytes,
// names, child identities and modes, not just a digest or a timestamp.
#[derive(Eq, PartialEq, Hash)]
enum Content {
    File(Vec<u8>),
    Directory(BTreeMap<Vec<u8>, usize>),
}
type Objects = HashMap<(u16, Content), usize>;
struct Entry {
    mode: u16,
    object: usize,
}
type Tree = BTreeMap<String, Entry>;

struct Decoder<'a, R> {
    input: R,
    objects: &'a mut Objects,
    tree: Tree,
    paths: usize,
    bytes: usize,
    entries: usize,
}

impl<R: Read> Decoder<'_, R> {
    fn read<const N: usize>(&mut self) -> io::Result<[u8; N]> {
        let mut data = [0; N];
        self.input.read_exact(&mut data)?;
        Ok(data)
    }

    fn node(&mut self, tag: u8, parent: &str, depth: usize) -> io::Result<(Vec<u8>, usize)> {
        self.entries += 1;
        if depth > MAX_DEPTH || self.entries > MAX_ENTRIES {
            return Err(corrupt());
        }
        let mode = u16::from_le_bytes(self.read()?);
        let mut name = vec![0; self.read::<1>()?[0] as usize];
        self.input.read_exact(&mut name)?;
        if mode & !0o755 != 0
            || (depth == 0) != name.is_empty()
            || name.contains(&0)
            || name.contains(&b'/')
            || name == b"."
            || name == b".."
        {
            return Err(corrupt());
        }
        let mut path = parent.to_owned();
        for &c in &name {
            if c.is_ascii_alphanumeric() || b"-._".contains(&c) {
                path.push(c as char);
            } else {
                write!(path, "%{c:02X}").unwrap();
            }
        }
        self.paths = self.paths.checked_sub(path.len() + 1).ok_or_else(corrupt)?;
        let content = match tag {
            b'D' => {
                if depth != 0 {
                    path.push('/');
                }
                let mut children = BTreeMap::new();
                loop {
                    let [kind] = self.read()?;
                    if kind == b'E' {
                        break;
                    }
                    let (name, id) = self.node(kind, &path, depth + 1)?;
                    if children.insert(name, id).is_some() {
                        return Err(corrupt());
                    }
                }
                Content::Directory(children)
            }
            b'F' if depth != 0 => {
                let size = u32::from_le_bytes(self.read()?) as usize;
                self.bytes = self.bytes.checked_sub(size).ok_or_else(corrupt)?;
                let mut data = vec![0; size];
                self.input.read_exact(&mut data)?;
                Content::File(data)
            }
            _ => return Err(corrupt()),
        };
        let next = self.objects.len();
        let object = *self.objects.entry((mode, content)).or_insert(next);
        if depth != 0 {
            self.tree.insert(path, Entry { mode, object });
        }
        Ok((name, object))
    }
}

fn decode(input: impl Read, objects: &mut Objects) -> io::Result<Tree> {
    let mut decoder = Decoder {
        input,
        objects,
        tree: Tree::new(),
        paths: PATH_BUDGET * 3,
        bytes: MAX_BYTES,
        entries: 0,
    };
    let [root] = decoder.read()?;
    decoder.node(root, "", 0)?;
    if decoder.input.read(&mut [0])? != 0 {
        return Err(corrupt());
    }
    Ok(decoder.tree)
}

// Only pair a unique loss with a unique gain. Duplicates don't identify a move.
fn unique<'a>(tree: &'a Tree, other: &Tree) -> HashMap<usize, Option<&'a str>> {
    let mut paths = HashMap::new();
    for (path, entry) in tree {
        if !other.contains_key(path) {
            paths
                .entry(entry.object)
                .and_modify(|p| *p = None)
                .or_insert(Some(path.as_str()));
        }
    }
    paths
}

pub(super) fn compare(a: impl Read, b: impl Read) -> io::Result<String> {
    let mut objects = Objects::new();
    let before = decode(a, &mut objects)?;
    let after = decode(b, &mut objects)?;
    let lost = unique(&before, &after);
    let gained = unique(&after, &before);
    let mut out = String::new();
    for (tree, other, action) in [(&before, &after, 'D'), (&after, &before, 'A')] {
        // Sorted paths keep a moved directory's descendants contiguous.
        let mut moved = None;
        for (path, entry) in tree {
            if moved.is_some_and(|prefix: &str| path.starts_with(prefix)) {
                continue;
            }
            if let Some(peer) = other.get(path) {
                if action == 'D'
                    && (entry.mode != peer.mode
                        || (!path.ends_with('/') && entry.object != peer.object))
                {
                    writeln!(out, "M {path}").unwrap();
                }
            } else if let (Some(Some(old)), Some(Some(new))) =
                (lost.get(&entry.object), gained.get(&entry.object))
            {
                if action == 'D' {
                    writeln!(out, "R {old} {new}").unwrap();
                }
                if path.ends_with('/') {
                    moved = Some(path.as_str());
                }
            } else {
                writeln!(out, "{action} {path}").unwrap();
            }
        }
    }
    out.push_str("ok\n");
    Ok(out)
}
