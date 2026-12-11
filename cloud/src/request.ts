// What the tools need to know about the request that called them, without threading it through the MCP library.
import { AsyncLocalStorage } from "node:async_hooks";

export const requestInfo = new AsyncLocalStorage<{ openaiSession: string }>();

/** ChatGPT's x-openai-session header (seen in our logs to differ per chat; not documented by OpenAI): an extra
 * check on the seat handle, never relied on. */
export const openaiSession = () => requestInfo.getStore()?.openaiSession ?? "";
