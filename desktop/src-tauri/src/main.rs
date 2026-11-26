// Prevents additional console window on Windows in release
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod health_check;
mod paths;
mod port_manager;
mod python_process;
mod updater;
mod window;

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use serde::Serialize;
use tauri::{App, AppHandle, Emitter, Manager, RunEvent};

use python_process::{
    guide_paths, python_mode, resolve_app_dir, resolve_runtime_dir, PythonProcess, PythonState,
    PythonStatus,
};

/// 加载页/命令共享的启动状态快照（事件 + 轮询双通道，避免事件早于页面订阅）。
#[derive(Debug, Clone, Default, Serialize)]
pub struct StartupSnapshot {
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    pub service_ready: bool,
    pub models_all_ready: bool,
    pub models_total: usize,
    pub models_ready: usize,
    pub missing_models: Vec<String>,
    pub port: u16,
}

pub struct StartupStore(pub Mutex<StartupSnapshot>);

/// 前端 `get_app_info` 返回值（版本与路径诊断用）。
#[derive(Debug, Clone, Serialize)]
struct AppInfo {
    version: String,
    app_dir: String,
    runtime_dir: String,
    python_mode: String,
    models_dir: String,
    data_dir: String,
    log_dir: String,
}

fn emit_status(app: &AppHandle, snapshot: StartupSnapshot) {
    if let Some(store) = app.try_state::<Arc<StartupStore>>() {
        if let Ok(mut guard) = store.0.lock() {
            *guard = snapshot.clone();
        }
    }
    if let Err(e) = app.emit("startup-status", &snapshot) {
        log::warn!("广播 startup-status 失败：{e}");
    }
}

fn navigate_to_app(app: &AppHandle, port: u16) {
    let Some(win) = app.get_webview_window(window::MAIN_LABEL) else {
        return;
    };
    let target = format!("http://127.0.0.1:{port}/");
    match target.parse::<tauri::Url>() {
        Ok(url) => {
            if let Err(e) = win.navigate(url) {
                log::error!("导航到后端页面失败（{target}）：{e}");
            }
        }
        Err(e) => log::error!("解析后端地址失败（{target}）：{e}"),
    }
}

/// 汇总模型状态并广播；返回给日志用的摘要。
fn report_model_status(app: &AppHandle, port: u16) -> String {
    match health_check::fetch_models(port, Duration::from_secs(5)) {
        Ok(summary) => {
            let detail = if summary.all_ready() {
                format!("模型全部就绪（{}/{}）", summary.ready, summary.total)
            } else {
                format!(
                    "NOT_READY：缺少模型 {}（{}/{} 就绪）",
                    summary.not_ready.join("、"),
                    summary.ready,
                    summary.total
                )
            };
            emit_status(
                app,
                StartupSnapshot {
                    message: if summary.all_ready() {
                        format!("服务已就绪（端口 {port}）")
                    } else {
                        format!("NOT_READY：缺少模型 {}", summary.not_ready.join("、"))
                    },
                    service_ready: true,
                    models_all_ready: summary.all_ready(),
                    models_total: summary.total,
                    models_ready: summary.ready,
                    missing_models: summary.not_ready,
                    port,
                    ..Default::default()
                },
            );
            detail
        }
        Err(e) => {
            log::warn!("读取 /api/models 失败：{e:#}");
            emit_status(
                app,
                StartupSnapshot {
                    message: format!("服务已就绪（端口 {port}，模型状态未知）"),
                    service_ready: true,
                    models_all_ready: false,
                    port,
                    ..Default::default()
                },
            );
            "模型状态未知".to_string()
        }
    }
}

