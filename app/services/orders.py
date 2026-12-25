"""Regras de negócio de pedidos, comandas, baixa de estoque e divisão exata de conta."""

from __future__ import annotations

import secrets
import sqlite3
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from fastapi import HTTPException

from app.db import now_iso


def to_dec(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def to_float(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def generate_barcode() -> str:
    """Gera código de comanda único estilo CMD-XXXXXXXX."""
    digits = "".join(str(secrets.randbelow(10)) for _ in range(8))
    return f"CMD-{digits}"


def garantir_comanda_aberta(
    conn: sqlite3.Connection,
    mesa_id: int,
    nome_pessoa: str,
    cliente_id: int | None = None,
) -> dict[str, Any]:
    mesa = conn.execute("SELECT id, numero, nome, status FROM mesas WHERE id = ? AND ativo = 1", (mesa_id,)).fetchone()
    if not mesa:
        raise HTTPException(status_code=404, detail="Mesa não encontrada")

    codigo = generate_barcode()
    while conn.execute("SELECT 1 FROM comandas_pessoas WHERE codigo_barras = ?", (codigo,)).fetchone():
        codigo = generate_barcode()

    if cliente_id is not None:
        cli = conn.execute("SELECT id FROM clientes WHERE id = ? AND ativo = 1", (cliente_id,)).fetchone()
        if not cli:
            raise HTTPException(status_code=404, detail="Cliente informado não encontrado")

    ts = now_iso()
    cur = conn.execute(
        """INSERT INTO comandas_pessoas (mesa_id, nome_pessoa, codigo_barras, cliente_id, status, aberta_em)
           VALUES (?, ?, ?, ?, 'ABERTA', ?)""",
        (mesa_id, nome_pessoa.strip() or "Cliente", codigo, cliente_id, ts),
    )
    if mesa["status"] == "LIVRE":
        conn.execute("UPDATE mesas SET status = 'OCUPADA' WHERE id = ?", (mesa_id,))

    row = conn.execute("SELECT * FROM comandas_pessoas WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def lancar_item_pedido_com_baixa_estoque(
    conn: sqlite3.Connection,
    *,
    pedido_id: int,
    produto_id: int,
    quantidade: float,
    comanda_id: int | None = None,
    compartilhado: bool = False,
    observacao: str = "",
    adicionais_ids: list[int] | None = None,
    usuario_id: int | None = None,
) -> tuple[int, list[dict[str, Any]]]:
    """Insere item no pedido, soma adicionais, baixa ficha técnica e retorna alertas de estoque mínimo."""
    if quantidade <= 0:
        raise HTTPException(status_code=400, detail="Quantidade deve ser maior que zero")
    if len(observacao or "") > 300:
        raise HTTPException(status_code=400, detail="Observação excede 300 caracteres")

    prod = conn.execute(
        """SELECT p.id, p.nome, p.preco, p.ativo, c.destino_preparo
           FROM produtos p
           JOIN categorias c ON c.id = p.categoria_id
           WHERE p.id = ?""",
        (produto_id,),
    ).fetchone()
    if not prod or not prod["ativo"]:
        raise HTTPException(status_code=404, detail=f"Produto #{produto_id} indisponível ou inativo")

    destino = prod["destino_preparo"]
    status_preparo = "ENTREGUE" if destino == "NENHUM" else "PENDENTE"
    ts = now_iso()

    cur = conn.execute(
        """INSERT INTO itens_pedido
           (pedido_id, produto_id, comanda_id, compartilhado, quantidade, preco_unitario,
            destino_preparo, status_preparo, observacao, criado_em, pronto_em)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            pedido_id,
            produto_id,
            comanda_id,
            1 if compartilhado else 0,
            quantidade,
            prod["preco"],
            destino,
            status_preparo,
            (observacao or "").strip(),
            ts,
            ts if status_preparo == "ENTREGUE" else None,
        ),
    )
    item_id = int(cur.lastrowid)

    alertas: list[dict[str, Any]] = []

    # Baixa de ficha técnica
    ficha = conn.execute(
        "SELECT insumo_id, quantidade FROM ficha_tecnica WHERE produto_id = ?",
        (produto_id,),
    ).fetchall()
    for row in ficha:
        consumo = float(row["quantidade"]) * float(quantidade)
        ins = conn.execute(
            "SELECT id, nome, unidade, quantidade_atual, estoque_minimo FROM insumos WHERE id = ?",
            (row["insumo_id"],),
        ).fetchone()
        if not ins:
            continue
        novo_saldo = round(float(ins["quantidade_atual"]) - consumo, 4)
        conn.execute(
            "UPDATE insumos SET quantidade_atual = ?, atualizado_em = ? WHERE id = ?",
            (novo_saldo, ts, ins["id"]),
        )
        conn.execute(
            """INSERT INTO movimentacoes_estoque (insumo_id, tipo, quantidade, motivo, usuario_id, criado_em)
               VALUES (?, 'VENDA', ?, ?, ?, ?)""",
            (ins["id"], -consumo, f"Venda pedido #{pedido_id} ({prod['nome']})", usuario_id, ts),
        )
        if novo_saldo <= float(ins["estoque_minimo"]):
            alertas.append(
                {
                    "insumo_id": ins["id"],
                    "nome": ins["nome"],
                    "unidade": ins["unidade"],
                    "quantidade_atual": novo_saldo,
                    "estoque_minimo": float(ins["estoque_minimo"]),
                }
            )

    # Adicionais pagos
    if adicionais_ids:
        for add_id in adicionais_ids:
            add = conn.execute(
                "SELECT id, nome, preco, insumo_id, insumo_qtd FROM adicionais WHERE id = ? AND ativo = 1",
                (add_id,),
            ).fetchone()
            if not add:
                raise HTTPException(status_code=404, detail=f"Adicional #{add_id} não encontrado")
            conn.execute(
                """INSERT INTO itens_pedido_adicionais (item_pedido_id, adicional_id, nome, preco)
                   VALUES (?, ?, ?, ?)""",
                (item_id, add["id"], add["nome"], add["preco"]),
            )
            if add["insumo_id"] and float(add["insumo_qtd"]) > 0:
                consumo_add = float(add["insumo_qtd"]) * float(quantidade)
                ins = conn.execute(
                    "SELECT id, nome, unidade, quantidade_atual, estoque_minimo FROM insumos WHERE id = ?",
                    (add["insumo_id"],),
                ).fetchone()
                if ins:
                    novo_saldo = round(float(ins["quantidade_atual"]) - consumo_add, 4)
                    conn.execute(
                        "UPDATE insumos SET quantidade_atual = ?, atualizado_em = ? WHERE id = ?",
                        (novo_saldo, ts, ins["id"]),
                    )
                    conn.execute(
                        """INSERT INTO movimentacoes_estoque (insumo_id, tipo, quantidade, motivo, usuario_id, criado_em)
                           VALUES (?, 'VENDA', ?, ?, ?, ?)""",
                        (ins["id"], -consumo_add, f"Adicional {add['nome']} pedido #{pedido_id}", usuario_id, ts),
                    )
                    if novo_saldo <= float(ins["estoque_minimo"]):
                        alertas.append(
                            {
                                "insumo_id": ins["id"],
                                "nome": ins["nome"],
                                "unidade": ins["unidade"],
                                "quantidade_atual": novo_saldo,
                                "estoque_minimo": float(ins["estoque_minimo"]),
                            }
                        )

    return item_id, alertas


def calcular_conta_mesa(
    conn: sqlite3.Connection,
    mesa_id: int,
    taxa_pct: float = 10.0,
) -> dict[str, Any]:
    """Calcula subtotal, itens compartilhados, divisão exata por pessoa (centavos) e taxa de serviço."""
    mesa = conn.execute("SELECT id, numero, nome, status FROM mesas WHERE id = ?", (mesa_id,)).fetchone()
    if not mesa:
        raise HTTPException(status_code=404, detail="Mesa não encontrada")

    comandas = [
        dict(r)
        for r in conn.execute(
            """SELECT c.id, c.nome_pessoa, c.codigo_barras, c.cliente_id, c.status, c.aberta_em,
                      cl.nome AS cliente_nome, cl.cpf_cnpj AS cliente_cpf_cnpj,
                      cl.limite_fiado, cl.saldo_fiado
               FROM comandas_pessoas c
               LEFT JOIN clientes cl ON cl.id = c.cliente_id
               WHERE c.mesa_id = ? AND c.status = 'ABERTA'
               ORDER BY c.id""",
            (mesa_id,),
        ).fetchall()
    ]

    itens_rows = conn.execute(
        """SELECT i.id, i.pedido_id, i.produto_id, i.comanda_id, i.compartilhado,
                  i.quantidade, i.preco_unitario, i.status_preparo, i.observacao,
                  p.nome AS produto_nome
           FROM itens_pedido i
           JOIN pedidos pe ON pe.id = i.pedido_id
           JOIN produtos p ON p.id = i.produto_id
           WHERE pe.mesa_id = ?
             AND pe.status NOT IN ('PAGO', 'CANCELADO')
             AND i.status_preparo != 'CANCELADO'
           ORDER BY i.id""",
        (mesa_id,),
    ).fetchall()

    comanda_ids = [c["id"] for c in comandas]
    por_pessoa: dict[int, dict[str, Any]] = {
        c["id"]: {
            **c,
            "itens": [],
            "subtotal_individual": Decimal("0.00"),
            "quota_compartilhados": Decimal("0.00"),
        }
        for c in comandas
    }

    itens_compartilhados: list[dict[str, Any]] = []
    subtotal_geral = Decimal("0.00")
    total_compartilhado = Decimal("0.00")
    nao_atribuido = Decimal("0.00")

    for r in itens_rows:
        adds = conn.execute(
            "SELECT id, adicional_id, nome, preco FROM itens_pedido_adicionais WHERE item_pedido_id = ?",
            (r["id"],),
        ).fetchall()
        adds_list = [dict(a) for a in adds]
        adds_unit = sum((to_dec(a["preco"]) for a in adds_list), Decimal("0.00"))
        unit_total = to_dec(r["preco_unitario"]) + adds_unit
        qty = Decimal(str(r["quantidade"]))
        linha_total = (unit_total * qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        subtotal_geral += linha_total
        item_dict = {
            "id": r["id"],
            "pedido_id": r["pedido_id"],
            "produto_id": r["produto_id"],
            "produto_nome": r["produto_nome"],
            "quantidade": float(r["quantidade"]),
            "preco_unitario": to_float(unit_total),
            "total": to_float(linha_total),
            "compartilhado": bool(r["compartilhado"]),
            "status_preparo": r["status_preparo"],
            "observacao": r["observacao"],
            "adicionais": adds_list,
        }

        if r["compartilhado"] or r["comanda_id"] not in por_pessoa:
            if r["compartilhado"] and comanda_ids:
                total_compartilhado += linha_total
                itens_compartilhados.append(item_dict)
            elif r["comanda_id"] in por_pessoa:
                por_pessoa[r["comanda_id"]]["itens"].append(item_dict)
                por_pessoa[r["comanda_id"]]["subtotal_individual"] += linha_total
            else:
                nao_atribuido += linha_total
                itens_compartilhados.append(item_dict)
        else:
            por_pessoa[r["comanda_id"]]["itens"].append(item_dict)
            por_pessoa[r["comanda_id"]]["subtotal_individual"] += linha_total

    # Rateio exato de itens compartilhados + não atribuídos
    rateio_total = total_compartilhado + nao_atribuido
    if comanda_ids and rateio_total > 0:
        n = len(comanda_ids)
        quota_base = (rateio_total / Decimal(n)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        acumulado = Decimal("0.00")
        for idx, cid in enumerate(comanda_ids):
            if idx == n - 1:
                por_pessoa[cid]["quota_compartilhados"] = rateio_total - acumulado
            else:
                por_pessoa[cid]["quota_compartilhados"] = quota_base
                acumulado += quota_base

    taxa_dec = Decimal(str(max(0.0, min(taxa_pct, 30.0)))) / Decimal("100")
    taxa_valor = (subtotal_geral * taxa_dec).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total_geral = subtotal_geral + taxa_valor

    pessoas_out: list[dict[str, Any]] = []
    taxa_alocada = Decimal("0.00")
    for idx, cid in enumerate(comanda_ids):
        p = por_pessoa[cid]
        sub_p = p["subtotal_individual"] + p["quota_compartilhados"]
        if idx == len(comanda_ids) - 1:
            taxa_p = taxa_valor - taxa_alocada
        else:
            taxa_p = (sub_p * taxa_dec).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            taxa_alocada += taxa_p
        pessoas_out.append(
            {
                "comanda_id": cid,
                "nome_pessoa": p["nome_pessoa"],
                "codigo_barras": p["codigo_barras"],
                "cliente_id": p["cliente_id"],
                "cliente_nome": p["cliente_nome"],
                "cliente_cpf_cnpj": p["cliente_cpf_cnpj"],
                "limite_fiado": p["limite_fiado"],
                "saldo_fiado": p["saldo_fiado"],
                "subtotal_individual": to_float(p["subtotal_individual"]),
                "quota_compartilhados": to_float(p["quota_compartilhados"]),
                "subtotal": to_float(sub_p),
                "taxa_servico": to_float(taxa_p),
                "total": to_float(sub_p + taxa_p),
                "itens": p["itens"],
            }
        )

    return {
        "mesa": dict(mesa),
        "taxa_pct": float(taxa_pct),
        "subtotal": to_float(subtotal_geral),
        "total_compartilhado": to_float(rateio_total),
        "taxa_servico": to_float(taxa_valor),
        "total": to_float(total_geral),
        "itens_compartilhados": itens_compartilhados,
        "pessoas": pessoas_out,
    }


def atualizar_status_mesa(conn: sqlite3.Connection, mesa_id: int) -> None:
    abertas = conn.execute(
        "SELECT COUNT(*) FROM comandas_pessoas WHERE mesa_id = ? AND status = 'ABERTA'",
        (mesa_id,),
    ).fetchone()[0]
    pedidos_abertos = conn.execute(
        "SELECT COUNT(*) FROM pedidos WHERE mesa_id = ? AND status NOT IN ('PAGO', 'CANCELADO')",
        (mesa_id,),
    ).fetchone()[0]
    novo_status = "OCUPADA" if (abertas > 0 or pedidos_abertos > 0) else "LIVRE"
    conn.execute("UPDATE mesas SET status = ? WHERE id = ?", (novo_status, mesa_id))
