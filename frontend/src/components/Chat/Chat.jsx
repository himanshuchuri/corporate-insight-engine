import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import { auth, AuthRequiredError } from "../../auth.js";
import { fetchPopularQuestions, fetchProviders, streamAnswer } from "./chatApi";
import "./Chat.css";

const MAX_HISTORY = 20;
const CITATION_LINK = "#citation-";
const PROVIDER_KEY = "chat-provider";

/** Adds one piece of the answer to the message being written. */
function addEvent(message, event) {
  switch (event.type) {
    case "status": {
      // Keep any text written before a search apart from the text after it.
      const parts = message.parts.length ? [...message.parts, "\n\n"] : [];
      return { ...message, parts, status: event.text };
    }
    case "text":
      return { ...message, parts: [...message.parts, event.text], status: "" };
    case "citation":
      return { ...message, parts: [...message.parts, event] };
    case "error":
      return { ...message, error: event.text, status: "" };
    default:
      return { ...message, status: "" };
  }
}

const plainText = (message) =>
  message.parts.filter((part) => typeof part === "string").join("").trim();

/** Joins the parts into Markdown, with a numbered link for each citation. */
function toMarkdown(parts) {
  return parts.reduce((text, part, index) => {
    if (typeof part === "string") return text + part;
    // Put the link before any line break, so it stays in its own paragraph.
    const trimmed = text.trimEnd();
    const link = ` [${part.label}](${CITATION_LINK}${index})`;
    return trimmed + link + text.slice(trimmed.length);
  }, "");
}

function AssistantMessage({ message, onOpenCitation }) {
  const components = {
    a: ({ href, children }) => {
      if (!href?.startsWith(CITATION_LINK)) {
        return (
          <a href={href} target="_blank" rel="noreferrer">
            {children}
          </a>
        );
      }
      const citation = message.parts[Number(href.slice(CITATION_LINK.length))];
      return (
        <button
          type="button"
          className="chat-citation"
          title={`Open ${citation.filename} at page ${citation.page}`}
          onClick={() => onOpenCitation(citation)}
        >
          {children}
        </button>
      );
    },
  };

  return (
    <div className="chat-message-row">
      <div className="chat-message-avatar">AI</div>
      <div className="chat-message-bubble chat-answer">
        <Markdown components={components}>{toMarkdown(message.parts)}</Markdown>
        {message.status && <p className="chat-status">{message.status}</p>}
        {message.error && (
          <p className="chat-error" role="alert">
            {message.error}
          </p>
        )}
      </div>
    </div>
  );
}

