"""Configurações e caminhos seguros (compatível com dev, Linux e PyInstaller Windows)."""

from __future__ import annotations

import os
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_bundle_root() -> Path:
    """Diretório onde templates/static residem (PyInstaller _MEIPASS ou raiz do projeto)."""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent.parent


def get_default_data_dir() -> Path:
    """Diretório persistente de dados (separado da pasta de instalação)."""
    env_dir = os.environ.get("PDV_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    if sys.platform == "win32":
        program_data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        return Path(program_data) / "RedeNordestina"

    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return Path(xdg) / "rede-nordestina"
    return Path.home() / ".local" / "share" / "rede-nordestina"


def _load_or_create_secret(data_dir: Path) -> str:
    env_secret = os.environ.get("PDV_SECRET_KEY")
    if env_secret and len(env_secret) >= 16:
        return env_secret
    key_file = data_dir / "secret.key"
    if key_file.exists():
        content = key_file.read_text(encoding="utf-8").strip()
        if len(content) >= 32:
            return content
    new_key = secrets.token_hex(32)
    key_file.write_text(new_key, encoding="utf-8")
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    return new_key


@dataclass(frozen=True)
class Settings:
    bundle_root: Path
    templates_dir: Path
    static_dir: Path
    data_dir: Path
    db_path: Path
    media_produtos_dir: Path
    media_tv_dir: Path
    backups_dir: Path
    logs_dir: Path
    fiscal_xml_dir: Path
    fiscal_sent_dir: Path
    host: str
    port: int
    secret_key: str
    token_ttl_seconds: int
    tv_lan_only: bool
    max_upload_bytes: int
    cors_origins: tuple[str, ...]


def load_settings() -> Settings:
    bundle_root = get_bundle_root()
    app_dir = bundle_root / "app"
    data_dir = get_default_data_dir()

    db_dir = data_dir / "data"
    media_produtos_dir = data_dir / "media" / "produtos"
    media_tv_dir = data_dir / "media" / "tv"
    backups_dir = data_dir / "backups"
    logs_dir = data_dir / "logs"
    fiscal_xml_dir = data_dir / "fiscal" / "xml"
    fiscal_sent_dir = data_dir / "fiscal" / "enviados"

    for d in (
        data_dir,
        db_dir,
        media_produtos_dir,
        media_tv_dir,
        backups_dir,
        logs_dir,
        fiscal_xml_dir,
        fiscal_sent_dir,
    ):
        d.mkdir(parents=True, exist_ok=True)

    db_path = Path(os.environ.get("PDV_DB_PATH", str(db_dir / "rede_nordestina.db")))
    host = os.environ.get("PDV_HOST", "0.0.0.0")
    port = int(os.environ.get("PDV_PORT", "8080"))
    token_ttl = int(os.environ.get("PDV_TOKEN_TTL_SECONDS", str(12 * 3600)))
    tv_lan_only = os.environ.get("PDV_TV_LAN_ONLY", "0").lower() in ("1", "true", "sim")
    max_upload_mb = int(os.environ.get("PDV_MAX_UPLOAD_MB", "50"))
    raw_cors = os.environ.get("PDV_CORS_ORIGINS", "")
    cors_origins = tuple(o.strip() for o in raw_cors.split(",") if o.strip())

    return Settings(
        bundle_root=bundle_root,
        templates_dir=app_dir / "templates",
        static_dir=app_dir / "static",
        data_dir=data_dir,
        db_path=db_path,
        media_produtos_dir=media_produtos_dir,
        media_tv_dir=media_tv_dir,
        backups_dir=backups_dir,
        logs_dir=logs_dir,
        fiscal_xml_dir=fiscal_xml_dir,
        fiscal_sent_dir=fiscal_sent_dir,
        host=host,
        port=port,
        secret_key=_load_or_create_secret(data_dir),
        token_ttl_seconds=token_ttl,
        tv_lan_only=tv_lan_only,
        max_upload_bytes=max_upload_mb * 1024 * 1024,
        cors_origins=cors_origins,
    )


settings = load_settings()


def reload_settings() -> Settings:
    """Recarrega configurações (útil em testes)."""
    global settings
    settings = load_settings()
    return settings
