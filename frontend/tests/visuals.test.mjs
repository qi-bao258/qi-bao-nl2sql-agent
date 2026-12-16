import assert from "node:assert/strict";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const vite = await createServer({
  root: fileURLToPath(new URL("../", import.meta.url)),
  server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
  appType: "custom",
});
after(() => vite.close());
const { ChartCard } = await vite.ssrLoadModule("/src/components/ChartCard.tsx");
const { StepRail } = await vite.ssrLoadModule("/src/components/StepRail.tsx");

function chart(chartType, values, options = {}) {
  const data = values.map((value, i) => ({ label: String(i), value }));
  return renderToStaticMarkup(createElement(ChartCard, {
    spec: { chartType, xKey: "地区", yKey: "金额", title: "分布", data, ...options },
  }));
}

test("negative and zero data cannot be rendered as a positive share", () => {
  for (const values of [[-3, 2], [0, 0]]) {
    const html = chart("pie", values);
    assert.doesNotMatch(html, /占比|NaN|Infinity/);
  }
  assert.match(chart("pie", [2, 3]), /40\.0%/);
  assert.doesNotMatch(chart("pie", [2, 3], { allowPie: false }), /占比/);
});
test("negative line values retain precision and stay below positive values", () => {
  const html = chart("line", [-0.004, 0.004]);
  assert.match(html, /-0\.004/);
  const positions = [...html.matchAll(/<circle[^>]* cy="([\d.]+)"/g)];
  assert.ok(Number(positions[0][1]) > Number(positions[1][1]));
});
test("flow reflects actual branch and includes SQL retrieval and explanation", () => {
  function flow(names) {
    const steps = names.map((step) => ({step, status:"success", updatedAt:0}));
    return renderToStaticMarkup(createElement(StepRail, { steps }));
  }
  const cached = flow(["读取缓存结果"]);
  assert.match(cached, /读取缓存结果/);
  assert.doesNotMatch(cached, /生成SQL/);
  assert.match(flow(["拆解归因维度"]), /拆解归因维度/);
  const sql = flow(["识别意图","抽取关键词"]);
  assert.match(sql, /召回标杆SQL示例/);
  assert.match(sql, /解读结果/);
});
