// Addresses of the backend. Set these when building for the cloud, for example
//   VITE_API_URL=https://api.example.com VITE_WS_URL=wss://ws.example.com npm run build
// They are read at build time. Locally the defaults work as they are.

/** The REST API (downloads, filings list, popular questions). */
export const API_URL = import.meta.env?.VITE_API_URL ?? "http://127.0.0.1:8000";

/**
 * The chat WebSocket. When empty, the chat uses the HTTP stream at /v1/chat.
 * Locally the backend also serves one at ws://127.0.0.1:8000/v1/ws/chat.
 */
export const WS_URL = import.meta.env?.VITE_WS_URL ?? "";

/**
 * Sign-in (Amazon Cognito hosted login, or any OIDC provider with the same
 * endpoints). Leave both empty to run without sign-in, as in local development.
 *   VITE_AUTH_DOMAIN     e.g. https://my-app.auth.us-east-1.amazoncognito.com
 *   VITE_AUTH_CLIENT_ID  the app client id (a public client, no secret)
 *   VITE_AUTH_REDIRECT_URI  optional; defaults to this site's address
 */
export const AUTH_DOMAIN = import.meta.env?.VITE_AUTH_DOMAIN ?? "";
export const AUTH_CLIENT_ID = import.meta.env?.VITE_AUTH_CLIENT_ID ?? "";
export const AUTH_REDIRECT_URI = import.meta.env?.VITE_AUTH_REDIRECT_URI ?? "";
