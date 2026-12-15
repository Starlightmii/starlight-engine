#!/usr/bin/env python3
"""Private, opt-in custom voice preparation for Starlight's existing GSV-TTS-Lite.

This tool never edits existing personas, loads a pickle checkpoint, starts a
training job, sends audio over the network, or changes the active TTS process.
"""
from __future__ import annotations

import argparse
import array
import csv
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path

ID = re.compile(r"custom_[a-z][a-z0-9_]{0,31}\Z")
LANGS = {"en", "zh", "ja", "ko", "yue"}
PROMPT_LANGS = {"en", "zh", "ja"}
AUDIO_FORMATS = {
    ".wav": "wav", ".flac": "flac", ".mp3": "mp3", ".m4a": "mov", ".ogg": "ogg", ".opus": "ogg",
}
MAX_AUDIO = 40 * 1024**2
MAX_MODEL = 1200 * 1024**2
DEFAULT_ROOT = Path.home() / ".local/share/starlight/voice-studio"
REF_FILE = "ref_audio/ref.wav"
BASE_VOICES = {"moonlight", "zero_two"}
MODEL_FILES = ("gpt/config.json", "gpt/model.safetensors",
               "sovits/hps.json", "sovits/model.safetensors", REF_FILE)


class StudioError(ValueError):
    pass


def need(ok: bool, message: str) -> None:
    if not ok:
        raise StudioError(message)


def voice_id(value: str) -> str:
    need(bool(ID.fullmatch(value)), "Use a voice ID such as custom_aurora (lowercase ASCII).")
    return value


def private_directory(root: Path, create: bool = False) -> Path:
    root = root.expanduser().absolute()
    if create:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        st = root.lstat()
    except FileNotFoundError:
        raise StudioError(f"Private voice store not found: {root}") from None
    need(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and
         not st.st_mode & 0o077 and root.resolve() == root,
         f"Voice store must be a real directory owned by you, mode 0700: {root}")
    return root


def checked_file(p: Path, limit: int) -> int:
    st = p.lstat()
    need(stat.S_ISREG(st.st_mode), f"Not a regular file: {p.name}")
    need(0 < st.st_size <= limit, f"File is empty or too large: {p.name}")
    return st.st_size


def checked_brief(text: str, label: str, maxlen: int) -> str:
    text = text.strip()
    need(0 < len(text) <= maxlen and not any(c in "\n\r\t|" or not c.isprintable() for c in text),
         f"{label} must be a nonempty single line ({maxlen} chars max, no pipes).")
    return text


def json_read(p: Path) -> dict:
    checked_file(p, 1024 * 1024)
    data = json.loads(p.read_text(encoding="utf-8"))
    need(isinstance(data, dict), f"{p.name} must contain a JSON object.")
    return data


def json_write(p: Path, data: dict) -> None:
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    p.chmod(0o600)


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def source_audio(path: Path) -> str:
    checked_file(path, MAX_AUDIO)
    fmt = AUDIO_FORMATS.get(path.suffix.lower())
    need(fmt is not None, f"Unsupported audio type: {path.name}")
    return fmt


def trailing_safe(path: Path) -> None:
    need(not any(c in str(path) for c in "\n\r|"), "Paths cannot contain newlines or |.")


