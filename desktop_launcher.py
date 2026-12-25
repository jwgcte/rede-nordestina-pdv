"""Launcher desktop seguro para Windows/Linux (PyInstaller-ready).

- Evita erro de 'porta em uso': se já estiver rodando, só abre a janela do sistema.
- Redireciona logs para arquivo (compatível com --noconsole no Windows).
- Abre em modo janela dedicada (Edge/Chrome --app=...) com fallback para navegador padrão.
"""

from __future__ import annotations

import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from app import config


def _setup_logging() -> Path:
    log_file = config.settings.logs_dir / "server.log"
    handlers: list[logging.Handler] = [logging.FileHandler(log_file, encoding="utf-8")]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    return log_file


def _is_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _is_our_app(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1.0) as resp:
            return resp.status == 200 and b"Rede Nordestina" in resp.read()
    except Exception:
        return False


def _choose_port(preferred: int) -> tuple[int, bool]:
    """Retorna (porta, ja_estava_rodando)."""
    if _is_port_open(preferred):
        if _is_our_app(preferred):
            return preferred, True
        for p in range(preferred + 1, preferred + 20):
            if not _is_port_open(p):
                return p, False
    return preferred, False


def _open_app_window(url: str) -> None:
    if sys.platform == "win32":
        candidates = [
            shutil.which("msedge"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            shutil.which("chrome"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        ]
        for exe in candidates:
            if exe and Path(exe).exists():
                try:
                    subprocess.Popen(
                        [exe, f"--app={url}", "--start-maximized"],
                        close_fds=True,
                    )
                    return
                except OSError:
                    continue
    webbrowser.open(url)


def _show_error(title: str, message: str) -> None:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
            return
        except Exception:
            pass
    print(f"{title}: {message}", file=sys.stderr)


def main() -> None:
    log_file = _setup_logging()
    logger = logging.getLogger("launcher")
    try:
        # Garante modo não-interativo no PyInstaller --noconsole
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        if sys.stderr is None:
            sys.stderr = open(log_file, "a", encoding="utf-8")

        port, already_running = _choose_port(config.settings.port)
        url = f"http://127.0.0.1:{port}"

        if already_running:
            logger.info("Servidor já está ativo em %s; abrindo janela.", url)
            _open_app_window(url)
            return

        os.environ["PDV_PORT"] = str(port)
        config.reload_settings()

        import uvicorn
        from app.main import app as fastapi_app

        logger.info("Iniciando Rede Nordestina PDV em %s:%d (dados: %s)", config.settings.host, port, config.settings.data_dir)
        uv_cfg = uvicorn.Config(
            fastapi_app,
            host=config.settings.host,
            port=port,
            workers=1,
            log_config=None,
            access_log=False,
        )
        server = uvicorn.Server(uv_cfg)

        def _wait_and_open() -> None:
            for _ in range(60):
                if _is_our_app(port):
                    _open_app_window(url)
                    return
                time.sleep(0.25)
            _open_app_window(url)

        opener = threading.Thread(target=_wait_and_open, daemon=True)
        opener.start()
        server.run()
    except Exception as exc:
        logger.exception("Erro fatal ao iniciar Rede Nordestina PDV")
        _show_error(
            "Rede Nordestina PDV — Erro ao iniciar",
            f"Não foi possível iniciar o sistema.\n\nDetalhes: {exc}\n\nLog salvo em:\n{log_file}",
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
