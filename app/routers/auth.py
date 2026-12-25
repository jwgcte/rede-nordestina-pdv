"""Autenticação e gestão de usuários/permissões (RBAC)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from app.auth import create_token, get_current_user, require_permission
from app.db import (
    ALL_PERMISSIONS,
    ROLE_DEFAULT_PERMS,
    get_conn,
    hash_password,
    now_iso,
    registrar_auditoria,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=60)
    password: str = Field(..., min_length=1, max_length=128)


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=40)
    nome: str = Field(..., min_length=2, max_length=80)
    password: str = Field(..., min_length=3, max_length=128)
    perfil: str = Field(..., pattern="^(ADMIN|CAIXA|GARCOM|COZINHA)$")
    permissoes: list[str] | None = None


class UpdateUserRequest(BaseModel):
    nome: str | None = Field(default=None, min_length=2, max_length=80)
    perfil: str | None = Field(default=None, pattern="^(ADMIN|CAIXA|GARCOM|COZINHA)$")
    ativo: bool | None = None
    password: str | None = Field(default=None, min_length=3, max_length=128)
    permissoes: list[str] | None = None


@router.post("/login")
def login(body: LoginRequest, response: Response):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, username, nome, senha_hash, perfil, ativo FROM usuarios WHERE username = ?",
            (body.username.strip(),),
        ).fetchone()
        if not row or not row["ativo"] or not verify_password(body.password, row["senha_hash"]):
            raise HTTPException(status_code=401, detail="Usuário ou senha inválidos")
        perms = [
            r["permissao"]
            for r in conn.execute(
                "SELECT permissao FROM permissoes_usuario WHERE usuario_id = ? ORDER BY permissao",
                (row["id"],),
            ).fetchall()
        ]
        user = {
            "id": row["id"],
            "username": row["username"],
            "nome": row["nome"],
            "perfil": row["perfil"],
            "permissoes": perms,
        }
        token = create_token(row["id"], row["username"], row["perfil"])
        registrar_auditoria(conn, user, "LOGIN", "usuarios", row["id"])

    response.set_cookie(
        key="rn_token",
        value=token,
        httponly=True,
        samesite="lax",
        max_age=12 * 3600,
    )
    return {"token": token, "user": user}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie("rn_token")
    return {"ok": True}


@router.get("/me")
def me(user: dict = Depends(get_current_user)):
    return {"user": user, "all_permissions": list(ALL_PERMISSIONS)}


@router.get("/usuarios")
def listar_usuarios(_: dict = Depends(require_permission("usuarios.gerenciar"))):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, username, nome, perfil, ativo, criado_em FROM usuarios ORDER BY id"
        ).fetchall()
        result = []
        for r in rows:
            perms = [
                p["permissao"]
                for p in conn.execute(
                    "SELECT permissao FROM permissoes_usuario WHERE usuario_id = ? ORDER BY permissao",
                    (r["id"],),
                ).fetchall()
            ]
            result.append({**dict(r), "ativo": bool(r["ativo"]), "permissoes": perms})
        return result


@router.post("/usuarios", status_code=201)
def criar_usuario(
    body: CreateUserRequest,
    actor: dict = Depends(require_permission("usuarios.gerenciar")),
):
    uname = body.username.strip().lower()
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM usuarios WHERE username = ?", (uname,)).fetchone():
            raise HTTPException(status_code=409, detail="Usuário já existe")
        cur = conn.execute(
            "INSERT INTO usuarios (username, nome, senha_hash, perfil, ativo, criado_em) VALUES (?, ?, ?, ?, 1, ?)",
            (uname, body.nome.strip(), hash_password(body.password), body.perfil, now_iso()),
        )
        uid = int(cur.lastrowid)
        perms = body.permissoes if body.permissoes is not None else list(ROLE_DEFAULT_PERMS[body.perfil])
        for p in perms:
            if p in ALL_PERMISSIONS:
                conn.execute(
                    "INSERT OR IGNORE INTO permissoes_usuario (usuario_id, permissao) VALUES (?, ?)",
                    (uid, p),
                )
        registrar_auditoria(conn, actor, "CRIAR_USUARIO", "usuarios", uid, f"username={uname} perfil={body.perfil}")
    return {"id": uid, "username": uname, "perfil": body.perfil}


@router.put("/usuarios/{uid}")
def atualizar_usuario(
    uid: int,
    body: UpdateUserRequest,
    actor: dict = Depends(require_permission("usuarios.gerenciar")),
):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM usuarios WHERE id = ?", (uid,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Usuário não encontrado")
        nome = body.nome.strip() if body.nome is not None else row["nome"]
        perfil = body.perfil if body.perfil is not None else row["perfil"]
        ativo = int(body.ativo) if body.ativo is not None else row["ativo"]
        senha_hash = hash_password(body.password) if body.password else row["senha_hash"]
        conn.execute(
            "UPDATE usuarios SET nome = ?, perfil = ?, ativo = ?, senha_hash = ? WHERE id = ?",
            (nome, perfil, ativo, senha_hash, uid),
        )
        if body.permissoes is not None:
            conn.execute("DELETE FROM permissoes_usuario WHERE usuario_id = ?", (uid,))
            for p in body.permissoes:
                if p in ALL_PERMISSIONS:
                    conn.execute(
                        "INSERT OR IGNORE INTO permissoes_usuario (usuario_id, permissao) VALUES (?, ?)",
                        (uid, p),
                    )
        registrar_auditoria(conn, actor, "ATUALIZAR_USUARIO", "usuarios", uid, f"perfil={perfil} ativo={ativo}")
    return {"ok": True}
