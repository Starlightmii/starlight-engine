// starlight_tts_ggml.cpp (v9.4) — Full-Featured Native C++20 + ggml CUDA/CPU GPT-SoVITS v2ProPlus Engine
// v8.9 upgrades:
//   - Multi-threaded HTTP server (non-blocking /health, /playing, /metrics, /voices, /g2p during active GPU synth)
//   - HTTP/1.1 Expect: 100-continue instant ack, SIGPIPE ignore, JSON-escaped errors, TCP_NODELAY
//   - Punctuation/emoji/code-only silence fast-path (0 ms GPU, zero vocal hallucination)
//   - Sub-50ms Chunk 0 streaming TTFA, task presets, POST /voices/load hot-loading, fused v8.6 GPU SoVITS

#define STARLIGHT_NO_MAIN
#include "t2s_ggml.cpp"
#include "sovits_ggml.cpp"
#undef STARLIGHT_NO_MAIN

#include "en_g2p.hpp"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

#include <atomic>
#include <csignal>
#include <functional>
#include <iomanip>
#include <memory>
#include <list>
#include <mutex>
#include <thread>

namespace {

std::atomic<bool> g_running{true};
std::atomic<int>  g_active_synth{0};
void handle_sig(int) { g_running = false; }

struct CachedAudio {
    std::vector<uint8_t> bytes;
    std::string ctype;
    std::string emotion;
    double audio_s = 0.0;
    int n_segments = 0;
};

struct PhraseLruCache {
    size_t cap = 64;
    std::list<std::string> lru;
    std::unordered_map<std::string, std::pair<CachedAudio, std::list<std::string>::iterator>> map;

    bool get(const std::string &key, CachedAudio &out) {
        if (cap == 0) return false;
        auto it = map.find(key);
        if (it == map.end()) return false;
        lru.splice(lru.begin(), lru, it->second.second);
        out = it->second.first;
        return true;
    }
    void put(const std::string &key, CachedAudio val) {
        if (cap == 0) return;
        auto it = map.find(key);
        if (it != map.end()) {
            it->second.first = std::move(val);
            lru.splice(lru.begin(), lru, it->second.second);
            return;
        }
        if (map.size() >= cap && !lru.empty()) {
            map.erase(lru.back());
            lru.pop_back();
        }
        lru.push_front(key);
        map[key] = {std::move(val), lru.begin()};
    }
    void clear() { map.clear(); lru.clear(); }
    size_t size() const { return map.size(); }
};

struct RefProfile {
    std::string emotion = "default";
    std::vector<int32_t> prompt_semantic;
    std::vector<int32_t> ref_phones;
    std::vector<float> ge;
    std::vector<float> ge512;
};

struct VoiceSlot {
    std::string name;
    T2SModel t2s;
    sovits_ns::SoVITSModel sovits;
    std::unordered_map<std::string, RefProfile> profiles;
    SampleParams default_sp;
    float default_speed = 1.0f;
    float default_noise_scale = 0.5f;

