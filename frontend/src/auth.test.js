/* global Buffer */
// Run with: node --test src/auth.test.js
import assert from "node:assert/strict";
import { test } from "node:test";
import { AuthRequiredError, createAuth, decodeClaims, isAuthError } from "./auth.js";

const b64 = (object) => Buffer.from(JSON.stringify(object)).toString("base64url");
const jwt = (claims) => `${b64({ alg: "RS256" })}.${b64(claims)}.sig`;
const NOW = 1_000_000;

const memory = () => {
  const data = new Map();
  return {
    getItem: (k) => data.get(k) ?? null,
    setItem: (k, v) => data.set(k, String(v)),
    removeItem: (k) => data.delete(k),
    data,
  };
};

function setup({ search = "", responses = [], pathname = "/chat" } = {}) {
  const storage = memory();
  const session = memory();
  const requests = [];
  const assigned = [];
  const replaced = [];
  let clock = NOW;
  const auth = createAuth({
    domain: "https://login.example.com/",
    clientId: "client-1",
    redirectUri: "https://app.example.com/",
    storage,
    session,
    now: () => clock,
    location: { search, pathname, assign: (url) => assigned.push(url) },
    history: { replaceState: (...args) => replaced.push(args) },
    fetchImpl: async (url, init) => {
      requests.push({ url, body: new URLSearchParams(init.body) });
      const next = responses.shift() ?? { ok: false, status: 500 };
      return { ok: next.ok ?? true, status: next.status ?? 200, json: async () => next.json };
    },
  });
  return { auth, storage, session, requests, assigned, replaced, tick: (s) => (clock += s) };
}

test("is off without a domain and client id", async () => {
  const off = createAuth({ domain: "", clientId: "" });
  assert.equal(off.enabled, false);
  assert.equal(await off.getToken(), null);
  assert.equal(await off.handleRedirect(), false);
});

test("sign-in sends the browser to the login page with a PKCE challenge", async () => {
  const { auth, assigned, session } = setup();
  await auth.signIn();
  const url = new URL(assigned[0]);
  assert.equal(url.origin + url.pathname, "https://login.example.com/oauth2/authorize");
  assert.equal(url.searchParams.get("response_type"), "code");
  assert.equal(url.searchParams.get("client_id"), "client-1");
  assert.equal(url.searchParams.get("redirect_uri"), "https://app.example.com/");
  assert.equal(url.searchParams.get("code_challenge_method"), "S256");
  const { verifier, state } = JSON.parse(session.getItem("auth-pkce"));
  assert.equal(url.searchParams.get("state"), state);
  const expected = Buffer.from(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier))).toString("base64url");
  assert.equal(url.searchParams.get("code_challenge"), expected);
});

test("coming back with a code exchanges it for tokens and cleans the address", async () => {
  const idToken = jwt({ sub: "u1", email: "a@b.com", exp: NOW + 3600 });
  const { auth, session, requests, replaced } = setup({
    search: "?code=abc&state=st1",
    responses: [{ json: { id_token: idToken, refresh_token: "r1" } }],
  });
  session.setItem("auth-pkce", JSON.stringify({ verifier: "ver", state: "st1" }));
  assert.equal(await auth.handleRedirect(), true);
  const body = requests[0].body;
  assert.equal(requests[0].url, "https://login.example.com/oauth2/token");
  assert.equal(body.get("grant_type"), "authorization_code");
  assert.equal(body.get("code"), "abc");
  assert.equal(body.get("code_verifier"), "ver");
  assert.equal(body.get("redirect_uri"), "https://app.example.com/");
  assert.equal(session.getItem("auth-pkce"), null);
  assert.deepEqual(replaced[0].slice(2), ["/chat"]);
  assert.equal(await auth.getToken(), idToken);
  assert.deepEqual(auth.getUser(), { email: "a@b.com", sub: "u1" });
});

