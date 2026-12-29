"""Reject oversized API bodies before JSON and multipart parsing."""
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class RequestBodyLimit:
    def __init__(self, app: ASGIApp, ocr_limit: int) -> None:
        self.app = app
        self.ocr_limit = ocr_limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH"}:
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        if path.endswith("/import.csv"):
            limit = 2 * 1024 * 1024 + 128 * 1024
        elif path.endswith("/receipt"):
            limit = 8 * 1024 * 1024 + 128 * 1024
        elif path.endswith("/scan-images"):
            limit = self.ocr_limit
        else:
            limit = 1024 * 1024

        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and (not declared.isdigit() or len(declared) > 10 or int(declared) > limit):
            await JSONResponse({"detail": "Request body exceeds the allowed size."}, status_code=413)(scope, receive, send)
            return

        consumed = 0

        async def limited_receive():
            nonlocal consumed
            message = await receive()
            consumed += len(message.get("body", b""))
            if consumed > limit:
                raise HTTPException(413, "Request body exceeds the allowed size.")
            return message

        await self.app(scope, limited_receive, send)