    const RefProfile &get_profile(const std::string &emo) const {
        if (!emo.empty()) {
            auto it = profiles.find(emo);
            if (it != profiles.end()) return it->second;
        }
        return profiles.at("default");
    }
};

struct SynthResult {
    std::vector<float> samples;
    std::vector<uint8_t> out_bytes;
    double t2s_ms = 0.0;
    double sovits_ms = 0.0;
    double audio_s = 0.0;
    double rtf = 0.0;
    int n_tokens = 0;
    int n_segments = 0;
    bool ok = false;
    std::string error;
};

double semantic_length(const std::string &s) {
    int words = 0;
    bool in_w = false;
    for (unsigned char c : s) {
        if (std::isalnum(c) || c == '\'') {
            if (!in_w) { ++words; in_w = true; }
        } else {
            in_w = false;
        }
    }
    return words * 1.75;
}

bool ends_with_known_abbr(const std::string &cur) {
    static const char *ABBRS[] = {
        "mr.", "mrs.", "ms.", "dr.", "prof.", "st.", "jr.", "sr.", "vs.", "etc.", "e.g.", "i.e."
    };
    for (const char *ab : ABBRS) {
        size_t alen = std::strlen(ab);
        if (cur.size() >= alen) {
            size_t start = cur.size() - alen;
            if (start > 0 && std::isalnum((unsigned char)cur[start - 1])) continue;
            bool eq = true;
            for (size_t k = 0; k < alen; ++k) {
                if (std::tolower((unsigned char)cur[start + k]) != ab[k]) { eq = false; break; }
            }
            if (eq) return true;
        }
    }
    return false;
}

std::vector<std::string> cut_text_segments(const std::string &text, double cut_minlen = 10.0) {
    std::vector<std::string> raw;
    std::string cur;
    for (size_t i = 0; i < text.size(); ++i) {
        char c = text[i];
        cur.push_back(c);
        bool is_split = (c == '.' || c == '!' || c == '?' || c == ',' || c == ';' || c == ':' || c == '\n');
        // Never split decimals (45.50, v8.2), times (3:30), or comma-grouped numbers (1,000)
        if ((c == '.' || c == ':' || c == ',') && i > 0 && i + 1 < text.size() &&
            std::isdigit((unsigned char)text[i - 1]) && std::isdigit((unsigned char)text[i + 1])) {
            is_split = false;
        }
        // Keep ellipsis "..." intact before splitting
        if (c == '.' && i + 1 < text.size() && text[i + 1] == '.') {
            is_split = false;
        }
        // Never split on common abbreviations like Dr., Mr., Mrs., vs., etc.
        if (c == '.' && is_split && ends_with_known_abbr(cur)) {
            is_split = false;
        }
        if (is_split) {
            raw.push_back(cur);
            cur.clear();
        }
    }
    if (!cur.empty()) raw.push_back(cur);

    std::vector<std::string> merged;
    std::string acc;
    for (const auto &seg : raw) {
        acc += seg;
        if (semantic_length(acc) >= cut_minlen) {
            merged.push_back(acc);
            acc.clear();
        }
    }
    if (!acc.empty()) {
        if (!merged.empty() && semantic_length(acc) < cut_minlen * 0.5) {
            merged.back() += acc;
        } else {
            merged.push_back(acc);
        }
    }

    std::vector<std::string> clean;
    for (auto &s : merged) {
        size_t a = s.find_first_not_of(" \t\r\n");
        if (a == std::string::npos) continue;
        size_t b = s.find_last_not_of(" \t\r\n");
        std::string trimmed = s.substr(a, b - a + 1);
        while (semantic_length(trimmed) > 65.0) {
            size_t sp_pos = trimmed.rfind(' ', std::min(trimmed.size() - 1, (size_t)220));
            if (sp_pos == std::string::npos || sp_pos < 20) sp_pos = trimmed.find(' ', trimmed.size() / 2);
            if (sp_pos == std::string::npos) break;
            clean.push_back(trimmed.substr(0, sp_pos));
            trimmed = trimmed.substr(sp_pos + 1);
            size_t na = trimmed.find_first_not_of(" \t\r\n");
            if (na == std::string::npos) { trimmed.clear(); break; }
            trimmed = trimmed.substr(na);
        }
        if (!trimmed.empty()) clean.push_back(std::move(trimmed));
    }
    return clean;
}

float trailing_pause_scale(const std::string &seg) {
    if (seg.size() >= 3 && seg.compare(seg.size() - 3, 3, "...") == 0) return 2.0f;
    if (seg.size() >= 3 && seg.compare(seg.size() - 3, 3, "\xE2\x80\xA6") == 0) return 2.0f;
    if (seg.empty()) return 1.0f;
    char last = seg.back();
    if (last == '.' || last == '!' || last == '?') return 1.5f;
    if (last == ',' || last == ':' || last == ';') return 1.0f;
    return 1.0f;
}

void trim_silence_rms(std::vector<float> &wav,
                      float head_thresh = 0.02f, float tail_thresh = 0.01f,
                      int frame_len = 512, int hop_len = 256, int margin = 3200) {
    const int N = (int)wav.size();
    if (N <= frame_len + margin) return;

    int search_head = std::min(N, 64000);
    int head_off = 0;
    for (int pos = 0; pos + frame_len <= search_head; pos += hop_len) {
        double e = 0.0;
        for (int j = 0; j < frame_len; ++j) e += (double)wav[pos + j] * (double)wav[pos + j];
        if (std::sqrt(e / frame_len) > head_thresh) {
            head_off = std::max(0, pos - margin);
            break;
        }
    }

    int search_start = std::max(head_off, N - 64000);
    int tail_end = N;
    for (int pos = N - frame_len; pos >= search_start; pos -= hop_len) {
        double e = 0.0;
        for (int j = 0; j < frame_len; ++j) e += (double)wav[pos + j] * (double)wav[pos + j];
        if (std::sqrt(e / frame_len) > tail_thresh) {
            tail_end = std::min(N, pos + frame_len + margin);
            break;
        }
    }

    if (head_off > 0 || tail_end < N) {
        if (tail_end > head_off + 1600) {
            wav.assign(wav.begin() + head_off, wav.begin() + tail_end);
        }
    }
    // 5 ms (160-sample) raised-cosine fade-in / fade-out to prevent segment-boundary clicks
    const int fade = std::min(160, (int)wav.size() / 4);
    if (fade > 1) {
        const float pi = 3.14159265358979323846f;
        for (int i = 0; i < fade; ++i) {
            float w = 0.5f * (1.0f - std::cos(pi * (float)i / (float)(fade - 1)));
            wav[i] *= w;
            wav[wav.size() - 1 - (size_t)i] *= w;
        }
    }
}

// 1st-order 40 Hz high-pass / DC-blocking filter (eliminates subsonic drift & DC bias)
void remove_dc_and_highpass(std::vector<float> &wav, int sample_rate = 32000, float cutoff_hz = 40.0f) {
    if (wav.size() < 2 || sample_rate <= 0 || cutoff_hz <= 0.0f) return;
    const float pi = 3.14159265358979323846f;
    const float rc = 1.0f / (2.0f * pi * cutoff_hz);
    const float dt = 1.0f / (float)sample_rate;
    const float alpha = rc / (rc + dt);
    float prev_x = wav[0];
    float prev_y = 0.0f;
    wav[0] = 0.0f;
    for (size_t i = 1; i < wav.size(); ++i) {
        float x = wav[i];
        float y = alpha * (prev_y + x - prev_x);
        prev_x = x;
        prev_y = y;
        wav[i] = y;
    }
}

void apply_fade_in(std::vector<float> &wav, int n_fade) {
    const int fade = std::min(n_fade, (int)wav.size() / 2);
    if (fade <= 1) return;
    const float pi = 3.14159265358979323846f;
    for (int i = 0; i < fade; ++i) {
        float w = 0.5f * (1.0f - std::cos(pi * (float)i / (float)(fade - 1)));
        wav[(size_t)i] *= w;
    }
}

void apply_fade_out(std::vector<float> &wav, int n_fade) {
    const int fade = std::min(n_fade, (int)wav.size() / 2);
    if (fade <= 1) return;
    const float pi = 3.14159265358979323846f;
    for (int i = 0; i < fade; ++i) {
        float w = 0.5f * (1.0f - std::cos(pi * (float)i / (float)(fade - 1)));
        wav[wav.size() - 1 - (size_t)i] *= w;
    }
}

float compute_rms_gain(const std::vector<float> &wav, float target_rms = 0.105f) {
    if (wav.empty() || target_rms <= 0.0f) return 1.0f;
    double sum_sq = 0.0;
    size_t active = 0;
    float peak = 0.0f;
    for (float x : wav) {
        float ax = std::fabs(x);
        if (ax > peak) peak = ax;
        if (ax > 0.005f) { sum_sq += (double)x * (double)x; ++active; }
    }
    if (peak < 1e-6f || active == 0) return 1.0f;
    float cur_rms = (float)std::sqrt(sum_sq / (double)active);
    float gain = (cur_rms > 1e-5f) ? (target_rms / cur_rms) : 1.0f;
    return std::max(0.5f, std::min(2.2f, gain));
}

void apply_gain_soft_limit(std::vector<float> &wav, float gain, float knee = 0.85f) {
    const float headroom = 0.94f - knee;
    for (float &x : wav) {
        float y = x * gain;
        float ay = std::fabs(y);
        if (ay > knee) {
            float sign = (y >= 0.0f) ? 1.0f : -1.0f;
            y = sign * (knee + headroom * std::tanh((ay - knee) / headroom));
        }
        x = y;
    }
}

void normalize_loudness_rms(std::vector<float> &wav, float target_rms = 0.105f, float knee = 0.85f) {
    if (wav.empty() || target_rms <= 0.0f) return;
    float gain = compute_rms_gain(wav, target_rms);
    apply_gain_soft_limit(wav, gain, knee);
}

int find_head_offset_rms(const std::vector<float> &wav,
                         float head_thresh = 0.02f, int frame_len = 512, int hop_len = 256, int margin = 3200) {
    const int N = (int)wav.size();
    if (N <= frame_len + margin) return 0;
    int search_head = std::min(N, 64000);
    for (int pos = 0; pos + frame_len <= search_head; pos += hop_len) {
        double e = 0.0;
        for (int j = 0; j < frame_len; ++j) e += (double)wav[pos + j] * (double)wav[pos + j];
        if (std::sqrt(e / frame_len) > head_thresh) {
            return std::max(0, pos - margin);
        }
    }
    return 0;
}

// Synchronized Overlap-Add (SOLA) — exact port of GSV-TTS-Lite TTS.py:1619-1635
// Aligns f2 against f1_overlap using normalized cross-correlation over [0..search_len]
// and linearly crossfades the overlap region for click-free token streaming.
std::vector<float> sola_stitch(const std::vector<float> &f1_overlap,
                               const std::vector<float> &f2,
                               int search_len = 320) {
    const int ov = (int)f1_overlap.size();
    const int n2 = (int)f2.size();
    if (ov <= 0 || n2 <= ov) return f2;

    double f1_e = 0.0;
    for (int i = 0; i < ov; ++i) f1_e += (double)f1_overlap[i] * (double)f1_overlap[i];
    const bool near_silence = (std::sqrt(f1_e / (double)ov) < 0.003);

    int best_off = 0;
    if (!near_silence) {
        int max_off = std::min(search_len, n2 - ov);
        double best_score = -1e18;
        for (int off = 0; off <= max_off; ++off) {
            double corr = 0.0, energy = 1e-8;
            for (int i = 0; i < ov; ++i) {
                double a = f1_overlap[i];
                double b = f2[off + i];
                corr += a * b;
                energy += b * b;
            }
            double score = corr / std::sqrt(energy);
            if (score > best_score) {
                best_score = score;
                best_off = off;
            }
        }
    }

    const int out_len = n2 - best_off;
    std::vector<float> out(out_len);
    const float pi = 3.14159265358979323846f;
    const float inv = (ov > 1) ? (1.0f / (float)(ov - 1)) : 1.0f;
    for (int i = 0; i < ov; ++i) {
        float alpha = 0.5f * (1.0f - std::cos(pi * (float)i * inv));
        out[i] = f1_overlap[i] * (1.0f - alpha) + f2[best_off + i] * alpha;
    }
    for (int i = ov; i < out_len; ++i) {
        out[i] = f2[best_off + i];
    }
    return out;
}

// Fast TPDF-dithered Float32 -> PCM16 quantization (±0.5 LSB eliminates quiet-tail quantization buzz)
void quantize_pcm16_tpdf(const std::vector<float> &samples, int16_t *pcm) {
    thread_local uint32_t rng_s = 0x9E3779B9u;
    auto next_u = [&]() -> float {
        uint32_t x = rng_s;
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
        rng_s = x;
        return (float)(x & 0xFFFFu) * (1.0f / 65536.0f);
    };
    const size_t n = samples.size();
    for (size_t i = 0; i < n; ++i) {
        float dither = (next_u() - next_u()) * (0.5f / 32768.0f);
        float v = std::max(-1.0f, std::min(1.0f, samples[i] + dither));
        pcm[i] = (int16_t)std::lrintf(v * 32767.0f);
    }
}

std::vector<uint8_t> encode_pcm16_raw(const std::vector<float> &samples) {
    const uint32_t n = (uint32_t)samples.size();
    std::vector<uint8_t> buf(n * 2);
    quantize_pcm16_tpdf(samples, reinterpret_cast<int16_t *>(buf.data()));
    return buf;
}

std::vector<uint8_t> encode_wav_pcm16(const std::vector<float> &samples, int sample_rate) {
    uint32_t n = (uint32_t)samples.size();
    uint32_t data_bytes = n * 2;
    uint32_t riff_size = 36 + data_bytes;
    uint16_t fmt = 1, ch = 1, bps = 16, align = 2;
    uint32_t fmt_sz = 16, sr = (uint32_t)sample_rate, byte_rate = sr * 2;

    std::vector<uint8_t> buf(44 + data_bytes);
    auto put = [&](size_t off, const void *src, size_t len) { std::memcpy(buf.data() + off, src, len); };
    put(0, "RIFF", 4); put(4, &riff_size, 4); put(8, "WAVEfmt ", 8);
    put(16, &fmt_sz, 4); put(20, &fmt, 2); put(22, &ch, 2);
    put(24, &sr, 4); put(28, &byte_rate, 4); put(32, &align, 2);
    put(34, &bps, 2); put(36, "data", 4); put(40, &data_bytes, 4);

    quantize_pcm16_tpdf(samples, reinterpret_cast<int16_t *>(buf.data() + 44));
    return buf;
}

SynthResult synthesize_utterance(
    VoiceSlot &V,
    const RefProfile &P,
    const gsv2::EnG2P &g2p,
    const std::string &text,
    SampleParams sp,
    float speed,
    float noise_scale,
    int max_tokens,
    bool enable_cut_text = true,
    bool raw_pcm = false,
    float target_rms = 0.105f
) {
    SynthResult res;
    std::vector<std::string> segments = enable_cut_text
        ? cut_text_segments(text, 10.0)
        : std::vector<std::string>{text};
    if (segments.empty()) {
        res.error = "empty text";
        return res;
    }

    std::vector<float> full_wav;
    double total_t2s_ms = 0.0;
    double total_sovits_ms = 0.0;
    int total_tokens = 0;
    const float base_cut_mute = 0.4f / std::max(speed, 0.25f);
    auto has_spoken_phonemes = [](const std::vector<int32_t> &ph) -> bool {
        for (int32_t id : ph) {
            if (id != 0 && id != 1 && id != 2 && id != 3 && id != 4 && id != 5 && id != gsv2::SYM_ELLIPSIS) {
                return true;
            }
        }
        return false;
    };

    for (size_t si = 0; si < segments.size(); ++si) {
        const std::string &seg = segments[si];
        std::vector<int32_t> target_phones = g2p.text_to_phones(seg);
        if (target_phones.empty() || !has_spoken_phonemes(target_phones)) continue;

        std::vector<int32_t> all_phones;
        all_phones.reserve(P.ref_phones.size() + target_phones.size());
        all_phones.insert(all_phones.end(), P.ref_phones.begin(), P.ref_phones.end());
        all_phones.insert(all_phones.end(), target_phones.begin(), target_phones.end());

        auto t0 = std::chrono::steady_clock::now();
        std::mt19937 rng(sp.seed + (uint32_t)(si * 9973));
        auto logits = V.t2s.prefill(all_phones, P.prompt_semantic);
        if (logits.empty()) {
            res.error = "T2S prefill failed (sequence too long or alloc failed)";
            return res;
        }

        std::vector<int32_t> generated;
        std::vector<int32_t> history = P.prompt_semantic;
        bool argmax_eos = false;
        int32_t tok = sample_token(logits, history, sp, V.t2s.cfg.eos_token, 0, rng, &argmax_eos);
        bool eos_hit = (tok == V.t2s.cfg.eos_token || argmax_eos);
        if (!eos_hit) {
            generated.push_back(tok);
            history.push_back(tok);
        }

        int kv_pos = (int)(all_phones.size() + P.prompt_semantic.size());
        int audio_pos = (int)P.prompt_semantic.size();
        for (int step = 1; step < max_tokens && !eos_hit; ++step) {
            if (kv_pos >= V.t2s.max_seq) break;
            logits = V.t2s.decode_step(tok, audio_pos, kv_pos);
            if (logits.empty()) break;
            ++kv_pos;
            ++audio_pos;
            tok = sample_token(logits, history, sp, V.t2s.cfg.eos_token, step, rng, &argmax_eos);
            if (tok == V.t2s.cfg.eos_token || argmax_eos) {
                eos_hit = true;
                break;
            }
            generated.push_back(tok);
            history.push_back(tok);
            if (is_degenerate_loop(generated)) {
                eos_hit = true;
                break;
            }
        }
        auto t1 = std::chrono::steady_clock::now();

        if (generated.empty()) generated.push_back(0);

        auto dec = sovits_ns::sovits_decode_audio(
            V.sovits, generated, target_phones, P.ge, P.ge512, noise_scale, speed, sp.seed + (uint32_t)si
        );
        auto t2 = std::chrono::steady_clock::now();

        if (dec.wav.empty()) {
            res.error = dec.error.empty() ? "SoVITS decode failed" : dec.error;
            return res;
        }

        remove_dc_and_highpass(dec.wav, V.sovits.cfg.sample_rate, 40.0f);
        float peak = 0.0f;
        for (float x : dec.wav) peak = std::max(peak, std::fabs(x));
        if (peak > 1.0f) {
            for (float &x : dec.wav) x /= peak;
        }
        trim_silence_rms(dec.wav);
        normalize_loudness_rms(dec.wav, target_rms, 0.85f);

        full_wav.insert(full_wav.end(), dec.wav.begin(), dec.wav.end());

        if (si + 1 < segments.size()) {
            float pause_s = base_cut_mute * trailing_pause_scale(seg);
            int pad = (int)(pause_s * (float)V.sovits.cfg.sample_rate);
            full_wav.resize(full_wav.size() + (size_t)pad, 0.0f);
        } else {
            int tail = (int)(0.2f * (float)V.sovits.cfg.sample_rate);
            full_wav.resize(full_wav.size() + (size_t)tail, 0.0f);
        }

        total_t2s_ms    += std::chrono::duration<double, std::milli>(t1 - t0).count();
        total_sovits_ms += std::chrono::duration<double, std::milli>(t2 - t1).count();
        total_tokens    += (int)generated.size();
    }

    if (full_wav.empty()) {
        full_wav.assign((size_t)(0.12f * (float)V.sovits.cfg.sample_rate), 0.0f);
    }

    res.out_bytes  = raw_pcm ? encode_pcm16_raw(full_wav)
                             : encode_wav_pcm16(full_wav, V.sovits.cfg.sample_rate);
    res.samples    = std::move(full_wav);
    res.t2s_ms     = total_t2s_ms;
    res.sovits_ms  = total_sovits_ms;
    res.audio_s    = (double)res.samples.size() / (double)V.sovits.cfg.sample_rate;
    res.rtf        = (res.audio_s > 0.0) ? (((total_t2s_ms + total_sovits_ms) / 1000.0) / res.audio_s) : 0.0;
    res.n_tokens   = total_tokens;
    res.n_segments = (int)segments.size();
    res.ok         = true;
    return res;
}

// Token-level streaming synthesis with SOLA overlap-add (matching GSV-TTS-Lite TTS.py:421-496)
// Calls on_chunk(pcm_bytes) as soon as each stream_chunk (~25 tokens) is decoded!
bool synthesize_stream(
    VoiceSlot &V,
    const RefProfile &P,
    const gsv2::EnG2P &g2p,
    const std::string &text,
    SampleParams sp,
    float speed,
    float noise_scale,
    int max_tokens,
    int stream_chunk,
    int overlap_tokens,
    bool enable_cut_text,
    const std::function<bool(const std::vector<uint8_t> &)> &on_chunk,
    float target_rms = 0.105f
) {
    std::vector<std::string> segments = enable_cut_text
        ? cut_text_segments(text, 10.0)
        : std::vector<std::string>{text};
    if (segments.empty()) return false;

    int ups_prod = 1;
    for (int r : V.sovits.cfg.ups_rates) ups_prod *= r;
    const int samples_per_tok = std::max(1, (int)std::lrintf((float)(2 * ups_prod) / std::max(speed, 0.25f)));
    const int overlap_samples = overlap_tokens * samples_per_tok;
    const float base_cut_mute = 0.4f / std::max(speed, 0.25f);
    auto has_spoken_phonemes = [](const std::vector<int32_t> &ph) -> bool {
        for (int32_t id : ph) {
            if (id != 0 && id != 1 && id != 2 && id != 3 && id != 4 && id != 5 && id != gsv2::SYM_ELLIPSIS) {
                return true;
            }
        }
        return false;
    };

    bool emitted_any = false;
    for (size_t si = 0; si < segments.size(); ++si) {
        const std::string &seg = segments[si];
        std::vector<int32_t> target_phones = g2p.text_to_phones(seg);
        if (target_phones.empty() || !has_spoken_phonemes(target_phones)) continue;
        emitted_any = true;

        std::vector<int32_t> all_phones;
        all_phones.reserve(P.ref_phones.size() + target_phones.size());
        all_phones.insert(all_phones.end(), P.ref_phones.begin(), P.ref_phones.end());
        all_phones.insert(all_phones.end(), target_phones.begin(), target_phones.end());

        std::mt19937 rng(sp.seed + (uint32_t)(si * 9973));
        auto logits = V.t2s.prefill(all_phones, P.prompt_semantic);
        if (logits.empty()) return false;

        std::vector<int32_t> generated;
        std::vector<int32_t> history = P.prompt_semantic;
        bool argmax_eos = false;
        int32_t tok = sample_token(logits, history, sp, V.t2s.cfg.eos_token, 0, rng, &argmax_eos);
        bool eos_hit = (tok == V.t2s.cfg.eos_token || argmax_eos);
        if (!eos_hit) {
            generated.push_back(tok);
            history.push_back(tok);
        }

        int kv_pos = (int)(all_phones.size() + P.prompt_semantic.size());
        int audio_pos = (int)P.prompt_semantic.size();
        int emitted_tokens = 0;
        int chunk_idx = 0;
        float stream_gain = 1.0f;
        bool has_stream_gain = false;
        const int ctx_tokens = std::max(overlap_tokens + 8, 16);
        std::vector<float> last_overlap_audio;

        auto emit_window = [&](bool is_final) -> bool {
            if (generated.empty()) return true;
            int total_tok = (int)generated.size();
            // Adaptive streaming chunk schedule:
            //   chunk 0: small (<=12 tok) for ultra-low TTFA (~50-60ms)
            //   chunk 1: medium (>=24 tok) once playback buffer is established
            //   chunk 2+: large (>=48 tok) to amortize 16-tok sliding-window overlap (drops streaming RTF ~30%)
            int target_chunk = (chunk_idx == 0)
                ? std::min(stream_chunk, 8)
                : (chunk_idx == 1 ? std::max(stream_chunk, 24) : std::max(stream_chunk * 2, 48));
            if (!is_final && total_tok - emitted_tokens < target_chunk) return true;
            if (is_final && total_tok <= emitted_tokens) {
                std::vector<float> tail = last_overlap_audio;
                last_overlap_audio.clear();
                apply_fade_out(tail, 320);
                float pause_s = (si + 1 < segments.size()) ? (base_cut_mute * trailing_pause_scale(seg)) : 0.2f;
                tail.resize(tail.size() + (size_t)(pause_s * (float)V.sovits.cfg.sample_rate), 0.0f);
                return tail.empty() ? true : on_chunk(encode_pcm16_raw(tail));
            }

            // O(N) sliding-window acoustic decode: keep ctx_tokens left context for seamless HiFi-GAN continuity
            int win_start = (chunk_idx == 0) ? 0 : std::max(0, emitted_tokens - ctx_tokens);
            std::vector<int32_t> win_codes(generated.begin() + win_start, generated.end());
            auto dec = sovits_ns::sovits_decode_audio(
                V.sovits, win_codes, target_phones, P.ge, P.ge512, noise_scale, speed, sp.seed + (uint32_t)si
            );
            if (dec.wav.empty()) return false;

            remove_dc_and_highpass(dec.wav, V.sovits.cfg.sample_rate, 40.0f);
            float g_cur = compute_rms_gain(dec.wav, target_rms);
            if (!has_stream_gain) {
                stream_gain = g_cur;
                has_stream_gain = true;
            } else {
                stream_gain = 0.7f * stream_gain + 0.3f * g_cur;
            }
            apply_gain_soft_limit(dec.wav, stream_gain, 0.85f);

            int rel_emit = emitted_tokens - win_start;
            int start_sample = (chunk_idx == 0)
                ? 0
                : std::max(0, (rel_emit - overlap_tokens) * samples_per_tok - 160);
            if (start_sample >= (int)dec.wav.size()) {
                start_sample = std::max(0, (int)dec.wav.size() - overlap_samples);
            }
            std::vector<float> chunk(dec.wav.begin() + start_sample, dec.wav.end());

            if (!last_overlap_audio.empty() && (int)chunk.size() > (int)last_overlap_audio.size()) {
                chunk = sola_stitch(last_overlap_audio, chunk, 320);
            }

            if (!is_final && (int)chunk.size() > overlap_samples) {
                last_overlap_audio.assign(chunk.end() - overlap_samples, chunk.end());
                chunk.resize(chunk.size() - overlap_samples);
            } else {
                last_overlap_audio.clear();
            }

            if (chunk_idx == 0) {
                int head_off = find_head_offset_rms(chunk);
                if (head_off > 0 && head_off < (int)chunk.size()) {
                    chunk.erase(chunk.begin(), chunk.begin() + head_off);
                }
                apply_fade_in(chunk, 160);
            }

            if (is_final) {
                apply_fade_out(chunk, 320);
                float pause_s = (si + 1 < segments.size()) ? (base_cut_mute * trailing_pause_scale(seg)) : 0.2f;
                chunk.resize(chunk.size() + (size_t)(pause_s * (float)V.sovits.cfg.sample_rate), 0.0f);
            }

            emitted_tokens = total_tok;
            ++chunk_idx;
            return on_chunk(encode_pcm16_raw(chunk));
        };

        for (int step = 1; step < max_tokens && !eos_hit; ++step) {
            if (kv_pos >= V.t2s.max_seq) break;
            logits = V.t2s.decode_step(tok, audio_pos, kv_pos);
            if (logits.empty()) break;
            ++kv_pos;
            ++audio_pos;
            tok = sample_token(logits, history, sp, V.t2s.cfg.eos_token, step, rng, &argmax_eos);
            if (tok == V.t2s.cfg.eos_token || argmax_eos) {
                eos_hit = true;
                break;
            }
            generated.push_back(tok);
            history.push_back(tok);
            if (is_degenerate_loop(generated)) {
                eos_hit = true;
                break;
            }

            int next_target = (chunk_idx == 0)
                ? std::min(stream_chunk, 8)
                : (chunk_idx == 1 ? std::max(stream_chunk, 24) : std::max(stream_chunk * 2, 48));
            if ((int)generated.size() - emitted_tokens >= next_target) {
                if (!emit_window(false)) return false;
            }
        }
        if (generated.empty()) generated.push_back(0);
        if (!emit_window(true)) return false;
    }
    if (!emitted_any) {
        std::vector<float> sil((size_t)(0.12f * (float)V.sovits.cfg.sample_rate), 0.0f);
        return on_chunk(encode_pcm16_raw(sil));
    }
    return true;
}

// Proper top-level JSON object parser (handles string escaping, \uXXXX -> UTF-8, and never matches keys inside string values)
struct JsonValue {
    enum Type { Null, String, Number, Bool, Other } type = Null;
    std::string str;
    double num = 0.0;
    int64_t i64 = 0;
    bool b = false;
};

void append_utf8(std::string &out, uint32_t cp) {
    if (cp <= 0x7F) {
        out.push_back((char)cp);
    } else if (cp <= 0x7FF) {
        out.push_back((char)(0xC0 | (cp >> 6)));
        out.push_back((char)(0x80 | (cp & 0x3F)));
    } else if (cp <= 0xFFFF) {
        out.push_back((char)(0xE0 | (cp >> 12)));
        out.push_back((char)(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back((char)(0x80 | (cp & 0x3F)));
    } else if (cp <= 0x10FFFF) {
        out.push_back((char)(0xF0 | (cp >> 18)));
        out.push_back((char)(0x80 | ((cp >> 12) & 0x3F)));
        out.push_back((char)(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back((char)(0x80 | (cp & 0x3F)));
    }
}

bool parse_json_string_at(const std::string &s, size_t &i, std::string &out) {
    if (i >= s.size() || s[i] != '"') return false;
    ++i;
    out.clear();
    while (i < s.size()) {
        char c = s[i++];
        if (c == '"') return true;
        if (c == '\\' && i < s.size()) {
            char e = s[i++];
            switch (e) {
                case '"':  out.push_back('"');  break;
                case '\\': out.push_back('\\'); break;
                case '/':  out.push_back('/');  break;
                case 'b':  out.push_back('\b'); break;
                case 'f':  out.push_back('\f'); break;
                case 'n':  out.push_back('\n'); break;
                case 'r':  out.push_back('\r'); break;
                case 't':  out.push_back('\t'); break;
                case 'u': {
                    if (i + 4 <= s.size()) {
                        uint32_t cp = (uint32_t)std::strtoul(s.substr(i, 4).c_str(), nullptr, 16);
                        i += 4;
                        if (cp >= 0xD800 && cp <= 0xDBFF && i + 6 <= s.size() && s[i] == '\\' && s[i + 1] == 'u') {
                            uint32_t low = (uint32_t)std::strtoul(s.substr(i + 2, 4).c_str(), nullptr, 16);
                            if (low >= 0xDC00 && low <= 0xDFFF) {
                                cp = 0x10000 + (((cp - 0xD800) << 10) | (low - 0xDC00));
                                i += 6;
                            }
                        }
                        append_utf8(out, cp);
                    }
                    break;
                }
                default: out.push_back(e); break;
            }
        } else {
            out.push_back(c);
        }
    }
    return false;
}

void skip_json_ws(const std::string &s, size_t &i) {
    while (i < s.size() && std::isspace((unsigned char)s[i])) ++i;
}

void skip_json_nested(const std::string &s, size_t &i) {
    if (i >= s.size()) return;
    char open = s[i];
    if (open != '{' && open != '[') return;
    char close = (open == '{') ? '}' : ']';
    int depth = 0;
    while (i < s.size()) {
        if (s[i] == '"') {
            std::string dummy;
            if (!parse_json_string_at(s, i, dummy)) return;
            continue;
        }
        if (s[i] == open) ++depth;
        else if (s[i] == close) {
            --depth;
            ++i;
            if (depth <= 0) return;
            continue;
        }
        ++i;
    }
}

using JsonObj = std::unordered_map<std::string, JsonValue>;

JsonObj parse_json_object(const std::string &body) {
    JsonObj obj;
    size_t i = 0;
    skip_json_ws(body, i);
    if (i >= body.size() || body[i] != '{') return obj;
    ++i;
    while (i < body.size()) {
        skip_json_ws(body, i);
        if (i >= body.size() || body[i] == '}') break;
        if (body[i] == ',') { ++i; continue; }
        std::string key;
        if (!parse_json_string_at(body, i, key)) break;
        skip_json_ws(body, i);
        if (i >= body.size() || body[i] != ':') break;
        ++i;
        skip_json_ws(body, i);
        if (i >= body.size()) break;

        JsonValue val;
        if (body[i] == '"') {
            val.type = JsonValue::String;
            parse_json_string_at(body, i, val.str);
        } else if (body[i] == '{' || body[i] == '[') {
            val.type = JsonValue::Other;
            skip_json_nested(body, i);
        } else if (body.compare(i, 4, "true") == 0) {
            val.type = JsonValue::Bool; val.b = true; i += 4;
        } else if (body.compare(i, 5, "false") == 0) {
            val.type = JsonValue::Bool; val.b = false; i += 5;
        } else if (body.compare(i, 4, "null") == 0) {
            val.type = JsonValue::Null; i += 4;
        } else {
            char *endp = nullptr;
            double dv = std::strtod(body.c_str() + i, &endp);
            if (endp && endp != body.c_str() + i) {
                val.type = JsonValue::Number;
                val.num = dv;
                val.i64 = std::strtoll(body.c_str() + i, nullptr, 10);
                i = (size_t)(endp - body.c_str());
            } else {
                ++i;
            }
        }
        obj[std::move(key)] = std::move(val);
    }
    return obj;
}

bool json_has_key(const JsonObj &o, const std::string &k) { return o.find(k) != o.end(); }
std::string json_get_string(const JsonObj &o, const std::string &k, const std::string &def = "") {
    auto it = o.find(k);
    return (it != o.end() && it->second.type == JsonValue::String) ? it->second.str : def;
}
float json_get_float(const JsonObj &o, const std::string &k, float def) {
    auto it = o.find(k);
    return (it != o.end() && it->second.type == JsonValue::Number) ? (float)it->second.num : def;
}
int64_t json_get_i64(const JsonObj &o, const std::string &k, int64_t def) {
    auto it = o.find(k);
    return (it != o.end() && it->second.type == JsonValue::Number) ? it->second.i64 : def;
}
int json_get_int(const JsonObj &o, const std::string &k, int def) {
    return (int)json_get_i64(o, k, def);
}
bool json_get_bool(const JsonObj &o, const std::string &k, bool def) {
    auto it = o.find(k);
    return (it != o.end() && it->second.type == JsonValue::Bool) ? it->second.b : def;
}

bool send_all(int fd, const void *data, size_t len) {
    const uint8_t *p = static_cast<const uint8_t *>(data);
    size_t sent = 0;
    while (sent < len) {
        ssize_t n = ::send(fd, p + sent, len - sent, MSG_NOSIGNAL);
        if (n <= 0) return false;
        sent += (size_t)n;
    }
    return true;
}

void send_http(int fd, int code, const char *status, const char *ctype,
               const void *data, size_t len, const std::string &extra_headers = "") {
    std::ostringstream hdr;
    hdr << "HTTP/1.1 " << code << " " << status << "\r\n"
        << "Content-Type: " << ctype << "\r\n"
        << "Content-Length: " << len << "\r\n"
        << "Access-Control-Allow-Origin: *\r\n"
        << "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
        << "Access-Control-Allow-Headers: Content-Type\r\n"
        << "Connection: close\r\n"
        << extra_headers << "\r\n";
    std::string h = hdr.str();
    if (!send_all(fd, h.data(), h.size())) return;
    if (len > 0) (void)send_all(fd, data, len);
}

std::string json_escape(const std::string &s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        if (c == '"') out += "\\\"";
        else if (c == '\\') out += "\\\\";
        else if (c == '\n') out += "\\n";
        else if (c == '\r') out += "\\r";
        else if (c == '\t') out += "\\t";
        else if (c >= 0x20) out.push_back((char)c);
    }
    return out;
}

bool send_chunk(int fd, const void *data, size_t len) {
    if (len == 0) return true;
    std::ostringstream sz;
    sz << std::hex << len << "\r\n";
    std::string s = sz.str();
    if (!send_all(fd, s.data(), s.size())) return false;
    if (!send_all(fd, data, len)) return false;
    return send_all(fd, "\r\n", 2);
}

std::vector<std::string> split_char(const std::string &s, char sep) {
    std::vector<std::string> out;
    std::stringstream ss(s);
    std::string item;
    while (std::getline(ss, item, sep)) out.push_back(item);
    return out;
}

} // namespace

int main(int argc, char **argv) {
    std::vector<std::string> voice_specs;
    std::vector<std::string> ref_profile_specs;
    std::string g2p_path, g2p_gru_path, g2p_custom_path;
    std::string text_cli, voice_cli, emotion_cli, out_wav;
    std::string host = "127.0.0.1";
    int port = 0;
    std::string device_mode = "auto"; // auto | cuda | gpu | cpu | hybrid (T2S=CPU, SoVITS=CUDA)
    std::string t2s_dev_arg;
    std::string sovits_dev_arg;
    int hw_threads = (int)std::thread::hardware_concurrency();
    int threads = std::max(2, std::min(8, hw_threads > 0 ? hw_threads / 2 : 4));
    int max_seq = 1024;
    int max_tokens = 400;
    size_t cache_size = 64;
    float speed_override = -1.0f;
    float noise_scale = 0.5f;
    float target_rms = 0.105f;
    uint32_t seed = 1234;
    bool greedy = false;
    bool cut_text = true;
    bool do_warmup = false;

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if      (a == "--voice" && i + 1 < argc)       voice_specs.push_back(argv[++i]);
        else if (a == "--ref-profile" && i + 1 < argc) ref_profile_specs.push_back(argv[++i]);
        else if (a == "--g2p" && i + 1 < argc)         g2p_path = argv[++i];
        else if (a == "--g2p-gru" && i + 1 < argc)     g2p_gru_path = argv[++i];
        else if (a == "--g2p-custom" && i + 1 < argc)  g2p_custom_path = argv[++i];
        else if (a == "--target-rms" && i + 1 < argc)  target_rms = std::strtof(argv[++i], nullptr);
        else if (a == "--text" && i + 1 < argc)        text_cli = argv[++i];
        else if (a == "--use-voice" && i + 1 < argc)   voice_cli = argv[++i];
        else if (a == "--emotion" && i + 1 < argc)     emotion_cli = argv[++i];
        else if (a == "--out-wav" && i + 1 < argc)     out_wav = argv[++i];
        else if (a == "--host" && i + 1 < argc)        host = argv[++i];
        else if (a == "--port" && i + 1 < argc)        port = std::atoi(argv[++i]);
        else if (a == "--max-tokens" && i + 1 < argc)  max_tokens = std::atoi(argv[++i]);
        else if (a == "--speed" && i + 1 < argc)       speed_override = std::strtof(argv[++i], nullptr);
        else if (a == "--noise-scale" && i + 1 < argc) noise_scale = std::strtof(argv[++i], nullptr);
        else if (a == "--seed" && i + 1 < argc)        seed = (uint32_t)std::strtoul(argv[++i], nullptr, 10);
        else if (a == "--greedy")                      greedy = true;
        else if (a == "--no-cut")                      cut_text = false;
        else if (a == "--warmup")                      do_warmup = true;
        else if (a == "--cpu")                         device_mode = "cpu";
        else if (a == "--gpu" || a == "--cuda")        device_mode = "cuda";
        else if (a == "--hybrid")                      device_mode = "hybrid";
        else if (a == "--device" && i + 1 < argc)      device_mode = argv[++i];
        else if (a == "--t2s-device" && i + 1 < argc)  t2s_dev_arg = argv[++i];
        else if (a == "--sovits-device" && i + 1 < argc) sovits_dev_arg = argv[++i];
        else if (a == "--max-seq" && i + 1 < argc)     max_seq = std::max(256, std::min(2048, std::atoi(argv[++i])));
        else if (a == "--threads" && i + 1 < argc)     threads = std::max(1, std::atoi(argv[++i]));
        else if (a == "--cache-size" && i + 1 < argc)  cache_size = (size_t)std::max(0, std::atoi(argv[++i]));
    }

    if (voice_specs.empty()) {
        std::cerr << "Usage:\n"
                  << "  starlight_tts_ggml --voice name:t2s.gguf:sovits.gguf:ref.bin:ge.bin[:ref_text] \\\n"
                  << "    [--ref-profile voice:emotion:ref.bin:ge.bin[:ref_text]] \\\n"
                  << "    [--g2p en_g2p.bin] [--g2p-gru en_g2p_gru.bin] [--warmup] \\\n"
                  << "    [--text \"Hello\" --out-wav out.wav | --port 9880] [--cpu]\n";
        return 1;
    }

    gsv2::EnG2P g2p;
    if (!g2p_path.empty()) {
        if (!g2p.load(g2p_path)) {
            std::cerr << "WARN: failed to load G2P lexicon " << g2p_path << ", using OOV rules\n";
        } else {
            std::cerr << "[starlight_tts_ggml] Loaded G2P lexicon: " << g2p.vocab_size() << " words\n";
        }
    }
    if (!g2p_custom_path.empty()) {
        if (!g2p.load_custom(g2p_custom_path)) {
            std::cerr << "WARN: failed to load custom G2P dict " << g2p_custom_path << "\n";
        } else {
            std::cerr << "[starlight_tts_ggml] Loaded custom G2P dict: " << g2p_custom_path << "\n";
        }
    }
    if (!g2p_gru_path.empty()) {
        if (!g2p.load_gru(g2p_gru_path)) {
            std::cerr << "WARN: failed to load G2P GRU " << g2p_gru_path << "\n";
        } else {
            std::cerr << "[starlight_tts_ggml] Loaded neural OOV G2P GRU (" << g2p_gru_path
                      << ", " << g2p.gru_emb_dim() << "/" << g2p.gru_hid_dim() << ")\n";
        }
    }

    auto load_ref_profile = [&](const VoiceSlot &slot, const std::string &emo,
                                const std::string &ref_p, const std::string &ge_p,
                                const std::string &ref_txt, RefProfile &out_prof) -> bool {
        out_prof.emotion = emo;
        if (ref_p != "-" && !ref_p.empty()) {
            if (!load_prompt_from_ref_cache(ref_p, out_prof.prompt_semantic)) {
                std::cerr << "ERROR: cannot load ref.bin: " << ref_p << "\n";
                return false;
            }
        } else {
            out_prof.prompt_semantic = {5, 19, 42};
        }
        out_prof.ge.assign(slot.sovits.cfg.gin_channels, 0.0f);
        out_prof.ge512.assign(slot.sovits.cfg.mrte_hidden, 0.0f);
        if (ge_p != "-" && !ge_p.empty()) {
            if (!sovits_ns::read_sge1(ge_p, out_prof.ge, out_prof.ge512)) {
                std::cerr << "ERROR: cannot load ge.bin: " << ge_p << "\n";
                return false;
            }
        }
        if (!ref_txt.empty()) {
            out_prof.ref_phones = g2p.text_to_phones(ref_txt);
        }
        return true;
    };

    // Resolve dual-mode / hybrid backend placement
    bool want_t2s_cuda = true;
    bool want_sovits_cuda = true;
    if (device_mode == "cpu") {
        want_t2s_cuda = false;
        want_sovits_cuda = false;
    } else if (device_mode == "hybrid") {
        // Hybrid low-VRAM mode: T2S on CPU, heavy HiFi-GAN SoVITS on CUDA (~180-220 MiB VRAM!)
        want_t2s_cuda = false;
        want_sovits_cuda = true;
    } else if (device_mode == "cuda" || device_mode == "gpu" || device_mode == "auto") {
        want_t2s_cuda = true;
        want_sovits_cuda = true;
    }
    if (!t2s_dev_arg.empty())    want_t2s_cuda    = (t2s_dev_arg == "cuda" || t2s_dev_arg == "gpu");
    if (!sovits_dev_arg.empty()) want_sovits_cuda = (sovits_dev_arg == "cuda" || sovits_dev_arg == "gpu");

    // Shared backend & graph allocator pool (1 CUDA context + 1 CUDA gallocr total -> saves ~80-120 MiB VRAM!)
    struct SharedPool {
        ggml_backend_t cuda_be = nullptr;
        ggml_gallocr_t cuda_allocr = nullptr;
        ggml_backend_t cpu_be = nullptr;
        ggml_gallocr_t cpu_allocr = nullptr;

        ggml_backend_t get_cuda() {
#ifdef GGML_USE_CUDA
            if (!cuda_be) {
                cuda_be = ggml_backend_cuda_init(0);
                if (cuda_be) {
                    cuda_allocr = ggml_gallocr_new(ggml_backend_get_default_buffer_type(cuda_be));
                }
            }
#endif
            return cuda_be;
        }
        ggml_backend_t get_cpu(int n_threads) {
            if (!cpu_be) {
                cpu_be = ggml_backend_cpu_init();
                if (cpu_be) {
                    ggml_backend_cpu_set_n_threads(cpu_be, n_threads);
                    cpu_allocr = ggml_gallocr_new(ggml_backend_get_default_buffer_type(cpu_be));
                }
            }
            return cpu_be;
        }
        ~SharedPool() {
            if (cuda_allocr) ggml_gallocr_free(cuda_allocr);
            if (cpu_allocr)  ggml_gallocr_free(cpu_allocr);
            if (cuda_be)     ggml_backend_free(cuda_be);
            if (cpu_be)      ggml_backend_free(cpu_be);
        }
    } pool;

    ggml_backend_t t2s_be = want_t2s_cuda ? pool.get_cuda() : nullptr;
    bool t2s_is_cuda = (t2s_be != nullptr);
    if (!t2s_be) t2s_be = pool.get_cpu(threads);
    ggml_gallocr_t t2s_allocr = t2s_is_cuda ? pool.cuda_allocr : pool.cpu_allocr;

    ggml_backend_t sv_be = want_sovits_cuda ? pool.get_cuda() : nullptr;
    bool sv_is_cuda = (sv_be != nullptr);
    if (!sv_be) sv_be = pool.get_cpu(threads);
    ggml_gallocr_t sv_allocr = sv_is_cuda ? pool.cuda_allocr : pool.cpu_allocr;

    std::string active_mode = (t2s_is_cuda && sv_is_cuda) ? "cuda"
                            : (!t2s_is_cuda && !sv_is_cuda) ? "cpu"
                            : "hybrid";
    std::cerr << "[starlight_tts_ggml] Engine v9.4 mode=" << active_mode
              << " (T2S=" << (t2s_is_cuda ? "cuda" : "cpu")
              << ", SoVITS=" << (sv_is_cuda ? "cuda" : "cpu")
              << ", max_seq=" << max_seq
              << ", threads=" << threads << ")\n";

    std::unordered_map<std::string, std::unique_ptr<VoiceSlot>> voices;
    std::string default_voice;

    for (const auto &spec : voice_specs) {
        auto parts = split_char(spec, ':');
        if (parts.size() < 5) {
            std::cerr << "ERROR: --voice expects name:t2s.gguf:sovits.gguf:ref.bin:ge.bin[:ref_text]\n";
            return 1;
        }
        auto slot = std::make_unique<VoiceSlot>();
        slot->name = parts[0];
        auto t0 = std::chrono::steady_clock::now();
        if (!slot->t2s.load(parts[1], t2s_is_cuda, threads, max_seq, t2s_be, t2s_is_cuda, t2s_allocr)) return 1;
        if (!slot->sovits.load(parts[2], sv_is_cuda, threads, sv_be, sv_is_cuda, sv_allocr)) return 1;

        RefProfile def_prof;
        std::string rtxt;
        for (size_t pi = 5; pi < parts.size(); ++pi) {
            if (pi > 5) rtxt.push_back(':');
            rtxt += parts[pi];
        }
        if (!load_ref_profile(*slot, "default", parts[3], parts[4], rtxt, def_prof)) return 1;
        slot->profiles["default"] = std::move(def_prof);

        if (slot->name == "hu_tao" || slot->name == "zero_two" || slot->name == "mi") {
            slot->default_sp.top_k = 5;
            slot->default_sp.top_p = 0.9f;
            slot->default_sp.temperature = 0.9f;
            slot->default_sp.repetition_penalty = 1.2f;
            slot->default_speed = 1.15f;
        } else {
            slot->default_sp.top_k = 8;
            slot->default_sp.top_p = 0.9f;
            slot->default_sp.temperature = 0.9f;
            slot->default_sp.repetition_penalty = 1.2f;
            slot->default_speed = 1.0f;
        }

        double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
        std::cerr << "[starlight_tts_ggml] Loaded voice '" << slot->name << "' in " << ms << " ms\n";
        if (default_voice.empty()) default_voice = slot->name;
        voices[slot->name] = std::move(slot);
    }

    // Attach optional multi-emotion reference profiles
    for (const auto &pspec : ref_profile_specs) {
        auto parts = split_char(pspec, ':');
        if (parts.size() < 4) {
            std::cerr << "ERROR: --ref-profile expects voice:emotion:ref.bin:ge.bin[:ref_text]\n";
            return 1;
        }
        auto vit = voices.find(parts[0]);
        if (vit == voices.end()) {
            std::cerr << "ERROR: --ref-profile unknown voice: " << parts[0] << "\n";
            return 1;
        }
        RefProfile prof;
        std::string rtxt;
        for (size_t pi = 4; pi < parts.size(); ++pi) {
            if (pi > 4) rtxt.push_back(':');
            rtxt += parts[pi];
        }
        if (!load_ref_profile(*vit->second, parts[1], parts[2], parts[3], rtxt, prof)) return 1;
        vit->second->profiles[parts[1]] = std::move(prof);
        std::cerr << "[starlight_tts_ggml] Attached profile '" << parts[0] << ":" << parts[1] << "'\n";
    }

    auto resolve_voice = [&](const std::string &req) -> VoiceSlot * {
        std::string key = req.empty() ? default_voice : req;
        if (key == "moonlight" && voices.count("qiqi")) key = "qiqi";
        if ((key == "hutao" || key == "hu_tao" || key == "mi") && voices.count("zero_two")) key = "zero_two";
        if ((key == "zero_two" || key == "hutao" || key == "mi") && voices.count("hu_tao")) key = "hu_tao";
        auto it = voices.find(key);
        return (it != voices.end()) ? it->second.get() : voices[default_voice].get();
    };

    if (do_warmup) {
        for (auto &kv : voices) {
            kv.second->t2s.warmup_buckets();
            SampleParams sp = kv.second->default_sp;
            sp.seed = 42;
            auto wr = synthesize_utterance(*kv.second, kv.second->get_profile("default"),
                                           g2p, "Ready.", sp, kv.second->default_speed,
                                           kv.second->default_noise_scale, 24, false, true);
            std::cerr << "[starlight_tts_ggml] Warmed up '" << kv.first << "' (all KV buckets) in "
                      << (wr.t2s_ms + wr.sovits_ms) << " ms\n";
        }
    }

    // Mode 1: One-shot CLI synthesis
    if (!text_cli.empty()) {
        VoiceSlot *V = resolve_voice(voice_cli);
        const RefProfile &P = V->get_profile(emotion_cli);
        SampleParams sp = V->default_sp;
        sp.seed = seed;
        sp.greedy = greedy;
        float spd = (speed_override > 0.0f) ? speed_override : V->default_speed;
        auto res = synthesize_utterance(*V, P, g2p, text_cli, sp, spd, noise_scale, max_tokens, cut_text, false, target_rms);
        if (!res.ok) {
            std::cerr << "ERROR: " << res.error << "\n";
            return 1;
        }
        if (!out_wav.empty()) {
            std::ofstream f(out_wav, std::ios::binary);
            f.write(reinterpret_cast<const char *>(res.out_bytes.data()), (std::streamsize)res.out_bytes.size());
        }
        std::cout << "{\"voice\":\"" << V->name << "\""
                  << ",\"emotion\":\"" << P.emotion << "\""
                  << ",\"t2s_ms\":" << res.t2s_ms
                  << ",\"sovits_ms\":" << res.sovits_ms
                  << ",\"total_ms\":" << (res.t2s_ms + res.sovits_ms)
                  << ",\"tokens\":" << res.n_tokens
                  << ",\"segments\":" << res.n_segments
                  << ",\"audio_s\":" << res.audio_s
                  << ",\"rtf\":" << res.rtf
                  << ",\"wav_bytes\":" << res.out_bytes.size() << "}\n";
        return 0;
    }

    // Mode 2: Built-in POSIX HTTP/1.1 Server (:9880)
    if (port <= 0) port = 9880;
    struct sigaction sa{}; sa.sa_handler = handle_sig; sigemptyset(&sa.sa_mask); sa.sa_flags = 0;
    sigaction(SIGINT, &sa, nullptr); sigaction(SIGTERM, &sa, nullptr);
    std::signal(SIGPIPE, SIG_IGN);

    int srv = ::socket(AF_INET, SOCK_STREAM, 0);
    int opt = 1;
    ::setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)port);
    ::inet_pton(AF_INET, host.c_str(), &addr.sin_addr);
    if (::bind(srv, (sockaddr *)&addr, sizeof(addr)) < 0 || ::listen(srv, 16) < 0) {
        std::cerr << "ERROR: failed to bind " << host << ":" << port << "\n";
        return 1;
    }
    std::cerr << "[starlight_tts_ggml] HTTP v9.4 server listening on http://" << host << ":" << port << "\n";