def make_pcm(source: Path, target: Path, minimum: float, maximum: float) -> dict:
    """Decode just beyond the allowed duration so overlong input isn't silently cut."""
    fmt = source_audio(source)
    ffmpeg = shutil.which("ffmpeg")
    need(ffmpeg is not None, "Install ffmpeg in your Linux environment first.")
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
           "-protocol_whitelist", "file,pipe", "-f", fmt, "-i", str(source.absolute()),
           "-map", "0:a:0", "-vn", "-sn", "-dn", "-t", str(maximum + 0.25),
           "-ac", "1", "-ar", "32000", "-c:a", "pcm_s16le", "-f", "wav", str(target.absolute())]
    done = subprocess.run(cmd, capture_output=True, timeout=45, check=False)
    need(done.returncode == 0, f"Cannot decode {source.name}: {done.stderr.decode(errors='replace')[:240]}")
    with wave.open(str(target), "rb") as clip:
        total = clip.getnframes()
        sr = clip.getframerate()
        values = array.array("h", clip.readframes(total))
    if sys.byteorder != "little":
        values.byteswap()
    seconds = total / sr
    need(minimum <= seconds <= maximum,
         f"{source.name}: {seconds:.2f}s; expected {minimum:g}–{maximum:g}s.")
    need(bool(values), f"{source.name}: empty audio.")
    rms = math.sqrt(sum(v*v for v in values) / len(values)) / 32768
    level = 20 * math.log10(max(rms, 1e-9))
    need(level >= -49, f"{source.name}: too quiet ({level:.1f} dBFS RMS).")
    clipping = sum(abs(v) >= 32750 for v in values) / len(values)
    target.chmod(0o600)
    return {"seconds": round(seconds, 3), "rms_dbfs": round(level, 1),
            "clipping_percent": round(clipping*100, 3)}


def prepare_dataset(root: Path, name: str, audio_root: Path, annotations: Path, consent: bool) -> dict:
    name = voice_id(name)
    need(consent, "Confirm you own the voice or have explicit permission (--speaker-consent).")
    checked_file(annotations, 2 * 1024 * 1024)
    audio_root = audio_root.resolve(strict=True)
    need(audio_root.is_dir(), "--audio-dir must be a directory.")
    store = private_directory(root, create=True)
    datasets = private_directory(store / "datasets", create=True)
    dest = datasets / name
    need(not dest.exists() and not dest.is_symlink(), f"Dataset already exists: {name}")
    trailing_safe(dest)
    rows = []
    seen = set()
    with annotations.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        need(reader.fieldnames == ["file", "text", "language"],
             "CSV header must be exactly file,text,language.")
        for idx, row in enumerate(reader, 2):
            need(None not in row and all(isinstance(v, str) for v in row.values()),
                 f"CSV row {idx}: expected exactly file,text,language.")
            need(len(rows) < 1000, "A dataset may contain at most 1,000 clips.")
            rel = Path(row["file"])
            need(not rel.is_absolute() and rel.parts and ".." not in rel.parts,
                 f"Row {idx}: audio path must stay inside --audio-dir.")
            src = (audio_root / rel).resolve(strict=True)
            need(src.is_relative_to(audio_root), f"Row {idx}: audio path escapes --audio-dir.")
            need(src not in seen, f"Row {idx}: duplicate audio file.")
            seen.add(src)
            source_audio(src)
            lang = row["language"].strip().lower()
            need(lang in LANGS, f"Row {idx}: use en, zh, ja, ko, or yue.")
            rows.append((src, checked_brief(row["text"], f"Row {idx} transcript", 500), lang))
    need(bool(rows), "No usable rows in the dataset.")
    need(shutil.disk_usage(datasets).free >= len(rows)*16*32000*2 + 32*1024**2,
         "Not enough space to normalize all audio clips safely.")

    with tempfile.TemporaryDirectory(prefix=".prepare-", dir=datasets) as temporary:
        staged = Path(temporary) / name
        staged.mkdir(mode=0o700)
        (staged/"audio").mkdir(mode=0o700)
        stats = []
        lines = []
        hashes = set()
        for idx, (src, text, lang) in enumerate(rows, 1):
            rel = Path("audio") / f"{idx:05d}.wav"
            out = staged / rel
            qc = make_pcm(src, out, 1.0, 15.0)
            sha = digest(out)
            need(sha not in hashes, f"{src.name}: duplicate normalized audio content.")
            hashes.add(sha)
            stats.append({"file": str(rel), "language": lang, "sha256": sha, **qc})
            lines.append(f"{dest/rel}|{name}|{lang.upper()}|{text}")
        total = sum(r["seconds"] for r in stats)
        warnings = []
        if total < 60:
            warnings.append("Under 60 seconds: capture more clean, consented clips before fine-tuning.")
        if any(r["clipping_percent"] >= 0.1 for r in stats):
            warnings.append("Some clips appear clipped. Inspect the quality report before training.")
        summary = {"schema": 1, "voice_id": name, "speaker_consent": True,
                   "clips": len(stats), "seconds": round(total, 3), "warnings": warnings, "quality": stats}
        ann = staged / "train.list"
        ann.write_text("\n".join(lines) + "\n", encoding="utf-8")
        ann.chmod(0o600)
        json_write(staged/"quality.json", summary)
        need(not dest.exists() and not dest.is_symlink(), f"Dataset already exists: {name}")
        staged.rename(dest)
    return {"dataset": str(dest), "annotations": str(dest/"train.list"), "clips": len(rows),
            "seconds": round(total, 3), "warnings": warnings}


