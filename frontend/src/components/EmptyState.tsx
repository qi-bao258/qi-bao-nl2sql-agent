/**
 * 首页空状态组件
 * 展示产品入口信息和可点击的示例问数问题
 */
import { Database, LineChart, Search, Sparkles } from "lucide-react";

type EmptyStateProps = {
  examples: string[];
  onUseExample: (example: string) => void;
};

const highlights = [
  {
    label: "多路召回",
    icon: Search,
    description: "向量语义 + 关键词混合检索，自动定位相关表与字段",
  },
  {
    label: "SQL 闭环",
    icon: LineChart,
    description: "生成 → 白名单校验 → 执行，失败自动修正（最多 3 次）",
  },
  {
    label: "数据导入",
    icon: Database,
    description: "业务数据 CSV/XLSX 导入数仓，严格校验全有或全无",
  },
];

export function EmptyState({ examples, onUseExample }: EmptyStateProps) {
  return (
    <div className="mx-auto flex min-h-full max-w-5xl flex-col justify-center px-4 py-12">
      <div className="mb-10 max-w-3xl">
        <div className="mb-5 inline-flex items-center gap-2 border border-moss/25 bg-moss/10 px-3 py-1.5 text-sm font-semibold text-moss">
          <Sparkles className="h-4 w-4" aria-hidden="true" />
          Shopkeeper Agent
        </div>
        <h1 className="text-balance text-4xl font-semibold leading-tight text-ink sm:text-6xl">
          电商问数
        </h1>
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        {highlights.map((item) => {
          const Icon = item.icon;
          return (
            <div key={item.label} className="border border-ink/10 bg-white/55 px-4 py-4">
              <Icon className="mb-3 h-5 w-5 text-brass" aria-hidden="true" />
              <div className="text-sm font-semibold text-ink">{item.label}</div>
              <div className="mt-1.5 text-xs leading-5 text-ink/55">{item.description}</div>
            </div>
          );
        })}
      </div>

      <div className="mt-6 grid gap-3 md:grid-cols-2">
        {examples.map((example) => (
          <button
            key={example}
            type="button"
            onClick={() => onUseExample(example)}
            className="min-h-20 border border-ink/10 bg-[#fffaf1]/75 px-4 py-4 text-left text-[15px] leading-6 text-ink transition hover:-translate-y-0.5 hover:border-moss/35 hover:bg-white focus:outline-none focus:ring-2 focus:ring-moss/35"
          >
            {example}
          </button>
        ))}
      </div>
      <div className="mt-3 text-center text-xs text-ink/40">
        点击问题快速填入输入框，可修改后发送
      </div>
    </div>
  );
}
