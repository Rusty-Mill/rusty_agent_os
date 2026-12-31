//! Guest-only supervisor for the pinned Workbench build and test driver.
use rusty_sandbox::{Limits, ProcessExecutor, SandboxSpec, Sockets};
use std::{
    env,
    io::{self, Write},
    path::Path,
    process::{ExitCode, Stdio},
    time::Duration,
};

fn main() -> ExitCode {
    if env::current_exe().as_deref().ok() == Some(Path::new("/guard/helper")) {
        eprintln!(
            "{}",
            rusty_sandbox::run_helper(&env::args_os().skip(1).collect::<Vec<_>>())
        );
        return ExitCode::from(rusty_sandbox::SETUP_FAILED);
    }
    match launch() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("sandbox refused: {e}");
            ExitCode::FAILURE
        }
    }
}

fn launch() -> Result<(), Box<dyn std::error::Error>> {
    let phase = env::args().nth(1).ok_or("missing phase")?;
    let sockets = match phase.as_str() {
        "build" => Sockets::NoEndpoints,
        // Workbench's daemon tests bind local Unix sockets in this disposable VM.
        "test" => Sockets::NoInternet,
        _ => return Err("unknown phase".into()),
    };
    if !rusty_sandbox::signals_scoped() {
        return Err("need Landlock signal scoping".into());
    }
    let limits = Limits::new(
        Duration::from_secs(240),
        Duration::from_secs(390),
        4 << 30,
        256 << 20,
        512,
        128,
    )
    .map_err(|e| e.to_string())?;
    let vars = [
        "PATH",
        "HOME",
        "TMPDIR",
        "CARGO_HOME",
        "CARGO_TARGET_DIR",
        "CARGO_INCREMENTAL",
        "CARGO_PROFILE_TEST_DEBUG",
        "CARGO_PROFILE_DEV_DEBUG",
        "CARGO_TERM_COLOR",
        "NO_COLOR",
    ]
    .into_iter()
    .map(|k| env::var(k).map(|v| (k.to_owned(), v)))
    .collect::<Result<Vec<_>, _>>()?;
    let spec = SandboxSpec::new(
        [
            "/rust",
            "/usr/bin",
            "/usr/lib64",
            "/bin",
            "/proc",
            "/driver",
            "/dev/urandom",
        ]
        .into_iter()
        .map(Into::into)
        .collect(),
        vec!["/tmp/build".into(), "/dev/null".into()],
        "/tmp/build/workbench".into(),
        vars,
        limits,
    )
    .map_err(|e| e.to_string())?;
    let executor = ProcessExecutor::new("/guard/helper".into(), vec![], "/tmp/state".into())
        .with_capture_bytes(65536);
    println!("rusty_sandbox {phase} {sockets:?}");
    let result = executor
        .exec_with(
            &spec,
            "/usr/bin/python3",
            &[
                "-I".into(),
                "-u".into(),
                "/driver/exercise.py".into(),
                phase,
            ],
            Stdio::null(),
            sockets,
        )
        .map_err(|e| e.to_string())?;
    io::stderr().write_all(&result.stderr)?;
    io::stdout().write_all(&result.stdout)?;
    if !result.termination.succeeded()
        || result.stdout.len() >= 65536
        || result.stderr.len() >= 65536
    {
        return Err(format!("incomplete job: {:?}", result.termination).into());
    }
    Ok(())
}
