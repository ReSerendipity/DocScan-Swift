use anyhow::{anyhow, Result};
use serde::{Deserialize, Serialize};
use std::io::{Read, Write};
use std::net::TcpStream;
use std::time::{Duration, Instant};

/// `GET /api/health` 响应（后端契约见 docs/RELEASE_PROFILE.md）。
#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct ServiceHealth {
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub bind: String,
    #[serde(default)]
    pub weights_included: bool,
}

impl ServiceHealth {
    pub fn is_ok(&self) -> bool {
        self.status == "ok"
    }
}

/// `/api/models` 中的单个模型条目（只取壳关心的字段）。
#[derive(Debug, Clone, Default, Deserialize)]
pub struct ModelEntry {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub readiness_status: String,
}

/// `/api/models` 响应。
#[derive(Debug, Clone, Default, Deserialize)]
pub struct ModelsPayload {
    #[serde(default)]
    pub models: Vec<ModelEntry>,
}

/// 壳汇总的模型就绪情况。
#[derive(Debug, Clone, Default, Serialize)]
pub struct ModelsSummary {
    pub total: usize,
    pub ready: usize,
    pub not_ready: Vec<String>,
}

impl ModelsSummary {
    pub fn from_payload(payload: &ModelsPayload) -> Self {
        let mut summary = Self::default();
        for model in &payload.models {
            summary.total += 1;
            if model.readiness_status == "READY" {
                summary.ready += 1;
            } else {
                let name = if model.label.is_empty() {
                    model.id.clone()
                } else {
                    model.label.clone()
                };
                summary.not_ready.push(name);
            }
        }
        summary
    }

    pub fn all_ready(&self) -> bool {
        self.total > 0 && self.not_ready.is_empty()
    }
}

/// 极简本机 HTTP GET：只连 127.0.0.1，读完整响应后拆头/体。
///
/// 不引入 reqwest/tokio：健康检查只访问本机明文 HTTP，减少壳的依赖面与构建时间。
pub fn fetch_health(port: u16, timeout: Duration) -> Result<ServiceHealth> {
    let raw = http_get(port, "/api/health", timeout)?;
    let body = parse_http_body(&raw)?;
    let health: ServiceHealth = serde_json::from_str(&body)
        .map_err(|e| anyhow!("解析 /api/health 失败：{e}；响应体前 160 字符：{}", snippet(&body)))?;
    Ok(health)
}

/// 读取 `/api/models` 并汇总就绪情况。
pub fn fetch_models(port: u16, timeout: Duration) -> Result<ModelsSummary> {
    let raw = http_get(port, "/api/models", timeout)?;
    let body = parse_http_body(&raw)?;
    let payload: ModelsPayload = serde_json::from_str(&body)
        .map_err(|e| anyhow!("解析 /api/models 失败：{e}；响应体前 160 字符：{}", snippet(&body)))?;
    Ok(ModelsSummary::from_payload(&payload))
}

fn http_get(port: u16, path: &str, timeout: Duration) -> Result<String> {
    let addr = std::net::SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&addr, timeout)?;
    stream.set_read_timeout(Some(timeout))?;
    stream.set_write_timeout(Some(timeout))?;
    let request = format!(
        "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\nAccept: application/json\r\n\r\n"
    );
    stream.write_all(request.as_bytes())?;
    let mut raw = String::new();
    stream.read_to_string(&mut raw)?;
    Ok(raw)
}

