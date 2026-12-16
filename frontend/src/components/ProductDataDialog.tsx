/**
 * 数据总览弹窗
 * - 数仓数据：Agent 问数执行层的数据源（各表行数概览 + 商品维度样例），
 *   按登录角色走对应 schema，analyst 自动看到脱敏视图
 * - admin 附加导入入口：业务导出文件 -> 电商数仓（严格全有或全无）
 * 与 HelpDialog 保持同一套弹窗布局与交互（遮罩/Escape/关闭按钮）
 */
import { AlertTriangle, CheckCircle2, Database, Download, Loader2, RefreshCw, Upload, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import {
    fetchDwOverview,
    importDwData,
    type DwOverviewResponse,
    type ImportIssue,
    type ImportRejectedError,
} from "../lib/agentApi";
import { cn } from "../lib/format";
import { loadAuth } from "../lib/auth";

type ProductDataDialogProps = {
    open: boolean;
    onClose: () => void;
};

type DwLoadState =
    | { kind: "loading" }
    | { kind: "error"; message: string }
    | { kind: "ready"; overview: DwOverviewResponse };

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
        <div className="rounded-xl border border-ink/10 bg-moss/5 px-4 py-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="min-w-0">
                    <div className="text-sm font-semibold text-ink">导入订单数据</div>
                    <p className="mt-2 text-xs leading-5 text-ink/70">
                        使用 CSV 或 XLSX，保留模板的 8 列表头。下单日期按 YYYYMMDD 填写，各项 ID
                        需与数仓一致。任一行校验失败，整批都不会写入。
                    </p>
                </div>
                <a
                    className="text-action"
                    download="订单导入模板.csv"
                    href={
                        "data:text/csv;charset=utf-8," +
                        encodeURIComponent(
                            "\uFEFF订单号,客户ID,商品ID,下单日期,区域ID,渠道ID,订单数量,订单金额\r\n",
                        )
                    }
                >
                    <Download size={15} />
                    下载 CSV 模板
                </a>
                <div className="flex flex-wrap items-center gap-2">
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
                        className="h-8 rounded-lg border border-ink/15 bg-white px-3 text-xs font-medium text-ink transition hover:border-moss/40 hover:bg-white/80"
                        disabled={state.kind === "uploading"}
                    >
                        选择文件
                    </button>
                    <button
                        type="button"
                        onClick={() => void upload()}
                        className={cn(
                            "inline-flex h-8 rounded-lg items-center gap-1.5 px-3 text-xs font-medium transition",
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
                                            <td className="px-2 py-1.5 font-mono text-ink/70">
                                                {issue.field ?? "—"}
                                            </td>
                                            <td
                                                className="max-w-28 truncate px-2 py-1.5 text-ink/60"
                                                title={issue.value ?? ""}
                                            >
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

/** 数仓数据面板：表行数概览 + 商品维度样例（admin 附加导入入口） */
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
                        const meta = DW_TABLE_LABELS[table.name] ?? {
                            label: table.name,
                            kind: "dim" as const,
                        };
                        return (
                            <div key={table.name} className="border border-ink/10 bg-white/60 px-3 py-2.5">
                                <div className="flex items-center justify-between gap-2">
                                    <span className="truncate text-xs text-ink/60" title={table.name}>
                                        {meta.label}
                                    </span>
                                    <span
                                        className={cn(
                                            "px-1 py-px text-[10px] font-medium",
                                            meta.kind === "fact"
                                                ? "bg-moss/15 text-moss"
                                                : "bg-ink/8 text-ink/50",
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
                                    <tr
                                        key={product.product_id}
                                        className="border-b border-ink/5 last:border-0"
                                    >
                                        <td className="px-3 py-2 font-mono text-ink/70">
                                            {product.product_id}
                                        </td>
                                        <td className="px-3 py-2 font-medium text-ink">
                                            {product.product_name}
                                        </td>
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
    const [dwState, setDwState] = useState<DwLoadState>({ kind: "loading" });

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

    // 每次打开都重新拉取，保证看到的是当前状态
    useEffect(() => {
        if (open) {
            void loadDw();
        }
    }, [open, loadDw]);

    useEffect(() => {
        if (!open) return;
        const onKeyDown = (event: KeyboardEvent) => {
            if (event.key === "Escape") onClose();
        };
        window.addEventListener("keydown", onKeyDown);
        return () => window.removeEventListener("keydown", onKeyDown);
    }, [open, onClose]);

    if (!open) return null;

    return (
        <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-ink/45 px-4 backdrop-blur-sm"
            onClick={onClose}
            role="presentation"
        >
            <div
                className="flex max-h-[85vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-ink/15 bg-white shadow-panel"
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
                        <div className="mt-0.5 text-xs text-ink/45">
                            查看数据表、记录数和商品样例，内容取决于账号权限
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
                    <DwPanel state={dwState} onRetry={loadDw} onImported={loadDw} />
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
