import json
import math
import os
import shutil
import struct
import subprocess
import sys
import wave
from pathlib import Path

import pytest

from engines.tts import voice_studio as studio


FFMPEG = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
REPO = Path(__file__).resolve().parents[3]


def waveform(file, seconds=4, hz=377, level=0.25):
    sr = 8000
    with wave.open(str(file), "wb") as w:
        w.setparams((1, 2, sr, 0, "NONE", "not compressed"))
        w.writeframes(b"".join(struct.pack("<h", int(level*32767*math.sin(2*math.pi*hz*i/sr)))
                               for i in range(int(seconds*sr))))


def pretend_tensor(path, offsets=(0,4)):
    header = json.dumps({"test": {"dtype":"F32","shape":[1],"data_offsets":offsets}}).encode()
    header += b" " * (-len(header) % 8)
    path.write_bytes(len(header).to_bytes(8,"little")+header+struct.pack("<f",0.0))


def bundles(parent):
    gpt = parent/"gpt"
    sov = parent/"sovits"
    gpt.mkdir()
    sov.mkdir()
    (gpt/"config.json").write_text('{"model":{"n_layer":2}}')
    (sov/"hps.json").write_text('{"data":{},"train":{},"model":{"version":"v2ProPlus"}}')
    pretend_tensor(gpt/"model.safetensors")
    pretend_tensor(sov/"model.safetensors")
    return gpt,sov


def call_register(root, wav, exports, name="custom_test", consent=True):
    return studio.register(root,name,"Test Voice",wav,"A test reference.","en",
                           *exports,consent)


@FFMPEG
def test_preparation_and_training_preflight(tmp_path):
    wavs=tmp_path/"clips"
    wavs.mkdir()
    waveform(wavs/"track.wav",4.5)
    waveform(wavs/"track2.wav",3,hz=425)
    labels=tmp_path/"clips.csv"
    labels.write_text('file,text,language\ntrack.wav,"Hello, there.",en\ntrack2.wav,A second voice clip.,en\n')
    root=tmp_path/"private"
    result=studio.prepare_dataset(root,"custom_aurora",wavs,labels,True)
    d=Path(result["dataset"])
    assert result["clips"]==2 and result["seconds"]==7.5
    assert d.stat().st_mode & 0o777 == 0o700
    with wave.open(str(d/"audio/00001.wav"),"rb") as w:
        assert (w.getnchannels(),w.getframerate(),w.getsampwidth())==(1,32000,2)
    assert Path(result["annotations"]).read_text().splitlines()[0]==f'{d}/audio/00001.wav|custom_aurora|EN|Hello, there.'
    plan=studio.train_plan(root,"custom_aurora",None,None)
    assert not plan["training_started"]
    assert not plan["checks"]["recommended_dataset_length"]
    assert plan["audio_dir"]==str(d/"audio")
    with pytest.raises(studio.StudioError,match="already exists"):
        studio.prepare_dataset(root,"custom_aurora",wavs,labels,True)


def test_missing_consent_never_opens_files(tmp_path):
    with pytest.raises(studio.StudioError,match="explicit permission"):
        studio.prepare_dataset(tmp_path/"never","custom_test",Path("/absent"),Path("/absent"),False)
    assert not (tmp_path/"never").exists()
    with pytest.raises(studio.StudioError,match="explicit permission"):
        call_register(tmp_path/"never",Path("/absent"),(Path("/absent"),Path("/absent")),consent=False)


def test_builtin_names_and_untrusted_pickles_rejected(tmp_path):
    with pytest.raises(studio.StudioError,match="Use a voice ID"):
        studio.voice_id("moonlight")
    exports=bundles(tmp_path)
    (exports[0]/"model.safetensors").unlink()
    (exports[0]/"pretend.ckpt").write_bytes(b"not readable")
    with pytest.raises(FileNotFoundError,match="model.safetensors"):
        call_register(tmp_path/"private",Path("/absent"),exports)


