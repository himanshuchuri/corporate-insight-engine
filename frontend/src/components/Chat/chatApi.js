const CHAT_URL = "http://127.0.0.1:8000/v1/chat";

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
export async function streamAnswer(messages, onEvent, signal, provider) {
  const response = await fetch(CHAT_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ messages, provider: provider || undefined }),
    signal,
  });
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
