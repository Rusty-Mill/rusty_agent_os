// Shared by the supervisor and the separately compiled trusted helper.
pub const SUFFIX: &[u8] = b"edited by Workbench\n";
macro_rules! version_patch {
    ($flag:literal) => {
        concat!(
            "    if op == \"",
            $flag,
            "\" && args.len() == 0 {\n",
            "        println!(\"raosd {}\", env!(\"CARGO_PKG_VERSION\"));\n",
            "        return Ok(());\n",
            "    }\n",
        )
        .as_bytes()
    };
}
pub const VERSION_LONG: &[u8] = version_patch!("--version");
pub const VERSION_SHORT: &[u8] = version_patch!("-V");
pub const MAX_BYTES: usize = 4096;
pub const USAGE: &[u8] =
    br"Rusty Agent OS Workbench\nusage: raosd serve|status|stop|list PRIVATE_DIR";
