import { useContext, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Users, SlidersHorizontal, X } from "lucide-react";
import { accountRequest, modelHeaders } from "../lib/auth";
import { AuthContext } from "./LoginGate";

export type AdminPage = "用户管理" | "模型配置";
type Member = { account_id: string; username: string; role: string; active: boolean };
type Defaults = {
    urls: string[]; model: string; fast: string; configured: boolean;
    saved: boolean; independentFast: boolean;
};

export function AdminPanel({ page, setPage }: {
    page?: AdminPage;
    setPage: (page?: AdminPage) => void;
}) {
    const ctx = useContext(AuthContext);
    const ref = useRef<HTMLDialogElement>(null);
    useEffect(() => {
        if (page) ref.current?.showModal();
    }, [page]);
    if (ctx?.auth.role !== "admin") return null;
    return <>
        <div className="admin-links">
            <button onClick={() => setPage("用户管理")}><Users size={16} />用户管理</button>
            <button onClick={() => setPage("模型配置")}><SlidersHorizontal size={16} />模型配置</button>
        </div>
        {page && createPortal(<dialog className="account-panel admin-panel" ref={ref}
            onCancel={() => setPage(undefined)} aria-label={page}>
            <div className="flex items-center justify-between">
                <h2>{page}</h2>
                <button className="tool" onClick={() => setPage(undefined)} aria-label="关闭管理面板"><X size={18}/></button>
            </div>
            {page === "用户管理" ? <Members /> : <Models />}
        </dialog>, document.body)}
    </>;
}

