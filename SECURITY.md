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

## Known limitations

- The plugin builds on AstrBot's private provider APIs (`provider_cls_map`,
  `provider_registry`, `ProviderManager` internals) because AstrBot has no
  public provider-adapter plugin API yet. It fails closed with a clear message
  when those APIs are missing, but compatibility depends on AstrBot 4.x.
- Third-party use of OpenCode Go is subject to OpenCode's own abuse monitoring
  and terms; the Go plan is documented for coding agents.
