from __future__ import annotations

from typing import Any


class DocuLensError(Exception):
    code = "DOCULENS_ERROR"
    message = "DocuLens-Lite encountered an error."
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


class InvalidFileError(DocuLensError):
    code = "INVALID_FILE"
    message = "Only valid PNG, JPEG, and PDF files are accepted."


class InvalidRequestError(DocuLensError):
    code = "INVALID_REQUEST"
    message = "The request contains an invalid option."


class DocumentTooLargeError(DocuLensError):
    code = "DOCUMENT_TOO_LARGE"
    message = "The document exceeds the configured limit."
    status_code = 413


class PDFRenderError(DocuLensError):
    code = "PDF_RENDER_FAILED"
    message = "A PDF page could not be rendered locally."


class ModelNotReadyError(DocuLensError):
    code = "MODEL_NOT_READY"
    message = "The selected model is not ready."


class AdapterError(DocuLensError):
    code = "MODEL_INFERENCE_FAILED"
    message = "The selected model could not process this page."
    status_code = 502


class TaskNotFoundError(DocuLensError):
    code = "TASK_NOT_FOUND"
    message = "The task does not exist."
    status_code = 404


class TaskStateError(DocuLensError):
    code = "INVALID_TASK_STATE"
    message = "The operation is not valid for the current task state."


class TaskTimeoutError(DocuLensError):
    code = "TASK_TIMEOUT"
    message = "The task exceeded its configured time limit."
