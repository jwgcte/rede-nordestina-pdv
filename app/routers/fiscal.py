"""Router de configuração e fila fiscal NFC-e / SAT / MFe (stub pronto para certificado A1)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from pathlib import Path

from app.auth import require_permission
from app.db import get_conn, now_iso, registrar_auditoria
from app.services.fiscal import processar_fila_stub

router = APIRouter(prefix="/api/fiscal", tags=["fiscal"])


class FiscalConfigIn(BaseModel):
    razao_social: str = Field(..., min_length=2, max_length=120)
    nome_fantasia: str = Field(..., min_length=2, max_length=80)
    cnpj: str = Field(default="", max_length=20)
    ie: str = Field(default="", max_length=30)
    ambiente: str = Field(default="HOMOLOGACAO", pattern="^(HOMOLOGACAO|PRODUCAO)$")
    serie: int = Field(default=1, ge=1)
    modo_emissao: str = Field(default="STUB", pattern="^(STUB|ACBR_MONITOR|API_EXTERNA)$")
    endpoint_url: str = Field(default="", max_length=200)
    certificado_path: str = Field(default="", max_length=250)
    csc_id: str = Field(default="", max_length=40)
    auto_emitir: bool = True


@router.get("/config")
def obter_fiscal_config(_: dict = Depends(require_permission("fiscal.gerenciar", "config.gerenciar"))):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM fiscal_config WHERE id = 1").fetchone()
        return dict(row) if row else {}


@router.put("/config")
def salvar_fiscal_config(
    body: FiscalConfigIn,
    user: dict = Depends(require_permission("fiscal.gerenciar")),
):
    with get_conn() as conn:
        conn.execute(
            """UPDATE fiscal_config
               SET razao_social = ?, nome_fantasia = ?, cnpj = ?, ie = ?,
                   ambiente = ?, serie = ?, modo_emissao = ?, endpoint_url = ?,
                   certificado_path = ?, csc_id = ?, auto_emitir = ?, atualizado_em = ?
               WHERE id = 1""",
            (
                body.razao_social.strip(),
                body.nome_fantasia.strip(),
                body.cnpj.strip(),
                body.ie.strip(),
                body.ambiente,
                body.serie,
                body.modo_emissao,
                body.endpoint_url.strip(),
                body.certificado_path.strip(),
                body.csc_id.strip(),
                int(body.auto_emitir),
                now_iso(),
            ),
        )
        registrar_auditoria(conn, user, "ATUALIZAR_FISCAL_CONFIG", "fiscal_config", 1, body.modo_emissao)
    return {"ok": True}


@router.get("/fila")
def listar_fila(limit: int = 100, _: dict = Depends(require_permission("fiscal.gerenciar", "relatorios.ver"))):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM documentos_fiscais ORDER BY id DESC LIMIT ?",
            (max(1, min(limit, 500)),),
        ).fetchall()
        return [dict(r) for r in rows]


@router.post("/processar-stub")
def processar_stub(user: dict = Depends(require_permission("fiscal.gerenciar"))):
    with get_conn() as conn:
        res = processar_fila_stub(conn)
        registrar_auditoria(conn, user, "FISCAL_PROCESSAR_STUB", "documentos_fiscais", "-", f"qtd={len(res)}")
    return {"ok": True, "processados": len(res), "documentos": res}


@router.get("/xml/{doc_id}")
def baixar_xml(doc_id: int, _: dict = Depends(require_permission("fiscal.gerenciar", "relatorios.ver"))):
    with get_conn() as conn:
        row = conn.execute("SELECT xml_path, serie, numero FROM documentos_fiscais WHERE id = ?", (doc_id,)).fetchone()
    if not row or not row["xml_path"] or not Path(row["xml_path"]).exists():
        raise HTTPException(status_code=404, detail="Arquivo XML não encontrado")
    return FileResponse(
        row["xml_path"],
        media_type="application/xml",
        filename=f"nfce_{row['serie']}_{row['numero']:06d}.xml",
    )
