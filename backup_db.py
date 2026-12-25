"""Backup online consistente do SQLite (seguro mesmo com sistema aberto)."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from app import config


def realizar_backup(destino_dir: Path | None = None, manter_ultimos: int = 30) -> Path:
    dest_dir = destino_dir or config.settings.backups_dir
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_file = dest_dir / f"rede_nordestina_{stamp}.db"

    src = sqlite3.connect(str(config.settings.db_path))
    dst = sqlite3.connect(str(out_file))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    # Rotação simples dos backups antigos
    arquivos = sorted(dest_dir.glob("rede_nordestina_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    for antigo in arquivos[manter_ultimos:]:
        try:
            antigo.unlink()
        except OSError:
            pass
    return out_file


if __name__ == "__main__":
    path = realizar_backup()
    print(f"Backup criado com sucesso: {path}")