/// 启动 Python 并等待健康端点，随后导航主窗口。
fn start_python_and_load(app: &AppHandle, state: &Arc<PythonState>) {
    emit_status(
        app,
        StartupSnapshot {
            message: "正在启动本地服务…".into(),
            ..Default::default()
        },
    );

    let started = {
        let mut proc = state.process.lock().unwrap();
        proc.start()
    };
    let port = match started {
        Ok(port) => port,
        Err(e) => {
            log::error!("启动 Python 失败：{e:#}");
            emit_status(
                app,
                StartupSnapshot {
                    message: "启动失败".into(),
                    error: Some(format!("{e:#}")),
                    ..Default::default()
                },
            );
            return;
        }
    };

    log::info!("Python 进程已启动，端口={port}");
    emit_status(
        app,
        StartupSnapshot {
            message: format!("正在等待服务响应（端口 {port}）…"),
            port,
            ..Default::default()
        },
    );

    let timeout_secs = std::env::var("DOCSCAN_STARTUP_TIMEOUT_SECS")
        .ok()
        .and_then(|v| v.parse::<u64>().ok())
        .unwrap_or(300);

    match health_check::wait_for_ready(port, Duration::from_secs(timeout_secs)) {
        Ok(_health) => {
            {
                let mut proc = state.process.lock().unwrap();
                proc.mark_running();
            }
            let detail = report_model_status(app, port);
            log::info!("Python 服务就绪，端口={port}，{detail}");
            navigate_to_app(app, port);
        }
        Err(e) => {
            log::error!("健康检查失败：{e:#}");
            emit_status(
                app,
                StartupSnapshot {
                    message: "启动超时".into(),
                    error: Some(format!("{e:#}")),
                    port,
                    ..Default::default()
                },
            );
        }
    }
}

/// 后台监控：Python 意外退出时最多自动重启 3 次。
fn start_watchdog(app: AppHandle, state: Arc<PythonState>) {
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_secs(2));

        let needs_restart = {
            let mut proc = state.process.lock().unwrap();
            proc.status() == PythonStatus::Running && !proc.is_alive()
        };
        if !needs_restart {
            continue;
        }

        log::warn!("检测到 Python 进程退出，尝试自动重启");
        emit_status(
            &app,
            StartupSnapshot {
                message: "检测到服务退出，正在重启…".into(),
                ..Default::default()
            },
        );

        let restarted = {
            let mut proc = state.process.lock().unwrap();
            proc.try_restart().unwrap_or(false)
        };
        if !restarted {
            emit_status(
                &app,
                StartupSnapshot {
                    message: "已停止自动重启".into(),
                    error: Some("Python 进程多次崩溃，请查看日志后点击「重试启动」。".into()),
                    ..Default::default()
                },
            );
            continue;
        }

        let port = {
            let proc = state.process.lock().unwrap();
            proc.port()
        };
        if health_check::wait_for_ready(port, Duration::from_secs(30)).is_ok() {
            {
                let mut proc = state.process.lock().unwrap();
                proc.mark_running();
            }
            navigate_to_app(&app, port);
            let detail = report_model_status(&app, port);
            log::info!("Python 服务已恢复，端口={port}，{detail}");
        } else {
            emit_status(
                &app,
                StartupSnapshot {
                    message: "重启后服务未就绪".into(),
                    error: Some("自动重启后健康检查仍失败，请查看日志。".into()),
                    port,
                    ..Default::default()
                },
            );
        }
    });
}

/// 找到可打开的放置指南：优先安装版指南，其次模型清单，最后 docs 目录。
fn resolve_guide(app_dir: &Path) -> PathBuf {
    for candidate in guide_paths(app_dir) {
        if candidate.is_file() {
            return candidate;
        }
    }
    app_dir.join("docs")
}

fn open_path_with_notepad(path: &Path) -> std::io::Result<()> {
    std::process::Command::new("notepad.exe").arg(path).spawn()?;
    Ok(())
}

fn open_models_folder(path: &Path) -> Result<String, String> {
    std::fs::create_dir_all(path).map_err(|e| format!("创建模型目录失败：{e}"))?;
    #[cfg(windows)]
    {
        std::process::Command::new("explorer.exe")
            .arg(path)
            .spawn()
            .map_err(|e| format!("打开模型目录失败：{e}"))?;
    }
    #[cfg(not(windows))]
    {
        std::process::Command::new("xdg-open")
            .arg(path)
            .spawn()
            .map_err(|e| format!("打开模型目录失败：{e}"))?;
    }
    Ok(path.display().to_string())
}

// ===== Tauri 命令（build.rs AppManifest 与 capabilities 同步）=====

