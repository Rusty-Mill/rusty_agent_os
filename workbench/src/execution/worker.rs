//! Trusted bootstrap + closed edit operations. Build separately (see execution.md).
//! No user-supplied code, paths, environment, arguments or tool selection.
#[cfg(not(all(
    target_os = "linux",
    target_arch = "x86_64",
    target_pointer_width = "64"
)))]
compile_error!("worker requires x86-64 Linux");

mod profile;
use profile::{MAX_BYTES, SUFFIX};

#[repr(C)]
#[derive(Clone, Copy, PartialEq)]
struct Limit {
    soft: u64,
    hard: u64,
}

#[repr(C)]
struct Insn {
    code: u16,
    yes: u8,
    no: u8,
    k: u32,
}
#[repr(C)]
struct Filter {
    len: u16,
    insns: *const Insn,
}

unsafe extern "C" {
    fn syscall(n: i64, ...) -> i64;
    fn setrlimit(resource: i32, limit: *const Limit) -> i32;
    fn getrlimit(resource: i32, limit: *mut Limit) -> i32;
    fn _exit(code: i32) -> !;
}

fn limit(resource: i32, value: u64) -> bool {
    let cap = Limit {
        soft: value,
        hard: value,
    };
    let mut actual = Limit { soft: 0, hard: 0 };
    // SAFETY: live pointers to x86-64 Linux rlimit records.
    unsafe {
        setrlimit(resource, &cap) == 0 && getrlimit(resource, &mut actual) == 0 && actual == cap
    }
}

fn restrict() -> bool {
    // No new descriptors or processes after the filter. No mapping, allocation,
    // signal, tracing, networking, filesystem lookup or other ambient syscall.
    const LOAD: u16 = 0x20; // BPF_LD | BPF_W | BPF_ABS
    const JEQ: u16 = 0x15;
    const RET: u16 = 0x06;
    const KILL: u32 = 0x80000000;
    const ALLOW: u32 = 0x7fff0000;
    const fn insn(code: u16, k: u32, yes: u8, no: u8) -> Insn {
        Insn { code, k, yes, no }
    }
    let rules = [
        insn(LOAD, 4, 0, 0),         // seccomp_data.arch
        insn(JEQ, 0xc000003e, 1, 0), // AUDIT_ARCH_X86_64
        insn(RET, KILL, 0, 0),
        insn(LOAD, 0, 0, 0),  // seccomp_data.nr; x32 numbers never match
        insn(JEQ, 0, 4, 0),   // read (only readable fd: dispatch pipe)
        insn(JEQ, 1, 3, 0),   // write (only private copy and readiness pipe)
        insn(JEQ, 35, 2, 0),  // nanosleep
        insn(JEQ, 231, 1, 0), // exit_group
        insn(RET, KILL, 0, 0),
        insn(RET, ALLOW, 0, 0),
    ];
    // A test build deliberately supplies an empty program to exercise a
    // real kernel refusal. No runtime switch can alter the profile.
    let len = if cfg!(reject_filter) {
        0
    } else {
        rules.len() as u16
    };
    let filter = Filter {
        len,
        insns: rules.as_ptr(),
    };
    // SAFETY: Linux x86-64 close_range and seccomp; filter and rules live
    // until the kernel copies them. No payload starts on any setup error.
    unsafe {
        let mut death_signal = 0i32;
        const PR_GET_PDEATHSIG: i32 = 2;
        const PR_GET_NO_NEW_PRIVS: i32 = 39;
        const PR_SET_DUMPABLE: i32 = 4;
        const CPU: i32 = 0;
        const FSIZE: i32 = 1;
        const CORE: i32 = 4;
        const NOFILE: i32 = 7;
        const AS: i32 = 9;
        syscall(157, PR_GET_PDEATHSIG, &mut death_signal as *mut i32) == 0
            && death_signal == 9
            && syscall(157, PR_GET_NO_NEW_PRIVS, 0usize, 0usize, 0usize, 0usize) == 1
            && syscall(157, PR_SET_DUMPABLE, 0usize) == 0
            && syscall(436, 3u32, u32::MAX, 0u32) == 0
            && limit(CPU, 1)
            && limit(FSIZE, MAX_BYTES as u64)
            && limit(CORE, 0)
            && limit(NOFILE, 3)
            && limit(AS, 32 << 20)
            && syscall(317, 1u32, 0u32, &filter as *const Filter) == 0
    }
}

fn main() {
    // SAFETY: fixed-size buffers, valid for each synchronous syscall. From
    // readiness onward never call the runtime, allocator or destructors.
    unsafe {
        let mut go = 0u8;
        if !restrict()
            || syscall(1, 2, b"R".as_ptr(), 1usize) != 1
            || syscall(0, 0, &mut go as *mut u8, 1usize) != 1
        {
            _exit(125);
        }
        let mut comment = [0u8; 128]; // Up to two bounded comment lines.
        let replacement = match go {
            b'G' => SUFFIX,
            b'U' => profile::USAGE,
            b'V' => profile::VERSION_LONG,
            b'v' => profile::VERSION_SHORT,
            b'C' => {
                // One bounded pipe write from the supervisor; short reads fail its exact check.
                let n = syscall(0, 0, comment.as_mut_ptr(), comment.len());
                if n <= 0 || n > comment.len() as i64 {
                    _exit(125);
                }
                &comment[..n as usize]
            }
            _ => _exit(125),
        };
        // Compile-time only harmless probes. Even if a syscall unexpectedly
        // returns, never perform an edit after a probe. clone3 has no valid
        // argument block; it cannot create a second process.
        #[cfg(outside_open)]
        syscall(257, -100i32, c"/".as_ptr(), 0i32, 0i32); // read-only openat
        #[cfg(new_socket)]
        syscall(41, 1i32, 1i32, 0i32); // unconnected AF_UNIX socket
        #[cfg(new_process)]
        syscall(435, 0usize, 0usize); // invalid clone3
        #[cfg(inspect_parent)]
        syscall(110); // getppid
        if cfg!(any(outside_open, new_socket, new_process, inspect_parent)) {
            _exit(2);
        }
        // Deliberately paced fixture: give the supervisor a cancellation window.
        let delay = [0i64, 500_000_000];
        let ok = syscall(35, delay.as_ptr(), 0usize) == 0
            && syscall(1, 1, replacement.as_ptr(), replacement.len()) == replacement.len() as i64;
        _exit(if ok { 0 } else { 1 });
    }
}
