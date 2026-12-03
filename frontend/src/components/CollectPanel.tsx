/**
 * 知识库更新面板
 * 侧栏按钮触发后端 采集->入库 后台作业，运行期间轮询状态并展示结果摘要
 */
import { RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { fetchCollectStatus, triggerCollect, type CollectJobState } from "../lib/agentApi";
import { cn } from "../lib/format";

const POLL_INTERVAL_MS = 2000;

function summarize(state: CollectJobState): string {
  if (state.status === "idle") return "尚未运行";
  if (state.status === "running") return "采集中，完成后自动更新知识库…";
  if (state.status === "failed") return `失败：${state.error ?? "未知错误"}`;

  const collect = state.stages.collect;
  const pipeline = state.stages.pipeline;
  const parts: string[] = [];
  if (collect) {
    parts.push(`新抓取 ${collect.fetched ?? 0} 页`);
    if ((collect.resumed_from_manifest ?? 0) > 0) {
      parts.push(`断点续用 ${collect.resumed_from_manifest}`);
    }
    const warningCount = collect.warnings?.length ?? 0;
    if (warningCount > 0) {
      parts.push(`⚠ 来源告警 ${warningCount} 条`);
    }
  }
  if (pipeline) {
    parts.push(`入库 ${pipeline.active ?? 0}`);
    const unchanged = pipeline.unchanged ?? 0;
    if (unchanged > 0) parts.push(`未变化复用 ${unchanged}`);
    const deactivated = pipeline.deactivated?.length ?? 0;
    if (deactivated > 0) parts.push(`下架 ${deactivated}`);
    const reviewCount = pipeline.review?.length ?? 0;
    if (reviewCount > 0) parts.push(`待人工审核 ${reviewCount}`);
    const excluded = pipeline.excluded ?? 0;
    if (excluded > 0) parts.push(`排除 ${excluded}`);
  }
  return `完成：${parts.join("，")}`;
}

export function CollectPanel({ disabled }: { disabled?: boolean }) {
  const [state, setState] = useState<CollectJobState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const pollTimerRef = useRef<number | null>(null);

  // 运行期间每 2 秒轮询一次状态；进入终态自动停止
  useEffect(() => {
    if (state?.status !== "running") return;
    pollTimerRef.current = window.setInterval(async () => {
      try {
        setState(await fetchCollectStatus());
      } catch {
        // 轮询失败静默，下一轮继续
      }
    }, POLL_INTERVAL_MS);
    return () => {
      if (pollTimerRef.current !== null) {
        window.clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    };
  }, [state?.status]);

  // 首次挂载拉取一次当前状态，刷新页面后不丢上次结果
  useEffect(() => {
    fetchCollectStatus()
      .then(setState)
      .catch(() => undefined);
  }, []);

  const isRunning = state?.status === "running";

  const onTrigger = async () => {
    setError(null);
    try {
      const next = await triggerCollect();
      setState(next);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <section>
      <button
        type="button"
        onClick={onTrigger}
        disabled={disabled || isRunning}
        className="flex h-11 w-full items-center justify-center gap-2 border border-ink/15 bg-white/50 text-sm font-semibold text-ink transition hover:border-moss/35 hover:bg-white/80 disabled:cursor-not-allowed disabled:opacity-55"
        title="触发采集器抓取最新商品数据并更新检索知识库"
      >
        <RefreshCw
          className={cn("h-4 w-4", isRunning && "animate-spin")}
          aria-hidden="true"
        />
        {isRunning ? "知识库更新中…" : "更新知识库"}
      </button>
      <div
        className={cn(
          "mt-2 px-1 text-xs leading-5",
          state?.status === "failed" ? "text-tomato" : "text-ink/50",
        )}
      >
        {error ?? summarize(state ?? { status: "idle" } as CollectJobState)}
      </div>
    </section>
  );
}
