#![windows_subsystem = "windows"]
mod folder;
mod follow_game;
mod splash;
mod startup;
mod steam_startup;
mod system;
use bh_core::{
    manager::{self, Library, Manager as Service, Progress},
    profiles::Op,
    Result,
};
use std::sync::Arc;
use tauri::{
    webview::NewWindowResponse, window::Color, AppHandle, Manager, State, WebviewUrl,
    WebviewWindowBuilder, WindowEvent,
};
use webview2_com::Microsoft::Web::WebView2::Win32::*;
use windows::{
    core::{w, Interface, PCWSTR},
    Win32::{Graphics::Dwm::*, UI::WindowsAndMessaging::*},
};

type Backend<'a> = State<'a, Arc<Service>>;

#[tauri::command]
async fn desk(
    backend: Backend<'_>,
    window: tauri::WebviewWindow,
    op: system::Op,
) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    // Both actions post to the window owner. Do not put showing the
    // window behind unrelated disk/network work in the blocking pool.
    if matches!(&op, system::Op::Icon { .. } | system::Op::Ready {} | system::Op::Interactive { .. }) {
        return system::perform(op, window, worker);
    }
    tauri::async_runtime::spawn_blocking(move || system::perform(op, window, worker))
        .await
        .map_err(|_| "Не удалось выполнить действие.")?
}

#[tauri::command]
async fn state(backend: Backend<'_>) -> Result<Library> {
    if startup::pending() {
        let _read = backend.user_access()?;
        if let Some(data) = startup::ready_library() {
            return Ok(data);
        }
    }
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        if let Some(data) = startup::library() {
            return Ok(data);
        }
        worker.library(None)
    })
    .await
    .map_err(|_| "Ошибка при обращении к данным сборок.")?
}
#[tauri::command]
async fn apply(backend: Backend<'_>, op: Op) -> Result<Library> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.library(Some(op))
    })
    .await
    .map_err(|_| "Ошибка при обращении к данным сборок.")?
}
#[tauri::command]
async fn versions(
    backend: Backend<'_>,
    refresh: Option<bool>,
    editor: Option<bool>,
    engine: Option<String>,
) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        if let Some(name) = engine {
            worker.loader_additions(&name)
        } else if editor.unwrap_or(false) {
            worker.editor_catalog()
        } else {
            Ok(serde_json::json!(
                worker.game_versions(refresh.unwrap_or(false))?
            ))
        }
    })
    .await
    .map_err(|_| "Не удалось открыть список версий.")?
}
#[tauri::command]
async fn loaders(
    backend: Backend<'_>,
    game: String,
    loader: String,
    preview: Option<bool>,
) -> Result<Vec<String>> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        if preview.unwrap_or(false) {
            worker.loader_preview(&game, &loader)
        } else {
            worker.loaders(&game, &loader)
        }
    })
    .await
    .map_err(|_| "Не удалось запросить список загрузчиков.")?
}
#[tauri::command]
async fn compatibility(
    backend: Backend<'_>,
    op: manager::compatibility::Op,
) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.compatibility(op)
    })
    .await
    .map_err(|_| "Не удалось открыть список проверок.")?
}

#[tauri::command]
async fn migration(
    backend: Backend<'_>,
    op: manager::migration::Op,
) -> Result<manager::migration::State> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || worker.migration(op, folder::choose))
        .await
        .map_err(|_| "Не удалось выполнить операцию с данными.")?
}

#[tauri::command]
async fn storage(
    backend: Backend<'_>,
    op: manager::storage::Op,
) -> Result<manager::storage::Stats> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || worker.storage(op))
        .await
        .map_err(|_| "STORAGE_FAILED".to_string())?
}

#[tauri::command]
async fn maintenance(
    backend: Backend<'_>,
    window: tauri::WebviewWindow,
    op: bh_core::maintenance::Op,
) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        if matches!(&op, bh_core::maintenance::Op::Ready {}) {
            return startup::confirm(worker, window);
        }
        let _read = worker.user_access()?;
        worker.maintenance(op)
    })
    .await
    .map_err(|_| "Не удалось проверить обновление лаунчера.")?
}

