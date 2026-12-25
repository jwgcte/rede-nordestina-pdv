"""Banco de dados SQLite (WAL, foreign_keys, busy_timeout) com conexões seguras."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Iterator

from app import config


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"pbkdf2_sha256$120000${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters_s, salt, digest_hex = stored.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iters = int(iters_s)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iters)
        return hmac.compare_digest(dk.hex(), digest_hex)
    except Exception:
        return False


def _open_connection(isolation_level: str | None = "") -> sqlite3.Connection:
    conn = sqlite3.connect(
        str(config.settings.db_path),
        timeout=10.0,
        isolation_level=isolation_level,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """Conexão de leitura/escrita com commit automático e close único."""
    conn = _open_connection(isolation_level="")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def get_write_conn() -> Iterator[sqlite3.Connection]:
    """Conexão transacional atômica (BEGIN IMMEDIATE) para evitar corridas/duplicidades."""
    conn = _open_connection(isolation_level=None)
    in_tx = False
    try:
        conn.execute("BEGIN IMMEDIATE")
        in_tx = True
        yield conn
        conn.execute("COMMIT")
        in_tx = False
    except Exception:
        if in_tx:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise
    finally:
        conn.close()


ALL_PERMISSIONS = (
    "pdv.garcom",
    "pdv.cozinha",
    "pdv.caixa",
    "pdv.desconto",
    "pdv.transferir",
    "pdv.cancelar",
    "estoque.ver",
    "estoque.editar",
    "clientes.ver",
    "clientes.editar",
    "fiado.operar",
    "relatorios.ver",
    "tv.gerenciar",
    "fiscal.gerenciar",
    "config.gerenciar",
    "usuarios.gerenciar",
)

ROLE_DEFAULT_PERMS: dict[str, tuple[str, ...]] = {
    "ADMIN": ALL_PERMISSIONS,
    "CAIXA": (
        "pdv.garcom",
        "pdv.caixa",
        "pdv.desconto",
        "pdv.transferir",
        "estoque.ver",
        "clientes.ver",
        "clientes.editar",
        "fiado.operar",
        "relatorios.ver",
        "tv.gerenciar",
        "fiscal.gerenciar",
    ),
    "GARCOM": ("pdv.garcom", "pdv.transferir", "clientes.ver"),
    "COZINHA": ("pdv.cozinha",),
}


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS usuarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    nome TEXT NOT NULL,
    senha_hash TEXT NOT NULL,
    perfil TEXT NOT NULL CHECK(perfil IN ('ADMIN', 'CAIXA', 'GARCOM', 'COZINHA')),
    ativo INTEGER NOT NULL DEFAULT 1,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS permissoes_usuario (
    usuario_id INTEGER NOT NULL,
    permissao TEXT NOT NULL,
    PRIMARY KEY (usuario_id, permissao),
    FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS categorias (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL UNIQUE,
    destino_preparo TEXT NOT NULL DEFAULT 'COZINHA' CHECK(destino_preparo IN ('COZINHA', 'BAR', 'NENHUM')),
    ordem INTEGER NOT NULL DEFAULT 0,
    ativo INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS insumos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL UNIQUE,
    unidade TEXT NOT NULL DEFAULT 'un',
    quantidade_atual REAL NOT NULL DEFAULT 0,
    estoque_minimo REAL NOT NULL DEFAULT 0,
    custo_unitario REAL NOT NULL DEFAULT 0,
    ativo INTEGER NOT NULL DEFAULT 1,
    atualizado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS produtos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    categoria_id INTEGER NOT NULL,
    nome TEXT NOT NULL UNIQUE,
    descricao TEXT NOT NULL DEFAULT '',
    preco REAL NOT NULL CHECK(preco >= 0),
    sku TEXT,
    foto_url TEXT,
    destaque_tv INTEGER NOT NULL DEFAULT 0,
    promocao_texto TEXT NOT NULL DEFAULT '',
    disponivel_cardapio INTEGER NOT NULL DEFAULT 1,
    ativo INTEGER NOT NULL DEFAULT 1,
    criado_em TEXT NOT NULL,
    FOREIGN KEY (categoria_id) REFERENCES categorias(id)
);

CREATE TABLE IF NOT EXISTS ficha_tecnica (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    produto_id INTEGER NOT NULL,
    insumo_id INTEGER NOT NULL,
    quantidade REAL NOT NULL CHECK(quantidade > 0),
    UNIQUE(produto_id, insumo_id),
    FOREIGN KEY (produto_id) REFERENCES produtos(id) ON DELETE CASCADE,
    FOREIGN KEY (insumo_id) REFERENCES insumos(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS adicionais (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL UNIQUE,
    preco REAL NOT NULL DEFAULT 0 CHECK(preco >= 0),
    insumo_id INTEGER,
    insumo_qtd REAL NOT NULL DEFAULT 0,
    ativo INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (insumo_id) REFERENCES insumos(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS movimentacoes_estoque (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    insumo_id INTEGER NOT NULL,
    tipo TEXT NOT NULL CHECK(tipo IN ('ENTRADA', 'SAIDA', 'AJUSTE', 'VENDA', 'ESTORNO')),
    quantidade REAL NOT NULL,
    motivo TEXT NOT NULL DEFAULT '',
    usuario_id INTEGER,
    criado_em TEXT NOT NULL,
    FOREIGN KEY (insumo_id) REFERENCES insumos(id),
    FOREIGN KEY (usuario_id) REFERENCES usuarios(id)
);

CREATE TABLE IF NOT EXISTS mesas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    numero INTEGER NOT NULL UNIQUE,
    nome TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'LIVRE' CHECK(status IN ('LIVRE', 'OCUPADA', 'CONTA')),
    capacidade INTEGER NOT NULL DEFAULT 4,
    ativo INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS clientes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL,
    cpf_cnpj TEXT,
    telefone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    endereco TEXT NOT NULL DEFAULT '',
    limite_fiado REAL NOT NULL DEFAULT 0 CHECK(limite_fiado >= 0),
    saldo_fiado REAL NOT NULL DEFAULT 0,
    observacoes TEXT NOT NULL DEFAULT '',
    ativo INTEGER NOT NULL DEFAULT 1,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conta_corrente_clientes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cliente_id INTEGER NOT NULL,
    tipo TEXT NOT NULL CHECK(tipo IN ('DEBITO_FIADO', 'CREDITO_ACERTO', 'ESTORNO_FIADO')),
    valor REAL NOT NULL CHECK(valor > 0),
    saldo_apos REAL NOT NULL,
    descricao TEXT NOT NULL DEFAULT '',
    forma_acerto TEXT,
    referencia_tipo TEXT,
    referencia_id INTEGER,
    usuario_id INTEGER,
    criado_em TEXT NOT NULL,
    FOREIGN KEY (cliente_id) REFERENCES clientes(id),
    FOREIGN KEY (usuario_id) REFERENCES usuarios(id)
);

CREATE TABLE IF NOT EXISTS comandas_pessoas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mesa_id INTEGER NOT NULL,
    nome_pessoa TEXT NOT NULL,
    codigo_barras TEXT NOT NULL UNIQUE,
    cliente_id INTEGER,
    status TEXT NOT NULL DEFAULT 'ABERTA' CHECK(status IN ('ABERTA', 'FECHADA', 'CANCELADA')),
    aberta_em TEXT NOT NULL,
    fechada_em TEXT,
    FOREIGN KEY (mesa_id) REFERENCES mesas(id),
    FOREIGN KEY (cliente_id) REFERENCES clientes(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS caixas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usuario_abertura_id INTEGER NOT NULL,
    usuario_fechamento_id INTEGER,
    status TEXT NOT NULL DEFAULT 'ABERTO' CHECK(status IN ('ABERTO', 'FECHADO')),
    saldo_inicial REAL NOT NULL DEFAULT 0,
    total_sistema_dinheiro REAL,
    total_sistema_pix REAL,
    total_sistema_credito REAL,
    total_sistema_debito REAL,
    total_sistema_fiado REAL,
    total_informado_dinheiro REAL,
    total_informado_pix REAL,
    total_informado_credito REAL,
    total_informado_debito REAL,
    diferenca_caixa REAL,
    observacoes TEXT NOT NULL DEFAULT '',
    aberto_em TEXT NOT NULL,
    fechado_em TEXT,
    FOREIGN KEY (usuario_abertura_id) REFERENCES usuarios(id),
    FOREIGN KEY (usuario_fechamento_id) REFERENCES usuarios(id)
);

CREATE TABLE IF NOT EXISTS pedidos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mesa_id INTEGER NOT NULL,
    comanda_id INTEGER,
    usuario_id INTEGER,
    origem TEXT NOT NULL DEFAULT 'GARCOM' CHECK(origem IN ('GARCOM', 'CAIXA', 'CARDAPIO_QR')),
    status TEXT NOT NULL DEFAULT 'ABERTO' CHECK(status IN ('ABERTO', 'EM_PREPARO', 'PRONTO', 'ENTREGUE', 'PAGO', 'CANCELADO')),
    observacoes TEXT NOT NULL DEFAULT '',
    criado_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL,
    FOREIGN KEY (mesa_id) REFERENCES mesas(id),
    FOREIGN KEY (comanda_id) REFERENCES comandas_pessoas(id),
    FOREIGN KEY (usuario_id) REFERENCES usuarios(id)
);

CREATE TABLE IF NOT EXISTS itens_pedido (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id INTEGER NOT NULL,
    produto_id INTEGER NOT NULL,
    comanda_id INTEGER,
    compartilhado INTEGER NOT NULL DEFAULT 0,
    quantidade REAL NOT NULL CHECK(quantidade > 0),
    preco_unitario REAL NOT NULL CHECK(preco_unitario >= 0),
    destino_preparo TEXT NOT NULL DEFAULT 'COZINHA' CHECK(destino_preparo IN ('COZINHA', 'BAR', 'NENHUM')),
    status_preparo TEXT NOT NULL DEFAULT 'PENDENTE' CHECK(status_preparo IN ('PENDENTE', 'EM_PREPARO', 'PRONTO', 'ENTREGUE', 'CANCELADO')),
    observacao TEXT NOT NULL DEFAULT '',
    criado_em TEXT NOT NULL,
    pronto_em TEXT,
    FOREIGN KEY (pedido_id) REFERENCES pedidos(id) ON DELETE CASCADE,
    FOREIGN KEY (produto_id) REFERENCES produtos(id),
    FOREIGN KEY (comanda_id) REFERENCES comandas_pessoas(id)
);

CREATE TABLE IF NOT EXISTS itens_pedido_adicionais (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_pedido_id INTEGER NOT NULL,
    adicional_id INTEGER NOT NULL,
    nome TEXT NOT NULL,
    preco REAL NOT NULL DEFAULT 0,
    FOREIGN KEY (item_pedido_id) REFERENCES itens_pedido(id) ON DELETE CASCADE,
    FOREIGN KEY (adicional_id) REFERENCES adicionais(id)
);

CREATE TABLE IF NOT EXISTS pre_pedidos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mesa_id INTEGER NOT NULL,
    nome_cliente TEXT NOT NULL DEFAULT 'Cliente',
    observacoes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'AGUARDANDO_CONFIRMACAO'
        CHECK(status IN ('AGUARDANDO_CONFIRMACAO', 'CONVERTIDO', 'RECUSADO')),
    pedido_convertido_id INTEGER,
    criado_em TEXT NOT NULL,
    convertido_em TEXT,
    FOREIGN KEY (mesa_id) REFERENCES mesas(id),
    FOREIGN KEY (pedido_convertido_id) REFERENCES pedidos(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_pre_pedidos_pedido_convertido
    ON pre_pedidos(pedido_convertido_id)
    WHERE pedido_convertido_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS pre_pedido_itens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pre_pedido_id INTEGER NOT NULL,
    produto_id INTEGER NOT NULL,
    quantidade REAL NOT NULL CHECK(quantidade > 0),
    preco_unitario REAL NOT NULL,
    observacao TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (pre_pedido_id) REFERENCES pre_pedidos(id) ON DELETE CASCADE,
    FOREIGN KEY (produto_id) REFERENCES produtos(id)
);

CREATE TABLE IF NOT EXISTS pagamentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    caixa_id INTEGER NOT NULL,
    mesa_id INTEGER NOT NULL,
    comanda_id INTEGER,
    cliente_id INTEGER,
    forma_pagamento TEXT NOT NULL CHECK(forma_pagamento IN ('DINHEIRO', 'PIX', 'CREDITO', 'DEBITO', 'FIADO')),
    valor_subtotal REAL NOT NULL,
    valor_taxa REAL NOT NULL DEFAULT 0,
    valor_desconto REAL NOT NULL DEFAULT 0,
    valor_total REAL NOT NULL CHECK(valor_total >= 0),
    valor_recebido REAL,
    troco REAL NOT NULL DEFAULT 0,
    idempotency_key TEXT,
    usuario_id INTEGER,
    criado_em TEXT NOT NULL,
    FOREIGN KEY (caixa_id) REFERENCES caixas(id),
    FOREIGN KEY (mesa_id) REFERENCES mesas(id),
    FOREIGN KEY (comanda_id) REFERENCES comandas_pessoas(id),
    FOREIGN KEY (cliente_id) REFERENCES clientes(id),
    FOREIGN KEY (usuario_id) REFERENCES usuarios(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_pagamentos_idempotency
    ON pagamentos(idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS idempotency_keys (
    chave TEXT PRIMARY KEY,
    rota TEXT NOT NULL,
    resposta_json TEXT NOT NULL,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fiscal_config (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    razao_social TEXT NOT NULL DEFAULT 'Rede Nordestina Cafeteria e Acaiteria LTDA',
    nome_fantasia TEXT NOT NULL DEFAULT 'Rede Nordestina',
    cnpj TEXT NOT NULL DEFAULT '',
    ie TEXT NOT NULL DEFAULT '',
    ambiente TEXT NOT NULL DEFAULT 'HOMOLOGACAO' CHECK(ambiente IN ('HOMOLOGACAO', 'PRODUCAO')),
    serie INTEGER NOT NULL DEFAULT 1,
    proximo_numero INTEGER NOT NULL DEFAULT 1,
    modelo TEXT NOT NULL DEFAULT 'NFC-e 65',
    modo_emissao TEXT NOT NULL DEFAULT 'STUB' CHECK(modo_emissao IN ('STUB', 'ACBR_MONITOR', 'API_EXTERNA')),
    endpoint_url TEXT NOT NULL DEFAULT '',
    certificado_path TEXT NOT NULL DEFAULT '',
    csc_id TEXT NOT NULL DEFAULT '',
    auto_emitir INTEGER NOT NULL DEFAULT 1,
    atualizado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documentos_fiscais (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pagamento_id INTEGER,
    modelo TEXT NOT NULL DEFAULT 'NFC-e 65',
    serie INTEGER NOT NULL DEFAULT 1,
    numero INTEGER NOT NULL,
    cpf_cnpj_cliente TEXT,
    valor_total REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDENTE_ENVIO'
        CHECK(status IN ('PENDENTE_ENVIO', 'CONTINGENCIA', 'AUTORIZADA_SIMULADA', 'AUTORIZADA', 'REJEITADA', 'CANCELADA')),
    chave_acesso TEXT,
    xml_path TEXT,
    mensagem_retorno TEXT NOT NULL DEFAULT '',
    tentativas INTEGER NOT NULL DEFAULT 0,
    criado_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL,
    FOREIGN KEY (pagamento_id) REFERENCES pagamentos(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS config_comanda (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    titulo TEXT NOT NULL DEFAULT 'REDE NORDESTINA',
    subtitulo TEXT NOT NULL DEFAULT 'Cafeteria • Açaiteria',
    endereco TEXT NOT NULL DEFAULT 'Vitória da Conquista - BA',
    telefone TEXT NOT NULL DEFAULT '(77) 99999-0000',
    cnpj TEXT NOT NULL DEFAULT '',
    largura_colunas INTEGER NOT NULL DEFAULT 32 CHECK(largura_colunas IN (32, 48)),
    exibir_codigo_barras INTEGER NOT NULL DEFAULT 1,
    exibir_data_hora INTEGER NOT NULL DEFAULT 1,
    exibir_qrcode_cardapio INTEGER NOT NULL DEFAULT 0,
    mensagem_rodape TEXT NOT NULL DEFAULT 'Obrigado pela preferência! Volte sempre.',
    atualizado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tv_telas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    nome TEXT NOT NULL,
    resolucao TEXT NOT NULL DEFAULT '1920x1080',
    status TEXT NOT NULL DEFAULT 'OFFLINE' CHECK(status IN ('ONLINE', 'OFFLINE')),
    ultimo_ping TEXT,
    exibir_fila_prontos INTEGER NOT NULL DEFAULT 1,
    exibir_cardapio INTEGER NOT NULL DEFAULT 1,
    exibir_midias INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS tv_midias (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    titulo TEXT NOT NULL,
    tipo TEXT NOT NULL CHECK(tipo IN ('IMAGEM', 'VIDEO')),
    filename TEXT NOT NULL,
    url TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    tamanho_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    duracao_seg INTEGER NOT NULL DEFAULT 8,
    ordem INTEGER NOT NULL DEFAULT 0,
    ativo INTEGER NOT NULL DEFAULT 1,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tv_config (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    ticker_texto TEXT NOT NULL DEFAULT 'Promoção do dia: Carne de Sol na Chapa com Macaxeira • Peça na mesa pelo QR Code ou no balcão • Siga @redenordestina',
    alerta_ativo TEXT,
    alerta_nivel TEXT DEFAULT 'INFO',
    alerta_em TEXT,
    som_ativo INTEGER NOT NULL DEFAULT 1,
    turno_atual TEXT NOT NULL DEFAULT 'Almoço (11h-15h)',
    atualizado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS auditoria_acoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usuario_id INTEGER,
    username TEXT,
    acao TEXT NOT NULL,
    entidade TEXT NOT NULL DEFAULT '',
    entidade_id TEXT NOT NULL DEFAULT '',
    detalhes TEXT NOT NULL DEFAULT '',
    criado_em TEXT NOT NULL,
    FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_pedidos_status ON pedidos(status);
CREATE INDEX IF NOT EXISTS idx_itens_status ON itens_pedido(status_preparo);
CREATE INDEX IF NOT EXISTS idx_pagamentos_caixa ON pagamentos(caixa_id);
CREATE INDEX IF NOT EXISTS idx_pagamentos_data ON pagamentos(criado_em);
CREATE INDEX IF NOT EXISTS idx_comandas_mesa_status ON comandas_pessoas(mesa_id, status);
CREATE INDEX IF NOT EXISTS idx_pre_pedidos_status ON pre_pedidos(status);
"""


