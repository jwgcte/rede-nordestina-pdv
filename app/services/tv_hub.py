"""Hub de eventos em tempo real (WebSocket PDV/KDS + SSE TV Corporativa).

Projetado para single-worker (--workers 1) com entrega segura e heartbeat automático.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import WebSocket


class RealtimeHub:
    def __init__(self) -> None:
        self._ws_clients: set[WebSocket] = set()
        self._sse_clients: dict[int, asyncio.Queue[str]] = {}
        self._sse_seq = 0
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self) -> None:
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

    # --- WebSocket (Garçom, Cozinha KDS, Caixa, Estoque) ---
    async def connect_ws(self, ws: WebSocket) -> None:
        await ws.accept()
        self._ws_clients.add(ws)

    def disconnect_ws(self, ws: WebSocket) -> None:
        self._ws_clients.discard(ws)

    async def broadcast_ws(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        if not self._ws_clients:
            return
        message = json.dumps({"tipo": event_type, "dados": payload or {}}, ensure_ascii=False)
        dead: list[WebSocket] = []
        for ws in list(self._ws_clients):
            try:
                await ws.send_text(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._ws_clients.discard(ws)

    # --- SSE (TV Corporativa) ---
    def subscribe_sse(self) -> tuple[int, asyncio.Queue[str]]:
        self._sse_seq += 1
        cid = self._sse_seq
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=100)
        self._sse_clients[cid] = q
        return cid, q

    def unsubscribe_sse(self, cid: int) -> None:
        self._sse_clients.pop(cid, None)

    async def broadcast_tv(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        if not self._sse_clients:
            return
        data = json.dumps(payload or {}, ensure_ascii=False)
        frame = f"event: {event_type}\ndata: {data}\n\n"
        dead: list[int] = []
        for cid, q in list(self._sse_clients.items()):
            try:
                q.put_nowait(frame)
            except asyncio.QueueFull:
                dead.append(cid)
        for cid in dead:
            self._sse_clients.pop(cid, None)

    def emit_sync(self, event_type: str, payload: dict[str, Any] | None = None, *, tv: bool = False) -> None:
        """Dispara eventos a partir de handlers síncronos com segurança."""
        if self._loop is None or self._loop.is_closed():
            return
        try:
            self._loop.call_soon_threadsafe(
                lambda: asyncio.create_task(self.broadcast_ws(event_type, payload))
            )
            if tv:
                self._loop.call_soon_threadsafe(
                    lambda: asyncio.create_task(self.broadcast_tv(event_type, payload))
                )
        except RuntimeError:
            pass

    @property
    def ws_count(self) -> int:
        return len(self._ws_clients)

    @property
    def tv_subscribers_count(self) -> int:
        return len(self._sse_clients)


hub = RealtimeHub()