function Members() {
    const current = useContext(AuthContext)?.auth.username;
    const [target, setTarget] = useState<Member>();
    const [action, setAction] = useState<"删除" | "启用" | "停用" | "重置密码">("删除");
    const [nextPassword, setNextPassword] = useState("");
    const [password, setPassword] = useState("");
    const [members, setMembers] = useState<Member[]>([]);
    const [pending, setPending] = useState(false);
    const [role, setRole] = useState("analyst");
    const [error, setError] = useState("");
    const [message, setMessage] = useState("");
    useEffect(() => {
        const controller = new AbortController();
        accountRequest("/api/auth/users", { signal: controller.signal }).then(setMembers)
            .catch(e => { if (!controller.signal.aborted) setError(e.message); });
        return () => controller.abort();
    }, []);
    async function create(event: React.FormEvent<HTMLFormElement>) {
        event.preventDefault();
        const form = event.currentTarget;
        const data = new FormData(form);
        setError(""); setMessage("");
        if (data.get("password") !== data.get("confirm")) return setError("两次输入的密码不一致");
        setPending(true);
        try {
            const user: Member = await accountRequest("/api/auth/users", {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ username: data.get("username"), role, password: data.get("password") }),
            });
            setMembers(current => [user, ...current.filter(m => m.username !== user.username)]);
            setMessage("已创建" + (role === "admin" ? "管理员 " : "分析师 ") + user.username);
            form.reset(); setRole("analyst");
        } catch (e) { setError((e as Error).message); }
        finally { setPending(false); }
    }
    async function manage(event: React.FormEvent<HTMLFormElement>) {
        event.preventDefault();
        if (!target || pending) return;
        setPending(true);
        setError("");
        try {
            const op = { "删除": "delete", "启用": "enable", "停用": "disable", "重置密码": "reset" }[action];
            const payload = { password, account_id: target.account_id };
            const result = await accountRequest("/api/auth/users/" + encodeURIComponent(target.username), {
                method: op === "delete" ? "DELETE" : "PATCH", headers: { "Content-Type": "application/json" },
                body: JSON.stringify(op === "delete" ? payload : { ...payload, action: op, new_password: nextPassword }),
            });
            setMembers(list => op === "delete" ? list.filter(m => m.account_id !== target.account_id)
                : list.map(m => m.account_id === target.account_id ? result : m));
            setMessage(target.username + " · " + action + "成功");
            setTarget(undefined);
        } catch (e) { setError((e as Error).message); }
        finally { setPending(false); setPassword(""); setNextPassword(""); }
    }
    if (target) return <form onSubmit={manage}>
        <h3 className="break-all">{action} · {target.role === "admin" ? "管理员" : "分析师"}「{target.username}」</h3>
        <p>{action === "删除" ? "账号将永久删除。此操作不可撤销，不会清除业务数据、服务器历史记录和其他设备上的本地副本。"
            : action === "重置密码" ? "旧令牌将失效。成员需重新登录，旧会话和收藏不会自动迁移。"
            : action === "停用" ? "停用期间无法登录或发起新请求。若怀疑密码泄露，请同时重置密码。" : "启用后该成员可以继续登录。"}</p>
        {action === "重置密码" && <label>新密码<input type="password" required minLength={8}
            value={nextPassword} autoComplete="new-password" onChange={e => setNextPassword(e.target.value)} /></label>}
        <label>你的管理员密码<input required autoFocus type="password" autoComplete="current-password"
            value={password} onChange={e => setPassword(e.target.value)} /></label>
        {error && <p className="failure" role="alert">{error}</p>}
        <div className="actions">
            <button type="button" disabled={pending} onClick={() => {
                setTarget(undefined); setPassword(""); setNextPassword(""); setError("");
            }}>取消</button>
            <button type="submit" className={action === "删除" ? "danger" : "apply"} disabled={pending || !password}>
                {pending ? "处理中…" : action === "删除" ? "确认永久删除" : "确认" + action}
            </button>
        </div>
    </form>;
    return <>
        <p>创建后可直接登录，当前管理员会话保持不变。</p>
        <form onSubmit={create} autoComplete="off">
            <fieldset disabled={pending}>
                <label>新账号用户名<input name="username" required minLength={3} maxLength={32}
                    autoComplete="off" placeholder="3–32 位中英文、数字、_ 或 -" /></label>
                <label>账号角色<select value={role} onChange={e => setRole(e.target.value)}>
                    <option value="analyst">分析师 · 只读脱敏数据</option>
                    <option value="admin">管理员 · 全部权限</option>
                </select></label>
                {role === "admin" && <p className="failure">此账号将有权查看完整数据、导入订单、创建管理员和修改工作台模型。</p>}
                <label>初始密码<input name="password" type="password" required autoComplete="new-password"
                    minLength={8} placeholder="至少 8 个字符，最多 72 字节" /></label>
                <label>确认密码<input name="confirm" type="password" required autoComplete="new-password" /></label>
                <button className="primary w-full">{pending ? "创建中…" : role === "admin" ? "创建管理员账号" : "创建分析师账号"}</button>
            </fieldset>
        </form>
        {error && <p className="failure" role="alert">{error}</p>}
        {message && <p className="success" role="status">{message}</p>}
        <LiteSettings usageOnly />
        <h3>工作台成员 · {members.length}</h3>
        <ul className="member-list">{members.map(m => <li key={m.username}>
            <strong className="truncate flex-1" title={m.username}>{m.username}</strong>
            <span>{m.role === "admin" ? "管理员" : "分析师"}{!m.active && " · 已禁用"}</span>
            {m.username === current ? <span>当前账号</span> :
                <div className="member-actions">
                    {([m.active ? "停用" : "启用", "重置密码", "删除"] as const).map(label =>
                        <button key={label} className={label === "删除" ? "member-delete" : "text-action"}
                            disabled={pending} aria-label={label + "账号 " + m.username}
                            onClick={() => { setMessage(""); setError(""); setRole("analyst"); setAction(label); setTarget(m); }}>{label}</button>)}
                </div>}
        </li>)}</ul>
    </>;
}