#[tauri::command]
fn get_app_info() -> AppInfo {
    let app_dir = resolve_app_dir();
    AppInfo {
        version: env!("CARGO_PKG_VERSION").to_string(),
        python_mode: python_mode(&app_dir).to_string(),
        runtime_dir: resolve_runtime_dir(&app_dir).display().to_string(),
        app_dir: app_dir.display().to_string(),
        models_dir: paths::models_dir().display().to_string(),
        data_dir: paths::data_dir().display().to_string(),
        log_dir: paths::log_dir().display().to_string(),
    }
}

#[tauri::command]
fn get_startup_status(store: tauri::State<'_, Arc<StartupStore>>) -> StartupSnapshot {
    store
        .0
        .lock()
        .map(|guard| guard.clone())
        .unwrap_or_default()
}

#[tauri::command]
fn retry_start(app: AppHandle, state: tauri::State<'_, Arc<PythonState>>) -> Result<(), String> {
    {
        let mut proc = state.process.lock().unwrap();
        proc.stop().map_err(|e| format!("{e:#}"))?;
    }
    let handle = app.clone();
    let shared = state.inner().clone();
    std::thread::spawn(move || start_python_and_load(&handle, &shared));
    Ok(())
}

#[tauri::command]
fn open_models_dir() -> Result<String, String> {
    let dir = paths::models_dir();
    std::fs::create_dir_all(paths::model_vlm_dir(&dir)).map_err(|e| format!("创建模型目录失败：{e}"))?;
    std::fs::create_dir_all(paths::model_layout_dir(&dir))
        .map_err(|e| format!("创建模型目录失败：{e}"))?;
    open_models_folder(&dir)
}

#[tauri::command]
fn open_model_guide() -> Result<String, String> {
    let app_dir = resolve_app_dir();
    let guide = resolve_guide(&app_dir);
    if guide.is_file() {
        open_path_with_notepad(&guide).map_err(|e| format!("打开模型放置指南失败：{e}"))?;
        return Ok(guide.display().to_string());
    }
    open_models_folder(&guide)
}

fn setup(app: &mut App) -> Result<(), Box<dyn std::error::Error>> {
    let handle = app.handle().clone();

    let app_dir = resolve_app_dir();
    let runtime_dir = resolve_runtime_dir(&app_dir);
    let log_dir = paths::log_dir();
    let models_dir = paths::models_dir();
    let data_dir = paths::data_dir();

    for dir in [
        &log_dir,
        &models_dir,
        &paths::model_vlm_dir(&models_dir),
        &paths::model_layout_dir(&models_dir),
        &data_dir,
    ] {
        if let Err(e) = std::fs::create_dir_all(dir) {
            log::warn!("创建目录失败 {}：{e}", dir.display());
        }
    }

    log::info!("应用目录：{}", app_dir.display());
    log::info!(
        "运行时目录：{}（形态 {}）",
        runtime_dir.display(),
        python_mode(&app_dir)
    );
    log::info!("模型目录：{}", models_dir.display());
    log::info!("数据目录：{}", data_dir.display());
    log::info!("日志目录：{}", log_dir.display());

    let python_state = Arc::new(PythonState {
        process: Mutex::new(PythonProcess::new(
            runtime_dir,
            app_dir,
            log_dir,
            models_dir,
            data_dir,
        )),
    });
    app.manage(python_state.clone());
    app.manage(Arc::new(StartupStore(Mutex::new(StartupSnapshot::default()))));

    window::build_main_window(&handle)?;

    let startup_handle = handle.clone();
    let startup_state = python_state.clone();
    std::thread::spawn(move || start_python_and_load(&startup_handle, &startup_state));

    start_watchdog(handle, python_state);
    Ok(())
}

// ===== 日志：stdout + logs/docscan-swift-shell.log（5MB × 3 滚动）=====

const SHELL_LOG_MAX_BYTES: u64 = 5 * 1024 * 1024;
const SHELL_LOG_BACKUPS: u32 = 3;

fn rotate_shell_log(path: &std::path::Path) {
    let oldest = path.with_extension(format!("log.{SHELL_LOG_BACKUPS}"));
    let _ = std::fs::remove_file(&oldest);
    for i in (1..SHELL_LOG_BACKUPS).rev() {
        let from = path.with_extension(format!("log.{i}"));
        let to = path.with_extension(format!("log.{}", i + 1));
        if from.exists() {
            let _ = std::fs::rename(&from, &to);
        }
    }
    let _ = std::fs::rename(path, path.with_extension("log.1"));
}

