"""Router de Relatórios, Exportações (CSV, Excel, ZIP, ESC/POS), Config Comanda e Auditoria."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from app.auth import require_permission
from app.db import get_conn, now_iso, registrar_auditoria
from app.services.escpos import gerar_escpos_bytes, gerar_texto_fechamento, get_comanda_config
from app.services.reports import (
    gerar_csv_bytes,
    gerar_excel_bytes,
    gerar_pacote_contabil_zip,
    gerar_relatorio_vendas,
)

router = APIRouter(prefix="/api", tags=["relatorios"])


class ComandaConfigIn(BaseModel):
    titulo: str = Field(..., min_length=2, max_length=60)
    subtitulo: str = Field(default="", max_length=60)
    endereco: str = Field(default="", max_length=120)
    telefone: str = Field(default="", max_length=40)
    cnpj: str = Field(default="", max_length=30)
    largura_colunas: int = Field(default=32, ge=32, le=48)
    exibir_codigo_barras: bool = True
    exibir_data_hora: bool = True
    exibir_qrcode_cardapio: bool = False
    mensagem_rodape: str = Field(default="", max_length=160)


@router.get("/relatorios/vendas")
def relatorio_vendas(
    periodo: str = "diario",
    data_inicio: str | None = None,
    data_fim: str | None = None,
    _: dict = Depends(require_permission("relatorios.ver")),
):
    with get_conn() as conn:
        return gerar_relatorio_vendas(conn, periodo, data_inicio, data_fim)


@router.get("/relatorios/vendas.csv")
def export_csv(
    periodo: str = "diario",
    data_inicio: str | None = None,
    data_fim: str | None = None,
    _: dict = Depends(require_permission("relatorios.ver")),
):
    with get_conn() as conn:
        rel = gerar_relatorio_vendas(conn, periodo, data_inicio, data_fim)
    return Response(
        content=gerar_csv_bytes(rel),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="rede_nordestina_vendas_{periodo}.csv"'},
    )


@router.get("/relatorios/contabil.xlsx")
def export_excel(
    periodo: str = "diario",
    data_inicio: str | None = None,
    data_fim: str | None = None,
    _: dict = Depends(require_permission("relatorios.ver")),
):
    with get_conn() as conn:
        rel = gerar_relatorio_vendas(conn, periodo, data_inicio, data_fim)
    return Response(
        content=gerar_excel_bytes(rel),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="Rede_Nordestina_Relatorio_Contabil_{periodo}.xlsx"'},
    )


@router.get("/relatorios/pacote-contabilidade.zip")
def export_zip(
    periodo: str = "mensal",
    data_inicio: str | None = None,
    data_fim: str | None = None,
    _: dict = Depends(require_permission("relatorios.ver")),
):
    with get_conn() as conn:
        rel = gerar_relatorio_vendas(conn, periodo, data_inicio, data_fim)
    return Response(
        content=gerar_pacote_contabil_zip(rel),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="Rede_Nordestina_Pacote_Contabil_{periodo}.zip"'},
    )


@router.get("/relatorios/fechamento/escpos")
def export_fechamento_escpos(
    periodo: str = "diario",
    _: dict = Depends(require_permission("relatorios.ver", "pdv.caixa")),
):
    with get_conn() as conn:
        rel = gerar_relatorio_vendas(conn, periodo)
        cfg = get_comanda_config(conn)
    texto = gerar_texto_fechamento(cfg, rel)
    return Response(
        content=gerar_escpos_bytes(texto),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="fechamento_{periodo}.bin"'},
    )


@router.get("/relatorios/fechamento/preview")
def preview_fechamento_texto(
    periodo: str = "diario",
    _: dict = Depends(require_permission("relatorios.ver", "pdv.caixa")),
):
    with get_conn() as conn:
        rel = gerar_relatorio_vendas(conn, periodo)
        cfg = get_comanda_config(conn)
    return {"texto": gerar_texto_fechamento(cfg, rel)}


@router.get("/comanda-config")
def obter_comanda_config(_: dict = Depends(require_permission("config.gerenciar", "pdv.caixa", "pdv.garcom"))):
    with get_conn() as conn:
        return get_comanda_config(conn)


@router.put("/comanda-config")
def salvar_comanda_config(
    body: ComandaConfigIn,
    user: dict = Depends(require_permission("config.gerenciar", "pdv.caixa")),
):
    largura = 48 if body.largura_colunas >= 48 else 32
    with get_conn() as conn:
        conn.execute(
            """UPDATE config_comanda
               SET titulo = ?, subtitulo = ?, endereco = ?, telefone = ?, cnpj = ?,
                   largura_colunas = ?, exibir_codigo_barras = ?, exibir_data_hora = ?,
                   exibir_qrcode_cardapio = ?, mensagem_rodape = ?, atualizado_em = ?
               WHERE id = 1""",
            (
                body.titulo.strip(),
                body.subtitulo.strip(),
                body.endereco.strip(),
                body.telefone.strip(),
                body.cnpj.strip(),
                largura,
                int(body.exibir_codigo_barras),
                int(body.exibir_data_hora),
                int(body.exibir_qrcode_cardapio),
                body.mensagem_rodape.strip(),
                now_iso(),
            ),
        )
        registrar_auditoria(conn, user, "ATUALIZAR_COMANDA_CONFIG", "config_comanda", 1)
    return {"ok": True, "largura_colunas": largura}


@router.get("/auditoria")
def listar_auditoria(limit: int = 100, _: dict = Depends(require_permission("relatorios.ver"))):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM auditoria_acoes ORDER BY id DESC LIMIT ?",
            (max(1, min(limit, 500)),),
        ).fetchall()
        return [dict(r) for r in rows]
