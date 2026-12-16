/**
 * 聊天消息气泡组件
 * 组合展示用户问题、智能体回复、执行流程和结果表格
 */
import { Bookmark, Pencil, Bot, Code2, Copy, Sparkles, ThumbsDown, ThumbsUp, UserRound } from "lucide-react";
import { ChartCard } from "./ChartCard";
import { ResultTable } from "./ResultTable";
import { StepRail } from "./StepRail";
import { cn, formatTime, toClipboardText } from "../lib/format";
import type { ChatMessage } from "../types/agent";

type MessageBubbleProps = {
    message: ChatMessage;
    saved?: boolean;
    onNotice?: (message: string) => void;
    onSave?: (q: string) => void;
    onSelectSuggestion?: (question: string) => void;
    onFeedback?: (message: ChatMessage, rating: "up" | "down") => void;
};

export function MessageBubble({
    message,
    onSelectSuggestion,
    onFeedback,
    saved,
    onSave,
    onNotice,
}: MessageBubbleProps) {
    const isUser = message.role === "user";

    const copy = async () => {
        const text = message.result ? toClipboardText(message.result) : (message.summary ?? message.content);
        try {
            await navigator.clipboard.writeText(text);
            onNotice?.(message.result ? "已复制全部结果" : "已复制回答");
        } catch {
            onNotice?.("复制失败，请检查剪贴板权限");
        }
    };

    return (
        <article className={cn("group flex gap-3", isUser && "justify-end")}>
            {!isUser && (
                <div className="mt-1 grid h-9 w-9 shrink-0 place-items-center rounded-full bg-ink text-parchment">
                    <Bot className="h-4 w-4" aria-hidden="true" />
                </div>
            )}

            <div className={cn("min-w-0 max-w-[920px] flex-1", isUser && "flex max-w-[760px] justify-end")}>
                <div
                    className={cn(
                        "relative min-w-0 rounded-2xl border px-4 py-3 shadow-line",
                        isUser ? "border-moss bg-moss text-white" : "border-ink/10 bg-white text-ink",
                    )}
                >
                    <div className="flex items-start justify-between gap-3">
                        <p className="whitespace-pre-wrap text-[15px] leading-7">{message.content}</p>
                        {!isUser && message.status !== "streaming" && (
                            <button
                                type="button"
                                onClick={copy}
                                className="shrink-0 rounded-full p-1.5 text-ink/45 opacity-75 outline-none transition hover:bg-ink/5 hover:text-ink focus:opacity-100 focus:ring-2 focus:ring-moss/40 group-hover:opacity-100"
                                title={message.result ? "复制全部结果" : "复制回答"}
                                aria-label={message.result ? "复制全部结果" : "复制回答"}
                            >
                                <Copy className="h-4 w-4" aria-hidden="true" />
                            </button>
                        )}
                    </div>

                    {message.error && (
                        <div className="mt-3 border border-tomato/30 bg-tomato/10 px-3 py-2 text-sm text-tomato">
                            {message.error}
                        </div>
                    )}

                    {!isUser && <StepRail steps={message.steps} />}
                    {!isUser && message.sql && (
                        <details className="mt-3 border border-ink/10 bg-white/70">
                            <summary className="flex cursor-pointer select-none items-center gap-1.5 px-3 py-2 text-xs font-medium text-ink/55 transition hover:text-ink">
                                <Code2 className="h-3.5 w-3.5 text-moss" aria-hidden="true" />
                                查看本次执行的 SQL
                            </summary>
                            <pre className="overflow-x-auto border-t border-ink/10 bg-ink/[0.03] px-3 py-2.5 font-mono text-[11px] leading-5 text-ink/75">
                                {message.sql}
                            </pre>
                        </details>
                    )}
                    {!isUser && message.chart && <ChartCard spec={message.chart} />}
                    {!isUser && message.result !== undefined && <ResultTable data={message.result} />}

                    {!isUser && message.summary && (
                        <div className="mt-3 whitespace-pre-wrap border border-moss/25 bg-moss/10 px-3 py-2.5 text-sm leading-6 text-ink/85">
                            {message.summary}
                        </div>
                    )}

                    {!isUser && message.suggestions && message.suggestions.length > 0 && (
                        <div className="mt-3 flex flex-wrap items-center gap-2">
                            <span className="inline-flex items-center gap-1 text-xs text-ink/50">
                                <Sparkles className="h-3.5 w-3.5 text-moss" aria-hidden="true" />
                                推荐追问：
                            </span>
                            {message.suggestions.map((item) => (
                                <button
                                    key={item}
                                    type="button"
                                    onClick={() => onSelectSuggestion?.(item)}
                                    className="rounded-full border border-moss/30 bg-white/80 px-3 py-1 text-xs text-moss transition hover:bg-moss hover:text-white"
                                >
                                    {item}
                                </button>
                            ))}
                        </div>
                    )}

                    <div
                        className={cn(
                            "mt-3 flex items-center justify-between text-xs",
                            isUser ? "text-parchment/55" : "text-ink/45",
                        )}
                    >
                        <span>{formatTime(message.createdAt)}</span>
                        {isUser && (
                            <div className="ml-4 flex items-center gap-3 text-white/85">
                                <button
                                    title="编辑后再问"
                                    aria-label="编辑后再问"
                                    onClick={() => onSelectSuggestion?.(message.content)}
                                >
                                    <Pencil size={15} />
                                </button>
                                <button
                                    title={saved ? "取消收藏" : "收藏问题"}
                                    aria-label={saved ? "取消收藏" : "收藏问题"}
                                    aria-pressed={saved}
                                    onClick={() => onSave?.(message.content)}
                                >
                                    <Bookmark size={15} fill={saved ? "currentColor" : "none"} />
                                </button>
                            </div>
                        )}
                        {!isUser && message.status !== "streaming" && onFeedback && (
                            <div className="flex items-center gap-1">
                                <button
                                    type="button"
                                    onClick={() => onFeedback(message, "up")}
                                    className={cn(
                                        "rounded p-1 transition hover:bg-ink/5",
                                        message.feedback === "up"
                                            ? "text-moss"
                                            : "text-ink/40 hover:text-ink",
                                    )}
                                    title="结果准确"
                                    aria-label="结果准确"
                                >
                                    <ThumbsUp className="h-3.5 w-3.5" aria-hidden="true" />
                                </button>
                                <button
                                    type="button"
                                    onClick={() => onFeedback(message, "down")}
                                    className={cn(
                                        "rounded p-1 transition hover:bg-ink/5",
                                        message.feedback === "down"
                                            ? "text-tomato"
                                            : "text-ink/40 hover:text-ink",
                                    )}
                                    title="结果有误"
                                    aria-label="结果有误"
                                >
                                    <ThumbsDown className="h-3.5 w-3.5" aria-hidden="true" />
                                </button>
                            </div>
                        )}
                    </div>
                </div>
            </div>

            {isUser && (
                <div className="mt-1 grid h-9 w-9 shrink-0 place-items-center rounded-full bg-moss text-white">
                    <UserRound className="h-4 w-4" aria-hidden="true" />
                </div>
            )}
        </article>
    );
}
