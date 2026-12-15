from asr_service import textnorm as T


def test_strip_punctuation_keeps_apostrophes():
    assert T.strip_punctuation("What's the weather, tomorrow?!") == "what's the weather tomorrow"
    assert T.strip_punctuation("It\u2019s fine.") == "it's fine"


def test_whitespace_collapse():
    assert T.strip_punctuation("  a   b \n c  ") == "a b c"


def test_written_forms_both_sides():
    assert T.normalize("Is llama c p p running?") == "is llama.cpp running"
    assert T.normalize("llama cpp is up") == "llama.cpp is up"
    assert T.normalize("llama.cpp is up") == "llama.cpp is up"
    assert T.normalize("Switch voice to GPT SoVITS now") == "switch voice to gpt-sovits now"
    assert T.normalize("gpt sovits rocks") == "gpt-sovits rocks"
    assert T.normalize("The GPT-SoVITS engine") == "the gpt-sovits engine"
    assert T.normalize("check the A S R and VAD") == "check the asr and vad"
    assert T.normalize("ASR works") == "asr works"


def test_written_forms_word_boundary():
    assert T.normalize("asrama") == "asrama"
    assert T.normalize("callas r p") == "callas r p"


def test_normalize_stable_on_canonical():
    once = T.normalize("the llama.cpp and gpt-sovits stack")
    assert T.normalize(once) == once


def test_wer_identical_and_punctuation_only():
    assert T.wer_report("What's the weather like?", "What's the weather like")["wer"] == 0.0
    assert T.wer_report("Hello world", "Hello world.")["errors"] == 0


def test_wer_counts():
    r = T.wer_report("a b c d", "a x c d")
    assert (r["errors"], r["substitutions"], r["insertions"], r["deletions"]) == (1, 1, 0, 0)
    assert r["wer"] == 0.25
    r = T.wer_report("a b c d", "a b c d e")
    assert (r["errors"], r["insertions"]) == (1, 1)
    r = T.wer_report("a b c d", "a b c")
    assert (r["errors"], r["deletions"]) == (1, 1)
    r = T.wer_report("llama c p p runs", "llama.cpp runs")
    assert r["errors"] == 0


def test_wer_empty_reference():
    assert T.wer_report("", "")["wer"] == 0.0
    assert T.wer_report("", "stray words")["wer"] is None
    assert T.wer_report("", "stray words")["insertions"] == 2


def test_term_hit_rate():
    ref = "Hey Starlight, start Moonlight with the Parakeet model on CUDA."
    r = T.term_hit_rate(ref, "starlight start moonlight with parakeet model on cuda")
    assert r["rate"] == 1.0
    assert set(r["hit"]) == {"Starlight", "Moonlight", "Parakeet", "CUDA"}
    r = T.term_hit_rate(ref, "starlight start moonlight with the model on cuda")
    assert r["missing"] == ["Parakeet"]
    assert r["rate"] == 0.75
    r = T.term_hit_rate("turn the volume down", "turn the volume down")
    assert r["rate"] is None
    assert r["total"] == 0
    r = T.term_hit_rate("is llama c p p running", "is llama.cpp running")
    assert r["hit"] == ["llama"]
