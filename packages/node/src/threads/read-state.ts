import {
  CHAT_USERS_READSTATE_READONLY_SCOPE,
  CHAT_USERS_READSTATE_WRITE_SCOPE,
} from "../capabilities/index.js";
import {
  executeChatPlan,
  type ChatPlanExecution,
  type ExecuteChatPlanOptions,
} from "../execute/index.js";
import type { ChatAuthMode, ChatCallPlan } from "../messages/index.js";

export interface GetThreadReadStateInput {
  thread: string;
  authMode?: ChatAuthMode;
}

export interface UpdateThreadReadStateInput extends GetThreadReadStateInput {
  /** RFC 3339 timestamp for the desired read position. It may move backward. */
  lastReadTime: string;
}

type ThreadReadStateExecutionOptions = Omit<ExecuteChatPlanOptions, "overrideCapability">;

const THREAD_NAME_PATTERN = /^spaces\/([A-Za-z0-9._~!$&'()*+,;=:@-]+)\/threads\/([A-Za-z0-9._~!$&'()*+,;=:@-]+)$/;

function readStateName(thread: string): string {
  const match = typeof thread === "string" ? THREAD_NAME_PATTERN.exec(thread) : null;
  if (match === null || match[0] !== thread || match.slice(1).some((id) => id === "." || id === "..")) {
    throw new TypeError("Expected thread to use the resource name format spaces/{space}/threads/{thread}.");
  }
  return `users/me/${thread}/threadReadState`;
}

function threadReadStatePlan(
  { thread, authMode = "user" }: GetThreadReadStateInput,
  lastReadTime?: string,
): ChatCallPlan {
  const name = readStateName(thread);
  const write = lastReadTime !== undefined;
  const userAuth = authMode === "user";
  return {
    kind: "chat.call_plan",
    operation: write ? "threads.read_state.update" : "threads.read_state.get",
    dryRun: true,
    capability: {
      ok: userAuth,
      authMode,
      requiredScopes: [write ? CHAT_USERS_READSTATE_WRITE_SCOPE : CHAT_USERS_READSTATE_READONLY_SCOPE],
      reasons: userAuth ? [] : ["Google Chat thread read state requires user authentication."],
    },
    requests: [{
      resource: write ? "users.spaces.threads.updateThreadReadState" : "users.spaces.threads.getThreadReadState",
      method: write ? "PATCH" : "GET",
      path: `/v1/${name}`,
      query: write ? { updateMask: "lastReadTime" } : {},
      body: write ? { name, lastReadTime } : null,
      // An ambiguous retry could rewind a more recent read-state change.
      ...(write ? { idempotent: false } : {}),
    }],
    idempotency: { requestId: null, clientMessageId: null },
    safety: { liveAllowed: false, directMessage: false, notes: [] },
    warnings: [],
  };
}

export function planGetThreadReadState(input: GetThreadReadStateInput): ChatCallPlan {
  return threadReadStatePlan(input);
}

export function planUpdateThreadReadState(input: UpdateThreadReadStateInput): ChatCallPlan {
  if (typeof input.lastReadTime !== "string" || input.lastReadTime.trim() === "") {
    throw new TypeError("Expected lastReadTime to be an RFC 3339 timestamp string.");
  }
  return threadReadStatePlan(input, input.lastReadTime);
}

export function getThreadReadState(
  input: GetThreadReadStateInput,
  options: ThreadReadStateExecutionOptions = {},
): Promise<ChatPlanExecution> {
  return executeChatPlan(planGetThreadReadState(input), { ...options, overrideCapability: false });
}

export function updateThreadReadState(
  input: UpdateThreadReadStateInput,
  options: ThreadReadStateExecutionOptions = {},
): Promise<ChatPlanExecution> {
  return executeChatPlan(planUpdateThreadReadState(input), { ...options, overrideCapability: false });
}
