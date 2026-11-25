from __future__ import annotations

import base64
import ipaddress
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from docscan_swift.adapters.base import ModelStatus, OCRAdapter, OCRResult
from docscan_swift.config import Settings
from docscan_swift.errors import AdapterError
from docscan_swift.outputs import parse_lighton_result


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AdapterError("Redirects from the local model service are not allowed.")


def validate_loopback_url(raw: str) -> str:
    parsed = urlsplit(raw)
    if parsed.scheme != "http" or not parsed.hostname:
        raise AdapterError("The LightOnOCR endpoint must be an http URL on a loopback address.")
    if parsed.username is not None or parsed.password is not None:
        raise AdapterError("Credentials are not allowed in the LightOnOCR endpoint URL.")
    if parsed.query or parsed.fragment:
        raise AdapterError("The LightOnOCR endpoint URL must not contain a query or fragment.")
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError as exc:
        raise AdapterError("The LightOnOCR endpoint must use a literal loopback IP address.") from exc
    if not address.is_loopback:
        raise AdapterError("The LightOnOCR endpoint must use a loopback IP address.")
    return raw.rstrip("/")


class LightOnAdapter(OCRAdapter):
    model_id = "lightonai/LightOnOCR-3-0.8B"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.model_id = settings.lighton_model
        self._config_error: AdapterError | None = None
        try:
            self.base_url = validate_loopback_url(settings.lighton_base_url)
        except AdapterError as exc:
            self.base_url = ""
            self._config_error = exc
        self.opener = urllib.request.build_opener(_NoRedirect())

    def _request_json(self, suffix: str, payload: dict[str, Any] | None, timeout: float) -> dict[str, Any]:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}{suffix}",
            data=data,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="GET" if payload is None else "POST",
        )
        try:
            with self.opener.open(request, timeout=timeout) as response:
                body = response.read(8 * 1024 * 1024)
        except urllib.error.HTTPError as exc:
            snippet = exc.read(2048).decode("utf-8", errors="replace")
            raise AdapterError(
                f"The local LightOnOCR service returned HTTP {exc.code}.",
                details={"http_status": exc.code, "response_excerpt": snippet},
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise AdapterError("The local LightOnOCR service is unavailable.") from exc
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AdapterError("The local LightOnOCR service returned invalid JSON.") from exc
        if not isinstance(parsed, dict):
            raise AdapterError("The local LightOnOCR service returned an unexpected response.")
        return parsed

    def status(self) -> ModelStatus:
        if self._config_error is not None:
            return ModelStatus("NOT_READY", self._config_error.message, self.model_id)
        try:
            response = self._request_json("/models", None, min(2.0, self.settings.model_timeout_seconds))
        except AdapterError as exc:
            return ModelStatus("NOT_READY", exc.message, self.model_id)
        entries = response.get("data")
        model_ids = [
            entry.get("id")
            for entry in entries
            if isinstance(entry, dict) and isinstance(entry.get("id"), str)
        ] if isinstance(entries, list) else []
        if self.model_id not in model_ids:
            return ModelStatus(
                "NOT_READY",
                f"The local service does not expose the configured model {self.model_id}.",
                self.model_id,
            )
        return ModelStatus("READY", "The configured loopback model service is available.", self.model_id)

    def recognize(self, image_path: Path, options: dict[str, Any]) -> OCRResult:
        if self._config_error is not None:
            raise self._config_error
        encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
        payload = {
            "model": self.model_id,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}},
                        {"type": "text", "text": "grounding"},
                    ],
                }
            ],
            "temperature": 0.1,
            "max_tokens": 8192,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        response = self._request_json(
            "/chat/completions", payload, self.settings.model_timeout_seconds
        )
        choices = response.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise AdapterError("The local LightOnOCR service returned no completion.")
        message = choices[0].get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            content = "\n".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and isinstance(part.get("text", ""), str)
            )
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise AdapterError("The local LightOnOCR completion content is not text.")
        return parse_lighton_result(content)
