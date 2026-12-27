# Changelog

All notable changes to this project are documented here. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.4.2] - 2026-12-27

### Security

- **A small page of deeply nested tags no longer keeps a core busy for minutes.** Cleaning an engine's reply, and reading the text out of a chapter, cost more the deeper the markup went: 140 KB of nested tags took over a minute and a half. Both now read the page in one pass, and the same page takes a fifth of a second.
- **Terms an engine proposes are checked before they are returned.** A term must occur in the chapter's text, be a single line without markup, and stay within 64 characters for the source and 128 for the translation, and one reply gives 50 at most. A chapter written to steer a model could otherwise plant entries that the caller stores and sends with every later chapter.
- **One chapter costs an engine 64 requests at most.** A chapter that needs more is refused for that engine and goes to the next one.

### Fixed

- **A short rate limit is waited out for as long as the provider asks.** The wait an OpenAI-compatible provider names in `Retry-After` was ignored, so the retries could be used up before the limit had passed.
- **The requests per second or minute of a provider count every chunk of a split chapter**, and every retry of one. A chapter used to count once however many requests it took, so a few chapters at a time went over the limit.
- A chunk of a split chapter that fails is tried again by itself, as often as the failure policy says. The whole chapter used to be sent again.
- An HTML comment is no longer sent to an engine without markup support and written back as visible text.

## [0.4.1] - 2026-12-27

### Fixed

- **The Bing engine works again.** Microsoft removed the token endpoint it started with, so every request failed with `auth failed: 404 Not Found`. It now posts to the endpoint Edge's own page translator uses, which needs no token.
- A `<` or `&` in a plain text segment sent to Bing is no longer read as markup.

## [0.4.0] - 2026-12-27

### Security

- **The mounted app no longer reads `X-Forwarded-Prefix`.** Any client could send it to make the router match a different path than the one a host's auth gate had approved, which let unauthenticated callers read `GET /config`, `/engines` and `/schema` through a gate that leaves `/static/` open. Behind a prefix-stripping proxy, use uvicorn's `--root-path`.
- **A stored key stays with its endpoint.** Changing a provider's `base_url` or `kind` is refused with `422 secret_required` unless the request sends the key again or clears it. Before, whoever could edit the config could point a provider at their own host and receive the saved key.
- **Translated HTML is cut down to the markup of its source.** Tags and attributes the source does not have are removed from an engine's reply and counted in `warnings`, so a steered model or a dishonest provider cannot hand a caller a script or an event handler.
- **Engine errors no longer return the provider's response body**, only its status. The body is in the log. With a configurable endpoint it could be used to read pages inside the network.
- **The request body limit also counts bodies sent without a `Content-Length`.** A chunked request used to pass it.
- `config.yml` is written readable by its owner only.

### Added

- `TRANSLATOR_API_TOKEN`: when set, every API call needs `Authorization: Bearer <token>`. The dashboard takes it as `/#token=<token>` and keeps it for the tab. `create_app(api_token=...)` does the same for an embedding host.
- `TRANSLATOR_ALLOWED_HOSTS`, and `create_app(allowed_hosts=...)`: the host names the service answers to.

### Changed

- **The standalone server checks the `Host` header.** IP addresses, `localhost` and single-label names are always accepted; any other name must be listed in `TRANSLATOR_ALLOWED_HOSTS` (`*` accepts all). A deployment reached under a domain name needs that variable set after upgrading.
- A request may carry at most 50,000 glossary terms.
- Config edits made at the same moment no longer undo each other.
- GitHub Actions from third parties are pinned to commits, and workflow inputs reach scripts through the environment.

## [0.3.2] - 2026-12-27

### Changed

- The Docker image is built with FastAPI 0.169.0. The other dependencies of the image are unchanged.

## [0.3.1] - 2026-12-27

### Changed

- The minimum is now Python 3.11.5, the same as in Lightnovel Crawler.

## [0.3.0] - 2026-12-26

### Changed

- Language detection now runs fastText's compressed model, which is bundled and read in pure Python. It replaces `langdetect`, which publishes no Python 3 wheel, so installing with source builds disabled (`uv pip install --no-build`) now works ([#2](https://github.com/lncrawl/translator/issues/2)). The model file (1 MB) is licensed CC BY-SA 3.0.
- Text that carries too little evidence to name a language is now reported as `und` instead of a guess.

### Removed

- Support for Python 3.9 and 3.10. The minimum is now Python 3.11.

## [0.2.2] - 2026-07-31

### Changed

