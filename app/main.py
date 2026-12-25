"""Factory FastAPI principal do Rede Nordestina PDV (single-worker local-first)."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app import APP_NAME, APP_SUBTITLE, __version__, config
from app.auth import decode_token, load_user_by_id
from app.db import init_db
from app.routers import auth, cardapio, clientes, estoque, fiscal, pages, pdv, relatorios, tv
from app.services.tv_hub import hub


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        init_db()
        hub.bind_loop()
        yield

    application = FastAPI(
        title=f"{APP_NAME} — {APP_SUBTITLE}",
        version=__version__,
        lifespan=lifespan,
    )

    if config.settings.cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=list(config.settings.cors_origins),
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    # Arquivos estáticos e mídia persistente
    config.settings.static_dir.mkdir(parents=True, exist_ok=True)
    application.mount("/static", StaticFiles(directory=str(config.settings.static_dir)), name="static")
    application.mount("/media/produtos", StaticFiles(directory=str(config.settings.media_produtos_dir)), name="media_produtos")
    application.mount("/media/tv", StaticFiles(directory=str(config.settings.media_tv_dir)), name="media_tv")

    # Routers
    application.include_router(auth.router)
    application.include_router(estoque.router)
    application.include_router(clientes.router)
    application.include_router(cardapio.router)
    application.include_router(pdv.router)
    application.include_router(relatorios.router)
    application.include_router(tv.router)
    application.include_router(fiscal.router)
    application.include_router(pages.router)

    @application.get("/healthz")
    def healthz():
        return {
            "status": "ok",
            "app": APP_NAME,
            "version": __version__,
            "ws_clients": hub.ws_count,
            "tv_subscribers": hub.tv_subscribers_count,
        }

    @application.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket):
        token = ws.query_params.get("token") or ws.cookies.get("rn_token")
        if not token:
            await ws.close(code=1008)
            return
        try:
            payload = decode_token(token)
            user = load_user_by_id(int(payload["uid"]))
            if not user:
                await ws.close(code=1008)
                return
        except Exception:
            await ws.close(code=1008)
            return

        await hub.connect_ws(ws)
        try:
            while True:
                msg = await ws.receive_text()
                if msg == "ping":
                    await ws.send_text('{"tipo":"PONG"}')
        except WebSocketDisconnect:
            pass
        finally:
            hub.disconnect_ws(ws)

    return application


app = create_app()
