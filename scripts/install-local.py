#!/usr/bin/env python3
"""Install the local Linux voice stack from explicitly provisioned runtimes and models."""
import argparse
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
from storage_guard import require_space

ROOT = Path(__file__).resolve().parents[1]
UNITS = {
    "starlight-asr": "services",
    "starlight-ggml-tts": "runtime",
    "starlight-llm": "services",
    "starlight-engine": "services",
    "starlight-voice-loop": "services",
}


def existing(parser, value, directory=False):
    path = Path(value).expanduser().absolute()
    if not (path.is_dir() if directory else path.is_file()):
        parser.error(f"Missing {'directory' if directory else 'file'} {path}")
    if any(char in str(path) for char in ('\n', '\r', '"', '\\', '%', '$')):
        parser.error(f"Path contains characters unsupported by the service installer: {path!s}")
    return path


def installed_llm(body, paths, root):
    """Render new installations from supplied assets. Keep the owner's launcher intact."""
    draft = paths.get("spark_draft")
    alias = "spark-x2.6-4b" if draft else "starlight-local"
    # existing() rejects quotes, systemd specifiers, dollar expansion and newlines.
    args = [f'"{paths["llama_server"]}"', "-m", f'"{paths["llm_model"]}"',
            "--alias", alias, "--host", "127.0.0.1", "--port", "8081",
            "--jinja", "-c", "8192", "-np", "1", "-b", "256", "-ub", "128"]
    if draft:
        args.extend(["-md", f'"{draft}"', "--spec-type", "draft-dspark",
                     "--spec-draft-sampling", "greedy", "--spec-draft-n-max", "4",
                     "--spec-draft-p-min", "0", "-ngl", "999", "-ngld", "999", "-fa", "on",
                     "-ctk", "q5_1", "-ctv", "q5_1", "-ctkd", "q5_1", "-ctvd", "q5_1",
                     "-t", "4", "--cont-batching", "--reasoning", "auto",
                     "--reasoning-format", "deepseek", "--reasoning-preserve"])
    lines = []
    command_count = 0
    for line in body.splitlines():
        if line.startswith("Description="):
            line = f"Description=Starlight local LLM server ({alias})"
        elif line.startswith("ExecStart="):
            line = "ExecStart=" + " ".join(args)
            command_count += 1
        elif line.startswith("ExecStartPost=") and "engines/llm/warmup.py" in line:
            line = (f'ExecStartPost=-"{paths["voice_python"]}" -B "{root}/engines/llm/warmup.py" '
                    f'--model {alias} --timeout 145')
        elif line.startswith("#"):
            # These comments describe the original machine's fixed Spark setup.
            continue
        elif line == "Wants=starlight-asr.service starlight-ggml-tts.service":
            # Starting just the model must not implicitly undo independent stops.
            continue
        lines.append(line)
    if command_count != 1:
        raise ValueError("Expected one local LLM service command")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    voice = parser.add_mutually_exclusive_group(required=True)
    voice.add_argument("--voice-python")
    voice.add_argument("--bootstrap-voice", metavar="ENV",
                       help="Create a fresh Python 3.11 voice/UI environment")
    for name in ("asr-python", "tts-python", "llm-model",
                 "gsv-models", "voice-assets"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--asr-engine", choices=("granite", "parakeet"),
                        help="ASR engine for starlight-asr (default: granite, or "
                             "parakeet when --asr-model is given)")
    parser.add_argument("--asr-model",
                        help="Parakeet .nemo model (required for --asr-engine parakeet)")
    parser.add_argument("--granite-bin",
                        help="transcribe-cli binary (default: the unit's "
                             "~/.local/share/starlight-asr path)")
    parser.add_argument("--granite-model",
                        help="Granite GGUF model (default: the unit's "
                             "~/.local/share/starlight-asr path)")
    parser.add_argument("--llama-server", default="/usr/bin/llama-server")
    parser.add_argument("--power-volume", help="Install the CPU keyword listener on this separate mounted data disk")
    parser.add_argument("--spark-draft", help="Enable the Spark X2.6 4B profile with this DSpark draft GGUF")
    parser.add_argument("--check", action="store_true", help="Check dependencies and render units without installing")
    args = parser.parse_args()

    if os.getuid() == 0:
        parser.error("Run from the target desktop user's session.")
    paths = {key: existing(parser, value, key in ("gsv_models", "voice_assets"))
             for key, value in vars(args).items()
             if key not in ("check", "bootstrap_voice", "voice_python", "power_volume", "asr_engine") and value is not None}
    volume = None
    if args.power_volume:
        from install_power_modes import validate_volume
        volume = validate_volume(Path(args.power_volume))
        try:
            require_space(volume, 64 * 1024**2)
        except RuntimeError as exc:
            parser.error(str(exc))
    asr_engine = args.asr_engine or ("parakeet" if args.asr_model else "granite")
    if asr_engine == "parakeet" and not args.asr_model:
        parser.error("--asr-model is required for --asr-engine parakeet")
    if "granite_bin" in paths and not os.access(paths["granite_bin"], os.X_OK):
        parser.error("Granite binary must be executable.")
    if asr_engine == "granite":
        # Default to the standard install_granite_asr.sh layout for this user;
        # fail preflight early instead of rendering a unit that cannot load.
        paths.setdefault("granite_bin", Path.home() / ".local/share/starlight-asr/bin/transcribe-cli")
        paths.setdefault("granite_model", Path.home() / ".local/share/starlight-asr/models/granite-speech-5.0-470m-turboctc-Q4_K_M.gguf")
        missing = [str(p) for p in (paths["granite_bin"], paths["granite_model"])
                   if not Path(p).is_file()]
        if missing:
            parser.error("Granite ASR assets missing: " + ", ".join(missing)
                         + ". Run scripts/install_granite_asr.sh or pass "
                           "--granite-bin/--granite-model.")
    runtimes = {
        "voice_python": "aiohttp, cryptography, numpy, omnivad, requests, sounddevice, textual, websockets, yaml",
        "asr_python": ("torch, nemo, fastapi, multipart, uvicorn, omegaconf"
                       if asr_engine == "parakeet"
                       else "fastapi, multipart, uvicorn, numpy, soundfile"),
        "tts_python": "torch, gsv_tts, sounddevice",
    }
    if not os.access(paths["llama_server"], os.X_OK):
        parser.error("llama-server must be executable.")
    for folder in ("chinese-hubert-base", "g2p", "sv"):
        existing(parser, paths["gsv_models"] / folder, directory=True)
    for relative in (
        "GPT_SoVITS/GPT_weights_v2/qiqi_web-e50.ckpt",
        "GPT_SoVITS/GPT_weights_v2/hu_tao_web-e50.ckpt",
        "GPT_SoVITS/SoVITS_weights_v2/qiqi_web_e25_s175.pth",
        "GPT_SoVITS/SoVITS_weights_v2/hu_tao_web_e25_s475.pth",
        "qiqi_tts/ref_audio/ref.wav", "mi_tts/ref_audio/ref.wav",
    ):
        existing(parser, paths["voice_assets"] / relative)
    root = existing(parser, ROOT, directory=True)
    if args.bootstrap_voice:
        env = Path(args.bootstrap_voice).expanduser().absolute()
        if args.check:
            parser.error("--check uses --voice-python to validate an already built environment.")
        if sys.version_info[:2] != (3, 11):
            parser.error("Run the voice bootstrap with Python 3.11.")
        if os.path.lexists(env):
            parser.error(f"Bootstrap directory already exists: {env}. Use --voice-python to reuse it.")
        try:require_space(env,2*1024**3)
        except RuntimeError as exc:parser.error(str(exc))
        subprocess.run([sys.executable, "-m", "venv", env], check=True)
        args.voice_python = env / "bin/python"
        subprocess.run([args.voice_python, "-m", "pip", "install", "-r",
                        root / "config/voice-runtime.txt"], check=True)
    paths["voice_python"] = existing(parser, args.voice_python)
    for name, modules in runtimes.items():
        proc = subprocess.run([paths[name], "-c", "from importlib.util import find_spec\n"
                               f"assert all(find_spec(x) for x in {modules.split(', ')!r})"],
                              capture_output=True)
        if proc.returncode:
            parser.error(f"{paths[name]} must provide {modules}")
    units = {}
    template_root = "@STARLIGHT_TEMPLATE_ROOT@"
    for name, folder in UNITS.items():
        body = (root / folder / f"{name}.service").read_text()
        body = re.sub(r"/home/starlight/Projects/starlight(?:-engine)?(?=$|[/\s\"'\\:;])", template_root, body)
        # Quote executable paths and systemd assignments separately.
        if name == "starlight-llm":
            body = installed_llm(body, paths, root)

        body = body.replace("ExecStart=/opt/starlight-venvs/parakeet-asr/bin/python3",
                            f'ExecStart="{paths["asr_python"]}"')
        body = body.replace(
            'ExecCondition="/opt/starlight-venvs/moonlight-v2/bin/python3"',
            f'ExecCondition="{paths["voice_python"]}"',
        )
        for runner in ("engines/core/run_engine.sh", "engines/voice/run.sh"):
            body = body.replace(f"ExecStart={template_root}/{runner}",
                                f'ExecStart="{root}/{runner}"')
        body = "\n".join(line for line in body.splitlines()
                         if not line.startswith(("Documentation=", "Environment=TMPDIR=", "Environment=GSV_MODELS_DIR=",
                                                  "Environment=ASR_ENGINE=", "Environment=ASR_GRANITE_BIN=",
                                                  "Environment=ASR_GRANITE_MODEL=")))
        body = body.replace(template_root, str(root))
        body = body.replace("WorkingDirectory=/home/starlight\n", "WorkingDirectory=%h\n")
        # Unit paths in WorkingDirectory and EnvironmentFile consume the entire value.
        body = body.replace(f"Environment=ASR_KEYPHRASES_FILE={root}", f'Environment="ASR_KEYPHRASES_FILE={root}')
        body = body.replace('config/asr_keyphrases.txt\n', 'config/asr_keyphrases.txt"\n')
        asr_overrides = {"ASR_ENGINE": asr_engine}
        if asr_engine == "parakeet":
            asr_overrides["ASR_MODEL_PATH"] = paths["asr_model"]
        else:
            asr_overrides["ASR_GRANITE_BIN"] = paths["granite_bin"]
            asr_overrides["ASR_GRANITE_MODEL"] = paths["granite_model"]
        overrides = {
            "starlight-asr": asr_overrides,
            "starlight-ggml-tts": {"STARLIGHT_VOICE_ASSETS": paths["voice_assets"]},
            "starlight-engine": {"STARLIGHT_PYTHON": paths["voice_python"]},
            "starlight-voice-loop": {"STARLIGHT_PYTHON": paths["voice_python"]},
        }
        environment = "".join(f'Environment="{key}={value}"\n'
                              for key, value in overrides.get(name, {}).items())
        units[f"{name}.service"] = body.replace("[Service]\n", "[Service]\n" + environment) + "\n"

    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    target = config / "systemd/user"
    with tempfile.TemporaryDirectory() as directory:
        staging = Path(directory)
        for name, body in units.items():
            (staging / name).write_text(body)
        subprocess.run(["systemd-analyze", "verify", "--user", "--man=no",
                        *(str(staging / name) for name in units)], check=True)
        if args.check:
            print("Runtime imports, model paths and systemd unit definitions checked.")
            return
        for name, body in units.items():
            unit = target / name
            if os.path.lexists(unit) and (not unit.is_file() or unit.read_text() != body):
                parser.error(f"Existing unit differs: {unit}. Review it before installing over this setup.")
        if volume:
            subprocess.run([paths["voice_python"], root / "scripts/install_power_modes.py",
                            "--volume", volume], check=True)
        subprocess.run(["bash", root / "scripts/install-launcher.sh"],
                       env={**os.environ, "STARLIGHT_PYTHON": str(paths["voice_python"])}, check=True)
        target.mkdir(parents=True, exist_ok=True)
        for name in units:
            unit = target / name
            if not unit.exists():
                with unit.open("x") as stream:
                    stream.write(units[name])
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "start", *UNITS], check=True)
        print("Local engine started. Open starlight ui and check F6 for model readiness.")


if __name__ == "__main__":
    main()
