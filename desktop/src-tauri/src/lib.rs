mod hub;
#[cfg(windows)]
mod windows;

use hub::{AdminSession, HubSupervisor, RuntimePaths, RuntimeStatus};
use serde::{Deserialize, Serialize};
use std::{
    fs,
    path::PathBuf,
    process::Command,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex,
    },
    thread,
    time::Duration,
};
use tauri::{
    menu::{Menu, MenuItem, PredefinedMenuItem},
    tray::TrayIconBuilder,
    AppHandle, Emitter, Manager, RunEvent, State, WindowEvent,
};
use tauri_plugin_autostart::ManagerExt as AutostartManagerExt;
use tauri_plugin_notification::NotificationExt;

#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;

#[cfg(not(feature = "qa"))]
const DEFAULT_MOBILE_RELAY_URL: &str = "https://tliao.103-185-249-133.sslip.io";
#[cfg(feature = "qa")]
const DEFAULT_MOBILE_RELAY_URL: &str = "http://127.0.0.1:18080";

#[derive(Clone)]
struct AppState {
    supervisor: Arc<Mutex<HubSupervisor>>,
    runtime_status: Arc<Mutex<RuntimeStatus>>,
    operation_in_progress: Arc<AtomicBool>,
    quitting: Arc<AtomicBool>,
    log_dir: PathBuf,
    paths: RuntimePaths,
    settings: Arc<Mutex<DesktopSettings>>,
}