/// 校验状态行 200 并返回响应体；支持 Content-Length 与 chunked 两种编码。
pub fn parse_http_body(raw: &str) -> Result<String> {
    let (head, body) = raw
        .split_once("\r\n\r\n")
        .ok_or_else(|| anyhow!("响应缺少头部/正文分隔"))?;
    let status_line = head.lines().next().unwrap_or_default();
    if !status_line.starts_with("HTTP/") || !status_line.contains(" 200") {
        return Err(anyhow!("HTTP 状态异常：{status_line}"));
    }
    let chunked = head.lines().any(|line| {
        let lower = line.to_ascii_lowercase();
        lower.starts_with("transfer-encoding:") && lower.contains("chunked")
    });
    if chunked {
        let mut out = String::new();
        let mut rest = body;
        loop {
            let Some((size_line, tail)) = rest.split_once("\r\n") else {
                return Err(anyhow!("chunked 响应截断"));
            };
            let size = usize::from_str_radix(size_line.trim(), 16)
                .map_err(|e| anyhow!("chunked 长度非法：{e}"))?;
            if size == 0 {
                break;
            }
            if tail.len() < size {
                return Err(anyhow!("chunked 数据不足"));
            }
            out.push_str(&tail[..size]);
            rest = tail[size..].strip_prefix("\r\n").unwrap_or(&tail[size..]);
        }
        return Ok(out);
    }
    Ok(body.to_string())
}

fn snippet(body: &str) -> String {
    body.chars().take(160).collect()
}

/// 轮询直到 `/api/health` 可解析且 `status == "ok"`；超时返回最后一次错误。
pub fn wait_for_ready(port: u16, timeout: Duration) -> Result<ServiceHealth> {
    let start = Instant::now();
    let mut last_error = String::from("尚未发起请求");
    while start.elapsed() < timeout {
        match fetch_health(port, Duration::from_secs(3)) {
            Ok(health) if health.is_ok() => return Ok(health),
            Ok(health) => {
                last_error = format!("健康端点状态异常：{}", health.status);
            }
            Err(e) => {
                last_error = format!("{e:#}");
            }
        }
        std::thread::sleep(Duration::from_millis(500));
    }
    Err(anyhow!(
        "服务启动超时（{}s）：{last_error}",
        timeout.as_secs()
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_plain_200_health_body() {
        let raw = "HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: 72\r\n\r\n{\"status\":\"ok\",\"bind\":\"127.0.0.1\",\"weights_included\":false}";
        let body = parse_http_body(raw).unwrap();
        let health: ServiceHealth = serde_json::from_str(&body).unwrap();
        assert!(health.is_ok());
        assert_eq!(health.bind, "127.0.0.1");
        assert!(!health.weights_included);
    }

    #[test]
    fn rejects_non_200() {
        let raw = "HTTP/1.1 503 Service Unavailable\r\ncontent-length: 0\r\n\r\n";
        assert!(parse_http_body(raw).is_err());
    }

    #[test]
    fn decodes_chunked_body() {
        let raw = "HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\n\r\n7\r\n{\"ready\r\n4\r\n\":1}\r\n0\r\n\r\n";
        let body = parse_http_body(raw).unwrap();
        assert_eq!(body.replace("\r\n", ""), "{\"ready\":1}");
    }

    #[test]
    fn missing_header_separator_is_error() {
        assert!(parse_http_body("HTTP/1.1 200 OK").is_err());
    }

    #[test]
    fn models_summary_collects_labels_and_counts() {
        let payload: ModelsPayload = serde_json::from_str(
            r#"{"default_model":"complex","models":[
                {"id":"light","label":"轻档 · LightOnOCR-3-0.8B","readiness_status":"NOT_READY"},
                {"id":"complex","label":"复杂版面 · PaddleOCR-VL-1.6","readiness_status":"READY"}
            ]}"#,
        )
        .unwrap();
        let summary = ModelsSummary::from_payload(&payload);
        assert_eq!(summary.total, 2);
        assert_eq!(summary.ready, 1);
        assert_eq!(summary.not_ready, vec!["轻档 · LightOnOCR-3-0.8B"]);
        assert!(!summary.all_ready());
    }

    #[test]
    fn models_summary_all_ready_requires_entries() {
        let summary = ModelsSummary::default();
        assert!(!summary.all_ready());
    }

    #[test]
    fn non_ok_health_is_rejected_by_wait_contract() {
        let health = ServiceHealth {
            status: "starting".into(),
            ..Default::default()
        };
        assert!(!health.is_ok());
    }
}
