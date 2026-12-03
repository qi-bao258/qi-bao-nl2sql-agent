/**
 * 智能体执行流程图组件
 * 按 LangGraph 节点拓扑展示各步骤状态
 */
import { Check, Circle, LoaderCircle, TriangleAlert, X } from "lucide-react";
import { cn } from "../lib/format";
import type { ProgressStatus, StepState } from "../types/agent";

type FlowStatus = ProgressStatus | "pending";

type FlowNode = {
  step: string;
  x: number;
  y: number;
  w?: number;
};

const nodes: FlowNode[] = [
  { step: "改写问题", x: 410, y: 20 },
  { step: "抽取关键词", x: 410, y: 84 },
  { step: "召回字段信息", x: 150, y: 176 },
  { step: "召回指标信息", x: 410, y: 176 },
  { step: "召回字段取值", x: 670, y: 176 },
  { step: "合并召回信息", x: 410, y: 278 },
  { step: "过滤指标信息", x: 290, y: 382 },
  { step: "过滤表信息", x: 530, y: 382 },
  { step: "添加额外上下文", x: 410, y: 486, w: 176 },
  { step: "生成SQL", x: 410, y: 590 },
  { step: "校验SQL", x: 410, y: 694 },
  { step: "校正SQL", x: 670, y: 694 },
  { step: "执行SQL", x: 410, y: 788 },
];

const connectors = [
  "M410 60 L410 78",
  "M410 124 L410 148 L150 148 L150 170",
  "M410 124 L410 170",
  "M410 124 L410 148 L670 148 L670 170",
  "M150 216 L150 242 L410 242 L410 272",
  "M410 216 L410 272",
  "M670 216 L670 242 L410 242 L410 272",
  "M410 318 L410 346 L290 346 L290 376",
  "M410 318 L410 346 L530 346 L530 376",
  "M290 422 L290 450 L410 450 L410 480",
  "M530 422 L530 450 L410 450 L410 480",
  "M410 526 L410 584",
  "M410 630 L410 688",
  "M410 734 L410 782",
  "M488 714 L586 714",
  "M670 734 L670 760 L410 760 L410 782",
];

const branchLabels = [
  { text: "有误", x: 530, y: 706 },
  { text: "无误", x: 366, y: 768 },
];

function getStatusMap(steps: StepState[]) {
  return steps.reduce<Record<string, StepState>>((map, item) => {
    map[item.step] = item;
    return map;
  }, {});
}

function statusFor(step: string, map: Record<string, StepState>): FlowStatus {
  return map[step]?.status ?? "pending";
}

function NodeIcon({ status }: { status: FlowStatus }) {
  if (status === "running") {
    return <LoaderCircle className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />;
  }

  if (status === "success") {
    return <Check className="h-3.5 w-3.5" aria-hidden="true" />;
  }

  if (status === "error") {
    return <X className="h-3.5 w-3.5" aria-hidden="true" />;
  }

  // 降级：该路召回失败但链路继续，用警示图标提示结果可能不完整
  if (status === "degraded") {
    return <TriangleAlert className="h-3.5 w-3.5" aria-hidden="true" />;
  }

  return <Circle className="h-3.5 w-3.5" aria-hidden="true" />;
}

function FlowNodeCard({ node, status }: { node: FlowNode; status: FlowStatus }) {
  const width = node.w ?? 156;

  return (
    <div
      className="absolute -translate-x-1/2"
      style={{ left: node.x, top: node.y, width }}
    >
      <div
        className={cn(
          "flex h-10 items-center gap-2 border px-3 text-sm font-semibold shadow-line transition",
          status === "pending" && "border-ink/10 bg-white/55 text-ink/45",
          status === "running" && "border-brass/45 bg-brass/15 text-ink",
          status === "success" && "border-moss/25 bg-moss/10 text-ink",
          status === "error" && "border-tomato/35 bg-tomato/10 text-tomato",
          status === "degraded" && "border-brass/45 bg-brass/15 text-brass",
        )}
      >
        <span
          className={cn(
            "grid h-6 w-6 shrink-0 place-items-center rounded-full",
            status === "pending" && "bg-ink/5 text-ink/35",
            status === "running" && "bg-brass/20 text-brass",
            status === "success" && "bg-moss/15 text-moss",
            status === "error" && "bg-tomato/15 text-tomato",
            status === "degraded" && "bg-brass/20 text-brass",
          )}
        >
          <NodeIcon status={status} />
        </span>
        <span className="min-w-0 flex-1 truncate">{node.step}</span>
      </div>
    </div>
  );
}

export function StepRail({ steps = [] }: { steps?: StepState[] }) {
  if (steps.length === 0) return null;

  const statusMap = getStatusMap(steps);

  return (
    <section className="mt-4 border border-ink/10 bg-white/40 px-3 py-4 shadow-line">
      <div className="mb-3 flex items-center justify-between gap-3 px-1">
        <div className="text-sm font-semibold text-ink">执行流程</div>
        <div className="text-xs text-ink/45">LangGraph</div>
      </div>

      <div className="overflow-x-auto">
        <div className="relative mx-auto h-[844px] w-[820px]">
          <svg
            className="pointer-events-none absolute inset-0 h-full w-full"
            viewBox="0 0 820 844"
            fill="none"
            aria-hidden="true"
          >
            <defs>
              <marker
                id="flow-arrow"
                markerHeight="8"
                markerWidth="8"
                orient="auto"
                refX="6"
                refY="4"
              >
                <path d="M0 0 L8 4 L0 8 Z" fill="rgba(32,32,29,0.58)" />
              </marker>
            </defs>
            {connectors.map((path) => (
              <path
                key={path}
                d={path}
                stroke="rgba(32,32,29,0.5)"
                strokeWidth="1.5"
                markerEnd="url(#flow-arrow)"
              />
            ))}
            {branchLabels.map((label) => (
              <text
                key={label.text}
                x={label.x}
                y={label.y}
                fill="rgba(32,32,29,0.62)"
                fontSize="13"
                fontWeight="600"
              >
                {label.text}
              </text>
            ))}
          </svg>

          {nodes.map((node) => (
            <FlowNodeCard
              key={node.step}
              node={node}
              status={statusFor(node.step, statusMap)}
            />
          ))}
        </div>
      </div>
    </section>
  );
}
