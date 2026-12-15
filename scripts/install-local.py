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
    "gsv-lite-tts": "runtime",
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    voice = parser.add_mutually_exclusive_group(required=True)
    voice.add_argument("--voice-python")
    voice.add_argument("--bootstrap-voice", metavar="ENV",
                       help="Create a fresh Python 3.11 voice/UI environment")
    for name in ("asr-python", "tts-python", "asr-model", "llm-model",
                 "gsv-models", "voice-assets"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--llama-server", default="/usr/bin/llama-server")
    parser.add_argument("--check", action="store_true", help="Check dependencies and render units without installing")
    args = parser.parse_args()

    if os.getuid() == 0:
        parser.error("Run from the target desktop user's session.")
    paths = {key: existing(parser, value, key in ("gsv_models", "voice_assets"))
             for key, value in vars(args).items()
             if key not in ("check", "bootstrap_voice", "voice_python")}
    runtimes = {
        "voice_python": "aiohttp, cryptography, numpy, omnivad, requests, sounddevice, textual, websockets, yaml",
        "asr_python": "torch, nemo, fastapi, multipart, uvicorn, omegaconf",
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
    for name, folder in UNITS.items():
        body = (root / folder / f"{name}.service").read_text()
        template_root = "@STARLIGHT_TEMPLATE_ROOT@"
        body = re.sub(r"/home/starlight/Projects/starlight(?:-engine)?(?=$|[/\s\"'\\:;])", lambda _m: template_root, body)
        # Quote executable paths and systemd assignments separately.
        body = body.replace('"@STARLIGHT_TEMPLATE_ROOT@/models/MiniCPM5-2B-Q4_K_M.gguf"',
                            f'"{paths["llm_model"]}"')
        body = body.replace("ExecStart=/usr/bin/llama-server", f'ExecStart="{paths["llama_server"]}"')
        if name == "starlight-llm":
            body = body.replace("Description=MiniCPM5-2B LLM Server", "Description=Starlight local LLM server")
            body = body.replace("--alias moonlight-minicpm5-2b", "--alias starlight-local")

        body = body.replace("ExecStart=/opt/starlight-venvs/parakeet-asr/bin/python3",
                            f'ExecStart="{paths["asr_python"]}"')
        body = body.replace(
            "ExecStart=/opt/starlight-venvs/gsv-tts-lite-env/bin/python -u @STARLIGHT_TEMPLATE_ROOT@/engines/tts/lite_server.py",
            f'ExecStart="{paths["tts_python"]}" -u "{root}/engines/tts/lite_server.py"',
        )
        for runner in ("engines/core/run_engine.sh", "engines/voice/run.sh"):
            body = body.replace(f"ExecStart={template_root}/{runner}",
                                f'ExecStart="{root}/{runner}"')
        body = "\n".join(line for line in body.splitlines()
                         if not line.startswith(("Documentation=", "Environment=TMPDIR=", "Environment=GSV_MODELS_DIR=")))
        body = body.replace(template_root, str(root))
        body = body.replace("WorkingDirectory=/home/starlight\n", "WorkingDirectory=%h\n")
        # Unit paths in WorkingDirectory and EnvironmentFile consume the entire value.
        body = body.replace(f"Environment=ASR_KEYPHRASES_FILE={root}", f'Environment="ASR_KEYPHRASES_FILE={root}')
        body = body.replace('config/asr_keyphrases.txt\n', 'config/asr_keyphrases.txt"\n')
        overrides = {
            "starlight-asr": {"ASR_MODEL_PATH": paths["asr_model"]},
            "gsv-lite-tts": {"GSV_MODELS_DIR": paths["gsv_models"], "STARLIGHT_VOICE_ASSETS": paths["voice_assets"]},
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
