/**
 * 轻量可视化图表组件
 * 支持柱状图、折线图与环形饼图，并可一键切换图表类型
 */
import { BarChart3, LineChart, PieChart } from "lucide-react";
import { useState } from "react";
import { cn } from "../lib/format";
import type { ChartSpec, ChartType } from "../types/agent";

const PALETTE = [
  "#2e5d4b",
  "#4c846c",
  "#b86b35",
  "#7a5c3d",
  "#5a7d8c",
  "#966b85",
  "#426a5a",
  "#c98b59",
];

function formatCompact(val: number): string {
  if (Math.abs(val) >= 100_000_000) return `${(val / 100_000_000).toFixed(2)}亿`;
  if (Math.abs(val) >= 10_000) return `${(val / 10_000).toFixed(2)}万`;
  return val.toLocaleString("zh-CN", { maximumFractionDigits: Math.abs(val) < 1 ? 6 : 2 });
}

export function ChartCard({ spec }: { spec: ChartSpec }) {
  const [selected, setChartType] = useState<ChartType>(spec.chartType);
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const data = spec.data ?? [];
  if (data.length === 0) return null;

  const minVal = Math.min(0, ...data.map((d) => d.value));
  const maxVal = Math.max(0, ...data.map((d) => d.value));
  const span = maxVal - minVal || 1;
  const zeroPct = (-minVal / span) * 100;
  const allowPie = spec.allowPie !== false && data.length <= 8 && minVal >= 0 && maxVal > 0;
  const chartType = selected === "pie" && !allowPie ? "bar" : selected;
  const totalVal = data.reduce((acc, d) => acc + Math.max(d.value, 0), 0) || 1;

  return (
    <section className="mt-4 overflow-hidden border border-ink/10 bg-white/75 shadow-line">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-ink/10 px-4 py-2.5">
        <div className="text-sm font-semibold text-ink">{spec.title}</div>
        <div className="flex items-center gap-1 rounded-full border border-ink/10 bg-parchment/60 p-0.5 text-xs">
          {(
            [
              { type: "bar" as const, label: "柱状", Icon: BarChart3 },
              { type: "line" as const, label: "折线", Icon: LineChart },
              { type: "pie" as const, label: "占比", Icon: PieChart },
            ] as const
          ).filter(({ type }) => type !== "pie" || allowPie).map(({ type, label, Icon }) => (
            <button
              key={type}
              type="button"
              onClick={() => setChartType(type)}
              className={cn(
                "flex items-center gap-1 rounded-full px-2.5 py-1 transition",
                chartType === type
                  ? "bg-moss text-white"
                  : "text-ink/60 hover:text-ink",
              )}
            >
              <Icon className="h-3 w-3" aria-hidden="true" />
              {label}
            </button>
          ))}
        </div>
      </div>

      <div className="p-4">
        {chartType === "bar" && (
          <div className="space-y-2.5">
            {data.map((item, idx) => {
              const pct = (Math.abs(item.value) / span) * 100;
              return (
                <div key={`${item.label}-${idx}`} className="group flex items-center gap-3 text-xs">
                  <div className="w-28 shrink-0 truncate text-right text-ink/75" title={item.label}>
                    {item.label}
                  </div>
                  <div className="relative h-6 flex-1 overflow-hidden bg-ink/[0.04]">
                    <div
                      className="absolute h-full transition-all duration-300"
                      style={{
                        width: `${pct}%`,
                        left: String(item.value < 0 ? zeroPct - pct : zeroPct) + "%",
                        backgroundColor: item.value < 0 ? "#ba503d" : PALETTE[idx % PALETTE.length],
                      }}
                    />
                  </div>
                  <div className="w-24 shrink-0 text-right font-mono text-ink/80">
                    {formatCompact(item.value)}
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {chartType === "line" && (
          <div className="w-full overflow-x-auto">
            {(() => {
              const width = Math.max(460, data.length * 56);
              const height = 210;
              const padL = 52;
              const padR = 24;
              const padT = 24;
              const padB = 36;
              const plotW = width - padL - padR;
              const plotH = height - padT - padB;
              const stepX = data.length > 1 ? plotW / (data.length - 1) : plotW / 2;

              const points = data.map((d, i) => {
                const x = data.length > 1 ? padL + i * stepX : padL + plotW / 2;
                const y = padT + plotH - ((d.value - minVal) / span) * plotH;
                return { x, y, ...d };
              });
              const polyline = points.map((p) => `${p.x},${p.y}`).join(" ");

              return (
                <svg viewBox={`0 0 ${width} ${height}`} className="h-[210px] w-full" style={{ minWidth: width }}>
                  {[0, 0.5, 1].map((ratio) => {
                    const y = padT + plotH * (1 - ratio);
                    return (
                      <g key={ratio}>
                        <line
                          x1={padL}
                          y1={y}
                          x2={width - padR}
                          y2={y}
                          stroke="rgba(31,37,33,0.1)"
                          strokeDasharray="3 3"
                        />
                        <text
                          x={padL - 8}
                          y={y + 4}
                          textAnchor="end"
                          className="fill-ink/50 text-[10px]"
                        >
                          {formatCompact(minVal + span * ratio)}
                        </text>
                      </g>
                    );
                  })}
                  <polyline
                    fill="none"
                    stroke="#2e5d4b"
                    strokeWidth="2.5"
                    points={polyline}
                  />
                  {points.map((p, i) => (
                    <g
                      key={`${p.label}-${i}`}
                      onMouseEnter={() => setHoveredIdx(i)}
                      onMouseLeave={() => setHoveredIdx(null)}
                      className="cursor-pointer"
                    >
                      <circle
                        cx={p.x}
                        cy={p.y}
                        r={hoveredIdx === i ? 5.5 : 3.5}
                        fill="#2e5d4b"
                        stroke="#fffaf1"
                        strokeWidth="1.5"
                      />
                      <text
                        x={p.x}
                        y={height - 12}
                        textAnchor="middle"
                        className="fill-ink/65 text-[10px]"
                      >
                        {p.label.length > 8 ? `${p.label.slice(0, 7)}…` : p.label}
                      </text>
                      {(hoveredIdx === i || data.length <= 8) && (
                        <text
                          x={p.x}
                          y={p.y - 9}
                          textAnchor="middle"
                          className="fill-ink text-[10px] font-medium"
                        >
                          {formatCompact(p.value)}
                        </text>
                      )}
                    </g>
                  ))}
                </svg>
              );
            })()}
          </div>
        )}

        {chartType === "pie" && (
          <div className="flex flex-wrap items-center gap-6">
            {(() => {
              const size = 164;
              const cx = size / 2;
              const cy = size / 2;
              const r = 64;
              let startAngle = -Math.PI / 2;

              return (
                <>
                  <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} className="shrink-0">
                    {data.map((d, i) => {
                      const val = Math.max(0, d.value);
                      const sliceAngle = (val / totalVal) * Math.PI * 2;
                      const endAngle = startAngle + sliceAngle;
                      const x1 = cx + r * Math.cos(startAngle);
                      const y1 = cy + r * Math.sin(startAngle);
                      const x2 = cx + r * Math.cos(endAngle);
                      const y2 = cy + r * Math.sin(endAngle);
                      const largeArc = sliceAngle > Math.PI ? 1 : 0;
                      const path =
                        sliceAngle >= Math.PI * 1.999
                          ? `M ${cx} ${cy - r} A ${r} ${r} 0 1 1 ${cx - 0.01} ${cy - r} Z`
                          : `M ${cx} ${cy} L ${x1} ${y1} A ${r} ${r} 0 ${largeArc} 1 ${x2} ${y2} Z`;
                      startAngle = endAngle;
                      return (
                        <path
                          key={`${d.label}-${i}`}
                          d={path}
                          fill={PALETTE[i % PALETTE.length]}
                          stroke="#fffaf1"
                          strokeWidth="1.5"
                        />
                      );
                    })}
                    <circle cx={cx} cy={cy} r={32} fill="#fffaf1" />
                  </svg>
                  <div className="grid flex-1 gap-1.5 text-xs">
                    {data.slice(0, 8).map((d, i) => (
                      <div key={`${d.label}-${i}`} className="flex items-center justify-between gap-3">
                        <span className="flex items-center gap-2 text-ink/80">
                          <span
                            className="inline-block h-2.5 w-2.5 shrink-0 rounded-sm"
                            style={{ backgroundColor: PALETTE[i % PALETTE.length] }}
                          />
                          {d.label}
                        </span>
                        <span className="font-mono text-ink/70">
                          {formatCompact(d.value)} ({((Math.max(0, d.value) / totalVal) * 100).toFixed(1)}%)
                        </span>
                      </div>
                    ))}
                  </div>
                </>
              );
            })()}
          </div>
        )}
      </div>
    </section>
  );
}
