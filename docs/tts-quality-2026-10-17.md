# TTS quality triage (step C)

Date: 2026-10-17. Harness: `tools/tts_quality.py`, raw data `logs/tts_quality.json`,
`logs/q_{0.6,0.7,0.8}.json`. No engine version was changed.

## The headline: most of the "24% WER" is the metric, not the voice

20 sentences in three buckets, 5 seeds each, round-tripped TTS -> Parakeet.

| bucket | raw WER | after number normalisation | tail recall |
|---|---|---|---|
| plain English (no names/numbers) | 11.2% | 11.2% | 90% |
| numeric / versions | **52.2%** | **20.0%** | 60% |
| project names | 25.1% | 25.1% | 100% |
| overall | 25.0% | — | 85% |

`nlp_tts.normalize` turns digits into spoken words before synthesis
(`version 2.4` -> `version two point four`), the TTS speaks them as words, and
Parakeet writes them back as digits (`1.9`, `47`). Scoring spoken-words against
digits penalises correct audio. Correcting both sides to the same form drops the
numeric bucket from 52.2% to 20.0% — **32 of those points were a metric artifact.**

Plain English at 11.2% is the real audio quality floor.

## TTS error vs ASR error, sentence by sentence

| heard | verdict |
|---|---|
| "He walked slowly along the river **bank**" (ref "river bank") | **ASR orthography.** Perfect audio; ASR joins the compound. Scored 100% WER. |
| "Update to release **1.9**" (ref "one point nine") | **ASR ITN.** TTS said it correctly. |
| "I have **47** unread messages" (ref "forty seven") | **ASR ITN.** |
| "version **to 0.4**" (ref "two point four") | **TTS**: the first word is swallowed, "two" -> "to". |
| "Open the terminal **undrun**" (ref "and run") | **TTS**: conjunction is not articulated; words run together. |
| "Load the **O the many CPM** model" (ref "MiniCPM") | **TTS**: acronym pronunciation fails. Same class as llama.cpp -> "MSCP". |
| "The **GPT SoVITS** voice is warming up" | works when spelled as words, fails when written "GPT-SoVITS". |

So the two genuine TTS defects are **numeral articulation** (including "two"->"to")
and **acronym pronunciation**. Everything else is the metric or the ASR.

## Which factor dominates

1. **Metric/normalisation mismatch - largest single contributor.** Only the
   numeric bucket is affected, and ITN-corrected it falls 52.2% -> 20.0%.
2. **TTS acronym + numeral articulation - real, and confined to names/numbers.**
3. **Plain English** 11.2% WER / 90% tail: no dominant defect, this is the floor.

## Reference clip audit (step C-3)

Canonical clip actually used by the engine (confirmed in the boot log,
`Reference audio: ~/.hermes/moonlight-tts/qiqi_tts/ref_audio/ref.wav`):

- duration **4.5 s** - inside the 3-10 s window
- 44100 Hz, 2 channels
- `config.yaml` exposes `ref_lang: en`

All 11 library clips are 32 kHz and within 3-10 s, but several prompt texts are
stylised rather than conversational, e.g. `neutral` = "My vision can't turn back
time..." (a lyric), `happy` = "One, two, breathe, three, four..." (counting),
`surprised` = "I am Chi-Chi. I am a zombie". With auto-emotion routing off these
are currently unused, but they are poor prompt material if routing is ever
re-enabled. The hutao `happy` prompt starts with non-English text.

One thing I could not confirm: that the canonical `ref_text` matches the actual
audio. `tts_engine.py` carries the literal fallback `"i forgot my umbrella again"`,
which does not look like a transcription of the real clip. A mismatched
prompt_text against prompt audio is a classic cause of degraded GPT-SoVITS
pronunciation and is worth checking directly.

## Text normalisation findings (step C-5)

```
version 2.4    -> version two point four     correct
3 seconds      -> three seconds             correct
12:30          -> twelve:thirty             colon left in, awkward
1,200 items    -> one,two hundred items     BUG: should be "one thousand two hundred"
GPT-SoVITS     -> GPT-SoVITS                unchanged -> TTS must pronounce it
llama.cpp      -> llama.cpp                 unchanged -> heard as "MSCP"
MiniCPM        -> MiniCPM                   unchanged -> heard as "many CPM"
```

The thousands-comma bug is a real normalisation defect worth fixing separately.

## Temperature A/B (step C-4): NOT POSSIBLE, measured

Requested 0.6 / 0.7 / 0.8 with a multi-seed average. All three produced
**identical** WER (25.0% overall, plain 11.2% / numeric 52.2% / names 25.1%), so
no winner can be declared.

Direct probe of the wire, comparing sha1 of the returned WAV:

```
{}                            sha=37634b609956
{temperature: 0.1}            sha=37634b609956
{temperature: 1.5}            sha=37634b609956
{top_k: 1}                    sha=37634b609956
{top_k: 80}                   sha=37634b609956
{seed: 42}                    sha=37634b609956
{seed: 42, temperature: 1.5}  sha=37634b609956
```

Byte-identical output across greedy (`top_k=1`) and wide sampling is only
possible if these parameters do not influence this build's decode. The server
plumbs them through (`_sampling_from` -> `_generate_audio` -> `_run_inference`),
the engine reads them from `inputs` (`TTS.py`: `top_k`, `temperature`), and 159
`POST /synthesize` were logged for the run — so requests are reaching synthesis.
I could not determine where the values stop mattering without stepping through
the vendored decode. Recorded as unresolved; step H (0.4.7) is the way to test it.
