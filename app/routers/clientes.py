"""Router de Clientes & Conta Corrente Fiado (isolado do caixa físico)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import require_permission
from app.db import get_conn, get_write_conn, now_iso, registrar_auditoria
from app.services.orders import to_dec, to_float

router = APIRouter(prefix="/api/clientes", tags=["clientes"])


class ClienteIn(BaseModel):
    nome: str = Field(..., min_length=2, max_length=120)
    cpf_cnpj: str | None = Field(default=None, max_length=20)
    telefone: str = Field(default="", max_length=30)
    email: str = Field(default="", max_length=120)
    endereco: str = Field(default="", max_length=200)
    limite_fiado: float = Field(default=0, ge=0)
    observacoes: str = Field(default="", max_length=300)


class MovimentoFiadoIn(BaseModel):
    tipo: str = Field(..., pattern="^(CREDITO_ACERTO|ESTORNO_FIADO|DEBITO_FIADO)$")
    valor: float = Field(..., gt=0)
    forma_acerto: str | None = Field(default=None, pattern="^(DINHEIRO|PIX|CREDITO|DEBITO)?$")
    descricao: str = Field(default="", max_length=200)


@router.get("")
def listar_clientes(q: str = "", _: dict = Depends(require_permission("clientes.ver", "pdv.caixa"))):
    with get_conn() as conn:
        if q.strip():
            like = f"%{q.strip()}%"
            rows = conn.execute(
                """SELECT * FROM clientes
                   WHERE ativo = 1 AND (nome LIKE ? OR cpf_cnpj LIKE ? OR telefone LIKE ?)
                   ORDER BY nome""",
                (like, like, like),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM clientes WHERE ativo = 1 ORDER BY nome").fetchall()
        return [dict(r) for r in rows]


@router.post("", status_code=201)
def criar_cliente(body: ClienteIn, user: dict = Depends(require_permission("clientes.editar"))):
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO clientes (nome, cpf_cnpj, telefone, email, endereco, limite_fiado, observacoes, criado_em)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                body.nome.strip(),
                (body.cpf_cnpj or "").strip() or None,
                body.telefone.strip(),
                body.email.strip(),
                body.endereco.strip(),
                body.limite_fiado,
                body.observacoes.strip(),
                now_iso(),
            ),
        )
        cid = int(cur.lastrowid)
        registrar_auditoria(conn, user, "CRIAR_CLIENTE", "clientes", cid, body.nome)
        row = conn.execute("SELECT * FROM clientes WHERE id = ?", (cid,)).fetchone()
        return dict(row)


@router.put("/{cliente_id}")
def atualizar_cliente(
    cliente_id: int,
    body: ClienteIn,
    user: dict = Depends(require_permission("clientes.editar")),
):
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM clientes WHERE id = ?", (cliente_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Cliente não encontrado")
        conn.execute(
            """UPDATE clientes
               SET nome = ?, cpf_cnpj = ?, telefone = ?, email = ?, endereco = ?,
                   limite_fiado = ?, observacoes = ?
               WHERE id = ?""",
            (
                body.nome.strip(),
                (body.cpf_cnpj or "").strip() or None,
                body.telefone.strip(),
                body.email.strip(),
                body.endereco.strip(),
                body.limite_fiado,
                body.observacoes.strip(),
                cliente_id,
            ),
        )
        registrar_auditoria(conn, user, "ATUALIZAR_CLIENTE", "clientes", cliente_id, body.nome)
        return {"ok": True}


@router.get("/{cliente_id}/extrato")
def extrato_cliente(
    cliente_id: int,
    _: dict = Depends(require_permission("clientes.ver", "fiado.operar")),
):
    with get_conn() as conn:
        cli = conn.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
        if not cli:
            raise HTTPException(status_code=404, detail="Cliente não encontrado")
        movs = [
            dict(r)
            for r in conn.execute(
                """SELECT cc.*, u.username
                   FROM conta_corrente_clientes cc
                   LEFT JOIN usuarios u ON u.id = cc.usuario_id
                   WHERE cc.cliente_id = ?
                   ORDER BY cc.id DESC LIMIT 200""",
                (cliente_id,),
            ).fetchall()
        ]
        return {"cliente": dict(cli), "movimentacoes": movs}


@router.post("/{cliente_id}/movimentar-fiado")
def movimentar_fiado(
    cliente_id: int,
    body: MovimentoFiadoIn,
    user: dict = Depends(require_permission("fiado.operar")),
):
    """Registra acerto, débito manual ou estorno de fiado atomicamente (BEGIN IMMEDIATE)."""
    with get_write_conn() as conn:
        cli = conn.execute("SELECT * FROM clientes WHERE id = ? AND ativo = 1", (cliente_id,)).fetchone()
        if not cli:
            raise HTTPException(status_code=404, detail="Cliente não encontrado")

        saldo_atual = to_dec(cli["saldo_fiado"])
        limite = to_dec(cli["limite_fiado"])
        valor = to_dec(body.valor)

        if body.tipo == "DEBITO_FIADO":
            novo_saldo = saldo_atual + valor
            if limite > 0 and novo_saldo > limite:
                raise HTTPException(
                    status_code=400,
                    detail=f"Limite de fiado excedido (limite R$ {limite:.2f}, saldo ficaria R$ {novo_saldo:.2f})",
                )
        elif body.tipo == "CREDITO_ACERTO":
            if valor > saldo_atual:
                raise HTTPException(
                    status_code=400,
                    detail=f"Acerto maior que o saldo devedor atual (R$ {saldo_atual:.2f})",
                )
            novo_saldo = saldo_atual - valor
        else:  # ESTORNO_FIADO
            novo_saldo = max(to_dec(0), saldo_atual - valor)

        ts = now_iso()
        conn.execute("UPDATE clientes SET saldo_fiado = ? WHERE id = ?", (to_float(novo_saldo), cliente_id))
        cur = conn.execute(
            """INSERT INTO conta_corrente_clientes
               (cliente_id, tipo, valor, saldo_apos, descricao, forma_acerto, referencia_tipo, usuario_id, criado_em)
               VALUES (?, ?, ?, ?, ?, ?, 'MANUAL', ?, ?)""",
            (
                cliente_id,
                body.tipo,
                to_float(valor),
                to_float(novo_saldo),
                body.descricao.strip() or body.tipo,
                body.forma_acerto or None,
                user["id"],
                ts,
            ),
        )
        registrar_auditoria(
            conn,
            user,
            body.tipo,
            "clientes",
            cliente_id,
            f"valor={to_float(valor)} novo_saldo={to_float(novo_saldo)} forma={body.forma_acerto or '-'}",
        )
        return {
            "id": int(cur.lastrowid),
            "cliente_id": cliente_id,
            "tipo": body.tipo,
            "saldo_anterior": to_float(saldo_atual),
            "saldo_atual": to_float(novo_saldo),
        }
