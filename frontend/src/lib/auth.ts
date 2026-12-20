/**
 * 认证客户端
 *
 * 与后端 /api/auth/* 配套：登录换 JWT、令牌存储、请求头注入、401 全局处理。
 * 令牌存 localStorage（同源 XSS 风险由后端短有效期 + 审计兜底，最小方案不做 in-memory 刷新）。
 */

export const API_BASE_URL = import.meta.env.VITE_API_BASE_URL?.replace(/\/$/, "") ?? "";
const AUTH_STORAGE_KEY = "shopkeeper_auth";
const UNAUTHORIZED_EVENT = "shopkeeper:unauthorized";

export type AuthState = {
  token: string;
  accountId: string;
  username: string;
  role: string;
};

export class UnauthorizedError extends Error {
  constructor() {
    super("登录状态无效或已过期");
    this.name = "UnauthorizedError";
  }
}

export function loadAuth(): AuthState | null {
  try {
    const raw = localStorage.getItem(AUTH_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as AuthState;
    return parsed.token && parsed.accountId ? parsed : null;
  } catch {
    return null;
  }
}

export function storeAuth(auth: AuthState): void {
  localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify(auth));
}

export function clearAuth(): void {
  localStorage.removeItem(AUTH_STORAGE_KEY);
}

/** 401 时的统一出口：清登录态并广播事件，LoginGate 负责切回登录页 */
export function handleUnauthorized(): never {
  clearAuth();
  window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  throw new UnauthorizedError();
}

/** 请求头注入：带令牌时自动附加 Authorization */
export function authHeaders(): Record<string, string> {
  const auth = loadAuth();
  return auth ? { Authorization: `Bearer ${auth.token}` } : {};
}

/** 订阅登录态失效事件（App 挂载时注册一次） */
export function onUnauthorized(handler: () => void): () => void {
  window.addEventListener(UNAUTHORIZED_EVENT, handler);
  return () => window.removeEventListener(UNAUTHORIZED_EVENT, handler);
}

/** 用户名密码登录；401/403 统一转为可展示的中文错误 */
export async function login(
  username: string,
  password: string,
  register = false,
): Promise<AuthState> {
  const response = await fetch(API_BASE_URL + (register ? "/api/auth/register" : "/api/auth/login"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });

  if (response.status === 401) {
    throw new Error("用户名或密码错误");
  }
  if (response.status === 429) {
    throw new Error("尝试过于频繁，请稍后再试");
  }
  if (!response.ok) {
    throw new Error(await errorDetail(response));
  }

  const data = (await response.json()) as {
    access_token: string;
    account_id: string;
    history_id?: string | null;
    username: string;
    role: string;
  };
  const auth: AuthState = {
    token: data.access_token,
    accountId: data.history_id ?? data.account_id,
    username: data.username,
    role: data.role,
  };
  storeAuth(auth);
  return auth;
}

/** 退出登录：本地清除即可（JWT 无服务端会话，过期自动失效） */
export function logout(): void {
  clearAuth();
  window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
}

export async function errorDetail(response: Response) {
  const body = await response.json().catch(() => null);
  return typeof body?.detail === "string" ? body.detail : "请求失败，HTTP " + response.status;
}

export type ModelSettings = { url: string; model: string; fast: string; key: string };

export function modelHeaders(settings?: ModelSettings): Record<string, string> {
  return settings ? {
    "X-Model-URL": settings.url, "X-Model-Name": settings.model,
    "X-Model-Fast": settings.fast, "X-Model-Key": settings.key,
  } : {};
}

export async function accountRequest(path: string, init: RequestInit = {}) {
  const response = await fetch(API_BASE_URL + path, {
    ...init, redirect: "error", headers: { ...authHeaders(), ...init.headers },
  });
  if (response.status === 401) handleUnauthorized();
  if (!response.ok) throw new Error(await errorDetail(response));
  return response.json();
}
