# Security Policy

## Supported versions

| Version | Supported |
| :--- | :--- |
| 0.3.x | Yes |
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

- Legacy Zen remains on the existing plugin-managed path. Go chat uses the
  AstrBot provider implementation or its tagged backport: AstrBot's provider
  configuration determines chat endpoints, proxies and Go session headers.
- Native Go stores credentials in AstrBot's provider configuration. The plugin
  can read an eligible official Go credential for `/ocusage`; it must not reuse
  a custom gateway credential for an OpenCode official API request. The WebUI's
  secret field masks on-screen values but does not encrypt disk storage.
- Usage requests use the fixed official HTTPS endpoint without redirects.
  Configuration backups may include plaintext credentials; keep them private.

## Known limitations

- The plugin builds on AstrBot's private provider APIs (`provider_cls_map`,
  `provider_registry`, `ProviderManager` internals) because AstrBot has no
  public provider-adapter plugin API yet. It fails closed with a clear message
  when those APIs are missing, but compatibility depends on AstrBot 4.x.
- Third-party use of OpenCode Go is subject to OpenCode's own abuse monitoring
  and terms; the Go plan is documented for coding agents.
