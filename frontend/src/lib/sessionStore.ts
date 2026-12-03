/**
 * 历史会话本地存储
 * 以 thread_id 为键，把聊天记录持久化到 localStorage，供侧栏「历史对话」回看与续聊
 */
import type { ChatMessage } from "../types/agent";

export type StoredSession = {
  threadId: string;
  /** 取首条用户提问作为会话标题 */
  title: string;
  messages: ChatMessage[];
  updatedAt: number;
};

const STORAGE_KEY = "shopkeeper-agent.sessions";
const MAX_SESSIONS = 50;

export function loadSessions(): StoredSession[] {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((item): item is StoredSession =>
        Boolean(item && typeof item.threadId === "string" && Array.isArray(item.messages)),
      )
      .sort((a, b) => b.updatedAt - a.updatedAt);
  } catch {
    return [];
  }
}

export function saveSession(threadId: string, messages: ChatMessage[]): StoredSession[] {
  if (!threadId || messages.length === 0) return loadSessions();

  const firstUserMessage = messages.find((message) => message.role === "user");
  const session: StoredSession = {
    threadId,
    title: firstUserMessage ? firstUserMessage.content.slice(0, 30) : "未命名会话",
    messages,
    updatedAt: Date.now(),
  };

  const others = loadSessions().filter((item) => item.threadId !== threadId);
  const next = [session, ...others].slice(0, MAX_SESSIONS);

  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
  } catch {
    // 存储已满等写入失败场景：静默降级，不影响聊天本身
  }
  return next;
}

export function deleteSession(threadId: string): StoredSession[] {
  const next = loadSessions().filter((item) => item.threadId !== threadId);
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
  } catch {
    // 同上，写入失败不阻断交互
  }
  return next;
}

/** 恢复历史消息时把残留的 streaming 状态收敛为完成态，避免 UI 卡在"生成中" */
export function normalizeRestoredMessages(messages: ChatMessage[]): ChatMessage[] {
  return messages.map((message) =>
    message.status === "streaming"
      ? { ...message, status: "done", content: `${message.content}\n\n（会话在生成中被中断）` }
      : message,
  );
}
