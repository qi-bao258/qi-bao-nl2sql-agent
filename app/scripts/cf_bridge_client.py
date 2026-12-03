# -*- coding: utf-8 -*-
"""Cloudflare Worker 桥接本地中继

与 frontend/worker/bridge.ts 配对：主动向 Worker 的 /ws 发起 WebSocket 出站
连接（443 端口，无需公网入站），把 Worker 转来的 HTTP 请求调用本机后端，
响应（含 SSE 流式分块）逐帧回传。

用法：
    uv run python app/scripts/cf_bridge_client.py wss://nl2sql-agent-xxxx.workers.dev/ws
    # 或设置环境变量 BRIDGE_WORKER_URL；可选 BRIDGE_BACKEND，默认 http://localhost:8000

保持进程常驻；断线自动重连（5 秒间隔）。
"""

import asyncio
import base64
import json
import os
import sys

import httpx

try:
    import websockets
except ImportError:
    print("缺少依赖：uv pip install websockets")
    sys.exit(1)

BACKEND = os.environ.get("BRIDGE_BACKEND", "http://localhost:8000")
RETRY_SECONDS = 5

# 不透传给本机后端的逐跳头
SKIP_HEADERS = {"host", "content-length", "connection", "accept-encoding"}


async def handle_request(ws, req: dict) -> None:
    """处理单条转发请求：调用本机后端并分块回传"""
    rid = req["id"]
    headers = {
        k: v
        for k, v in (req.get("headers") or {}).items()
        if k.lower() not in SKIP_HEADERS
    }
    body = base64.b64decode(req["bodyB64"]) if req.get("bodyB64") else None

    try:
        async with httpx.AsyncClient(base_url=BACKEND, timeout=None) as client:
            async with client.stream(
                req["method"], req["path"], headers=headers, content=body
            ) as resp:
                async for chunk in resp.aiter_bytes(65536):
                    await ws.send(
                        json.dumps(
                            {
                                "id": rid,
                                "status": resp.status_code,
                                "headers": dict(resp.headers),
                                "chunkB64": base64.b64encode(chunk).decode(),
                                "done": False,
                            }
                        )
                    )
                await ws.send(
                    json.dumps(
                        {
                            "id": rid,
                            "status": resp.status_code,
                            "headers": {},
                            "chunkB64": None,
                            "done": True,
                        }
                    )
                )
    except Exception as exc:  # 本机后端不可达等
        detail = json.dumps({"detail": f"本地后端错误: {exc}"}, ensure_ascii=False)
        await ws.send(
            json.dumps(
                {
                    "id": rid,
                    "status": 502,
                    "headers": {"content-type": "application/json; charset=utf-8"},
                    "chunkB64": base64.b64encode(detail.encode()).decode(),
                    "done": True,
                }
            )
        )


async def serve(ws) -> None:
    """接收 Worker 转来的请求帧，每条开独立任务（支持并发与 SSE 流式）"""
    tasks: set[asyncio.Task] = set()
    try:
        async for raw in ws:
            req = json.loads(raw)
            task = asyncio.create_task(handle_request(ws, req))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
    finally:
        for t in tasks:
            t.cancel()


async def main() -> None:
    worker = os.environ.get("BRIDGE_WORKER_URL") or (sys.argv[1] if len(sys.argv) > 1 else "")
    if not worker:
        print("用法：uv run python app/scripts/cf_bridge_client.py wss://<workers域名>/ws")
        sys.exit(1)
    if worker.startswith("https://"):
        worker = worker.replace("https://", "wss://")
    if not worker.endswith("/ws"):
        worker = worker.rstrip("/") + "/ws"

    retries = 0
    while True:
        try:
            async with websockets.connect(worker, max_size=None, ping_interval=20) as ws:
                print(f"桥接已连接：{worker} -> {BACKEND}")
                retries = 0
                await serve(ws)
        except Exception as exc:
            retries += 1
            print(f"连接中断（{type(exc).__name__}: {exc}），{RETRY_SECONDS} 秒后重连（第 {retries} 次）")
            await asyncio.sleep(RETRY_SECONDS)


if __name__ == "__main__":
    asyncio.run(main())