def check_tensor_file(path: Path) -> None:
    size = checked_file(path, MAX_MODEL)
    with path.open("rb") as f:
        n = int.from_bytes(f.read(8), "little")
        need(2 <= n <= 1024*1024 and n + 8 < size, f"Invalid safetensors header: {path.name}")
        header = json.loads(f.read(n).decode("utf-8"))
    need(isinstance(header, dict) and any(k != "__metadata__" for k in header),
         "Safetensors bundle has no tensors.")
    offsets = []
    for name, entry in header.items():
        if name == "__metadata__":
            need(isinstance(entry, dict), "Malformed safetensors metadata.")
            continue
        o = entry.get("data_offsets") if isinstance(entry, dict) else None
        need(isinstance(o, list) and len(o) == 2 and
             all(type(x) is int for x in o) and 0 <= o[0] <= o[1] <= size-n-8,
             "Safetensors data offsets are invalid.")
        offsets.append(tuple(o))
    cursor = 0
    for first,last in sorted(offsets):
        need(first == cursor, "Safetensors tensor offsets overlap or contain gaps.")
        cursor = last
    need(cursor == size-n-8, "Safetensors payload is incomplete.")


def check_models(gpt: Path, sovits: Path) -> None:
    ck = json_read(gpt/"config.json")
    hp = json_read(sovits/"hps.json")
    layer = ck.get("model", {})
    need(isinstance(layer, dict) and type(layer.get("n_layer")) is int and 1 <= layer["n_layer"] <= 64,
         "GPT config is not a supported GSV-Lite export.")
    for key in ("data", "train", "model"):
        need(isinstance(hp.get(key), dict), f"SoVITS export is missing {key} config.")
    need(hp["model"].get("version") in {"v2", "v2Pro", "v2ProPlus"},
         "Starlight's current GSV-Lite supports v2, v2Pro and v2ProPlus SoVITS bundles.")
    check_tensor_file(gpt/"model.safetensors")
    check_tensor_file(sovits/"model.safetensors")


@dataclass(frozen=True)
class VoiceProfile:
    name: str
    display: str
    folder: Path
    ref_text: str
    ref_language: str
    sha256: dict[str, str]
    mode: str = "trained"
    base_voice: str | None = None

    def verify(self) -> None:
        for rel in self.sha256:
            p = self.folder / rel
            checked_file(p, MAX_MODEL if rel.endswith(".safetensors") else 1024*1024)
            need(p.parent.resolve() == p.parent, f"Profile asset directory redirected: {rel}")
            need(digest(p) == self.sha256[rel], f"Integrity check failed: {self.name}/{rel}")


