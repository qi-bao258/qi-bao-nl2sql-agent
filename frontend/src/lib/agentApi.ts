/**
 * 智能体接口客户端
 * 封装后端 /api/query SSE 流式接口与 /api/collect 知识库更新接口
 *
 * 2026-12-02 认证改造：静态 X-API-Key 换成 JWT Bearer 令牌（见 lib/auth.ts），
 * 任何接口返回 401 时统一清登录态并广播事件，由 LoginGate 切回登录页。
 */
import type { AgentEvent } from "../types/agent";
import { authHeaders, handleUnauthorized } from "./auth";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL?.replace(/\/$/, "") ?? "";

type QueryOptions = {
  signal?: AbortSignal;
  onEvent: (event: AgentEvent) => void;
};

/** 知识库更新作业状态（后端 CollectService 状态机快照） */
export type CollectJobState = {
  status: "idle" | "running" | "success" | "failed";
  started_at: string | null;
  finished_at: string | null;
  stages: {
    collect?: {
      fetched?: number;
      resumed_from_manifest?: number;
      skipped_robots?: number;
      skipped_other?: number;
      skipped_source_disabled?: number;
      circuit_breaked?: string[];
      by_domain?: Record<string, { fetched: number; resumed: number; skipped: number }>;
      source_health?: Record<string, string>;
      warnings?: string[];
    };
    pipeline?: {
      total?: number;
      merged?: number;
      near_merged?: number;
      active?: number;
      excluded?: number;
      pending?: number;
      unchanged?: number;
      deactivated?: string[];
      review?: string[];
    };
  };
  error: string | null;
};

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: {
      ...(init?.body ? { "Content-Type": "application/json" } : {}),
      ...authHeaders(),
      ...init?.headers,
    },
  });
  if (response.status === 401) {
    handleUnauthorized();
  }
  if (!response.ok) {
    throw new Error(`接口请求失败：HTTP ${response.status}`);
  }
  return (await response.json()) as T;
}

/** 触发知识库更新作业；409 表示已有作业在运行，此时直接返回其状态 */
export async function triggerCollect(): Promise<CollectJobState> {
  const response = await fetch(`${API_BASE_URL}/api/collect`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...authHeaders(),
    },
  });
  if (response.status === 401) {
    handleUnauthorized();
  }
  if (response.ok || response.status === 409) {
    return (await response.json()) as CollectJobState;
  }
  throw new Error(`触发失败：HTTP ${response.status}`);
}

/** 轮询知识库更新作业状态 */
export function fetchCollectStatus(): Promise<CollectJobState> {
  return requestJson<CollectJobState>(`${API_BASE_URL}/api/collect/status`);
}

/** 商品知识库单条记录（只读展示用） */
export type ProductRecord = {
  id: string;
  name: string;
  brand: string;
  category: string;
  status: string;
  price_range: { min?: number; max?: number; currency?: string };
  attributes: Record<string, string>;
  aliases: string[];
  review_summary: string;
  source_domain: string;
  source_url: string;
  updated_at: string;
};

/** GET /api/products 响应：知识库当前商品数据总览 */
export type ProductsResponse = {
  total: number;
  limit: number;
  products: ProductRecord[];
};

/** 拉取知识库当前商品数据（只读，最近更新优先） */
export function fetchProducts(): Promise<ProductsResponse> {
  return requestJson<ProductsResponse>(`${API_BASE_URL}/api/products`);
}

/** 数仓单表行数概览 */
export type DwTableStat = {
  name: string;
  rows: number;
};

/** 数仓商品维度样例行 */
export type DwProductSample = {
  product_id: string;
  product_name: string;
  category: string;
  brand: string;
};

/** GET /api/dw/overview 响应：数仓各表行数 + 商品维度样例 */
export type DwOverviewResponse = {
  tables: DwTableStat[];
  products: DwProductSample[];
};

/** 拉取数仓数据概览（按登录角色走对应 schema，analyst 自动脱敏） */
export function fetchDwOverview(): Promise<DwOverviewResponse> {
  return requestJson<DwOverviewResponse>(`${API_BASE_URL}/api/dw/overview`);
}

/** 单条导入问题定位：行号（文件物理行号）/ 字段 / 原值 / 原因 */
export type ImportIssue = {
  row?: number | null;
  field?: string | null;
  value?: string | null;
  message: string;
};

