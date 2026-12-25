"""Worker fiscal opcional para processar a fila NFC-e em background (modo STUB ou futuro ACBr/API)."""

from __future__ import annotations

import logging
import time

from app.db import get_conn, init_db
from app.services.fiscal import processar_fila_stub

logging.basicConfig(level=logging.INFO, format="%(asctime)s [FISCAL] %(message)s")
log = logging.getLogger("fiscal_worker")


def run_once() -> int:
    with get_conn() as conn:
        res = processar_fila_stub(conn)
    if res:
        log.info("Processados %d documento(s) fiscal(is).", len(res))
    return len(res)


def main(intervalo_seg: int = 15) -> None:
    init_db()
    log.info("Worker fiscal iniciado (intervalo %ds).", intervalo_seg)
    while True:
        try:
            run_once()
        except Exception:
            log.exception("Erro ao processar fila fiscal")
        time.sleep(intervalo_seg)


if __name__ == "__main__":
    main()
