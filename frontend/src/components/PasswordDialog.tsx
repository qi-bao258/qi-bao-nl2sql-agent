import { useEffect, useRef, useState, type FormEvent } from "react";
import { createPortal } from "react-dom";
import { API_BASE_URL, errorDetail, loadAuth, logout, type AuthState } from "../lib/auth";

export function PasswordDialog({ auth, close, done }: {
    auth: AuthState; close: () => void; done: () => void;
}) {
    const dialog = useRef<HTMLDialogElement>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    useEffect(() => { dialog.current?.showModal(); }, []);

    async function submit(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();
        if (busy) return;
        const data = new FormData(event.currentTarget);
        const current = String(data.get("current"));
        const next = String(data.get("next"));
        if (next !== data.get("confirm")) return setError("两次输入的新密码不一致");
        if (next === current) return setError("新密码不能与当前密码相同");
        if (Array.from(next.trim()).length < 12 || new TextEncoder().encode(next).length > 72)
            return setError("新密码至少 12 个字符，最多 72 字节");
        setBusy(true);
        setError("");
        try {
            const response = await fetch(API_BASE_URL + "/api/auth/me/password", {
                method: "POST", redirect: "error",
                headers: { "Content-Type": "application/json", Authorization: "Bearer " + auth.token },
                body: JSON.stringify({ current_password: current, new_password: next }),
            });
            if (loadAuth()?.token !== auth.token) return;
            if (response.status === 401) return logout();
            if (!response.ok) return setError(await errorDetail(response));
            if ((await response.json()).changed) done();
            else setError("未确认改密结果，请重新登录检查");
        } catch {
            setError("连接中断，请重新登录确认修改结果");
        } finally {
            setBusy(false);
        }
    }

    return createPortal(<dialog ref={dialog} className="account-panel" aria-label="修改密码"
        onCancel={e => busy ? e.preventDefault() : close()}>
        <form onSubmit={submit}>
            <h2>修改密码</h2>
            <p>正在修改 {auth.username} 的登录密码。保存后所有设备都需要重新登录。</p>
            <input type="hidden" name="username" autoComplete="username" value={auth.username} />
            <label>当前密码<input type="password" name="current" autoComplete="current-password" required /></label>
            <label>新密码<input type="password" name="next" autoComplete="new-password" required aria-describedby="password-rule" /></label>
            <p id="password-rule">至少 12 个字符，包含字母和数字，最多 72 字节。</p>
            <label>确认新密码<input type="password" name="confirm" autoComplete="new-password" required /></label>
            {error && <p role="alert" className="failure">{error}</p>}
            <div className="actions">
                <button type="button" disabled={busy} onClick={close}>取消</button>
                <button type="submit" className="apply" disabled={busy}>{busy ? "保存中…" : "保存并重新登录"}</button>
            </div>
        </form>
    </dialog>, document.body);
}
