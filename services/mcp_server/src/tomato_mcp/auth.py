import hmac

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

HEALTH_PATH = "/healthz"


class TokenAuth:
    """Refuses every request without the token before any MCP message is read; only the health
    check is open."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] != HEALTH_PATH and not self._allows(scope):
            refusal = JSONResponse(
                {"error": {"code": "unauthorized", "message": "A valid MCP token is required."}},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await refusal(scope, receive, send)
            return
        await self._app(scope, receive, send)

    def _allows(self, scope: Scope) -> bool:
        scheme, _, presented = Headers(scope=scope).get("authorization", "").partition(" ")
        # Constant-time comparison: response timing must not reveal how much of a guess matched.
        return scheme.lower() == "bearer" and hmac.compare_digest(presented.encode(), self._token)
