import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import {
  explainChatCapability,
  getThreadReadState,
  planGetThreadReadState,
  planUpdateThreadReadState,
  updateThreadReadState,
} from "../src/index.js";

const fixture = JSON.parse(readFileSync(
  new URL("../../../fixtures/expected/threads/read-state-transition.json", import.meta.url),
  "utf8",
));
const input = { thread: fixture.thread as string };
const update = { ...input, lastReadTime: fixture.updated.lastReadTime as string };
const url = `https://chat.googleapis.com/v1/${fixture.requestName}`;
const token = vi.fn(() => ({ accessToken: "test-token" }));
const auth = { user: { getAccessToken: token } };

describe("thread read state", () => {
  it("uses user consent and a separate write scope", () => {
    const read = planGetThreadReadState(input);
    const write = planUpdateThreadReadState(update);
    expect(read.capability.requiredScopes).toEqual([fixture.readScope]);
    expect(write.capability.requiredScopes).toEqual([fixture.writeScope]);
    expect(explainChatCapability(read.requests[0]!.resource)).toMatchObject({
      principal: "user", requiredScopes: [fixture.readScope], readWriteRisk: "read",
    });
    expect(explainChatCapability(write.requests[0]!.resource, { principal: "app" })).toMatchObject({
      ok: false, requiredScopes: [fixture.writeScope], readWriteRisk: "write",
    });
    expect(write.requests[0]?.idempotent).toBe(false);
  });

  it("preserves a write and subsequent read that move the cursor backward", async () => {
    let state = fixture.initial;
    const fetch = vi.fn(async (requestUrl: string, request: { method: string; body?: string }) => {
      if (request.method === "PATCH") {
        expect(requestUrl).toBe(`${url}?updateMask=lastReadTime`);
        expect(JSON.parse(request.body!)).toEqual({
          name: fixture.requestName,
          lastReadTime: fixture.updated.lastReadTime,
        });
        state = fixture.updated;
      } else {
        expect(requestUrl).toBe(url);
        expect(request.method).toBe("GET");
        expect(request.body).toBeUndefined();
      }
      return Response.json(state);
    });
    const options = { mode: "live" as const, auth, fetch };
    const before = await getThreadReadState(input, options);
    const patched = await updateThreadReadState(update, options);
    const after = await getThreadReadState(input, options);
    expect([before, patched, after].map((result) => result.steps[0]?.response))
      .toEqual([fixture.initial, fixture.updated, fixture.updated]);
    expect(fetch).toHaveBeenCalledTimes(3);
  });

  it("keeps writes opt-in and blocks app authentication", async () => {
    const fetch = vi.fn();
    expect(await updateThreadReadState(update, { auth, fetch })).toMatchObject({ mode: "dryRun", ok: true });
    expect(await updateThreadReadState({ ...update, authMode: "app" }, { mode: "live", auth, fetch }))
      .toMatchObject({ ok: false, blocked: { reason: "capability" } });
    expect(await updateThreadReadState(update, { mode: "live", auth: { app: auth.user }, fetch }))
      .toMatchObject({ ok: false, blocked: { reason: "missing_auth" } });
    expect(fetch).not.toHaveBeenCalled();
  });

  it("does not replay a PATCH after an ambiguous transient failure", async () => {
    const fetch = vi.fn(async () => Response.json({}, { status: 503 }));
    const result = await updateThreadReadState(update, { mode: "live", auth, fetch });
    expect(result.ok).toBe(false);
    expect(result.steps[0]?.httpStatus).toBe(503);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("rejects malformed thread names and missing timestamps", () => {
    for (const thread of fixture.invalidThreads) {
      expect(() => planGetThreadReadState({ thread })).toThrow(/resource name/);
    }
    expect(() => planUpdateThreadReadState({ ...input, lastReadTime: "" })).toThrow(/lastReadTime/);
  });
});
