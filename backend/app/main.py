from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from urllib.parse import urlsplit

from app.config import settings
from app.db import SessionLocal

if settings.environment == "production" and not settings.cookie_secure:
    raise RuntimeError("Production requires COOKIE_SECURE=true and HTTPS")
if settings.environment == "production":
    origins = [x.strip() for x in settings.allowed_origins.split(",") if x.strip()]
    if not origins or any(urlsplit(x).scheme != "https" or not urlsplit(x).hostname or urlsplit(x).username or urlsplit(x).password or urlsplit(x).path not in {"", "/"} or urlsplit(x).query or urlsplit(x).fragment or "*" in x for x in origins):
        raise RuntimeError("Production ALLOWED_ORIGINS must contain exact HTTPS origins")

app = FastAPI(title="CodeClassroom", version="0.1.0", docs_url=None if settings.environment == "production" else "/api/docs", openapi_url="/api/openapi.json")


@app.exception_handler(IntegrityError)
async def conflicting_write(request: Request, exc: IntegrityError):
    return JSONResponse(status_code=409, content={"detail": "数据发生冲突，请刷新后重试"})


@app.middleware("http")
async def boundary(request: Request, call_next):
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        allowed = {x.strip().rstrip("/") for x in settings.allowed_origins.split(",") if x.strip()}
        if not origin or origin.rstrip("/") not in allowed:
            return JSONResponse(status_code=403, content={"detail": "请求来源校验失败"})
        size = 0
        chunks = []
        async for chunk in request.stream():
            size += len(chunk)
            if size > 8 * 1024 * 1024:
                return JSONResponse(status_code=413, content={"detail": "请求内容过大"})
            chunks.append(chunk)
        request._body = b"".join(chunks)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/health")
def health():
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse(status_code=503, content={"status": "unavailable", "runner_enabled": False})
    from app.services.runner import runner_enabled
    enabled = runner_enabled(settings)
    return {"status": "ok", "runner_enabled": enabled, "runner_mode": settings.runner_mode, "toolchain": "java17"}


from app.routes import auth, classes, assignments, projects, executions, materials  # noqa: E402

for routes in (auth, classes, assignments, projects, executions, materials):
    app.include_router(routes.router, prefix="/api")
