# AGENTS.md

A stateless HTTP service that translates web novels, and the `lncrawl-translator` package that
[lightnovel-crawler](https://github.com/lncrawl/lightnovel-crawler) (`../lncrawl`) runs in its own process. It translates short
texts (titles, tags, a synopsis) and chapters of about 2000 words in HTML, whose markup must survive. Chinese, Korean and Japanese
to English matter most.

## Commands

```bash
uv sync
uv run poe check        # ruff, mypy and pytest. Run it before you finish
uv run poe dev          # the server with auto-reload
uv run poe docker       # build and start the container
uv run poe live-test    # real engines. Needs config.yml with a key, and spends a little quota
```

## Decided with the owner

1. **It costs nothing**: free tiers of hosted engines, and a local model to fall back on. The config chooses.
2. **It keeps nothing**: no queue, no novels, no progress. lncrawl does that.
3. **The glossary passes through**: it comes with a request, goes into the prompt, and comes back with new terms.
4. **Days for a whole novel are fine.** Design for the limits of free tiers, not for speed.
5. **It runs on a small server**: a few cores, about 8 GB of memory, no GPU.

Ask before a critical design decision, a large refactoring or a deletion.

## Where things are (`translator/`)

**Imports go down this list, never up.** Only the top level is public.

- top level: `schemas.py` (the contract), `service.py` (the sync front for lncrawl), `errors.py`, `main.py`
- `server/`: the HTTP front and the dashboard
- `core/`: `router.py` (which engine, retries, fallback), `pipeline.py` (chunks, glossary, the answer), `limits.py`, `store.py`
- `engines/`: one class for each `kind`, listed in `registry.py`. `prompts.py` has the prompts
- `text/`: HTML, languages, detection, glossary. Knows nothing of engines or HTTP
- `config/`: `config.yml` is laid over `defaults.py`, merged by id. `legacy.py` reads older files. The `settings` of an engine are
  an opaque dict here, and `engines.validate_config` checks them

`tests/helpers.py` has `FakeEngine`, and `tests/fixtures/` has chapters in zh, ja and ko.

## Adding an engine

One file in `engines/` with the `Engine` subclass and its `ProviderSettings` and `EngineSettings`, then a line in `registry.py` and
in the `EngineKind` literal. Capabilities, languages and the dashboard form follow from the class, without JavaScript.

- **Declare every setting with `setting()` or `credential()`.** Both want an explicit `secret=`, and the registry refuses to import
  without it, since a token that is not marked could be read through `GET /config`.
- **A field that decides where credentials are sent takes `endpoint=True`.** The API then refuses to change it while it keeps a
  stored secret, so that a key cannot be sent to somebody else's host.
- Narrow an inherited field instead of overriding a method, as bing and baidu do.
- `enabled` stays outside of `settings`.

## Conventions

- Python 3.11.5 and later, as in lncrawl.
- A comment is one line, for what the code cannot say.
- Keep the image small: models are mounted or downloaded, not built in. The language model of 1 MB is the exception.
- **Never commit or push.** Draft the message instead: an imperative subject, no AI attribution.

## Releasing

Add `## [x.y.z] - YYYY-MM-DD` at the top of `CHANGELOG.md`, which sets the version. Push to `main`, then run **Bump Version**. It tags,
and that releases to GitHub, PyPI and the image.
