"""Cardápio digital público (/cardapio?mesa=XX) e fila atômica de pré-pedidos QR."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import require_permission
from app.db import get_conn, get_write_conn, now_iso, registrar_auditoria
from app.services.orders import garantir_comanda_aberta, lancar_item_pedido_com_baixa_estoque
from app.services.tv_hub import hub

router = APIRouter(prefix="/api/cardapio", tags=["cardapio"])


class PrePedidoItemIn(BaseModel):
    produto_id: int
    quantidade: float = Field(..., gt=0, le=100)
    observacao: str = Field(default="", max_length=250)


class PrePedidoIn(BaseModel):
    mesa_numero: int = Field(..., ge=1)
    nome_cliente: str = Field(default="Cliente", min_length=1, max_length=80)
    observacoes: str = Field(default="", max_length=300)
    itens: list[PrePedidoItemIn] = Field(..., min_length=1)


@router.get("/publico")
def cardapio_publico():
    """Rota pública somente leitura para QR Code nas mesas."""
    with get_conn() as conn:
        cats = [
            dict(r)
            for r in conn.execute("SELECT id, nome, ordem FROM categorias WHERE ativo = 1 ORDER BY ordem, nome").fetchall()
        ]
        prods = [
            dict(r)
            for r in conn.execute(
                """SELECT id, categoria_id, nome, descricao, preco, foto_url, destaque_tv, promocao_texto
                   FROM produtos
                   WHERE ativo = 1 AND disponivel_cardapio = 1
                   ORDER BY destaque_tv DESC, nome"""
            ).fetchall()
        ]
        mesas = [
            dict(r)
            for r in conn.execute("SELECT id, numero, nome FROM mesas WHERE ativo = 1 ORDER BY numero").fetchall()
        ]
    return {"estabelecimento": "Rede Nordestina — Cafeteria • Açaiteria", "categorias": cats, "produtos": prods, "mesas": mesas}


@router.post("/pre-pedidos", status_code=201)
def criar_pre_pedido(body: PrePedidoIn):
    """Recebe pré-pedido do celular do cliente (aguarda confirmação no caixa/garçom)."""
    with get_write_conn() as conn:
        mesa = conn.execute(
            "SELECT id, numero, nome FROM mesas WHERE numero = ? AND ativo = 1",
            (body.mesa_numero,),
        ).fetchone()
        if not mesa:
            raise HTTPException(status_code=404, detail=f"Mesa {body.mesa_numero} não encontrada")

        ts = now_iso()
        cur = conn.execute(
            """INSERT INTO pre_pedidos (mesa_id, nome_cliente, observacoes, status, criado_em)
               VALUES (?, ?, ?, 'AGUARDANDO_CONFIRMACAO', ?)""",
            (mesa["id"], body.nome_cliente.strip(), body.observacoes.strip(), ts),
        )
        pre_id = int(cur.lastrowid)
        total = 0.0
        for it in body.itens:
            prod = conn.execute(
                "SELECT id, nome, preco FROM produtos WHERE id = ? AND ativo = 1 AND disponivel_cardapio = 1",
                (it.produto_id,),
            ).fetchone()
            if not prod:
                raise HTTPException(status_code=404, detail=f"Produto #{it.produto_id} indisponível")
            conn.execute(
                """INSERT INTO pre_pedido_itens (pre_pedido_id, produto_id, quantidade, preco_unitario, observacao)
                   VALUES (?, ?, ?, ?, ?)""",
                (pre_id, prod["id"], it.quantidade, prod["preco"], it.observacao.strip()),
            )
            total += float(prod["preco"]) * float(it.quantidade)

    hub.emit_sync(
        "NOVO_PRE_PEDIDO",
        {"pre_pedido_id": pre_id, "mesa_numero": mesa["numero"], "nome_cliente": body.nome_cliente, "total": round(total, 2)},
    )
    return {
        "id": pre_id,
        "mesa_numero": mesa["numero"],
        "status": "AGUARDANDO_CONFIRMACAO",
        "total_estimado": round(total, 2),
        "mensagem": "Pré-pedido enviado! Nossa equipe confirmará em instantes.",
    }


@router.get("/pre-pedidos")
def listar_pre_pedidos(
    status: str = "AGUARDANDO_CONFIRMACAO",
    _: dict = Depends(require_permission("pdv.caixa", "pdv.garcom")),
):
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT pp.*, m.numero AS mesa_numero, m.nome AS mesa_nome
               FROM pre_pedidos pp
               JOIN mesas m ON m.id = pp.mesa_id
               WHERE pp.status = ?
               ORDER BY pp.id DESC""",
            (status,),
        ).fetchall()
        out = []
        for r in rows:
            itens = [
                dict(i)
                for i in conn.execute(
                    """SELECT ppi.*, p.nome AS produto_nome
                       FROM pre_pedido_itens ppi
                       JOIN produtos p ON p.id = ppi.produto_id
                       WHERE ppi.pre_pedido_id = ?""",
                    (r["id"],),
                ).fetchall()
            ]
            total = round(sum(float(i["preco_unitario"]) * float(i["quantidade"]) for i in itens), 2)
            out.append({**dict(r), "total": total, "itens": itens})
        return out


