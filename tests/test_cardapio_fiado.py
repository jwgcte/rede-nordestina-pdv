from __future__ import annotations

from tests.conftest import auth_headers


def test_cardapio_qr_conversao_atomica_sem_duplicidade(client):
    caixa = auth_headers(client, "caixa1", "123")

    pub = client.get("/api/cardapio/publico")
    assert pub.status_code == 200
    prod = pub.json()["produtos"][0]

    # Cliente envia pré-pedido público
    pre = client.post(
        "/api/cardapio/pre-pedidos",
        json={
            "mesa_numero": 3,
            "nome_cliente": "Ana QR",
            "itens": [{"produto_id": prod["id"], "quantidade": 2}],
        },
    )
    assert pre.status_code == 201
    pre_id = pre.json()["id"]

    # Primeira conversão -> 200
    r1 = client.post(f"/api/cardapio/pre-pedidos/{pre_id}/converter-pedido", headers=caixa)
    assert r1.status_code == 200

    # Segunda tentativa (clique duplo / corrida) -> 409 Conflict
    r2 = client.post(f"/api/cardapio/pre-pedidos/{pre_id}/converter-pedido", headers=caixa)
    assert r2.status_code == 409


def test_clientes_fiado_limite_isolado_do_caixa_e_estorno(client):
    caixa = auth_headers(client, "caixa1", "123")
    client.post("/api/caixa/abrir", json={"saldo_inicial": 50.0}, headers=caixa)

    # Cria cliente com limite R$ 30,00
    cli = client.post(
        "/api/clientes",
        json={"nome": "Carlos Fiado", "cpf_cnpj": "123.456.789-00", "limite_fiado": 30.0},
        headers=caixa,
    ).json()

    # Tenta lançar pedido caro (R$ 52,00) no Fiado -> bloqueado pelo limite!
    prods = client.get("/api/estoque/produtos", headers=caixa).json()
    carne = next(p for p in prods if "Carne de Sol c/ Macaxeira" in p["nome"])
    cafe = next(p for p in prods if "Café Espresso" in p["nome"])
    m4 = client.get("/api/mesas", headers=caixa).json()[3]["id"]
    m5 = client.get("/api/mesas", headers=caixa).json()[4]["id"]

    client.post("/api/pedidos", json={"mesa_id": m4, "itens": [{"produto_id": carne["id"], "quantidade": 1}]}, headers=caixa)
    fail = client.post(
        "/api/caixa/pagar",
        json={"mesa_id": m4, "cliente_id": cli["id"], "forma_pagamento": "FIADO", "taxa_pct": 0},
        headers=caixa,
    )
    assert fail.status_code == 400
    assert "Limite de fiado" in fail.json()["detail"]

    # Lança pedido dentro do limite (R$ 7,50)
    client.post("/api/pedidos", json={"mesa_id": m5, "itens": [{"produto_id": cafe["id"], "quantidade": 1}]}, headers=caixa)
    ok = client.post(
        "/api/caixa/pagar",
        json={"mesa_id": m5, "cliente_id": cli["id"], "forma_pagamento": "FIADO", "taxa_pct": 0},
        headers=caixa,
    )
    assert ok.status_code == 200
    assert ok.json()["cpf_cnpj_nota"] == "123.456.789-00"

    # Fiado não entra no total físico do caixa
    cx = client.get("/api/caixa/atual", headers=caixa).json()["caixa"]
    assert cx["total_fisico"] == 0.0
    assert cx["totais_sistema"]["FIADO"] == cafe["preco"]

    # Acerto parcial + estorno distinto
    ac = client.post(
        f"/api/clientes/{cli['id']}/movimentar-fiado",
        json={"tipo": "CREDITO_ACERTO", "valor": 5.0, "forma_acerto": "PIX"},
        headers=caixa,
    )
    assert ac.status_code == 200 and ac.json()["saldo_atual"] == 2.5

    est = client.post(
        f"/api/clientes/{cli['id']}/movimentar-fiado",
        json={"tipo": "ESTORNO_FIADO", "valor": 2.5},
        headers=caixa,
    )
    assert est.status_code == 200 and est.json()["saldo_atual"] == 0.0
