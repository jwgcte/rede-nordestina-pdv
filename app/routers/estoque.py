"""Router de Estoque, Insumos, Produtos, Categorias, Adicionais e Ficha Técnica."""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from app import config
from app.auth import require_permission
from app.db import get_conn, now_iso, registrar_auditoria
from app.services.tv_hub import hub

router = APIRouter(prefix="/api/estoque", tags=["estoque"])

ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


class CategoriaIn(BaseModel):
    nome: str = Field(..., min_length=2, max_length=60)
    destino_preparo: str = Field(default="COZINHA", pattern="^(COZINHA|BAR|NENHUM)$")
    ordem: int = 0


class InsumoIn(BaseModel):
    nome: str = Field(..., min_length=2, max_length=80)
    unidade: str = Field(default="un", min_length=1, max_length=12)
    quantidade_atual: float = Field(default=0, ge=0)
    estoque_minimo: float = Field(default=0, ge=0)
    custo_unitario: float = Field(default=0, ge=0)


class MovimentacaoIn(BaseModel):
    insumo_id: int
    tipo: str = Field(..., pattern="^(ENTRADA|SAIDA|AJUSTE)$")
    quantidade: float = Field(..., gt=0)
    motivo: str = Field(default="", max_length=200)


class ProdutoIn(BaseModel):
    categoria_id: int
    nome: str = Field(..., min_length=2, max_length=100)
    descricao: str = Field(default="", max_length=300)
    preco: float = Field(..., ge=0)
    sku: str | None = Field(default=None, max_length=40)
    destaque_tv: bool = False
    promocao_texto: str = Field(default="", max_length=140)
    disponivel_cardapio: bool = True
    ativo: bool = True


class FichaItemIn(BaseModel):
    insumo_id: int
    quantidade: float = Field(..., gt=0)


class AdicionalIn(BaseModel):
    nome: str = Field(..., min_length=2, max_length=60)
    preco: float = Field(default=0, ge=0)
    insumo_id: int | None = None
    insumo_qtd: float = Field(default=0, ge=0)


@router.get("/categorias")
def listar_categorias(_: dict = Depends(require_permission("pdv.garcom", "estoque.ver"))):
    with get_conn() as conn:
        return [
            dict(r)
            for r in conn.execute("SELECT * FROM categorias WHERE ativo = 1 ORDER BY ordem, nome").fetchall()
        ]


@router.post("/categorias", status_code=201)
def criar_categoria(body: CategoriaIn, user: dict = Depends(require_permission("estoque.editar"))):
    with get_conn() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO categorias (nome, destino_preparo, ordem) VALUES (?, ?, ?)",
                (body.nome.strip(), body.destino_preparo, body.ordem),
            )
        except Exception as exc:
            raise HTTPException(status_code=409, detail="Categoria já existe") from exc
        cid = int(cur.lastrowid)
        registrar_auditoria(conn, user, "CRIAR_CATEGORIA", "categorias", cid, body.nome)
        return {"id": cid, **body.model_dump()}


@router.get("/insumos")
def listar_insumos(_: dict = Depends(require_permission("estoque.ver", "estoque.editar"))):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM insumos WHERE ativo = 1 ORDER BY nome").fetchall()
        return [
            {**dict(r), "alerta_minimo": float(r["quantidade_atual"]) <= float(r["estoque_minimo"])}
            for r in rows
        ]


