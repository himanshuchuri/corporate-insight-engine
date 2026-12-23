import { API_URL, WS_URL } from "../../config.js";
import { auth, AuthRequiredError } from "../../auth.js";

const CHAT_URL = `${API_URL}/v1/chat`;

/** The AI providers set up on the backend, and the default one. */
export async function fetchProviders() {
  try {
    const response = await fetch(`${CHAT_URL}/providers`);
    if (!response.ok) return { providers: [], default: null };
    return await response.json();
  } catch {
    return { providers: [], default: null };
  }
}

/** The questions asked most often, most asked first. Empty if none or on error. */
export async function fetchPopularQuestions() {
  try {
    const response = await fetch(`${CHAT_URL}/popular`);
    if (!response.ok) return [];
    return (await response.json()).questions ?? [];
  } catch {
    return [];
  }
}

/**
 * Sends the conversation and calls onEvent for each piece of the answer.
 * The backend streams one JSON object per line.
 */
async function streamOverHttp(messages, onEvent, signal, provider, token) {
  const response = await fetch(CHAT_URL, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ messages, provider: provider || undefined }),
    signal,
  });
  if (response.status === 401) throw new AuthRequiredError("Your sign-in has expired.");
  if (!response.ok) throw new Error(`Chat request failed (${response.status})`);

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let finished = false;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    const lines = buffer.split("\n");
    buffer = lines.pop();
    for (const line of lines) {
      const event = JSON.parse(line);
      finished = event.type === "done" || event.type === "error";
      onEvent(event);
    }
  }
  if (!finished) throw new Error("The answer was cut off");
}

/**
 * Sends the conversation over a WebSocket and calls onEvent for each piece of the
 * answer. One connection is used per question, so there is no idle timeout or
 * reconnecting to manage. Rejects when the connection fails, closes early, or the
 * signal is aborted (after telling the server to stop).
 */
export function streamOverWebSocket({
  url,
  messages,
  onEvent,
  signal,
  provider,
  WebSocketImpl = WebSocket,
}) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const requestId = crypto.randomUUID();
    const socket = new WebSocketImpl(url);
    let finished = false;

    const finish = (error) => {
      if (finished) return;
      finished = true;
      signal?.removeEventListener("abort", onAbort);
      try {
        socket.close();
      } catch {
        // Already closed.
      }
      if (error) reject(error);
      else resolve();
    };
    const onAbort = () => {
      try {
        // 1 means the connection is open.
        if (socket.readyState === 1) {
          socket.send(JSON.stringify({ action: "cancel", requestId }));
        }
      } catch {
        // The socket is closing anyway.
      }
      finish(new DOMException("Aborted", "AbortError"));
    };
    signal?.addEventListener("abort", onAbort);

    socket.onopen = () => {
      socket.send(
        JSON.stringify({ action: "chat", requestId, messages, provider: provider || undefined }),
      );
    };
    socket.onmessage = (message) => {
      let event;
      try {
        event = JSON.parse(message.data);
      } catch {
        return;
      }
      // Ignore pongs and anything that answers another question.
      if (event.requestId !== requestId) return;
      const { requestId: _ignored, ...piece } = event;
      onEvent(piece);
      if (piece.type === "done" || piece.type === "error") finish();
    };
    socket.onerror = () => finish(new Error("Chat connection failed"));
    socket.onclose = () => finish(new Error("The answer was cut off"));
  });
}

/** Adds the sign-in token to a WebSocket address. A browser can't set headers on one. */
export function withToken(url, token) {
  if (!token) return url;
  return `${url}${url.includes("?") ? "&" : "?"}token=${encodeURIComponent(token)}`;
}

/**
 * Sends the conversation and calls onEvent for each piece of the answer. When
 * sign-in is on, it needs a signed-in user and throws AuthRequiredError if there
 * is none (or the server says the sign-in has expired).
 */
export async function streamAnswer(messages, onEvent, signal, provider) {
  const token = await auth.getToken();
  if (auth.enabled && !token) throw new AuthRequiredError();
  if (WS_URL) {
    return streamOverWebSocket({ url: withToken(WS_URL, token), messages, onEvent, signal, provider });
  }
  return streamOverHttp(messages, onEvent, signal, provider, token);
}
