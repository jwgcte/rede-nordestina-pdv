"""Rotas HTML, PWA manifest, service worker e acesso rápido do Rede Nordestina PDV."""

from __future__ import annotations

import json
import socket

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app import APP_NAME, APP_SUBTITLE, __version__, config
from app.auth import get_optional_user

router = APIRouter(tags=["pages"])
templates = Jinja2Templates(directory=str(config.settings.templates_dir))


def _detect_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def _render(request: Request, template_name: str, active: str, title: str, *, public: bool = False):
    user = get_optional_user(request)
    if not public and not user:
        return RedirectResponse(url=f"/login?next={request.url.path}", status_code=302)
    return templates.TemplateResponse(
        request,
        template_name,
        {
            "app_name": APP_NAME,
            "app_subtitle": APP_SUBTITLE,
            "version": __version__,
            "title": title,
            "active": active,
            "user": user,
            "local_ip": _detect_local_ip(),
            "port": config.settings.port,
        },
    )


@router.get("/", response_class=HTMLResponse)
def root(request: Request):
    user = get_optional_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    perfil = user["perfil"]
    if perfil == "GARCOM":
        return RedirectResponse(url="/garcom", status_code=302)
    if perfil == "COZINHA":
        return RedirectResponse(url="/cozinha", status_code=302)
    return RedirectResponse(url="/caixa", status_code=302)


@router.get("/login", response_class=HTMLResponse)
def page_login(request: Request):
    return _render(request, "login.html", "login", "Entrar", public=True)


@router.get("/caixa", response_class=HTMLResponse)
def page_caixa(request: Request):
    return _render(request, "caixa.html", "caixa", "Frente de Caixa")


@router.get("/garcom", response_class=HTMLResponse)
def page_garcom(request: Request):
    return _render(request, "garcom.html", "garcom", "App Garçom")


@router.get("/cozinha", response_class=HTMLResponse)
def page_cozinha(request: Request):
    return _render(request, "cozinha.html", "cozinha", "Cozinha & Copa (KDS)")


@router.get("/estoque", response_class=HTMLResponse)
def page_estoque(request: Request):
    return _render(request, "estoque.html", "estoque", "Estoque & Cardápio")


@router.get("/clientes", response_class=HTMLResponse)
def page_clientes(request: Request):
    return _render(request, "clientes.html", "clientes", "Clientes & Fiado")


@router.get("/relatorios", response_class=HTMLResponse)
def page_relatorios(request: Request):
    return _render(request, "relatorios.html", "relatorios", "Relatórios & Fiscal")


@router.get("/tv-comando", response_class=HTMLResponse)
def page_tv_comando(request: Request):
    return _render(request, "tv_comando.html", "tv-comando", "Central de Comando TV")


@router.get("/comanda-config", response_class=HTMLResponse)
def page_comanda_config(request: Request):
    return _render(request, "comanda_config.html", "comanda-config", "Configurar Comanda")


@router.get("/cardapio", response_class=HTMLResponse)
def page_cardapio_publico(request: Request):
    return _render(request, "cardapio.html", "cardapio", "Cardápio Digital", public=True)


@router.get("/tv", response_class=HTMLResponse)
def page_tv_player(request: Request):
    return _render(request, "tv.html", "tv", "TV Corporativa", public=True)


@router.get("/manifest.webmanifest")
def pwa_manifest():
    manifest = {
        "name": f"{APP_NAME} — {APP_SUBTITLE}",
        "short_name": "Rede Nordestina",
        "start_url": "/garcom",
        "display": "standalone",
        "background_color": "#141215",
        "theme_color": "#A64B41",
        "icons": [
            {"src": "/static/icons/icon.svg", "sizes": "any", "type": "image/svg+xml"},
        ],
    }
    return Response(content=json.dumps(manifest), media_type="application/manifest+json")


@router.get("/service-worker.js")
def service_worker():
    sw = """
const CACHE_NAME = 'rede-nordestina-v1';
const ASSETS = ['/static/style.css', '/static/app.js', '/static/icons/icon.svg'];
self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE_NAME).then((c) => c.addAll(ASSETS)).catch(() => {}));
  self.skipWaiting();
});
self.addEventListener('activate', (e) => {
  e.waitUntil(self.clients.claim());
});
self.addEventListener('fetch', (e) => {
  if (e.request.method !== 'GET' || e.request.url.includes('/api/') || e.request.url.includes('/ws')) return;
  e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
});
"""
    return Response(content=sw.strip(), media_type="application/javascript")
