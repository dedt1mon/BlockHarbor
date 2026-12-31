//! Windows setup worker. Only the NSIS installer and its uninstaller embed this
//! helper. No IPC in the launcher can request installation or data removal.
#![cfg_attr(all(windows, not(test)), windows_subsystem = "windows")]

#[cfg(any(windows, test))]
#[path = "setup/operation.rs"]
mod operation;

#[cfg(windows)]
#[path = "setup/windows.rs"]
mod windows;

#[cfg(windows)]
fn main() -> std::process::ExitCode {
    match windows::run() {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(code) => std::process::ExitCode::from(code),
    }
}

#[cfg(not(windows))]
fn main() -> std::process::ExitCode {
    eprintln!("This worker must be run through Windows Setup.");
    std::process::ExitCode::FAILURE
}
