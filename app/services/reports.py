"""Relatórios gerenciais, tíquete médio, CSV, Excel (.xlsx) e pacote contábil (.zip)."""

from __future__ import annotations

import csv
import io
import sqlite3
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from app.db import now_iso


def resolve_periodo(periodo: str, data_inicio: str | None = None, data_fim: str | None = None) -> tuple[str, str]:
    now = datetime.now()
    if periodo == "custom" and data_inicio and data_fim:
        return f"{data_inicio[:10]} 00:00:00", f"{data_fim[:10]} 23:59:59"
    if periodo == "semanal":
        ini = (now - timedelta(days=6)).strftime("%Y-%m-%d 00:00:00")
    elif periodo == "mensal":
        ini = now.strftime("%Y-%m-01 00:00:00")
    elif periodo == "anual":
        ini = now.strftime("%Y-01-01 00:00:00")
    else:  # diario
        ini = now.strftime("%Y-%m-%d 00:00:00")
    fim = now.strftime("%Y-%m-%d 23:59:59")
    return ini, fim


def gerar_relatorio_vendas(
    conn: sqlite3.Connection,
    periodo: str = "diario",
    data_inicio: str | None = None,
    data_fim: str | None = None,
) -> dict[str, Any]:
    ini, fim = resolve_periodo(periodo, data_inicio, data_fim)

    pags = conn.execute(
        """SELECT id, caixa_id, mesa_id, forma_pagamento, valor_subtotal, valor_taxa,
                  valor_desconto, valor_total, criado_em
           FROM pagamentos
           WHERE criado_em BETWEEN ? AND ?
           ORDER BY criado_em DESC""",
        (ini, fim),
    ).fetchall()

    por_forma: dict[str, float] = {
        "DINHEIRO": 0.0,
        "PIX": 0.0,
        "CREDITO": 0.0,
        "DEBITO": 0.0,
        "FIADO": 0.0,
    }
    faturamento_total = 0.0
    total_taxas = 0.0
    total_descontos = 0.0
    for p in pags:
        f = p["forma_pagamento"]
        por_forma[f] = round(por_forma.get(f, 0.0) + float(p["valor_total"]), 2)
        faturamento_total += float(p["valor_total"])
        total_taxas += float(p["valor_taxa"])
        total_descontos += float(p["valor_desconto"])

    qtd_pags = len(pags)
    ticket_medio_ocorr = round(faturamento_total / qtd_pags, 2) if qtd_pags else 0.0

    # Vendas por produto (pedidos pagos/entregues/abertos não cancelados no período)
    prod_rows = conn.execute(
        """SELECT p.id AS produto_id,
                  p.nome AS produto_nome,
                  c.nome AS categoria,
                  SUM(i.quantidade) AS quantidade,
                  COUNT(DISTINCT i.pedido_id) AS ocorrencias,
                  SUM(i.quantidade * i.preco_unitario) AS receita_total
           FROM itens_pedido i
           JOIN pedidos pe ON pe.id = i.pedido_id
           JOIN produtos p ON p.id = i.produto_id
           JOIN categorias c ON c.id = p.categoria_id
           WHERE pe.criado_em BETWEEN ? AND ?
             AND pe.status != 'CANCELADO'
             AND i.status_preparo != 'CANCELADO'
           GROUP BY p.id, p.nome, c.nome
           ORDER BY receita_total DESC""",
        (ini, fim),
    ).fetchall()

    produtos: list[dict[str, Any]] = []
    total_unidades = 0.0
    for r in prod_rows:
        qtd = float(r["quantidade"] or 0)
        ocorr = int(r["ocorrencias"] or 0)
        rec = round(float(r["receita_total"] or 0), 2)
        total_unidades += qtd
        produtos.append(
            {
                "produto_id": r["produto_id"],
                "produto_nome": r["produto_nome"],
                "categoria": r["categoria"],
                "quantidade": round(qtd, 2),
                "ocorrencias": ocorr,
                "receita_total": rec,
                "ticket_medio_unitario": round(rec / qtd, 2) if qtd else 0.0,
                "ticket_medio_ocorrencia": round(rec / ocorr, 2) if ocorr else 0.0,
            }
        )

    fiscais = [
        dict(r)
        for r in conn.execute(
            """SELECT id, pagamento_id, modelo, serie, numero, cpf_cnpj_cliente,
                      valor_total, status, chave_acesso, xml_path, criado_em
               FROM documentos_fiscais
               WHERE criado_em BETWEEN ? AND ?
               ORDER BY id DESC""",
            (ini, fim),
        ).fetchall()
    ]

    return {
        "periodo": periodo,
        "inicio": ini,
        "fim": fim,
        "gerado_em": now_iso(),
        "resumo": {
            "faturamento_total": round(faturamento_total, 2),
            "faturamento_caixa_fisico": round(faturamento_total - por_forma["FIADO"], 2),
            "total_fiado": round(por_forma["FIADO"], 2),
            "total_taxas": round(total_taxas, 2),
            "total_descontos": round(total_descontos, 2),
            "qtd_pagamentos": qtd_pags,
            "total_unidades": round(total_unidades, 2),
            "ticket_medio_ocorrencia": ticket_medio_ocorr,
            "ticket_medio_unitario": round(faturamento_total / total_unidades, 2) if total_unidades else 0.0,
        },
        "por_forma_pagamento": por_forma,
        "produtos": produtos,
        "pagamentos": [dict(p) for p in pags],
        "documentos_fiscais": fiscais,
    }