    std::mutex gpu_mu;
    std::mutex meta_mu;
    const auto server_start = std::chrono::steady_clock::now();
    std::atomic<uint64_t> req_count{0};
    std::atomic<int> active_conns{0};
    std::atomic<uint64_t> cache_hits{0};
    std::atomic<uint64_t> cache_misses{0};
    std::atomic<uint64_t> synth_count{0};
    double total_t2s_ms = 0.0;
    double total_sovits_ms = 0.0;
    double total_audio_s = 0.0;
    PhraseLruCache phrase_cache;
    phrase_cache.cap = cache_size;

    auto apply_task_preset = [](const JsonObj &jb, SampleParams &sp, float &spd, float &ns, int &schunk, bool &do_cut) {
        std::string task = json_get_string(jb, "task", json_get_string(jb, "preset"));
        for (char &ch : task) ch = (char)std::tolower((unsigned char)ch);
        if (task == "fast" || task == "realtime") {
            if (!json_has_key(jb, "speed"))        spd = std::min(1.35f, spd * 1.08f);
            if (!json_has_key(jb, "top_k"))        sp.top_k = 5;
            if (!json_has_key(jb, "temperature"))  sp.temperature = 0.75f;
            if (!json_has_key(jb, "stream_chunk")) schunk = 8;
        } else if (task == "narration" || task == "audiobook") {
            if (!json_has_key(jb, "speed"))        spd = std::max(0.75f, spd * 0.95f);
            if (!json_has_key(jb, "temperature"))  sp.temperature = 0.85f;
            if (!json_has_key(jb, "top_p"))        sp.top_p = 0.92f;
            if (!json_has_key(jb, "cut_text"))     do_cut = true;
        } else if (task == "news" || task == "technical") {
            if (!json_has_key(jb, "speed"))              spd = 1.0f;
            if (!json_has_key(jb, "top_k"))              sp.top_k = 5;
            if (!json_has_key(jb, "temperature"))        sp.temperature = 0.65f;
            if (!json_has_key(jb, "repetition_penalty")) sp.repetition_penalty = 1.25f;
        } else if (task == "expressive" || task == "story") {
            if (!json_has_key(jb, "top_k"))       sp.top_k = 12;
            if (!json_has_key(jb, "temperature")) sp.temperature = 1.05f;
            if (!json_has_key(jb, "top_p"))       sp.top_p = 0.95f;
            if (!json_has_key(jb, "noise_scale")) ns = 0.6f;
        }
    };

