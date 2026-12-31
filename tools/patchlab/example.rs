//! Run from the repository root. Emit data only; do not compile the candidate.
use std::fs;

fn main() {
    let main = fs::read_to_string("workbench/src/main.rs").unwrap();
    let config = fs::read_to_string("workbench/src/config.rs").unwrap();
    let anchor = "    let op = args.next().ok_or_else(usage)?;\n";
    assert_eq!(main.matches(anchor).count(), 1);
    let revised = main.replace(
        anchor,
        &format!(
            "{anchor}{}",
            r#"    if op == "--version" && args.len() == 0 {
        println!("{}", config::version());
        return Ok(());
    }
"#
        ),
    );
    let extended = format!(
        "{config}{}",
        r#"
pub fn version() -> &'static str {
    concat!("raosd ", env!("CARGO_PKG_VERSION"))
}
"#
    );
    println!("patchlab 1");
    for (path, old, new) in [
        ("src/main.rs", main, revised),
        ("src/config.rs", config, extended),
    ] {
        print!("replace {path} {} {}\n{old}{new}", old.len(), new.len());
    }
}