@router.post("/insumos", status_code=201)
def criar_insumo(body: InsumoIn, user: dict = Depends(require_permission("estoque.editar"))):
    with get_conn() as conn:
        try:
            cur = conn.execute(
                """INSERT INTO insumos (nome, unidade, quantidade_atual, estoque_minimo, custo_unitario, atualizado_em)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (body.nome.strip(), body.unidade.strip(), body.quantidade_atual, body.estoque_minimo, body.custo_unitario, now_iso()),
            )
        except Exception as exc:
            raise HTTPException(status_code=409, detail="Insumo já cadastrado") from exc
        iid = int(cur.lastrowid)
        registrar_auditoria(conn, user, "CRIAR_INSUMO", "insumos", iid, body.nome)
        return {"id": iid, **body.model_dump()}


@router.put("/insumos/{insumo_id}")
def atualizar_insumo(
    insumo_id: int,
    body: InsumoIn,
    user: dict = Depends(require_permission("estoque.editar")),
):
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM insumos WHERE id = ?", (insumo_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Insumo não encontrado")
        conn.execute(
            """UPDATE insumos SET nome = ?, unidade = ?, estoque_minimo = ?, custo_unitario = ?, atualizado_em = ?
               WHERE id = ?""",
            (body.nome.strip(), body.unidade.strip(), body.estoque_minimo, body.custo_unitario, now_iso(), insumo_id),
        )
        registrar_auditoria(conn, user, "ATUALIZAR_INSUMO", "insumos", insumo_id, body.nome)
        return {"ok": True}


@router.post("/movimentar")
def movimentar_estoque(body: MovimentacaoIn, user: dict = Depends(require_permission("estoque.editar"))):
    with get_conn() as conn:
        ins = conn.execute("SELECT * FROM insumos WHERE id = ?", (body.insumo_id,)).fetchone()
        if not ins:
            raise HTTPException(status_code=404, detail="Insumo não encontrado")
        atual = float(ins["quantidade_atual"])
        if body.tipo == "ENTRADA":
            novo = round(atual + body.quantidade, 4)
            delta = body.quantidade
        elif body.tipo == "SAIDA":
            novo = round(max(0.0, atual - body.quantidade), 4)
            delta = -(atual - novo)
        else:
            novo = round(body.quantidade, 4)
            delta = round(novo - atual, 4)
        ts = now_iso()
        conn.execute("UPDATE insumos SET quantidade_atual = ?, atualizado_em = ? WHERE id = ?", (novo, ts, body.insumo_id))
        conn.execute(
            """INSERT INTO movimentacoes_estoque (insumo_id, tipo, quantidade, motivo, usuario_id, criado_em)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (body.insumo_id, body.tipo, delta, body.motivo.strip(), user["id"], ts),
        )
        alerta = novo <= float(ins["estoque_minimo"])
        registrar_auditoria(conn, user, f"ESTOQUE_{body.tipo}", "insumos", body.insumo_id, f"delta={delta} novo={novo}")

    if alerta:
        hub.emit_sync(
            "ALERTA_ESTOQUE",
            {"insumo_id": body.insumo_id, "nome": ins["nome"], "quantidade_atual": novo, "estoque_minimo": float(ins["estoque_minimo"])},
        )
    return {"insumo_id": body.insumo_id, "quantidade_atual": novo, "alerta_minimo": alerta}


@router.get("/alertas")
def alertas_estoque(_: dict = Depends(require_permission("estoque.ver", "pdv.caixa"))):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM insumos WHERE ativo = 1 AND quantidade_atual <= estoque_minimo ORDER BY nome"
        ).fetchall()
        return [dict(r) for r in rows]


@router.get("/produtos")
def listar_produtos(_: dict = Depends(require_permission("pdv.garcom", "estoque.ver", "pdv.caixa"))):
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT p.*, c.nome AS categoria_nome, c.destino_preparo
               FROM produtos p
               JOIN categorias c ON c.id = p.categoria_id
               ORDER BY c.ordem, p.nome"""
        ).fetchall()
        out = []
        for r in rows:
            ficha = [
                dict(f)
                for f in conn.execute(
                    """SELECT ft.insumo_id, ft.quantidade, i.nome AS insumo_nome, i.unidade, i.quantidade_atual
                       FROM ficha_tecnica ft
                       JOIN insumos i ON i.id = ft.insumo_id
                       WHERE ft.produto_id = ?""",
                    (r["id"],),
                ).fetchall()
            ]
            # Disponibilidade estimada com base no estoque
            disponivel_estoque = True
            for f in ficha:
                if float(f["quantidade_atual"]) < float(f["quantidade"]):
                    disponivel_estoque = False
                    break
            out.append({
                **dict(r),
                "destaque_tv": bool(r["destaque_tv"]),
                "disponivel_cardapio": bool(r["disponivel_cardapio"]),
                "ativo": bool(r["ativo"]),
                "disponivel_estoque": disponivel_estoque,
                "ficha_tecnica": ficha,
            })
        return out


@router.post("/produtos", status_code=201)
def criar_produto(body: ProdutoIn, user: dict = Depends(require_permission("estoque.editar"))):
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM categorias WHERE id = ?", (body.categoria_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Categoria não encontrada")
        try:
            cur = conn.execute(
                """INSERT INTO produtos (categoria_id, nome, descricao, preco, sku, destaque_tv, promocao_texto,
                                         disponivel_cardapio, ativo, criado_em)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    body.categoria_id,
                    body.nome.strip(),
                    body.descricao.strip(),
                    body.preco,
                    body.sku,
                    int(body.destaque_tv),
                    body.promocao_texto.strip(),
                    int(body.disponivel_cardapio),
                    int(body.ativo),
                    now_iso(),
                ),
            )
        except Exception as exc:
            raise HTTPException(status_code=409, detail="Já existe um produto com este nome") from exc
        pid = int(cur.lastrowid)
        registrar_auditoria(conn, user, "CRIAR_PRODUTO", "produtos", pid, body.nome)
    hub.emit_sync("VITRINE_ATUALIZADA", {"produto_id": pid}, tv=True)
    return {"id": pid, **body.model_dump()}