    auto handle_client = [&](int cli) {
        int nodelay = 1;
        ::setsockopt(cli, IPPROTO_TCP, TCP_NODELAY, &nodelay, sizeof(nodelay));
        timeval rtv{10, 0}, stv{30, 0};
        ::setsockopt(cli, SOL_SOCKET, SO_RCVTIMEO, &rtv, sizeof(rtv));
        ::setsockopt(cli, SOL_SOCKET, SO_SNDTIMEO, &stv, sizeof(stv));

        std::string req;
        char buf[4096];
        size_t content_len = 0;
        size_t hdr_end = std::string::npos;
        while (req.size() < 4 * 1024 * 1024) {
            ssize_t n = ::recv(cli, buf, sizeof(buf), 0);
            if (n <= 0) break;
            req.append(buf, (size_t)n);
            if (hdr_end == std::string::npos) {
                hdr_end = req.find("\r\n\r\n");
                if (hdr_end != std::string::npos) {
                    std::string hdrs = req.substr(0, hdr_end);
                    std::string low = hdrs;
                    for (char &ch : low) ch = (char)std::tolower((unsigned char)ch);
                    size_t cl = low.find("\r\ncontent-length:");
                    if (cl != std::string::npos) {
                        content_len = (size_t)std::strtoul(hdrs.c_str() + cl + 17, nullptr, 10);
                    }
                    if (low.find("\r\nexpect: 100-continue") != std::string::npos) {
                        (void)send_all(cli, "HTTP/1.1 100 Continue\r\n\r\n", 25);
                    }
                }
            }
            if (hdr_end != std::string::npos && req.size() >= hdr_end + 4 + content_len) break;
        }

        std::istringstream rl(req);
        std::string method, path;
        rl >> method >> path;
        size_t qpos = path.find('?');
        if (qpos != std::string::npos) path.resize(qpos);
        std::string body = (hdr_end != std::string::npos) ? req.substr(hdr_end + 4, content_len) : "";
        JsonObj jbody = parse_json_object(body);

        if (method == "OPTIONS") {
            send_http(cli, 204, "No Content", "text/plain", "", 0);
        } else if (method == "GET" && path == "/") {
            std::string desc = "{\"engine\":\"starlight-gsv2-ggml\",\"version\":\"v9.4\",\"endpoints\":[\"GET /health\",\"GET /voices\",\"GET /metrics\",\"GET /playing\",\"POST /synthesize\",\"POST /synthesize_stream\",\"POST /v1/audio/speech\",\"POST /g2p\",\"POST /voices/load\",\"POST /voices/unload\",\"POST /warmup\",\"POST /cache/clear\"],\"tasks\":[\"chat\",\"fast\",\"narration\",\"news\",\"expressive\"]}";
            send_http(cli, 200, "OK", "application/json", desc.data(), desc.size());
        } else if (method == "GET" && path == "/health") {
            std::string vlist;
            {
                std::lock_guard<std::mutex> mlk(meta_mu);
                bool first = true;
                for (const auto &kv : voices) {
                    if (!first) vlist += ",";
                    vlist += "\"" + kv.first + "\"";
                    first = false;
                }
            }
            std::ostringstream js;
            js << "{\"ok\":true,\"ready\":true,\"status\":\"ok\",\"engine\":\"starlight-gsv2-ggml\",\"version\":\"v9.4\""
               << ",\"backend\":\"" << active_mode << "\""
               << ",\"mode\":\"" << active_mode << "\""
               << ",\"t2s_backend\":\"" << (t2s_is_cuda ? "cuda" : "cpu") << "\""
               << ",\"sovits_backend\":\"" << (sv_is_cuda ? "cuda" : "cpu") << "\""
               << ",\"max_seq\":" << max_seq
               << ",\"threads\":" << threads
               << ",\"sample_rate\":32000"
               << ",\"g2p_gru\":" << (g2p.has_gru() ? "true" : "false")
               << ",\"g2p_gru_dims\":[" << g2p.gru_emb_dim() << "," << g2p.gru_hid_dim() << "]"
               << ",\"requests\":" << req_count.load()
               << ",\"voices\":[" << vlist << "]"
               << ",\"voices_loaded\":[" << vlist << "]}";
            std::string s = js.str();
            send_http(cli, 200, "OK", "application/json", s.data(), s.size());
        } else if (method == "GET" && path == "/voices") {
            std::lock_guard<std::mutex> mlk(meta_mu);
            std::ostringstream js;
            js << "{\"default\":\"" << default_voice << "\",\"sample_rate\":32000,\"voices\":[";
            bool first = true;
            for (const auto &kv : voices) {
                if (!first) js << ",";
                js << "{\"name\":\"" << kv.first << "\",\"speed\":" << kv.second->default_speed
                   << ",\"top_k\":" << kv.second->default_sp.top_k << ",\"emotions\":[";
                bool ef = true;
                for (const auto &pkv : kv.second->profiles) {
                    if (!ef) js << ",";
                    js << "\"" << pkv.first << "\"";
                    ef = false;
                }
                js << "]}";
                first = false;
            }
            js << "]}";
            std::string s = js.str();
            send_http(cli, 200, "OK", "application/json", s.data(), s.size());
        } else if (method == "GET" && path == "/metrics") {
            double uptime_s = std::chrono::duration<double>(std::chrono::steady_clock::now() - server_start).count();
            uint64_t sc = synth_count.load();
            double t2s_tot = 0.0, sv_tot = 0.0, aud_tot = 0.0;
            size_t csz = 0;
            {
                std::lock_guard<std::mutex> mlk(meta_mu);
                t2s_tot = total_t2s_ms; sv_tot = total_sovits_ms; aud_tot = total_audio_s;
                csz = phrase_cache.size();
            }
            double avg_t2s = sc ? (t2s_tot / (double)sc) : 0.0;
            double avg_sv  = sc ? (sv_tot / (double)sc) : 0.0;
            double avg_rtf = (aud_tot > 1e-6) ? ((t2s_tot + sv_tot) / 1000.0 / aud_tot) : 0.0;
            std::ostringstream js;
            js << "{\"version\":\"v9.4\",\"uptime_s\":" << uptime_s
               << ",\"requests\":" << req_count.load()
               << ",\"synth_count\":" << sc
               << ",\"cache_entries\":" << csz
               << ",\"cache_hits\":" << cache_hits.load()
               << ",\"cache_misses\":" << cache_misses.load()
               << ",\"avg_t2s_ms\":" << avg_t2s
               << ",\"avg_sovits_ms\":" << avg_sv
               << ",\"avg_rtf\":" << avg_rtf
               << ",\"total_audio_s\":" << aud_tot << "}";
            std::string s = js.str();
            send_http(cli, 200, "OK", "application/json", s.data(), s.size());
        } else if (method == "POST" && path == "/voices/load") {
            std::string vname = json_get_string(jbody, "name");
            std::string vt2s  = json_get_string(jbody, "t2s");
            std::string vsov  = json_get_string(jbody, "sovits");
            std::string vref  = json_get_string(jbody, "ref");
            std::string vge   = json_get_string(jbody, "ge");
            std::string vrtxt = json_get_string(jbody, "ref_text");
            if (vname.empty() || vt2s.empty() || vsov.empty() || vref.empty() || vge.empty()) {
                std::string err = "{\"error\":\"missing name/t2s/sovits/ref/ge\"}";
                send_http(cli, 400, "Bad Request", "application/json", err.data(), err.size());
            } else {
                std::lock_guard<std::mutex> lk(gpu_mu);
                auto t0 = std::chrono::steady_clock::now();
                auto slot = std::make_unique<VoiceSlot>();
                slot->name = vname;
                bool ok = slot->t2s.load(vt2s, t2s_is_cuda, threads, max_seq, t2s_be, t2s_is_cuda, t2s_allocr) &&
                          slot->sovits.load(vsov, sv_is_cuda, threads, sv_be, sv_is_cuda, sv_allocr);
                RefProfile def_prof;
                if (ok) ok = load_ref_profile(*slot, "default", vref, vge, vrtxt, def_prof);
                if (!ok) {
                    std::string err = "{\"error\":\"failed to load voice assets\"}";
                    send_http(cli, 500, "Internal Server Error", "application/json", err.data(), err.size());
                } else {
                    slot->profiles["default"] = std::move(def_prof);
                    slot->default_sp.top_k = 8;
                    slot->default_sp.top_p = 0.9f;
                    slot->default_sp.temperature = 0.9f;
                    slot->default_sp.repetition_penalty = 1.2f;
                    slot->default_speed = std::max(0.5f, std::min(2.0f, json_get_float(jbody, "speed", 1.0f)));
                    {
                        std::lock_guard<std::mutex> mlk(meta_mu);
                        voices[vname] = std::move(slot);
                        phrase_cache.clear();
                    }
                    double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
                    std::ostringstream js;
                    js << "{\"status\":\"ok\",\"voice\":\"" << json_escape(vname) << "\",\"load_ms\":" << ms << "}";
                    std::string s = js.str();
                    send_http(cli, 200, "OK", "application/json", s.data(), s.size());
                }
            }
        } else if (method == "GET" && path == "/voice-state") {
            std::lock_guard<std::mutex> mlk(meta_mu);
            std::ostringstream js;
            js << "{\"ok\":true,\"enabled\":{";
            bool first = true;
            for (const auto &kv : voices) {
                if (!first) js << ",";
                js << "\"" << kv.first << "\":true";
                first = false;
            }
            js << "}}";
            std::string s = js.str();
            send_http(cli, 200, "OK", "application/json", s.data(), s.size());
        } else if (method == "POST" && (path == "/voice/enable" || path == "/voice/disable")) {
            std::lock_guard<std::mutex> mlk(meta_mu);
            std::ostringstream js;
            js << "{\"ok\":true,\"enabled\":{";
            bool first = true;
            for (const auto &kv : voices) {
                if (!first) js << ",";
                js << "\"" << kv.first << "\":true";
                first = false;
            }
            js << "}}";
            std::string s = js.str();
            send_http(cli, 200, "OK", "application/json", s.data(), s.size());
        } else if (method == "POST" && path == "/stop") {
            std::string s = "{\"ok\":true,\"status\":\"ok\"}";
            send_http(cli, 200, "OK", "application/json", s.data(), s.size());
        } else if (method == "POST" && path == "/evict") {
            std::string s = "{\"ok\":true,\"status\":\"ok\",\"evicted\":[],\"note\":\"native ggml resident footprint <1.5GB\"}";
            send_http(cli, 200, "OK", "application/json", s.data(), s.size());
        } else if (method == "POST" && path == "/voices/unload") {
            std::string vname = json_get_string(jbody, "name");
            if (vname.empty()) {
                std::string err = "{\"error\":\"missing name\"}";
                send_http(cli, 400, "Bad Request", "application/json", err.data(), err.size());
            } else {
                std::lock_guard<std::mutex> lk(gpu_mu);
                std::lock_guard<std::mutex> mlk(meta_mu);
                if (vname == default_voice) {
                    std::string err = "{\"error\":\"cannot unload default voice\"}";
                    send_http(cli, 400, "Bad Request", "application/json", err.data(), err.size());
                } else if (voices.erase(vname) > 0) {
                    phrase_cache.clear();
                    std::string ok = "{\"status\":\"ok\",\"unloaded\":\"" + json_escape(vname) + "\"}";
                    send_http(cli, 200, "OK", "application/json", ok.data(), ok.size());
                } else {
                    std::string err = "{\"error\":\"voice not found\"}";
                    send_http(cli, 404, "Not Found", "application/json", err.data(), err.size());
                }
            }
        } else if (method == "GET" && path == "/playing") {
            int act = g_active_synth.load();
            std::ostringstream js;
            size_t csz = 0;
            { std::lock_guard<std::mutex> mlk(meta_mu); csz = phrase_cache.size(); }
            js << "{\"playing\":" << (act > 0 ? "true" : "false")
               << ",\"active_requests\":" << act
               << ",\"cache_entries\":" << csz << "}";
            std::string s = js.str();
            send_http(cli, 200, "OK", "application/json", s.data(), s.size());
        } else if (method == "POST" && path == "/cache/clear") {
            std::lock_guard<std::mutex> mlk(meta_mu);
            phrase_cache.clear();
            std::string ok = "{\"status\":\"ok\",\"cache_entries\":0}";
            send_http(cli, 200, "OK", "application/json", ok.data(), ok.size());
        } else if (method == "POST" && path == "/warmup") {
            std::lock_guard<std::mutex> lk(gpu_mu);
            VoiceSlot *V = resolve_voice(json_get_string(jbody, "voice"));
            const RefProfile &P = V->get_profile(json_get_string(jbody, "emotion"));
            SampleParams sp = V->default_sp;
            sp.seed = 42;
            auto res = synthesize_utterance(*V, P, g2p, "Ready.", sp, V->default_speed, V->default_noise_scale, 24, false, true);
            std::ostringstream js;
            js << "{\"status\":\"" << (res.ok ? "ok" : "error")
               << "\",\"voice\":\"" << V->name
               << "\",\"emotion\":\"" << P.emotion
               << "\",\"warmup_ms\":" << (res.t2s_ms + res.sovits_ms) << "}";
            std::string s = js.str();
            send_http(cli, res.ok ? 200 : 500, res.ok ? "OK" : "Internal Server Error", "application/json", s.data(), s.size());
        } else if (method == "POST" && path == "/g2p") {
            std::string txt = json_get_string(jbody, "text");
            if (txt.empty()) {
                std::string err = "{\"error\":\"missing text\"}";
                send_http(cli, 400, "Bad Request", "application/json", err.data(), err.size());
            } else {
                std::string norm = gsv2::EnG2P::normalize_text(txt);
                auto segs = cut_text_segments(txt, 10.0);
                auto pids = g2p.text_to_phones(txt);
                std::ostringstream js;
                js << "{\"normalized\":\"" << json_escape(norm) << "\""
                   << ",\"segments\":[";
                for (size_t i = 0; i < segs.size(); ++i) {
                    if (i > 0) js << ",";
                    js << "\"" << json_escape(segs[i]) << "\"";
                }
                js << "],\"phone_count\":" << pids.size() << ",\"phone_ids\":[";
                for (size_t i = 0; i < pids.size(); ++i) {
                    if (i > 0) js << ",";
                    js << pids[i];
                }
                static const std::unordered_map<int32_t, std::string> id2sym = []() {
                    std::unordered_map<int32_t, std::string> rev;
                    for (const auto &kv : gsv2::symbol_to_id()) rev[kv.second] = kv.first;
                    return rev;
                }();
                js << "],\"phones\":[";
                for (size_t i = 0; i < pids.size(); ++i) {
                    if (i > 0) js << ",";
                    auto it = id2sym.find(pids[i]);
                    const std::string sn = (it != id2sym.end()) ? it->second : "?";
                    js << "\"" << json_escape(sn) << "\"";
                }
                js << "]}";
                std::string s = js.str();
                send_http(cli, 200, "OK", "application/json", s.data(), s.size());
            }
        } else if (method == "POST" && (path == "/synthesize_stream" ||
                   ((path == "/synthesize" || path == "/say" || path == "/tts" || path == "/v1/audio/speech") && json_get_bool(jbody, "stream", false)))) {
            std::string txt = json_get_string(jbody, "text", json_get_string(jbody, "input"));
            if (txt.empty()) {
                std::string err = "{\"error\":\"missing text\"}";
                send_http(cli, 400, "Bad Request", "application/json", err.data(), err.size());
            } else {
                std::lock_guard<std::mutex> lk(gpu_mu);
                ++req_count;
                VoiceSlot *V = resolve_voice(json_get_string(jbody, "voice"));
                std::string emo = json_get_string(jbody, "emotion", json_get_string(jbody, "style"));
                const RefProfile &P = V->get_profile(emo);
                SampleParams sp = V->default_sp;
                sp.top_k              = std::max(1, json_get_int(jbody, "top_k", sp.top_k));
                sp.top_p              = std::max(0.01f, std::min(1.0f, json_get_float(jbody, "top_p", sp.top_p)));
                sp.temperature        = std::max(0.01f, std::min(5.0f, json_get_float(jbody, "temperature", sp.temperature)));
                sp.repetition_penalty = std::max(1.0f, std::min(5.0f, json_get_float(jbody, "repetition_penalty", sp.repetition_penalty)));
                sp.seed               = json_has_key(jbody, "seed")
                                            ? (uint32_t)json_get_i64(jbody, "seed", (int64_t)seed)
                                            : std::random_device{}();
                float spd             = std::max(0.25f, std::min(4.0f, json_get_float(jbody, "speed", V->default_speed)));
                float ns              = std::max(0.0f, std::min(2.0f, json_get_float(jbody, "noise_scale", V->default_noise_scale)));
                int mt                = std::max(1, std::min(1500, json_get_int(jbody, "max_tokens", max_tokens)));
                int schunk            = std::max(8, json_get_int(jbody, "stream_chunk", 16));
                int ov_tok            = std::max(2, json_get_int(jbody, "overlap_len", 5));
                bool do_cut           = json_get_bool(jbody, "cut_text", cut_text);
                apply_task_preset(jbody, sp, spd, ns, schunk, do_cut);

                std::ostringstream hdr;
                hdr << "HTTP/1.1 200 OK\r\n"
                    << "Content-Type: audio/pcm; rate=" << V->sovits.cfg.sample_rate
                    << "; channels=1; format=s16le\r\n"
                    << "Transfer-Encoding: chunked\r\n"
                    << "Access-Control-Allow-Origin: *\r\n"
                    << "X-Sample-Rate: " << V->sovits.cfg.sample_rate << "\r\n"
                    << "X-Voice: " << V->name << "\r\n"
                    << "X-Emotion: " << P.emotion << "\r\n"
                    << "Connection: close\r\n\r\n";
                std::string h = hdr.str();
                if (send_all(cli, h.data(), h.size())) {
                    g_active_synth.fetch_add(1);
                    (void)synthesize_stream(*V, P, g2p, txt, sp, spd, ns, mt, schunk, ov_tok, do_cut,
                                            [&](const std::vector<uint8_t> &pcm_chunk) -> bool {
                                                return send_chunk(cli, pcm_chunk.data(), pcm_chunk.size());
                                            }, target_rms);
                    g_active_synth.fetch_sub(1);
                    (void)send_all(cli, "0\r\n\r\n", 5);
                }
            }
        } else if (method == "POST" && (path == "/synthesize" || path == "/say" || path == "/tts" || path == "/v1/audio/speech")) {
            std::string txt = json_get_string(jbody, "text", json_get_string(jbody, "input"));
            if (txt.empty()) {
                std::string err = "{\"error\":\"missing text\"}";
                send_http(cli, 400, "Bad Request", "application/json", err.data(), err.size());
            } else {
                std::lock_guard<std::mutex> lk(gpu_mu);
                ++req_count;
                VoiceSlot *V = resolve_voice(json_get_string(jbody, "voice"));
                std::string emo = json_get_string(jbody, "emotion", json_get_string(jbody, "style"));
                const RefProfile &P = V->get_profile(emo);
                SampleParams sp = V->default_sp;
                sp.top_k              = std::max(1, json_get_int(jbody, "top_k", sp.top_k));
                sp.top_p              = std::max(0.01f, std::min(1.0f, json_get_float(jbody, "top_p", sp.top_p)));
                sp.temperature        = std::max(0.01f, std::min(5.0f, json_get_float(jbody, "temperature", sp.temperature)));
                sp.repetition_penalty = std::max(1.0f, std::min(5.0f, json_get_float(jbody, "repetition_penalty", sp.repetition_penalty)));
                sp.seed               = json_has_key(jbody, "seed")
                                            ? (uint32_t)json_get_i64(jbody, "seed", (int64_t)seed)
                                            : std::random_device{}();
                float spd             = std::max(0.25f, std::min(4.0f, json_get_float(jbody, "speed", V->default_speed)));
                float ns              = std::max(0.0f, std::min(2.0f, json_get_float(jbody, "noise_scale", V->default_noise_scale)));
                int mt                = std::max(1, std::min(1500, json_get_int(jbody, "max_tokens", max_tokens)));
                bool do_cut           = json_get_bool(jbody, "cut_text", cut_text);
                int dummy_chunk       = 16;
                apply_task_preset(jbody, sp, spd, ns, dummy_chunk, do_cut);
                std::string fmt_req   = json_get_string(jbody, "format", json_get_string(jbody, "response_format", "wav"));
                bool raw_pcm          = (fmt_req == "pcm");

                bool use_cache = json_get_bool(jbody, "cache", false) || json_has_key(jbody, "seed");
                std::string cache_key;
                if (use_cache && phrase_cache.cap > 0) {
                    std::ostringstream ck;
                    ck << V->name << "|" << P.emotion << "|" << (raw_pcm ? "pcm" : "wav")
                       << "|" << spd << "|" << ns << "|" << (json_has_key(jbody, "seed") ? (int64_t)sp.seed : -1)
                       << "|" << txt;
                    cache_key = ck.str();
                    CachedAudio hit;
                    bool got_hit = false;
                    { std::lock_guard<std::mutex> mlk(meta_mu); got_hit = phrase_cache.get(cache_key, hit); }
                    if (got_hit) {
                        ++cache_hits;
                        std::ostringstream eh;
                        eh << "X-Cache: HIT\r\n"
                           << "X-T2S-Ms: 0\r\nX-SoVITS-Ms: 0\r\n"
                           << "X-Audio-Sec: " << hit.audio_s << "\r\n"
                           << "X-RTF: 0\r\n"
                           << "X-Segments: " << hit.n_segments << "\r\n"
                           << "X-Sample-Rate: " << V->sovits.cfg.sample_rate << "\r\n"
                           << "X-Emotion: " << hit.emotion << "\r\n";
                        send_http(cli, 200, "OK", hit.ctype.c_str(), hit.bytes.data(), hit.bytes.size(), eh.str());
                        ::close(cli);
                        return;
                    }
                }
                g_active_synth.fetch_add(1);
                auto res = synthesize_utterance(*V, P, g2p, txt, sp, spd, ns, mt, do_cut, raw_pcm, target_rms);
                g_active_synth.fetch_sub(1);
                if (!res.ok) {
                    std::string err = "{\"error\":\"" + json_escape(res.error) + "\"}";
                    send_http(cli, 500, "Internal Server Error", "application/json", err.data(), err.size());
                } else {
                    ++cache_misses;
                    ++synth_count;
                    {
                        std::lock_guard<std::mutex> mlk(meta_mu);
                        total_t2s_ms += res.t2s_ms;
                        total_sovits_ms += res.sovits_ms;
                        total_audio_s += res.audio_s;
                    }
                    std::ostringstream eh;
                    eh << "X-Cache: MISS\r\n"
                       << "X-T2S-Ms: " << res.t2s_ms << "\r\n"
                       << "X-SoVITS-Ms: " << res.sovits_ms << "\r\n"
                       << "X-Tokens: " << res.n_tokens << "\r\n"
                       << "X-Audio-Sec: " << res.audio_s << "\r\n"
                       << "X-RTF: " << res.rtf << "\r\n"
                       << "X-Segments: " << res.n_segments << "\r\n"
                       << "X-Sample-Rate: " << V->sovits.cfg.sample_rate << "\r\n"
                       << "X-Emotion: " << P.emotion << "\r\n";
                    std::string ctype = raw_pcm
                        ? ("audio/pcm; rate=" + std::to_string(V->sovits.cfg.sample_rate) + "; channels=1; format=s16le")
                        : "audio/wav";
                    if (use_cache && !cache_key.empty() && res.out_bytes.size() <= 2 * 1024 * 1024) {
                        std::lock_guard<std::mutex> mlk(meta_mu);
                        phrase_cache.put(cache_key, CachedAudio{res.out_bytes, ctype, P.emotion, res.audio_s, res.n_segments});
                    }
                    send_http(cli, 200, "OK", ctype.c_str(), res.out_bytes.data(), res.out_bytes.size(), eh.str());
                }
            }
        } else {
            std::string err = "{\"error\":\"not found\"}";
            send_http(cli, 404, "Not Found", "application/json", err.data(), err.size());
        }
        ::close(cli);
    };

    while (g_running) {
        int cli = ::accept(srv, nullptr, nullptr);
        if (cli < 0) continue;
        active_conns.fetch_add(1);
        std::thread([&handle_client, &active_conns, cli]() {
            handle_client(cli);
            active_conns.fetch_sub(1);
        }).detach();
    }
    ::close(srv);
    for (int w = 0; w < 200 && active_conns.load() > 0; ++w) {
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    return 0;
}
