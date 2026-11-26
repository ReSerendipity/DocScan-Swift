//! 单一完整包更新路线：官网与客户端「检查更新」共用同一个 NSIS exe。
//!
//! 七步链路：检测 → 提示 → 用户授权 → 下载完整包 + SHA256 → 应用有序退出 →
//! NSIS `/S /RELAUNCH` 安装 → 安装器自动重启应用（第 7 步）。
//! 自写 NSIS 不认 Tauri 官方 `/ARGS`，因此使用自定义 `/RELAUNCH` 标志。

use std::path::{Path, PathBuf};
use std::process::Command;

use anyhow::{anyhow, Result};
use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter};

/// 发布资产精确名：不再回退任何增量 zip（单一路线契约）。
const ASSET_TEMPLATE: &str = "DocScan-Swift-Setup-v{version}.exe";
const RELEASES_API: &str = "https://api.github.com/repos/ReSerendipity/DocScan-Swift/releases/latest";

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdateInfo {
    pub current: String,
    pub version: String,
    pub asset_name: String,
    pub asset_url: String,
    pub sha256_url: String,
    pub size: u64,
}

/// 传给自写 NSIS 的静默安装 + 自动重启参数。
fn installer_args() -> Vec<&'static str> {
    vec!["/S", "/RELAUNCH"]
}

fn parse_version(raw: &str) -> Option<(u64, u64, u64)> {
    let trimmed = raw.trim().trim_start_matches('v');
    let mut parts = trimmed.split('.');
    let major = parts.next()?.parse().ok()?;
    let minor = parts.next()?.parse().ok()?;
    let patch = parts.next()?.parse().ok()?;
    Some((major, minor, patch))
}

fn is_newer(latest: &str, current: &str) -> bool {
    match (parse_version(latest), parse_version(current)) {
        (Some(a), Some(b)) => a > b,
        _ => false,
    }
}

fn asset_name(version: &str) -> String {
    ASSET_TEMPLATE.replace("{version}", version)
}

fn find_asset_url(release: &serde_json::Value, name: &str) -> Option<String> {
    let assets = release.get("assets")?.as_array()?;
    assets.iter().find_map(|asset| {
        let candidate = asset.get("name")?.as_str()?;
        if candidate == name {
            asset.get("browser_download_url")?.as_str().map(str::to_owned)
        } else {
            None
        }
    })
}

fn sha256_from_sums(text: &str, name: &str) -> Option<String> {
    text.lines().find_map(|line| {
        let mut parts = line.split_whitespace();
        let hash = parts.next()?;
        let filename = parts.next()?.trim_start_matches('*');
        if filename == name && hash.len() == 64 {
            Some(hash.to_lowercase())
        } else {
            None
        }
    })
}

fn curl_output(args: &[&str]) -> Result<Vec<u8>> {
    let output = Command::new("curl.exe")
        .args(args)
        .output()
        .map_err(|e| anyhow!("curl 启动失败：{e}"))?;
    if !output.status.success() {
        return Err(anyhow!(
            "curl 失败（code={:?}）：{}",
            output.status.code(),
            String::from_utf8_lossy(&output.stderr).trim()
        ));
    }
    Ok(output.stdout)
}

fn update_dir() -> Result<PathBuf> {
    let local = std::env::var_os("LOCALAPPDATA")
        .ok_or_else(|| anyhow!("未找到 LOCALAPPDATA"))?;
    Ok(PathBuf::from(local).join("DocScan-Swift").join("updates"))
}

#[tauri::command]
pub fn check_update() -> Result<Option<UpdateInfo>, String> {
    let body = curl_output(&["-fsSL", "--max-time", "15", RELEASES_API])
        .map_err(|e| format!("检查更新失败：{e}"))?;
    let release: serde_json::Value =
        serde_json::from_slice(&body).map_err(|e| format!("Release JSON 解析失败：{e}"))?;
    let current = env!("CARGO_PKG_VERSION").to_string();
    let tag = release
        .get("tag_name")
        .and_then(|v| v.as_str())
        .ok_or_else(|| "Release 缺少 tag_name".to_string())?;
    let version = tag.trim_start_matches('v').to_string();
    if !is_newer(&version, &current) {
        return Ok(None);
    }
    let name = asset_name(&version);
    let asset_url = find_asset_url(&release, &name)
        .ok_or_else(|| format!("Release 缺少单一完整包资产：{name}"))?;
    let sha256_url = find_asset_url(&release, "SHA256SUMS")
        .ok_or_else(|| "Release 缺少 SHA256SUMS 资产".to_string())?;
    let size = release
        .get("assets")
        .and_then(|v| v.as_array())
        .and_then(|assets| assets.iter().find(|a| a.get("name").and_then(|v| v.as_str()) == Some(name.as_str())))
        .and_then(|a| a.get("size"))
        .and_then(|v| v.as_u64())
        .unwrap_or(0);
    Ok(Some(UpdateInfo {
        current,
        version,
        asset_name: name,
        asset_url,
        sha256_url,
        size,
    }))
}

