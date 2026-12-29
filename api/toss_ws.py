import json
import asyncio
import logging
import websockets
from config import TOSS_WS_URL

logger = logging.getLogger(__name__)


class TossWebSocket:
    """토스증권 WebSocket 실시간 시세."""

    def __init__(self, token: str):
        self._token = token
        self._ws = None
        self._callbacks: dict[str, list] = {}
        self._running = False

    async def connect(self):
        self._ws = await websockets.connect(
            TOSS_WS_URL,
            additional_headers={"Authorization": f"Bearer {self._token}"},
        )
        self._running = True
        logger.info("WebSocket connected")

    async def subscribe_trades(self, symbols: list[str]):
        msg = [{"type": "trade:us", "codes": symbols}]
        await self._ws.send(json.dumps(msg))
        logger.info("Subscribed to trades: %s", symbols[:5])

    async def subscribe_orderbook(self, symbols: list[str]):
        msg = [{"type": "orderbook:us", "codes": symbols}]
        await self._ws.send(json.dumps(msg))

    async def subscribe_orders(self, account_seq: str):
        msg = [{"type": "personal:order", "codes": [account_seq]}]
        await self._ws.send(json.dumps(msg))

    def on(self, event_type: str, callback):
        self._callbacks.setdefault(event_type, []).append(callback)

    async def _ping_loop(self):
        while self._running:
            try:
                await self._ws.ping()
                await asyncio.sleep(30)
            except Exception:
                break

    async def listen(self):
        ping_task = asyncio.create_task(self._ping_loop())
        try:
            async for raw in self._ws:
                try:
                    data = json.loads(raw)
                    frame_type = data.get("type", "")
                    topic = data.get("topic", "")
                    for cb in self._callbacks.get(frame_type, []):
                        await cb(data)
                    for cb in self._callbacks.get(topic, []):
                        await cb(data)
                    for cb in self._callbacks.get("*", []):
                        await cb(data)
                except json.JSONDecodeError:
                    continue
        finally:
            self._running = False
            ping_task.cancel()

    async def close(self):
        self._running = False
        if self._ws:
            await self._ws.close()
