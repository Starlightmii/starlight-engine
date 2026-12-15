# Starlight Engine source manifest

The GitHub repository is the source of truth for the engine, terminal UI, optional clients, installers, tests and documentation. Large inference model bundles and user-local runtime data are provisioned independently.

## Included

- Python and JavaScript/TypeScript source, runtime configuration templates, service definitions, dependency pins and launchers.
- Backend and UI regression tests and offline/synthetic test fixtures.
- Orbit 2.9 preview source and tests, and real setup integration.
- Small previously vendored FireRed model assets and their upstream documentation.
- Installation, architecture, model setup and development-release notes.

## Excluded

Local model downloads and partial transfers, personal voice recordings, credentials, logs, private agent session state, local reports, caches, Python environments, node_modules, and runtime symlinks. Older Git history is not rewritten by a source release.

## Model and state locations

Choose local asset paths explicitly when running scripts/install-local.py. See docs/MODELS.md for the compatible voice asset layout and the pinned Hugging Face retrieval helper. The installed user runtime owns its own configuration and state; no credentials belong in Git.

## Release and verification

The new named checkout is independent of a running development tree. The installer rejects conflicting launchers and differing service units. A successful read-only preflight does not prove that a fresh GPU installation or real microphone/speaker conversation works.

Hugging Face source mirrors contain a Git archive of a reviewed committed revision and a SHA-256 manifest, not a second copy of the large models.