def load_profile(folder: Path) -> VoiceProfile:
    folder = private_directory(folder)
    info = json_read(folder/"profile.json")
    name = voice_id(folder.name)
    need(info.get("schema") == 1 and info.get("voice_id") == name and
         info.get("speaker_consent") is True, "Invalid or unconsented profile manifest.")
    lang = str(info.get("ref_language"))
    need(lang in PROMPT_LANGS, "This GSV-Lite runtime supports en, zh, or ja prompt audio.")
    mode, base = info.get("mode", "trained"), info.get("base_voice")
    need((mode == "trained" and base is None) or
         (mode == "reference" and base in BASE_VOICES),
         "Invalid custom voice mode or base voice.")
    shas = info.get("sha256")
    expected = {REF_FILE} if mode == "reference" else set(MODEL_FILES)
    need(isinstance(shas, dict) and set(shas) == expected and
         all(isinstance(x,str) and re.fullmatch(r"[0-9a-f]{64}", x) for x in shas.values()),
         "Incomplete profile integrity manifest.")
    return VoiceProfile(name, checked_brief(str(info.get("display") or ""), "Voice name", 50),
                        folder, checked_brief(str(info.get("ref_text") or ""), "Transcript", 500),
                        lang, shas, mode, base)


def discover(root: Path) -> tuple[dict[str,VoiceProfile], list[str]]:
    profiles, problems = {}, []
    profiles_dir = private_directory(private_directory(root)/"profiles")
    for folder in sorted(profiles_dir.iterdir()):
        if not ID.fullmatch(folder.name):
            continue
        try:
            profile = load_profile(folder)
            profiles[profile.name] = profile
        except (ValueError, TypeError, OSError) as exc:
            problems.append(f"{folder.name}: {exc}")
    return profiles, problems


def profile_destination(root: Path, name: str) -> tuple[Path,Path]:
    store = private_directory(private_directory(root,create=True)/"profiles",create=True)
    dest = store / name
    need(not dest.exists() and not dest.is_symlink(), f"Voice already exists: {name}")
    return store,dest


def add_reference(root: Path, name: str, display: str, wav: Path,
                  ref_text: str, lang: str, base: str, consent: bool) -> dict:
    name = voice_id(name)
    need(consent, "Confirm you own the voice or have explicit permission (--speaker-consent).")
    need(base in BASE_VOICES, "Choose Moonlight or Zero Two as the existing base model.")
    display = checked_brief(display,"Voice name",50)
    ref_text = checked_brief(ref_text,"Reference transcript",500)
    need(lang in PROMPT_LANGS, "This GSV-Lite runtime supports en, zh, or ja prompt audio.")
    source_audio(wav)
    store, dest = profile_destination(root,name)
    need(shutil.disk_usage(store).free >= 32*1024**2,
         "Not enough space to import the reference safely.")
    with tempfile.TemporaryDirectory(prefix=".reference-",dir=store) as tmp:
        staged = Path(tmp)/name
        staged.mkdir(mode=0o700)
        out = staged/REF_FILE
        out.parent.mkdir(mode=0o700)
        qc = make_pcm(wav,out,3.0,10.0)
        need(qc["clipping_percent"] < 2, "Reference is heavily clipped. Record a clean reference.")
        json_write(staged/"profile.json",{"schema":1,"voice_id":name,"display":display,
            "ref_text":ref_text,"ref_language":lang,"speaker_consent":True,
            "mode":"reference","base_voice":base,"sha256":{REF_FILE:digest(out)},
            "reference_quality":qc})
        load_profile(staged).verify()
        need(not dest.exists() and not dest.is_symlink(), f"Voice already exists: {name}")
        staged.rename(dest)
    return {"voice_id":name,"profile":str(dest),"mode":"reference","base_voice":base,
            "reference_quality":qc,"active":False,
            "note":"Reuses existing weights; reference conditioning is not fine-tuning."}


