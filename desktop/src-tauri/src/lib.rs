//! Native shell for Trade Intelligence AI.
//!
//! Rust only hosts the webview and native features: it starts the local Python backend (unless one is
//! already listening on 127.0.0.1:8000), keeps a menu-bar icon so monitoring continues with the window
//! closed, and stops the backend it started when the app quits. All analysis lives in Python.
//!
//! Start at login (Settings) installs a macOS Launch Agent that runs the app with `--minimized`: it then
//! starts in the menu bar only, with the window hidden, and monitoring runs in the background.

use std::net::{SocketAddr, TcpStream};
use std::path::PathBuf;
use std::process::{Child, Command};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, RunEvent, WindowEvent};

const BACKEND_ADDR: &str = "127.0.0.1:8000";
const MINIMIZED_ARG: &str = "--minimized";

struct Backend(Mutex<Option<Child>>);

fn backend_listening() -> bool {
    let addr: SocketAddr = BACKEND_ADDR.parse().expect("valid address");
    TcpStream::connect_timeout(&addr, Duration::from_millis(300)).is_ok()
}

/// `TIA_BACKEND_DIR` overrides the location; otherwise the repository's `backend/` folder next to
/// `desktop/` (V1 expects the app to be built from, and run beside, the repository checkout).
fn backend_dir() -> PathBuf {
    std::env::var("TIA_BACKEND_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from(concat!(env!("CARGO_MANIFEST_DIR"), "/../../backend")))
}

fn start_backend() -> Option<Child> {
    if backend_listening() {
        return None; // started separately (e.g. `backend/run.sh` during development)
    }
    let dir = backend_dir();
    let script = dir.join("run.sh");
    match Command::new("/bin/bash")
        .arg(&script)
        .current_dir(&dir)
        .env("TIA_LOG_TO_FILE", "1")
        .spawn()
    {
        Ok(child) => Some(child),
        Err(e) => {
            eprintln!("could not start backend {}: {e}", script.display());
            None
        }
    }
}

fn stop_backend(app: &AppHandle) {
    let state = app.state::<Backend>();
    let mut guard = state.0.lock().expect("backend lock");
    if let Some(mut child) = guard.take() {
        // Ask uvicorn to shut down cleanly, then force it after a grace period.
        let _ = Command::new("kill").arg("-TERM").arg(child.id().to_string()).status();
        let deadline = Instant::now() + Duration::from_secs(4);
        while Instant::now() < deadline {
            if let Ok(Some(_)) = child.try_wait() {
                return;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        let _ = child.kill();
        let _ = child.wait();
    }
}

fn show_main(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(
            tauri_plugin_autostart::Builder::new()
                .macos_launcher(tauri_plugin_autostart::MacosLauncher::LaunchAgent)
                .arg(MINIMIZED_ARG)
                .build(),
        )
        .manage(Backend(Mutex::new(None)))
        .setup(|app| {
            let child = start_backend();
            *app.state::<Backend>().0.lock().expect("backend lock") = child;
            // The window is created hidden; show it unless the app was started at login.
            if !std::env::args().any(|a| a == MINIMIZED_ARG) {
                show_main(app.handle());
            }

            let show = MenuItem::with_id(app, "show", "Open Trade Intelligence", true, None::<&str>)?;
            let note = MenuItem::with_id(app, "note", "Monitoring markets · paper trading only", false, None::<&str>)?;
            let sep = PredefinedMenuItem::separator(app)?;
            let quit = MenuItem::with_id(app, "quit", "Quit and stop monitoring", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&show, &note, &sep, &quit])?;
            let mut tray = TrayIconBuilder::with_id("main")
                .tooltip("Trade Intelligence AI (paper trading only, no real orders)")
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "show" => show_main(app),
                    "quit" => app.exit(0),
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = event {
                        show_main(tray.app_handle());
                    }
                });
            if let Some(icon) = app.default_window_icon() {
                tray = tray.icon(icon.clone());
            }
            tray.build(app)?;
            Ok(())
        })
        .on_window_event(|window, event| {
            // Closing the window keeps the app, and monitoring, running in the menu bar.
            if let WindowEvent::CloseRequested { api, .. } = event {
                if window.label() == "main" {
                    let _ = window.hide();
                    api.prevent_close();
                }
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building the Tauri application");

    app.run(|app, event| match event {
        RunEvent::Exit => stop_backend(app),
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => show_main(app),
        _ => {}
    });
}
