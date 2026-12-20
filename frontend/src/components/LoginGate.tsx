/**
 * 登录门禁
 *
 * 无有效登录态时整页显示登录表单；登录后包裹渲染子内容，
 * 并在顶栏展示当前用户与退出入口。
 * 监听 lib/auth 的 unauthorized 事件：任何接口 401 都会切回登录页。
 */
import { PasswordDialog } from "./PasswordDialog";
import { MarketArt } from "./MarketArt";
import { LogOut, Store, Eye, EyeOff } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { API_BASE_URL, loadAuth, login as loginApi, logout, onUnauthorized, type AuthState } from "../lib/auth";
import { cn } from "../lib/format";

export function LoginGate({ children }: { children: ReactNode }) {
    const [changed, setChanged] = useState(false);
    const [auth, setAuth] = useState<AuthState | null>(() => loadAuth());

    // 任何接口 401（令牌过期/被吊销）都回到登录页
    useEffect(() => onUnauthorized(() => setAuth(null)), []);

    // 其他设备删除账号后，重新打开工作台时不再展示旧的本地会话。
    useEffect(() => {
        if (!auth) return;
        const controller = new AbortController();
        fetch(API_BASE_URL + "/api/auth/me", {
            headers: { Authorization: "Bearer " + auth.token }, signal: controller.signal,
        }).then(r => {
            if (r.status === 401 && loadAuth()?.token === auth.token) logout();
        }).catch(() => { /* 网络暂时不可用时保留登录态 */ });
        return () => controller.abort();
    }, [auth?.token]);

    // 其他标签页切换账号时，同步重建当前会话视图。
    useEffect(() => {
        const syncAuth = () => setAuth(loadAuth());
        window.addEventListener("storage", syncAuth);
        return () => window.removeEventListener("storage", syncAuth);
    }, []);

    if (auth) {
        return (
            <AuthContext.Provider
                value={{
                    auth,
                    onLogout: (passwordChanged = false) => {
                        setChanged(passwordChanged);
                        logout();
                        setAuth(null);
                    },
                }}
            >
                {children}
            </AuthContext.Provider>
        );
    }
    return <LoginForm changed={changed} onLogin={value => { setChanged(false); setAuth(value); }} />;
}