def register(root: Path, name: str, display: str, wav: Path, ref_text: str, lang: str,
             gpt: Path, sovits: Path, consent: bool) -> dict:
    name = voice_id(name)
    need(consent, "Confirm you own the voice or have explicit permission (--speaker-consent).")
    display = checked_brief(display,"Voice name",50)
    ref_text = checked_brief(ref_text,"Reference transcript",500)
    need(lang in PROMPT_LANGS, "This GSV-Lite runtime supports en, zh, or ja prompt audio.")
    check_models(gpt, sovits)
    source_audio(wav)
    store, dest = profile_destination(root,name)
    files = {"gpt/config.json":gpt/"config.json", "gpt/model.safetensors":gpt/"model.safetensors",
             "sovits/hps.json":sovits/"hps.json", "sovits/model.safetensors":sovits/"model.safetensors"}
    need(shutil.disk_usage(store).free >= sum(p.stat().st_size for p in files.values()) + 32*1024**2,
         "Not enough space to import both voice model bundles safely.")
    with tempfile.TemporaryDirectory(prefix=".register-",dir=store) as tmp:
        staged = Path(tmp)/name
        staged.mkdir(mode=0o700)
        for label, p in files.items():
            out = staged/label
            out.parent.mkdir(mode=0o700,exist_ok=True)
            shutil.copyfile(p,out)
            out.chmod(0o600)
        check_models(staged/"gpt",staged/"sovits")
        (staged/"ref_audio").mkdir(mode=0o700)
        qc = make_pcm(wav,staged/"ref_audio/ref.wav",3.0,10.0)
        need(qc["clipping_percent"] < 2, "Reference is heavily clipped. Record a clean reference.")
        assets = {label:digest(staged/label) for label in MODEL_FILES}
        json_write(staged/"profile.json", {"schema":1,"voice_id":name,"display":display,
            "ref_text":ref_text,"ref_language":lang,"speaker_consent":True,"sha256":assets,
            "reference_quality":qc})
        load_profile(staged).verify()
        need(not dest.exists() and not dest.is_symlink(), f"Voice already exists: {name}")
        staged.rename(dest)
    return {"voice_id":name,"profile":str(dest),"reference_quality":qc,
            "active":False,"note":"Imported but not loaded. See docs/CUSTOM-VOICE-STUDIO.md."}


def train_plan(root: Path, name: str, checkout: Path | None, python: Path | None) -> dict:
    datasets = private_directory(private_directory(root)/"datasets")
    dataset = private_directory(datasets/voice_id(name))
    summary = json_read(dataset/"quality.json")
    need(summary.get("schema") == 1 and summary.get("voice_id") == name and
         summary.get("speaker_consent") is True, "Invalid or unconsented dataset.")
    checked_file(dataset/"train.list",2*1024**2)
    filesystem = checkout if checkout is not None and checkout.is_dir() else dataset
    free_gib = round(shutil.disk_usage(filesystem).free/1024**3,1)
    steps = ["Verify recordings, labels and output placement locally.",
             "In a separate upstream GPT-SoVITS environment, select v2ProPlus.",
             "Run dataset formatting with the .list file and audio directory.",
             "Fine-tune SoVITS and GPT in that separate trainer.",
             "Export trusted local checkpoints to GSV-Lite safetensors bundles, then register."]
    assets = (checkout/"GPT_SoVITS/pretrained_models") if checkout else None
    checks = {"available_disk_gib":free_gib, "enough_disk_for_initial_setup":free_gib>=12,
              "training_assets_present":bool(assets and
                  (assets/"chinese-hubert-base").is_dir() and
                  (assets/"chinese-roberta-wwm-ext-large").is_dir() and
                  any(assets.rglob("s2Gv2ProPlus.pth")) and
                  any(assets.rglob("s2Dv2ProPlus.pth")) and
                  any(assets.rglob("*.ckpt"))),
              "dataset_seconds":summary["seconds"], "recommended_dataset_length":summary["seconds"]>=60,
              "trainer_present": bool(checkout and (checkout/"webui.py").is_file()),
              "interpreter_present": bool(python and python.is_file() and os.access(python,os.X_OK))}
    return {"training_started":False,"checks":checks,"annotation":str(dataset/"train.list"),
            "audio_dir":str(dataset/"audio"),"steps":steps,"warnings":summary.get("warnings",[]),
            "docs":"https://github.com/RVC-Boss/GPT-SoVITS#finetune-and-inference"}


