/**
 * 前端应用主组件
 * 负责聊天会话状态、SSE 事件消费和整体页面布局
 */
import {
    BookOpen,
    Bookmark,
    Database,
    History,
    Menu,
    MessageSquarePlus,
    Plus,
    Search,
    Store,
    Trash2,
    X,
    LibraryBig,
    PanelLeft,
} from "lucide-react";
import { loadFavorites, saveFavorites } from "./lib/questions";
import { useContext, useEffect, useMemo, useRef, useState } from "react";
import { Composer } from "./components/Composer";
import { EmptyState } from "./components/EmptyState";
import { HelpDialog, type GuidePage } from "./components/HelpDialog";
import { AdminPanel, type AdminPage } from "./components/AdminPanel";
import { AuthContext, LoginGate, UserBadge } from "./components/LoginGate";
import { MessageBubble } from "./components/MessageBubble";
import { ProductDataDialog } from "./components/ProductDataDialog";
import { streamQuery, submitFeedback } from "./lib/agentApi";
import { cn, summarizeResult } from "./lib/format";
import {
    deleteSession,
    loadSessions,
    normalizeRestoredMessages,
    saveSession,
    type StoredSession,
} from "./lib/sessionStore";
import type { AgentEvent, ChatMessage, StepState } from "./types/agent";

