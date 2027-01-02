//! Native desktop actions. The renderer cannot supply links or filesystem paths.
mod caption;
mod geometry;
mod icon_schedule;
mod install_files;
pub(crate) mod relocation;
mod shortcuts;
mod taskbar;
pub(crate) mod tray;
use bh_core::Result;
use serde_json::{json, Value};
pub(super) use shortcuts::{resume_shortcuts, InitialIcon};
use std::{
    collections::BTreeSet,
    path::PathBuf,
    ptr::{null, null_mut},
};
pub(super) use taskbar::{attach as attach_taskbar, attached as taskbar_attached};
pub(crate) const LAUNCHER_CLASS: &str = "BlockHarbor.V4.Main";

pub(super) fn identify_process() -> Option<&'static str> {
    use windows::{core::HSTRING, Win32::UI::Shell::SetCurrentProcessExplicitAppUserModelID};
    // Validate this executable and its marker once. A managed update may
    // share its installer's taskbar group, but never seed a first-run locale.
    let wizard = wizard();
    let installed = installed_launcher(wizard.as_ref());
    let id = taskbar::configure(installed);
    // SAFETY: set one of our two fixed identities before any top-level window.
    unsafe {
        let _ = SetCurrentProcessExplicitAppUserModelID(&HSTRING::from(id));
    }
    if wizard?.direct {
        nsis_locale(registered(Registration::Language)?.to_str()?)
    } else {
        None
    }
}
use windows_sys::{
    w,
    Win32::{
        Foundation::*,
        Graphics::Gdi::*,
        System::Registry::*,
        UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNORMAL},
    },
};

#[derive(serde::Deserialize)]
#[serde(tag = "kind", rename_all = "camelCase", deny_unknown_fields)]
pub enum Op {
    Ready {},
    WardrobeRevision {},
    LauncherSize { width: u32, height: u32 },
    Interactive { data: u32, controls: u32, frame: u32, turn: u32 },
    Icon {
        season: String,
        logo: Option<String>,
        #[serde(default)]
        preview: bool,
    },
    FinishIcons {},
    Fonts {},
    InstallationDirectory {},
    ChangeDirectory {},
    RestartUpdate {},
    Installed {},
    Uninstall {},
    Telegram {},
    Website {},
}
unsafe extern "system" fn family(
    l: *const LOGFONTW,
    _: *const TEXTMETRICW,
    _: u32,
    out: LPARAM,
) -> i32 {
    if l.is_null() || out == 0 {
        return 0;
    }
    // SAFETY: EnumFontFamiliesExW calls this synchronously with a LOGFONTW
    // and the sole pointer to our temporary set. Face names are bounded.
    let (a, names) = unsafe { (&(*l).lfFaceName, &mut *(out as *mut BTreeSet<String>)) };
    let len = a.iter().position(|v| *v == 0).unwrap_or(a.len());
    if let Ok(name) = String::from_utf16(&a[..len]) {
        if !name.trim().is_empty()
            && !name
                .chars()
                .any(|c| c.is_control() || "\"\\<>;{}@".contains(c))
        {
            names.insert(name);
        }
    }
    i32::from(names.len() < 2048)
}
fn fonts() -> BTreeSet<String> {
    let mut names = BTreeSet::<String>::new();
    let font = LOGFONTW {
        lfCharSet: DEFAULT_CHARSET,
        ..Default::default()
    };
    // SAFETY: the query has a valid LOGFONT and the callback cannot outlive this call.
    unsafe {
        let dc = GetDC(null_mut());
        if !dc.is_null() {
            EnumFontFamiliesExW(dc, &font, Some(family), &mut names as *mut _ as isize, 0);
            ReleaseDC(null_mut(), dc);
        }
    }
    names
}
enum Registration {
    Location,
    Language,
}

fn registered(field: Registration) -> Option<std::ffi::OsString> {
    use std::{ffi::OsString, os::windows::ffi::OsStringExt};
    let (name, capacity) = match field {
        Registration::Location => (w!("InstallLocation"), 32768),
        Registration::Language => (w!("Language"), 6),
    };
    let mut buf = vec![0u16; capacity];
    let mut size = (buf.len() * 2) as u32;
    // SAFETY: a fixed per-user registry key, bounded REG_SZ destination.
    let result = unsafe {
        RegGetValueW(HKEY_CURRENT_USER,
        w!("Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\DedTimon.BlockHarbor.V4"),
        name,RRF_RT_REG_SZ|RRF_SUBKEY_WOW6464KEY,null_mut(),buf.as_mut_ptr().cast(),&mut size)
    };
    if result != 0 {
        return None;
    }
    let value = buf.get(..size as usize / 2)?.strip_suffix(&[0])?;
    if value.contains(&0) {
        return None;
    }
    Some(OsString::from_wide(value))
}

