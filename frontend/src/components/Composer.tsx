import { ArrowUp, Bookmark, SlidersHorizontal, Square } from "lucide-react";
import { useLayoutEffect, useRef } from "react";

type Props = {
    value: string;
    isStreaming: boolean;
    saved: boolean;
    onChange: (value: string) => void;
    onSubmit: () => void;
    onStop: () => void;
    onSave: () => void;
    onBuild: () => void;
};

export function Composer({ value, isStreaming, onChange, onSubmit, onStop, onBuild, onSave, saved }: Props) {
    const input = useRef<HTMLTextAreaElement>(null);
    useLayoutEffect(() => {
        if (input.current) {
            input.current.style.height = "auto";
            input.current.style.height = input.current.scrollHeight + "px";
        }
    }, [value]);
    const disabled = !value.trim() || value.trim().length > 500;
    return (
        <form
            className="ask"
            onSubmit={(e) => {
                e.preventDefault();
                if (!disabled && !isStreaming) onSubmit();
            }}
        >
            <textarea
                ref={input}
                id="question"
                aria-label="输入问题"
                rows={2}
                value={value}
                onChange={(e) => onChange(e.target.value)}
                onKeyDown={(e) => {
                    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                    if (e.key === "Enter" && !e.shiftKey) {
                        e.preventDefault();
                        if (!disabled && !isStreaming) onSubmit();
                    }
                }}
                placeholder="例如，2025 年各渠道的销售额是多少？"
            />
            <div className="flex items-center gap-2">
                <button type="button" className="builder-btn" onClick={onBuild}>
                    <SlidersHorizontal size={15} />
                    组合提问
                </button>
                <button
                    type="button"
                    className="tool"
                    disabled={disabled}
                    onClick={onSave}
                    aria-label={saved ? "取消收藏" : "收藏当前问题"}
                    title={saved ? "取消收藏" : "收藏当前问题"}
                    aria-pressed={saved}
                >
                    <Bookmark size={17} fill={saved ? "currentColor" : "none"} />
                </button>
                <div className="ml-auto text-xs text-ink/50">
                    {value.length > 400 ? (
                        <span className={value.trim().length > 500 ? "text-tomato" : ""}>
                            {value.trim().length}/500
                        </span>
                    ) : (
                        <span className="hidden sm:inline">Enter 发送 · Shift + Enter 换行</span>
                    )}
                </div>
                {isStreaming ? (
                    <button type="button" className="send stop" aria-label="停止" onClick={onStop}>
                        <Square size={15} fill="currentColor" />
                    </button>
                ) : (
                    <button type="submit" className="send" aria-label="发送" disabled={disabled}>
                        <ArrowUp size={21} />
                    </button>
                )}
            </div>
        </form>
    );
}