export default function Chat({ onOpenCitation }) {
  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState("");
  const [isAnswering, setIsAnswering] = useState(false);
  const [popular, setPopular] = useState([]);
  // "open" (no sign-in), "checking", "signedOut" or "signedIn"
  const [authState, setAuthState] = useState(auth.enabled ? "checking" : "open");
  const [signInError, setSignInError] = useState("");
  const [providers, setProviders] = useState([]);
  const [provider, setProvider] = useState("");
  const windowRef = useRef(null);
  const requestRef = useRef(null);

  useEffect(() => () => requestRef.current?.abort(), []);

  // Finish a sign-in that just came back from the login page, then see who we are.
  useEffect(() => {
    if (!auth.enabled) return;
    auth
      .handleRedirect()
      .catch((error) => setSignInError(error.message))
      .then(() => auth.getToken())
      .then((token) => setAuthState(token ? "signedIn" : "signedOut"));
  }, []);

  // Which AIs are set up on the backend. Keep the user's last choice if it still is.
  useEffect(() => {
    fetchProviders().then(({ providers: ready, default: fallback }) => {
      setProviders(ready);
      const saved = localStorage.getItem(PROVIDER_KEY);
      setProvider(ready.some((p) => p.id === saved) ? saved : (fallback ?? ""));
    });
  }, []);

  const chooseProvider = (id) => {
    setProvider(id);
    localStorage.setItem(PROVIDER_KEY, id);
  };

  // Reload the buttons whenever the empty screen shows, so counts stay fresh.
  const isEmpty = messages.length === 0;
  useEffect(() => {
    if (isEmpty) fetchPopularQuestions().then(setPopular);
  }, [isEmpty]);

  useEffect(() => {
    const el = windowRef.current;
    el.scrollTop = el.scrollHeight;
  }, [messages]);

  const ask = async (question) => {
    const text = question.trim();
    if (!text || isAnswering) return;

    const history = messages
      .map((m) => ({ role: m.role, content: plainText(m) }))
      .filter((m) => m.content)
      .slice(-MAX_HISTORY);
    // The conversation sent to the backend has to start with a question.
    while (history[0]?.role === "assistant") history.shift();

    setMessages((all) => [
      ...all,
      { role: "user", parts: [text] },
      { role: "assistant", parts: [], status: "Thinking…" },
    ]);
    setDraft("");
    setIsAnswering(true);

    const request = new AbortController();
    requestRef.current = request;
    const onEvent = (event) => {
      if (request.signal.aborted) return;
      setMessages((all) => [...all.slice(0, -1), addEvent(all.at(-1), event)]);
    };

    try {
      await streamAnswer(
        [...history, { role: "user", content: text }],
        onEvent,
        request.signal,
        provider,
      );
    } catch (error) {
      if (error instanceof AuthRequiredError) {
        setAuthState("signedOut");
        onEvent({ type: "error", text: "Your sign-in has expired. Please sign in again." });
      } else {
        onEvent({
          type: "error",
          text: "Couldn't get a full answer. Check that the backend is running, then try again.",
        });
      }
    } finally {
      if (requestRef.current === request) setIsAnswering(false);
    }
  };

  const startNewChat = () => {
    requestRef.current?.abort();
    requestRef.current = null;
    setMessages([]);
    setIsAnswering(false);
  };

  return (
    <div className="chat-inner">
      <header className="chat-header">
        <div className="chat-header-left">
          <div>
            <div className="chat-header-title">10-K AI Assistant</div>
            <div className="chat-header-subtitle">Ask questions over your filings</div>
          </div>
        </div>
        <div className="chat-header-actions">
          {providers.length > 0 && (
            <label className="chat-provider">
              <span>AI</span>
              <select
                value={provider}
                disabled={isAnswering || providers.length === 1}
                onChange={(event) => chooseProvider(event.target.value)}
              >
                {providers.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.label}
                  </option>
                ))}
              </select>
            </label>
          )}
          {messages.length > 0 && (
            <button type="button" className="chat-new-btn" onClick={startNewChat}>
              New chat
            </button>
          )}
          {authState === "signedIn" && (
            <button
              type="button"
              className="chat-new-btn"
              title={auth.getUser()?.email}
              onClick={() => auth.signOut()}
            >
              Sign out
            </button>
          )}
        </div>
      </header>

      <div className="chat-window" ref={windowRef}>
        {(authState === "signedOut" || authState === "checking") && (
          <div className="chat-empty chat-signin">
            {authState === "checking" ? (
              <p>Checking your sign-in…</p>
            ) : (
              <>
                <p>Sign in to ask questions about the filings.</p>
                {signInError && (
                  <p className="chat-error" role="alert">
                    {signInError}
                  </p>
                )}
                <button type="button" className="chat-example" onClick={() => auth.signIn()}>
                  Sign in
                </button>
              </>
            )}
          </div>
        )}
        {messages.length === 0 && (authState === "open" || authState === "signedIn") && (
          <div className="chat-empty">
            <p>Ask about your indexed 10-K filings. Answers link to the page they came from.</p>
            {popular.map((example) => (
              <button
                key={example}
                type="button"
                className="chat-example"
                onClick={() => ask(example)}
              >
                {example}
              </button>
            ))}
          </div>
        )}
        {messages.map((message, index) =>
          message.role === "user" ? (
            <div key={index} className="chat-message-row chat-message-self">
              <div className="chat-message-bubble">{message.parts[0]}</div>
            </div>
          ) : (
            <AssistantMessage
              key={index}
              message={message}
              onOpenCitation={onOpenCitation}
            />
          ),
        )}
      </div>

      <form
        className="chat-input-row"
        onSubmit={(event) => {
          event.preventDefault();
          ask(draft);
        }}
      >
        <div className="chat-input-wrapper">
          <input
            aria-label="Your question"
            placeholder="Ask about a filing..."
            maxLength={5000}
            disabled={authState === "signedOut" || authState === "checking"}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
        </div>
        <button
          type="submit"
          className="chat-send-btn"
          aria-label="Send"
          disabled={isAnswering || !draft.trim() || authState === "signedOut" || authState === "checking"}
        >
          <svg
            className="chat-send-icon"
            viewBox="0 0 20 20"
            xmlns="http://www.w3.org/2000/svg"
          >
            <path d="M3.172 16.828 16.5 10 3.172 3.172 3 9l7 1-7 1z" />
          </svg>
        </button>
      </form>
    </div>
  );
}
