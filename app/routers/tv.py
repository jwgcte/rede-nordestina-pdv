"""Router da TV Corporativa: telas, manifesto, upload com dedup SHA256, alertas e SSE."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
from pathlib import Path
from typing import AsyncIterator

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app import config
from app.auth import require_permission
from app.db import get_conn, now_iso, registrar_auditoria
from app.services.tv_hub import hub

router = APIRouter(prefix="/api/tv", tags=["tv"])

ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
ALLOWED_VIDEO_EXTS = {".mp4", ".webm"}


def _check_tv_lan(request: Request) -> None:
    if not config.settings.tv_lan_only:
        return
    host = request.client.host if request.client else ""
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback or ip.is_private:
            return
    except ValueError:
        pass
    raise HTTPException(status_code=403, detail="Acesso à TV restrito à rede local (LAN)")


class AlertaIn(BaseModel):
    mensagem: str = Field(..., min_length=1, max_length=240)
    nivel: str = Field(default="INFO", pattern="^(INFO|ATENCAO|URGENTE)$")


class TvConfigIn(BaseModel):
    ticker_texto: str = Field(..., max_length=400)
    som_ativo: bool = True
    turno_atual: str = Field(default="Almoço (11h-15h)", max_length=60)


class PingTelaIn(BaseModel):
    slug: str = Field(..., min_length=1, max_length=40)
    resolucao: str = Field(default="1920x1080", max_length=30)


@router.get("/manifesto")
def manifesto_tv(request: Request, tela: str = "salao"):
    """Manifesto consumido pelo player /tv (produtos em destaque, mídias ativas, fila de prontos, ticker)."""
    _check_tv_lan(request)
    with get_conn() as conn:
        cfg_row = conn.execute("SELECT * FROM tv_config WHERE id = 1").fetchone()
        cfg = dict(cfg_row) if cfg_row else {}
        midias = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM tv_midias WHERE ativo = 1 ORDER BY ordem, id DESC"
            ).fetchall()
        ]
        destaques = [
            dict(r)
            for r in conn.execute(
                """SELECT p.id, p.nome, p.descricao, p.preco, p.foto_url, p.promocao_texto, c.nome AS categoria
                   FROM produtos p
                   JOIN categorias c ON c.id = p.categoria_id
                   WHERE p.ativo = 1 AND p.destaque_tv = 1
                   ORDER BY p.nome"""
            ).fetchall()
        ]
        prontos = [
            dict(r)
            for r in conn.execute(
                """SELECT i.id AS item_id, i.pedido_id, p.nome AS produto_nome,
                          m.nome AS mesa_nome, c.nome_pessoa, c.codigo_barras, i.pronto_em
                   FROM itens_pedido i
                   JOIN pedidos pe ON pe.id = i.pedido_id
                   JOIN produtos p ON p.id = i.produto_id
                   JOIN mesas m ON m.id = pe.mesa_id
                   LEFT JOIN comandas_pessoas c ON c.id = COALESCE(i.comanda_id, pe.comanda_id)
                   WHERE i.status_preparo = 'PRONTO'
                   ORDER BY i.pronto_em DESC LIMIT 8"""
            ).fetchall()
        ]
        tela_row = conn.execute("SELECT * FROM tv_telas WHERE slug = ?", (tela,)).fetchone()
    return {
        "tela": dict(tela_row) if tela_row else {"slug": tela, "nome": tela.title()},
        "config": cfg,
        "midias": midias,
        "destaques": destaques,
        "prontos": prontos,
        "servidor_em": now_iso(),
    }


@router.post("/ping")
def ping_tela(request: Request, body: PingTelaIn):
    _check_tv_lan(request)
    ts = now_iso()
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM tv_telas WHERE slug = ?", (body.slug,)).fetchone()
        if row:
            conn.execute(
                "UPDATE tv_telas SET status = 'ONLINE', resolucao = ?, ultimo_ping = ? WHERE slug = ?",
                (body.resolucao, ts, body.slug),
            )
        else:
            conn.execute(
                "INSERT INTO tv_telas (slug, nome, resolucao, status, ultimo_ping) VALUES (?, ?, ?, 'ONLINE', ?)",
                (body.slug, body.slug.title(), body.resolucao, ts),
            )
    return {"ok": True, "ultimo_ping": ts}


@router.get("/telas")
def listar_telas(_: dict = Depends(require_permission("tv.gerenciar"))):
    with get_conn() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM tv_telas ORDER BY id").fetchall()]
    return {"telas": rows, "assinantes_sse": hub.tv_subscribers_count}


@router.put("/config")
def atualizar_config(
    body: TvConfigIn,
    user: dict = Depends(require_permission("tv.gerenciar")),
):
    with get_conn() as conn:
        conn.execute(
            "UPDATE tv_config SET ticker_texto = ?, som_ativo = ?, turno_atual = ?, atualizado_em = ? WHERE id = 1",
            (body.ticker_texto.strip(), int(body.som_ativo), body.turno_atual.strip(), now_iso()),
        )
        registrar_auditoria(conn, user, "TV_CONFIG", "tv_config", 1)
    hub.emit_sync("VITRINE_ATUALIZADA", {"ticker_texto": body.ticker_texto, "som_ativo": body.som_ativo}, tv=True)
    return {"ok": True}


@router.post("/alerta")
def enviar_alerta(body: AlertaIn, user: dict = Depends(require_permission("tv.gerenciar"))):
    ts = now_iso()
    with get_conn() as conn:
        conn.execute(
            "UPDATE tv_config SET alerta_ativo = ?, alerta_nivel = ?, alerta_em = ?, atualizado_em = ? WHERE id = 1",
            (body.mensagem.strip(), body.nivel, ts, ts),
        )
        registrar_auditoria(conn, user, "TV_ALERTA", "tv_config", 1, body.mensagem)
    hub.emit_sync(
        "ALERTA_EMERGENCIA",
        {"mensagem": body.mensagem.strip(), "nivel": body.nivel, "em": ts},
        tv=True,
    )
    return {"ok": True}


@router.delete("/alerta")
def limpar_alerta(user: dict = Depends(require_permission("tv.gerenciar"))):
    with get_conn() as conn:
        conn.execute("UPDATE tv_config SET alerta_ativo = NULL, atualizado_em = ? WHERE id = 1", (now_iso(),))
        registrar_auditoria(conn, user, "TV_ALERTA_LIMPAR", "tv_config", 1)
    hub.emit_sync("ALERTA_LIMPAR", {}, tv=True)
    return {"ok": True}


@router.get("/midias")
def listar_midias(_: dict = Depends(require_permission("tv.gerenciar"))):
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM tv_midias ORDER BY ordem, id DESC").fetchall()]


@router.post("/midias", status_code=201)
async def upload_midia(
    arquivo: UploadFile = File(...),
    titulo: str = Form(default=""),
    duracao_seg: int = Form(default=8),
    user: dict = Depends(require_permission("tv.gerenciar")),
):
    """Upload drag-and-drop com validação de formato (.mp4/.webm/.jpg/.png/.webp/.gif) e deduplicação SHA256."""
    orig_name = arquivo.filename or "midia"
    ext = Path(orig_name).suffix.lower()
    if ext in ALLOWED_IMAGE_EXTS:
        tipo = "IMAGEM"
    elif ext in ALLOWED_VIDEO_EXTS:
        tipo = "VIDEO"
    else:
        raise HTTPException(
            status_code=400,
            detail=f"Formato '{ext}' não compatível com a TV. Converta para MP4/WEBM (vídeo) ou JPG/PNG/WEBP (imagem).",
        )

    data = await arquivo.read()
    if not data:
        raise HTTPException(status_code=400, detail="Arquivo vazio")
    if len(data) > config.settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="Arquivo excede o limite de tamanho permitido")

    sha = hashlib.sha256(data).hexdigest()
    with get_conn() as conn:
        existente = conn.execute("SELECT * FROM tv_midias WHERE sha256 = ?", (sha,)).fetchone()
        if existente:
            # Evita duplicar a mesma mídia no servidor e na playlist SSE
            return {**dict(existente), "duplicada": True}

        fname = f"tv_{sha[:16]}{ext}"
        dest = config.settings.media_tv_dir / fname
        dest.write_bytes(data)
        url = f"/media/tv/{fname}"
        dur = max(3, min(duracao_seg, 120))
        nome_titulo = (titulo.strip() or Path(orig_name).stem)[:80]
        mime = arquivo.content_type or ("video/mp4" if tipo == "VIDEO" else "image/jpeg")

        cur = conn.execute(
            """INSERT INTO tv_midias (titulo, tipo, filename, url, mime_type, tamanho_bytes, sha256, duracao_seg, ativo, criado_em)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
            (nome_titulo, tipo, fname, url, mime, len(data), sha, dur, now_iso()),
        )
        midia_id = int(cur.lastrowid)
        row = dict(conn.execute("SELECT * FROM tv_midias WHERE id = ?", (midia_id,)).fetchone())
        registrar_auditoria(conn, user, "TV_UPLOAD_MIDIA", "tv_midias", midia_id, fname)

    hub.emit_sync("NOVA_MIDIA", row, tv=True)
    return {**row, "duplicada": False}


@router.delete("/midias/{midia_id}")
def remover_midia(midia_id: int, user: dict = Depends(require_permission("tv.gerenciar"))):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM tv_midias WHERE id = ?", (midia_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Mídia não encontrada")
        conn.execute("DELETE FROM tv_midias WHERE id = ?", (midia_id,))
        file_path = config.settings.media_tv_dir / row["filename"]
        if file_path.exists():
            try:
                file_path.unlink()
            except OSError:
                pass
        registrar_auditoria(conn, user, "TV_REMOVER_MIDIA", "tv_midias", midia_id, row["filename"])
    hub.emit_sync("MIDIA_REMOVIDA", {"id": midia_id}, tv=True)
    return {"ok": True}


@router.get("/stream")
async def stream_tv(request: Request, tela: str = "salao"):
    """SSE stream em tempo real para o player /tv (compatível com single-worker)."""
    _check_tv_lan(request)
    cid, queue = hub.subscribe_sse()

    async def _gen() -> AsyncIterator[str]:
        try:
            yield f"event: CONECTADO\ndata: {{\"tela\": \"{tela}\"}}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield frame
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            hub.unsubscribe_sse(cid)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