def test_manifest_path_traversal_rejected(tmp_path):
    root=tmp_path/"clips"
    root.mkdir()
    waveform(tmp_path/"other.wav")
    (root/"sneaky.wav").symlink_to(tmp_path/"other.wav")
    labels=tmp_path/"clips.csv"
    labels.write_text("file,text,language\nsneaky.wav,Do not read this,en\n")
    with pytest.raises(studio.StudioError,match="escapes"):
        studio.prepare_dataset(tmp_path/"private","custom_test",root,labels,True)


def test_overlapping_safetensors_rejected(tmp_path):
    f=tmp_path/"model.safetensors"
    pretend_tensor(f,offsets=(1,4))
    with pytest.raises(studio.StudioError,match="overlap or contain gaps"):
        studio.check_tensor_file(f)


@FFMPEG
def test_heavily_clipped_reference_never_committed(tmp_path):
    root=tmp_path/"private"
    ref=tmp_path/"ref.wav"
    waveform(ref,4,level=1)
    with pytest.raises(studio.StudioError,match="heavily clipped"):
        call_register(root,ref,bundles(tmp_path))
    assert not (root/"profiles/custom_test").exists()


@FFMPEG
def test_register_and_detect_changes(tmp_path):
    root=tmp_path/"private"
    wav=tmp_path/"ref.wav"
    waveform(wav)
    exports=bundles(tmp_path)
    result=call_register(root,wav,exports)
    assert result["active"] is False
    profiles,issues=studio.discover(root)
    assert not issues
    p=profiles["custom_test"]
    assert p.ref_text=="A test reference."
    p.verify()
    with pytest.raises(studio.StudioError,match="already exists"):
        call_register(root,wav,exports)
    (p.folder/"gpt/config.json").write_text('{"model":{"n_layer":3}}')
    with pytest.raises(studio.StudioError,match="Integrity check failed"):
        p.verify()


@FFMPEG
def test_lite_server_opt_in_with_real_http_and_fake_inference(tmp_path):
    root=tmp_path/"private"
    wav=tmp_path/"ref.wav"
    waveform(wav)
    call_register(root,wav,bundles(tmp_path))
    child = """
import io,json,threading,urllib.request,urllib.error,wave
from http.server import ThreadingHTTPServer
from engines.tts import lite_server as s
assert s.resolve_voice("qiQi")=="moonlight"
assert s.resolve_voice("mi")=="zero_two"
assert s.DEFAULT_VOICE=="moonlight"
slug="custom_test"
assert s.resolve_voice(slug)==slug
assert s._cfg_for(slug)["ref_text"]=="A test reference."
assert all(part.endswith(("/gpt","/sovits")) for part in s._ckpt_for(slug))
class Fake:
    def infer(self, text, **kw):
        assert kw["prompt_language"]=="en"
        assert kw["prompt_audio_text"]=="A test reference."
        assert kw["spk_audio_path"].endswith("/custom_test/ref_audio/ref.wav")
        import numpy as np
        return np.full(320,.1,dtype=np.float32),32000
s._STATE["model"]=Fake()
s.ensure_loaded=lambda voice: {"ok":True} if voice==slug else (_ for _ in ()).throw(AssertionError(voice))
with ThreadingHTTPServer(("127.0.0.1",0),s.Handler) as server:
    t=threading.Thread(target=server.serve_forever,daemon=True)
    t.start()
    base=f"http://127.0.0.1:{server.server_port}"
    try:
        assert "custom_test" in json.load(urllib.request.urlopen(base+"/voices",timeout=2))["voices"]
        r=urllib.request.Request(base+"/synthesize",json.dumps({"voice":slug,"text":"Preview","emotion":"angry"}).encode(),{"Content-Type":"application/json"})
        data=urllib.request.urlopen(r,timeout=2).read()
        with wave.open(io.BytesIO(data),"rb") as w:
            assert w.getnframes()==320
        bad=urllib.request.Request(base+"/synthesize",json.dumps({"voice":"custom_bad","text":"Preview"}).encode(),{"Content-Type":"application/json"})
        try:
            urllib.request.urlopen(bad,timeout=2)
            raise AssertionError("Unknown custom profile fell back silently")
        except urllib.error.HTTPError as e:
            assert e.code==404
    finally:
        server.shutdown()
"""
    proc=subprocess.run([sys.executable,"-c",child],cwd=REPO,text=True,capture_output=True,
                        timeout=12,env={**os.environ,"LITE_TTS_CUSTOM_VOICE_ROOT":str(root)})
    assert proc.returncode==0, proc.stderr


