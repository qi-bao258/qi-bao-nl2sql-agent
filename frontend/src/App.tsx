/**
 * 前端应用主组件
 * 负责聊天会话状态、SSE 事件消费和整体页面布局
 */
import {
  Activity,
  BarChart3,
  Database,
  Eraser,
  HelpCircle,
  History,
  Leaf,
  MessageSquarePlus,
  Server,
  Trash2,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Composer } from "./components/Composer";
import { CollectPanel } from "./components/CollectPanel";
import { EmptyState } from "./components/EmptyState";
import { HelpDialog } from "./components/HelpDialog";
import { LoginGate, UserBadge } from "./components/LoginGate";
import { MessageBubble } from "./components/MessageBubble";
import { ProductDataDialog } from "./components/ProductDataDialog";
import { streamQuery } from "./lib/agentApi";
import { cn, summarizeResult } from "./lib/format";
import {
  deleteSession,
  loadSessions,
  normalizeRestoredMessages,
  saveSession,
  type StoredSession,
} from "./lib/sessionStore";
import type { AgentEvent, ChatMessage, StepState } from "./types/agent";

const examples = [
  "统计 2025 年第一季度各大区的 GMV，并按 GMV 从高到低排序",
  "2025 年 3 月哪个商品品类销售额最高？它的销量是多少？",
  "充电宝最近有哪些商品？卖得怎么样？",
  "对比 2025 年 3 月和 4 月的销售额，算环比增长率",
];

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || "Vite /api proxy";

