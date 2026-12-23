// Sign-in with Amazon Cognito's hosted login page, using the authorization code
// flow with PKCE (the right flow for a browser app: no client secret, and the
// code can't be used by anyone who steals it).
//
//   signIn()        sends the browser to the login page
//   handleRedirect()  on the way back, swaps the code in the address for tokens
//   getToken()      the ID token to send to the backend, refreshed when it expires
//   signOut()       forgets the tokens and ends the Cognito session
//
// Tokens are kept in localStorage so a reload doesn't sign you out. That means
// any script running on the page could read them, so keep the site free of
// third-party scripts.

import { AUTH_CLIENT_ID, AUTH_DOMAIN, AUTH_REDIRECT_URI } from "./config.js";

const TOKENS_KEY = "auth-tokens";
const PKCE_KEY = "auth-pkce";
// Refresh a little early, so a token doesn't expire while a question is on its way.
const MARGIN_SECONDS = 60;

export class AuthRequiredError extends Error {
  constructor(message = "Please sign in.") {
    super(message);
    this.name = "AuthRequiredError";
  }
}

const toBase64Url = (bytes) =>
  btoa(String.fromCharCode(...new Uint8Array(bytes)))
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replace(/=+$/, "");

/** Reads the claims out of a JWT. This does not check the signature; the backend does. */
export function decodeClaims(token) {
  try {
    const payload = token.split(".")[1].replaceAll("-", "+").replaceAll("_", "/");
    const bytes = Uint8Array.from(atob(payload), (c) => c.charCodeAt(0));
    return JSON.parse(new TextDecoder().decode(bytes));
  } catch {
    return null;
  }
}

/** True when a request failed because the user isn't signed in (or the sign-in expired). */
export const isAuthError = (error) =>
  error instanceof AuthRequiredError || error?.response?.status === 401;

export function createAuth({
  domain = AUTH_DOMAIN,
  clientId = AUTH_CLIENT_ID,
  redirectUri = AUTH_REDIRECT_URI || (typeof window !== "undefined" ? `${window.location.origin}/` : ""),
  storage = typeof localStorage !== "undefined" ? localStorage : null,
  session = typeof sessionStorage !== "undefined" ? sessionStorage : null,
  fetchImpl = (...args) => fetch(...args),
  location = typeof window !== "undefined" ? window.location : null,
  history = typeof window !== "undefined" ? window.history : null,
  now = () => Date.now() / 1000,
  crypto: cryptoImpl = globalThis.crypto,
} = {}) {
  const enabled = Boolean(domain && clientId);
  const base = domain.replace(/\/+$/, "");
  let refreshing = null;

  const readTokens = () => {
    try {
      return JSON.parse(storage.getItem(TOKENS_KEY));
    } catch {
      return null;
    }
  };
  const clearTokens = () => storage?.removeItem(TOKENS_KEY);

  const tokenRequest = async (params) => {
    const response = await fetchImpl(`${base}/oauth2/token`, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ client_id: clientId, ...params }).toString(),
    });
    if (!response.ok) throw new Error(`Sign-in failed (${response.status})`);
    return response.json();
  };

  const saveTokens = (result, previous) => {
    const claims = decodeClaims(result.id_token);
    const tokens = {
      idToken: result.id_token,
      // A refresh answer has no new refresh token, so keep the old one.
      refreshToken: result.refresh_token ?? previous?.refreshToken ?? null,
      expiresAt: claims?.exp ?? now() + (result.expires_in ?? 3600),
    };
    storage.setItem(TOKENS_KEY, JSON.stringify(tokens));
    return tokens;
  };

  return {
    enabled,

    /** Sends the browser to the Cognito login page. */
    async signIn() {
      const verifier = toBase64Url(cryptoImpl.getRandomValues(new Uint8Array(32)));
      const state = toBase64Url(cryptoImpl.getRandomValues(new Uint8Array(16)));
      const challenge = toBase64Url(
        await cryptoImpl.subtle.digest("SHA-256", new TextEncoder().encode(verifier)),
      );
      session.setItem(PKCE_KEY, JSON.stringify({ verifier, state }));
      const query = new URLSearchParams({
        response_type: "code",
        client_id: clientId,
        redirect_uri: redirectUri,
        scope: "openid email",
        state,
        code_challenge: challenge,
        code_challenge_method: "S256",
      });
      location.assign(`${base}/oauth2/authorize?${query}`);
    },

    /**
     * Call once when the page loads. If the address holds a login result (?code=...),
     * trades it for tokens and removes it from the address. Returns true when a
     * sign-in was just completed.
     */
    async handleRedirect() {
      if (!enabled) return false;
      const params = new URLSearchParams(location.search);
      if (!params.has("code") && !params.has("error")) return false;

      const saved = (() => {
        try {
          return JSON.parse(session.getItem(PKCE_KEY));
        } catch {
          return null;
        }
      })();
      session.removeItem(PKCE_KEY);
      history.replaceState({}, "", location.pathname);

      if (params.has("error")) throw new Error(params.get("error_description") || "Sign-in was cancelled.");
      if (!saved || saved.state !== params.get("state")) {
        throw new Error("The sign-in didn't match this browser. Please try again.");
      }
      saveTokens(
        await tokenRequest({
          grant_type: "authorization_code",
          code: params.get("code"),
          redirect_uri: redirectUri,
          code_verifier: saved.verifier,
        }),
      );
      return true;
    },

    /** The ID token to send to the backend, or null when the user must sign in. */
    async getToken() {
      if (!enabled) return null;
      const tokens = readTokens();
      if (!tokens?.idToken) return null;
      if (tokens.expiresAt - MARGIN_SECONDS > now()) return tokens.idToken;
      if (!tokens.refreshToken) {
        clearTokens();
        return null;
      }
      // Several questions at once share one refresh.
      refreshing ??= tokenRequest({ grant_type: "refresh_token", refresh_token: tokens.refreshToken })
        .then((result) => saveTokens(result, tokens).idToken)
        .catch(() => {
          clearTokens();
          return null;
        })
        .finally(() => {
          refreshing = null;
        });
      return refreshing;
    },

    /**
     * Headers for a request to the backend: { Authorization: "Bearer ..." }, or {}
     * when sign-in is off. Throws AuthRequiredError when sign-in is on and the
     * user isn't signed in.
     */
    async authHeaders() {
      if (!enabled) return {};
      const token = await this.getToken();
      if (!token) throw new AuthRequiredError();
      return { Authorization: `Bearer ${token}` };
    },

    /** Who is signed in, for showing in the page: { email, sub } or null. */
    getUser() {
      const claims = readTokens()?.idToken && decodeClaims(readTokens().idToken);
      return claims ? { email: claims.email ?? "", sub: claims.sub } : null;
    },

    /** Forgets the tokens and ends the Cognito session. */
    signOut() {
      clearTokens();
      const query = new URLSearchParams({ client_id: clientId, logout_uri: redirectUri });
      location.assign(`${base}/logout?${query}`);
    },
  };
}

/** The sign-in used by the app, set up from VITE_AUTH_* in config.js. */
export const auth = createAuth();
