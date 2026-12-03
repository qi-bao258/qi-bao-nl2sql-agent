/**
 * 登录门禁
 *
 * 无有效登录态时整页显示登录表单；登录后包裹渲染子内容，
 * 并在顶栏展示当前用户与退出入口。
 * 监听 lib/auth 的 unauthorized 事件：任何接口 401 都会切回登录页。
 */
import { LogOut, ShieldCheck } from "lucide-react";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";
import {
  loadAuth,
  login as loginApi,
  logout,
  onUnauthorized,
  type AuthState,
} from "../lib/auth";
import { cn } from "../lib/format";

export function LoginGate({ children }: { children: ReactNode }) {
  const [auth, setAuth] = useState<AuthState | null>(() => loadAuth());

  // 任何接口 401（令牌过期/被吊销）都回到登录页
  useEffect(() => onUnauthorized(() => setAuth(null)), []);

  if (auth) {
    return (
      <AuthContext.Provider value={{ auth, onLogout: () => { logout(); setAuth(null); } }}>
        {children}
      </AuthContext.Provider>
    );
  }
  return <LoginForm onLogin={setAuth} />;
}

/** 登录表单：本地演示环境默认种子账号在「使用说明」中同步提示 */
function LoginForm({ onLogin }: { onLogin: (auth: AuthState) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!username.trim() || !password) {
      setError("请输入用户名和密码");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const auth = await loginApi(username.trim(), password);
      onLogin(auth);
    } catch (e) {
      setError(e instanceof Error ? e.message : "登录失败，请稍后重试");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="grid min-h-dvh place-items-center bg-paper px-4">
      <form
        onSubmit={submit}
        className="w-full max-w-sm rounded-2xl border border-ink/10 bg-white/90 p-8 shadow-sm"
      >
        <div className="mb-6 flex flex-col items-center gap-2">
          <span className="grid h-10 w-10 place-items-center rounded-xl bg-moss/15 text-moss">
            <ShieldCheck className="h-5 w-5" aria-hidden="true" />
          </span>
          <h1 className="text-lg font-semibold text-ink">电商问数助手</h1>
          <p className="text-xs text-ink/50">请登录后开始提问</p>
        </div>

        <label className="mb-1 block text-xs font-medium text-ink/70" htmlFor="login-username">
          用户名
        </label>
        <input
          id="login-username"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          autoComplete="username"
          className="mb-4 w-full rounded-lg border border-ink/15 bg-white px-3 py-2 text-sm text-ink outline-none focus:border-moss/60"
          placeholder="admin"
        />

        <label className="mb-1 block text-xs font-medium text-ink/70" htmlFor="login-password">
          密码
        </label>
        <input
          id="login-password"
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          autoComplete="current-password"
          className="mb-4 w-full rounded-lg border border-ink/15 bg-white px-3 py-2 text-sm text-ink outline-none focus:border-moss/60"
          placeholder="••••••••"
        />

        {error && (
          <p className="mb-4 rounded-lg bg-tomato/10 px-3 py-2 text-xs text-tomato" role="alert">
            {error}
          </p>
        )}

        <button
          type="submit"
          disabled={submitting}
          className="w-full rounded-lg bg-moss px-3 py-2 text-sm font-medium text-white transition hover:bg-moss/90 disabled:opacity-50"
        >
          {submitting ? "登录中…" : "登录"}
        </button>
      </form>
    </div>
  );
}

export type AuthContextValue = { auth: AuthState; onLogout: () => void };

export const AuthContext = createContext<AuthContextValue | null>(null);

/** 顶栏用户徽章：显示当前用户与角色，提供退出入口 */
export function UserBadge({ className }: { className?: string }) {
  const ctx = useContext(AuthContext);
  const handleLogout = useCallback(() => ctx?.onLogout(), [ctx]);
  if (!ctx) return null;
  return (
    <div className={cn("flex items-center gap-2 text-xs text-ink/60", className)}>
      <span className="rounded-full bg-ink/5 px-2 py-1">
        {ctx.auth.username} · {ctx.auth.role === "admin" ? "管理员" : "分析师"}
      </span>
      <button
        type="button"
        onClick={handleLogout}
        aria-label="退出登录"
        title="退出登录"
        className="grid h-7 w-7 place-items-center rounded-full bg-ink/5 text-ink/60 transition hover:bg-tomato/10 hover:text-tomato"
      >
        <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
      </button>
    </div>
  );
}