function Models() {
    const [options, setOptions] = useState<Defaults>();
    const [draft, setDraft] = useState({ url: "", model: "", fast: "", key: "", quick: "" });
    const [reuse, setReuse] = useState(true);
    const [pending, setPending] = useState(false);
    const [error, setError] = useState("");
    const [message, setMessage] = useState("");
    function load(data: Defaults) {
        setOptions(data); setReuse(!data.independentFast);
        setDraft({ url: data.urls[0], model: data.model, fast: data.fast, key: "", quick: "" });
    }
    useEffect(() => {
        const controller = new AbortController();
        accountRequest("/api/models/options", { signal: controller.signal }).then(load)
            .catch(e => { if (!controller.signal.aborted) setError(e.message); });
        return () => controller.abort();
    }, []);
    function update(patch: Partial<typeof draft>) {
        setError(""); setMessage(""); setDraft({ ...draft, ...patch });
    }
    const same = options?.urls[0] === draft.url;
    async function run(action: "test" | "save" | "reset") {
        setError(""); setMessage("");
        const path = "/api/models/workspace";
        setPending(true);
        try {
            if (action === "reset") {
                if (!window.confirm("清除网页保存的工作台模型设置，恢复服务器环境配置？")) return;
                load(await accountRequest(path, { method: "DELETE" }));
                setMessage("已恢复服务器环境配置");
                return;
            }
            const key = draft.key.trim(), quick = draft.quick.trim();
            if (!key && !(same && options?.configured)) return setError("请填写主模型 API Key");
            if (!reuse && (!draft.fast.trim() || (!quick && !(same && options?.independentFast))))
                return setError("请填写轻量模型和独立密钥");
            if (![key, quick].every(k => /^[!-~]{0,512}$/.test(k))) return setError("密钥含无效字符");
            const headers = {
                ...modelHeaders({ ...draft, key, model: draft.model.trim(), fast: draft.fast.trim() }),
                "X-Model-Fast-Key": reuse ? "" : quick, "X-Model-Reuse": String(reuse),
            };
            if (action === "test") {
                await accountRequest(path + "/test", { method: "POST", headers });
                setMessage("连接成功，点击保存后生效");
            } else {
                load(await accountRequest(path, { method: "PUT", headers }));
                setMessage("已保存，后续使用工作台默认模型的问数将采用新配置");
            }
        } catch (e) { setError((e as Error).message); }
        finally { setPending(false); }
    }
    return <>
        <p>设置所有成员共用的默认模型。密钥在服务器加密保存，留空沿用当前服务的密钥。</p>
        <fieldset disabled={pending || !options}>
            <label>服务地址 · OpenAI 兼容<select value={draft.url}
                onChange={e => { setReuse(true); update({ url: e.target.value, model: "", fast: "", key: "", quick: "" }); }}>
                {options?.urls.map(url => <option key={url}>{url}</option>)}
            </select></label>
            <h3>主模型 · SQL 生成与分析</h3>
            <label>模型名称<input autoComplete="off" value={draft.model} onChange={e => update({ model: e.target.value })} /></label>
            <label>主模型 API Key<input className="key-entry" autoComplete="off" spellCheck={false}
                placeholder={same && options?.configured ? "已配置 · 输入新密钥可替换" : "粘贴主模型密钥"}
                value={draft.key} onChange={e => update({ key: e.target.value })} /></label>
            <h3>轻量模型 · 意图识别与改写</h3>
            <label>轻量模型名称<input autoComplete="off" value={draft.fast} placeholder="留空复用主模型"
                onChange={e => update({fast: e.target.value})} /></label>
            <label className="reuse"><input type="checkbox" checked={reuse}
                onChange={e => { setReuse(e.target.checked); update({quick: ""}); }} />共用主模型密钥</label>
            {!reuse && <label>轻量模型 API Key<input className="key-entry" autoComplete="off" spellCheck={false}
                placeholder={same && options?.independentFast ? "已配置 · 留空沿用" : "粘贴轻量模型密钥"}
                value={draft.quick} onChange={e => update({quick: e.target.value})} /></label>}
            <p>测试会向模型发送简短请求，可能产生费用。保存时不调用模型。</p>
            <div className="actions">
                <button onClick={() => run("test")}>测试连接</button>
                <button className="apply" onClick={() => run("save")}>保存工作台配置</button>
            </div>
        </fieldset>
        {message && <p role="status" className="success">{message}</p>}
        {error && <p role="alert" className="failure">{error}</p>}
        <LiteSettings />
        {(options?.saved || (!options && error)) && <button className="remove" disabled={pending}
            onClick={() => run("reset")}>恢复服务器环境配置</button>}
    </>;
}

