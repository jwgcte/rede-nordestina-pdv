"""Router principal de PDV: Mesas, Comandas (código de barras), Pedidos, KDS e Caixa."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field

from app.auth import require_permission
from app.db import get_conn, get_write_conn, now_iso, registrar_auditoria
from app.services.escpos import gerar_escpos_bytes, gerar_texto_comanda, get_comanda_config
from app.services.fiscal import enfileirar_documento_fiscal
from app.services.orders import (
    atualizar_status_mesa,
    calcular_conta_mesa,
    garantir_comanda_aberta,
    lancar_item_pedido_com_baixa_estoque,
    to_dec,
    to_float,
)
from app.services.tv_hub import hub

router = APIRouter(prefix="/api", tags=["pdv"])


class AbrirComandaIn(BaseModel):
    mesa_id: int
    nome_pessoa: str = Field(..., min_length=1, max_length=80)
    cliente_id: int | None = None


class TransferirComandaIn(BaseModel):
    nova_mesa_id: int


class PedidoItemIn(BaseModel):
    produto_id: int
    quantidade: float = Field(..., gt=0, le=100)
    comanda_id: int | None = None
    compartilhado: bool = False
    observacao: str = Field(default="", max_length=300)
    adicionais_ids: list[int] = Field(default_factory=list)


class CriarPedidoIn(BaseModel):
    mesa_id: int | None = None
    codigo_comanda: str | None = None
    comanda_id: int | None = None
    origem: str = Field(default="GARCOM", pattern="^(GARCOM|CAIXA)$")
    observacoes: str = Field(default="", max_length=300)
    itens: list[PedidoItemIn] = Field(..., min_length=1)


class AtualizarStatusItemIn(BaseModel):
    status_preparo: str = Field(..., pattern="^(PENDENTE|EM_PREPARO|PRONTO|ENTREGUE|CANCELADO)$")


class AbrirCaixaIn(BaseModel):
    saldo_inicial: float = Field(default=0, ge=0)
    observacoes: str = Field(default="", max_length=300)


class PagarMesaIn(BaseModel):
    mesa_id: int
    comanda_id: int | None = None
    cliente_id: int | None = None
    forma_pagamento: str = Field(..., pattern="^(DINHEIRO|PIX|CREDITO|DEBITO|FIADO)$")
    taxa_pct: float = Field(default=10.0, ge=0, le=30)
    valor_desconto: float = Field(default=0.0, ge=0)
    valor_recebido: float | None = Field(default=None, ge=0)
    cpf_cnpj_nota: str | None = Field(default=None, max_length=20)
    emitir_fiscal: bool = True


class FecharCaixaCegoIn(BaseModel):
    total_informado_dinheiro: float = Field(..., ge=0)
    total_informado_pix: float = Field(..., ge=0)
    total_informado_credito: float = Field(..., ge=0)
    total_informado_debito: float = Field(..., ge=0)
    observacoes: str = Field(default="", max_length=400)


# --- MESAS & COMANDAS ---
@router.get("/mesas")
def listar_mesas(_: dict = Depends(require_permission("pdv.garcom", "pdv.caixa", "pdv.cozinha"))):
    with get_conn() as conn:
        mesas = conn.execute("SELECT * FROM mesas WHERE ativo = 1 ORDER BY numero").fetchall()
        out = []
        for m in mesas:
            comandas = [
                dict(c)
                for c in conn.execute(
                    """SELECT c.id, c.nome_pessoa, c.codigo_barras, c.cliente_id, c.status, c.aberta_em
                       FROM comandas_pessoas c
                       WHERE c.mesa_id = ? AND c.status = 'ABERTA'
                       ORDER BY c.id""",
                    (m["id"],),
                ).fetchall()
            ]
            conta = calcular_conta_mesa(conn, m["id"], taxa_pct=0.0) if comandas else {"subtotal": 0.0}
            out.append({**dict(m), "comandas_abertas": comandas, "subtotal_aberto": conta["subtotal"]})
        return out


@router.post("/comandas/abrir", status_code=201)
def abrir_comanda(
    body: AbrirComandaIn,
    user: dict = Depends(require_permission("pdv.garcom", "pdv.caixa")),
):
    with get_write_conn() as conn:
        comanda = garantir_comanda_aberta(conn, body.mesa_id, body.nome_pessoa, body.cliente_id)
        registrar_auditoria(conn, user, "ABRIR_COMANDA", "comandas_pessoas", comanda["id"], comanda["codigo_barras"])
    hub.emit_sync("MESA_ATUALIZADA", {"mesa_id": body.mesa_id})
    return comanda


@router.get("/comandas/codigo/{codigo}")
def buscar_comanda_codigo(
    codigo: str,
    taxa_pct: float = 10.0,
    _: dict = Depends(require_permission("pdv.garcom", "pdv.caixa")),
):
    with get_conn() as conn:
        row = conn.execute(
            """SELECT c.*, m.numero AS mesa_numero, m.nome AS mesa_nome
               FROM comandas_pessoas c
               JOIN mesas m ON m.id = c.mesa_id
               WHERE UPPER(c.codigo_barras) = UPPER(?)""",
            (codigo.strip(),),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Comanda '{codigo}' não encontrada")
        conta = calcular_conta_mesa(conn, row["mesa_id"], taxa_pct=taxa_pct)
        pessoa = next((p for p in conta["pessoas"] if p["comanda_id"] == row["id"]), None)
        return {"comanda": dict(row), "conta_pessoa": pessoa, "conta_mesa": conta}


@router.post("/comandas/{comanda_id}/transferir")
def transferir_comanda(
    comanda_id: int,
    body: TransferirComandaIn,
    user: dict = Depends(require_permission("pdv.transferir", "pdv.caixa")),
):
    """Transfere comanda e seus pedidos abertos para outra mesa preservando o código de barras."""
    with get_write_conn() as conn:
        com = conn.execute("SELECT * FROM comandas_pessoas WHERE id = ? AND status = 'ABERTA'", (comanda_id,)).fetchone()
        if not com:
            raise HTTPException(status_code=404, detail="Comanda aberta não encontrada")
        nova_mesa = conn.execute("SELECT * FROM mesas WHERE id = ? AND ativo = 1", (body.nova_mesa_id,)).fetchone()
        if not nova_mesa:
            raise HTTPException(status_code=404, detail="Mesa de destino não encontrada")
        mesa_origem_id = com["mesa_id"]
        if mesa_origem_id == body.nova_mesa_id:
            return {"ok": True, "mesa_id": body.nova_mesa_id}

        conn.execute("UPDATE comandas_pessoas SET mesa_id = ? WHERE id = ?", (body.nova_mesa_id, comanda_id))
        conn.execute(
            """UPDATE pedidos SET mesa_id = ?, atualizado_em = ?
               WHERE comanda_id = ? AND status NOT IN ('PAGO', 'CANCELADO')""",
            (body.nova_mesa_id, now_iso(), comanda_id),
        )
        atualizar_status_mesa(conn, mesa_origem_id)
        atualizar_status_mesa(conn, body.nova_mesa_id)
        registrar_auditoria(
            conn,
            user,
            "TRANSFERIR_COMANDA",
            "comandas_pessoas",
            comanda_id,
            f"de mesa {mesa_origem_id} para mesa {body.nova_mesa_id} codigo={com['codigo_barras']}",
        )
    hub.emit_sync("MESA_ATUALIZADA", {"mesa_id": mesa_origem_id})
    hub.emit_sync("MESA_ATUALIZADA", {"mesa_id": body.nova_mesa_id})
    return {"ok": True, "comanda_id": comanda_id, "codigo_barras": com["codigo_barras"], "nova_mesa_id": body.nova_mesa_id}


@router.get("/comandas/{comanda_id}/preview-impressao")
def preview_impressao_comanda(
    comanda_id: int,
    taxa_pct: float = 10.0,
    _: dict = Depends(require_permission("pdv.garcom", "pdv.caixa")),
):
    with get_conn() as conn:
        com = conn.execute(
            """SELECT c.*, m.nome AS mesa_nome FROM comandas_pessoas c JOIN mesas m ON m.id = c.mesa_id WHERE c.id = ?""",
            (comanda_id,),
        ).fetchone()
        if not com:
            raise HTTPException(status_code=404, detail="Comanda não encontrada")
        cfg = get_comanda_config(conn)
        conta = calcular_conta_mesa(conn, com["mesa_id"], taxa_pct=taxa_pct)
        pessoa = next((p for p in conta["pessoas"] if p["comanda_id"] == comanda_id), None)
        texto = gerar_texto_comanda(
            cfg,
            mesa_nome=com["mesa_nome"],
            nome_pessoa=com["nome_pessoa"],
            codigo_barras=com["codigo_barras"],
            itens=pessoa["itens"] if pessoa else [],
            subtotal=pessoa["subtotal"] if pessoa else 0.0,
            taxa_servico=pessoa["taxa_servico"] if pessoa else 0.0,
            total=pessoa["total"] if pessoa else 0.0,
        )
        return {"texto": texto, "codigo_barras": com["codigo_barras"], "largura_colunas": cfg["largura_colunas"]}


@router.get("/comandas/{comanda_id}/escpos")
def baixar_escpos_comanda(
    comanda_id: int,
    taxa_pct: float = 10.0,
    _: dict = Depends(require_permission("pdv.garcom", "pdv.caixa")),
):
    prev = preview_impressao_comanda(comanda_id, taxa_pct)
    raw = gerar_escpos_bytes(prev["texto"], prev["codigo_barras"])
    return Response(
        content=raw,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="comanda_{prev["codigo_barras"]}.bin"'},
    )


@router.get("/mesas/{mesa_id}/conta")
def obter_conta_mesa(
    mesa_id: int,
    taxa_pct: float = 10.0,
    _: dict = Depends(require_permission("pdv.garcom", "pdv.caixa")),
):
    with get_conn() as conn:
        return calcular_conta_mesa(conn, mesa_id, taxa_pct=taxa_pct)


# --- PEDIDOS & COZINHA (KDS) ---
@router.post("/pedidos", status_code=201)
def criar_pedido(
    body: CriarPedidoIn,
    user: dict = Depends(require_permission("pdv.garcom", "pdv.caixa")),
):
    alertas_estoque: list[dict[str, Any]] = []
    with get_write_conn() as conn:
        mesa_id = body.mesa_id
        comanda_id = body.comanda_id

        if body.codigo_comanda:
            com = conn.execute(
                "SELECT id, mesa_id, status FROM comandas_pessoas WHERE UPPER(codigo_barras) = UPPER(?)",
                (body.codigo_comanda.strip(),),
            ).fetchone()
            if not com or com["status"] != "ABERTA":
                raise HTTPException(status_code=404, detail=f"Comanda aberta '{body.codigo_comanda}' não encontrada")
            comanda_id = com["id"]
            mesa_id = com["mesa_id"]

        if mesa_id is None:
            raise HTTPException(status_code=400, detail="Informe mesa_id ou codigo_comanda")

        mesa = conn.execute("SELECT id, status FROM mesas WHERE id = ? AND ativo = 1", (mesa_id,)).fetchone()
        if not mesa:
            raise HTTPException(status_code=404, detail="Mesa não encontrada")

        # Se não existir comanda e o pedido não informou uma, cria uma comanda automática
        if comanda_id is None:
            existing = conn.execute(
                "SELECT id FROM comandas_pessoas WHERE mesa_id = ? AND status = 'ABERTA' ORDER BY id LIMIT 1",
                (mesa_id,),
            ).fetchone()
            if existing:
                comanda_id = existing["id"]
            else:
                nova = garantir_comanda_aberta(conn, mesa_id, f"Mesa {mesa_id:02d}")
                comanda_id = nova["id"]

        ts = now_iso()
        cur = conn.execute(
            """INSERT INTO pedidos (mesa_id, comanda_id, usuario_id, origem, status, observacoes, criado_em, atualizado_em)
               VALUES (?, ?, ?, ?, 'ABERTO', ?, ?, ?)""",
            (mesa_id, comanda_id, user["id"], body.origem, body.observacoes.strip(), ts, ts),
        )
        pedido_id = int(cur.lastrowid)

        for it in body.itens:
            item_comanda = it.comanda_id if it.comanda_id is not None else comanda_id
            _, alerts = lancar_item_pedido_com_baixa_estoque(
                conn,
                pedido_id=pedido_id,
                produto_id=it.produto_id,
                quantidade=it.quantidade,
                comanda_id=None if it.compartilhado else item_comanda,
                compartilhado=it.compartilhado,
                observacao=it.observacao,
                adicionais_ids=it.adicionais_ids,
                usuario_id=user["id"],
            )
            alertas_estoque.extend(alerts)

        atualizar_status_mesa(conn, mesa_id)
        registrar_auditoria(conn, user, "CRIAR_PEDIDO", "pedidos", pedido_id, f"mesa={mesa_id} itens={len(body.itens)}")

    hub.emit_sync("NOVO_PEDIDO", {"pedido_id": pedido_id, "mesa_id": mesa_id})
    for al in alertas_estoque:
        hub.emit_sync("ALERTA_ESTOQUE", al)
    return {"id": pedido_id, "mesa_id": mesa_id, "comanda_id": comanda_id, "alertas_estoque": alertas_estoque}


@router.get("/cozinha/fila")
def listar_fila_cozinha(
    destino: str = "",
    _: dict = Depends(require_permission("pdv.cozinha", "pdv.garcom", "pdv.caixa")),
):
    with get_conn() as conn:
        sql = """
            SELECT i.id, i.pedido_id, i.quantidade, i.destino_preparo, i.status_preparo,
                   i.observacao, i.criado_em, i.pronto_em,
                   p.nome AS produto_nome,
                   m.numero AS mesa_numero, m.nome AS mesa_nome,
                   c.nome_pessoa, c.codigo_barras
            FROM itens_pedido i
            JOIN pedidos pe ON pe.id = i.pedido_id
            JOIN produtos p ON p.id = i.produto_id
            JOIN mesas m ON m.id = pe.mesa_id
            LEFT JOIN comandas_pessoas c ON c.id = COALESCE(i.comanda_id, pe.comanda_id)
            WHERE i.status_preparo IN ('PENDENTE', 'EM_PREPARO', 'PRONTO')
              AND i.destino_preparo != 'NENHUM'
              AND pe.status NOT IN ('CANCELADO', 'PAGO')
        """
        params: list[Any] = []
        if destino in ("COZINHA", "BAR"):
            sql += " AND i.destino_preparo = ?"
            params.append(destino)
        sql += " ORDER BY CASE i.status_preparo WHEN 'EM_PREPARO' THEN 1 WHEN 'PENDENTE' THEN 2 ELSE 3 END, i.id ASC"
        rows = conn.execute(sql, params).fetchall()
        out = []
        for r in rows:
            adds = [
                a["nome"]
                for a in conn.execute(
                    "SELECT nome FROM itens_pedido_adicionais WHERE item_pedido_id = ?",
                    (r["id"],),
                ).fetchall()
            ]
            out.append({**dict(r), "adicionais": adds})
        return out


@router.patch("/cozinha/itens/{item_id}")
def atualizar_status_item_cozinha(
    item_id: int,
    body: AtualizarStatusItemIn,
    user: dict = Depends(require_permission("pdv.cozinha", "pdv.garcom", "pdv.caixa")),
):
    ts = now_iso()
    tv_payload = None
    with get_write_conn() as conn:
        row = conn.execute(
            """SELECT i.*, pe.mesa_id, pe.comanda_id AS pedido_comanda_id, p.nome AS produto_nome,
                      m.nome AS mesa_nome, m.numero AS mesa_numero,
                      c.nome_pessoa, c.codigo_barras
               FROM itens_pedido i
               JOIN pedidos pe ON pe.id = i.pedido_id
               JOIN produtos p ON p.id = i.produto_id
               JOIN mesas m ON m.id = pe.mesa_id
               LEFT JOIN comandas_pessoas c ON c.id = COALESCE(i.comanda_id, pe.comanda_id)
               WHERE i.id = ?""",
            (item_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Item de pedido não encontrado")

        pronto_em = ts if body.status_preparo == "PRONTO" else row["pronto_em"]
        conn.execute(
            "UPDATE itens_pedido SET status_preparo = ?, pronto_em = ? WHERE id = ?",
            (body.status_preparo, pronto_em, item_id),
        )
        conn.execute(
            "UPDATE pedidos SET status = ?, atualizado_em = ? WHERE id = ? AND status NOT IN ('PAGO', 'CANCELADO')",
            ("EM_PREPARO" if body.status_preparo == "EM_PREPARO" else body.status_preparo if body.status_preparo == "PRONTO" else "ABERTO", ts, row["pedido_id"]),
        )
        registrar_auditoria(conn, user, f"KDS_{body.status_preparo}", "itens_pedido", item_id, row["produto_nome"])

        if body.status_preparo == "PRONTO":
            tv_payload = {
                "item_id": item_id,
                "pedido_id": row["pedido_id"],
                "produto_nome": row["produto_nome"],
                "mesa_nome": row["mesa_nome"],
                "mesa_numero": row["mesa_numero"],
                "nome_pessoa": row["nome_pessoa"] or row["mesa_nome"],
                "codigo_barras": row["codigo_barras"] or f"#{row['pedido_id']}",
                "pronto_em": ts,
            }

    hub.emit_sync("KDS_ATUALIZADO", {"item_id": item_id, "status_preparo": body.status_preparo})
    if tv_payload:
        hub.emit_sync("NOVO_PEDIDO_PRONTO", tv_payload, tv=True)
    return {"ok": True, "item_id": item_id, "status_preparo": body.status_preparo}


# --- CAIXA & PAGAMENTOS ---
def _resumo_caixa(conn, caixa_id: int) -> dict[str, float]:
    totais = {"DINHEIRO": 0.0, "PIX": 0.0, "CREDITO": 0.0, "DEBITO": 0.0, "FIADO": 0.0}
    rows = conn.execute(
        "SELECT forma_pagamento, SUM(valor_total) AS total FROM pagamentos WHERE caixa_id = ? GROUP BY forma_pagamento",
        (caixa_id,),
    ).fetchall()
    for r in rows:
        totais[r["forma_pagamento"]] = round(float(r["total"] or 0), 2)
    return totais


@router.get("/caixa/atual")
def obter_caixa_atual(_: dict = Depends(require_permission("pdv.caixa", "relatorios.ver"))):
    with get_conn() as conn:
        row = conn.execute(
            """SELECT c.*, u.nome AS usuario_abertura_nome
               FROM caixas c
               JOIN usuarios u ON u.id = c.usuario_abertura_id
               WHERE c.status = 'ABERTO'
               ORDER BY c.id DESC LIMIT 1"""
        ).fetchone()
        if not row:
            return {"aberto": False, "caixa": None}
        totais = _resumo_caixa(conn, row["id"])
        return {
            "aberto": True,
            "caixa": {
                **dict(row),
                "totais_sistema": totais,
                "total_fisico": round(totais["DINHEIRO"] + totais["PIX"] + totais["CREDITO"] + totais["DEBITO"], 2),
            },
        }


@router.get("/caixa/ultimo-fechado")
def obter_ultimo_fechado(_: dict = Depends(require_permission("pdv.caixa", "relatorios.ver"))):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM caixas WHERE status = 'FECHADO' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return {"caixa": dict(row) if row else None}


@router.post("/caixa/abrir", status_code=201)
def abrir_caixa(
    body: AbrirCaixaIn,
    user: dict = Depends(require_permission("pdv.caixa")),
):
    with get_write_conn() as conn:
        if conn.execute("SELECT 1 FROM caixas WHERE status = 'ABERTO'").fetchone():
            raise HTTPException(status_code=409, detail="Já existe um caixa aberto")
        ts = now_iso()
        cur = conn.execute(
            """INSERT INTO caixas (usuario_abertura_id, status, saldo_inicial, observacoes, aberto_em)
               VALUES (?, 'ABERTO', ?, ?, ?)""",
            (user["id"], body.saldo_inicial, body.observacoes.strip(), ts),
        )
        cid = int(cur.lastrowid)
        registrar_auditoria(conn, user, "ABRIR_CAIXA", "caixas", cid, f"saldo_inicial={body.saldo_inicial}")
    hub.emit_sync("CAIXA_ATUALIZADO", {"caixa_id": cid, "status": "ABERTO"})
    return {"id": cid, "status": "ABERTO", "saldo_inicial": body.saldo_inicial}


@router.post("/caixa/pagar")
def pagar_mesa_ou_comanda(
    body: PagarMesaIn,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: dict = Depends(require_permission("pdv.caixa")),
):
    """Recebe pagamento (mesa inteira ou comanda individual) com idempotência, fiado e fila fiscal."""
    idem = idempotency_key.strip() if idempotency_key else None

    with get_write_conn() as conn:
        if idem:
            prev = conn.execute(
                "SELECT resposta_json FROM idempotency_keys WHERE chave = ?", (idem,)
            ).fetchone()
            if prev:
                return json.loads(prev["resposta_json"])

        caixa = conn.execute("SELECT * FROM caixas WHERE status = 'ABERTO' ORDER BY id DESC LIMIT 1").fetchone()
        if not caixa:
            raise HTTPException(status_code=400, detail="Abra o caixa antes de registrar pagamentos")

        conta = calcular_conta_mesa(conn, body.mesa_id, taxa_pct=body.taxa_pct)
        if body.comanda_id is not None:
            pessoa = next((p for p in conta["pessoas"] if p["comanda_id"] == body.comanda_id), None)
            if not pessoa:
                raise HTTPException(status_code=404, detail="Comanda aberta não encontrada nesta mesa")
            subtotal = to_dec(pessoa["subtotal"])
            taxa = to_dec(pessoa["taxa_servico"])
            cliente_id = body.cliente_id or pessoa["cliente_id"]
        else:
            subtotal = to_dec(conta["subtotal"])
            taxa = to_dec(conta["taxa_servico"])
            cliente_id = body.cliente_id

        if subtotal <= 0:
            raise HTTPException(status_code=400, detail="Não há itens em aberto para pagamento")

        desconto = to_dec(body.valor_desconto)
        total = max(to_dec(0), subtotal + taxa - desconto)

        # Validações de FIADO
        cpf_cnpj_nota = (body.cpf_cnpj_nota or "").strip() or None
        if cliente_id is not None:
            cli = conn.execute("SELECT * FROM clientes WHERE id = ? AND ativo = 1", (cliente_id,)).fetchone()
            if not cli:
                raise HTTPException(status_code=404, detail="Cliente não encontrado")
            if not cpf_cnpj_nota and cli["cpf_cnpj"]:
                cpf_cnpj_nota = cli["cpf_cnpj"]
        else:
            cli = None

        if body.forma_pagamento == "FIADO":
            if not cli:
                raise HTTPException(status_code=400, detail="Selecione um cliente cadastrado para lançar no Fiado")
            saldo_atual = to_dec(cli["saldo_fiado"])
            limite = to_dec(cli["limite_fiado"])
            novo_saldo = saldo_atual + total
            if limite > 0 and novo_saldo > limite:
                raise HTTPException(
                    status_code=400,
                    detail=f"Limite de fiado excedido (limite R$ {limite:.2f}, ficaria R$ {novo_saldo:.2f})",
                )
        else:
            novo_saldo = None

        # Troco para dinheiro
        valor_recebido = to_dec(body.valor_recebido) if body.valor_recebido is not None else total
        troco = to_dec(0)
        if body.forma_pagamento == "DINHEIRO":
            if valor_recebido < total:
                raise HTTPException(status_code=400, detail="Valor recebido inferior ao total da conta")
            troco = valor_recebido - total

        ts = now_iso()
        cur = conn.execute(
            """INSERT INTO pagamentos
               (caixa_id, mesa_id, comanda_id, cliente_id, forma_pagamento,
                valor_subtotal, valor_taxa, valor_desconto, valor_total,
                valor_recebido, troco, idempotency_key, usuario_id, criado_em)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                caixa["id"],
                body.mesa_id,
                body.comanda_id,
                cliente_id,
                body.forma_pagamento,
                to_float(subtotal),
                to_float(taxa),
                to_float(desconto),
                to_float(total),
                to_float(valor_recebido),
                to_float(troco),
                idem,
                user["id"],
                ts,
            ),
        )
        pag_id = int(cur.lastrowid)

        # Movimento na conta corrente se FIADO
        if body.forma_pagamento == "FIADO" and cli is not None and novo_saldo is not None:
            conn.execute("UPDATE clientes SET saldo_fiado = ? WHERE id = ?", (to_float(novo_saldo), cli["id"]))
            conn.execute(
                """INSERT INTO conta_corrente_clientes
                   (cliente_id, tipo, valor, saldo_apos, descricao, referencia_tipo, referencia_id, usuario_id, criado_em)
                   VALUES (?, 'DEBITO_FIADO', ?, ?, ?, 'PAGAMENTO', ?, ?, ?)""",
                (
                    cli["id"],
                    to_float(total),
                    to_float(novo_saldo),
                    f"Consumo Mesa #{body.mesa_id}",
                    pag_id,
                    user["id"],
                    ts,
                ),
            )

        # Fecha comanda(s) e marca pedidos como PAGO
        if body.comanda_id is not None:
            conn.execute(
                "UPDATE comandas_pessoas SET status = 'FECHADA', fechada_em = ? WHERE id = ?",
                (ts, body.comanda_id),
            )
            conn.execute(
                """UPDATE pedidos SET status = 'PAGO', atualizado_em = ?
                   WHERE comanda_id = ? AND status NOT IN ('PAGO', 'CANCELADO')""",
                (ts, body.comanda_id),
            )
        else:
            conn.execute(
                "UPDATE comandas_pessoas SET status = 'FECHADA', fechada_em = ? WHERE mesa_id = ? AND status = 'ABERTA'",
                (ts, body.mesa_id),
            )
            conn.execute(
                """UPDATE pedidos SET status = 'PAGO', atualizado_em = ?
                   WHERE mesa_id = ? AND status NOT IN ('PAGO', 'CANCELADO')""",
                (ts, body.mesa_id),
            )

        atualizar_status_mesa(conn, body.mesa_id)

        fiscal_id = None
        if body.emitir_fiscal:
            fiscal_id = enfileirar_documento_fiscal(
                conn,
                pagamento_id=pag_id,
                valor_total=to_float(total),
                cpf_cnpj_cliente=cpf_cnpj_nota,
            )

        resposta = {
            "ok": True,
            "pagamento_id": pag_id,
            "forma_pagamento": body.forma_pagamento,
            "subtotal": to_float(subtotal),
            "taxa_servico": to_float(taxa),
            "desconto": to_float(desconto),
            "total": to_float(total),
            "troco": to_float(troco),
            "documento_fiscal_id": fiscal_id,
            "cpf_cnpj_nota": cpf_cnpj_nota,
        }
        if idem:
            conn.execute(
                "INSERT INTO idempotency_keys (chave, rota, resposta_json, criado_em) VALUES (?, '/api/caixa/pagar', ?, ?)",
                (idem, json.dumps(resposta), ts),
            )
        registrar_auditoria(
            conn,
            user,
            "PAGAMENTO",
            "pagamentos",
            pag_id,
            f"mesa={body.mesa_id} forma={body.forma_pagamento} total={to_float(total)}",
        )

    hub.emit_sync("MESA_ATUALIZADA", {"mesa_id": body.mesa_id})
    hub.emit_sync("CAIXA_ATUALIZADO", {"pagamento_id": pag_id})
    return resposta