function makeId() {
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

function App() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [activeController, setActiveController] = useState<AbortController | null>(null);
  // 多轮会话标识：后端按 thread_id 延续对话历史；"新会话"按钮会重新生成
  const [threadId, setThreadId] = useState(() => makeId());
  // 历史对话列表（localStorage 持久化），侧栏展示并可点击回看/续聊
  const [sessions, setSessions] = useState<StoredSession[]>(() => loadSessions());
  // 使用说明弹窗
  const [helpOpen, setHelpOpen] = useState(false);
  // 数据总览弹窗（数仓 + 知识库双 Tab）
  const [productsOpen, setProductsOpen] = useState(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  // 防止回看历史时因消息状态变化被重复写入（会刷新排序）
  const lastSavedKeyRef = useRef<string>("");

  const isStreaming = Boolean(activeController);
  const canSubmit = draft.trim().length > 0 && !isStreaming;

  const completedCount = useMemo(
    () => messages.filter((message) => message.role === "assistant" && message.status === "done").length,
    [messages],
  );

  // 侧栏历史按最近更新时间倒序（最新会话在最上面），渲染层兜底排序
  const sortedSessions = useMemo(
    () => [...sessions].sort((a, b) => b.updatedAt - a.updatedAt),
    [sessions],
  );

  useEffect(() => {
    scrollRef.current?.scrollTo({
      top: scrollRef.current.scrollHeight,
      behavior: "smooth",
    });
  }, [messages]);

  // 流式结束后把当前会话持久化；回看历史触发的状态恢复因签名相同会被跳过
  useEffect(() => {
    if (isStreaming || messages.length === 0) return;
    const lastMessage = messages[messages.length - 1];
    const saveKey = `${threadId}:${messages.length}:${lastMessage?.id ?? ""}`;
    if (lastSavedKeyRef.current === saveKey) return;
    lastSavedKeyRef.current = saveKey;
    setSessions(saveSession(threadId, messages));
  }, [messages, isStreaming, threadId]);

  const startQuery = async (rawQuery = draft) => {
    const query = rawQuery.trim();
    if (!query || isStreaming) return;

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
              content: event.status === "running" ? `正在执行：${event.step}` : message.content,
              steps: upsertStep(message.steps, event),
            };
          }

          if (event.type === "result") {
            return {
              ...message,
              status: "done",
              content: summarizeResult(event.data),
              result: event.data,
              sql: event.sql ?? message.sql,
            };
          }

          if (event.type === "summary") {
            return { ...message, summary: event.text };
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
                error: isAbort ? undefined : error instanceof Error ? error.message : String(error),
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

  const clearConversation = () => {
    if (isStreaming) return;
    setMessages([]);
    setDraft("");
    // 新会话必须换 thread_id，否则后端 checkpointer 会延续旧对话历史，
    // 新会话里的首问会被误当成追问去做指代改写
    setThreadId(makeId());
    lastSavedKeyRef.current = "";
  };

  /** 点击侧栏历史项：恢复该会话的消息与 thread_id，可直接续聊 */
  const restoreSession = (session: StoredSession) => {
    if (isStreaming || session.threadId === threadId) return;
    setMessages(normalizeRestoredMessages(session.messages));
    setThreadId(session.threadId);
    setDraft("");
    lastSavedKeyRef.current = "";
  };

  /** 删除一条历史记录；若删除的是当前会话，则回到新会话状态 */
  const removeSession = (removedThreadId: string) => {
    if (isStreaming) return;
    setSessions(deleteSession(removedThreadId));
    if (removedThreadId === threadId) {
      setMessages([]);
      setThreadId(makeId());
      lastSavedKeyRef.current = "";
    }
  };

  return (
    <div className="h-dvh overflow-hidden bg-parchment text-ink">
      <div className="pointer-events-none fixed inset-0 bg-[linear-gradient(90deg,rgba(32,32,29,0.045)_1px,transparent_1px),linear-gradient(rgba(32,32,29,0.035)_1px,transparent_1px)] bg-[size:48px_48px]" />
      <div className="pointer-events-none fixed inset-0 grain" />

      <div className="relative grid h-full min-h-0 overflow-hidden lg:grid-cols-[300px_minmax(0,1fr)]">
        <aside className="hidden min-h-0 border-r border-ink/10 bg-[#efe6d8]/85 backdrop-blur lg:flex lg:flex-col">
          <div className="border-b border-ink/10 px-5 py-5">
            <div className="flex items-center gap-3">
              <div className="grid h-10 w-10 place-items-center bg-ink text-parchment">
                <BarChart3 className="h-5 w-5" aria-hidden="true" />
              </div>
              <div>
                <div className="text-base font-semibold tracking-[0.02em]">电商问数</div>
                <div className="text-xs text-ink/50">shopkeeper-agent</div>
              </div>
            </div>
          </div>

          <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-4">
            <button
              type="button"
              onClick={clearConversation}
              disabled={isStreaming}
              className="flex h-11 w-full items-center justify-center gap-2 bg-ink text-sm font-semibold text-parchment transition hover:bg-soot disabled:cursor-not-allowed disabled:bg-ink/35"
            >
              <MessageSquarePlus className="h-4 w-4" aria-hidden="true" />
              新会话
            </button>

            <CollectPanel disabled={isStreaming} />

            <section>
              <div className="mb-2 flex items-center gap-2 px-1 text-xs font-semibold uppercase tracking-[0.16em] text-ink/45">
                <History className="h-3.5 w-3.5" aria-hidden="true" />
                历史对话
              </div>
              {sessions.length === 0 ? (
                <div className="border border-dashed border-ink/15 px-3 py-4 text-xs leading-5 text-ink/40">
                  还没有历史记录，发送提问后会自动保存在这里。
                </div>
              ) : (
                <div className="space-y-2">
                  {sortedSessions.map((session) => {
                    const isActive = session.threadId === threadId;
                    return (
                      <div
                        key={session.threadId}
                        className={cn(
                          "group relative flex items-start border px-3 py-2.5 transition",
                          isActive
                            ? "border-moss/45 bg-white/80"
                            : "border-ink/10 bg-white/42 hover:border-moss/35 hover:bg-white/75",
                        )}
                      >
                        <button
                          type="button"
                          disabled={isStreaming}
                          onClick={() => restoreSession(session)}
                          className="min-w-0 flex-1 text-left disabled:cursor-not-allowed disabled:opacity-55"
                          title={session.title}
                        >
                          <div className="truncate text-sm leading-5 text-ink/80">{session.title}</div>
                          <div className="mt-1 flex items-center gap-2 text-[11px] text-ink/40">
                            <span>{formatHistoryTime(session.updatedAt)}</span>
                            <span>{session.messages.length} 条消息</span>
                          </div>
                        </button>
                        <button
                          type="button"
                          disabled={isStreaming}
                          onClick={() => removeSession(session.threadId)}
                          className="ml-2 mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-full text-ink/25 opacity-0 transition hover:bg-ink/5 hover:text-ink/70 focus-visible:opacity-100 group-hover:opacity-100 disabled:cursor-not-allowed"
                          title="删除该历史会话"
                          aria-label="删除该历史会话"
                        >
                          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          </div>

          <div className="border-t border-ink/10 p-4">
            <div className="grid gap-2 text-xs text-ink/55">
              <div className="flex items-center justify-between gap-3">
                <span className="inline-flex items-center gap-2">
                  <Server className="h-3.5 w-3.5" aria-hidden="true" />
                  API
                </span>
                <span className="truncate font-mono">{API_BASE_URL}</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="inline-flex items-center gap-2">
                  <Activity className="h-3.5 w-3.5" aria-hidden="true" />
                  完成
                </span>
                <span>{completedCount}</span>
              </div>
            </div>
          </div>
        </aside>

        <main className="flex min-h-0 min-w-0 flex-col overflow-hidden">
          <header className="flex h-16 shrink-0 items-center justify-between border-b border-ink/10 bg-parchment/88 px-4 backdrop-blur lg:px-6">
            <div className="flex min-w-0 items-center gap-3">
              <div className="grid h-9 w-9 shrink-0 place-items-center bg-moss text-white lg:hidden">
                <BarChart3 className="h-4 w-4" aria-hidden="true" />
              </div>
              <div className="min-w-0">
                <div className="truncate text-sm font-semibold text-ink">智能数据分析 Agent</div>
                <div className="truncate text-xs text-ink/45">FastAPI SSE / LangGraph</div>
              </div>
            </div>
            <div className="flex items-center gap-1">
              <UserBadge />
              <button
                type="button"
                onClick={() => setProductsOpen(true)}
                className="grid h-9 w-9 place-items-center rounded-full text-ink/55 transition hover:bg-ink/5 hover:text-ink"
                title="数据总览"
                aria-label="数据总览"
              >
                <Database className="h-4 w-4" aria-hidden="true" />
              </button>
              <button
                type="button"
                onClick={() => setHelpOpen(true)}
                className="grid h-9 w-9 place-items-center rounded-full text-ink/55 transition hover:bg-ink/5 hover:text-ink"
                title="使用说明"
                aria-label="使用说明"
              >
                <HelpCircle className="h-4 w-4" aria-hidden="true" />
              </button>
              <button
                type="button"
                onClick={clearConversation}
                disabled={messages.length === 0 || isStreaming}
                className={cn(
                  "grid h-9 w-9 place-items-center rounded-full text-ink/55 transition hover:bg-ink/5 hover:text-ink disabled:cursor-not-allowed disabled:opacity-35",
                )}
                title="清空"
                aria-label="清空"
              >
                <Eraser className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>
          </header>

          <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
            {messages.length === 0 ? (
              <EmptyState examples={examples} onUseExample={(example) => setDraft(example)} />
            ) : (
              <div className="mx-auto flex max-w-6xl flex-col gap-6 px-4 py-6 lg:px-8">
                {messages.map((message) => (
                  <MessageBubble key={message.id} message={message} />
                ))}
              </div>
            )}
          </div>

          <div className="border-t border-ink/10 bg-[#efe6d8]/45 px-4 py-2 text-center text-xs text-ink/45">
            <span className="inline-flex items-center gap-2">
              <Leaf className="h-3.5 w-3.5 text-moss" aria-hidden="true" />
              {isStreaming ? "运行中" : "就绪"}
            </span>
          </div>
          <Composer
            value={draft}
            disabled={!canSubmit}
            isStreaming={isStreaming}
            onChange={setDraft}
            onSubmit={() => startQuery()}
            onStop={stopQuery}
          />
        </main>
      </div>

      <HelpDialog open={helpOpen} onClose={() => setHelpOpen(false)} />
      <ProductDataDialog open={productsOpen} onClose={() => setProductsOpen(false)} />
    </div>
  );
}

/** 登录门禁包装：未登录显示登录页，登录后渲染完整应用（顶栏含用户徽章） */
export default function AppWithAuth() {
  return (
    <LoginGate>
      <App />
    </LoginGate>
  );
}
