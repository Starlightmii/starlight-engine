# Installation · Starlight Engine

## Choose a path

| Profile | Command | Effect |
|---|---|---|
| Orbit preview | bash install.sh --preview | Offline interactive simulation; no installation |
| Readiness check | bash install.sh --check | Checks local prerequisites; no setup writes |
| Terminal application | bash install.sh --yes | Creates/reuses Python runtime and registers launcher |
| Terminal application with sound | bash install.sh --sound | Real setup with opt-in Orbit event cues |
| Existing environment | bash install.sh --python /absolute/venv/bin/python | Reuses Python 3.11 environment without pip changes |
| Full voice stack | bash install.sh --full -- [options] | Explicitly registers/starts provisioned user services |

Orbit 2.9 is in [scripts/orbit](../scripts/orbit/README.md). Its recovery drills, sound laboratory, guided setup, reduced-motion mode, and sample SHA-256 checks are simulations. The live installation uses real subprocess completion and never presents simulated progress as an actual successful install. The earlier preview is preserved at scripts/orbit-demo.sh for its existing tests.

## Prerequisites

Use a regular Linux desktop user, not sudo. Install Python 3.11 with venv/ensurepip, Bash and Git. A full voice stack additionally requires the Granite CPU ASR binary/model (built by `scripts/install_granite_asr.sh`, zero GPU VRAM; the legacy Parakeet GPU engine remains optional), a GSV-TTS-Lite environment, CUDA llama.cpp, PipeWire/PulseAudio, and the model files. System packages are intentionally not installed automatically.

Clone using an authorized GitHub credential helper:

```sh
git clone https://github.com/Starlightmii/starlight-engine.git
cd starlight-engine
bash install.sh --check
bash install.sh --yes
```

The installer creates an isolated .venv only when needed, or accepts --python to reuse a prepared environment. It verifies the UI entry point before registering ~/.local/bin/starlight. It refuses to replace an unrelated launcher. Existing checkouts are not overwritten or pulled automatically. Use --plain or NO_COLOR=1 for no animation; sound is opt-in. A downloaded bootstrap supports --path and --ref to select a dedicated checkout and reviewed branch/tag.

If a current development checkout is running, do not run a new full installation on top of its existing service units. Review the units first; use a test user or a separate machine for fresh-install validation.

## Provision models and runtimes

See [Models](MODELS.md). Model downloads are explicit and must fit the destination and root filesystem headroom.

The full installer validates imports, executable paths, model assets, and rendered systemd units before registering anything. Use your exact paths:

```sh
bash scripts/install_granite_asr.sh   # builds transcribe-cli + verifies the GGUF model

python3 scripts/install-local.py --check \
  --voice-python /path/to/voice-venv/bin/python \
  --asr-python /path/to/asr-venv/bin/python \
  --tts-python /path/to/gsv-lite-venv/bin/python \
  --llm-model /path/to/your-model.gguf \
  --llama-server /path/to/llama-server \
  --gsv-models /path/to/gsv-cache \
  --voice-assets /path/to/voice-bundle
```

After inspecting preflight, use the same command without --check to install and start the five local user units. For a new coordinator environment, replace --voice-python with --bootstrap-voice /absolute/new/environment and run with Python 3.11. This does not build the GPU ASR/TTS environments or install CUDA. Existing differing units are not overwritten. For GPU dependencies, use the supported upstream packages and tested versions for your CUDA/driver combination.

ASR defaults to the native C++ Granite Speech 5.0 CPU engine (`--asr-engine granite`, 0 MiB VRAM; optionally `--granite-bin`/`--granite-model` to override the unit paths). The legacy Parakeet GPU engine remains available with `--asr-engine parakeet --asr-model /path/to/parakeet-unified-en-0.6b.nemo`.

### Optional CPU wake and Spark configuration

The full installer accepts two additional options. Use the same options for preflight and installation.

- `--power-volume "/path/to/mounted disk"` installs [power controls and the CPU keyword listener](POWER_MODES.md) on a separate mounted volume. Preflight checks the mount and space. The install step downloads the checked English keyword bundle, sets up the voice environment and adds user service guards. Existing installations can run `scripts/install_power_modes.py` independently.
- `--spark-draft /path/to/matching-draft.gguf` selects the Spark X2.6 4B profile. Supply the matching target through `--llm-model` and a DSpark-enabled llama.cpp build through `--llama-server`. The model and warmup use the same `spark-x2.6-4b` alias. Leave out the draft option for a standard llama.cpp installation with the `starlight-local` alias.

Both profiles bind to loopback port 8081. Preflight reads the supplied paths and validates the generated services without starting the models. Check the GPU and model compatibility during the first real startup. Keep the model files on a drive mounted before the services start.

## Verify

```sh
starlight status
starlight ui
curl -fsS http://127.0.0.1:8760/health
curl -fsS http://127.0.0.1:8780/health/ready
curl -fsS http://127.0.0.1:9880/health
```

Use Doctor to inspect the selected model, microphone ownership, available GPU memory and readiness. Do not interpret a listening port as proof of physical audio or successful model generation. Use starlight off to stop configured services.

## Troubleshooting and updates

- **Python:** use an explicit Python 3.11 path if the distribution defaults to a newer version.
- **Storage:** bulk writes are blocked when the configured reserve would be breached. Reuse provisioned runtimes or free space deliberately; never delete model assets or private data automatically.
- **GitHub:** authenticate before cloning a private repository. Do not embed tokens in URLs.
- **Hugging Face:** authenticate in your own shell using the official client. Private model repositories require read permission.
- **Existing services:** differing unit files require manual review rather than silent replacement.
- **Updates:** fetch and review a new Git commit in the release checkout, then repeat preflight. Keep working configuration, model paths and backups.
- **Uncertain actions:** recover by request ID with starlight chat --result ID; never rerun a command solely because its HTTP result was lost.

Fresh-machine GPU installation and real acoustic testing are still open release gates.

For an existing local development checkout, use a single canonical repository directory named starlight-engine. Keep private model assets and host-specific service configuration local. Moving an existing installation requires updating its service paths, launcher and external asset symlinks; do not install a second checkout over the running configuration.
