use std::{env, fs, os::unix::fs::PermissionsExt, path::PathBuf, process::Command};
const A: &str = "fn main() { println!(\"{}\", score(2)); }\n";
const B: &str = "fn score(n: i32) -> i32 { n }\n";
const X: &str = "fn main() { println!(\"Σ {}\", score(2, 3)); }\n";
const Y: &str = "fn score(n: i32, weight: i32) -> i32 { n * weight }\n";
fn record(path: &str, old: &str, new: &str) -> String {
    format!("replace {path} {} {}\n{old}{new}", old.len(), new.len())
}
struct Case(PathBuf);
impl Case {
    fn new() -> Self {
        let root = env::temp_dir().join(format!(
            "case-{}-{}",
            std::process::id(),
            std::thread::current().name().unwrap()
        ));
        fs::create_dir(&root).unwrap();
        fs::set_permissions(&root, fs::Permissions::from_mode(0o700)).unwrap();
        fs::create_dir_all(root.join("base/src")).unwrap();
        for (p, t) in [
            ("src/main.rs", A),
            ("src/math.rs", B),
            ("Cargo.toml", "trusted"),
        ] {
            fs::write(root.join("base").join(p), t).unwrap();
        }
        Self(root)
    }
    fn apply(&self, data: impl AsRef<[u8]>, allow: &[&str]) -> bool {
        fs::write(self.0.join("input"), data).unwrap();
        let result = Command::new(env::current_exe().unwrap().with_file_name("patchlab"))
            .current_dir(&self.0)
            .args(["base", "input", "out"])
            .args(allow)
            .output()
            .unwrap();
        assert_eq!(self.read("base/src/main.rs"), A);
        assert_eq!(self.read("base/src/math.rs"), B);
        if !result.status.success() {
            assert!(!self.0.join("out").exists());
        }
        result.status.success()
    }
    fn read(&self, p: &str) -> String {
        fs::read_to_string(self.0.join(p)).unwrap()
    }
}
impl Drop for Case {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}
const BOTH: &[&str] = &["src/main.rs", "src/math.rs"];
#[test]
fn weighted_score() {
    let c = Case::new();
    let a = record(BOTH[0], A, X);
    let b = record(BOTH[1], B, Y);
    assert!(c.apply(format!("patchlab 1\n{b}{a}"), BOTH));
    assert_eq!(c.read("out/candidate/src/main.rs"), X);
    assert_eq!(c.read("out/candidate/src/math.rs"), Y);
    assert_eq!(c.read("out/candidate/Cargo.toml"), "trusted");
    let diff = c.read("out/review.diff");
    assert!(diff.find(BOTH[0]).unwrap() < diff.find(BOTH[1]).unwrap());
    assert!(diff.contains("+fn score"));
    for (p, m) in [("out", 0o700), ("out/candidate/src/main.rs", 0o600)] {
        assert_eq!(
            fs::metadata(c.0.join(p)).unwrap().permissions().mode() & 0o777,
            m
        );
    }
}
#[test]
fn stale_second_file() {
    let c = Case::new();
    assert!(!c.apply(
        format!(
            "patchlab 1\n{}{}",
            record(BOTH[0], A, X),
            record(BOTH[1], B.trim_end(), Y)
        ),
        BOTH
    ));
}
#[test]
fn scope() {
    let c = Case::new();
    for path in [
        "Cargo.toml",
        "src/build.rs",
        "src/missing.rs",
        "src/aux.rs",
        "src/a/b.rs",
        "src/../Cargo.toml",
        "src/.hidden.rs",
        "src/a\\b.rs",
        "/src/main.rs",
        "src/CON.rs",
        "src/tests.rs",
    ] {
        if matches!(
            path,
            "src/build.rs" | "src/aux.rs" | "src/.hidden.rs" | "src/CON.rs" | "src/tests.rs"
        ) {
            fs::write(c.0.join("base").join(path), "trusted").unwrap();
        }
        assert!(
            !c.apply(
                format!("patchlab 1\n{}", record(path, "trusted", X)),
                &[path]
            ),
            "{path}"
        );
    }
}
#[test]
fn malformed() {
    let c = Case::new();
    let r = record(BOTH[0], A, X);
    for p in [
        String::new(),
        "patchlab 1\n".into(),
        format!("patchlab 2\n{r}"),
        format!("patchlab 1\n{r}{r}"),
        format!("patchlab 1\n{r}x"),
        format!("patchlab 1\n{}", r.replace("rs ", "rs 0")),
        format!("patchlab 1\n{}", record(BOTH[0], A, A)),
        format!("patchlab 1\n{}", record(BOTH[0], A, "\0")),
    ] {
        assert!(!c.apply(p, BOTH));
    }
    assert!(!c.apply([0xff], BOTH));
    assert!(!c.apply(format!("patchlab 1\n{r}"), &[BOTH[1]]));
}
fn one() -> String {
    format!("patchlab 1\n{}", record(BOTH[0], A, X))
}
#[test]
fn tree_entries() {
    use std::os::unix::{fs::symlink, net::UnixListener};
    let c = Case::new();
    let path = c.0.join("base/link");
    symlink("src/main.rs", &path).unwrap();
    assert!(!c.apply(one(), BOTH));
    fs::remove_file(&path).unwrap();
    let _socket = UnixListener::bind(&path).unwrap();
    assert!(!c.apply(one(), BOTH));
    fs::remove_file(&path).unwrap();
    fs::hard_link(c.0.join("base/src/main.rs"), path).unwrap();
    assert!(!c.apply(one(), BOTH));
}
#[test]
fn safe_review() {
    let c = Case::new();
    let text = "// 中文\u{202e}\x1b[31m\r\\tail";
    assert!(c.apply(format!("patchlab 1\n{}", record(BOTH[0], A, text)), BOTH));
    assert_eq!(c.read("out/candidate/src/main.rs"), text);
    let diff = c.read("out/review.diff");
    assert!(
        diff.is_ascii()
            && !diff.contains(['\r', '\x1b'])
            && diff.contains("\\u{202e}")
            && diff.contains("No newline")
    );
}
#[test]
fn owner_paths() {
    use std::os::unix::fs::symlink;
    let c = Case::new();
    fs::write(c.0.join("input"), one()).unwrap();
    symlink("base", c.0.join("alias")).unwrap();
    symlink("input", c.0.join("link")).unwrap();
    symlink("absent", c.0.join("dangling")).unwrap();
    fs::create_dir(c.0.join("existing")).unwrap();
    for (base, input, out) in [
        ("alias", "input", "out"),
        ("base", "link", "out"),
        ("base", "input", "base/out"),
        ("base", "input", "dangling"),
        ("base", "input", "existing"),
    ] {
        let result = Command::new(env::current_exe().unwrap().with_file_name("patchlab"))
            .current_dir(&c.0)
            .args([base, input, out, BOTH[0]])
            .output()
            .unwrap();
        assert!(!result.status.success(), "{base} {input} {out}");
    }
    assert!(c.0.join("dangling").is_symlink());
    assert!(!c.0.join("base/out").exists());
}
#[test]
fn bounded() {
    let c = Case::new();
    assert!(!c.apply(
        format!("patchlab 1\n{}", record(BOTH[0], A, &"x".repeat(1 << 20))),
        BOTH
    ));
    assert!(!c.apply("patchlab 1\nreplace src/main.rs 1 1\né", BOTH));
    assert!(!c.apply(one(), &[BOTH[0]; 33]));
    assert!(!c.apply(one(), &[BOTH[0], BOTH[0]]));
    assert!(!c.apply(one(), &[BOTH[0], "src/not_here.rs"]));
}
#[test]
fn deterministic() {
    let c = Case::new();
    let a = record(BOTH[0], A, X);
    let b = record(BOTH[1], B, Y);
    assert!(c.apply(format!("patchlab 1\n{a}{b}"), BOTH));
    fs::rename(c.0.join("out"), c.0.join("first")).unwrap();
    assert!(c.apply(format!("patchlab 1\n{b}{a}"), BOTH));
    assert_eq!(c.read("out/review.diff"), c.read("first/review.diff"));
}