struct Wizard {
    exe: PathBuf,
    direct: bool,
}

fn wizard() -> Option<Wizard> {
    use std::path::{Component, Prefix};
    let dir = PathBuf::from(registered(Registration::Location)?);
    if !install_files::launcher_name(dir.file_name()?)
        || !dir.is_absolute()
        || !matches!(dir.components().next(),Some(Component::Prefix(p)) if matches!(p.kind(),Prefix::Disk(_)))
        || dir
            .components()
            .any(|c| matches!(c, Component::ParentDir | Component::CurDir))
    {
        return None;
    }
    let exe = install_files::wizard_exe(&dir)?;
    let current = std::env::current_exe().ok()?;
    let installed = std::fs::canonicalize(dir.join("BlockHarbor.exe")).ok()?;
    let direct = installed == std::fs::canonicalize(&current).ok()?;
    if !direct {
        // A managed update lives in the launcher data directory rather than the installation.
        let updates =
            PathBuf::from(std::env::var_os("LOCALAPPDATA")?).join("BlockHarbor-4/updates");
        if !current.starts_with(updates) {
            return None;
        }
    }
    Some(Wizard { exe, direct })
}

// Shortcut ownership does not depend on the uninstall entry. A repair,
// per-user registry policy or an alternate path spelling can hide the ARP
// entry even though this is the installed executable. This fallback never
// authorizes uninstall or locale import and never searches other folders.
fn installed_launcher(install: Option<&Wizard>) -> Option<PathBuf> {
    if let Some(wizard) = install {
        return shortcuts::expanded_local(
            &wizard.exe.with_file_name("BlockHarbor.exe"),
        );
    }
    let exe = shortcuts::expanded_local(&std::env::current_exe().ok()?)?;
    let dir = exe.parent()?;
    if !exe
        .file_name()?
        .eq_ignore_ascii_case(std::ffi::OsStr::new("BlockHarbor.exe"))
        || !install_files::launcher_name(dir.file_name()?)
    {
        return None;
    }
    install_files::check_marker(dir)?;
    Some(exe)
}

// Match the exact numeric LANGIDs from NSIS. Only these literals may reach
// the WebView, never a registry string, a path or a renderer-supplied value.
fn nsis_locale(langid: &str) -> Option<&'static str> {
    Some(match langid {
        "1049" => "ru",
        "1033" => "en",
        "1031" => "de",
        "1034" => "es",
        "1036" => "fr",
        "1046" => "pt-BR",
        "1045" => "pl",
        "2052" => "zh-Hans",
        "1041" => "ja",
        "1025" => "ar",
        _ => return None,
    })
}

