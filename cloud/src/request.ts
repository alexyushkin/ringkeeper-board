// What the tools need to know about the request that called them, without threading it through the MCP library.
import { AsyncLocalStorage } from "node:async_hooks";

export const requestInfo = new AsyncLocalStorage<{ openaiSession: string; agent?: boolean }>();

/** ChatGPT's x-openai-session header (seen in our logs to differ per chat; not documented by OpenAI): an extra
 * check on the seat handle, never relied on. */
export const openaiSession = () => requestInfo.getStore()?.openaiSession ?? "";
/** An agent key (/agent/mcp) says only which side it plays, so without a handle it could pass for the user's own chat,
 * the lead included. Returns what to tell it, or "" when the call may go on. */
export const missingHandle = (handle: string) => (requestInfo.getStore()?.agent === true && !handle.trim()
  ? "Pass the handle that open_debate or join_debate gave you: an agent has to say which seat it holds. If you don't have one, call join_debate first." : "");
