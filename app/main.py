from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .admin import router as admin_router
from .api.router import router as api_router
from .api.health import router as health_router
from .config import get_settings
from .database import Base, engine, migrate_schema
from .rate_limit import RateLimitMiddleware
from .observability import ObservabilityMiddleware
from .security import WEB_CONSOLES, web_session_cookies
from .web import auth_router
from .web import router as web_router
from .web_accounts import router as accounts_router
from .web_ml import router as ml_router
from .web_support.photos import router as photo_preview_router
from .web_support.scores import router as score_router


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    settings.validate_runtime()
    if settings.auto_create_schema:
        Base.metadata.create_all(engine)
        migrate_schema()
    yield


def create_app(*, role: str = "combined") -> FastAPI:
    web_routers = {"combined": web_router, "web": web_router, "ml": ml_router, "accounts": accounts_router}
    if role != "api" and role not in web_routers:
        raise ValueError(f"Unknown application role: {role}")
    application = FastAPI(title="Community Compost API", version="0.1.0", lifespan=lifespan)
    application.state.web_console = WEB_CONSOLES.get(role, WEB_CONSOLES["web"])
    application.state.role = role
    application.add_middleware(RateLimitMiddleware)
    application.add_middleware(ObservabilityMiddleware)
    application.include_router(health_router)
    if role in {"combined", "api"}:
        application.include_router(api_router)
        application.include_router(admin_router)
    if role in web_routers:
        application.include_router(auth_router)
        application.include_router(web_routers[role])
        application.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
    if role in {"combined", "web", "accounts"}:
        application.include_router(score_router)
    if role in {"combined", "web", "ml"}:
        application.include_router(photo_preview_router)

    @application.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        if exc.status_code == 401 and request.url.path.startswith("/web"):
            response = RedirectResponse(f"/web/login?next={request.url.path}", status_code=303)
            for cookie in web_session_cookies(request):
                response.delete_cookie(cookie)
            return response
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    if role in web_routers:
        @application.get("/", include_in_schema=False)
        def web_root():
            return RedirectResponse("/web", status_code=307)

    return application


app = create_app()
