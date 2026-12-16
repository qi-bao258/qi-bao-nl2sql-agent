/**
 * 智能体类型定义
 * 定义问数智能体前端使用的 SSE 事件、流程步骤和聊天消息类型
 */
export type ProgressStatus = "running" | "success" | "error" | "degraded";

export type ProgressEvent = {
  type: "progress";
  step: string;
  status: ProgressStatus;
};

export type ResultEvent = {
  type: "result";
  atLimit?: boolean;
  data: unknown;
  // 实际执行的 SQL（run_sql 节点附带），供前端「查看SQL」展示
  sql?: string;
};

export type ErrorEvent = {
  type: "error";
  message: string;
};

export type SummaryEvent = {
  type: "summary";
  text: string;
};

export type ChartType = "bar" | "line" | "pie";

export type ChartDatum = {
  label: string;
  value: number;
};

export type ChartSpec = {
  chartType: ChartType;
  allowPie?: boolean;
  xKey: string;
  yKey: string;
  title: string;
  data: ChartDatum[];
};

export type ChartEvent = {
  type: "chart";
  spec: ChartSpec;
};

export type SuggestionsEvent = {
  type: "suggestions";
  items: string[];
};

export type AgentEvent =
  | ProgressEvent
  | ResultEvent
  | ErrorEvent
  | SummaryEvent
  | ChartEvent
  | SuggestionsEvent;

export type StepState = {
  step: string;
  status: ProgressStatus;
  updatedAt: number;
};

export type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  createdAt: number;
  status?: "streaming" | "done" | "error";
  steps?: StepState[];
  result?: unknown;
  // 本次回答实际执行的 SQL（来自 result 事件），历史会话一并持久化
  sql?: string;
  // 后端结果解释节点生成的自然语言结论
  summary?: string;
  // 后端推荐的可视化图表规格
  chart?: ChartSpec;
  // 推荐追问建议
  suggestions?: string[];
  // 用户反馈（点赞/点踩）
  feedback?: "up" | "down";
  error?: string;
};