/** 登录页不展示默认凭据。 */
function LoginForm({ onLogin, changed }: { changed: boolean; onLogin: (auth: AuthState) => void }) {
    const [register, setRegister] = useState(false);
    const [enabled, setEnabled] = useState(false);
    const [confirm, setConfirm] = useState("");
    useEffect(() => {
        fetch(API_BASE_URL + "/api/auth/options").then(r => r.json())
            .then(data => setEnabled(data.registration === true)).catch(() => setEnabled(false));
    }, []);
    const [username, setUsername] = useState("");
    const [visible, setVisible] = useState(false);
    const [password, setPassword] = useState("");
    const [error, setError] = useState<string | null>(null);
    const [submitting, setSubmitting] = useState(false);

    const submit = async (event: React.FormEvent) => {
        event.preventDefault();
        if (!username.trim() || !password) {
            setError("请输入用户名和密码");
            return;
        }
        if (register && password !== confirm) return setError("两次输入的密码不一致");
        setSubmitting(true);
        setError(null);
        try {
            const auth = await loginApi(username.trim(), password, register);
            onLogin(auth);
        } catch (e) {
            setError(e instanceof Error ? e.message : "登录失败，请稍后重试");
        } finally {
            setSubmitting(false);
        }
    };

    return (
        <div className="login-page">
            <main className="login-box">
                <section>
                    <div className="brand">
                        <span className="brand-icon">
                            <Store size={21} />
                        </span>
                        电商问数
                    </div>
                    <h2>
                        从一个问题，
                        <br />
                        看清店铺表现。
                    </h2>
                    <p>查询销售趋势、比较渠道表现、追踪退款变化。</p>
                    <MarketArt />
                </section>
                <form onSubmit={submit} className="login-form">
                    <h1>{register ? "创建分析师账号" : "登录工作台"}</h1>
                    {changed && !register && <p role="status" className="text-emerald-700">密码已修改，请使用新密码登录。</p>}
                    <p className="mb-5">{register ? "注册后可查询脱敏数据，无法导入订单" : "使用工作台账号登录"}</p>
                    <label className="mb-1 block text-xs font-medium text-ink/70" htmlFor="login-username">
                        用户名
                    </label>
                    <input
                        id="login-username"
                        value={username}
                        onChange={(e) => setUsername(e.target.value)}
                        autoComplete="username"
                        className="mb-4 w-full rounded-lg border border-ink/15 bg-white px-3 py-2 text-sm text-ink outline-none focus:border-moss/60"
                        placeholder={register ? "3–32 位中英文、数字、_ 或 -" : "请输入用户名"}
                    />

                    <label className="mb-1 block text-xs font-medium text-ink/70" htmlFor="login-password">
                        密码
                    </label>
                    <div className="relative mb-4">
                        <input
                            id="login-password"
                            type={visible ? "text" : "password"}
                            value={password}
                            onChange={(e) => setPassword(e.target.value)}
                            autoComplete={register ? "new-password" : "current-password"}
                            className="mb-4 w-full rounded-lg border border-ink/15 bg-white px-3 py-2 text-sm text-ink outline-none focus:border-moss/60"
                            placeholder={register ? "至少 8 个字符，最多 72 字节" : "请输入密码"}
                        />

                        <button
                            className="tool absolute right-1 top-1"
                            type="button"
                            onClick={() => setVisible(!visible)}
                            aria-label={visible ? "隐藏密码" : "显示密码"}
                        >
                            {visible ? <EyeOff size={17} /> : <Eye size={17} />}
                        </button>
                    </div>
                    {register && (
                        <label className="block text-xs text-ink/70">确认密码
                            <input type="password" autoComplete="new-password" value={confirm}
                                onChange={e => setConfirm(e.target.value)} placeholder="再次输入密码"
                                className="mt-1 w-full rounded-lg border border-ink/15 px-3 text-sm" />
                        </label>
                    )}
                    {error && (
                        <p
                            className="mb-4 rounded-lg bg-tomato/10 px-3 py-2 text-xs text-tomato"
                            role="alert"
                        >
                            {error}
                        </p>
                    )}

                    <button
                        type="submit"
                        disabled={submitting}
                        className="w-full rounded-lg bg-moss px-3 py-2 text-sm font-medium text-white transition hover:bg-moss/90 disabled:opacity-50"
                    >
                        {submitting ? "请稍候…" : register ? "注册并登录" : "登录"}
                    </button>
                    {enabled && <button type="button" className="mt-4 w-full text-sm text-moss" disabled={submitting}
                        onClick={() => {
                            setRegister(!register); setConfirm(""); setPassword(""); setVisible(false); setError(null);
                        }}>{register ? "已有账号？返回登录" : "还没有账号？立即注册"}</button>}
                </form>
            </main>
        </div>
    );
}

export type AuthContextValue = { auth: AuthState; onLogout: (passwordChanged?: boolean) => void };

export const AuthContext = createContext<AuthContextValue | null>(null);

/** 顶栏用户徽章：显示当前用户与角色，提供退出入口 */
export function UserBadge({ className }: { className?: string }) {
    const ctx = useContext(AuthContext);
    const [editing, setEditing] = useState(false);
    const handleLogout = useCallback(() => ctx?.onLogout(), [ctx]);
    if (!ctx) return null;
    return (
        <div className={cn("flex items-center gap-2 text-xs text-ink/60", className)}>
            <span className="truncate rounded-full bg-ink/5 py-1" title={ctx.auth.username}>
                {ctx.auth.username} · {ctx.auth.role === "admin" ? "管理员" : "分析师"}
            </span>
            <button type="button" className="shrink-0 py-2 text-emerald-800 hover:underline"
                onClick={() => setEditing(true)}>修改密码</button>
            {editing && <PasswordDialog key={ctx.auth.token} auth={ctx.auth}
                close={() => setEditing(false)} done={() => ctx.onLogout(true)} />}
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