#[tauri::command]
async fn sessions(
    backend: Backend<'_>,
    id: String,
    op: manager::SlotOp,
) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.sessions(&id, op)
    })
    .await
    .map_err(|_| "Не удалось выполнить действие.")?
}

#[tauri::command]
async fn media(backend: Backend<'_>, op: manager::media::Op) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.media(op)
    })
    .await
    .map_err(|_| "Не удалось выполнить действие.")?
}

#[tauri::command]
async fn hub(backend: Backend<'_>, op: manager::hub::Op) -> Result<serde_json::Value> {
    if matches!(op, manager::hub::Op::Preferences {}) && startup::pending() {
        let _read = backend.user_access()?;
        if let Some(data) = startup::ready_preferences() {
            return Ok(data);
        }
    }
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        if matches!(op, manager::hub::Op::Preferences {}) {
            if let Some(data) = startup::preferences() {
                return Ok(data);
            }
        }
        worker.hub(op)
    })
    .await
    .map_err(|_| "Не удалось выполнить действие.")?
}

#[tauri::command]
async fn diagnostics(
    backend: Backend<'_>,
    id: String,
    op: bh_core::diagnostics::Op,
) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.diagnostics(&id, op)
    })
    .await
    .map_err(|_| "Не удалось завершить диагностику.")?
}
#[tauri::command]
async fn visual(
    backend: Backend<'_>,
    id: String,
    op: bh_core::visual::Op,
) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.visual(&id, op)
    })
    .await
    .map_err(|_| "Не удалось выполнить операцию с файлами графики.")?
}
#[tauri::command]
async fn worlds(
    backend: Backend<'_>,
    id: String,
    op: bh_core::worlds::Op,
) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.worlds(&id, op)
    })
    .await
    .map_err(|_| "Не удалось выполнить операцию с миром.")?
}
#[tauri::command]
async fn file_drop(
    backend: Backend<'_>,
    op: bh_core::manager::drops::Op,
) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.file_drop(op)
    })
    .await
    .map_err(|_| "Не удалось импортировать файл.")?
}
#[tauri::command]
async fn packs(backend: Backend<'_>, op: bh_core::packs::Op) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.packs(op)
    })
    .await
    .map_err(|_| "Не удалось выполнить операцию со сборкой.")?
}
#[tauri::command]
async fn mods(
    backend: Backend<'_>,
    id: String,
    op: bh_core::mods::Op,
) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.mods(&id, op)
    })
    .await
    .map_err(|_| "Не удалось выполнить операцию с модами.")?
}
#[tauri::command]
async fn skins(backend: Backend<'_>, op: bh_core::manager::skins::Op) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.skins(op)
    })
    .await
    .map_err(|_| "Не удалось выполнить операцию со скином.")?
}
#[tauri::command]
async fn coop(
    backend: Backend<'_>,
    id: String,
    op: bh_core::manager::coop::Op,
    steam_action: Option<bool>,
) -> Result<serde_json::Value> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        // An older cached UI may request Connect while the monitor is
        // starting. It must not create another copy of the idle helper.
        use bh_core::manager::coop::Op;
        let op = if matches!(op, Op::Connect {}) { Op::Status {} } else { op };
        let status = matches!(op, Op::Status {});
        let mut result = worker.coop(&id, op)?;
        drop(_read);
        if status {
            let connected = result["connected"] == true;
            result["steamStage"] = steam_startup::status(connected, steam_action == Some(true)).into();
        }
        Ok(result)
    })
    .await
    .map_err(|_| "Не удалось выполнить команду совместной игры.")?
}
#[tauri::command]
async fn install(backend: Backend<'_>, id: String, beside: Option<bool>) -> Result<()> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        if beside.unwrap_or(false) {
            worker.install_beside_game(&id)
        } else {
            worker.start(&id)
        }
    })
    .await
    .map_err(|_| "Ошибка при обращении к данным сборок.")?
}
#[tauri::command]
async fn preferences(backend: Backend<'_>, nickname: String, memory_mb: u32) -> Result<Library> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.preferences(nickname, memory_mb)
    })
    .await
    .map_err(|_| "Не удалось сохранить параметры игрока.")?
}
#[tauri::command]
async fn launch(
    backend: Backend<'_>,
    app: AppHandle,
    minimize: Option<bool>,
    id: String,
    approval: Option<String>,
    join: Option<manager::JoinRequest>,
) -> Result<()> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.launch_request(&id, approval, join)?;
        follow_game::watch(app, worker.clone(), id, minimize.unwrap_or(true));
        Ok(())
    })
    .await
    .map_err(|_| "Ошибка при подготовке к запуску игры.")?
}
#[tauri::command]
async fn close_game(backend: Backend<'_>, id: String) -> Result<()> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.close_game(&id)
    })
    .await
    .map_err(|_| "Не удалось отправить запрос на закрытие игры.")?
}