type LiteInfo = {
    lite: boolean; url: string; model: string; dimension: number; activeModel: string;
    configured: boolean; pending: boolean;
    usage: { day: string; limit: number; active: number; queue: number;
        rows: { name: string; turns: number; calls: number; reported: number; tokens: number }[] };
};

function LiteSettings({ usageOnly = false }: { usageOnly?: boolean }) {
    const [info, setInfo] = useState<LiteInfo>();
    const [model, setModel] = useState("");
    const [key, setKey] = useState("");
    const [pending, setPending] = useState(false);
    const [message, setMessage] = useState("");
    useEffect(() => {
        const controller = new AbortController();
        accountRequest("/api/lite/status", { signal: controller.signal }).then((data: LiteInfo) => {
            setInfo(data); setModel(data.model || "");
        }).catch(() => { if (!controller.signal.aborted) setMessage("无法加载轻量版配置"); });
        return () => controller.abort();
    }, []);
    if (!info?.lite) return message ? <p>{message}</p> : null;
    const usage = info.usage;
    if (usageOnly) return <details className="lite-options">
        <summary>今日用量 · 每人 {usage.limit} 次</summary>
        <p>北京时间 {usage.day} · 最多同时处理 {usage.active} 个问题，排队 {usage.queue} 个。</p>
        {!usage.rows.length && <p>暂无问数记录</p>}
        {usage.rows.map(row => <p key={row.name} className="break-all">
            <strong>{row.name}</strong> · 问数 {row.turns} 次 · 调用 {row.calls} 次 · 已上报 {row.tokens} Token（{row.reported} 次）
        </p>)}
        <p>仅统计问数中的聊天模型。供应商未上报用量的调用不计入 Token。</p>
    </details>;
    async function save() {
        if (!/^[!-~]{0,512}$/.test(key.trim()) || !/^[a-zA-Z0-9_./:@+-]{1,160}$/.test(model.trim()))
            return setMessage("请检查密钥和模型 ID");
        setPending(true);
        try {
            const data = await accountRequest("/api/lite/embedding", { method: "PUT", headers: {
                "X-Embedding-Key": key.trim(), "X-Embedding-Model": model.trim(),
            } });
            setInfo(data); setKey(""); setMessage("测试通过，已加密保存。");
        } catch (e) { setMessage((e as Error).message); }
        finally { setPending(false); }
    }
    return <details className="lite-options">
        <summary>向量模型 · {info.activeModel}</summary>
        <p className="break-all">{info.url} · {info.dimension} 维</p>
        <label>Embedding 模型<input autoComplete="off" value={model} onChange={e => setModel(e.target.value)} /></label>
        <label>Embedding API Key<input autoComplete="off" className="key-entry" value={key}
            placeholder={info.configured ? "已设置，留空沿用" : "粘贴向量服务密钥"} onChange={e => setKey(e.target.value)} /></label>
        <p>测试会调用向量服务。启用后会发送元数据、示例问题和查询词，可能产生费用。</p>
        <button className="primary w-full" disabled={pending} onClick={save}>{pending ? "测试中…" : "测试并保存向量配置"}</button>
        <p role="status">{message}</p>
        {info.pending && <p>待生效。请在服务器项目目录执行 <code>bash scripts/lite.sh reindex</code>，重建期间暂停问数。</p>}
    </details>;
}
