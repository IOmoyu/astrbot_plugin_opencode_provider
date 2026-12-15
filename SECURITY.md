# Security Policy

## Supported versions

| Version | Supported |
| :--- | :--- |
| 0.2.x | Yes |
| 0.1.x | No (please upgrade) |

## Reporting a vulnerability

Please open a private security advisory on GitHub or contact the maintainer
before disclosing details publicly. Include:

- plugin version and AstrBot version,
- a minimal reproduction or the affected code path,
- impact assessment (key exposure, unexpected egress, config loss, …).

We aim to acknowledge reports within 7 days.

## Security model and boundaries

- The plugin talks **only** to `https://opencode.ai` (fixed host, port 443,
  exact paths for model requests; catalog/usage requests do not follow
  redirects). The model request hook also enforces the model allowlist.
- The API key lives in the AstrBot plugin config. AstrBot's `secret: true`
  only masks the value in the WebUI; the on-disk config is plaintext. Use a
  dedicated, revocable key.
- The plugin never logs the API key and never includes upstream response
  bodies in errors. Only status codes and fixed hints are surfaced.
- `x-opencode-session` is `HMAC-SHA256(salt, conversation id)` with a random
  per-install salt stored in the plugin data directory. Plain hashing of a
  potentially guessable conversation id would allow offline re-identification.
- The plugin does not spawn processes, does not `eval`/`exec`, and does not
  read environment variables or files outside its own data directory.
- The optional WebUI quota page calls authenticated plugin Web APIs
  (`/usage`, `/dashboard`). Server-side it may read the Go usage windows, public
  Go model metadata, `/api/v2/me`, the workspace usage export CSV (90 days:
  requests/tokens/costs, aggregated into totals/top models/daily series) and
  budget policies/member tags when the configured key has the matching scopes.
  The API key, raw CSV and raw upstream bodies are never exposed to the browser;
  only aggregated numbers, model metadata and reasons for unavailable sections
  are returned. Responses are cached (30 s quota, 5 min workspace/export/budget,
  1 h model metadata, 10 min members) and the page ships no third-party scripts
  or CDN assets.
- The dashboard honours the OpenCode key's scopes: without `usage:read` /
  `budgets:read` (or when the key belongs to a regular workspace member) those
  sections are skipped and report the reason instead of attempting privileged
  calls. Tag-audience budgets additionally require `members:read`; membership
  pagination is capped at 1000 members, beyond which tag-based budget spend is
  skipped with a reason instead of being silently truncated.
- The dashboard routes are protected by AstrBot's `plugin` scope: only a
  logged-in Dashboard session or an admin-created AstrBot API key with the
  `plugin` scope can call them, and handlers reject requests without an
  authenticated AstrBot caller identity. AstrBot 4.30's Dashboard has a single
  configured administrator account (no per-user roles), so any authenticated
  Dashboard user is effectively an admin; the page therefore treats them as
  authorized to view workspace-aggregated usage, budget progress and member
  display names. Deployments that share Dashboard access or plugin-scoped API
  keys with other people should restrict access accordingly. Responses never
  include the OpenCode key, key-owner email, key prefix, workspace ID,
  per-request prompts, raw CSV or raw upstream bodies.
- The plugin's Web API routes (`/usage`, `/dashboard`) are removed from
  `context.registered_web_apis` only when the handler is bound to the
  terminating instance: a hot reload keeps the replacement instance's handlers,
  while disable/uninstall leaves no stale route. A partial registration failure
  rolls back this attempt's routes and restores handlers it replaced.
- Usage exports are streamed and rejected as soon as the 16 MB cap is exceeded
  (including a declared `Content-Length` over the cap), and CSV bodies are
  schema-validated; empty/HTML/malformed exports are reported as unavailable
  instead of being cached as zero usage. Dashboard caches are generation- and
  key-checked so key rotation or overlapping in-flight fetches cannot publish
  stale workspace data. One credential is pinned for the whole dashboard
  aggregation: if the key changes mid-request the snapshot is discarded and
  retried once with the new key (a second change returns 409), so rows from one
  workspace can never be combined with policies from another.
- CPU-heavy aggregation (CSV parsing, usage summary and budget spend) runs in
  worker threads so large workspaces do not block AstrBot's event loop. Derived
  aggregates are cached by the pinned credential + the *actual* unique snapshot
  IDs of every input (export, policies, members) — not by second-resolution
  timestamps or mutable generation counters — capped by the next UTC
  midnight/`endsAt` transition (at most 120 s) and bypassed by explicit refresh.
  A superseded worker (stale export/policy/member response or rotated key)
  still returns its own result to its caller but never publishes it, so an old
  workspace's aggregate cannot replace the current one for later requests.
- Budget spend is an approximation derived from the usage export's `cost_usd`
  (UTC day/month rollups): Go subscription usage may be reported at $0, daily
  budgets are approximated from today's totals, `models` selectors match by
  model ID only, and selectors with vendor/price filters are not estimated.
  Expired rules (`endsAt`) never contribute spend, over-budget badges or status;
  unsupported audience modes and member records missing from the listing degrade
  with explicit reasons rather than being approximated as "no tags".

## Known limitations

- The plugin builds on AstrBot's private provider APIs (`provider_cls_map`,
  `provider_registry`, `ProviderManager` internals) because AstrBot has no
  public provider-adapter plugin API yet. It fails closed with a clear message
  when those APIs are missing, but compatibility depends on AstrBot 4.x.
- Third-party use of OpenCode Go is subject to OpenCode's own abuse monitoring
  and terms; the Go plan is documented for coding agents.