#[tauri::command]
async fn open_logs(backend: Backend<'_>, id: String) -> Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows::Win32::UI::Shell::ShellExecuteW;
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        let path = worker.logs(&id)?;
        let wide: Vec<_> = path.as_os_str().encode_wide().chain([0]).collect();
        // SAFETY: the service resolves an existing logs directory. No shell command or arguments.
        let result = unsafe {
            ShellExecuteW(
                None,
                w!("open"),
                PCWSTR(wide.as_ptr()),
                PCWSTR::null(),
                PCWSTR::null(),
                SW_SHOWNORMAL,
            )
        };
        if (result.0 as isize) <= 32 {
            return Err("Не удалось открыть папку журналов в Проводнике.".into());
        }
        Ok(())
    })
    .await
    .map_err(|_| "Не удалось открыть журналы.")?
}
#[tauri::command]
async fn downloads(app: AppHandle) -> Result<()> {
    let path = app
        .path()
        .download_dir()
        .map_err(|_| "Папка загрузок недоступна.")?;
    tauri::async_runtime::spawn_blocking(move || {
        use std::os::windows::ffi::OsStrExt;
        use windows::Win32::UI::Shell::ShellExecuteW;
        if !path.is_absolute() || !path.is_dir() {
            return Err("Папка загрузок недоступна.".into());
        }
        let wide: Vec<_> = path.as_os_str().encode_wide().chain([0]).collect();
        // SAFETY: Known Folder supplied by the OS, no arguments or user paths from IPC.
        let result = unsafe {
            ShellExecuteW(
                None,
                w!("open"),
                PCWSTR(wide.as_ptr()),
                PCWSTR::null(),
                PCWSTR::null(),
                SW_SHOWNORMAL,
            )
        };
        if (result.0 as isize) <= 32 {
            return Err("Проводник не открыл загрузки.".into());
        }
        Ok(())
    })
    .await
    .map_err(|_| "Не удалось открыть «Загрузки».")?
}

#[tauri::command]
async fn network(backend: Backend<'_>, mode: bh_core::NetworkMode) -> Result<Library> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _read = worker.user_access()?;
        worker.network(mode)
    })
    .await
    .map_err(|_| "Не удалось сохранить параметры сети.")?
}
#[tauri::command]
async fn progress(backend: Backend<'_>) -> Result<Progress> {
    if let Some(status) = backend.try_progress() {
        return Ok(status);
    }
    // A worker can briefly hold the job lock while committing a profile.
    // Polls must never wait for it on the WebView's window thread.
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || worker.progress())
        .await
        .map_err(|_| "Не удалось получить состояние операции.".into())
}
#[tauri::command]
async fn cancel(backend: Backend<'_>) -> Result<()> {
    let worker = backend.inner().clone();
    tauri::async_runtime::spawn_blocking(move || worker.cancel())
        .await
        .map_err(|_| "Не удалось отменить операцию.".into())
}

fn message(text: &str) {
    splash::dismiss();
    let text: Vec<u16> = text.encode_utf16().chain([0]).collect();
    unsafe {
        let _ = MessageBoxW(
            None,
            PCWSTR(text.as_ptr()),
            w!("BlockHarbor"),
            MB_OK | MB_ICONINFORMATION,
        );
    }
}