- **Config shape**: everything specific to an engine kind now lives in an entry's `settings` object, declared by the kind's own Pydantic models and served as JSON Schema at `GET /schema`. Providers are `{id, kind, settings}`, engines `{id, provider, enabled, settings}`. Files and PATCH bodies using the old flat keys (`api_key`, `base_url`, `model`, …) still load and are rewritten on the next save, but are deprecated. Unknown settings keys are rejected.
- The failure policy can now be overridden per provider and per engine, resolved engine > provider > global.

### Removed

- **DeepL no longer takes a `base_url`** — the endpoint is derived from the key (`:fx` selects the free host). A config that sets it is now rejected; delete the key to load.
- `monthly_chars`, which nothing read. It is dropped from older files on load.
- Bing's `max_input_tokens` is bounded by what the service accepts (20k) rather than silently clamped, so a config asking for more is now rejected.

## [0.2.1] - 2026-07-25

- Add PyPI classifiers and keywords
- Reorganize the package into layered subpackages
- Redact credentials before sending them via APIs

## [0.2.0] - 2026-07-24

### Added

- Public exception taxonomy under a common `TranslatorError` base, re-exported from the top-level `translator` namespace: `TranslatorError`, `ApiError`, `AbortedError`, and the new `InvalidRequestError`. Embedding hosts can now map translator errors without importing pydantic or reaching into internal modules. The sync `TranslatorService.translate_text`/`translate_html` methods raise `InvalidRequestError` (instead of leaking pydantic's `ValidationError`) when a dict payload fails validation.
- `detect_code(text) -> str | None`: a free function returning the bare ISO 639-1 code (or `None` for `"und"`), for callers that only want the code. Stays loop-free — it never constructs a `TranslatorService`.
- The response models `TranslateTextResponse` / `TranslateHtmlResponse` are now re-exported from the top-level `translator` namespace (for host typing).

### Changed

- `AbortedError` now subclasses `TranslatorError` rather than `RuntimeError`. It remains importable from `translator.service` for backward compatibility.

## [0.1.3] - 2026-07-24

### Added

- Embedded auth (`create_app(auth=True)`) now also declares an HTTPBasic scheme alongside HTTPBearer, so the docs' Authorize dialog offers both — matching hosts that accept either credential.

## [0.1.2] - 2026-07-24

### Added

- Optional auth for embedded mode: `create_app(auth=True)` declares an `HTTPBearer` scheme so the mounted dashboard's docs show an Authorize button, and the dashboard reads an admin token from the page's URL fragment (`#token=…`) and sends it as a Bearer header on its API calls. The token is not enforced here — the mounting host verifies it. Standalone use is unchanged (unauthenticated).

### Fixed

- `__version__` is now read from the installed package metadata instead of a hardcoded constant, which had drifted (the 0.1.1 release reported `0.1.0`).

## [0.1.1] - 2026-07-24

### Fixed

- `BingEngine` no longer binds an `asyncio.Lock` at construction; on Python 3.9 this crashed (or bound to the wrong loop) when the embedded `TranslatorService` was first constructed from a non-main host thread.

### Added

- `py.typed` marker so type checkers use the package's annotations.

## [0.1.0] - 2026-07-24

First release.

### Added

- Stateless translation service for web novels: `POST /translate/text` for batched short strings and `POST /translate/html` for whole chapters, with per-request glossaries in and newly extracted terms out so callers can keep names consistent across thousands of chapters.
- Switchable engines behind one router: OpenAI-compatible LLM endpoints, DeepL, Bing (keyless), and Baidu — with routing lanes, client-side rate limiting, provider-shared concurrency, retries, cooldowns, and quota-aware failover.
- Providers/engines/routing managed at runtime through a browser dashboard and CRUD API; changes apply atomically and persist to a sparse YAML overlay on the built-in defaults.
- Local language detection (`POST /detect`): Unicode-script heuristics for CJK plus a seeded `langdetect` fallback — no network, no engine quota.
- Embedded mode for host applications: `TranslatorService`, a thread-safe synchronous facade running the engine router on a dedicated event-loop thread, with cooperative cancellation and timeouts; `service.create_app()` mounts the dashboard sharing the live config.
- Standalone deployment via Docker (`ghcr.io/lncrawl/translator`) or the `server` extra (`uvicorn translator.main:app`).
- Python 3.9+ support.

[0.3.1]: https://github.com/lncrawl/translator/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/lncrawl/translator/compare/v0.2.2...v0.3.0
[0.2.2]: https://github.com/lncrawl/translator/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/lncrawl/translator/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/lncrawl/translator/compare/v0.1.3...v0.2.0
[0.1.3]: https://github.com/lncrawl/translator/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/lncrawl/translator/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/lncrawl/translator/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/lncrawl/translator/releases/tag/v0.1.0
