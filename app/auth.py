"""Autenticação Bearer/Cookie HMAC-SHA256 e controle real de permissões (RBAC)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from fastapi import Depends, HTTPException, Request, status

from app import config
from app.db import get_conn


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def create_token(user_id: int, username: str, perfil: str) -> str:
    payload = {
        "uid": user_id,
        "sub": username,
        "role": perfil,
        "exp": int(time.time()) + config.settings.token_ttl_seconds,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    p_enc = _b64url_encode(raw)
    sig = hmac.new(config.settings.secret_key.encode("utf-8"), p_enc.encode("ascii"), hashlib.sha256).digest()
    return f"{p_enc}.{_b64url_encode(sig)}"


def decode_token(token: str) -> dict[str, Any]:
    try:
        p_enc, sig_enc = token.split(".", 1)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token inválido") from exc

    expected = hmac.new(config.settings.secret_key.encode("utf-8"), p_enc.encode("ascii"), hashlib.sha256).digest()
    if not hmac.compare_digest(_b64url_encode(expected), sig_enc):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Assinatura de token inválida")

    try:
        payload = json.loads(_b64url_decode(p_enc).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token corrompido") from exc

    if int(payload.get("exp", 0)) < int(time.time()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sessão expirada. Faça login novamente.")
    return payload


def extract_token_from_request(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    cookie_token = request.cookies.get("rn_token")
    if cookie_token:
        return cookie_token
    query_token = request.query_params.get("token")
    if query_token:
        return query_token
    return None


def load_user_by_id(user_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, username, nome, perfil, ativo FROM usuarios WHERE id = ?",
            (user_id,),
        ).fetchone()
        if not row or not row["ativo"]:
            return None
        perms = [
            r["permissao"]
            for r in conn.execute(
                "SELECT permissao FROM permissoes_usuario WHERE usuario_id = ? ORDER BY permissao",
                (user_id,),
            ).fetchall()
        ]
        return {
            "id": row["id"],
            "username": row["username"],
            "nome": row["nome"],
            "perfil": row["perfil"],
            "permissoes": perms,
        }


def get_current_user(request: Request) -> dict[str, Any]:
    token = extract_token_from_request(request)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Autenticação necessária")
    payload = decode_token(token)
    user = load_user_by_id(int(payload["uid"]))
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Usuário inativo ou inexistente")
    return user


def get_optional_user(request: Request) -> dict[str, Any] | None:
    token = extract_token_from_request(request)
    if not token:
        return None
    try:
        payload = decode_token(token)
        return load_user_by_id(int(payload["uid"]))
    except HTTPException:
        return None


def require_permission(*required: str):
    """Dependency real de RBAC — ADMIN tem acesso total, demais dependem de permissoes_usuario."""

    def _checker(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        if user["perfil"] == "ADMIN":
            return user
        user_perms = set(user.get("permissoes", ()))
        if any(p in user_perms for p in required):
            return user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Sem permissão para esta ação ({', '.join(required)})",
        )

    return _checker
