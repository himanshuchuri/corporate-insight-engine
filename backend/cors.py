"""Which websites may call this backend from a browser.

Set CORS_ALLOWED_ORIGINS in .env (or the container's environment) to the address
of your frontend, comma separated if there are several:

    CORS_ALLOWED_ORIGINS=https://app.example.com,https://www.example.com

Each entry is a scheme and host (and port if not standard), with no path:
`https://app.example.com`, not `https://app.example.com/chat`.

Defaults when it is not set:
- IS_LOCAL true:  the Vite dev and preview addresses (localhost and 127.0.0.1,
                  ports 5173 and 4173), so `npm run dev` just works.
- IS_LOCAL false: no website is allowed, so a missing setting blocks browsers
                  instead of opening the API to everyone.

"*" is refused. The backend uses sign-in tokens in headers, not cookies, so
credentials are not allowed either.

CORS only governs plain web requests. A WebSocket is not covered, so the
WebSocket handshake checks the Origin header with origin_allowed() below.
"""

import os
import re

LOCAL_ORIGINS = [
    f"http://{host}:{port}"
    for port in (5173, 4173)
    for host in ("localhost", "127.0.0.1")
]
METHODS = ["GET", "POST", "OPTIONS"]
HEADERS = ["Authorization", "Content-Type"]
_ORIGIN = re.compile(r"^https?://[^/\s?#]+$")


def _is_local() -> bool:
    return os.getenv("IS_LOCAL", "False").lower() in ("true", "1", "yes")


def allowed_origins() -> list[str]:
    """The origins allowed to call the backend. Raises ValueError for a bad setting."""
    raw = os.getenv("CORS_ALLOWED_ORIGINS", "")
    if not raw.strip():
        return list(LOCAL_ORIGINS) if _is_local() else []
    origins = []
    for item in raw.split(","):
        origin = item.strip().rstrip("/")
        if not origin:
            continue
        if origin == "*":
            raise ValueError(
                "CORS_ALLOWED_ORIGINS can't be '*'. List your frontend's address, "
                "for example https://app.example.com"
            )
        if not _ORIGIN.match(origin):
            raise ValueError(
                f"CORS_ALLOWED_ORIGINS entry '{item.strip()}' should look like "
                "https://app.example.com (no path)."
            )
        origins.append(origin)
    return origins


def origin_allowed(origin: str | None) -> bool:
    """
    For WebSocket handshakes. A browser always sends its Origin, so a page from
    another site is refused. A request with no Origin (a script or command line
    tool, not a browser) is not blocked here; the sign-in token is its check.
    """
    if not origin:
        return True
    return origin.rstrip("/") in allowed_origins()


def add_cors(app) -> None:
    # Imported here so the small AWS Lambdas, which only need origin_allowed(),
    # don't load FastAPI.
    from fastapi.middleware.cors import CORSMiddleware

    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins(),
        allow_credentials=False,
        allow_methods=METHODS,
        allow_headers=HEADERS,
        max_age=600,
    )
