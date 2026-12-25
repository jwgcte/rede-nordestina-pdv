"""Fila fiscal NFC-e / SAT / MFe com geração de XML stub pronta para integração A1/ACBr."""

from __future__ import annotations

import secrets
import sqlite3
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any

from app import config
from app.db import now_iso


def _gerar_chave_stub(serie: int, numero: int) -> str:
    data = datetime.now().strftime("%y%m")
    uf = "29"  # BA (Vitória da Conquista)
    cnpj = "00000000000000"
    mod = "65"
    ser = f"{serie:03d}"
    num = f"{numero:09d}"
    tp = "1"
    cnf = "".join(str(secrets.randbelow(10)) for _ in range(8))
    base = f"{uf}{data}{cnpj}{mod}{ser}{num}{tp}{cnf}"
    dv = str(sum(int(c) for c in base) % 10)
    return base + dv


def _escrever_xml_stub(doc_info: dict[str, Any], fcfg: dict[str, Any]) -> Path:
    root = ET.Element("nfeProc", {"versao": "4.00", "xmlns": "http://www.portalfiscal.inf.br/nfe"})
    inf = ET.SubElement(root, "infNFe", {"Id": f"NFe{doc_info['chave_acesso']}", "versao": "4.00"})

    ide = ET.SubElement(inf, "ide")
    ET.SubElement(ide, "mod").text = "65"
    ET.SubElement(ide, "serie").text = str(doc_info["serie"])
    ET.SubElement(ide, "nNF").text = str(doc_info["numero"])
    ET.SubElement(ide, "dhEmi").text = datetime.now().isoformat()
    ET.SubElement(ide, "tpAmb").text = "2" if fcfg.get("ambiente") == "HOMOLOGACAO" else "1"

    emit = ET.SubElement(inf, "emit")
    ET.SubElement(emit, "CNPJ").text = fcfg.get("cnpj") or "00000000000000"
    ET.SubElement(emit, "xNome").text = fcfg.get("razao_social") or "Rede Nordestina"
    ET.SubElement(emit, "xFant").text = fcfg.get("nome_fantasia") or "Rede Nordestina"

    if doc_info.get("cpf_cnpj_cliente"):
        dest = ET.SubElement(inf, "dest")
        doc = "".join(c for c in str(doc_info["cpf_cnpj_cliente"]) if c.isdigit())
        tag = "CNPJ" if len(doc) == 14 else "CPF"
        ET.SubElement(dest, tag).text = doc

    total = ET.SubElement(inf, "total")
    icms = ET.SubElement(total, "ICMSTot")
    ET.SubElement(icms, "vNF").text = f"{float(doc_info['valor_total']):.2f}"

    prot = ET.SubElement(root, "protStub")
    ET.SubElement(prot, "status").text = doc_info["status"]
    ET.SubElement(prot, "aviso").text = "XML stub de homologacao/fila local. Configure certificado A1 + ACBrMonitorPLUS ou API fiscal para transmissao Sefaz."

    config.settings.fiscal_xml_dir.mkdir(parents=True, exist_ok=True)
    xml_path = config.settings.fiscal_xml_dir / f"nfce_{doc_info['serie']}_{doc_info['numero']:06d}.xml"
    tree = ET.ElementTree(root)
    tree.write(xml_path, encoding="utf-8", xml_declaration=True)
    return xml_path


def enfileirar_documento_fiscal(
    conn: sqlite3.Connection,
    *,
    pagamento_id: int,
    valor_total: float,
    cpf_cnpj_cliente: str | None = None,
) -> int | None:
    """Enfileira emissão NFC-e se auto_emitir estiver habilitado."""
    fcfg_row = conn.execute("SELECT * FROM fiscal_config WHERE id = 1").fetchone()
    if not fcfg_row or not fcfg_row["auto_emitir"]:
        return None
    fcfg = dict(fcfg_row)
    serie = int(fcfg["serie"])
    numero = int(fcfg["proximo_numero"])
    conn.execute(
        "UPDATE fiscal_config SET proximo_numero = proximo_numero + 1, atualizado_em = ? WHERE id = 1",
        (now_iso(),),
    )

    chave = _gerar_chave_stub(serie, numero)
    ts = now_iso()
    cur = conn.execute(
        """INSERT INTO documentos_fiscais
           (pagamento_id, modelo, serie, numero, cpf_cnpj_cliente, valor_total,
            status, chave_acesso, mensagem_retorno, criado_em, atualizado_em)
           VALUES (?, ?, ?, ?, ?, ?, 'PENDENTE_ENVIO', ?, ?, ?, ?)""",
        (
            pagamento_id,
            fcfg["modelo"],
            serie,
            numero,
            cpf_cnpj_cliente,
            valor_total,
            chave,
            "Enfileirado localmente (aguardando worker fiscal / certificado A1).",
            ts,
            ts,
        ),
    )
    doc_id = int(cur.lastrowid)
    xml_path = _escrever_xml_stub(
        {
            "serie": serie,
            "numero": numero,
            "chave_acesso": chave,
            "cpf_cnpj_cliente": cpf_cnpj_cliente,
            "valor_total": valor_total,
            "status": "PENDENTE_ENVIO",
        },
        fcfg,
    )
    conn.execute("UPDATE documentos_fiscais SET xml_path = ? WHERE id = ?", (str(xml_path), doc_id))
    return doc_id


def processar_fila_stub(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Processa documentos pendentes em modo stub (útil para testes e simulação antes do certificado A1)."""
    fcfg_row = conn.execute("SELECT * FROM fiscal_config WHERE id = 1").fetchone()
    fcfg = dict(fcfg_row) if fcfg_row else {}
    pendentes = conn.execute(
        "SELECT * FROM documentos_fiscais WHERE status IN ('PENDENTE_ENVIO', 'CONTINGENCIA') ORDER BY id"
    ).fetchall()
    processados: list[dict[str, Any]] = []
    ts = now_iso()
    for row in pendentes:
        doc = dict(row)
        novo_status = "AUTORIZADA_SIMULADA" if fcfg.get("modo_emissao", "STUB") == "STUB" else "CONTINGENCIA"
        msg = (
            "Emitida em modo STUB local (sem transmissão Sefaz)."
            if novo_status == "AUTORIZADA_SIMULADA"
            else "Aguardando integração externa (ACBrMonitorPLUS / API fiscal)."
        )
        conn.execute(
            """UPDATE documentos_fiscais
               SET status = ?, mensagem_retorno = ?, tentativas = tentativas + 1, atualizado_em = ?
               WHERE id = ?""",
            (novo_status, msg, ts, doc["id"]),
        )
        doc["status"] = novo_status
        doc["mensagem_retorno"] = msg
        processados.append(doc)
    return processados