def _seed_defaults(conn: sqlite3.Connection) -> None:
    ts = now_iso()

    # Usuários padrão
    if conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0] == 0:
        default_users = [
            ("admin", "Administrador", "admin123", "ADMIN"),
            ("caixa1", "Operador de Caixa", "123", "CAIXA"),
            ("garcom1", "Garçom Salão", "123", "GARCOM"),
            ("cozinha1", "Equipe Cozinha", "123", "COZINHA"),
        ]
        for username, nome, senha, perfil in default_users:
            cur = conn.execute(
                "INSERT INTO usuarios (username, nome, senha_hash, perfil, ativo, criado_em) VALUES (?, ?, ?, ?, 1, ?)",
                (username, nome, hash_password(senha), perfil, ts),
            )
            uid = cur.lastrowid
            for perm in ROLE_DEFAULT_PERMS[perfil]:
                conn.execute(
                    "INSERT OR IGNORE INTO permissoes_usuario (usuario_id, permissao) VALUES (?, ?)",
                    (uid, perm),
                )

    # Categorias
    if conn.execute("SELECT COUNT(*) FROM categorias").fetchone()[0] == 0:
        cats = [
            ("Açaís & Sobremesas", "BAR", 1),
            ("Cafés & Quentes", "BAR", 2),
            ("Tapiocas & Cuscuz", "COZINHA", 3),
            ("Pratos Nordestinos", "COZINHA", 4),
            ("Sucos & Bebidas", "BAR", 5),
            ("Porções", "COZINHA", 6),
        ]
        conn.executemany(
            "INSERT INTO categorias (nome, destino_preparo, ordem) VALUES (?, ?, ?)",
            cats,
        )

    cat_map = {
        row["nome"]: row["id"]
        for row in conn.execute("SELECT id, nome FROM categorias").fetchall()
    }

    # Insumos
    if conn.execute("SELECT COUNT(*) FROM insumos").fetchone()[0] == 0:
        insumos = [
            ("Polpa de Açaí", "kg", 25.0, 5.0, 22.0),
            ("Leite em Pó", "kg", 8.0, 2.0, 32.0),
            ("Granola Crocante", "kg", 6.0, 1.5, 24.0),
            ("Café em Grãos Especial", "kg", 10.0, 2.0, 72.0),
            ("Leite Integral", "L", 24.0, 6.0, 5.8),
            ("Goma de Tapioca", "kg", 18.0, 4.0, 9.5),
            ("Flocão de Milho", "kg", 16.0, 3.0, 6.5),
            ("Carne de Sol", "kg", 15.0, 4.0, 58.0),
            ("Queijo Coalho", "kg", 10.0, 2.5, 42.0),
            ("Macaxeira Descascada", "kg", 20.0, 5.0, 7.0),
            ("Polpa de Cajá", "kg", 12.0, 3.0, 18.0),
            ("Água Mineral 500ml", "un", 48.0, 12.0, 1.8),
            ("Batata Congelada", "kg", 14.0, 3.0, 15.0),
            ("Copo 300ml", "un", 120.0, 30.0, 0.35),
            ("Copo 500ml", "un", 100.0, 25.0, 0.48),
        ]
        conn.executemany(
            "INSERT INTO insumos (nome, unidade, quantidade_atual, estoque_minimo, custo_unitario, atualizado_em) VALUES (?, ?, ?, ?, ?, ?)",
            [(n, u, q, m, c, ts) for n, u, q, m, c in insumos],
        )

    ins_map = {
        row["nome"]: row["id"]
        for row in conn.execute("SELECT id, nome FROM insumos").fetchall()
    }

    # Produtos
    if conn.execute("SELECT COUNT(*) FROM produtos").fetchone()[0] == 0:
        produtos = [
            (cat_map["Açaís & Sobremesas"], "Açaí Tradicional 300ml", "Açaí cremoso batido na hora com banana", 16.00, "AC-300", 1, "Mais pedido da casa"),
            (cat_map["Açaís & Sobremesas"], "Açaí Especial 500ml", "Açaí cremoso com granola e leite em pó", 24.00, "AC-500", 1, "Combo perfeito"),
            (cat_map["Cafés & Quentes"], "Café Espresso Nordestino", "Espresso curto encorpado torra média", 7.50, "CF-001", 0, ""),
            (cat_map["Cafés & Quentes"], "Cappuccino da Casa", "Espresso, leite vaporizado e canela", 12.00, "CF-002", 1, "Cremoso & quente"),
            (cat_map["Tapiocas & Cuscuz"], "Cuscuz Recheado Carne de Sol", "Cuscuz fofinho com carne de sol e queijo coalho", 26.00, "CZ-001", 1, "Destaque Nordestino"),
            (cat_map["Tapiocas & Cuscuz"], "Tapioca de Queijo Coalho", "Tapioca crocante com queijo coalho na chapa", 15.00, "TP-001", 0, ""),
            (cat_map["Pratos Nordestinos"], "Carne de Sol c/ Macaxeira", "Carne de sol na manteiga de garrafa e macaxeira", 52.00, "PR-001", 1, "Prato do Dia"),
            (cat_map["Sucos & Bebidas"], "Suco Natural de Cajá", "Jarra individual 400ml bem gelado", 11.00, "SU-001", 1, "Refrescante"),
            (cat_map["Sucos & Bebidas"], "Água Mineral 500ml", "Sem gás gelada", 5.00, "AG-500", 0, ""),
            (cat_map["Porções"], "Porção Batata Frita", "Batata crocante para compartilhar na mesa", 22.00, "PO-001", 0, ""),
        ]
        conn.executemany(
            """INSERT INTO produtos (categoria_id, nome, descricao, preco, sku, destaque_tv, promocao_texto, criado_em)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [(c, n, d, p, s, tv, pr, ts) for c, n, d, p, s, tv, pr in produtos],
        )

    prod_map = {
        row["nome"]: row["id"]
        for row in conn.execute("SELECT id, nome FROM produtos").fetchall()
    }

    # Fichas técnicas
    if conn.execute("SELECT COUNT(*) FROM ficha_tecnica").fetchone()[0] == 0:
        fichas = [
            ("Açaí Tradicional 300ml", "Polpa de Açaí", 0.25),
            ("Açaí Tradicional 300ml", "Copo 300ml", 1.0),
            ("Açaí Especial 500ml", "Polpa de Açaí", 0.40),
            ("Açaí Especial 500ml", "Granola Crocante", 0.05),
            ("Açaí Especial 500ml", "Leite em Pó", 0.04),
            ("Açaí Especial 500ml", "Copo 500ml", 1.0),
            ("Café Espresso Nordestino", "Café em Grãos Especial", 0.018),
            ("Cappuccino da Casa", "Café em Grãos Especial", 0.018),
            ("Cappuccino da Casa", "Leite Integral", 0.15),
            ("Cuscuz Recheado Carne de Sol", "Flocão de Milho", 0.18),
            ("Cuscuz Recheado Carne de Sol", "Carne de Sol", 0.12),
            ("Cuscuz Recheado Carne de Sol", "Queijo Coalho", 0.06),
            ("Tapioca de Queijo Coalho", "Goma de Tapioca", 0.15),
            ("Tapioca de Queijo Coalho", "Queijo Coalho", 0.07),
            ("Carne de Sol c/ Macaxeira", "Carne de Sol", 0.30),
            ("Carne de Sol c/ Macaxeira", "Macaxeira Descascada", 0.28),
            ("Suco Natural de Cajá", "Polpa de Cajá", 0.12),
            ("Água Mineral 500ml", "Água Mineral 500ml", 1.0),
            ("Porção Batata Frita", "Batata Congelada", 0.35),
        ]
        for prod_name, ins_name, qty in fichas:
            if prod_name in prod_map and ins_name in ins_map:
                conn.execute(
                    "INSERT OR IGNORE INTO ficha_tecnica (produto_id, insumo_id, quantidade) VALUES (?, ?, ?)",
                    (prod_map[prod_name], ins_map[ins_name], qty),
                )

    # Adicionais
    if conn.execute("SELECT COUNT(*) FROM adicionais").fetchone()[0] == 0:
        adds = [
            ("Leite em Pó Extra", 3.50, ins_map.get("Leite em Pó"), 0.03),
            ("Granola Extra", 3.00, ins_map.get("Granola Crocante"), 0.04),
            ("Queijo Coalho Extra", 6.00, ins_map.get("Queijo Coalho"), 0.06),
            ("Carne de Sol Extra", 12.00, ins_map.get("Carne de Sol"), 0.10),
        ]
        conn.executemany(
            "INSERT INTO adicionais (nome, preco, insumo_id, insumo_qtd) VALUES (?, ?, ?, ?)",
            adds,
        )

    # Mesas (12 mesas)
    if conn.execute("SELECT COUNT(*) FROM mesas").fetchone()[0] == 0:
        for num in range(1, 13):
            conn.execute(
                "INSERT INTO mesas (numero, nome, status, capacidade) VALUES (?, ?, 'LIVRE', ?)",
                (num, f"Mesa {num:02d}", 4 if num <= 8 else 6),
            )

    # Configurações singleton
    conn.execute(
        "INSERT OR IGNORE INTO config_comanda (id, atualizado_em) VALUES (1, ?)", (ts,)
    )
    conn.execute(
        "INSERT OR IGNORE INTO fiscal_config (id, atualizado_em) VALUES (1, ?)", (ts,)
    )
    conn.execute(
        "INSERT OR IGNORE INTO tv_config (id, atualizado_em) VALUES (1, ?)", (ts,)
    )

    # Telas TV padrão
    if conn.execute("SELECT COUNT(*) FROM tv_telas").fetchone()[0] == 0:
        telas = [
            ("salao", "Salão Principal", "1920x1080", 1, 1, 1),
            ("varanda", "Varanda / Deck", "1920x1080", 1, 1, 1),
            ("balcao", "Balcão / Caixa", "3840x2160", 1, 1, 1),
            ("cozinha", "Cozinha / KDS", "1366x768", 1, 0, 0),
        ]
        conn.executemany(
            """INSERT INTO tv_telas (slug, nome, resolucao, status, exibir_fila_prontos, exibir_cardapio, exibir_midias)
               VALUES (?, ?, ?, 'OFFLINE', ?, ?, ?)""",
            telas,
        )


def init_db() -> None:
    """Inicializa schema e seed idempotente fora de qualquer transação de request."""
    conn = _open_connection(isolation_level="")
    try:
        conn.executescript(SCHEMA_SQL)
        _seed_defaults(conn)
        conn.commit()
    finally:
        conn.close()


def registrar_auditoria(
    conn: sqlite3.Connection,
    usuario: dict | None,
    acao: str,
    entidade: str = "",
    entidade_id: str | int = "",
    detalhes: str = "",
) -> None:
    conn.execute(
        """INSERT INTO auditoria_acoes (usuario_id, username, acao, entidade, entidade_id, detalhes, criado_em)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            usuario["id"] if usuario else None,
            usuario["username"] if usuario else "sistema",
            acao,
            entidade,
            str(entidade_id),
            detalhes,
            now_iso(),
        ),
    )
