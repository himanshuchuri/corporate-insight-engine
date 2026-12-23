// Run with: node --test src/components/Chat/chatApi.test.js
import assert from "node:assert/strict";
import { test } from "node:test";
import { streamOverWebSocket } from "./chatApi.js";

/** A stand-in for WebSocket that lets the test play the server's part. */
class FakeSocket {
  static last;
  readyState = 0;
  sent = [];
  constructor(url) {
    this.url = url;
    FakeSocket.last = this;
  }
  send(data) {
    this.sent.push(JSON.parse(data));
  }
  close() {
    this.readyState = 3;
  }
  open() {
    this.readyState = 1;
    this.onopen();
  }
  receive(event) {
    this.onmessage({ data: JSON.stringify(event) });
  }
}

const start = (extra = {}) => {
  const events = [];
  const promise = streamOverWebSocket({
    url: "wss://example/chat",
    messages: [{ role: "user", content: "hi" }],
    onEvent: (event) => events.push(event),
    WebSocketImpl: FakeSocket,
    ...extra,
  });
  return { events, promise, socket: FakeSocket.last };
};

test("sends the question and passes on events until done", async () => {
  const { events, promise, socket } = start({ provider: "claude" });
  socket.open();
  const [request] = socket.sent;
  assert.equal(request.action, "chat");
  assert.equal(request.provider, "claude");
  assert.deepEqual(request.messages, [{ role: "user", content: "hi" }]);

  socket.receive({ type: "pong" });
  socket.receive({ requestId: "someone-else", type: "text", text: "no" });
  socket.receive({ requestId: request.requestId, type: "text", text: "Hello" });
  socket.receive({ requestId: request.requestId, type: "done" });
  await promise;
  assert.deepEqual(events, [{ type: "text", text: "Hello" }, { type: "done" }]);
  assert.equal(socket.readyState, 3);
});

test("an error event ends the stream and is passed on", async () => {
  const { events, promise, socket } = start();
  socket.open();
  socket.receive({ requestId: socket.sent[0].requestId, type: "error", text: "bad" });
  await promise;
  assert.deepEqual(events, [{ type: "error", text: "bad" }]);
});

test("a connection that closes early is an error", async () => {
  const { promise, socket } = start();
  socket.open();
  socket.onclose();
  await assert.rejects(promise, /cut off/);
});

test("a failed connection is an error", async () => {
  const { promise, socket } = start();
  socket.onerror();
  await assert.rejects(promise, /failed/);
});

test("aborting tells the server to cancel and rejects", async () => {
  const controller = new AbortController();
  const { promise, socket } = start({ signal: controller.signal });
  socket.open();
  controller.abort();
  await assert.rejects(promise, { name: "AbortError" });
  assert.deepEqual(socket.sent.at(-1), { action: "cancel", requestId: socket.sent[0].requestId });
});

test("an already aborted signal never connects", async () => {
  FakeSocket.last = null;
  const controller = new AbortController();
  controller.abort();
  const { promise } = start({ signal: controller.signal });
  await assert.rejects(promise, { name: "AbortError" });
  assert.equal(FakeSocket.last, null);
});

test("the sign-in token is added to a WebSocket address", async () => {
  const { withToken } = await import("./chatApi.js");
  assert.equal(withToken("wss://x/prod", null), "wss://x/prod");
  assert.equal(withToken("wss://x/prod", "a.b+c"), "wss://x/prod?token=a.b%2Bc");
  assert.equal(withToken("wss://x/prod?v=1", "t"), "wss://x/prod?v=1&token=t");
});