fn open(app: &AppHandle, setup_language: Option<&str>) -> tauri::Result<()> {
    let icons = startup::Icons::begin(app, app.state::<Arc<Service>>().inner());
    let (w, h) = if let Some(m) = app.primary_monitor()? {
        let a = m.work_area().size;
        (
            (a.width as f64 / m.scale_factor() - 48.).clamp(480., 1360.),
            (a.height as f64 / m.scale_factor() - 70.).clamp(360., 840.),
        )
    } else {
        (1080., 680.)
    };
    let builder = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
        .window_classname(system::LAUNCHER_CLASS)
        .title("BlockHarbor 4.2.0")
        .inner_size(w, h)
        .min_inner_size(w.min(680.), h.min(440.))
        .center()
        .visible(false)
        .decorations(false)
        // The frameless shadow in Tao reserves a native top inset on
        // Windows 11. The WebView owns the complete title bar.
        .shadow(false)
        .transparent(false)
        .background_color(Color(16, 29, 24, 255))
        .data_directory(app.path().app_local_data_dir()?.join("WebView2"))
        .zoom_hotkeys_enabled(false)
        .general_autofill_enabled(false)
        .devtools(false)
        .initialization_script(format!(
            "window.__BH_ACK = true; window.__BH_DESK = true; window.__BH_ART = {}; window.__BH_SETUP_LANGUAGE = {};\n{}",
            splash::chosen(),
            serde_json::json!(setup_language),
            include_str!("preload.js")
        ))
        .disable_drag_drop_handler()
        // WebView2 serves the packaged Windows UI at this virtual origin.
        // Keep full URL matching so credentials, queries and fragments fail closed.
        .on_navigation(|url| {
            matches!(
                url.as_str(),
                "http://tauri.localhost/" | "http://tauri.localhost/index.html"
            )
        })
        .on_new_window(|_, _| NewWindowResponse::Deny)
        .on_download(|_, _| false);
    startup::view_begin();
    let window = builder.build()?;
    startup::view_created();
    let hwnd = window.hwnd()?;
    icons.attach(&window);
    system::attach_taskbar(hwnd);
    let attribute = |key, value: u32| unsafe {
        let _ = DwmSetWindowAttribute(hwnd, key, (&value as *const u32).cast(), 4);
    };
    attribute(DWMWA_USE_IMMERSIVE_DARK_MODE, 1);
    attribute(DWMWA_BORDER_COLOR, DWMWA_COLOR_NONE);
    attribute(DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND.0 as u32);
    let activity_window = window.clone();
    window.with_webview(move |wv| unsafe {
        let controller = wv.controller();
        let Ok(core) = controller.CoreWebView2() else {
            return;
        };
        // Hiding the Win32 parent alone need not hide the hosted WebView.
        // Never suspend its event loop: queued installs and Steam callbacks
        // can still require JavaScript even when there is no visible window.
        let memory = core.cast::<ICoreWebView2_19>().ok();
        system::tray::observe(move |parked| {
            if !parked {
                let _ = controller.SetIsVisible(true);
            }
            if let Some(view) = &memory {
                let _ = view.SetMemoryUsageTargetLevel(if parked {
                    COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW
                } else {
                    COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL
                });
            }
            let _ = activity_window.eval(if parked {
                "window.__BH_PARKED=true;window.dispatchEvent(new Event('bh-tray-state'))"
            } else {
                "window.__BH_PARKED=false;window.dispatchEvent(new Event('bh-tray-state'))"
            });
            if parked {
                let _ = controller.SetIsVisible(false);
            }
        });
        let Ok(settings) = core.Settings() else {
            return;
        };
        // Wry already disables status bar, zoom, pinch, swipe, devtools and
        // (via the builder) autofill before navigating to the first document.
        let _ = settings.SetAreDefaultContextMenusEnabled(false);
        let _ = settings.SetAreHostObjectsAllowed(false);
        let _ = settings.SetIsBuiltInErrorPageEnabled(false);
        if let Ok(s) = settings.cast::<ICoreWebView2Settings3>() {
            let _ = s.SetAreBrowserAcceleratorKeysEnabled(false);
        }
        if let Ok(s) = settings.cast::<ICoreWebView2Settings4>() {
            let _ = s.SetIsPasswordAutosaveEnabled(false);
        }
    })?;
    splash::fallback(window.clone());
    let backend = app.state::<Arc<Service>>().inner().clone();
    follow_game::listen(window.clone());
    if let Some(id) = backend.tray_profile() {
        follow_game::watch(app.clone(), backend.clone(), id, false);
    }
    let invite_window = window.clone();
    let guest_window = window.clone();
    let guest_app = app.clone();
    let guest_backend = Arc::downgrade(&backend);
    backend.observe_steam(
        move |lobby| follow_game::present_invite(&invite_window, lobby),
        move |id| {
            if let Some(worker) = guest_backend.upgrade() {
                follow_game::watch(guest_app.clone(), worker, id, true);
                let _ = guest_window.eval("window.dispatchEvent(new Event('bh-guest-launched'))");
            }
        },
    );
    let main_window = window.clone();
    window.on_window_event(move |event| {
        if let WindowEvent::CloseRequested { api, .. } = event {
            if system::relocation::busy() {
                api.prevent_close();
                return;
            }
            use system::tray::{close_request, Close};
            let action = close_request(
                backend.tray_profile().is_some(),
                || backend.data_write_busy(),
                || backend.progress().running,
                || backend.try_close_steam(),
            );
            if action == Close::Exit {
                return;
            }
            api.prevent_close();
            match action {
                Close::Park | Close::Defer => {
                    follow_game::hide(&main_window);
                    if action == Close::Defer {
                        follow_game::retry_close(main_window.clone(), backend.clone());
                    }
                }
                Close::Migration => message("Дождись завершения операции с данными."),
                Close::Busy => message(concat!(
                    "Лаунчер ещё выполняет операцию. ",
                    "Дождись завершения или нажми «Отменить» внизу окна. ",
                    "После остановки можно закрыть лаунчер."
                )),
                Close::Exit => (),
            }
        }
    });
    Ok(())
}

