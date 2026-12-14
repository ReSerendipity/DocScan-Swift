from __future__ import annotations

from typing import Any


class DocScanError(Exception):
    code = "DOCSCAN_ERROR"
    message = "DocScan-Swift encountered an error."
    status_code = 400

    def __init__(self, message: str | None = None, *, details: Any = None) -> None:
        super().__init__(message or self.message)
        self.message = message or self.message
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            payload["details"] = self.details
        return payload


class InvalidFileError(DocScanError):
    code = "INVALID_FILE"
    message = "Only valid PNG, JPEG, and PDF files are accepted."


class InvalidRequestError(DocScanError):
    code = "INVALID_REQUEST"
    message = "The request contains an invalid option."


class DocumentTooLargeError(DocScanError):
    code = "DOCUMENT_TOO_LARGE"
    message = "The document exceeds the configured limit."
    status_code = 413


class PDFRenderError(DocScanError):
    code = "PDF_RENDER_FAILED"
    message = "A PDF page could not be rendered locally."


class ModelNotReadyError(DocScanError):
    code = "MODEL_NOT_READY"
    message = "The selected model is not ready."


class AdapterError(DocScanError):
    code = "MODEL_INFERENCE_FAILED"
    message = "The selected model could not process this page."
    status_code = 502


class TaskNotFoundError(DocScanError):
    code = "TASK_NOT_FOUND"
    message = "The task does not exist."
    status_code = 404


class TaskStateError(DocScanError):
    code = "INVALID_TASK_STATE"
    message = "The operation is not valid for the current task state."


class TaskTimeoutError(DocScanError):
    code = "TASK_TIMEOUT"
    message = "The task exceeded its configured time limit."


class QueueFullError(DocScanError):
    code = "QUEUE_FULL"
    message = "Too many tasks are queued; retry after the current batch finishes."
    status_code = 429