impl AppState {
    fn new(
        paths: RuntimePaths,
        shell_version: String,
        settings: DesktopSettings,
    ) -> Result<Self, String> {
        let log_dir = paths.log_dir.clone();
        let supervisor = HubSupervisor::new(
            paths.clone(),
            shell_version,
            settings.agent_plane_enabled,
            settings.mobile_relay_enabled,
            validate_mobile_relay_url(&settings.mobile_relay_url)?,
        )?;
        Ok(Self {
            runtime_status: Arc::new(Mutex::new(supervisor.status())),
            supervisor: Arc::new(Mutex::new(supervisor)),
            operation_in_progress: Arc::new(AtomicBool::new(false)),
            quitting: Arc::new(AtomicBool::new(false)),
            log_dir,
            paths,
            settings: Arc::new(Mutex::new(settings)),
        })
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(default, rename_all = "camelCase")]
struct DesktopSettings {
    launch_at_login: bool,
    agent_plane_enabled: bool,
    mobile_relay_enabled: bool,
    mobile_relay_url: String,
    onboarding_completed: bool,
}

impl Default for DesktopSettings {
    fn default() -> Self {
        Self {
            launch_at_login: true,
            agent_plane_enabled: false,
            mobile_relay_enabled: !cfg!(feature = "qa"),
            mobile_relay_url: DEFAULT_MOBILE_RELAY_URL.to_string(),
            onboarding_completed: false,
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct RuntimeConfig {
    shell_version: String,
    platform: &'static str,
    hub_url: String,
    management_host: String,
    agent_plane_enabled: bool,
    mobile_relay_enabled: bool,
    mobile_relay_url: String,
    data_directory: String,
    log_directory: String,
    launch_at_login: bool,
    onboarding_completed: bool,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct UpdateStatus {
    configured: bool,
    available: bool,
    current_version: String,
    latest_version: Option<String>,
    message: String,
}

fn show_main_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

fn publish_phase(app: &AppHandle, state: &AppState, phase: &str, detail: &str) {
    if let Ok(mut status) = state.runtime_status.lock() {
        status.phase = phase.to_string();
        status.detail = detail.to_string();
        let _ = app.emit("hub-status", status.clone());
    }
}

fn finish_operation(
    app: &AppHandle,
    state: &AppState,
    result: Result<RuntimeStatus, String>,
) -> Result<RuntimeStatus, String> {
    let final_status = match &result {
        Ok(status) => status.clone(),
        Err(_) => state
            .supervisor
            .lock()
            .map_err(|_| "Hub 状态锁已损坏".to_string())?
            .status(),
    };
    if let Ok(mut status) = state.runtime_status.lock() {
        *status = final_status.clone();
    }
    let _ = app.emit("hub-status", &final_status);
    update_tray(app, &final_status);
    result
}

#[tauri::command]
fn get_runtime_status(state: State<'_, AppState>) -> Result<RuntimeStatus, String> {
    state
        .runtime_status
        .lock()
        .map_err(|_| "Hub 状态锁已损坏".to_string())
        .map(|status| status.clone())
}

#[tauri::command]
fn get_runtime_config(app: AppHandle, state: State<'_, AppState>) -> Result<RuntimeConfig, String> {
    let status = state
        .runtime_status
        .lock()
        .map_err(|_| "Hub 状态锁已损坏".to_string())?
        .clone();
    let settings = state
        .settings
        .lock()
        .map_err(|_| "设置状态锁已损坏".to_string())?
        .clone();
    Ok(RuntimeConfig {
        shell_version: app.package_info().version.to_string(),
        platform: std::env::consts::OS,
        hub_url: status.hub_url,
        management_host: "127.0.0.1".to_string(),
        agent_plane_enabled: status.agent_plane_enabled,
        mobile_relay_enabled: settings.mobile_relay_enabled,
        mobile_relay_url: validate_mobile_relay_url(&settings.mobile_relay_url)?,
        data_directory: runtime_paths(&app)?.data_dir.display().to_string(),
        log_directory: state.log_dir.display().to_string(),
        launch_at_login: settings.launch_at_login,
        onboarding_completed: settings.onboarding_completed,
    })
}

#[tauri::command]
fn begin_admin_session(state: State<'_, AppState>) -> Result<AdminSession, String> {
    state
        .supervisor
        .lock()
        .map_err(|_| "Hub 状态锁已损坏".to_string())?
        .begin_admin_session()
}

#[tauri::command]
fn set_launch_at_login(
    app: AppHandle,
    state: State<'_, AppState>,
    enabled: bool,
) -> Result<RuntimeConfig, String> {
    if enabled {
        app.autolaunch()
            .enable()
            .map_err(|error| format!("无法开启登录启动：{error}"))?;
    } else {
        app.autolaunch()
            .disable()
            .map_err(|error| format!("无法关闭登录启动：{error}"))?;
    }
    {
        let mut settings = state
            .settings
            .lock()
            .map_err(|_| "设置状态锁已损坏".to_string())?;
        settings.launch_at_login = enabled;
        save_settings(&state.paths, &settings)?;
    }
    get_runtime_config(app, state)
}

#[tauri::command]
fn complete_onboarding(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<RuntimeConfig, String> {
    {
        let mut settings = state
            .settings
            .lock()
            .map_err(|_| "设置状态锁已损坏".to_string())?;
        settings.onboarding_completed = true;
        save_settings(&state.paths, &settings)?;
    }
    get_runtime_config(app, state)
}

#[tauri::command]
async fn set_agent_plane_enabled(
    app: AppHandle,
    state: State<'_, AppState>,
    enabled: bool,
) -> Result<RuntimeStatus, String> {
    if state.operation_in_progress.swap(true, Ordering::SeqCst) {
        return Err("Hub 正在执行其他生命周期操作，请稍候".to_string());
    }
    {
        let mut settings = state
            .settings
            .lock()
            .map_err(|_| "设置状态锁已损坏".to_string())?;
        settings.agent_plane_enabled = enabled;
        if let Err(error) = save_settings(&state.paths, &settings) {
            state.operation_in_progress.store(false, Ordering::SeqCst);
            return Err(error);
        }
    }
    publish_phase(
        &app,
        &state,
        "restarting",
        if enabled {
            "正在开启可信私网 Agent 接入"
        } else {
            "正在关闭远程 Agent 接入"
        },
    );
    let supervisor = state.supervisor.clone();
    let result = tauri::async_runtime::spawn_blocking(move || {
        supervisor
            .lock()
            .map_err(|_| "Hub 状态锁已损坏".to_string())?
            .set_agent_plane_enabled(enabled)
    })
    .await
    .map_err(|error| error.to_string())
    .and_then(|result| result);
    state.operation_in_progress.store(false, Ordering::SeqCst);
    finish_operation(&app, &state, result)
}

#[tauri::command]
async fn start_hub(app: AppHandle, state: State<'_, AppState>) -> Result<RuntimeStatus, String> {
    if state.operation_in_progress.swap(true, Ordering::SeqCst) {
        return Err("Hub 正在执行其他生命周期操作，请稍候".to_string());
    }
    publish_phase(&app, &state, "starting", "正在启动 App 内置 Hub");
    let supervisor = state.supervisor.clone();
    let result = tauri::async_runtime::spawn_blocking(move || {
        supervisor
            .lock()
            .map_err(|_| "Hub 状态锁已损坏".to_string())?
            .start_or_attach()
    })
    .await
    .map_err(|error| error.to_string())
    .and_then(|result| result);
    state.operation_in_progress.store(false, Ordering::SeqCst);
    finish_operation(&app, &state, result)
}

#[tauri::command]
async fn restart_hub(app: AppHandle, state: State<'_, AppState>) -> Result<RuntimeStatus, String> {
    if state.operation_in_progress.swap(true, Ordering::SeqCst) {
        return Err("Hub 正在执行其他生命周期操作，请稍候".to_string());
    }
    publish_phase(&app, &state, "restarting", "正在安全重启 Hub");
    let supervisor = state.supervisor.clone();
    let result = tauri::async_runtime::spawn_blocking(move || {
        supervisor
            .lock()
            .map_err(|_| "Hub 状态锁已损坏".to_string())?
            .restart()
    })
    .await
    .map_err(|error| error.to_string())
    .and_then(|result| result);
    state.operation_in_progress.store(false, Ordering::SeqCst);
    finish_operation(&app, &state, result)
}

#[tauri::command]
fn show_window(app: AppHandle) {
    show_main_window(&app);
}

#[tauri::command]
fn hide_window(app: AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.hide();
    }
}

#[tauri::command]
fn open_logs_directory(state: State<'_, AppState>) -> Result<(), String> {
    std::fs::create_dir_all(&state.log_dir).map_err(|error| error.to_string())?;
    #[cfg(target_os = "macos")]
    let mut command = {
        let mut value = Command::new("/usr/bin/open");
        value.arg(&state.log_dir);
        value
    };
    #[cfg(target_os = "windows")]
    let mut command = {
        let mut value = Command::new("explorer.exe");
        value.arg(&state.log_dir);
        value
    };
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    let mut command = {
        let mut value = Command::new("xdg-open");
        value.arg(&state.log_dir);
        value
    };
    command
        .spawn()
        .map(|_| ())
        .map_err(|error| format!("无法打开日志目录：{error}"))
}

#[tauri::command]
fn export_diagnostics(app: AppHandle, state: State<'_, AppState>) -> Result<String, String> {
    fs::create_dir_all(&state.log_dir).map_err(|error| error.to_string())?;
    let status = state
        .runtime_status
        .lock()
        .map_err(|_| "Hub 状态锁已损坏".to_string())?
        .clone();
    let log_path = state.log_dir.join("hub-sidecar.log");
    let log_summary = if let Ok(content) = fs::read_to_string(&log_path) {
        let lines = content.lines().count();
        let warnings = content
            .lines()
            .filter(|line| {
                let lower = line.to_ascii_lowercase();
                lower.contains("warning") || lower.contains("error") || lower.contains("failed")
            })
            .count();
        serde_json::json!({
            "present": true,
            "bytes": content.len(),
            "lines": lines,
            "warning_or_error_lines": warnings
        })
    } else {
        serde_json::json!({"present": false})
    };
    let payload = serde_json::json!({
        "product": "t聊",
        "generated_at_unix_ms": std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis(),
        "shell_version": app.package_info().version.to_string(),
        "runtime": status,
        "platform": std::env::consts::OS,
        "architecture": std::env::consts::ARCH,
        "log_summary": log_summary,
        "privacy": "不包含 Token、邀请、消息正文或日志原文"
    });
    let output = state.log_dir.join(format!(
        "tliao-diagnostics-{}.json",
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs()
    ));
    fs::write(
        &output,
        serde_json::to_vec_pretty(&payload).map_err(|error| error.to_string())?,
    )
    .map_err(|error| format!("无法导出诊断信息：{error}"))?;
    #[cfg(unix)]
    fs::set_permissions(&output, fs::Permissions::from_mode(0o600))
        .map_err(|error| format!("无法保护诊断信息：{error}"))?;
    Ok(output.display().to_string())
}

#[tauri::command]
fn check_update(app: AppHandle) -> UpdateStatus {
    UpdateStatus {
        configured: false,
        available: false,
        current_version: app.package_info().version.to_string(),
        latest_version: None,
        message: "当前为内部测试版，请通过受控下载渠道手动更新。".to_string(),
    }
}

#[tauri::command]
fn install_update() -> Result<(), String> {
    Err("正式更新通道尚未启用。为避免安装未签名包或损坏数据，本版本拒绝执行更新。".to_string())
}

#[tauri::command]
fn notify_new_message(app: AppHandle, title: String, body: String) -> Result<(), String> {
    let safe_title: String = title.chars().take(80).collect();
    let safe_body: String = body.chars().take(240).collect();
    app.notification()
        .builder()
        .title(if safe_title.is_empty() {
            "t聊"
        } else {
            &safe_title
        })
        .body(safe_body)
        .show()
        .map_err(|error| format!("无法发送系统通知：{error}"))
}

#[tauri::command]
fn quit_app(app: AppHandle, state: State<'_, AppState>) {
    state.quitting.store(true, Ordering::SeqCst);
    if let Ok(mut supervisor) = state.supervisor.lock() {
        supervisor.stop_owned();
    }
    app.exit(0);
}

fn setup_tray(app: &tauri::App) -> tauri::Result<()> {
    let menu = build_tray_menu(app, "启动中", false)?;
    let mut builder = TrayIconBuilder::with_id("tliao-main")
        .menu(&menu)
        .show_menu_on_left_click(true)
        .tooltip("t聊 · 启动中")
        .on_menu_event(|app, event| match event.id.as_ref() {
            "show" => show_main_window(app),
            "remote" => {
                let state = app.state::<AppState>().inner().clone();
                let app = app.clone();
                thread::spawn(move || {
                    let enabled = state
                        .settings
                        .lock()
                        .map(|settings| !settings.agent_plane_enabled)
                        .unwrap_or(false);
                    if state.operation_in_progress.swap(true, Ordering::SeqCst) {
                        return;
                    }
                    if let Ok(mut settings) = state.settings.lock() {
                        settings.agent_plane_enabled = enabled;
                        if save_settings(&state.paths, &settings).is_err() {
                            state.operation_in_progress.store(false, Ordering::SeqCst);
                            return;
                        }
                    }
                    publish_phase(
                        &app,
                        &state,
                        "restarting",
                        if enabled {
                            "正在开启可信私网 Agent 接入"
                        } else {
                            "正在关闭远程 Agent 接入"
                        },
                    );
                    let result = state
                        .supervisor
                        .lock()
                        .map_err(|_| "Hub 状态锁已损坏".to_string())
                        .and_then(|mut supervisor| supervisor.set_agent_plane_enabled(enabled));
                    state.operation_in_progress.store(false, Ordering::SeqCst);
                    let _ = finish_operation(&app, &state, result);
                });
            }
            "logs" => {
                let state = app.state::<AppState>();
                let _ = open_logs_directory(state);
            }
            "update" => show_main_window(app),
            "quit" => {
                let state = app.state::<AppState>();
                state.quitting.store(true, Ordering::SeqCst);
                if let Ok(mut supervisor) = state.supervisor.lock() {
                    supervisor.stop_owned();
                }
                app.exit(0);
            }
            _ => {}
        });

    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }
    builder.build(app)?;
    Ok(())
}

fn build_tray_menu<R: tauri::Runtime, M: Manager<R>>(
    app: &M,
    phase: &str,
    agent_plane_enabled: bool,
) -> tauri::Result<Menu<R>> {
    let show = MenuItem::with_id(app, "show", "打开 t聊", true, None::<&str>)?;
    let status = MenuItem::with_id(
        app,
        "status",
        format!("Hub 状态：{phase}"),
        false,
        None::<&str>,
    )?;
    let remote = MenuItem::with_id(
        app,
        "remote",
        if agent_plane_enabled {
            "暂停远程 Agent 接入"
        } else {
            "恢复远程 Agent 接入"
        },
        true,
        None::<&str>,
    )?;
    let logs = MenuItem::with_id(app, "logs", "打开日志目录", true, None::<&str>)?;
    let update = MenuItem::with_id(app, "update", "检查更新", true, None::<&str>)?;
    let separator = PredefinedMenuItem::separator(app)?;
    let quit = MenuItem::with_id(app, "quit", "退出 t聊", true, None::<&str>)?;
    Menu::with_items(
        app,
        &[&show, &status, &remote, &logs, &update, &separator, &quit],
    )
}

fn update_tray(app: &AppHandle, status: &RuntimeStatus) {
    if let Some(tray) = app.tray_by_id("tliao-main") {
        let label = match status.phase.as_str() {
            "running" => "运行正常",
            "failed" => "异常",
            "degraded" => "恢复中",
            "stopped" => "已停止",
            _ => "启动中",
        };
        if let Ok(menu) = build_tray_menu(app, label, status.agent_plane_enabled) {
            let _ = tray.set_menu(Some(menu));
        }
        let _ = tray.set_tooltip(Some(format!("t聊 · Hub {label}")));
    }
}

fn runtime_paths(app: &AppHandle) -> Result<RuntimePaths, String> {
    let home = app
        .path()
        .home_dir()
        .map_err(|error| format!("无法确定用户目录：{error}"))?;
    let resource_dir = app
        .path()
        .resource_dir()
        .map_err(|error| format!("无法确定 App 资源目录：{error}"))?;
    #[cfg(target_os = "macos")]
    #[cfg(not(feature = "qa"))]
    let (support, legacy_data_dir) = (
        home.join("Library/Application Support/t聊"),
        Some(home.join("Library/Application Support/Agent Hub")),
    );
    #[cfg(target_os = "macos")]
    #[cfg(feature = "qa")]
    let (support, legacy_data_dir) = (home.join("Library/Application Support/t聊 QA"), None);
    #[cfg(target_os = "windows")]
    let (support, legacy_data_dir) = (
        app.path()
            .app_local_data_dir()
            .map_err(|error| format!("无法确定 AppData：{error}"))?
            .join(if cfg!(feature = "qa") {
                "t聊 QA"
            } else {
                "t聊"
            }),
        None,
    );
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    let (support, legacy_data_dir) = (
        app.path()
            .app_local_data_dir()
            .map_err(|error| format!("无法确定数据目录：{error}"))?,
        None,
    );
    Ok(RuntimePaths {
        runtime_dir: resource_dir.join("resources/runtime"),
        data_dir: support.join("data"),
        log_dir: support.join("logs"),
        backup_dir: support.join("backups"),
        config_dir: support.join("config"),
        updates_dir: support.join("updates"),
        legacy_data_dir,
    })
}

fn settings_path(paths: &RuntimePaths) -> PathBuf {
    paths.config_dir.join("desktop-settings.json")
}

fn validate_mobile_relay_url(value: &str) -> Result<String, String> {
    let parsed =
        reqwest::Url::parse(value.trim()).map_err(|_| "手机 Relay 地址格式无效".to_string())?;
    let local = matches!(parsed.host_str(), Some("127.0.0.1" | "localhost" | "::1"));
    if parsed.scheme() != "https" && !(cfg!(feature = "qa") && local && parsed.scheme() == "http") {
        return Err("手机 Relay 必须使用 HTTPS".to_string());
    }
    if !parsed.username().is_empty()
        || parsed.password().is_some()
        || parsed.query().is_some()
        || parsed.fragment().is_some()
        || !matches!(parsed.path(), "" | "/")
    {
        return Err("手机 Relay 必须是无凭据、无路径的 HTTPS 服务地址".to_string());
    }
    Ok(value.trim().trim_end_matches('/').to_string())
}

#[cfg(test)]
mod relay_url_tests {
    use super::validate_mobile_relay_url;

    #[test]
    fn accepts_https_origin_and_removes_trailing_slash() {
        assert_eq!(
            validate_mobile_relay_url("https://relay.example.com/").unwrap(),
            "https://relay.example.com"
        );
    }

    #[test]
    fn rejects_credentials_paths_queries_and_plain_http() {
        for value in [
            "http://relay.example.com",
            "https://user:secret@relay.example.com",
            "https://relay.example.com/api",
            "https://relay.example.com?token=secret",
        ] {
            assert!(validate_mobile_relay_url(value).is_err(), "{value}");
        }
    }
}

fn load_settings(paths: &RuntimePaths) -> Result<DesktopSettings, String> {
    let path = settings_path(paths);
    if !path.exists() {
        return Ok(DesktopSettings::default());
    }
    #[cfg(unix)]
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600))
        .map_err(|error| format!("无法保护桌面设置：{error}"))?;
    serde_json::from_slice(
        &fs::read(&path)
            .map_err(|error| format!("无法读取桌面设置 {}：{error}", path.display()))?,
    )
    .map_err(|error| format!("桌面设置格式错误：{error}"))
}

fn save_settings(paths: &RuntimePaths, settings: &DesktopSettings) -> Result<(), String> {
    fs::create_dir_all(&paths.config_dir).map_err(|error| error.to_string())?;
    let path = settings_path(paths);
    let temporary = path.with_extension("json.new");
    fs::write(
        &temporary,
        serde_json::to_vec_pretty(settings).map_err(|error| error.to_string())?,
    )
    .map_err(|error| format!("无法写入桌面设置：{error}"))?;
    #[cfg(unix)]
    fs::set_permissions(&temporary, fs::Permissions::from_mode(0o600))
        .map_err(|error| format!("无法保护桌面设置：{error}"))?;
    #[cfg(windows)]
    {
        windows::replace_file(&temporary, &path)
    }
    #[cfg(not(windows))]
    {
        fs::rename(&temporary, &path).map_err(|error| format!("无法保存桌面设置：{error}"))
    }
}

fn start_monitor(app: AppHandle, state: AppState) {
    thread::spawn(move || {
        if !state.operation_in_progress.swap(true, Ordering::SeqCst) {
            publish_phase(&app, &state, "starting", "正在启动 App 内置 Hub");
            let result = state
                .supervisor
                .lock()
                .map_err(|_| "Hub 状态锁已损坏".to_string())
                .and_then(|mut supervisor| supervisor.start_or_attach());
            state.operation_in_progress.store(false, Ordering::SeqCst);
            let _ = finish_operation(&app, &state, result);
        }

        while !state.quitting.load(Ordering::SeqCst) {
            thread::sleep(Duration::from_secs(3));
            if !state.operation_in_progress.load(Ordering::SeqCst) {
                let Ok(mut supervisor) = state.supervisor.lock() else {
                    continue;
                };
                let status = supervisor.poll();
                if let Ok(mut current) = state.runtime_status.lock() {
                    *current = status.clone();
                }
                let _ = app.emit("hub-status", &status);
                update_tray(&app, &status);
            }
        }
    });
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_main_window(app);
        }))
        .plugin(
            tauri_plugin_autostart::Builder::new()
                .app_name("t聊")
                .arg("--background")
                .build(),
        )
        .plugin(tauri_plugin_notification::init())
        .setup(|app| {
            let paths =
                runtime_paths(app.handle()).map_err(|error| std::io::Error::other(error))?;
            paths
                .ensure()
                .map_err(|error| std::io::Error::other(error))?;
            let settings = load_settings(&paths).map_err(|error| std::io::Error::other(error))?;
            if settings.launch_at_login {
                let _ = app.autolaunch().enable();
            }
            let state = AppState::new(paths, app.package_info().version.to_string(), settings)
                .map_err(|error| std::io::Error::other(error))?;
            app.manage(state.clone());
            setup_tray(app)?;
            start_monitor(app.handle().clone(), state);
            if std::env::args().any(|argument| argument == "--background") {
                if let Some(window) = app.get_webview_window("main") {
                    let _ = window.hide();
                }
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                let state = window.state::<AppState>();
                if !state.quitting.load(Ordering::SeqCst) {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            get_runtime_config,
            get_runtime_status,
            begin_admin_session,
            set_launch_at_login,
            complete_onboarding,
            set_agent_plane_enabled,
            start_hub,
            restart_hub,
            show_window,
            hide_window,
            open_logs_directory,
            export_diagnostics,
            check_update,
            install_update,
            notify_new_message,
            quit_app
        ]);

    let app = builder
        .build(tauri::generate_context!())
        .expect("error while building t聊 desktop application");

    app.run(|app_handle, event| {
        if let RunEvent::ExitRequested { .. } = event {
            let state = app_handle.state::<AppState>();
            state.quitting.store(true, Ordering::SeqCst);
            if let Ok(mut supervisor) = state.supervisor.lock() {
                supervisor.stop_owned();
            };
        }
    });
}