struct DualLogger {
    file: Mutex<Option<std::fs::File>>,
    path: Mutex<Option<std::path::PathBuf>>,
}

impl log::Log for DualLogger {
    fn enabled(&self, _metadata: &log::Metadata) -> bool {
        true
    }

    fn log(&self, record: &log::Record) {
        use std::io::Write;
        let line = format!(
            "[{}] [{}] {}",
            chrono::Local::now().format("%Y-%m-%d %H:%M:%S"),
            record.level(),
            record.args()
        );
        let mut stdout = std::io::stdout();
        let _ = writeln!(stdout, "{line}");
        if let Ok(mut guard) = self.file.lock() {
            if let Some(file) = guard.as_mut() {
                if let Ok(meta) = file.metadata() {
                    if meta.len() > SHELL_LOG_MAX_BYTES {
                        if let Some(p) = self.path.lock().ok().and_then(|p| p.clone()) {
                            let _ = file.flush();
                            *guard = None;
                            rotate_shell_log(&p);
                            if let Ok(new_file) = std::fs::OpenOptions::new()
                                .create(true)
                                .append(true)
                                .open(&p)
                            {
                                *guard = Some(new_file);
                            }
                        }
                    }
                }
                if let Some(file) = guard.as_mut() {
                    let _ = writeln!(file, "{line}");
                }
            }
        }
    }

    fn flush(&self) {
        use std::io::Write;
        if let Ok(mut guard) = self.file.lock() {
            if let Some(file) = guard.as_mut() {
                let _ = file.flush();
            }
        }
    }
}

static LOGGER: OnceLock<Arc<DualLogger>> = OnceLock::new();

fn init_logging() {
    let file = paths::log_dir().join("docscan-swift-shell.log");
    if let Some(parent) = file.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let handle = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&file)
        .ok();
    let logger = Arc::new(DualLogger {
        file: Mutex::new(handle),
        path: Mutex::new(Some(file)),
    });
    let _ = LOGGER.set(logger.clone());
    if let Err(e) = log::set_boxed_logger(Box::new(logger)) {
        eprintln!("日志初始化失败：{e}");
    }
    let level = std::env::var("RUST_LOG")
        .unwrap_or_else(|_| "info".into())
        .to_lowercase();
    log::set_max_level(match level.as_str() {
        "debug" => log::LevelFilter::Debug,
        "trace" => log::LevelFilter::Trace,
        "warn" => log::LevelFilter::Warn,
        "error" => log::LevelFilter::Error,
        _ => log::LevelFilter::Info,
    });
}

fn main() {
    init_logging();

    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            window::show_and_focus(app);
        }))
        .invoke_handler(tauri::generate_handler![
            get_app_info,
            get_startup_status,
            retry_start,
            open_models_dir,
            open_model_guide,
            updater::check_update,
            updater::download_and_install,
        ])
        .setup(setup)
        .build(tauri::generate_context!())
        .expect("启动 Tauri 应用失败")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                let state = app.state::<Arc<PythonState>>();
                let mut proc = state.process.lock().unwrap();
                if let Err(e) = proc.stop() {
                    log::warn!("退出清理 Python 进程失败：{e:#}");
                }
                log::info!("DocScan-Swift 壳已退出");
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn guide_resolution_prefers_existing_file() {
        let base = std::env::temp_dir().join(format!("docscan-guide-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        std::fs::create_dir_all(base.join("docs")).unwrap();
        std::fs::write(base.join("docs").join("MODELS.md"), b"models").unwrap();
        assert_eq!(resolve_guide(&base), base.join("docs").join("MODELS.md"));
        std::fs::write(base.join("docs").join("MODEL_SETUP_GUIDE.md"), b"guide").unwrap();
        assert_eq!(
            resolve_guide(&base),
            base.join("docs").join("MODEL_SETUP_GUIDE.md")
        );
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn guide_resolution_falls_back_to_docs_dir() {
        let base = std::env::temp_dir().join(format!("docscan-guide-empty-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        std::fs::create_dir_all(base.join("docs")).unwrap();
        assert_eq!(resolve_guide(&base), base.join("docs"));
        let _ = std::fs::remove_dir_all(&base);
    }
}
