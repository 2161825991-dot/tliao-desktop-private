import uuid

from fastapi import Request
from fastapi.responses import JSONResponse


class RelayError(Exception):
    def __init__(self, status_code, code, message):
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(message)


def request_id(request: Request):
    return getattr(request.state, "request_id", None) or str(uuid.uuid4())


def error_response(request, status_code, code, message, headers=None):
    rid = request_id(request)
    response = JSONResponse(
        status_code=status_code,
        content={
            "ok": False,
            "error": {"code": code, "message": message},
            "request_id": rid,
        },
        headers=headers,
    )
    response.headers["X-Request-ID"] = rid
    return response
