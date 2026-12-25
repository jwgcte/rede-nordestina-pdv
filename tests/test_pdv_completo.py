from __future__ import annotations

from tests.conftest import auth_headers


def test_healthz_e_login_rbac(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    # Sem token -> 401
    assert client.get("/api/mesas").status_code == 401

    # Garçom não pode fechar caixa nem gerenciar usuários -> 403
    garcom = auth_headers(client, "garcom1", "123")
    assert client.post("/api/caixa/abrir", json={"saldo_inicial": 100}, headers=garcom).status_code == 403
    assert client.get("/api/auth/usuarios", headers=garcom).status_code == 403

    # Cozinha não pode ver clientes -> 403
    cozinha = auth_headers(client, "cozinha1", "123")
    assert client.get("/api/clientes", headers=cozinha).status_code == 403

    # Admin tem acesso total
    admin = auth_headers(client, "admin", "admin123")
    assert client.get("/api/auth/usuarios", headers=admin).status_code == 200


def test_fluxo_mesa_comanda_barcode_divisao_idempotencia_fechamento(client):
    admin = auth_headers(client, "admin", "admin123")
    garcom = auth_headers(client, "garcom1", "123")
    cozinha = auth_headers(client, "cozinha1", "123")
    caixa = auth_headers(client, "caixa1", "123")

    # 1. Abrir caixa
    r = client.post("/api/caixa/abrir", json={"saldo_inicial": 100.0}, headers=caixa)
    assert r.status_code == 201

    # 2. Buscar mesa 1 e abrir 2 comandas
    mesas = client.get("/api/mesas", headers=garcom).json()
    m1 = mesas[0]["id"]
    m2 = mesas[1]["id"]
    c1 = client.post("/api/comandas/abrir", json={"mesa_id": m1, "nome_pessoa": "João"}, headers=garcom).json()
    c2 = client.post("/api/comandas/abrir", json={"mesa_id": m1, "nome_pessoa": "Maria"}, headers=garcom).json()
    assert c1["codigo_barras"].startswith("CMD-")

    # 3. Produtos
    prods = client.get("/api/estoque/produtos", headers=garcom).json()
    acai = next(p for p in prods if "Açaí Tradicional" in p["nome"])
    batata = next(p for p in prods if "Batata Frita" in p["nome"])
    ins_before = {i["nome"]: i["quantidade_atual"] for i in client.get("/api/estoque/insumos", headers=admin).json()}

    # 4. Lançar pedido por codigo_comanda + item compartilhado
    r = client.post(
        "/api/pedidos",
        json={
            "codigo_comanda": c1["codigo_barras"],
            "itens": [
                {"produto_id": acai["id"], "quantidade": 1, "comanda_id": c1["id"]},
                {"produto_id": batata["id"], "quantidade": 1, "compartilhado": True},
            ],
        },
        headers=garcom,
    )
    assert r.status_code == 201, r.text

    # 5. Estoque baixou automaticamente via ficha técnica
    ins_after = {i["nome"]: i["quantidade_atual"] for i in client.get("/api/estoque/insumos", headers=admin).json()}
    assert ins_after["Polpa de Açaí"] < ins_before["Polpa de Açaí"]
    assert ins_after["Batata Congelada"] < ins_before["Batata Congelada"]

    # 6. Divisão exata de conta (10% taxa)
    conta = client.get(f"/api/mesas/{m1}/conta?taxa_pct=10", headers=caixa).json()
    soma_pessoas = round(sum(p["total"] for p in conta["pessoas"]), 2)
    assert soma_pessoas == round(conta["total"], 2)
    assert conta["total_compartilhado"] == round(batata["preco"], 2)

    # 7. Lookup por código de barras e transferência de comanda
    lk = client.get(f"/api/comandas/codigo/{c2['codigo_barras']}", headers=caixa)
    assert lk.status_code == 200
    assert lk.json()["comanda"]["nome_pessoa"] == "Maria"

    tr = client.post(f"/api/comandas/{c2['id']}/transferir", json={"nova_mesa_id": m2}, headers=garcom)
    assert tr.status_code == 200
    assert tr.json()["codigo_barras"] == c2["codigo_barras"]

    # 8. KDS marca item como PRONTO
    fila = client.get("/api/cozinha/fila", headers=cozinha).json()
    assert len(fila) >= 1
    up = client.patch(f"/api/cozinha/itens/{fila[0]['id']}", json={"status_preparo": "PRONTO"}, headers=cozinha)
    assert up.status_code == 200

    # 9. Preview & ESC/POS da comanda
    prev = client.get(f"/api/comandas/{c1['id']}/preview-impressao", headers=caixa)
    assert prev.status_code == 200 and c1["codigo_barras"] in prev.json()["texto"]
    esc = client.get(f"/api/comandas/{c1['id']}/escpos", headers=caixa)
    assert esc.status_code == 200 and len(esc.content) > 20

    # 10. Pagamento com Idempotency-Key (repetição não duplica cobrança)
    idem = "idem-test-0001"
    p1 = client.post(
        "/api/caixa/pagar",
        json={"mesa_id": m1, "forma_pagamento": "DINHEIRO", "taxa_pct": 10, "valor_recebido": 100.0},
        headers={**caixa, "Idempotency-Key": idem},
    )
    p2 = client.post(
        "/api/caixa/pagar",
        json={"mesa_id": m1, "forma_pagamento": "DINHEIRO", "taxa_pct": 10, "valor_recebido": 100.0},
        headers={**caixa, "Idempotency-Key": idem},
    )
    assert p1.status_code == 200 and p2.status_code == 200
    assert p1.json()["pagamento_id"] == p2.json()["pagamento_id"]

    # 11. Fechamento cego do caixa
    esperado_din = 100.0 + p1.json()["total"]
    fc = client.post(
        "/api/caixa/fechar-cego",
        json={
            "total_informado_dinheiro": esperado_din,
            "total_informado_pix": 0,
            "total_informado_credito": 0,
            "total_informado_debito": 0,
        },
        headers=caixa,
    )
    assert fc.status_code == 200
    assert fc.json()["diferenca"] == 0.0


def test_paginas_html_carregam(client):
    assert client.get("/login").status_code == 200
    assert client.get("/cardapio?mesa=1").status_code == 200
    assert client.get("/tv?tela=salao").status_code == 200
    assert client.get("/manifest.webmanifest").status_code == 200
    assert client.get("/service-worker.js").status_code == 200

    # Rotas protegidas redirecionam para /login sem sessão
    assert client.get("/caixa", follow_redirects=False).status_code == 302

    # Com login, todas as telas retornam 200
    admin = auth_headers(client, "admin", "admin123")
    for path in ("/caixa", "/garcom", "/cozinha", "/clientes", "/estoque", "/relatorios", "/tv-comando", "/comanda-config"):
        r = client.get(path, headers=admin)
        assert r.status_code == 200, f"Falha em {path}"
