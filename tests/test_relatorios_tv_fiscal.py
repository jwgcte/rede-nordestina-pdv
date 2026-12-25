from __future__ import annotations

import io
import zipfile

from openpyxl import load_workbook

from backup_db import realizar_backup
from tests.conftest import auth_headers


def test_relatorios_excel_csv_zip_fiscal_e_backup(client, tmp_path):
    caixa = auth_headers(client, "caixa1", "123")
    client.post("/api/caixa/abrir", json={"saldo_inicial": 0}, headers=caixa)

    m1 = client.get("/api/mesas", headers=caixa).json()[0]["id"]
    prod = client.get("/api/estoque/produtos", headers=caixa).json()[0]
    client.post("/api/pedidos", json={"mesa_id": m1, "itens": [{"produto_id": prod["id"], "quantidade": 2}]}, headers=caixa)
    pay = client.post(
        "/api/caixa/pagar",
        json={"mesa_id": m1, "forma_pagamento": "PIX", "taxa_pct": 10, "emitir_fiscal": True},
        headers=caixa,
    ).json()
    assert pay["documento_fiscal_id"] is not None

    # CSV UTF-8 BOM
    csv_r = client.get("/api/relatorios/vendas.csv?periodo=diario", headers=caixa)
    assert csv_r.status_code == 200
    assert csv_r.content.startswith(b"\xef\xbb\xbf")

    # Excel .xlsx válido com 4 abas
    xlsx_r = client.get("/api/relatorios/contabil.xlsx?periodo=diario", headers=caixa)
    assert xlsx_r.status_code == 200
    wb = load_workbook(io.BytesIO(xlsx_r.content))
    assert wb.sheetnames == ["Resumo Contabil", "Vendas & Ticket Medio", "Conciliacao Pagamentos", "Documentos Fiscais"]

    # ZIP contábil com xlsx + xml + MANIFEST.txt
    zip_r = client.get("/api/relatorios/pacote-contabilidade.zip?periodo=diario", headers=caixa)
    assert zip_r.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_r.content)) as zf:
        names = zf.namelist()
        assert "Rede_Nordestina_Relatorio_Contabil_PDV.xlsx" in names
        assert "MANIFEST.txt" in names
        assert any(n.startswith("xml/") and n.endswith(".xml") for n in names)

    # Fila fiscal stub
    proc = client.post("/api/fiscal/processar-stub", headers=caixa)
    assert proc.status_code == 200 and proc.json()["processados"] == 1
    assert proc.json()["documentos"][0]["status"] == "AUTORIZADA_SIMULADA"

    # Backup online SQLite
    bkp = realizar_backup(destino_dir=tmp_path / "bkp")
    assert bkp.exists() and bkp.stat().st_size > 10_000


def test_tv_upload_deduplicacao_formato_invalido_e_alerta(client):
    admin = auth_headers(client, "admin", "admin123")

    # Rejeita .mov com mensagem clara
    bad = client.post(
        "/api/tv/midias",
        files={"arquivo": ("video.mov", b"fake-mov-data", "video/quicktime")},
        headers=admin,
    )
    assert bad.status_code == 400
    assert "MP4/WEBM" in bad.json()["detail"]

    # Aceita PNG e deduplica por SHA256
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    up1 = client.post("/api/tv/midias", files={"arquivo": ("promo.png", png, "image/png")}, data={"titulo": "Promo"}, headers=admin)
    assert up1.status_code == 201 and up1.json()["duplicada"] is False

    up2 = client.post("/api/tv/midias", files={"arquivo": ("promo2.png", png, "image/png")}, data={"titulo": "Promo 2"}, headers=admin)
    assert up2.status_code == 201 and up2.json()["duplicada"] is True
    assert up2.json()["id"] == up1.json()["id"]

    # Ping de tela + manifesto + alerta
    assert client.post("/api/tv/ping", json={"slug": "salao", "resolucao": "1920x1080"}).status_code == 200
    assert client.post("/api/tv/alerta", json={"mensagem": "Promoção relâmpago!", "nivel": "URGENTE"}, headers=admin).status_code == 200
    mani = client.get("/api/tv/manifesto?tela=salao").json()
    assert mani["config"]["alerta_ativo"] == "Promoção relâmpago!"
    assert len(mani["midias"]) == 1

    # Limpa alerta e remove mídia
    assert client.delete("/api/tv/alerta", headers=admin).status_code == 200
    assert client.delete(f"/api/tv/midias/{up1.json()['id']}", headers=admin).status_code == 200
