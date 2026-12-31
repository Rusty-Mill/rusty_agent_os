// Shared by the supervisor and the separately compiled trusted helper.
pub const SUFFIX: &[u8] = b"edited by Workbench\n";
pub const MAX_BYTES: usize = 4096;
pub const USAGE: &[u8] =
    br"Rusty Agent OS Workbench\nusage: raosd serve|status|stop|list PRIVATE_DIR";
