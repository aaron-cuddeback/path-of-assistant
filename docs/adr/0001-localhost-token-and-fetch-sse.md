# ADR 0001. Localhost token auth and fetch-based SSE

## Status

Accepted.

## Context

The local backend listens on `127.0.0.1` across fallback ports `8765` through `8775`. Browser cookies set on `localhost` ignore port boundaries under RFC 6265, so an `HttpOnly` cookie leaks across unrelated local dev servers. Single-use tickets break browser `EventSource` automatic reconnect loops with HTTP `401`.

## Decision

Use a `0600` bearer token file (`backend/data/server_token`), enforce `Host`, `Origin`, and exact-port CORS in outermost `LocalhostSecurityMiddleware`, and replace browser `EventSource` with `fetch`-based SSE sending `X-POA-Token`.

## Consequences

Unauthenticated requests and DNS-rebinding hosts fail with HTTP `401` or `403`. Split-port frontend development requires matching port configuration. Windows NTFS ACL tightening and crash-time token rotation are deferred to Issue #3.
