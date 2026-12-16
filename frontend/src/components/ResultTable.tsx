/**
 * 查询结果表格组件
 * 将后端返回的结构化数据归一化为可滚动表格
 */
import { useState } from "react";
import { Database, Download, FileJson, ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";

function normalizeRows(data: unknown): Array<Record<string, unknown>> {
    if (Array.isArray(data)) {
        return data.map((item, index) =>
            item && typeof item === "object" && !Array.isArray(item)
                ? (item as Record<string, unknown>)
                : { 序号: index + 1, 值: item },
        );
    }

    if (data && typeof data === "object") {
        return [data as Record<string, unknown>];
    }

    return [{ 值: data ?? "" }];
}

function formatCell(value: unknown) {
    if (value === null || value === undefined) return "-";
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
}

export function ResultTable({ data }: { data: unknown }) {
    const [search, setSearch] = useState("");
    const [sort, setSort] = useState<{ key: string; desc: boolean } | null>(null);
    const all = normalizeRows(data);
    const needle = search.trim().toLowerCase();
    const rows = all.filter(
        (row) => !needle || Object.values(row).some((v) => formatCell(v).toLowerCase().includes(needle)),
    );
    if (sort)
        rows.sort((a, b) => {
            const left = a[sort.key],
                right = b[sort.key];
            if (left == null || right == null) return Number(left == null) - Number(right == null);
            const x = String(left),
                y = String(right);
            const diff =
                x.trim() && y.trim() && Number.isFinite(+x) && Number.isFinite(+y)
                    ? +x - +y
                    : x.localeCompare(y, "zh-CN", { numeric: true });
            return sort.desc ? -diff : diff;
        });
    const columns = Array.from(
        all.reduce((keys, row) => {
            Object.keys(row).forEach((key) => keys.add(key));
            return keys;
        }, new Set<string>()),
    );

    if (columns.length === 0) {
        return null;
    }

    const exportCsv = () => {
        const escapeCell = (val: unknown) => {
            const raw = formatCell(val);
            const str =
                typeof val === "string" && /^\s*[=+@-]/.test(raw) && !Number.isFinite(+raw) ? "'" + raw : raw;
            return /[",\n\r]/.test(str) ? `"${str.replace(/"/g, '""')}"` : str;
        };
        const header = columns.map(escapeCell).join(",");
        const body = rows.map((r) => columns.map((c) => escapeCell(r[c])).join(",")).join("\n");
        const blob = new Blob([`\uFEFF${header}\n${body}`], {
            type: "text/csv;charset=utf-8;",
        });
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = `query_result_${Date.now()}.csv`;
        link.click();
        URL.revokeObjectURL(url);
    };

    return (
        <section className="mt-4 overflow-hidden border border-ink/10 bg-white/70 shadow-line">
            <div className="flex flex-wrap gap-2 items-center justify-between border-b border-ink/10 px-4 py-3">
                <div className="flex items-center gap-2 text-sm font-semibold text-ink">
                    <Database className="h-4 w-4 text-moss" aria-hidden="true" />
                    查询结果
                </div>
                <div className="flex items-center gap-3 text-xs text-ink/55">
                    <span className="flex items-center gap-1.5">
                        <FileJson className="h-3.5 w-3.5" aria-hidden="true" />
                        {needle ? rows.length + " / " + all.length : all.length} 行
                    </span>
                    <button
                        type="button"
                        disabled={!rows.length}
                        onClick={exportCsv}
                        className="inline-flex items-center gap-1 rounded border border-ink/15 bg-white px-2 py-1 text-xs font-medium text-ink/75 transition hover:border-moss/40 hover:text-moss"
                        title="导出 CSV"
                    >
                        <Download className="h-3 w-3" aria-hidden="true" />
                        {needle ? "导出筛选结果" : "导出 CSV"}
                    </button>
                </div>
            </div>
            {all.length > 1 && (
                <div className="flex items-center gap-3 px-3 py-2 text-xs">
                    <input
                        type="search"
                        aria-label="筛选表格"
                        className="min-w-0 grow rounded-lg border border-ink/15 bg-white px-3 py-2"
                        placeholder="筛选此表，不改变图表和解读"
                        value={search}
                        onChange={(e) => setSearch(e.target.value)}
                    />
                    {(search || sort) && (
                        <button
                            className="text-action"
                            onClick={() => {
                                setSearch("");
                                setSort(null);
                            }}
                        >
                            重置
                        </button>
                    )}
                </div>
            )}
            <div className="max-h-[360px] overflow-auto">
                <table className="min-w-full border-separate border-spacing-0 text-left text-sm">
                    <thead className="sticky top-0 z-10 bg-[#eff5f1]">
                        <tr>
                            {columns.map((column) => (
                                <th
                                    key={column}
                                    scope="col"
                                    aria-sort={
                                        sort?.key === column
                                            ? sort.desc
                                                ? "descending"
                                                : "ascending"
                                            : "none"
                                    }
                                    className="border-b border-ink/10 px-4 py-3 font-semibold text-ink/70"
                                >
                                    <button
                                        className="inline-flex items-center gap-2 whitespace-nowrap"
                                        onClick={() =>
                                            setSort(
                                                sort?.key === column
                                                    ? sort.desc
                                                        ? null
                                                        : { key: column, desc: true }
                                                    : { key: column, desc: false },
                                            )
                                        }
                                    >
                                        {column}
                                        {sort?.key === column ? (
                                            sort.desc ? (
                                                <ArrowDown size={13} />
                                            ) : (
                                                <ArrowUp size={13} />
                                            )
                                        ) : (
                                            <ArrowUpDown size={13} className="opacity-50" />
                                        )}
                                    </button>
                                </th>
                            ))}
                        </tr>
                    </thead>
                    <tbody>
                        {!rows.length && (
                            <tr>
                                <td colSpan={columns.length} className="text-center py-5">
                                    没有匹配的记录
                                </td>
                            </tr>
                        )}
                        {rows.map((row, rowIndex) => (
                            <tr key={rowIndex} className="odd:bg-white/45 even:bg-white/20">
                                {columns.map((column) => (
                                    <td key={column} className="border-b border-ink/5 px-4 py-3 text-ink/80">
                                        {formatCell(row[column])}
                                    </td>
                                ))}
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
        </section>
    );
}
