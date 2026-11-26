//! 完整资产集自更新路线：官网与客户端「检查更新」共用同一套 Release 资产。
//!
//! 本仓完整负载是 `DocScan-Swift-Setup-v<version>.exe` + 同目录的
//! `DocScan-Swift-Data.7z.001..NNN`（安装器从 `$EXEDIR` 读取全部数据卷，缺卷即 Abort）
//! + `SHA256SUMS`。缺 Setup、缺 `.001`、卷号断号、缺清单均直接失败，不回退增量 zip。
//!
//! 七步链路：检测 → 提示 → 用户授权 → 下载完整资产集 + 逐文件 SHA256 → 应用有序退出 →
//! NSIS `/S /RELAUNCH` 安装 → 安装器自动重启应用（第 7 步）。
//! 自写 NSIS 不认 Tauri 官方 `/ARGS`，因此使用自定义 `/RELAUNCH` 标志。

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::Command;

use anyhow::{anyhow, Context, Result};
use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter};

use crate::paths;

/// 发布资产精确名：不再回退任何增量 zip（单一路线契约）。
const ASSET_TEMPLATE: &str = "DocScan-Swift-Setup-v{version}.exe";
const DATA_PREFIX: &str = "DocScan-Swift-Data.7z.";
const SUMS_NAME: &str = "SHA256SUMS";
const RELEASES_API: &str = "https://api.github.com/repos/ReSerendipity/DocScan-Swift/releases/latest";
const UPDATES_DIR_ENV: &str = "DOCSCAN_UPDATES_DIR";

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdateAsset {
    pub name: String,
    pub url: String,
    pub size: u64,
}

/// 前端「检查更新 → 安装」共享的完整资产集描述。
#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdateInfo {
    pub current: String,
    pub version: String,
    pub notes: String,
    pub assets: Vec<UpdateAsset>,
    pub total_bytes: u64,
}

#[derive(Debug, Deserialize)]
struct GhAsset {
    name: String,
    browser_download_url: String,
    #[serde(default)]
    size: u64,
}