fn main() {
    startup::start_clock();
    if !system::relocation::continue_launch() {
        return;
    }
    if follow_game::reveal_existing() {
        return;
    }
    // Set the provisional artwork before the service can publish the
    // user's actual preference. Both ownership checks and recovery run in
    // parallel with verifying the installation identity. Establish the
    // latter before creating any top-level window, including the splash.
    splash::choose("auto", None);
    bh_core::catalog_data::EMBEDDED.install();
    let startup = startup::Startup::begin();
    let setup_language = system::identify_process();
    splash::start();
    // Directly embedded assets use the stock Tauri resolver with its
    // original CSP and MIME checks. Only the requested season is read.
    let context = tauri::generate_context!();
    let result = tauri::Builder::default()
        .invoke_handler(startup::fenced(tauri::generate_handler![
            desk,
            state,
            apply,
            versions,
            loaders,
            mods,
            coop,
            skins,
            file_drop,
            packs,
            worlds,
            visual,
            diagnostics,
            maintenance,
            storage,
            migration,
            compatibility,
            sessions,
            media,
            hub,
            downloads,

            install,
            preferences,
            network,
            launch,
            close_game,
            open_logs,
            progress,
            cancel
        ]))
        .setup(move |app| {
            match startup.finish() {
                Ok(manager::Boot::Open(service, warning)) => {
                    if let Some(e) = warning { message(&e); }
                    app.manage(service);
                }
                Ok(manager::Boot::Redirect(exe)) => {
                    // The single-writer lock is released before spawning.
                    if let Some(dir) = exe.parent() {
                        if std::process::Command::new(&exe).current_dir(dir).spawn().is_ok() {
                            app.handle().exit(0);
                            return Ok(());
                        }
                    }
                    message("Не удалось запустить обновление. Снова открой исходный EXE. После двух неудачных запусков лаунчер вернётся к предыдущей версии.");
                    app.handle().exit(1);
                    return Ok(());
                }
                Err(e) => {
                    message(&e);
                    app.handle().exit(1);
                    return Ok(());
                }
            }
            if let Err(e) = open(app.handle(), setup_language) {
                let hint = concat!(
                    "Не удалось открыть окно. Проверь наличие Microsoft Edge WebView2 Runtime ",
                    "и файла WebView2Loader.dll рядом с программой."
                );
                message(&format!("{hint}\n{e}"));
                app.handle().exit(1);
            }
            Ok(())
        })
        .run(context);
    if let Err(e) = result {
        message(&format!("Ошибка запуска BlockHarbor.\n{e}"));
    }
}
