/**
 * 数据总览弹窗（双 Tab）
 * - 数仓数据：Agent 问数执行层的数据源（各表行数概览 + 商品维度样例），
 *   按登录角色走对应 schema，analyst 自动看到脱敏视图
 * - 知识库数据：商品知识库当前入库记录（召回层真相源）
 * 与 HelpDialog 保持同一套弹窗布局与交互（遮罩/Escape/关闭按钮）
 */
import { AlertTriangle, CheckCircle2, Database, Loader2, RefreshCw, Upload, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchDwOverview,
  fetchProducts,
  importDwData,
  type DwOverviewResponse,
  type ImportIssue,
  type ImportRejectedError,
  type ProductRecord,
} from "../lib/agentApi";
import { cn } from "../lib/format";
import { loadAuth } from "../lib/auth";

type ProductDataDialogProps = {
  open: boolean;
  onClose: () => void;
};

type TabKey = "dw" | "kb";

type DwLoadState =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "ready"; overview: DwOverviewResponse };

type KbLoadState =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "ready"; products: ProductRecord[]; total: number };

/** 数仓表 -> 中文展示名（行数概览用） */
const DW_TABLE_LABELS: Record<string, { label: string; kind: "fact" | "dim" }> = {
  fact_order: { label: "订单事实表", kind: "fact" },
  fact_refund: { label: "退款事实表", kind: "fact" },
  dim_product: { label: "商品维度", kind: "dim" },
  dim_customer: { label: "客户维度", kind: "dim" },
  dim_region: { label: "地区维度", kind: "dim" },
  dim_channel: { label: "渠道维度", kind: "dim" },
  dim_date: { label: "日期维度", kind: "dim" },
};

/** 商品状态 -> 展示标签 */
const STATUS_LABELS: Record<string, { label: string; className: string }> = {
  active: { label: "已入库", className: "bg-moss/15 text-moss" },
  pending: { label: "待处理", className: "bg-amber-500/15 text-amber-700" },
  review: { label: "待人工审核", className: "bg-amber-500/15 text-amber-700" },
  excluded: { label: "已排除", className: "bg-ink/10 text-ink/50" },
  inactive: { label: "已下架", className: "bg-ink/10 text-ink/50" },
};

function statusBadge(status: string) {
  const meta = STATUS_LABELS[status] ?? {
    label: status,
    className: "bg-ink/10 text-ink/50",
  };
  return (
    <span className={cn("px-1.5 py-0.5 text-[11px] font-medium", meta.className)}>
      {meta.label}
    </span>
  );
}

function formatPrice(priceRange: ProductRecord["price_range"]) {
  if (priceRange.min == null) return null;
  const currency = priceRange.currency === "CNY" || !priceRange.currency ? "¥" : priceRange.currency;
  if (priceRange.max != null && priceRange.max !== priceRange.min) {
    return `${currency}${priceRange.min} ~ ${currency}${priceRange.max}`;
  }
  return `${currency}${priceRange.min}`;
}

/** 状态行：加载中 / 加载失败 / 空数据 三种提示 */
function StatusBlock({
  icon,
  message,
  onRetry,
}: {
  icon: React.ReactNode;
  message: string;
  onRetry?: () => void;
}) {
  return (
    <div className="flex flex-col items-center gap-3 border border-dashed border-ink/15 px-6 py-10 text-center">
      {icon}
      <p className="text-[13px] leading-5 text-ink/55">{message}</p>
      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="inline-flex h-9 items-center gap-1.5 border border-ink/15 bg-white/50 px-4 text-sm font-medium text-ink transition hover:border-moss/35 hover:bg-white/80"
        >
          <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
          重试
        </button>
      ) : null}
    </div>
  );
}

/** 导入结果状态：空闲 / 上传中 / 成功 / 被拒绝（带行级错误定位） */
type ImportState =
  | { kind: "idle" }
  | { kind: "uploading"; fileName: string }
  | {
      kind: "success";
      fileName: string;
      insertedRows: number;
      totalRows: number;
      ignoredHeaders: string[];
      durationMs: number;
    }
  | { kind: "rejected"; message: string; issues: ImportIssue[]; totalRows: number };