pub fn perform(
    op: Op,
    window: tauri::WebviewWindow,
    worker: std::sync::Arc<bh_core::manager::Manager>,
) -> Result<Value> {
    use crate::splash;
    match op {
        Op::Interactive { data, controls, frame, turn } => {
            crate::startup::interactive(window, worker, [data, controls, frame, turn]);
        }
        Op::WardrobeRevision {} => return Ok(json!(worker.wardrobe_revision())),
        Op::LauncherSize { width, height } => {
            const FAIL:&str="Не удалось изменить размер окна.";
            let monitor=window.current_monitor().map_err(|_|FAIL)?.or_else(||window.primary_monitor().ok().flatten()).ok_or(FAIL)?;
            let area=monitor.work_area();
            let (w,h,min_w,min_h)=geometry::fit(width,height,area.size.width,area.size.height,monitor.scale_factor()).ok_or(FAIL)?;
            let x=area.position.x.saturating_add(((area.size.width-w)/2) as i32);
            let y=area.position.y.saturating_add(((area.size.height-h)/2) as i32);
            if window.is_maximized().map_err(|_|FAIL)? {window.unmaximize().map_err(|_|FAIL)?;}
            window.set_min_size(Some(tauri::PhysicalSize::new(min_w,min_h))).map_err(|_|FAIL)?;
            window.set_size(tauri::PhysicalSize::new(w,h)).map_err(|_|FAIL)?;
            window.set_position(tauri::PhysicalPosition::new(x,y)).map_err(|_|FAIL)?;
            return Ok(json!({"width":w,"height":h}));
        }
        Op::Ready {} => {
            crate::startup::ui_ready();
            let ui = window.clone();
            if window
                .run_on_main_thread(move || splash::reveal(ui))
                .is_err()
            {
                tauri::async_runtime::spawn_blocking(move || splash::reveal(window));
            }
        }
        Op::Icon {
            season,
            logo,
            preview,
        } => {
            let rgb = logo
                .as_deref()
                .map(|s| bh_core::seasonal::color::parse(s).ok_or("Проверь цвет логотипа."))
                .transpose()?;
            if !matches!(
                season.as_str(),
                "spring" | "summer" | "autumn" | "winter" | "auto"
            ) {
                return Err("Проверь время года.".into());
            }
            // The renderer sends serialized previews and restores the last
            // committed choice if SQLite rejects the final write.
            // Choose, publish both icon sizes and invalidate the older work
            // together on the window thread, even when auto resolves to the
            // same season. No file or shell operation blocks this path.
            let ui = window.clone();
            window
                .run_on_main_thread(move || {
                    if let Ok(hwnd) = ui.hwnd() {
                        let previous = (splash::chosen(), splash::logo());
                        let index = splash::choose(&season, rgb);
                        tray::refresh(hwnd.0);
                        if preview {
                            // No COM property churn or disk writes during a drag.
                            taskbar::handles(hwnd);
                        } else {
                            let unchanged = previous == (index, rgb);
                            shortcuts::request(index, rgb, unchanged, ui, hwnd, worker);
                        }
                    }
                })
                .map_err(|_| "Не удалось обновить значок окна.".to_owned())?;
        }
        Op::FinishIcons {} => {
            // The close fence follows every queued window icon message.
            // Never wait on the STA, nor let a stuck shell prevent exit.
            let (done, receiver) = std::sync::mpsc::channel();
            if window
                .run_on_main_thread(move || shortcuts::when_idle(done))
                .is_ok()
            {
                let _ = receiver.recv_timeout(std::time::Duration::from_millis(750));
            }
        }
        Op::ChangeDirectory {} => {
            return relocation::change(&window, &worker).map(|v| json!(v));
        }
        Op::RestartUpdate {} => {
            return relocation::restart(&window, &worker).map(|v| json!(v));
        }
        Op::InstallationDirectory {} => {
            if let Some(w) = wizard() {
                if let Some(dir) = w.exe.parent() {
                    return Ok(json!(dir.to_string_lossy()));
                }
            }
            let exe =
                std::env::current_exe().map_err(|_| "Не удалось определить папку лаунчера.")?;
            let dir = exe
                .parent()
                .ok_or("Не удалось определить папку лаунчера.")?;
            let path = dir.to_string_lossy();
            if let Some(unc) = path.strip_prefix(r"\\?\UNC\") {
                return Ok(json!(format!(r"\\{unc}")));
            }
            return Ok(json!(path.strip_prefix(r"\\?\").unwrap_or(&path)));
        }
        Op::Fonts {} => return Ok(json!(fonts())),
        Op::Installed {} => return Ok(json!(wizard().is_some())),
        Op::Uninstall {} => {
            if relocation::busy() {
                return Err("Дождись завершения переноса.".into());
            }
            let _guard = worker.user_access()?;
            if !worker.can_uninstall() {
                return Err("Закрой Minecraft и выйди из лобби.".into());
            }
            let exe = wizard().map(|w| w.exe).ok_or(
                "Мастер удаления доступен в установленной версии BlockHarbor для Windows.",
            )?;
            std::process::Command::new(&exe)
                .current_dir(exe.parent().ok_or("Не найдена папка установки.")?)
                .spawn()
                .map_err(|_| "Не удалось открыть мастер удаления.")?;
            window
                .close()
                .map_err(|_| "Закрой лаунчер перед удалением.")?;
        }
        Op::Website {} | Op::Telegram {} => {
            let url = match op {
                Op::Telegram {} => w!("https://t.me/Ded_Timon"),
                _ => w!("https://dedt1mon.github.io/"),
            };
            // SAFETY: only built-in destinations. Package notes and IPC cannot supply a URL.
            let rc = unsafe {
                ShellExecuteW(null_mut(), w!("open"), url, null(), null(), SW_SHOWNORMAL)
            };
            if rc as isize <= 32 {
                return Err("Не удалось открыть ссылку в браузере.".into());
            }
        }
    }
    Ok(Value::Null)
}