/** 导入成功响应 */
export type ImportSuccessResponse = {
  success: true;
  batch_id: string;
  target: string;
  file_name: string;
  total_rows: number;
  inserted_rows: number;
  ignored_headers: string[];
  duration_ms: number;
};

/** 导入被拒绝响应（严格全有或全无：未写入任何数据） */
export type ImportRejectedError = Error & {
  issues: ImportIssue[];
  totalRows: number;
  batchId: string;
};

/** 上传业务导出文件并导入数仓（仅 admin）；422 时抛出带问题明细的 ImportRejectedError */
export async function importDwData(target: string, file: File): Promise<ImportSuccessResponse> {
  const form = new FormData();
  form.append("file", file);
  const response = await fetch(`${API_BASE_URL}/api/import/${target}`, {
    method: "POST",
    headers: { ...authHeaders() },
    body: form,
  });
  if (response.status === 401) {
    handleUnauthorized();
  }
  if (response.ok) {
    return (await response.json()) as ImportSuccessResponse;
  }

  // 422：整批被拒绝，后端返回带行号定位的问题列表；403：非 admin；400/413/404：文件或目标不合法
  let message = `导入失败：HTTP ${response.status}`;
  let issues: ImportIssue[] = [];
  let totalRows = 0;
  let batchId = "";
  try {
    const payload = (await response.json()) as {
      detail:
        | string
        | {
            message?: string;
            batch_id?: string;
            total_rows?: number;
            issues?: ImportIssue[];
          };
    };
    if (typeof payload.detail === "string") {
      message = payload.detail;
    } else if (payload.detail) {
      message = payload.detail.message ?? message;
      issues = payload.detail.issues ?? [];
      totalRows = payload.detail.total_rows ?? 0;
      batchId = payload.detail.batch_id ?? "";
    }
  } catch {
    // 响应体不是 JSON 时保留默认错误消息
  }
  const error = new Error(message) as ImportRejectedError;
  error.issues = issues;
  error.totalRows = totalRows;
  error.batchId = batchId;
  throw error;
}

/** 导入日志单条记录 */
export type ImportLogRecord = {
  id: number;
  batch_id: string;
  target_table: string;
  file_name: string;
  file_hash: string;
  total_rows: number;
  inserted_rows: number;
  success: boolean;
  error_count: number;
  error_summary: string | null;
  operator: string;
  duration_ms: number;
  created_at: string;
};

/** 拉取最近导入日志（仅 admin） */
export function fetchImportLogs(limit = 20): Promise<{ logs: ImportLogRecord[] }> {
  return requestJson<{ logs: ImportLogRecord[] }>(
    `${API_BASE_URL}/api/import/logs?limit=${limit}`,
  );
}

export async function streamQuery(query: string, options: QueryOptions & { threadId: string }) {
  const response = await fetch(`${API_BASE_URL}/api/query`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      // JWT Bearer 令牌：登录后自动携带，401 由统一出口处理
      ...authHeaders(),
    },
    // threadId 决定后端多轮记忆归属：同一会话延续，新会话由调用方生成新值
    body: JSON.stringify({ query, thread_id: options.threadId }),
    signal: options.signal,
  });

  if (response.status === 401) {
    handleUnauthorized();
  }
  if (!response.ok) {
    throw new Error(`接口请求失败：HTTP ${response.status}`);
  }

  if (!response.body) {
    throw new Error("浏览器未返回可读取的流式响应。");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    const chunks = buffer.split(/\n\n/);
    buffer = chunks.pop() ?? "";

    for (const chunk of chunks) {
      const event = parseSseChunk(chunk);
      if (event) {
        options.onEvent(event);
      }
    }
  }

  buffer += decoder.decode();
  const tail = parseSseChunk(buffer);
  if (tail) {
    options.onEvent(tail);
  }
}

function parseSseChunk(chunk: string): AgentEvent | null {
  const payload = chunk
    .split("\n")
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.replace(/^data:\s?/, ""))
    .join("\n")
    .trim();

  if (!payload) return null;

  try {
    return JSON.parse(payload) as AgentEvent;
  } catch {
    return {
      type: "error",
      message: `无法解析后端事件：${payload}`,
    };
  }
}
