import type { ChatResult, Stage } from "./types";

async function errorText(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string") return body.detail;
  } catch {
    // Not a JSON error, e.g. the Vite proxy could not reach the API.
  }
  return response.status >= 500
    ? "The API is not answering. Is `make dev` running?"
    : `The request failed (HTTP ${response.status}).`;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new Error("Cannot reach the API. Is `make dev` running?");
  }
  if (!response.ok) throw new Error(await errorText(response));
  return (await response.json()) as T;
}

export const get = <T,>(path: string): Promise<T> => request<T>(path);

export const post = <T,>(path: string, body: unknown): Promise<T> =>
  request<T>(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export type ChatEvent =
  | { type: "stage"; data: Stage }
  | { type: "token"; data: { raw: string; text: string } }
  | { type: "result"; data: ChatResult }
  | { type: "error"; data: { detail: string } };

/** POST with a Server-Sent Events reply. EventSource only supports GET, so the frames are parsed here. */
export async function streamChat(body: unknown, onEvent: (event: ChatEvent) => void, signal: AbortSignal): Promise<void> {
  const response = await fetch("/chat/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok || !response.body) throw new Error(await errorText(response));
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buffer += value;
    // A network chunk can end anywhere, so only complete frames (terminated by a blank line) are read.
    const frames = buffer.split("\n\n");
    buffer = frames.pop() ?? "";
    for (const frame of frames) {
      const type = /^event: (.*)$/m.exec(frame)?.[1];
      const data = /^data: (.*)$/m.exec(frame)?.[1];
      if (type && data) onEvent({ type, data: JSON.parse(data) } as ChatEvent);
    }
  }
}