# The upstream WebUI binds to all interfaces by default. Override only the
# top-level Gradio launch in its own process; never modify the trusted checkout.
_TRAINER_RUNNER = r'''import runpy, sys
import gradio
port, dataset = int(sys.argv[1]), sys.argv[2]
original = gradio.Blocks.launch
def local_launch(instance, *args, **kwargs):
    kwargs.update(server_name="127.0.0.1", server_port=port, share=False,
                  inbrowser=False)
    kwargs["allowed_paths"] = [dataset]
    return original(instance, *args, **kwargs)
gradio.Blocks.launch = local_launch
sys.argv = ["webui.py", "en_US"]
runpy.run_path("webui.py", run_name="__main__")
'''


def run_trainer(root: Path, name: str, checkout: Path, python: Path, port: int,
                consent_to_launch: bool) -> int:
    need(consent_to_launch, "Pass --launch after reviewing train-plan and the trainer checkout.")
    need(1024 <= port <= 65535, "Choose a port between 1024 and 65535.")
    checkout = checkout.resolve(strict=True)
    python = python.absolute()
    repo = Path(__file__).resolve().parents[2]
    need(not checkout.is_relative_to(repo) and not repo.is_relative_to(checkout),
         "Use a dedicated upstream trainer checkout separate from Starlight.")
    plan = train_plan(root,name,checkout,python)
    checks = plan["checks"]
    need(checks["trainer_present"] and checks["interpreter_present"],
         "Install upstream GPT-SoVITS and its dedicated Python environment first.")
    need(checks["training_assets_present"], "The upstream v2ProPlus training assets are incomplete.")
    need(checks["recommended_dataset_length"], "Add at least 60 seconds of consented speech first.")
    need(checks["enough_disk_for_initial_setup"], "Free at least 12 GiB for local training first.")
    env = {k: v for k,v in os.environ.items() if k in {"HOME","PATH","LANG","LC_ALL","TZ",
            "TMPDIR","CUDA_VISIBLE_DEVICES","LD_LIBRARY_PATH","CUDA_HOME"}}
    probe = ('import importlib.util,json,sys; '
             'print(json.dumps({"prefix":sys.prefix,"base":sys.base_prefix,'
             '"missing":[n for n in ("gradio","torch","psutil","yaml") if importlib.util.find_spec(n) is None]}))')
    result = subprocess.run([str(python),"-I","-c",probe],cwd=checkout,env=env,
                            capture_output=True,text=True,timeout=20,check=False)
    need(result.returncode==0, "The trainer interpreter failed its environment check.")
    found = json.loads(result.stdout.strip())
    need(found["prefix"]!=found["base"] and Path(found["prefix"]).resolve().is_relative_to(checkout),
         "Create a dedicated trainer venv inside the upstream checkout.")
    need(not found["missing"], "Missing trainer dependencies: " + ", ".join(found["missing"]))
    print(json.dumps({"trainer":f"http://127.0.0.1:{port}",
          "annotation":plan["annotation"],"audio_dir":plan["audio_dir"],
          "note":"This starts the local training UI, not a GPU training job. Select v2ProPlus."}),
          flush=True)
    status = subprocess.run([str(python),"-I","-c",_TRAINER_RUNNER,str(port),
                             str(Path(plan["audio_dir"]).parent)],
                            cwd=checkout,env=env,check=False)
    return status.returncode


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="Private voice-store path")
    sub = parser.add_subparsers(dest="op",required=True)
    prep = sub.add_parser("prepare",help="Prepare annotated audio for the upstream trainer (offline)")
    prep.add_argument("voice_id")
    prep.add_argument("--audio-dir",type=Path,required=True)
    prep.add_argument("--annotations",type=Path,required=True)
    prep.add_argument("--speaker-consent",action="store_true")
    plan = sub.add_parser("train-plan",help="Report local training readiness without starting training")
    plan.add_argument("voice_id")
    plan.add_argument("--checkout",type=Path)
    plan.add_argument("--trainer-python",type=Path)
    trainer = sub.add_parser("train",help="Launch the separately installed local training UI")
    trainer.add_argument("voice_id")
    trainer.add_argument("--checkout",type=Path,required=True)
    trainer.add_argument("--trainer-python",type=Path,required=True)
    trainer.add_argument("--port",type=int,default=9871)
    trainer.add_argument("--launch",action="store_true")
    ref = sub.add_parser("add-reference",help="Add a reference-only voice that reuses existing weights")
    ref.add_argument("voice_id")
    ref.add_argument("--display",required=True)
    ref.add_argument("--reference",type=Path,required=True)
    ref.add_argument("--ref-text",required=True)
    ref.add_argument("--ref-language",choices=sorted(PROMPT_LANGS),default="en")
    ref.add_argument("--base-voice",choices=sorted(BASE_VOICES),default="moonlight")
    ref.add_argument("--speaker-consent",action="store_true")
    imp = sub.add_parser("register",help="Import a finished custom voice without activating it")
    imp.add_argument("voice_id")
    imp.add_argument("--display",required=True)
    imp.add_argument("--reference",type=Path,required=True)
    imp.add_argument("--ref-text",required=True)
    imp.add_argument("--ref-language",choices=sorted(PROMPT_LANGS),default="en")
    imp.add_argument("--gpt",type=Path,required=True,help="GSV-Lite GPT safetensors export directory")
    imp.add_argument("--sovits",type=Path,required=True,help="GSV-Lite SoVITS safetensors export directory")
    imp.add_argument("--speaker-consent",action="store_true")
    sub.add_parser("list",help="List registered profiles")
    verify = sub.add_parser("verify",help="Verify all assets in a registered profile")
    verify.add_argument("voice_id")
    args = parser.parse_args(argv)
    try:
        if args.op == "prepare":
            result = prepare_dataset(args.root,args.voice_id,args.audio_dir,args.annotations,args.speaker_consent)
        elif args.op == "train-plan":
            result = train_plan(args.root,args.voice_id,args.checkout,args.trainer_python)
        elif args.op == "train":
            return run_trainer(args.root,args.voice_id,args.checkout,args.trainer_python,
                               args.port,args.launch)
        elif args.op == "add-reference":
            result = add_reference(args.root,args.voice_id,args.display,args.reference,args.ref_text,
                                   args.ref_language,args.base_voice,args.speaker_consent)
        elif args.op == "register":
            result = register(args.root,args.voice_id,args.display,args.reference,args.ref_text,
                              args.ref_language,args.gpt,args.sovits,args.speaker_consent)
        elif args.op == "list":
            try:
                profiles, warnings = discover(args.root)
            except StudioError:
                if not args.root.exists() or not (args.root/"profiles").exists():
                    profiles,warnings={},[]
                else:
                    raise
            result = {"voices":[{"id":p.name,"display":p.display,"language":p.ref_language}
                                | {"mode":p.mode,"base_voice":p.base_voice}
                                for p in profiles.values()],"warnings":warnings}
        else:
            folder = private_directory(private_directory(args.root)/"profiles")/voice_id(args.voice_id)
            p = load_profile(folder)
            p.verify()
            result = {"voice_id":p.name,"integrity":"verified"}
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired, wave.Error) as exc:
        print(json.dumps({"error": str(exc)},ensure_ascii=False),file=sys.stderr)
        return 2
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