/** 导入面板（仅 admin 可见）：选文件 -> 上传 -> 成功摘要或行级错误明细 */
function ImportPanel({ onImported }: { onImported: () => void }) {
  const [state, setState] = useState<ImportState>({ kind: "idle" });
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);

  const pickFile = (file: File | null) => {
    setSelectedFile(file);
    setState({ kind: "idle" });
  };

  const upload = async () => {
    if (!selectedFile) return;
    setState({ kind: "uploading", fileName: selectedFile.name });
    try {
      const result = await importDwData("fact_order", selectedFile);
      setState({
        kind: "success",
        fileName: selectedFile.name,
        insertedRows: result.inserted_rows,
        totalRows: result.total_rows,
        ignoredHeaders: result.ignored_headers,
        durationMs: result.duration_ms,
      });
      setSelectedFile(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
      onImported();
    } catch (error) {
      const rejected = error as ImportRejectedError;
      setState({
        kind: "rejected",
        message: error instanceof Error ? error.message : String(error),
        issues: rejected.issues ?? [],
        totalRows: rejected.totalRows ?? 0,
      });
    }
  };

  return (
    <div className="border border-ink/10 bg-white/60 px-4 py-3">
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="text-xs font-medium text-ink">导入订单数据</div>
          <div className="mt-0.5 text-[11px] leading-4.5 text-ink/45">
            支持 .csv / .xlsx（UTF-8 或 GBK 编码）。表头可用中文别名（订单号、客户ID、商品ID、
            下单日期、区域ID、渠道ID、数量、金额）。严格校验：任何一行有问题整批不写入。
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <input
            ref={fileInputRef}
            type="file"
            accept=".csv,.xlsx"
            className="hidden"
            onChange={(event) => pickFile(event.target.files?.[0] ?? null)}
          />
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            className="h-8 border border-ink/15 bg-white px-3 text-xs font-medium text-ink transition hover:border-moss/40 hover:bg-white/80"
            disabled={state.kind === "uploading"}
          >
            选择文件
          </button>
          <button
            type="button"
            onClick={() => void upload()}
            className={cn(
              "inline-flex h-8 items-center gap-1.5 px-3 text-xs font-medium transition",
              selectedFile && state.kind !== "uploading"
                ? "bg-moss text-parchment hover:bg-moss/85"
                : "cursor-not-allowed bg-ink/10 text-ink/40",
            )}
            disabled={!selectedFile || state.kind === "uploading"}
          >
            {state.kind === "uploading" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
            ) : (
              <Upload className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            {state.kind === "uploading" ? "导入中…" : "开始导入"}
          </button>
        </div>
      </div>
      {selectedFile && state.kind !== "uploading" ? (
        <div className="mt-2 text-[11px] text-ink/55">已选择：{selectedFile.name}</div>
      ) : null}
      {state.kind === "uploading" ? (
        <div className="mt-2 text-[11px] text-ink/55">正在导入 {state.fileName}，请稍候…</div>
      ) : null}
      {state.kind === "success" ? (
        <div className="mt-3 flex items-start gap-2 border border-moss/30 bg-moss/10 px-3 py-2.5">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-moss" aria-hidden="true" />
          <div className="text-[11px] leading-4.5 text-ink/75">
            导入成功：{state.fileName} 共 {state.totalRows} 行，全部写入（耗时
            {(state.durationMs / 1000).toFixed(1)}s）。
            {state.ignoredHeaders.length > 0
              ? `未识别的表头列已忽略：${state.ignoredHeaders.join("、")}。`
              : ""}
          </div>
        </div>
      ) : null}
      {state.kind === "rejected" ? (
        <div className="mt-3 border border-tomato/30 bg-tomato/8 px-3 py-2.5">
          <div className="flex items-start gap-2">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-tomato" aria-hidden="true" />
            <div className="text-[11px] leading-4.5 text-ink/75">
              {state.message}
              {state.totalRows > 0 ? `（文件共 ${state.totalRows} 行，未写入任何数据）` : ""}
            </div>
          </div>
          {state.issues.length > 0 ? (
            <div className="mt-2 max-h-48 overflow-y-auto border border-ink/10 bg-white">
              <table className="w-full text-left text-[11px]">
                <thead>
                  <tr className="border-b border-ink/10 text-ink/50">
                    <th className="px-2 py-1.5 font-medium">行号</th>
                    <th className="px-2 py-1.5 font-medium">字段</th>
                    <th className="px-2 py-1.5 font-medium">原值</th>
                    <th className="px-2 py-1.5 font-medium">问题</th>
                  </tr>
                </thead>
                <tbody>
                  {state.issues.map((issue, index) => (
                    <tr key={index} className="border-b border-ink/5 last:border-0">
                      <td className="px-2 py-1.5 font-mono text-ink/60">
                        {issue.row ?? "—"}
                      </td>
                      <td className="px-2 py-1.5 font-mono text-ink/70">{issue.field ?? "—"}</td>
                      <td className="max-w-28 truncate px-2 py-1.5 text-ink/60" title={issue.value ?? ""}>
                        {issue.value ?? "—"}
                      </td>
                      <td className="px-2 py-1.5 text-ink/75">{issue.message}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

/** 数仓数据 Tab：表行数概览 + 商品维度样例（admin 附加导入入口） */
function DwPanel({
  state,
  onRetry,
  onImported,
}: {
  state: DwLoadState;
  onRetry: () => void;
  onImported: () => void;
}) {
  const isAdmin = loadAuth()?.role === "admin";

  if (state.kind === "loading") {
    return (
      <StatusBlock
        icon={<Loader2 className="h-6 w-6 animate-spin text-ink/35" aria-hidden="true" />}
        message="正在加载数仓概览…"
      />
    );
  }
  if (state.kind === "error") {
    return (
      <StatusBlock
        icon={<span className="text-2xl text-tomato">✕</span>}
        message={state.message}
        onRetry={onRetry}
      />
    );
  }

  const { tables, products } = state.overview;
  return (
    <div className="space-y-5">
      {/* 导入入口：仅 admin 可见（analyst 对数仓只读） */}
      {isAdmin ? <ImportPanel onImported={onImported} /> : null}

      {/* 表行数概览 */}
      <div>
        <div className="mb-2 text-xs font-medium text-ink/55">表行数概览</div>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {tables.map((table) => {
            const meta = DW_TABLE_LABELS[table.name] ?? { label: table.name, kind: "dim" as const };
            return (
              <div
                key={table.name}
                className="border border-ink/10 bg-white/60 px-3 py-2.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-xs text-ink/60" title={table.name}>
                    {meta.label}
                  </span>
                  <span
                    className={cn(
                      "px-1 py-px text-[10px] font-medium",
                      meta.kind === "fact" ? "bg-moss/15 text-moss" : "bg-ink/8 text-ink/50",
                    )}
                  >
                    {meta.kind === "fact" ? "事实" : "维度"}
                  </span>
                </div>
                <div className="mt-1 font-mono text-lg font-semibold leading-6 text-ink">
                  {table.rows.toLocaleString()}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* 商品维度样例 */}
      <div>
        <div className="mb-2 text-xs font-medium text-ink/55">
          商品维度样例（dim_product 前 {products.length} 条）
        </div>
        {products.length === 0 ? (
          <StatusBlock
            icon={<Database className="h-6 w-6 text-ink/25" aria-hidden="true" />}
            message="数仓暂无商品维度数据。运行 fixtures 生成器重建数仓后这里会展示样例。"
          />
        ) : (
          <div className="overflow-x-auto border border-ink/10 bg-white/60">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-ink/10 text-ink/50">
                  <th className="px-3 py-2 font-medium">商品编码</th>
                  <th className="px-3 py-2 font-medium">商品名称</th>
                  <th className="px-3 py-2 font-medium">品类</th>
                  <th className="px-3 py-2 font-medium">品牌</th>
                </tr>
              </thead>
              <tbody>
                {products.map((product) => (
                  <tr key={product.product_id} className="border-b border-ink/5 last:border-0">
                    <td className="px-3 py-2 font-mono text-ink/70">{product.product_id}</td>
                    <td className="px-3 py-2 font-medium text-ink">{product.product_name}</td>
                    <td className="px-3 py-2 text-ink/60">{product.category}</td>
                    <td className="px-3 py-2 text-ink/60">{product.brand}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

export function ProductDataDialog({ open, onClose }: ProductDataDialogProps) {
  const [tab, setTab] = useState<TabKey>("dw");
  const [dwState, setDwState] = useState<DwLoadState>({ kind: "loading" });
  const [kbState, setKbState] = useState<KbLoadState>({ kind: "loading" });

  const loadDw = useCallback(async () => {
    setDwState({ kind: "loading" });
    try {
      const overview = await fetchDwOverview();
      setDwState({ kind: "ready", overview });
    } catch (error) {
      setDwState({
        kind: "error",
        message: `数仓概览加载失败：${error instanceof Error ? error.message : String(error)}`,
      });
    }
  }, []);

  const loadKb = useCallback(async () => {
    setKbState({ kind: "loading" });
    try {
      const response = await fetchProducts();
      setKbState({ kind: "ready", products: response.products, total: response.total });
    } catch (error) {
      setKbState({
        kind: "error",
        message: `商品数据加载失败：${error instanceof Error ? error.message : String(error)}`,
      });
    }
  }, []);

  // 每次打开都重新拉取，保证两个 Tab 看到的都是当前状态
  useEffect(() => {
    if (open) {
      void loadDw();
      void loadKb();
    }
  }, [open, loadDw, loadKb]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const kbCounts =
    kbState.kind === "ready"
      ? kbState.products.reduce<Record<string, number>>((acc, product) => {
          acc[product.status] = (acc[product.status] ?? 0) + 1;
          return acc;
        }, {})
      : {};

  const subtitle =
    tab === "dw"
      ? dwState.kind === "ready"
        ? "问数回答的数据来源 · 按角色权限展示"
        : "Agent 问数的执行层数据源（只读视图）"
      : kbState.kind === "ready"
        ? `知识库共 ${kbState.total} 条记录${
            Object.keys(kbCounts).length > 0
              ? ` · ${Object.entries(kbCounts)
                  .map(([status, count]) => `${STATUS_LABELS[status]?.label ?? status} ${count}`)
                  .join(" · ")}`
              : ""
          }`
        : "商品知识库真相源（只读视图）";

  const tabButton = (key: TabKey, label: string) => (
    <button
      key={key}
      type="button"
      onClick={() => setTab(key)}
      className={cn(
        "h-7 border px-3 text-xs font-medium transition",
        tab === key
          ? "border-moss/40 bg-moss/15 text-moss"
          : "border-transparent text-ink/50 hover:text-ink",
      )}
      aria-pressed={tab === key}
    >
      {label}
    </button>
  );

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/45 px-4 backdrop-blur-sm"
      onClick={onClose}
      role="presentation"
    >
      <div
        className="flex max-h-[85vh] w-full max-w-2xl flex-col border border-ink/15 bg-parchment shadow-panel"
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label="数据总览"
      >
        <div className="flex shrink-0 items-start justify-between border-b border-ink/10 px-5 py-4">
          <div>
            <div className="flex items-center gap-2 text-base font-semibold text-ink">
              <Database className="h-4 w-4 text-moss" aria-hidden="true" />
              数据总览
            </div>
            <div className="mt-0.5 text-xs text-ink/45">{subtitle}</div>
            {/* Tab 切换：数仓数据为默认，与问数主链路保持一致 */}
            <div className="mt-3 flex items-center gap-1" role="tablist">
              {tabButton("dw", "数仓数据")}
              {tabButton("kb", "知识库数据")}
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="grid h-8 w-8 place-items-center rounded-full text-ink/50 transition hover:bg-ink/5 hover:text-ink"
            title="关闭"
            aria-label="关闭"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          {tab === "dw" ? (
            <DwPanel state={dwState} onRetry={loadDw} onImported={loadDw} />
          ) : kbState.kind === "loading" ? (
            <StatusBlock
              icon={<Loader2 className="h-6 w-6 animate-spin text-ink/35" aria-hidden="true" />}
              message="正在加载商品数据…"
            />
          ) : kbState.kind === "error" ? (
            <StatusBlock
              icon={<span className="text-2xl text-tomato">✕</span>}
              message={kbState.message}
              onRetry={loadKb}
            />
          ) : kbState.products.length === 0 ? (
            <StatusBlock
              icon={<Database className="h-6 w-6 text-ink/25" aria-hidden="true" />}
              message="知识库还没有商品数据。点击侧栏「更新知识库」采集并入库后，这里会展示已加载的商品信息。"
            />
          ) : (
            <ul className="space-y-2">
              {kbState.products.map((product) => {
                const price = formatPrice(product.price_range);
                const attributeText = Object.entries(product.attributes)
                  .slice(0, 4)
                  .map(([key, value]) => `${key}:${value}`)
                  .join(" · ");
                return (
                  <li
                    key={product.id}
                    className="border border-ink/10 bg-white/60 px-4 py-3 transition hover:border-moss/35 hover:bg-white/80"
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <div className="truncate text-sm font-medium leading-5 text-ink" title={product.name}>
                          {product.name || "（无名称）"}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-ink/50">
                          {product.brand ? <span>{product.brand}</span> : null}
                          {product.category ? (
                            <span className="bg-moss/10 px-1.5 py-0.5 text-moss">{product.category}</span>
                          ) : null}
                          {price ? <span className="font-medium text-ink/70">{price}</span> : null}
                          {product.source_domain ? <span>{product.source_domain}</span> : null}
                        </div>
                      </div>
                      {statusBadge(product.status)}
                    </div>
                    {attributeText ? (
                      <div className="mt-1.5 truncate text-[11px] text-ink/40" title={attributeText}>
                        {attributeText}
                      </div>
                    ) : null}
                    {product.review_summary ? (
                      <div className="mt-1 line-clamp-2 text-[11px] leading-4.5 text-ink/45">
                        {product.review_summary}
                      </div>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          )}
        </div>

        <div className="shrink-0 border-t border-ink/10 px-5 py-3 text-right">
          <button
            type="button"
            onClick={onClose}
            className="h-9 border border-ink/15 bg-ink px-4 text-sm font-medium text-parchment transition hover:bg-soot"
          >
            关闭
          </button>
        </div>
      </div>
    </div>
  );
}