fn download(url: &str, target: &Path) -> Result<()> {
    let path = target.to_string_lossy();
    curl_output(&["-fsSL", "--max-time", "900", "-o", &path, url])?;
    Ok(())
}

fn hash_sha256(path: &Path) -> Result<String> {
    let output = Command::new("certutil")
        .arg("-hashfile")
        .arg(path)
        .arg("SHA256")
        .output()
        .map_err(|e| anyhow!("certutil 启动失败：{e}"))?;
    if !output.status.success() {
        return Err(anyhow!("certutil 计算 SHA256 失败"));
    }
    let text = String::from_utf8_lossy(&output.stdout);
    text.lines()
        .map(str::trim)
        .find(|line| line.len() == 64 && line.chars().all(|c| c.is_ascii_hexdigit()))
        .map(|line| line.to_lowercase())
        .ok_or_else(|| anyhow!("certutil 输出中没有 SHA256"))
}

#[tauri::command]
pub fn download_and_install(app: AppHandle, info: UpdateInfo) -> Result<(), String> {
    let dir = update_dir().map_err(|e| e.to_string())?;
    std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let installer = dir.join(&info.asset_name);
    let sums = dir.join("SHA256SUMS.update");
    download(&info.asset_url, &installer).map_err(|e| e.to_string())?;
    download(&info.sha256_url, &sums).map_err(|e| e.to_string())?;
    let expected = std::fs::read_to_string(&sums)
        .ok()
        .and_then(|text| sha256_from_sums(&text, &info.asset_name))
        .ok_or_else(|| "SHA256SUMS 中没有安装包校验值".to_string())?;
    let actual = hash_sha256(&installer).map_err(|e| e.to_string())?;
    if expected != actual {
        return Err(format!("SHA256 不匹配：expected={expected} actual={actual}"));
    }

    // 所有事件必须在 spawn 安装器前发完：安装器会杀掉本进程。
    let _ = app.emit(
        "update-installing",
        serde_json::json!({ "message": "应用即将关闭，安装程序将自动完成更新并重新启动。" }),
    );

    let mut command = Command::new(&installer);
    command.args(installer_args());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const DETACHED_PROCESS: u32 = 0x0000_0008;
        const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
        command.creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP);
    }
    command.spawn().map_err(|e| e.to_string())?;
    std::process::exit(0);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn installer_args_include_silent_and_relaunch() {
        assert_eq!(installer_args(), vec!["/S", "/RELAUNCH"]);
    }

    #[test]
    fn version_compare_handles_current_and_newer() {
        assert!(is_newer("0.1.1", "0.1.0"));
        assert!(is_newer("v1.0.0", "0.9.9"));
        assert!(!is_newer("0.1.0", "0.1.0"));
        assert!(!is_newer("bad", "0.1.0"));
    }

    #[test]
    fn asset_name_is_exact_full_installer() {
        assert_eq!(asset_name("0.2.0"), "DocScan-Swift-Setup-v0.2.0.exe");
        assert!(!asset_name("0.2.0").ends_with(".zip"));
    }

    #[test]
    fn sha256_sums_parser_is_exact() {
        let hash = "a".repeat(64);
        let sums = format!("{hash}  DocScan-Swift-Setup-v0.2.0.exe\n");
        assert_eq!(
            sha256_from_sums(&sums, "DocScan-Swift-Setup-v0.2.0.exe"),
            Some(hash)
        );
        assert_eq!(sha256_from_sums(&sums, "missing.exe"), None);
    }
}