def test_stock_registry_is_unchanged_without_configuration():
    child = 'from engines.tts import lite_server as s; assert set(s.PERSONAS)=={"moonlight","zero_two"}'
    env={k:v for k,v in os.environ.items() if k!="LITE_TTS_CUSTOM_VOICE_ROOT"}
    proc=subprocess.run([sys.executable,"-c",child],cwd=REPO,text=True,capture_output=True,timeout=8,env=env)
    assert proc.returncode==0,proc.stderr


def test_upstream_runner_forces_local_browser(tmp_path):
    (tmp_path/"webui.py").write_text(
        'import gradio\n'
        'gradio.Blocks().launch(server_name="0.0.0.0", share=True, inbrowser=True, '
        'server_port=9999, allowed_paths=["/"])\n'
    )
    fake="""
import json,sys,types
module=types.ModuleType("gradio")
class Blocks:
    def launch(self, **kw):
        print(json.dumps(kw))
module.Blocks=Blocks
sys.modules["gradio"]=module
"""
    proc=subprocess.run([sys.executable,"-c",fake+studio._TRAINER_RUNNER,"9871","/local-data"],
                        cwd=tmp_path,text=True,capture_output=True,timeout=3)
    assert proc.returncode==0,proc.stderr
    assert json.loads(proc.stdout)=={"server_name":"127.0.0.1","share":False,"inbrowser":False,
                                    "server_port":9871,"allowed_paths":["/local-data"]}


@FFMPEG
def test_reference_profile_reuses_existing_weights_not_persona_settings(tmp_path):
    root=tmp_path/"private"
    ref=tmp_path/"clip.wav"
    waveform(ref)
    receipt=studio.add_reference(root,"custom_reference","My reference",ref,"A voice reference.",
                                 "ja","zero_two",True)
    assert receipt["base_voice"]=="zero_two" and receipt["mode"]=="reference"
    profile,errors=studio.discover(root)
    assert not errors
    voice=profile["custom_reference"]
    voice.verify()
    assert voice.ref_language=="ja" and voice.base_voice=="zero_two"
    assert set(voice.sha256)=={studio.REF_FILE}
    assert not (voice.folder/"gpt").exists()
    builtin=tmp_path/"no_real_weights_used"
    gpt=builtin/"GPT_SoVITS/GPT_weights_v2/hu_tao_web-e50.ckpt"
    gpt.parent.mkdir(parents=True,exist_ok=True)
    gpt.touch()
    sov=builtin/"GPT_SoVITS/SoVITS_weights_v2/hu_tao_web_e25_s475.pth"
    sov.parent.mkdir(parents=True,exist_ok=True)
    sov.touch()
    env={**os.environ,"LITE_TTS_CUSTOM_VOICE_ROOT":str(root),"STARLIGHT_VOICE_ASSETS":str(builtin)}
    child="""
from engines.tts import lite_server as s
voice="custom_reference"
p=s._CUSTOM_VOICES[voice]
assert s._voice_dir(voice)==p.folder
assert s._cfg_for(voice)=={"ref_text":"A voice reference.", "ref_language":"ja"}
assert s._ckpt_for(voice)==s._ckpt_for("zero_two")
assert s.resolve_voice("zero_two")=="zero_two"
assert s.DEFAULT_VOICE=="moonlight"
"""
    proc=subprocess.run([sys.executable,"-c",child],cwd=REPO,text=True,capture_output=True,timeout=8,env=env)
    assert proc.returncode==0,proc.stderr