@router.post("/pre-pedidos/{pre_id}/converter-pedido")
def converter_pre_pedido(
    pre_id: int,
    user: dict = Depends(require_permission("pdv.caixa", "pdv.garcom")),
):
    """Converte pré-pedido em pedido real com trava atômica (evita duplicidade 409)."""
    alertas_estoque: list[dict] = []
    with get_write_conn() as conn:
        pp = conn.execute("SELECT * FROM pre_pedidos WHERE id = ?", (pre_id,)).fetchone()
        if not pp:
            raise HTTPException(status_code=404, detail="Pré-pedido não encontrado")
        if pp["status"] != "AGUARDANDO_CONFIRMACAO":
            raise HTTPException(
                status_code=409,
                detail=f"Pré-pedido #{pre_id} já foi processado (status={pp['status']})",
            )

        comanda = garantir_comanda_aberta(conn, pp["mesa_id"], pp["nome_cliente"])
        ts = now_iso()
        cur = conn.execute(
            """INSERT INTO pedidos (mesa_id, comanda_id, usuario_id, origem, status, observacoes, criado_em, atualizado_em)
               VALUES (?, ?, ?, 'CARDAPIO_QR', 'ABERTO', ?, ?, ?)""",
            (pp["mesa_id"], comanda["id"], user["id"], pp["observacoes"], ts, ts),
        )
        pedido_id = int(cur.lastrowid)

        itens = conn.execute("SELECT * FROM pre_pedido_itens WHERE pre_pedido_id = ?", (pre_id,)).fetchall()
        for it in itens:
            _, alerts = lancar_item_pedido_com_baixa_estoque(
                conn,
                pedido_id=pedido_id,
                produto_id=it["produto_id"],
                quantidade=float(it["quantidade"]),
                comanda_id=comanda["id"],
                observacao=it["observacao"],
                usuario_id=user["id"],
            )
            alertas_estoque.extend(alerts)

        conn.execute(
            """UPDATE pre_pedidos
               SET status = 'CONVERTIDO', pedido_convertido_id = ?, convertido_em = ?
               WHERE id = ?""",
            (pedido_id, ts, pre_id),
        )
        registrar_auditoria(
            conn,
            user,
            "CONVERTER_PRE_PEDIDO",
            "pre_pedidos",
            pre_id,
            f"pedido_id={pedido_id} comanda={comanda['codigo_barras']}",
        )

    hub.emit_sync("NOVO_PEDIDO", {"pedido_id": pedido_id, "mesa_id": pp["mesa_id"], "origem": "CARDAPIO_QR"})
    for al in alertas_estoque:
        hub.emit_sync("ALERTA_ESTOQUE", al)
    return {"ok": True, "pre_pedido_id": pre_id, "pedido_id": pedido_id, "comanda": comanda}


@router.post("/pre-pedidos/{pre_id}/recusar")
def recusar_pre_pedido(
    pre_id: int,
    user: dict = Depends(require_permission("pdv.caixa", "pdv.garcom")),
):
    with get_write_conn() as conn:
        pp = conn.execute("SELECT status FROM pre_pedidos WHERE id = ?", (pre_id,)).fetchone()
        if not pp:
            raise HTTPException(status_code=404, detail="Pré-pedido não encontrado")
        if pp["status"] != "AGUARDANDO_CONFIRMACAO":
            raise HTTPException(status_code=409, detail="Pré-pedido já foi processado")
        conn.execute("UPDATE pre_pedidos SET status = 'RECUSADO' WHERE id = ?", (pre_id,))
        registrar_auditoria(conn, user, "RECUSAR_PRE_PEDIDO", "pre_pedidos", pre_id)
    hub.emit_sync("PRE_PEDIDO_ATUALIZADO", {"pre_pedido_id": pre_id, "status": "RECUSADO"})
    return {"ok": True}
