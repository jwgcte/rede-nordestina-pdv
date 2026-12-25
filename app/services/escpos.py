"""Gerador de impressão térmica ESC/POS (32/48 colunas + Code128) e pré-visualização."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.db import now_iso


def get_comanda_config(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM config_comanda WHERE id = 1").fetchone()
    return dict(row) if row else {
        "titulo": "REDE NORDESTINA",
        "subtitulo": "Cafeteria • Açaiteria",
        "endereco": "Vitória da Conquista - BA",
        "telefone": "(77) 99999-0000",
        "cnpj": "",
        "largura_colunas": 32,
        "exibir_codigo_barras": 1,
        "exibir_data_hora": 1,
        "exibir_qrcode_cardapio": 0,
        "mensagem_rodape": "Obrigado pela preferência! Volte sempre.",
    }


def _center(text: str, width: int) -> str:
    text = text[:width]
    return text.center(width)


def _line(width: int, ch: str = "-") -> str:
    return ch * width


def _lr(left: str, right: str, width: int) -> str:
    space = width - len(left) - len(right)
    if space < 1:
        left = left[: max(1, width - len(right) - 1)]
        space = 1
    return f"{left}{' ' * space}{right}"


def gerar_texto_comanda(
    cfg: dict[str, Any],
    *,
    mesa_nome: str,
    nome_pessoa: str,
    codigo_barras: str,
    itens: list[dict[str, Any]] | None = None,
    subtotal: float | None = None,
    taxa_servico: float | None = None,
    total: float | None = None,
    data_hora: str | None = None,
) -> str:
    w = 48 if int(cfg.get("largura_colunas", 32)) >= 48 else 32
    lines: list[str] = [
        _center(str(cfg.get("titulo", "REDE NORDESTINA")), w),
        _center(str(cfg.get("subtitulo", "Cafeteria • Açaiteria")), w),
    ]
    if cfg.get("endereco"):
        lines.append(_center(str(cfg["endereco"]), w))
    if cfg.get("telefone"):
        lines.append(_center(f"Tel: {cfg['telefone']}", w))
    if cfg.get("cnpj"):
        lines.append(_center(f"CNPJ: {cfg['cnpj']}", w))

    lines.append(_line(w, "="))
    lines.append(_lr("MESA:", mesa_nome, w))
    lines.append(_lr("CLIENTE:", nome_pessoa, w))
    lines.append(_lr("COMANDA:", codigo_barras, w))
    if cfg.get("exibir_data_hora", 1):
        lines.append(_lr("DATA:", data_hora or now_iso(), w))

    if itens is not None:
        lines.append(_line(w, "-"))
        for it in itens:
            qtd = f"{it['quantidade']:g}x"
            nome = str(it.get("produto_nome", "Item"))
            valor = f"R$ {float(it.get('total', 0)):.2f}"
            lines.append(_lr(f"{qtd} {nome}", valor, w))

    if total is not None:
        lines.append(_line(w, "-"))
        if subtotal is not None:
            lines.append(_lr("Subtotal:", f"R$ {subtotal:.2f}", w))
        if taxa_servico:
            lines.append(_lr("Taxa Servico:", f"R$ {taxa_servico:.2f}", w))
        lines.append(_lr("TOTAL:", f"R$ {total:.2f}", w))

    if cfg.get("exibir_codigo_barras", 1):
        lines.append(_line(w, "-"))
        lines.append(_center(f"[CODE128: {codigo_barras}]", w))

    lines.append(_line(w, "="))
    rodape = str(cfg.get("mensagem_rodape", ""))
    if rodape:
        # quebra simples por largura
        words = rodape.split()
        cur = ""
        for word in words:
            if len(cur) + len(word) + (1 if cur else 0) <= w:
                cur = f"{cur} {word}".strip()
            else:
                lines.append(_center(cur, w))
                cur = word
        if cur:
            lines.append(_center(cur, w))
    return "\n".join(lines)


def gerar_escpos_bytes(texto: str, codigo_barras: str | None = None) -> bytes:
    """Converte texto e código de barras Code128 em bytes ESC/POS prontos para impressora 58/80mm."""
    ESC = b"\x1b"
    GS = b"\x1d"
    buf = bytearray()
    buf += ESC + b"@"  # init
    buf += texto.encode("cp1252", errors="replace") + b"\n"
    if codigo_barras:
        code_bytes = codigo_barras.encode("ascii", errors="ignore")
        buf += ESC + b"a\x01"  # center
        buf += GS + b"h\x50"   # height 80
        buf += GS + b"w\x02"   # width 2
        buf += GS + b"H\x02"   # HRI below
        buf += GS + b"k\x49" + bytes([len(code_bytes) + 2]) + b"{B" + code_bytes
        buf += b"\n"
        buf += ESC + b"a\x00"  # left
    buf += b"\n\n\n"
    buf += GS + b"V\x42\x00"  # partial cut
    return bytes(buf)


def gerar_texto_fechamento(cfg: dict[str, Any], relatorio: dict[str, Any]) -> str:
    w = 48 if int(cfg.get("largura_colunas", 32)) >= 48 else 32
    resumo = relatorio["resumo"]
    lines = [
        _center(str(cfg.get("titulo", "REDE NORDESTINA")), w),
        _center("RESUMO DE FECHAMENTO", w),
        _line(w, "="),
        _lr("Periodo:", f"{relatorio['inicio'][:10]} a {relatorio['fim'][:10]}", w),
        _lr("Faturamento:", f"R$ {resumo['faturamento_total']:.2f}", w),
        _lr("Qtd Pagamentos:", str(resumo["qtd_pagamentos"]), w),
        _lr("Ticket Medio:", f"R$ {resumo['ticket_medio_ocorrencia']:.2f}", w),
        _line(w, "-"),
        _center("POR FORMA DE PAGAMENTO", w),
    ]
    for forma, val in relatorio["por_forma_pagamento"].items():
        lines.append(_lr(forma, f"R$ {val:.2f}", w))
    lines.append(_line(w, "-"))
    lines.append(_center("TOP PRODUTOS", w))
    for p in relatorio["produtos"][:12]:
        lines.append(_lr(f"{p['quantidade']:g}x {p['produto_nome']}", f"R$ {p['receita_total']:.2f}", w))
    lines.append(_line(w, "="))
    lines.append(_center(now_iso(), w))
    return "\n".join(lines)
