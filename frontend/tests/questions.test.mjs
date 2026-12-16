import assert from "node:assert/strict";
import test from "node:test";
import { metrics, topics, questionFor, loadFavorites, saveFavorites } from "../src/lib/questions.ts";

test("all metric templates produce editable questions within the API limit", () => {
    assert.equal(new Set(metrics.map(([name]) => name)).size, 13);
    for (const [metric] of metrics) {
        for (const dimension of ["汇总", "渠道", "月份", "季度"]) {
            const text = questionFor("2025 年", metric, dimension);
            assert.ok(text.includes(metric) && text.includes("2025 年") && text.length <= 500);
            if (["月份", "季度"].includes(dimension)) assert.match(text, /时间升序/);
            if (dimension === "汇总") assert.doesNotMatch(text, /各汇总/);
        }
    }
    assert.equal(new Set(topics.flatMap((t) => t.questions)).size, 16);
});

test("saved questions are scoped to the signed-in account and role", () => {
    const data = new Map();
    globalThis.localStorage = { getItem: (k) => data.get(k), setItem: (k, v) => data.set(k, v) };
    const scope = JSON.stringify(["a", "admin"]);
    saveFavorites(scope, ["按渠道统计净销售额"]);
    assert.deepEqual(loadFavorites(scope), ["按渠道统计净销售额"]);
    assert.deepEqual(loadFavorites(JSON.stringify(["a", "analyst"])), []);
    assert.deepEqual(loadFavorites(JSON.stringify(["b", "admin"])), []);
    saveFavorites(scope, []);
    assert.deepEqual(loadFavorites(scope), []);
});