def gerar_csv_bytes(relatorio: dict[str, Any]) -> bytes:
    """Gera CSV com UTF-8 BOM (abre perfeitamente no Excel do Windows)."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(["Produto", "Categoria", "Quantidade", "Ocorrencias", "Receita Total", "Ticket Medio Unitario", "Ticket Medio Ocorrencia"])
    for p in relatorio["produtos"]:
        writer.writerow([
            p["produto_nome"],
            p["categoria"],
            f"{p['quantidade']:.2f}".replace(".", ","),
            p["ocorrencias"],
            f"{p['receita_total']:.2f}".replace(".", ","),
            f"{p['ticket_medio_unitario']:.2f}".replace(".", ","),
            f"{p['ticket_medio_ocorrencia']:.2f}".replace(".", ","),
        ])
    return buf.getvalue().encode("utf-8-sig")


def gerar_excel_bytes(relatorio: dict[str, Any]) -> bytes:
    """Gera planilha Excel contábil (.xlsx) estilizada com a paleta Rede Nordestina."""
    wb = Workbook()
    header_fill = PatternFill(start_color="A64B41", end_color="A64B41", fill_type="solid")
    sub_fill = PatternFill(start_color="1E1918", end_color="1E1918", fill_type="solid")
    white_bold = Font(color="FFFFFF", bold=True, size=11)
    sand_bold = Font(color="E0C39E", bold=True, size=12)

    def _style_header(ws, row_idx: int, cols: int) -> None:
        for c in range(1, cols + 1):
            cell = ws.cell(row=row_idx, column=c)
            cell.fill = header_fill
            cell.font = white_bold
            cell.alignment = Alignment(horizontal="center", vertical="center")

    # Aba 1: Resumo Contábil
    ws1 = wb.active
    ws1.title = "Resumo Contabil"
    ws1.merge_cells("A1:B1")
    ws1["A1"] = "REDE NORDESTINA — RELATÓRIO CONTÁBIL PDV"
    ws1["A1"].fill = sub_fill
    ws1["A1"].font = sand_bold
    ws1["A1"].alignment = Alignment(horizontal="center")

    res = relatorio["resumo"]
    linhas_resumo = [
        ("Período", f"{relatorio['inicio']} até {relatorio['fim']}"),
        ("Gerado em", relatorio["gerado_em"]),
        ("Faturamento Total (R$)", res["faturamento_total"]),
        ("Recebido no Caixa (sem Fiado) (R$)", res["faturamento_caixa_fisico"]),
        ("Total em Fiado (R$)", res["total_fiado"]),
        ("Total Taxa de Serviço (R$)", res["total_taxas"]),
        ("Total Descontos (R$)", res["total_descontos"]),
        ("Quantidade de Pagamentos", res["qtd_pagamentos"]),
        ("Total de Unidades Vendidas", res["total_unidades"]),
        ("Ticket Médio por Pagamento (R$)", res["ticket_medio_ocorrencia"]),
        ("Ticket Médio Unitário (R$)", res["ticket_medio_unitario"]),
    ]
    ws1.append(["Indicador", "Valor"])
    _style_header(ws1, 2, 2)
    for k, v in linhas_resumo:
        ws1.append([k, v])
    ws1.column_dimensions["A"].width = 38
    ws1.column_dimensions["B"].width = 28

    # Aba 2: Vendas & Ticket Médio
    ws2 = wb.create_sheet("Vendas & Ticket Medio")
    ws2.append(["Produto", "Categoria", "Qtd", "Ocorrências", "Receita Total (R$)", "Ticket Unit. (R$)", "Ticket Ocorr. (R$)"])
    _style_header(ws2, 1, 7)
    for p in relatorio["produtos"]:
        ws2.append([
            p["produto_nome"],
            p["categoria"],
            p["quantidade"],
            p["ocorrencias"],
            p["receita_total"],
            p["ticket_medio_unitario"],
            p["ticket_medio_ocorrencia"],
        ])
    for col, w in zip("ABCDEFG", [34, 22, 10, 14, 20, 18, 18]):
        ws2.column_dimensions[col].width = w

    # Aba 3: Conciliação Pagamentos
    ws3 = wb.create_sheet("Conciliacao Pagamentos")
    ws3.append(["Forma de Pagamento", "Total (R$)"])
    _style_header(ws3, 1, 2)
    for forma, total in relatorio["por_forma_pagamento"].items():
        ws3.append([forma, total])
    ws3.append([])
    ws3.append(["ID", "Caixa", "Mesa", "Forma", "Subtotal", "Taxa", "Desconto", "Total", "Data/Hora"])
    _style_header(ws3, ws3.max_row, 9)
    for pg in relatorio["pagamentos"]:
        ws3.append([
            pg["id"],
            pg["caixa_id"],
            pg["mesa_id"],
            pg["forma_pagamento"],
            pg["valor_subtotal"],
            pg["valor_taxa"],
            pg["valor_desconto"],
            pg["valor_total"],
            pg["criado_em"],
        ])
    for col, w in zip("ABCDEFGHI", [22, 14, 10, 14, 12, 10, 12, 12, 22]):
        ws3.column_dimensions[col].width = w

    # Aba 4: Documentos Fiscais
    ws4 = wb.create_sheet("Documentos Fiscais")
    ws4.append(["ID", "Modelo", "Série", "Número", "CPF/CNPJ", "Valor (R$)", "Status", "Chave de Acesso", "Data/Hora"])
    _style_header(ws4, 1, 9)
    for doc in relatorio["documentos_fiscais"]:
        ws4.append([
            doc["id"],
            doc["modelo"],
            doc["serie"],
            doc["numero"],
            doc["cpf_cnpj_cliente"] or "",
            doc["valor_total"],
            doc["status"],
            doc["chave_acesso"] or "",
            doc["criado_em"],
        ])
    for col, w in zip("ABCDEFGHI", [8, 12, 8, 10, 18, 14, 22, 46, 22]):
        ws4.column_dimensions[col].width = w

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def gerar_pacote_contabil_zip(relatorio: dict[str, Any]) -> bytes:
    """Empacota Excel contábil + CSV + XMLs fiscais do período + MANIFEST.txt."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Rede_Nordestina_Relatorio_Contabil_PDV.xlsx", gerar_excel_bytes(relatorio))
        zf.writestr("vendas_por_produto.csv", gerar_csv_bytes(relatorio))
        xml_incluido = 0
        for doc in relatorio["documentos_fiscais"]:
            xp = doc.get("xml_path")
            if xp and Path(xp).exists():
                zf.write(xp, arcname=f"xml/{Path(xp).name}")
                xml_incluido += 1
        manifest = (
            "REDE NORDESTINA - PACOTE CONTABIL PDV\n"
            f"Gerado em: {relatorio['gerado_em']}\n"
            f"Periodo: {relatorio['inicio']} ate {relatorio['fim']}\n"
            f"Faturamento total: R$ {relatorio['resumo']['faturamento_total']:.2f}\n"
            f"Pagamentos: {relatorio['resumo']['qtd_pagamentos']}\n"
            f"XMLs fiscais incluidos: {xml_incluido}\n"
        )
        zf.writestr("MANIFEST.txt", manifest)
    return buf.getvalue()