#[derive(Debug, Deserialize)]
struct GhRelease {
    tag_name: String,
    #[serde(default)]
    body: Option<String>,
    #[serde(default)]
    assets: Vec<GhAsset>,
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

/// `DocScan-Swift-Data.7z.001..NNN` 的卷号；非标准三位卷名一律不认。
fn volume_number(name: &str) -> Option<u32> {
    let suffix = name.strip_prefix(DATA_PREFIX)?;
    if suffix.len() != 3 || !suffix.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    suffix.parse::<u32>().ok()
}

/// 资产清单的唯一真源校验：`resolve_assets` 与安装入口共用同一套规则。
///
/// - 版本必须是三段数字；
/// - 必须且只能有一个 `<App>-Setup-v<version>.exe` 与一个 `SHA256SUMS`；
/// - 数据分卷必须从 `.001` 起连续、无断号；
/// - 不允许未知资产名（含路径分隔符），下载地址必须是 https。
fn validate_assets(version: &str, assets: &[UpdateAsset]) -> Result<()> {
    if parse_version(version).is_none() {
        return Err(anyhow!("更新版本号不是合法的三段版本：{version}"));
    }
    let wanted_setup = asset_name(version);
    let mut setup_count = 0usize;
    let mut sums_count = 0usize;
    let mut volume_numbers: Vec<(u32, &str)> = Vec::new();
    for asset in assets {
        if !asset.url.starts_with("https://") {
            return Err(anyhow!(
                "{} 的下载地址不是 https：{}",
                asset.name,
                asset.url
            ));
        }
        if asset.name == wanted_setup {
            setup_count += 1;
        } else if asset.name == SUMS_NAME {
            sums_count += 1;
        } else if let Some(number) = volume_number(&asset.name) {
            volume_numbers.push((number, asset.name.as_str()));
        } else {
            return Err(anyhow!("资产集含未知文件：{}", asset.name));
        }
    }
    if setup_count != 1 {
        return Err(anyhow!(
            "资产集必须且只能有唯一完整安装包 {wanted_setup}（实际 {setup_count} 个）"
        ));
    }
    if sums_count != 1 {
        return Err(anyhow!(
            "资产集必须且只能有唯一 {SUMS_NAME}（实际 {sums_count} 个）"
        ));
    }
    if volume_numbers.is_empty() {
        return Err(anyhow!("资产集缺少数据分卷 {DATA_PREFIX}001..NNN"));
    }
    volume_numbers.sort_by_key(|(number, _)| *number);
    for (index, (number, name)) in volume_numbers.iter().enumerate() {
        let expected = index as u32 + 1;
        if *number != expected {
            return Err(anyhow!(
                "数据分卷断号：期望 {DATA_PREFIX}{expected:03}，实际 {name}"
            ));
        }
    }
    Ok(())
}

/// 从 Release 提取唯一完整资产集；无关资产（旧 Setup、增量 zip）忽略，不回退。
fn resolve_assets(release: &GhRelease) -> Result<UpdateInfo> {
    let version = release.tag_name.trim().trim_start_matches('v').to_string();
    let wanted_setup = asset_name(&version);

    let mut setup: Vec<UpdateAsset> = Vec::new();
    let mut sums: Vec<UpdateAsset> = Vec::new();
    let mut volumes: Vec<(u32, UpdateAsset)> = Vec::new();
    for asset in &release.assets {
        let entry = UpdateAsset {
            name: asset.name.clone(),
            url: asset.browser_download_url.clone(),
            size: asset.size,
        };
        if asset.name == wanted_setup {
            setup.push(entry);
        } else if let Some(number) = volume_number(&asset.name) {
            volumes.push((number, entry));
        } else if asset.name == SUMS_NAME {
            sums.push(entry);
        }
    }

    volumes.sort_by_key(|(number, _)| *number);
    let mut assets = Vec::with_capacity(volumes.len() + 2);
    assets.append(&mut setup);
    assets.extend(volumes.into_iter().map(|(_, asset)| asset));
    assets.append(&mut sums);
    validate_assets(&version, &assets)?;

    let total_bytes = assets.iter().map(|asset| asset.size).sum();
    Ok(UpdateInfo {
        current: env!("CARGO_PKG_VERSION").to_string(),
        version,
        notes: release.body.clone().unwrap_or_default(),
        assets,
        total_bytes,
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

/// 更新根目录：`%LOCALAPPDATA%\DocScan-Swift\updates`，可用 `DOCSCAN_UPDATES_DIR` 覆盖（测试用）。
fn updates_root() -> PathBuf {
    paths::env_path(UPDATES_DIR_ENV, paths::local_app_dir().join("updates"))
}

/// 同一版本的资产必须全部落到同一个 `<root>\<version>` 目录（NSIS 只从 `$EXEDIR` 找分卷）。
fn version_dir(root: &Path, version: &str) -> PathBuf {
    root.join(version)
}

/// 下载中的临时文件：`<name>.part`，落盘成功后再原子改名到正式名。
fn part_path(target: &Path) -> PathBuf {
    let mut name = target
        .file_name()
        .map(|value| value.to_os_string())
        .unwrap_or_default();
    name.push(".part");
    target.with_file_name(name)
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

/// 严格解析 SHA256SUMS：`<64 hex>  <name>`，允许 `*name` 二进制前缀，重复/畸形行直接失败。
fn parse_sums(text: &str) -> Result<BTreeMap<String, String>> {
    let mut sums = BTreeMap::new();
    for (index, raw) in text.lines().enumerate() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let mut fields = line.split_whitespace();
        let hash = fields.next().unwrap_or_default();
        let name = fields.next().unwrap_or_default().trim_start_matches('*');
        if name.is_empty() {
            return Err(anyhow!("SHA256SUMS 第 {} 行缺少文件名", index + 1));
        }
        if hash.len() != 64 || !hash.chars().all(|c| c.is_ascii_hexdigit()) {
            return Err(anyhow!("SHA256SUMS 第 {} 行校验值格式错误", index + 1));
        }
        if sums.insert(name.to_string(), hash.to_lowercase()).is_some() {
            return Err(anyhow!("SHA256SUMS 重复列出 {name}"));
        }
    }
    if sums.is_empty() {
        return Err(anyhow!("SHA256SUMS 为空或格式不符"));
    }
    Ok(sums)
}

/// 下载到 `<name>.part`，成功后改名正式名；curl 直写文件，2GB 分卷不进内存。
fn download_asset_curl(asset: &UpdateAsset, dir: &Path) -> Result<PathBuf> {
    let target = dir.join(&asset.name);
    let part = part_path(&target);
    let _ = std::fs::remove_file(&part);
    let part_arg = part.to_string_lossy().to_string();
    if let Err(e) = curl_output(&[
        "-fsSL",
        "--connect-timeout",
        "30",
        "--retry",
        "4",
        "--retry-delay",
        "5",
        "-o",
        &part_arg,
        &asset.url,
    ]) {
        let _ = std::fs::remove_file(&part);
        return Err(e).with_context(|| format!("下载 {} 失败", asset.name));
    }

    let written = std::fs::metadata(&part)
        .with_context(|| format!("读取 {} 大小失败", asset.name))?
        .len();
    if asset.size > 0 && written != asset.size {
        let _ = std::fs::remove_file(&part);
        return Err(anyhow!(
            "{} 大小不符：期望 {} 字节，实际 {} 字节",
            asset.name,
            asset.size,
            written
        ));
    }
    finalize_download(&part, &target)?;
    Ok(target)
}

/// 原子改名：失败不留下半成品正式文件。
fn finalize_download(part: &Path, target: &Path) -> Result<()> {
    std::fs::rename(part, target)
        .with_context(|| format!("重命名 {} 失败", part.display()))?;
    Ok(())
}

/// 逐文件校验 Setup 与全部分卷：清单缺项、哈希不符、清单多列都失败。
/// `SHA256SUMS` 自身不在清单内，只作为校验依据，不参与逐文件比对。
fn verify_downloads(dir: &Path, assets: &[UpdateAsset], sums: &BTreeMap<String, String>) -> Result<()> {
    for asset in assets {
        if asset.name == SUMS_NAME {
            continue;
        }
        let expected = sums
            .get(&asset.name)
            .ok_or_else(|| anyhow!("SHA256SUMS 缺少 {}", asset.name))?;
        let actual = hash_sha256(&dir.join(&asset.name))
            .with_context(|| format!("计算 {} SHA256 失败", asset.name))?;
        if !actual.eq_ignore_ascii_case(expected) {
            return Err(anyhow!(
                "{} SHA256 不匹配：期望 {}，实际 {}",
                asset.name,
                expected,
                actual
            ));
        }
    }
    for name in sums.keys() {
        if name == SUMS_NAME {
            continue;
        }
        if !assets.iter().any(|asset| &asset.name == name) {
            return Err(anyhow!("SHA256SUMS 列出了未下载的资产 {name}"));
        }
    }
    Ok(())
}

#[tauri::command]
pub fn check_update() -> Result<Option<UpdateInfo>, String> {
    let body = curl_output(&["-fsSL", "--max-time", "15", RELEASES_API])
        .map_err(|e| format!("检查更新失败：{e}"))?;
    let release: GhRelease =
        serde_json::from_slice(&body).map_err(|e| format!("Release JSON 解析失败：{e}"))?;
    let info = resolve_assets(&release).map_err(|e| format!("{e}"))?;
    if is_newer(&info.version, &info.current) {
        Ok(Some(info))
    } else {
        Ok(None)
    }
}

#[cfg(windows)]
fn launch_installer(exe: &Path) -> Result<()> {
    use std::os::windows::process::CommandExt;
    const DETACHED_PROCESS: u32 = 0x0000_0008;
    const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
    let mut command = Command::new(exe);
    command
        .args(installer_args())
        .creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP);
    command.spawn().context("启动静默安装器失败")?;
    Ok(())
}

#[cfg(not(windows))]
fn launch_installer(exe: &Path) -> Result<()> {
    let mut command = Command::new(exe);
    command.args(installer_args());
    command.spawn().context("启动安装器失败")?;
    Ok(())
}

/// 下载全量资产 → 逐文件校验 → 发完事件 → 启动安装器（`/S /RELAUNCH`）→ 退出本进程。
///
/// 前端回传的资产集不可信：安装入口必须按与 `resolve_assets` 相同的规则重新校验，
/// 防止被篡改成缺卷、夹带未知文件或 http/file 下载源。
#[tauri::command]
pub fn download_and_install(app: AppHandle, info: UpdateInfo) -> Result<(), String> {
    validate_assets(&info.version, &info.assets).map_err(|e| format!("{e}"))?;
    let dir = version_dir(&updates_root(), &info.version);
    std::fs::create_dir_all(&dir)
        .map_err(|e| format!("创建更新目录 {} 失败：{e}", dir.display()))?;

    let total = info.assets.len();
    for (index, asset) in info.assets.iter().enumerate() {
        download_asset_curl(asset, &dir).map_err(|e| format!("{e:#}"))?;
        let _ = app.emit(
            "update-progress",
            serde_json::json!({
                "ratio": (index + 1) as f64 / total as f64,
                "index": index + 1,
                "total": total,
                "file": asset.name,
            }),
        );
    }

    let sums_text = std::fs::read_to_string(dir.join(SUMS_NAME))
        .map_err(|e| format!("读取 {SUMS_NAME} 失败：{e}"))?;
    let sums = parse_sums(&sums_text).map_err(|e| format!("{e}"))?;
    verify_downloads(&dir, &info.assets, &sums).map_err(|e| format!("{e:#}"))?;

    // 所有事件必须在 spawn 安装器前发完：安装器会杀掉本进程。
    let _ = app.emit(
        "update-installing",
        serde_json::json!({ "message": "应用即将关闭，安装程序将自动完成更新并重新启动。" }),
    );

    let setup = dir.join(asset_name(&info.version));
    launch_installer(&setup).map_err(|e| format!("{e:#}"))?;
    // 事件已发出、安装器已独立存活；将死的应用无法完成第 7 步，交给安装器。
    std::process::exit(0);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn release_json(assets: &str, tag: &str) -> GhRelease {
        serde_json::from_str(&format!(
            r#"{{"tag_name":"{tag}","body":"notes","assets":[{assets}]}}"#
        ))
        .unwrap()
    }

    fn asset_json(name: &str, url: &str, size: u64) -> String {
        format!(
            r#"{{"name":"{name}","browser_download_url":"{url}","size":{size}}}"#
        )
    }

    fn complete_release() -> GhRelease {
        let assets = [
            asset_json("DocScan-Swift-Setup-v0.2.0.exe", "https://x/setup", 11),
            asset_json("DocScan-Swift-Data.7z.001", "https://x/001", 22),
            asset_json("DocScan-Swift-Data.7z.002", "https://x/002", 33),
            asset_json("SHA256SUMS", "https://x/sums", 44),
            asset_json("DocScan-Swift-Setup-v0.1.9.exe", "https://x/old", 55),
            asset_json("app-v0.2.0.zip", "https://x/zip", 66),
        ]
        .join(",");
        release_json(&assets, "v0.2.0")
    }

    fn temp_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("docscan-updater-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn https_asset(name: &str, size: u64) -> UpdateAsset {
        UpdateAsset {
            name: name.to_string(),
            url: format!("https://x/{name}"),
            size,
        }
    }

    /// 安装入口可直接收到的「完整资产集」样例（3 卷，便于制造断号）。
    fn complete_assets() -> Vec<UpdateAsset> {
        vec![
            https_asset("DocScan-Swift-Setup-v0.2.0.exe", 11),
            https_asset("DocScan-Swift-Data.7z.001", 22),
            https_asset("DocScan-Swift-Data.7z.002", 33),
            https_asset("DocScan-Swift-Data.7z.003", 44),
            https_asset("SHA256SUMS", 55),
        ]
    }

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
    fn accepts_complete_asset_set_in_download_order() {
        let info = resolve_assets(&complete_release()).unwrap();
        let names: Vec<&str> = info.assets.iter().map(|a| a.name.as_str()).collect();
        assert_eq!(
            names,
            vec![
                "DocScan-Swift-Setup-v0.2.0.exe",
                "DocScan-Swift-Data.7z.001",
                "DocScan-Swift-Data.7z.002",
                "SHA256SUMS",
            ]
        );
        assert_eq!(info.version, "0.2.0");
        assert_eq!(info.notes, "notes");
        assert_eq!(info.total_bytes, 11 + 22 + 33 + 44);
    }

    #[test]
    fn validate_accepts_complete_asset_list() {
        assert!(validate_assets("0.2.0", &complete_assets()).is_ok());
    }

    #[test]
    fn validate_rejects_tampered_list_missing_a_volume() {
        let mut assets = complete_assets();
        assets.retain(|asset| asset.name != "DocScan-Swift-Data.7z.002");
        let error = validate_assets("0.2.0", &assets).unwrap_err();
        assert!(error.to_string().contains("断号"), "{error}");
    }

    #[test]
    fn validate_rejects_tampered_list_with_unknown_file() {
        let mut assets = complete_assets();
        assets.push(https_asset("DocScan-Swift-Data.7z.001/../payload.exe", 1));
        let error = validate_assets("0.2.0", &assets).unwrap_err();
        assert!(error.to_string().contains("未知文件"), "{error}");

        let mut assets = complete_assets();
        assets.push(https_asset("app-v0.2.0.zip", 1));
        let error = validate_assets("0.2.0", &assets).unwrap_err();
        assert!(error.to_string().contains("未知文件"), "{error}");
    }

    #[test]
    fn validate_rejects_non_https_urls() {
        for url in ["http://x/setup.exe", "file:///C:/tmp/setup.exe"] {
            let mut assets = complete_assets();
            assets[0].url = url.to_string();
            let error = validate_assets("0.2.0", &assets).unwrap_err();
            assert!(error.to_string().contains("https"), "{url}: {error}");
        }
    }

    #[test]
    fn validate_requires_unique_setup_and_manifest() {
        let mut assets = complete_assets();
        assets.push(https_asset(SUMS_NAME, 1));
        let error = validate_assets("0.2.0", &assets).unwrap_err();
        assert!(error.to_string().contains(SUMS_NAME), "{error}");

        let mut assets = complete_assets();
        assets.push(https_asset("DocScan-Swift-Setup-v0.2.0.exe", 1));
        let error = validate_assets("0.2.0", &assets).unwrap_err();
        assert!(error.to_string().contains("完整安装包"), "{error}");
    }

    #[test]
    fn rejects_missing_setup_or_stray_exe() {
        let assets = [
            asset_json("DocScan-Swift-Data.7z.001", "https://x/001", 1),
            asset_json("SHA256SUMS", "https://x/sums", 1),
            asset_json("DocScan-Swift-Setup-v0.1.9.exe", "https://x/old", 1),
            asset_json("app-v0.2.0.zip", "https://x/zip", 1),
        ]
        .join(",");
        let error = resolve_assets(&release_json(&assets, "v0.2.0")).unwrap_err();
        assert!(error.to_string().contains("完整安装包"));
    }

    #[test]
    fn rejects_missing_first_volume() {
        let assets = [
            asset_json("DocScan-Swift-Setup-v0.2.0.exe", "https://x/setup", 1),
            asset_json("DocScan-Swift-Data.7z.002", "https://x/002", 1),
            asset_json("SHA256SUMS", "https://x/sums", 1),
        ]
        .join(",");
        let error = resolve_assets(&release_json(&assets, "v0.2.0")).unwrap_err();
        assert!(error.to_string().contains("断号"), "{error}");
    }

    #[test]
    fn rejects_volume_gap() {
        let assets = [
            asset_json("DocScan-Swift-Setup-v0.2.0.exe", "https://x/setup", 1),
            asset_json("DocScan-Swift-Data.7z.001", "https://x/001", 1),
            asset_json("DocScan-Swift-Data.7z.003", "https://x/003", 1),
            asset_json("SHA256SUMS", "https://x/sums", 1),
        ]
        .join(",");
        let error = resolve_assets(&release_json(&assets, "v0.2.0")).unwrap_err();
        assert!(error.to_string().contains("断号"), "{error}");
    }

    #[test]
    fn rejects_missing_sums() {
        let assets = [
            asset_json("DocScan-Swift-Setup-v0.2.0.exe", "https://x/setup", 1),
            asset_json("DocScan-Swift-Data.7z.001", "https://x/001", 1),
        ]
        .join(",");
        let error = resolve_assets(&release_json(&assets, "v0.2.0")).unwrap_err();
        assert!(error.to_string().contains(SUMS_NAME), "{error}");
    }

    #[test]
    fn version_dir_groups_all_assets_under_version() {
        let root = Path::new(r"C:\Users\demo\AppData\Local\DocScan-Swift\updates");
        assert_eq!(
            version_dir(root, "0.2.0"),
            PathBuf::from(r"C:\Users\demo\AppData\Local\DocScan-Swift\updates\0.2.0")
        );
    }

    #[test]
    fn downloads_use_part_file_then_atomic_rename() {
        let dir = temp_dir("atomic");
        let part = part_path(&dir.join("DocScan-Swift-Data.7z.002"));
        assert!(part.to_string_lossy().ends_with("DocScan-Swift-Data.7z.002.part"));
        std::fs::write(&part, b"partial").unwrap();
        let target = dir.join("DocScan-Swift-Data.7z.002");
        std::fs::write(&target, b"stale").unwrap();
        finalize_download(&part, &target).unwrap();
        assert!(!part.exists());
        assert_eq!(std::fs::read(&target).unwrap(), b"partial");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn download_streams_to_part_then_final_name_without_network() {
        let dir = temp_dir("download");
        let source = dir.join("source.bin");
        std::fs::write(&source, b"payload-bytes").unwrap();
        let url = format!(
            "file:///{}",
            source.to_string_lossy().replace('\\', "/")
        );
        let asset = UpdateAsset {
            name: "DocScan-Swift-Data.7z.001".into(),
            url,
            size: 13,
        };
        let target = download_asset_curl(&asset, &dir).unwrap();
        assert_eq!(target.file_name().unwrap(), "DocScan-Swift-Data.7z.001");
        assert_eq!(std::fs::read(&target).unwrap(), b"payload-bytes");
        assert!(!part_path(&target).exists());

        // 大小不符：失败且不留下正式文件。
        let truncated = UpdateAsset {
            name: "DocScan-Swift-Data.7z.002".into(),
            url: asset.url.clone(),
            size: 99,
        };
        assert!(download_asset_curl(&truncated, &dir).is_err());
        assert!(!dir.join("DocScan-Swift-Data.7z.002").exists());

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn sha256_sums_parser_is_exact() {
        let hash = "a".repeat(64);
        let sums = format!("{hash}  DocScan-Swift-Setup-v0.2.0.exe\n");
        let parsed = parse_sums(&sums).unwrap();
        assert_eq!(
            parsed.get("DocScan-Swift-Setup-v0.2.0.exe").map(String::as_str),
            Some(hash.as_str())
        );
        assert!(parse_sums("not-a-hash  file.exe\n").is_err());
        assert!(parse_sums(&format!("{hash}  same\n{hash}  same\n")).is_err());
    }

    #[test]
    fn verify_downloads_checks_every_file_against_sums() {
        let dir = temp_dir("verify-ok");
        let setup = dir.join("DocScan-Swift-Setup-v0.2.0.exe");
        let volume = dir.join("DocScan-Swift-Data.7z.001");
        std::fs::write(&setup, b"setup-bytes").unwrap();
        std::fs::write(&volume, b"volume-bytes").unwrap();
        let assets = vec![
            UpdateAsset {
                name: "DocScan-Swift-Setup-v0.2.0.exe".into(),
                url: "https://x/setup".into(),
                size: 11,
            },
            UpdateAsset {
                name: "DocScan-Swift-Data.7z.001".into(),
                url: "https://x/001".into(),
                size: 12,
            },
        ];
        let mut sums = BTreeMap::new();
        sums.insert(
            "DocScan-Swift-Setup-v0.2.0.exe".to_string(),
            hash_sha256(&setup).unwrap(),
        );
        sums.insert(
            "DocScan-Swift-Data.7z.001".to_string(),
            hash_sha256(&volume).unwrap(),
        );
        assert!(verify_downloads(&dir, &assets, &sums).is_ok());

        // 分卷被篡改 → 失败。
        std::fs::write(&volume, b"tampered").unwrap();
        assert!(verify_downloads(&dir, &assets, &sums).is_err());

        // 清单缺项 → 失败（即便文件都在）。
        sums.remove("DocScan-Swift-Data.7z.001");
        assert!(verify_downloads(&dir, &assets, &sums).is_err());

        // 清单多列未下载资产 → 失败。
        let mut extra = BTreeMap::new();
        extra.insert(
            "DocScan-Swift-Setup-v0.2.0.exe".to_string(),
            hash_sha256(&setup).unwrap(),
        );
        extra.insert(
            "DocScan-Swift-Data.7z.001".to_string(),
            hash_sha256(&volume).unwrap(),
        );
        extra.insert("ghost.exe".to_string(), "b".repeat(64));
        assert!(verify_downloads(&dir, &assets, &extra).is_err());

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn manifest_asset_is_verified_by_itself_not_against_itself() {
        let dir = temp_dir("verify-manifest");
        let setup = dir.join("DocScan-Swift-Setup-v0.2.0.exe");
        let volume = dir.join("DocScan-Swift-Data.7z.001");
        let sums_path = dir.join(SUMS_NAME);
        std::fs::write(&setup, b"setup-bytes").unwrap();
        std::fs::write(&volume, b"volume-bytes").unwrap();
        let sums_text = format!(
            "{}  DocScan-Swift-Setup-v0.2.0.exe\n{}  DocScan-Swift-Data.7z.001\n",
            hash_sha256(&setup).unwrap(),
            hash_sha256(&volume).unwrap()
        );
        std::fs::write(&sums_path, &sums_text).unwrap();

        let assets = vec![
            UpdateAsset {
                name: "DocScan-Swift-Setup-v0.2.0.exe".into(),
                url: "https://x/setup".into(),
                size: 11,
            },
            UpdateAsset {
                name: "DocScan-Swift-Data.7z.001".into(),
                url: "https://x/001".into(),
                size: 12,
            },
            UpdateAsset {
                name: SUMS_NAME.to_string(),
                url: "https://x/sums".into(),
                size: sums_text.len() as u64,
            },
        ];
        let sums = parse_sums(&sums_text).unwrap();
        assert!(verify_downloads(&dir, &assets, &sums).is_ok());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
