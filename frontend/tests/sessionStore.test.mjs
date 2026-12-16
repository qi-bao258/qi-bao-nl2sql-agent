import assert from "node:assert/strict";
import test from "node:test";
import { deleteSession, loadSessions, saveSession } from "../src/lib/sessionStore.ts";

test("history is scoped to the account and role, even with identical thread IDs", () => {
  const storage = new Map([["shopkeeper-agent.sessions", '[{"threadId":"old","messages":[]}]']]);
  globalThis.window = { localStorage: {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
  }};
  const a = JSON.stringify(["alice", "admin"]);
  const b = JSON.stringify(["bob", "admin"]);
  const c = JSON.stringify(["alice", "analyst"]);
  assert.deepEqual(loadSessions(a), []);
  saveSession(a, "shared", [{ role: "user", content: "first" }]);
  saveSession(b, "shared", [{ role: "user", content: "second" }]);
  assert.equal(loadSessions(a)[0].title, "first");
  assert.deepEqual(loadSessions(c), []);
  deleteSession(b, "shared");
  assert.equal(loadSessions(a).length, 1);
  assert.equal(loadSessions(b).length, 0);
  assert.ok(storage.has("shopkeeper-agent.sessions"));
});