function makeId(): string {
    return crypto.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

/** 历史列表时间展示：当天显示时分，更早显示月-日 */
function formatHistoryTime(updatedAt: number) {
    const date = new Date(updatedAt);
    const now = new Date();
    const isToday =
        date.getFullYear() === now.getFullYear() &&
        date.getMonth() === now.getMonth() &&
        date.getDate() === now.getDate();
    if (isToday) {
        return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
    }
    return `${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function upsertStep(steps: StepState[] = [], event: Extract<AgentEvent, { type: "progress" }>) {
    const next = steps.filter((item) => item.step !== event.step);
    next.push({
        step: event.step,
        status: event.status,
        updatedAt: Date.now(),
    });
    return next;
}

function App({ scope }: { scope: string }) {
    const [messages, setMessages] = useState<ChatMessage[]>([]);
    const [draft, setDraft] = useState("");
    const [activeController, setActiveController] = useState<AbortController | null>(null);
    useEffect(() => () => activeController?.abort(), [activeController]);
    // 多轮会话标识：后端按 thread_id 延续对话历史；"新会话"按钮会重新生成
    const [threadId, setThreadId] = useState(() => makeId());
    // 历史对话列表（localStorage 持久化），侧栏展示并可点击回看/续聊
    const [sessions, setSessions] = useState<StoredSession[]>(() => loadSessions(scope));
    // 使用说明弹窗
    const isAdmin = useContext(AuthContext)?.auth.role === "admin";
    const [adminPage, setAdminPage] = useState<AdminPage>();
    const [guide, setGuide] = useState<GuidePage | null>(null);
    const [drawer, setDrawer] = useState(false);
    const [collapsed, setCollapsed] = useState(false);
    const [tab, setTab] = useState<"history" | "favorites">("history");
    const [search, setSearch] = useState("");
    const [favorites, setFavorites] = useState(() => loadFavorites(scope));
    const [notice, setNotice] = useState("");
    const [deleting, setDeleting] = useState("");
    const menuButton = useRef<HTMLButtonElement>(null);
    const closeDrawer = useRef<HTMLButtonElement>(null);
    useEffect(() => {
        if (!notice) return;
        const timer = window.setTimeout(() => setNotice(""), 2400);
        return () => clearTimeout(timer);
    }, [notice]);
    useEffect(() => {
        if (!drawer) return;
        closeDrawer.current?.focus();
        const escape = (e: KeyboardEvent) => {
            if (e.key === "Escape") {
                setDrawer(false);
                menuButton.current?.focus();
            }
        };
        const media = window.matchMedia("(min-width: 1024px)");
        const resize = () => setDrawer(false);
        media.addEventListener("change", resize);
        window.addEventListener("keydown", escape);
        return () => {
            window.removeEventListener("keydown", escape);
            media.removeEventListener("change", resize);
        };
    }, [drawer]);
    const toggleFavorite = (raw: string) => {
        const q = raw.trim();
        if (!q) return;
        const remove = favorites.includes(q);
        const next = remove ? favorites.filter((v) => v !== q) : [q, ...favorites];
        try {
            saveFavorites(scope, next);
            setFavorites(next);
            setNotice(remove ? "已取消收藏" : "已保存至「收藏」");
        } catch {
            setNotice("浏览器存储空间不足，未能保存收藏");
        }
    };
    const useQuestion = (q: string) => {
        setGuide(null);
        setDrawer(false);
        setDraft(q);
        requestAnimationFrame(() => {
            const field = document.getElementById("question") as HTMLTextAreaElement | null;
            field?.focus();
            field?.setSelectionRange(q.length, q.length);
        });
    };
    // 数据总览弹窗（数仓 + 知识库双 Tab）
    const [productsOpen, setProductsOpen] = useState(false);
    const scrollRef = useRef<HTMLDivElement | null>(null);
    // 防止回看历史时因消息状态变化被重复写入（会刷新排序）
    const lastSavedKeyRef = useRef<string>("");

    const isStreaming = Boolean(activeController);
    const keyword = search.trim().toLowerCase();
    const sortedSessions = useMemo(
        () =>
            sessions.filter(
                (s) =>
                    !keyword ||
                    s.title.toLowerCase().includes(keyword) ||
                    s.messages.some((m) => m.role === "user" && m.content.toLowerCase().includes(keyword)),
            ),
        [sessions, keyword],
    );
    const visibleFavorites = favorites.filter((q) => q.toLowerCase().includes(keyword));
    const currentTitle = messages.find((m) => m.role === "user")?.content;
    const followBottom = useRef(true);
    useEffect(() => {
        if (!followBottom.current || !messages.length) return;
        const panel = scrollRef.current;
        if (panel) panel.scrollTop = panel.scrollHeight;
    }, [messages]);

    // 流式结束后把当前会话持久化；回看历史触发的状态恢复因签名相同会被跳过
    useEffect(() => {
        if (isStreaming || messages.length === 0) return;
        const lastMessage = messages[messages.length - 1];
        const saveKey = `${threadId}:${messages.length}:${lastMessage?.id ?? ""}`;
        if (lastSavedKeyRef.current === saveKey) return;
        lastSavedKeyRef.current = saveKey;
        setSessions(
            saveSession(scope, threadId, messages, () => setNotice("浏览器空间不足，未保存本次会话")),
        );
    }, [messages, isStreaming, threadId, scope]);

    const startQuery = async (rawQuery = draft) => {
        const query = rawQuery.trim();
        if (!query || query.length > 500 || isStreaming) return;
        followBottom.current = true;

        const userMessage: ChatMessage = {
            id: makeId(),
            role: "user",
            content: query,
            createdAt: Date.now(),
        };

        const assistantId = makeId();
        const assistantMessage: ChatMessage = {
            id: assistantId,
            role: "assistant",
            content: "正在连接问数智能体...",
            createdAt: Date.now(),
            status: "streaming",
            steps: [],
        };

        const controller = new AbortController();
        setActiveController(controller);
        setDraft("");
        setMessages((current) => [...current, userMessage, assistantMessage]);

        const onEvent = (event: AgentEvent) => {
            setMessages((current) =>
                current.map((message) => {
                    if (message.id !== assistantId) return message;

                    if (event.type === "progress") {
                        return {
                            ...message,
                            content:
                                message.result === undefined && event.status === "running"
                                    ? `正在执行：${event.step}`
                                    : message.content,
                            steps: upsertStep(message.steps, event),
                        };
                    }

                    if (event.type === "result") {
                        return {
                            ...message,
                            status: "done",
                            content: event.atLimit
                                ? "已达到返回行数上限，结果可能不完整。请缩小查询范围。"
                                : summarizeResult(event.data),
                            result: event.data,
                            sql: event.sql ?? message.sql,
                        };
                    }

                    if (event.type === "summary") {
                        return {
                            ...message,
                            status: message.status === "streaming" ? "done" : message.status,
                            content: message.result !== undefined ? message.content : "已为您解答：",
                            summary: event.text,
                        };
                    }

                    if (event.type === "chart") {
                        return { ...message, chart: event.spec };
                    }

                    if (event.type === "suggestions") {
                        return { ...message, suggestions: event.items };
                    }

                    return {
                        ...message,
                        status: "error",
                        content: "这次查询没有成功。",
                        error: event.message,
                    };
                }),
            );
        };

        try {
            await streamQuery(query, { signal: controller.signal, onEvent, threadId });
            setMessages((current) =>
                current.map((message) =>
                    message.id === assistantId && message.status === "streaming"
                        ? { ...message, status: "done", content: "流程已结束，后端未返回查询结果。" }
                        : message,
                ),
            );
        } catch (error) {
            const isAbort = error instanceof DOMException && error.name === "AbortError";
            setMessages((current) =>
                current.map((message) =>
                    message.id === assistantId
                        ? {
                              ...message,
                              status: isAbort ? "done" : "error",
                              content: isAbort ? "已停止本次查询。" : "无法连接问数接口。",
                              error: isAbort
                                  ? undefined
                                  : error instanceof Error
                                    ? error.message
                                    : String(error),
                          }
                        : message,
                ),
            );
        } finally {
            setActiveController(null);
        }
    };

    const stopQuery = () => {
        activeController?.abort();
    };

    const handleFeedback = async (message: ChatMessage, rating: "up" | "down") => {
        if (message.feedback === rating) return;
        const idx = messages.findIndex((m) => m.id === message.id);
        const relatedUserMsg = idx > 0 ? messages[idx - 1] : undefined;
        try {
            await submitFeedback({
                thread_id: threadId,
                message_id: message.id,
                rating,
                query: relatedUserMsg?.role === "user" ? relatedUserMsg.content : "",
                sql: message.sql,
            });
            setMessages((current) =>
                current.map((item) => (item.id === message.id ? { ...item, feedback: rating } : item)),
            );
            setNotice("反馈已提交");
        } catch {
            setNotice("反馈提交失败，请重试");
        }
    };

    const clearConversation = () => {
        if (isStreaming) return;
        setDrawer(false);
        setDeleting("");
        setSearch("");
        setMessages([]);
        setDraft("");
        // 新会话必须换 thread_id，否则后端 checkpointer 会延续旧对话历史，
        // 新会话里的首问会被误当成追问去做指代改写
        setThreadId(makeId());
        lastSavedKeyRef.current = "";
    };

    /** 点击侧栏历史项：恢复该会话的消息与 thread_id，可直接续聊 */
    const restoreSession = (session: StoredSession) => {
        setDrawer(false);
        if (isStreaming || session.threadId === threadId) return;
        followBottom.current = true;
        setMessages(normalizeRestoredMessages(session.messages));
        setThreadId(session.threadId);
        setDeleting("");
        setDraft("");
        lastSavedKeyRef.current = [
            session.threadId,
            session.messages.length,
            session.messages[session.messages.length - 1]?.id ?? "",
        ].join(":");
    };

    /** 删除一条历史记录；若删除的是当前会话，则回到新会话状态 */
    const removeSession = (removedThreadId: string) => {
        if (isStreaming) return;
        setDeleting("");
        try {
            setSessions(deleteSession(scope, removedThreadId));
        } catch {
            setNotice("无法删除本地会话，请检查浏览器设置");
            return;
        }
        if (removedThreadId === threadId) {
            setMessages([]);
            setDraft("");
            setThreadId(makeId());
            lastSavedKeyRef.current = "";
        }
    };

    const composer = (
        <Composer
            value={draft}
            isStreaming={isStreaming}
            onChange={setDraft}
            onSubmit={() => startQuery()}
            onStop={stopQuery}
            saved={favorites.includes(draft.trim())}
            onSave={() => toggleFavorite(draft)}
            onBuild={() => setGuide("组合提问")}
        />
    );
    const openGuide = (page: GuidePage) => {
        setDrawer(false);
        setGuide(page);
    };
    return (
        <div className={cn("workspace", collapsed && "collapsed", drawer && "menu-open")}>
            {drawer && <button className="scrim" aria-label="关闭侧栏" onClick={() => setDrawer(false)} />}
            <aside className="rail" aria-label="会话侧栏">
                <div className="brand">
                    <span className="brand-icon">
                        <Store size={21} />
                    </span>
                    电商问数
                    <button
                        className="tool ml-auto desktop"
                        title="收起侧栏"
                        aria-label="收起侧栏"
                        onClick={() => setCollapsed(true)}
                    >
                        <PanelLeft size={17} />
                    </button>
                    <button
                        className="tool ml-auto mobile"
                        ref={closeDrawer}
                        onClick={() => setDrawer(false)}
                        aria-label="关闭菜单"
                    >
                        <X size={18} />
                    </button>
                </div>
                <button className="primary w-full" onClick={clearConversation} disabled={isStreaming}>
                    <MessageSquarePlus size={17} />
                    新会话
                </button>
                <div className="rail-tabs">
                    <button
                        aria-pressed={tab === "history"}
                        onClick={() => {
                            setTab("history");
                            setSearch("");
                            setDeleting("");
                        }}
                    >
                        <History size={15} />
                        历史
                    </button>
                    <button
                        aria-pressed={tab === "favorites"}
                        onClick={() => {
                            setTab("favorites");
                            setSearch("");
                            setDeleting("");
                        }}
                    >
                        <Bookmark size={15} />
                        收藏 {favorites.length || ""}
                    </button>
                </div>
                <label className="search-line">
                    <Search size={16} />
                    <input
                        type="search"
                        aria-label="搜索问题"
                        placeholder={tab === "history" ? "搜索历史问题" : "搜索收藏问题"}
                        value={search}
                        onChange={(e) => {
                            setSearch(e.target.value);
                            setDeleting("");
                        }}
                    />
                </label>
                <div className="rail-list">
                    {tab === "history"
                        ? sortedSessions.map((session) => (
                              <div
                                  key={session.threadId}
                                  className={cn("history-row", session.threadId === threadId && "active")}
                              >
                                  {deleting === session.threadId ? (
                                      <div className="confirm-delete">
                                          <span>从本机删除此会话？</span>
                                          <button onClick={() => setDeleting("")}>取消</button>
                                          <button
                                              className="text-tomato"
                                              disabled={isStreaming}
                                              onClick={() => removeSession(session.threadId)}
                                          >
                                              删除
                                          </button>
                                      </div>
                                  ) : (
                                      <>
                                          <button
                                              className="row-title"
                                              disabled={isStreaming}
                                              onClick={() => restoreSession(session)}
                                              title={session.title}
                                          >
                                              <span>{session.title}</span>
                                              <small>
                                                  {formatHistoryTime(session.updatedAt)} ·{" "}
                                                  {session.messages.length} 条消息
                                              </small>
                                          </button>
                                          <button
                                              className="tool"
                                              aria-label="删除该历史会话"
                                              disabled={isStreaming}
                                              onClick={() => setDeleting(session.threadId)}
                                          >
                                              <Trash2 size={14} />
                                          </button>
                                      </>
                                  )}
                              </div>
                          ))
                        : visibleFavorites.map((q) => (
                              <div className="history-row" key={q}>
                                  <button className="row-title" title={q} onClick={() => useQuestion(q)}>
                                      {q}
                                  </button>
                                  <button
                                      className="tool"
                                      aria-label="取消收藏"
                                      onClick={() => toggleFavorite(q)}
                                  >
                                      <Bookmark size={15} fill="currentColor" />
                                  </button>
                              </div>
                          ))}
                    {(tab === "history" ? !sortedSessions.length : !visibleFavorites.length) && (
                        <div className="rail-empty">
                            {keyword ? (
                                <>
                                    <Search size={20} />
                                    没有找到匹配的问题
                                </>
                            ) : tab === "history" ? (
                                <>
                                    <History size={21} />
                                    还没有历史会话<small>提问后会自动保存在这台设备上</small>
                                </>
                            ) : (
                                <>
                                    <Bookmark size={21} />
                                    还没有收藏<small>点击问题旁的书签，方便下次使用</small>
                                </>
                            )}
                        </div>
                    )}
                </div>
                <AdminPanel page={adminPage} setPage={setAdminPage} />
                <footer>
                    <UserBadge className="w-full justify-between" />
                </footer>
            </aside>

            <main className="desk" inert={drawer}>
                <header className="topline">
                    <button
                        ref={menuButton}
                        className="tool mobile"
                        aria-label="打开会话菜单"
                        onClick={() => setDrawer(true)}
                    >
                        <Menu size={20} />
                    </button>
                    {collapsed && (
                        <button
                            className="tool desktop"
                            aria-label="展开侧栏"
                            onClick={() => setCollapsed(false)}
                        >
                            <PanelLeft size={18} />
                        </button>
                    )}
                    <h2 className="truncate font-semibold">{currentTitle || "智能问数"}</h2>
                    <nav className="ml-auto flex items-center gap-1 shrink-0">
                        <button onClick={() => setProductsOpen(true)} title="数据总览" aria-label="数据总览">
                            <Database size={16} />
                            <span>数据总览</span>
                        </button>
                        <button onClick={() => openGuide("指标口径")} title="指标口径" aria-label="指标口径">
                            <LibraryBig size={16} />
                            <span>指标口径</span>
                        </button>
                        <button onClick={() => openGuide("快速上手")} title="使用说明" aria-label="使用说明">
                            <BookOpen size={16} />
                            <span>使用说明</span>
                        </button>
                        <button
                            className="mobile"
                            onClick={clearConversation}
                            aria-label="新会话"
                            disabled={isStreaming}
                        >
                            <Plus size={19} />
                        </button>
                    </nav>
                </header>
                <div
                    ref={scrollRef}
                    className="scroll-pane"
                    onScroll={(e) => {
                        const el = e.currentTarget;
                        followBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 100;
                    }}
                >
                    {messages.length === 0 ? (
                        <EmptyState
                            onUseExample={useQuestion}
                            favorites={favorites}
                            toggle={toggleFavorite}
                            onHelp={() => openGuide("快速上手")}
                        >
                            {composer}
                        </EmptyState>
                    ) : (
                        <div className="thread">
                            {messages.map((message) => (
                                <MessageBubble
                                    key={message.id}
                                    message={message}
                                    onSelectSuggestion={useQuestion}
                                    onFeedback={handleFeedback}
                                    saved={favorites.includes(message.content)}
                                    onSave={toggleFavorite}
                                    onNotice={setNotice}
                                />
                            ))}
                        </div>
                    )}
                </div>
                {messages.length > 0 && <div className="dock">{composer}</div>}
            </main>
            {guide && (
                <HelpDialog
                    initial={guide}
                    onAdmin={isAdmin ? (page) => {
                        setGuide(null);
                        setAdminPage(page);
                    } : undefined}
                    onClose={() => setGuide(null)}
                    onUse={useQuestion}
                    onData={() => {
                        setGuide(null);
                        setProductsOpen(true);
                    }}
                />
            )}
            <ProductDataDialog open={productsOpen} onClose={() => setProductsOpen(false)} />
            {notice && (
                <div className="toast" role="status">
                    {notice}
                </div>
            )}
        </div>
    );
}

/** 登录门禁包装：未登录显示登录页，登录后渲染完整应用（顶栏含用户徽章） */
function AccountApp() {
    const ctx = useContext(AuthContext);
    if (!ctx) return null;
    const scope = JSON.stringify([ctx.auth.username, ctx.auth.role, ctx.auth.accountId]);
    return <App key={scope} scope={scope} />;
}

export default function AppWithAuth() {
    return (
        <LoginGate>
            <AccountApp />
        </LoginGate>
    );
}
