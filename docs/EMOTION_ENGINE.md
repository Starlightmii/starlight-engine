# Moonlight Emotion Engine (2026-09-11)

Live :9880 voices are now the Web-UI-trained models: qiqi_web-e50.ckpt + qiqi_web_e25_s175.pth (Qiqi), hu_tao_web-e50.ckpt + hu_tao_web_e25_s475.pth (Hu Tao / Zero Two persona).
Jul-19 gold weights are preserved byte-identical on HF starlightmii/moonlight-tts-qiqi and -mi (sha256 verified), and in ~/.hermes/moonlight-tts/backups/jul19-weights-20260911/.

## Emotion routing

emotion_router.py (also engines/tts/emotion_router.py): text -> emotion -> reference-clip selection. Detection ladder:
1. explicit tags [happy] [sad] [angry] [surprised] [fearful] [disgusted] [soft] [neutral]
2. lexicon scoring with negation window ("not happy" scores sad)
3. punctuation cues: ellipsis -> soft/sad, ALLCAPS+! -> angry, ?! -> surprised
4. neutral when nothing fires
Emotions absent from a voice's dataset fall back to the nearest neighbor (angry->disgusted->fearful->surprised, soft->sad->fearful, ...).

## API (:9880)
POST /synthesize and POST /say accept an optional "emotion" field:
  {"text": "...", "voice": "qiqi", "emotion": "auto|happy|sad|angry|surprised|fearful|disgusted|soft|neutral|none"}
- auto (default): detect from text; server responds with the emotion used.
- none: forces the classic production reference (old behavior).
The emotion picks the inference reference clip + reference text; cache keys include it.

## Reference library
~/moonlight_voices/library/emotion_refs.json built by ~/ab_3way/make_refs.py:
per voice x emotion the longest >=3s clip whose emotion2vec-labeled slices
roll up to that emotion (text from the fw.list ASR lines).
Built from Web-UI voices: ~/ab_3way/build_library.py -> ~/moonlight_voices/library/<voice>/ (10 qiqi + 8 hutao clips, none truncated).
Player: http://127.0.0.1:8791/library/player.html

## Sweep evidence (2026-09)
Broad web-vs-emotion sweep + improved 4-arm x 5-config sweep:
~/ab_3way/sweep/ and ~/ab_3way/sweep2/ (players at :8791).
Web models under emotion refs: no truncation on qiqi (5-9s full lines),
hutao sad still truncates when the REF is a sad hutao clip (dataset-level,
~8.5s "It's a shame..." ref cuts output to ~2.5s regardless of model).
Hutao library therefore ships happy/sad-lullaby/surprised/disgusted only.
Qiqi dataset has no angry/disgusted/soft clips -> those emotions fall back.

## Training provenance (HF)
- web models local: ~/gptsovits_models/{qiqi,hutao}_web-20260909/ (source of truth now, kept local)
- emotion retrain winners + grid: starlightmii/gptsovits-retrain-artifacts
- dataset: starlightmii/gptsovits-retrain-data gsv_dataset_v2.tar (299 clips byte-identical)
- notebooks: starlightmii/gptsovits-retrain-notebooks (FIXED_v2 + webui + stock, docs cell 0)

## Per-voice on/off (2026-09-11)
POST :9880/voice/enable|disable {"voice":"qiqi"|"hu_tao"|"both"} or
`starlight voice voices [qiqi|hu_tao|both] [on|off|status]` (menu entry 9).
State persists in voice_state.json; disabled voices free their VRAM and every
later /say+/synthesize returns {"status":"disabled"} — voice_loop then speaks
via Pocket fallback. Re-enable = lazy reload on next line (~3s first hit).

## NLP + optimizer pass (2026-09-11 late)
- **nlp_tts.py** (stdlib-only, engines/tts/): every /say+/synthesize text is
  normalized before inference — markdown/emoji/URL cleanup, "3pm"→"three p m",
  decimals, ISO dates, 30 common abbreviations (dr./etc./e.g...). Self-test:
  `python3 nlp_tts.py`.
- **Deterministic takes**: seed = sha256(voice|text) per request. Same line +
  voice now sounds identical (measured corr 1.0). Override with "seed":-1 to
  reroll; cache still skips repeat lines entirely (0.0s).
- **OOM/crash self-hold**: _generate_audio retries once (free VRAM → reload →
  sample_steps 8, seed -1) on CUDA OOM or cuDNN/cuBLAS hiccups instead of 500.
  fp32 fallback already in the engine; eviction is shared via _free_engine().
- **Warmup**: every voice load runs a tiny synth so first real /say never
  pays the 8-15s CUDA-kernel compile.
- **TUI**: F5 settings page + ctrl+P palette now have Speak·qiqi / Speak·hu_tao
  toggles straight against :9880 (goldens updated, 8/8 pass).

## NLP + optimizer pass (2026-09-11 late)
nlp_tts.py normalizes every /say text (markdown/emoji/URL strip, "3pm"->"three p m",
dates, abbrevs). seed=sha256(voice|text) -> same line sounds identical (corr 1.0
measured). OOM retry x1 with VRAM free + reload. Load-time warmup kills the 8-15s
first-say tail. TUI F5/palette Speak qiqi/hu_tao toggles -> :9880.
- **Emotion prosody**: speed_factor now follows the emotion (angry 1.22,
  surprised/fearful 1.20, happy 1.18, disgusted 1.08, neutral 1.10, sad 0.92,
  soft 0.88) — excited lines talk fast, sad/soft drag, like humans. emotion_router.PROSODY.

## Micro-emotions (2026-09-11)
8 new feels riding the 7 base ref-clips via ALIAS + own PROSODY:
excited(1.24) shocked(1.24) nervous(1.16) sleepy(0.80) comfort(0.96)
teasing(1.14) disappointed(0.95) grumpy(1.16). Cues: "yesss/woohoo",
"what the/seriously", "fingers crossed/um", "so tired/yawn", "there
there/proud of you", "hehe/gotcha", "of course/expected more", "hmph/tch".
Tags [excited] etc. work; auto-detect covered. Qiqi/hu_tao both speak them.