test("a login result from another browser or tab is refused", async () => {
  const { auth, session, requests } = setup({ search: "?code=abc&state=WRONG" });
  session.setItem("auth-pkce", JSON.stringify({ verifier: "ver", state: "st1" }));
  await assert.rejects(auth.handleRedirect(), /didn't match/);
  assert.equal(requests.length, 0);
  const none = setup({ search: "?code=abc&state=st1" });
  await assert.rejects(none.auth.handleRedirect(), /didn't match/);
});

test("a cancelled login reports why", async () => {
  const { auth } = setup({ search: "?error=access_denied&error_description=User+cancelled" });
  await assert.rejects(auth.handleRedirect(), /User cancelled/);
});

test("a normal page load changes nothing", async () => {
  const { auth, requests, replaced } = setup({ search: "?page=2" });
  assert.equal(await auth.handleRedirect(), false);
  assert.equal(requests.length + replaced.length, 0);
});

test("an expired token is refreshed once, even for several questions at once", async () => {
  const old = jwt({ sub: "u1", exp: NOW + 10 });
  const fresh = jwt({ sub: "u1", exp: NOW + 7200 });
  const { auth, storage, requests } = setup({ responses: [{ json: { id_token: fresh } }] });
  storage.setItem("auth-tokens", JSON.stringify({ idToken: old, refreshToken: "r1", expiresAt: NOW + 10 }));
  const [a, b] = await Promise.all([auth.getToken(), auth.getToken()]);
  assert.equal(a, fresh);
  assert.equal(b, fresh);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].body.get("grant_type"), "refresh_token");
  assert.equal(JSON.parse(storage.getItem("auth-tokens")).refreshToken, "r1");
});

test("a token that can't be refreshed signs the user out", async () => {
  const old = jwt({ sub: "u1", exp: NOW - 10 });
  const failing = setup({ responses: [{ ok: false, status: 400 }] });
  failing.storage.setItem("auth-tokens", JSON.stringify({ idToken: old, refreshToken: "r1", expiresAt: NOW - 10 }));
  assert.equal(await failing.auth.getToken(), null);
  assert.equal(failing.storage.getItem("auth-tokens"), null);
  const noRefresh = setup();
  noRefresh.storage.setItem("auth-tokens", JSON.stringify({ idToken: old, refreshToken: null, expiresAt: NOW - 10 }));
  assert.equal(await noRefresh.auth.getToken(), null);
});

test("a token still valid is returned without any request", async () => {
  const { auth, storage, requests } = setup();
  const token = jwt({ sub: "u1", exp: NOW + 3600 });
  storage.setItem("auth-tokens", JSON.stringify({ idToken: token, refreshToken: "r", expiresAt: NOW + 3600 }));
  assert.equal(await auth.getToken(), token);
  assert.equal(requests.length, 0);
});

test("signing out forgets the tokens and ends the session", () => {
  const { auth, storage, assigned } = setup();
  storage.setItem("auth-tokens", "{}");
  auth.signOut();
  assert.equal(storage.getItem("auth-tokens"), null);
  const url = new URL(assigned[0]);
  assert.equal(url.pathname, "/logout");
  assert.equal(url.searchParams.get("logout_uri"), "https://app.example.com/");
});

test("claims can be read, and junk gives null", () => {
  assert.equal(decodeClaims(jwt({ email: "é@b.com" })).email, "é@b.com");
  assert.equal(decodeClaims("junk"), null);
  assert.equal(new AuthRequiredError().name, "AuthRequiredError");
});

test("authHeaders gives a Bearer header, or throws when signed out, or is empty when sign-in is off", async () => {
  const { auth, storage } = setup();
  await assert.rejects(auth.authHeaders(), AuthRequiredError);
  const token = jwt({ sub: "u1", exp: NOW + 3600 });
  storage.setItem("auth-tokens", JSON.stringify({ idToken: token, refreshToken: "r", expiresAt: NOW + 3600 }));
  assert.deepEqual(await auth.authHeaders(), { Authorization: `Bearer ${token}` });
  assert.deepEqual(await createAuth({ domain: "", clientId: "" }).authHeaders(), {});
});

test("isAuthError spots a missing sign-in and a 401 from the server", () => {
  assert.equal(isAuthError(new AuthRequiredError()), true);
  assert.equal(isAuthError({ response: { status: 401 } }), true);
  assert.equal(isAuthError({ response: { status: 500 } }), false);
  assert.equal(isAuthError(new Error("x")), false);
  assert.equal(isAuthError(undefined), false);
});