@router.put("/produtos/{produto_id}")
def atualizar_produto(
    produto_id: int,
    body: ProdutoIn,
    user: dict = Depends(require_permission("estoque.editar")),
):
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM produtos WHERE id = ?", (produto_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Produto não encontrado")
        conn.execute(
            """UPDATE produtos
               SET categoria_id = ?, nome = ?, descricao = ?, preco = ?, sku = ?,
                   destaque_tv = ?, promocao_texto = ?, disponivel_cardapio = ?, ativo = ?
               WHERE id = ?""",
            (
                body.categoria_id,
                body.nome.strip(),
                body.descricao.strip(),
                body.preco,
                body.sku,
                int(body.destaque_tv),
                body.promocao_texto.strip(),
                int(body.disponivel_cardapio),
                int(body.ativo),
                produto_id,
            ),
        )
        registrar_auditoria(conn, user, "ATUALIZAR_PRODUTO", "produtos", produto_id, body.nome)
    hub.emit_sync("VITRINE_ATUALIZADA", {"produto_id": produto_id}, tv=True)
    return {"ok": True}


@router.post("/produtos/{produto_id}/ficha")
def salvar_ficha_tecnica(
    produto_id: int,
    itens: list[FichaItemIn],
    user: dict = Depends(require_permission("estoque.editar")),
):
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM produtos WHERE id = ?", (produto_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Produto não encontrado")
        conn.execute("DELETE FROM ficha_tecnica WHERE produto_id = ?", (produto_id,))
        for it in itens:
            if not conn.execute("SELECT 1 FROM insumos WHERE id = ?", (it.insumo_id,)).fetchone():
                raise HTTPException(status_code=404, detail=f"Insumo #{it.insumo_id} não encontrado")
            conn.execute(
                "INSERT INTO ficha_tecnica (produto_id, insumo_id, quantidade) VALUES (?, ?, ?)",
                (produto_id, it.insumo_id, it.quantidade),
            )
        registrar_auditoria(conn, user, "ATUALIZAR_FICHA", "produtos", produto_id, f"itens={len(itens)}")
    return {"ok": True, "count": len(itens)}


@router.post("/produtos/{produto_id}/foto")
async def upload_foto_produto(
    produto_id: int,
    arquivo: UploadFile = File(...),
    user: dict = Depends(require_permission("estoque.editar")),
):
    ext = Path(arquivo.filename or "").suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        raise HTTPException(status_code=400, detail="Formato não suportado. Use JPG, PNG ou WEBP.")
    data = await arquivo.read()
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Imagem acima de 10MB.")
    digest = hashlib.sha256(data).hexdigest()[:12]
    fname = f"prod_{produto_id}_{digest}{ext}"
    dest = config.settings.media_produtos_dir / fname
    dest.write_bytes(data)
    url = f"/media/produtos/{fname}"

    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM produtos WHERE id = ?", (produto_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Produto não encontrado")
        conn.execute("UPDATE produtos SET foto_url = ? WHERE id = ?", (url, produto_id))
        registrar_auditoria(conn, user, "UPLOAD_FOTO_PRODUTO", "produtos", produto_id, fname)

    hub.emit_sync("VITRINE_ATUALIZADA", {"produto_id": produto_id, "foto_url": url}, tv=True)
    return {"foto_url": url}


@router.get("/adicionais")
def listar_adicionais(_: dict = Depends(require_permission("pdv.garcom", "estoque.ver", "pdv.caixa"))):
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM adicionais WHERE ativo = 1 ORDER BY nome").fetchall()]


@router.post("/adicionais", status_code=201)
def criar_adicional(body: AdicionalIn, user: dict = Depends(require_permission("estoque.editar"))):
    with get_conn() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO adicionais (nome, preco, insumo_id, insumo_qtd) VALUES (?, ?, ?, ?)",
                (body.nome.strip(), body.preco, body.insumo_id, body.insumo_qtd),
            )
        except Exception as exc:
            raise HTTPException(status_code=409, detail="Adicional já existe") from exc
        aid = int(cur.lastrowid)
        registrar_auditoria(conn, user, "CRIAR_ADICIONAL", "adicionais", aid, body.nome)
        return {"id": aid, **body.model_dump()}


@router.get("/movimentacoes")
def listar_movimentacoes(
    limit: int = 80,
    _: dict = Depends(require_permission("estoque.ver")),
):
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT m.*, i.nome AS insumo_nome, i.unidade, u.username
               FROM movimentacoes_estoque m
               JOIN insumos i ON i.id = m.insumo_id
               LEFT JOIN usuarios u ON u.id = m.usuario_id
               ORDER BY m.id DESC LIMIT ?""",
            (max(1, min(limit, 500)),),
        ).fetchall()
        return [dict(r) for r in rows]
