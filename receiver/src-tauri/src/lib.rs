// ============================================================
//  KIMT 수신기 — Tauri 진입점
//  · 켜지면 수신 백엔드(kimt-receiver-backend)를 사이드카로 실행
//  · 창은 숨긴 채 트레이로 상주 (실행 즉시 최소화)
//  · X(닫기) → 트레이로 숨김 / 종료는 트레이 메뉴
//  · 시작프로그램 등록은 autostart 플러그인 (프론트에서 토글)
// ============================================================
use std::sync::Mutex;
use tauri::Manager;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::TrayIconBuilder;
use tauri_plugin_shell::ShellExt;
use tauri_plugin_shell::process::CommandChild;
// ManagerExt: set_autostart / get_autostart 커맨드에서 app.autolaunch() 호출에 필요
use tauri_plugin_autostart::ManagerExt;

struct BackendChild(Mutex<Option<CommandChild>>);

// ── 시작프로그램 토글 (프론트 invoke) ───────────────────────
#[tauri::command]
fn set_autostart(app: tauri::AppHandle, on: bool) -> Result<bool, String> {
    let m = app.autolaunch();
    if on {
        m.enable().map_err(|e| e.to_string())?;
    } else {
        m.disable().map_err(|e| e.to_string())?;
    }
    m.is_enabled().map_err(|e| e.to_string())
}

#[tauri::command]
fn get_autostart(app: tauri::AppHandle) -> Result<bool, String> {
    app.autolaunch().is_enabled().map_err(|e| e.to_string())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_dialog::init())
        // autostart 는 setup() 안에서 app.handle().plugin() 으로 등록 (공식 패턴)
        .setup(|app| {
            // ── autostart 플러그인 등록 (공식 권장 방식) ────
            #[cfg(desktop)]
            {
                use tauri_plugin_autostart::MacosLauncher;
                app.handle()
                    .plugin(tauri_plugin_autostart::init(
                        MacosLauncher::LaunchAgent,
                        Some(vec![]),
                    ))
                    .map_err(|e| e.to_string())?;
            }

            // ── 수신 백엔드 사이드카 (HTTP 포트 8766) ───────
            let sidecar = app
                .shell()
                .sidecar("kimt-receiver-backend")
                .expect("사이드카 명령 생성 실패")
                .args(["8766"]);
            let (mut _rx, child) = sidecar.spawn().expect("수신 백엔드 실행 실패");
            app.manage(BackendChild(Mutex::new(Some(child))));

            // ── 트레이 메뉴 ─────────────────────────────────
            let show = MenuItem::with_id(app, "show", "수신기 열기", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "종료", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&show, &quit])?;

            TrayIconBuilder::new()
                .icon(app.default_window_icon().unwrap().clone())
                .tooltip("KIMT 파일 수신기")
                .menu(&menu)
                .show_menu_on_left_click(true)
                .on_menu_event(|app, event| match event.id().as_ref() {
                    "show" => {
                        if let Some(w) = app.get_webview_window("main") {
                            let _ = w.show();
                            let _ = w.set_focus();
                        }
                    }
                    "quit" => app.exit(0),
                    _ => {}
                })
                .build(app)?;

            Ok(())
        })
        // X(닫기) → 트레이로 숨김 (종료 아님)
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                let _ = window.hide();
                api.prevent_close();
            }
        })
        .invoke_handler(tauri::generate_handler![set_autostart, get_autostart])
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app_handle, event| {
            if let tauri::RunEvent::ExitRequested { .. } = event {
                if let Some(state) = app_handle.try_state::<BackendChild>() {
                    if let Some(child) = state.0.lock().unwrap().take() {
                        let _ = child.kill();
                    }
                }
            }
        });
}