@router.post("/caixa/fechar-cego")
def fechar_caixa_cego(
    body: FecharCaixaCegoIn,
    user: dict = Depends(require_permission("pdv.caixa")),
):
    """Fechamento cego do caixa (Fiado separado do caixa físico)."""
    with get_write_conn() as conn:
        caixa = conn.execute("SELECT * FROM caixas WHERE status = 'ABERTO' ORDER BY id DESC LIMIT 1").fetchone()
        if not caixa:
            raise HTTPException(status_code=400, detail="Não há caixa aberto para fechar")

        sis = _resumo_caixa(conn, caixa["id"])
        sis_dinheiro_esperado = to_dec(caixa["saldo_inicial"]) + to_dec(sis["DINHEIRO"])
        sis_fisico = sis_dinheiro_esperado + to_dec(sis["PIX"]) + to_dec(sis["CREDITO"]) + to_dec(sis["DEBITO"])
        informado_total = (
            to_dec(body.total_informado_dinheiro)
            + to_dec(body.total_informado_pix)
            + to_dec(body.total_informado_credito)
            + to_dec(body.total_informado_debito)
        )
        diferenca = informado_total - sis_fisico
        ts = now_iso()

        conn.execute(
            """UPDATE caixas
               SET usuario_fechamento_id = ?, status = 'FECHADO',
                   total_sistema_dinheiro = ?, total_sistema_pix = ?,
                   total_sistema_credito = ?, total_sistema_debito = ?,
                   total_sistema_fiado = ?,
                   total_informado_dinheiro = ?, total_informado_pix = ?,
                   total_informado_credito = ?, total_informado_debito = ?,
                   diferenca_caixa = ?, observacoes = ?, fechado_em = ?
               WHERE id = ?""",
            (
                user["id"],
                to_float(sis_dinheiro_esperado),
                sis["PIX"],
                sis["CREDITO"],
                sis["DEBITO"],
                sis["FIADO"],
                body.total_informado_dinheiro,
                body.total_informado_pix,
                body.total_informado_credito,
                body.total_informado_debito,
                to_float(diferenca),
                body.observacoes.strip(),
                ts,
                caixa["id"],
            ),
        )
        registrar_auditoria(
            conn,
            user,
            "FECHAR_CAIXA_CEGO",
            "caixas",
            caixa["id"],
            f"diferenca={to_float(diferenca)} fiado={sis['FIADO']}",
        )

    hub.emit_sync("CAIXA_ATUALIZADO", {"caixa_id": caixa["id"], "status": "FECHADO"})
    return {
        "ok": True,
        "caixa_id": caixa["id"],
        "total_sistema_fisico": to_float(sis_fisico),
        "total_informado": to_float(informado_total),
        "diferenca": to_float(diferenca),
        "total_fiado_separado": sis["FIADO"],
        "sistema_por_forma": sis,
    }
