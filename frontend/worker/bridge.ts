/**
 * Cloudflare Worker：静态资源 + 本地后端桥接
 *
 * 背景：Cloudflare Tunnel 的边缘传输走 7844 端口，在国内部分网络下被拦截
 * （直连与代理节点路径均 TLS EOF）。本桥改用可用的 443 通道：
 *   本地中继（app/scripts/cf_bridge_client.py）主动向本 Worker 的 /ws 发起
 *   WebSocket 出站连接并常驻；所有 /api/* 与 /healthz 的 HTTP 请求被转发到
 *   Durable Object，由 DO 经该 WebSocket 发给本地中继，再由中继调用
 *   localhost:8000 并把响应（含 SSE 流式分块）逐帧回传。
 *
 * 前端与 Worker 同域，无需 CORS、无需重新构建前端。
 * 所有经过桥的请求仍受后端 JWT 门禁与限流约束。
 */

/** 单例 DO：维持与本地中继的唯一 WebSocket，并做请求-响应关联 */
export class BridgeDO {
  ws: WebSocket | null = null;
  pending: Map<string, Pending> = new Map();

  async fetch(request: Request): Promise<Response> {
    const url = new URL(request.url);

    if (url.pathname === "/ws") {
      const pair = new WebSocketPair();
      const server = pair[1];
      this.ws = server;
      server.accept();
      server.addEventListener("message", (evt) => {
        try {
          const frame = JSON.parse(evt.data as string) as Frame;
          const p = this.pending.get(frame.id);
          if (p) p.push(frame);
        } catch {
          // 忽略无法解析的帧
        }
      });
      server.addEventListener("close", () => this.onWsDown());
      server.addEventListener("error", () => this.onWsDown());
      return new Response(null, { status: 101, webSocket: pair[0] });
    }

    if (!this.ws || this.ws.readyState !== 1) {
      return json(
        { detail: "后端桥接未连接：请在本机启动 app/scripts/cf_bridge_client.py" },
        503,
      );
    }

    const id = crypto.randomUUID();
    const bodyBuf = request.body ? new Uint8Array(await request.arrayBuffer()) : null;
    const reqFrame: ReqFrame = {
      id,
      method: request.method,
      path: url.pathname + url.search,
      headers: Object.fromEntries(request.headers),
      bodyB64: bodyBuf ? bytesToB64(bodyBuf) : null,
    };

    const p = new Pending();
    this.pending.set(id, p);
    this.ws.send(JSON.stringify(reqFrame));

    let first: Frame;
    try {
      first = await p.next(50_000);
    } catch {
      this.pending.delete(id);
      return json({ detail: "本地后端响应超时或连接中断" }, 504);
    }

    const headers = new Headers(first.headers || {});
    // 流式回传会改变分块，这两个头交给 Workers 运行时重算
    headers.delete("content-length");
    headers.delete("transfer-encoding");

    const stream = new ReadableStream<Uint8Array>({
      start: async (controller) => {
        if (first.chunkB64) controller.enqueue(b64ToBytes(first.chunkB64));
        if (first.done) {
          controller.close();
          this.pending.delete(id);
          return;
        }
        try {
          for (;;) {
            const frame = await p.next(180_000);
            if (frame.chunkB64) controller.enqueue(b64ToBytes(frame.chunkB64));
            if (frame.done) break;
          }
        } catch {
          controller.close();
        } finally {
          this.pending.delete(id);
        }
      },
    });

    return new Response(stream, { status: first.status ?? 502, headers });
  }

  onWsDown() {
    this.ws = null;
    for (const p of this.pending.values()) p.fail("本地中继连接中断");
    this.pending.clear();
  }
}

interface Frame {
  id: string;
  status?: number;
  headers?: Record<string, string>;
  chunkB64?: string | null;
  done?: boolean;
}

interface ReqFrame {
  id: string;
  method: string;
  path: string;
  headers: Record<string, string>;
  bodyB64: string | null;
}

/** 一条进行中请求的帧队列：next() 等待下一帧，fail() 唤醒等待者 */
class Pending {
  private frames: Frame[] = [];
  private waiters: Array<{
    resolve: (f: Frame) => void;
    reject: (e: Error) => void;
    timer: ReturnType<typeof setTimeout>;
  }> = [];
  private error: Error | null = null;

  push(frame: Frame) {
    const w = this.waiters.shift();
    if (w) {
      clearTimeout(w.timer);
      w.resolve(frame);
    } else {
      this.frames.push(frame);
    }
  }

  fail(message: string) {
    this.error = new Error(message);
    for (const w of this.waiters.splice(0)) {
      clearTimeout(w.timer);
      w.reject(this.error);
    }
  }

  next(timeoutMs: number): Promise<Frame> {
    const f = this.frames.shift();
    if (f) return Promise.resolve(f);
    if (this.error) return Promise.reject(this.error);
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("frame timeout")), timeoutMs);
      this.waiters.push({ resolve, reject, timer });
    });
  }
}

function json(obj: unknown, status: number): Response {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

function bytesToB64(bytes: Uint8Array): string {
  let out = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    out += String.fromCharCode(...bytes.subarray(i, i + step));
  }
  return btoa(out);
}

function b64ToBytes(b64: string): Uint8Array {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export default {
  async fetch(request: Request, env: any): Promise<Response> {
    const url = new URL(request.url);
    // 仅 API 与桥接通道进本地后端；其余全部走静态资源（SPA 回退）
    if (url.pathname.startsWith("/api/") || url.pathname === "/healthz" || url.pathname === "/ws") {
      const stub = (env.BRIDGE as any).get((env.BRIDGE as any).idFromName("singleton"));
      return stub.fetch(request);
    }
    return (env.ASSETS as any).fetch(request);
  },
};
