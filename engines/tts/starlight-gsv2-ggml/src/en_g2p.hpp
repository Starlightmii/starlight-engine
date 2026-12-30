// en_g2p.hpp (v8.2) — Zero-dependency C++20 English G2P for GPT-SoVITS v2ProPlus (732 symbols)
// Features:
//   - CMU binary lexicon (SG2P) + optional native neural OOV GRU (SGRU v1 64/128 & v2 256/256) with 32-step cap & cache
//   - Drops mispronounced CMU acronyms (ae, ai, ar, ios, hud, os) & spells <=3-char OOV acronyms letter-by-letter
//   - Rich text normalization: currency ($/€/£/₹), ordinals (1st..99th), years (1999/2026), times (3:30),
//     units (GB/MHz/kHz/ms/fps/°C/°F), version tags (v8.2), abbreviations (Dr./Mr./vs./etc.), smart quotes/em-dash,
//     comma-grouped numbers up to billions, C++/C#/decimals/%, &, +, @
//   - Handles capital "A" (EY1), possessive 's phonetic voicing (S / AH0 Z / Z), and "..." / "~" -> "…"
//   - Deduplicates consecutive punctuation & prepends "," when phones.size() < 4 (official short-utterance guard)
#pragma once

#include "gsv2_symbols.hpp"

#include <algorithm>
#include <array>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <mutex>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace gsv2 {

constexpr int32_t SYM_ELLIPSIS = 321;
constexpr int32_t SYM_DASH     = 2;

// Exact C++ port of GSV-TTS-Lite / PyPI g2p_en (checkpoint20.npz) with thread-safe OOV memoization
struct G2PNeuralGRU {
    bool loaded = false;
    int n_g     = 29;
    int n_p     = 74;
    int emb_dim = 256;
    int hid_dim = 256;

    std::vector<float> enc_emb;   // n_g * emb_dim
    std::vector<float> enc_w_ih;  // 3*hid_dim * emb_dim
    std::vector<float> enc_w_hh;  // 3*hid_dim * hid_dim
    std::vector<float> enc_b_ih;  // 3*hid_dim
    std::vector<float> enc_b_hh;  // 3*hid_dim
    std::vector<float> dec_emb;   // n_p * emb_dim
    std::vector<float> dec_w_ih;  // 3*hid_dim * emb_dim
    std::vector<float> dec_w_hh;  // 3*hid_dim * hid_dim
    std::vector<float> dec_b_ih;  // 3*hid_dim
    std::vector<float> dec_b_hh;  // 3*hid_dim
    std::vector<float> fc_w;      // n_p * hid_dim
    std::vector<float> fc_b;      // n_p

    mutable std::mutex cache_mu_;
    mutable std::unordered_map<std::string, std::vector<int32_t>> cache_;

    bool load(const std::string &path) {
        std::ifstream f(path, std::ios::binary);
        if (!f) return false;
        char magic[4]{};
        uint32_t ver = 0;
        f.read(magic, 4);
        f.read(reinterpret_cast<char *>(&ver), 4);
        if (!f || std::memcmp(magic, "SGRU", 4) != 0) return false;

        if (ver == 1) {
            n_g = 29;
            n_p = 74;
            emb_dim = 64;
            hid_dim = 128;
        } else if (ver == 2) {
            uint32_t dims[4]{};
            f.read(reinterpret_cast<char *>(dims), sizeof(dims));
            if (!f) return false;
            n_g     = (int)dims[0];
            n_p     = (int)dims[1];
            emb_dim = (int)dims[2];
            hid_dim = (int)dims[3];
            if (n_g != 29 || n_p != 74 || emb_dim <= 0 || hid_dim <= 0 ||
                emb_dim > 2048 || hid_dim > 2048) {
                return false;
            }
        } else {
            return false;
        }

        const size_t E = (size_t)emb_dim;
        const size_t H = (size_t)hid_dim;
        const size_t G = 3 * H;

        auto rd = [&](std::vector<float> &v, size_t n) -> bool {
            v.resize(n);
            f.read(reinterpret_cast<char *>(v.data()), (std::streamsize)(n * sizeof(float)));
            return (bool)f;
        };
        if (!rd(enc_emb,  (size_t)n_g * E) || !rd(enc_w_ih, G * E) || !rd(enc_w_hh, G * H) ||
            !rd(enc_b_ih, G)               || !rd(enc_b_hh, G)     ||
            !rd(dec_emb,  (size_t)n_p * E) || !rd(dec_w_ih, G * E) || !rd(dec_w_hh, G * H) ||
            !rd(dec_b_ih, G)               || !rd(dec_b_hh, G)     ||
            !rd(fc_w,     (size_t)n_p * H) || !rd(fc_b,     (size_t)n_p)) {
            return false;
        }
        {
            std::lock_guard<std::mutex> lk(cache_mu_);
            cache_.clear();
        }
        loaded = true;
        return true;
    }

    static inline float sigmoidf_fast(float x) {
        return 1.0f / (1.0f + std::exp(-x));
    }

    void gru_cell(const float *x, float *h, float *rzn_ih, float *rzn_hh,
                  const std::vector<float> &w_ih, const std::vector<float> &w_hh,
                  const std::vector<float> &b_ih, const std::vector<float> &b_hh) const {
        const int E = emb_dim;
        const int H = hid_dim;
        const int G = 3 * H;
        for (int o = 0; o < G; ++o) {
            float si = b_ih[o];
            const float *wi = &w_ih[(size_t)o * (size_t)E];
            for (int i = 0; i < E; ++i) si += wi[i] * x[i];
            rzn_ih[o] = si;

            float sh = b_hh[o];
            const float *wh = &w_hh[(size_t)o * (size_t)H];
            for (int i = 0; i < H; ++i) sh += wh[i] * h[i];
            rzn_hh[o] = sh;
        }
        for (int i = 0; i < H; ++i) {
            float r = sigmoidf_fast(rzn_ih[i]         + rzn_hh[i]);
            float z = sigmoidf_fast(rzn_ih[H + i]     + rzn_hh[H + i]);
            float n = std::tanh(rzn_ih[2 * H + i] + r * rzn_hh[2 * H + i]);
            h[i] = (1.0f - z) * n + z * h[i];
        }
    }

    std::vector<int32_t> predict(const std::string &word) const {
        {
            std::lock_guard<std::mutex> lk(cache_mu_);
            auto it = cache_.find(word);
            if (it != cache_.end()) return it->second;
        }
        static const char *PHONEMES[74] = {
            "<pad>","<unk>","<s>","</s>",
            "AA0","AA1","AA2","AE0","AE1","AE2","AH0","AH1","AH2","AO0",
            "AO1","AO2","AW0","AW1","AW2","AY0","AY1","AY2","B","CH","D","DH",
            "EH0","EH1","EH2","ER0","ER1","ER2","EY0","EY1",
            "EY2","F","G","HH",
            "IH0","IH1","IH2","IY0","IY1","IY2","JH","K","L",
            "M","N","NG","OW0","OW1",
            "OW2","OY0","OY1","OY2","P","R","S","SH","T","TH",
            "UH0","UH1","UH2","UW",
            "UW0","UW1","UW2","V","W","Y","Z","ZH"
        };
        const size_t E = (size_t)emb_dim;
        const size_t H = (size_t)hid_dim;
        thread_local std::vector<float> h, rzn_ih, rzn_hh;
        h.assign(H, 0.0f);
        rzn_ih.assign(3 * H, 0.0f);
        rzn_hh.assign(3 * H, 0.0f);

        // Encoder: chars + </s> (idx 2)
        for (char ch : word) {
            int g = (ch >= 'a' && ch <= 'z') ? (3 + (ch - 'a')) : 1; // 1 = <unk>
            gru_cell(&enc_emb[(size_t)g * E], h.data(), rzn_ih.data(), rzn_hh.data(),
                     enc_w_ih, enc_w_hh, enc_b_ih, enc_b_hh);
        }
        gru_cell(&enc_emb[2 * E], h.data(), rzn_ih.data(), rzn_hh.data(),
                 enc_w_ih, enc_w_hh, enc_b_ih, enc_b_hh); // </s>

        // Decoder: start with <s> (idx 2), stop on </s> (idx 3), up to 32 phonemes for long OOV words
        int dec_tok = 2;
        std::vector<int32_t> out;
        out.reserve(16);
        const auto &sym = symbol_to_id();
        for (int step = 0; step < 32; ++step) {
            gru_cell(&dec_emb[(size_t)dec_tok * E], h.data(), rzn_ih.data(), rzn_hh.data(),
                     dec_w_ih, dec_w_hh, dec_b_ih, dec_b_hh);
            int best = 0;
            float best_v = -1e9f;
            for (int p = 0; p < n_p; ++p) {
                float v = fc_b[p];
                const float *w = &fc_w[(size_t)p * H];
                for (int i = 0; i < hid_dim; ++i) v += w[i] * h[i];
                if (v > best_v) { best_v = v; best = p; }
            }
            if (best == 3) break; // </s>
            if (best >= 4) {
                auto it = sym.find(PHONEMES[best]);
                if (it != sym.end()) out.push_back(it->second);
            }
            dec_tok = best;
        }
        {
            std::lock_guard<std::mutex> lk(cache_mu_);
            if (cache_.size() >= 4096) cache_.clear();
            cache_.emplace(word, out);
        }
        return out;
    }
};

class EnG2P {
public:
    bool load(const std::string &path) {
        std::ifstream f(path, std::ios::binary);
        if (!f) return false;
        char magic[4];
        f.read(magic, 4);
        if (std::memcmp(magic, "SG2P", 4) != 0) return false;
        uint32_t n = 0;
        f.read(reinterpret_cast<char *>(&n), 4);
        lex_.reserve(n);
        std::string w;
        std::vector<uint16_t> tmp;
        for (uint32_t i = 0; i < n; ++i) {
            uint8_t wl = 0, pl = 0;
            f.read(reinterpret_cast<char *>(&wl), 1);
            w.resize(wl);
            f.read(w.data(), wl);
            f.read(reinterpret_cast<char *>(&pl), 1);
            tmp.resize(pl);
            f.read(reinterpret_cast<char *>(tmp.data()), (std::streamsize)(pl * 2));
            std::vector<int32_t> ids(pl);
            for (uint8_t j = 0; j < pl; ++j) ids[j] = (int32_t)tmp[j];
            lex_.emplace(std::move(w), std::move(ids));
        }
        // Drop mispronounced CMU acronyms (matches official english.py line 259)
        for (const char *bad : {"ae", "ai", "ar", "ios", "hud", "os"}) {
            lex_.erase(bad);
        }
        return true;
    }

    EnG2P() { init_builtin_overrides(); }

    bool load_custom(const std::string &path) {
        std::ifstream f(path);
        if (!f) return false;
        const auto &sym = symbol_to_id();
        std::string line;
        while (std::getline(f, line)) {
            size_t hash = line.find('#');
            if (hash != std::string::npos) line.resize(hash);
            std::istringstream iss(line);
            std::string word;
            if (!(iss >> word)) continue;
            for (char &ch : word) ch = (char)std::tolower((unsigned char)ch);
            std::vector<int32_t> ids;
            std::string ph;
            while (iss >> ph) {
                auto it = sym.find(ph);
                if (it != sym.end()) ids.push_back(it->second);
            }
            if (!ids.empty()) overrides_[word] = std::move(ids);
        }
        return true;
    }

    bool load_gru(const std::string &path) { return gru_.load(path); }
    bool has_gru() const { return gru_.loaded; }
    int gru_emb_dim() const { return gru_.loaded ? gru_.emb_dim : 0; }
    int gru_hid_dim() const { return gru_.loaded ? gru_.hid_dim : 0; }
    size_t vocab_size() const { return lex_.size(); }

    static std::string strip_markup_and_chat(const std::string &raw) {
        std::string out;
        out.reserve(raw.size() + 32);
        bool at_line_start = true;
        for (size_t i = 0; i < raw.size();) {
            unsigned char c = (unsigned char)raw[i];
            // Strip 4-byte UTF-8 emojis (U+10000..U+10FFFF)
            if ((c & 0xF8) == 0xF0 && i + 3 < raw.size()) {
                out.push_back(' ');
                i += 4;
                continue;
            }
            // Strip BMP Misc Symbols & Dingbats emojis (U+2600..U+27BF: E2 98 80 .. E2 9E BF)
            if (c == 0xE2 && i + 2 < raw.size()) {
                unsigned char b1 = (unsigned char)raw[i + 1];
                if (b1 >= 0x98 && b1 <= 0x9E) {
                    out.push_back(' ');
                    i += 3;
                    continue;
                }
            }
            // Strip variation selector-16 (U+FE0F) & zero-width joiner (U+200D)
            if (c == 0xEF && i + 2 < raw.size() && (unsigned char)raw[i + 1] == 0xB8 && (unsigned char)raw[i + 2] == 0x8F) {
                i += 3; continue;
            }
            if (c == 0xE2 && i + 2 < raw.size() && (unsigned char)raw[i + 1] == 0x80 && (unsigned char)raw[i + 2] == 0x8D) {
                i += 3; continue;
            }
            // Fenced code block ```...``` -> brief pause
            if (c == '`' && i + 2 < raw.size() && raw[i + 1] == '`' && raw[i + 2] == '`') {
                size_t end = raw.find("```", i + 3);
                out += ", ";
                i = (end == std::string::npos) ? raw.size() : (end + 3);
                at_line_start = false;
                continue;
            }
            // Inline backtick `code` -> keep inner text
            if (c == '`') { ++i; continue; }
            // Line-start markdown headings (# ), blockquotes (> ), bullets (- / * )
            if (at_line_start) {
                size_t p = i;
                while (p < raw.size() && (raw[p] == ' ' || raw[p] == '\t')) ++p;
                if (p < raw.size() && raw[p] == '#') {
                    while (p < raw.size() && raw[p] == '#') ++p;
                    if (p < raw.size() && raw[p] == ' ') { i = p + 1; at_line_start = false; continue; }
                } else if (p + 1 < raw.size() && (raw[p] == '>' || raw[p] == '-' || raw[p] == '*') && raw[p + 1] == ' ') {
                    i = p + 2; at_line_start = false; continue;
                }
            }
            // Markdown link [label](https://...) -> label
            if (c == '[') {
                size_t rb = raw.find(']', i + 1);
                if (rb != std::string::npos && rb + 1 < raw.size() && raw[rb + 1] == '(') {
                    size_t rp = raw.find(')', rb + 2);
                    if (rp != std::string::npos && rp - rb < 512) {
                        out.append(raw, i + 1, rb - (i + 1));
                        i = rp + 1;
                        at_line_start = false;
                        continue;
                    }
                }
            }
            // Bare URLs http:// or https:// -> speak domain cleanly
            if ((raw.compare(i, 8, "https://") == 0) || (raw.compare(i, 7, "http://") == 0)) {
                size_t p = i + (raw[i + 4] == 's' ? 8 : 7);
                size_t host_end = p;
                while (host_end < raw.size() && raw[host_end] != '/' && raw[host_end] != '?' &&
                       raw[host_end] != '#' && !std::isspace((unsigned char)raw[host_end]) &&
                       raw[host_end] != ')' && raw[host_end] != ']') {
                    ++host_end;
                }
                size_t url_end = host_end;
                while (url_end < raw.size() && !std::isspace((unsigned char)raw[url_end]) &&
                       raw[url_end] != ')' && raw[url_end] != ']') {
                    ++url_end;
                }
                std::string host = raw.substr(p, host_end - p);
                if (host.rfind("www.", 0) == 0) host = host.substr(4);
                out.push_back(' ');
                for (char hc : host) {
                    if (hc == '.') out += " dot ";
                    else if (hc == '-' || hc == '_') out.push_back(' ');
                    else out.push_back(hc);
                }
                out.push_back(' ');
                i = url_end;
                at_line_start = false;
                continue;
            }
            // Bold/italic/strikethrough markers: **, __, ~~, *
            if ((c == '*' && i + 1 < raw.size() && raw[i + 1] == '*') ||
                (c == '_' && i + 1 < raw.size() && raw[i + 1] == '_') ||
                (c == '~' && i + 1 < raw.size() && raw[i + 1] == '~')) {
                i += 2; continue;
            }
            if (c == '*') { ++i; continue; }
            // Technical / math ASCII operators
            if (c == '-' && i + 1 < raw.size() && raw[i + 1] == '>') { out += " to "; i += 2; at_line_start = false; continue; }
            if (c == '<' && i + 1 < raw.size() && raw[i + 1] == '=') { out += " less than or equal to "; i += 2; at_line_start = false; continue; }
            if (c == '>' && i + 1 < raw.size() && raw[i + 1] == '=') { out += " greater than or equal to "; i += 2; at_line_start = false; continue; }
            if (c == '!' && i + 1 < raw.size() && raw[i + 1] == '=') { out += " not equal to "; i += 2; at_line_start = false; continue; }
            // UTF-8 math operators: → (E2 86 92), ≤ (E2 89 A4), ≥ (E2 89 A5), ≠ (E2 89 A0)
            if (c == 0xE2 && i + 2 < raw.size()) {
                unsigned char b1 = (unsigned char)raw[i + 1], b2 = (unsigned char)raw[i + 2];
                if (b1 == 0x86 && b2 == 0x92) { out += " to "; i += 3; at_line_start = false; continue; }
                if (b1 == 0x89 && b2 == 0xA4) { out += " less than or equal to "; i += 3; at_line_start = false; continue; }
                if (b1 == 0x89 && b2 == 0xA5) { out += " greater than or equal to "; i += 3; at_line_start = false; continue; }
                if (b1 == 0x89 && b2 == 0xA0) { out += " not equal to "; i += 3; at_line_start = false; continue; }
            }
            // UTF-8 ± (C2 B1) and × (C3 97)
            if (c == 0xC2 && i + 1 < raw.size() && (unsigned char)raw[i + 1] == 0xB1) {
                out += " plus or minus "; i += 2; at_line_start = false; continue;
            }
            if (c == 0xC3 && i + 1 < raw.size() && (unsigned char)raw[i + 1] == 0x97) {
                bool next_dig = (i + 2 < raw.size() && std::isdigit((unsigned char)raw[i + 2]));
                out += next_dig ? " by " : " times ";
                i += 2; at_line_start = false; continue;
            }
            // Email address local@domain.tld -> local at domain dot tld
            if (c == '@' && i > 0 && std::isalnum((unsigned char)raw[i - 1]) &&
                i + 1 < raw.size() && std::isalnum((unsigned char)raw[i + 1])) {
                out += " at ";
                ++i;
                while (i < raw.size() && (std::isalnum((unsigned char)raw[i]) || raw[i] == '.' || raw[i] == '-' || raw[i] == '_')) {
                    if (raw[i] == '.' && i + 1 < raw.size() && std::isalnum((unsigned char)raw[i + 1])) out += " dot ";
                    else if (raw[i] == '-' || raw[i] == '_') out.push_back(' ');
                    else out.push_back(raw[i]);
                    ++i;
                }
                at_line_start = false;
                continue;
            }
            // snake_case -> spaced words
            if (c == '_' && i > 0 && std::isalnum((unsigned char)raw[i - 1]) &&
                i + 1 < raw.size() && std::isalnum((unsigned char)raw[i + 1])) {
                out.push_back(' ');
                ++i; at_line_start = false; continue;
            }
            // camelCase boundary: lowercase followed by uppercase (MyClassName -> My Class Name)
            if (std::isupper(c) && i > 0 && std::islower((unsigned char)raw[i - 1])) {
                out.push_back(' ');
            }
            at_line_start = (c == '\n');
            out.push_back((char)c);
            ++i;
        }
        return out;
    }

    static std::string normalize_text(const std::string &raw_in) {
        const std::string in = strip_markup_and_chat(raw_in);
        std::string out;
        out.reserve(in.size() * 2 + 64);

        auto is_word_boundary_after = [&](size_t pos) -> bool {
            return pos >= in.size() || !std::isalnum((unsigned char)in[pos]);
        };
        auto is_word_boundary_before = [&](size_t pos) -> bool {
            return pos == 0 || !std::isalnum((unsigned char)in[pos - 1]);
        };
        auto read_digits_with_commas = [&](size_t &pos, std::string &digits_out) -> bool {
            size_t p = pos;
            if (p >= in.size() || !std::isdigit((unsigned char)in[p])) return false;
            digits_out.clear();
            while (p < in.size()) {
                if (std::isdigit((unsigned char)in[p])) {
                    digits_out.push_back(in[p++]);
                } else if (in[p] == ',' && p + 3 < in.size() &&
                           std::isdigit((unsigned char)in[p + 1]) &&
                           std::isdigit((unsigned char)in[p + 2]) &&
                           std::isdigit((unsigned char)in[p + 3]) &&
                           (p + 4 >= in.size() || !std::isdigit((unsigned char)in[p + 4]))) {
                    ++p; // skip thousands separator
                } else {
                    break;
                }
            }
            pos = p;
            return !digits_out.empty();
        };
        auto emit_number_str = [&](const std::string &num_s) {
            if (num_s.size() <= 12) {
                try {
                    long long v = std::stoll(num_s);
                    out += " " + int_to_words(v) + " ";
                    return;
                } catch (...) {}
            }
            for (char d : num_s) out += " " + int_to_words(d - '0') + " ";
        };
        auto match_ci_unit = [&](size_t pos, const char *unit) -> size_t {
            size_t ulen = std::strlen(unit);
            if (pos + ulen > in.size()) return 0;
            for (size_t k = 0; k < ulen; ++k) {
                if (std::tolower((unsigned char)in[pos + k]) != std::tolower((unsigned char)unit[k])) return 0;
            }
            if (!is_word_boundary_after(pos + ulen)) return 0;
            return ulen;
        };

        for (size_t i = 0; i < in.size();) {
            unsigned char c = (unsigned char)in[i];

            // Ellipsis "..." -> "…"
            if (c == '.' && i + 2 < in.size() && in[i + 1] == '.' && in[i + 2] == '.') {
                while (i < in.size() && in[i] == '.') ++i;
                out += "\xE2\x80\xA6";
                continue;
            }
            if (c == '~') { out += "\xE2\x80\xA6"; ++i; continue; }

            // UTF-8 punctuation & symbols
            if (c == 0xE2 && i + 2 < in.size()) {
                unsigned char b1 = (unsigned char)in[i + 1];
                unsigned char b2 = (unsigned char)in[i + 2];
                if (b1 == 0x80 && (b2 == 0x99 || b2 == 0x98)) { // ’ ‘
                    out.push_back('\''); i += 3; continue;
                }
                if (b1 == 0x80 && (b2 == 0x9C || b2 == 0x9D)) { // “ ”
                    out.push_back(' '); i += 3; continue;
                }
                if (b1 == 0x80 && (b2 == 0x94 || b2 == 0x93)) { // — –
                    out += ", "; i += 3; continue;
                }
                if (b1 == 0x80 && b2 == 0xA6) { // …
                    out += "\xE2\x80\xA6"; i += 3; continue;
                }
                // € (E2 82 AC) or ₹ (E2 82 B9) followed by number
                if (b1 == 0x82 && (b2 == 0xAC || b2 == 0xB9)) {
                    size_t p = i + 3;
                    while (p < in.size() && in[p] == ' ') ++p;
                    std::string whole;
                    if (read_digits_with_commas(p, whole)) {
                        const bool is_euro = (b2 == 0xAC);
                        const char *unit_sg = is_euro ? "euro" : "rupee";
                        const char *unit_pl = is_euro ? "euros" : "rupees";
                        const char *sub_pl  = is_euro ? "cents" : "paise";
                        std::string frac;
                        if (p + 1 < in.size() && in[p] == '.' && std::isdigit((unsigned char)in[p + 1])) {
                            ++p;
                            size_t fs = p;
                            while (p < in.size() && std::isdigit((unsigned char)in[p])) ++p;
                            frac = in.substr(fs, p - fs);
                        }
                        const char *scale_w = nullptr;
                        if (p < in.size() && is_word_boundary_after(p + 1)) {
                            char sc = (char)std::toupper((unsigned char)in[p]);
                            if (sc == 'K') { scale_w = "thousand"; ++p; }
                            else if (sc == 'M') { scale_w = "million"; ++p; }
                            else if (sc == 'B') { scale_w = "billion"; ++p; }
                            else if (sc == 'T') { scale_w = "trillion"; ++p; }
                        }
                        long long wv = (whole.size() <= 12) ? std::stoll(whole) : 2;
                        emit_number_str(whole);
                        if (scale_w) {
                            if (!frac.empty()) {
                                out += " point ";
                                for (char d : frac) out += int_to_words(d - '0') + " ";
                            }
                            out += std::string(scale_w) + " " + unit_pl + " ";
                        } else if (!frac.empty()) {
                            if (frac.size() <= 2) {
                                int cv = std::stoi(frac.size() == 1 ? (frac + "0") : frac);
                                out += (wv == 1 ? std::string(unit_sg) : std::string(unit_pl));
                                if (cv > 0) out += " and " + int_to_words(cv) + " " + sub_pl + " ";
                                else out += " ";
                            } else {
                                out += " point ";
                                for (char d : frac) out += int_to_words(d - '0') + " ";
                                out += std::string(unit_pl) + " ";
                            }
                        } else {
                            out += (wv == 1 ? std::string(unit_sg) : std::string(unit_pl)) + " ";
                        }
                        i = p;
                        continue;
                    }
                }
            }
            // UTF-8 2-byte symbols: ° (C2 B0), £ (C2 A3), × (C3 97)
            if (c == 0xC2 && i + 1 < in.size()) {
                unsigned char b1 = (unsigned char)in[i + 1];
                if (b1 == 0xB0) { // °
                    i += 2;
                    if (i < in.size() && (in[i] == 'C' || in[i] == 'c') && is_word_boundary_after(i + 1)) {
                        out += " degrees celsius "; ++i;
                    } else if (i < in.size() && (in[i] == 'F' || in[i] == 'f') && is_word_boundary_after(i + 1)) {
                        out += " degrees fahrenheit "; ++i;
                    } else {
                        out += " degrees ";
                    }
                    continue;
                }
                if (b1 == 0xA3) { // £
                    size_t p = i + 2;
                    std::string whole;
                    if (read_digits_with_commas(p, whole)) {
                        std::string frac;
                        if (p + 1 < in.size() && in[p] == '.' && std::isdigit((unsigned char)in[p + 1])) {
                            ++p;
                            size_t fs = p;
                            while (p < in.size() && std::isdigit((unsigned char)in[p])) ++p;
                            frac = in.substr(fs, p - fs);
                        }
                        const char *scale_w = nullptr;
                        if (p < in.size() && is_word_boundary_after(p + 1)) {
                            char sc = (char)std::toupper((unsigned char)in[p]);
                            if (sc == 'K') { scale_w = "thousand"; ++p; }
                            else if (sc == 'M') { scale_w = "million"; ++p; }
                            else if (sc == 'B') { scale_w = "billion"; ++p; }
                            else if (sc == 'T') { scale_w = "trillion"; ++p; }
                        }
                        long long wv = (whole.size() <= 12) ? std::stoll(whole) : 2;
                        emit_number_str(whole);
                        if (scale_w) {
                            if (!frac.empty()) {
                                out += " point ";
                                for (char d : frac) out += int_to_words(d - '0') + " ";
                            }
                            out += std::string(scale_w) + " pounds ";
                        } else if (!frac.empty()) {
                            int pv = (frac.size() <= 2) ? std::stoi(frac.size() == 1 ? (frac + "0") : frac) : 0;
                            out += (wv == 1 ? "pound" : "pounds");
                            if (pv > 0) out += " and " + int_to_words(pv) + " pence ";
                            else out += " ";
                        } else {
                            out += (wv == 1 ? "pound " : "pounds ");
                        }
                        i = p;
                        continue;
                    }
                }
            }
            if (c == 0xC3 && i + 1 < in.size() && (unsigned char)in[i + 1] == 0x97) {
                out += " by "; i += 2; continue; // ×
            }

            // Currency "$" followed by number (e.g. $45.50, $1,200, $2.5M)
            if (c == '$') {
                size_t p = i + 1;
                std::string whole;
                if (read_digits_with_commas(p, whole)) {
                    long long wv = (whole.size() <= 12) ? std::stoll(whole) : 2;
                    bool has_frac = (p + 1 < in.size() && in[p] == '.' && std::isdigit((unsigned char)in[p + 1]));
                    std::string frac;
                    if (has_frac) {
                        ++p;
                        size_t fs = p;
                        while (p < in.size() && std::isdigit((unsigned char)in[p])) ++p;
                        frac = in.substr(fs, p - fs);
                    }
                    char suf = (p < in.size() && is_word_boundary_after(p + 1)) ? (char)std::toupper((unsigned char)in[p]) : 0;
                    const char *scale_w = (suf == 'K') ? "thousand" : (suf == 'M') ? "million" :
                                          (suf == 'B') ? "billion"  : (suf == 'T') ? "trillion" : nullptr;
                    if (scale_w) {
                        ++p;
                        emit_number_str(whole);
                        if (!frac.empty()) {
                            out += " point ";
                            for (char d : frac) out += int_to_words(d - '0') + " ";
                        }
                        out += std::string(scale_w) + " dollars ";
                    } else if (!frac.empty() && frac.size() <= 2) {
                        int cents = std::stoi(frac.size() == 1 ? (frac + "0") : frac);
                        emit_number_str(whole);
                        out += (wv == 1 ? "dollar" : "dollars");
                        if (cents > 0) {
                            out += " and " + int_to_words(cents) + (cents == 1 ? " cent " : " cents ");
                        } else {
                            out += " ";
                        }
                    } else {
                        emit_number_str(whole);
                        if (!frac.empty()) {
                            out += " point ";
                            for (char d : frac) out += int_to_words(d - '0') + " ";
                        }
                        out += (wv == 1 ? "dollar " : "dollars ");
                    }
                    i = p;
                    continue;
                }
                out += " dollars "; ++i; continue;
            }

            // Version prefix: v8.2 or V3.27.3 at word boundary
            if ((c == 'v' || c == 'V') && is_word_boundary_before(i) &&
                i + 1 < in.size() && std::isdigit((unsigned char)in[i + 1])) {
                size_t p = i + 1;
                bool has_dot = false;
                while (p < in.size() && (std::isdigit((unsigned char)in[p]) || in[p] == '.')) {
                    if (in[p] == '.') has_dot = true;
                    ++p;
                }
                if (has_dot) {
                    std::string tail = out.size() >= 10 ? out.substr(out.size() - 10) : out;
                    for (char &tc : tail) tc = (char)std::tolower((unsigned char)tc);
                    if (tail.find("version") == std::string::npos) out += " version ";
                    else out.push_back(' ');
                    ++i;
                    continue;
                }
            }

            // Common abbreviations with trailing period (Dr., Mr., Mrs., Ms., Prof., St., vs., etc., Jr., Sr., e.g., i.e.)
            if (std::isalpha(c) && is_word_boundary_before(i)) {
                static const struct { const char *abbr; const char *exp; } ABBRS[] = {
                    {"Mrs.",  "missus"},    {"Prof.", "professor"}, {"etc.", "et cetera"},
                    {"Mr.",   "mister"},    {"Ms.",   "miz"},       {"Dr.",  "doctor"},
                    {"St.",   "saint"},     {"Jr.",   "junior"},    {"Sr.",  "senior"},
                    {"vs.",   "versus"},    {"e.g.",  "for example"}, {"i.e.", "that is"},
                };
                bool matched_abbr = false;
                for (const auto &ab : ABBRS) {
                    size_t alen = std::strlen(ab.abbr);
                    if (i + alen <= in.size()) {
                        bool eq = true;
                        for (size_t k = 0; k < alen; ++k) {
                            if (std::tolower((unsigned char)in[i + k]) != std::tolower((unsigned char)ab.abbr[k])) {
                                eq = false; break;
                            }
                        }
                        if (eq && (i + alen >= in.size() || !std::isalpha((unsigned char)in[i + alen]))) {
                            out += std::string(" ") + ab.exp + " ";
                            i += alen;
                            matched_abbr = true;
                            break;
                        }
                    }
                }
                if (matched_abbr) continue;
            }

            if ((c == 'C' || c == 'c') && is_word_boundary_before(i) && i + 2 < in.size() && in[i + 1] == '+' && in[i + 2] == '+') {
                out += " c plus plus "; i += 3; continue;
            }
            if ((c == 'C' || c == 'c') && is_word_boundary_before(i) && i + 1 < in.size() && in[i + 1] == '#') {
                out += " c sharp "; i += 2; continue;
            }
            if (c == '%') { out += " percent "; ++i; continue; }
            if (c == '&') { out += " and ";     ++i; continue; }
            if (c == '+') { out += " plus ";    ++i; continue; }
            if (c == '@') { out += " at ";      ++i; continue; }
            if (c == '-' && i + 1 < in.size() && std::isdigit((unsigned char)in[i + 1])) {
                if (i > 0 && std::isdigit((unsigned char)in[i - 1])) { out += " to "; ++i; continue; }
                if (i == 0 || std::isspace((unsigned char)in[i - 1]) || in[i - 1] == '(' || in[i - 1] == '[') {
                    out += " minus "; ++i; continue;
                }
            }

            // Numbers: times (3:30), ordinals (21st), years (2026), decimals, comma-numbers, units (16GB, 60fps, 32kHz)
            if (std::isdigit(c)) {
                if (i + 3 < in.size()) {
                    size_t p = i;
                    while (p < in.size() && std::isdigit((unsigned char)in[p])) ++p;
                    if ((p - i == 1 || p - i == 2) && p + 2 < in.size() && in[p] == ':' &&
                        std::isdigit((unsigned char)in[p + 1]) && std::isdigit((unsigned char)in[p + 2]) &&
                        (p + 3 >= in.size() || !std::isdigit((unsigned char)in[p + 3]))) {
                        int hh = std::stoi(in.substr(i, p - i));
                        int mm = std::stoi(in.substr(p + 1, 2));
                        if (hh >= 0 && hh <= 23 && mm >= 0 && mm <= 59) {
                            out += " " + int_to_words(hh);
                            if (mm == 0) out += " o'clock ";
                            else if (mm < 10) out += " oh " + int_to_words(mm) + " ";
                            else out += " " + int_to_words(mm) + " ";
                            i = p + 3;
                            continue;
                        }
                    }
                }

                size_t p = i;
                std::string int_part;
                read_digits_with_commas(p, int_part);

                if (p + 2 <= in.size() && is_word_boundary_after(p + 2) && int_part.size() <= 9) {
                    char a = (char)std::tolower((unsigned char)in[p]);
                    char b = (char)std::tolower((unsigned char)in[p + 1]);
                    if ((a == 's' && b == 't') || (a == 'n' && b == 'd') ||
                        (a == 'r' && b == 'd') || (a == 't' && b == 'h')) {
                        out += " " + ordinal_to_words(std::stoll(int_part)) + " ";
                        i = p + 2;
                        continue;
                    }
                }

                bool has_dot = (p + 1 < in.size() && in[p] == '.' && std::isdigit((unsigned char)in[p + 1]));

                bool is_year = false;
                if (!has_dot && (p - i) == 4 && int_part.size() == 4 && is_word_boundary_after(p)) {
                    int yr = std::stoi(int_part);
                    if (yr >= 1900 && yr <= 2099) {
                        is_year = true;
                        int hi = yr / 100, lo = yr % 100;
                        if (yr >= 2000 && yr <= 2009) {
                            out += " two thousand";
                            if (lo > 0) out += " " + int_to_words(lo);
                            out += " ";
                        } else if (lo == 0) {
                            out += " " + int_to_words(hi) + " hundred ";
                        } else if (lo < 10) {
                            out += " " + int_to_words(hi) + " oh " + int_to_words(lo) + " ";
                        } else {
                            out += " " + int_to_words(hi) + " " + int_to_words(lo) + " ";
                        }
                    }
                }
                if (!is_year) {
                    emit_number_str(int_part);
                }
                i = p;
                if (has_dot) {
                    while (i + 1 < in.size() && in[i] == '.' && std::isdigit((unsigned char)in[i + 1])) {
                        out += " point ";
                        ++i;
                        size_t seg_s = i;
                        while (i < in.size() && std::isdigit((unsigned char)in[i])) ++i;
                        std::string seg_d = in.substr(seg_s, i - seg_s);
                        if (seg_d.size() == 1 || seg_d[0] == '0') {
                            for (char d : seg_d) out += int_to_words(d - '0') + " ";
                        } else {
                            emit_number_str(seg_d);
                        }
                    }
                    if (i + 1 < in.size() && in[i] == ':' && std::isdigit((unsigned char)in[i + 1])) {
                        out += " port ";
                        ++i;
                        std::string port_d;
                        read_digits_with_commas(i, port_d);
                        emit_number_str(port_d);
                    }
                } else if (i + 1 < in.size() && in[i] == ':' && std::isdigit((unsigned char)in[i + 1])) {
                    out += " to ";
                    ++i;
                    std::string rhs;
                    read_digits_with_commas(i, rhs);
                    emit_number_str(rhs);
                } else if (i + 1 < in.size() && in[i] == '/' && std::isdigit((unsigned char)in[i + 1])) {
                    ++i;
                    std::string den;
                    read_digits_with_commas(i, den);
                    if (int_part == "1" && den == "2") out += "half ";
                    else if (int_part == "1" && den == "4") out += "quarter ";
                    else if (int_part == "3" && den == "4") out += "quarters ";
                    else { out += " over "; emit_number_str(den); }
                }

                static const struct { const char *u; const char *spoken; } UNITS[] = {
                    {"gib", "gibibytes"},  {"mib", "mebibytes"},  {"ghz", "gigahertz"},
                    {"mhz", "megahertz"},  {"khz", "kilohertz"},  {"fps", "frames per second"},
                    {"mph", "miles per hour"}, {"kph", "kilometers per hour"},
                    {"gb",  "gigabytes"},  {"mb",  "megabytes"},  {"kb",  "kilobytes"},
                    {"tb",  "terabytes"},  {"hz",  "hertz"},      {"ms",  "milliseconds"},
                    {"km",  "kilometers"}, {"cm",  "centimeters"},{"mm",  "millimeters"},
                    {"kg",  "kilograms"},  {"mg",  "milligrams"}, {"px",  "pixels"},
                };
                for (const auto &ut : UNITS) {
                    size_t ulen = match_ci_unit(i, ut.u);
                    if (ulen > 0) {
                        out += std::string(" ") + ut.spoken + " ";
                        i += ulen;
                        break;
                    }
                }
                continue;
            }
            if (c == ';' || c == ':') { out.push_back(','); ++i; }
            else if (c == '\n' || c == '\r' || c == '\t') { out.push_back(' '); ++i; }
            else { out.push_back((char)c); ++i; }
        }
        return out;
    }

    std::vector<int32_t> text_to_phones(const std::string &raw_text, bool ensure_trailing_punct = true) const {
        std::string s = normalize_text(raw_text);
        std::vector<int32_t> out;
        const auto &sym = symbol_to_id();

        auto push_punct = [&](int32_t pid) {
            if (!out.empty() && out.back() == pid) return;
            out.push_back(pid);
        };

        size_t i = 0;
        while (i < s.size()) {
            unsigned char c = (unsigned char)s[i];
            if (std::isspace(c)) { ++i; continue; }
            if (c == 0xE2 && i + 2 < s.size() && (unsigned char)s[i + 1] == 0x80 && (unsigned char)s[i + 2] == 0xA6) {
                push_punct(SYM_ELLIPSIS);
                i += 3;
                continue;
            }
            if (c == '.' || c == ',' || c == '!' || c == '?' || c == '-') {
                std::string p(1, (char)c);
                auto it = sym.find(p);
                if (it != sym.end()) push_punct(it->second);
                ++i;
                continue;
            }
            if (std::isalpha(c) || c == '\'') {
                size_t j = i;
                while (j < s.size() && (std::isalpha((unsigned char)s[j]) || s[j] == '\'')) ++j;
                std::string orig_word = s.substr(i, j - i);
                append_word(orig_word, out);
                i = j;
                continue;
            }
            ++i;
        }

        if (ensure_trailing_punct) {
            if (out.empty() || !is_pause_sym(out.back())) {
                out.push_back(SYM_DOT);
            }
        }
        if (out.size() < 4 && !out.empty()) {
            out.insert(out.begin(), SYM_COMMA);
        }
        return out;
    }

private:
    std::unordered_map<std::string, std::vector<int32_t>> lex_;
    std::unordered_map<std::string, std::vector<int32_t>> overrides_;
    G2PNeuralGRU gru_;

    void add_override(const char *word, std::initializer_list<const char *> phones) {
        const auto &sym = symbol_to_id();
        std::vector<int32_t> ids;
        ids.reserve(phones.size());
        for (const char *p : phones) {
            auto it = sym.find(p);
            if (it != sym.end()) ids.push_back(it->second);
        }
        if (!ids.empty()) overrides_[word] = std::move(ids);
    }

    void init_builtin_overrides() {
        add_override("we're",     {"W","IY1","R"});
        add_override("it's",      {"IH1","T","S"});
        add_override("they're",   {"DH","EH1","R"});
        add_override("you're",    {"Y","UH1","R"});
        add_override("i'm",       {"AY1","M"});
        add_override("i've",      {"AY1","V"});
        add_override("i'll",      {"AY1","L"});
        add_override("don't",     {"D","OW1","N","T"});
        add_override("won't",     {"W","OW1","N","T"});
        add_override("can't",     {"K","AE1","N","T"});
        add_override("isn't",     {"IH1","Z","AH0","N","T"});
        add_override("aren't",    {"AA1","R","AH0","N","T"});
        add_override("didn't",    {"D","IH1","D","AH0","N","T"});
        add_override("wouldn't",  {"W","UH1","D","AH0","N","T"});
        add_override("couldn't",  {"K","UH1","D","AH0","N","T"});
        add_override("shouldn't", {"SH","UH1","D","AH0","N","T"});
        add_override("o'clock",   {"AH0","K","L","AA1","K"});
        add_override("pytorch",   {"P","AY1","T","AO1","R","CH"});
        add_override("ggml",      {"JH","IY1","JH","IY1","EH1","M","EH1","L"});
        add_override("gguf",      {"JH","IY1","JH","IY1","Y","UW1","EH1","F"});
        add_override("cuda",      {"K","UW1","D","AH0"});
        add_override("onnx",      {"AA1","N","IH0","K","S"});
        add_override("vram",      {"V","IY1","R","AE2","M"});
        add_override("json",      {"JH","EY1","S","AH0","N"});
        add_override("yaml",      {"Y","AE1","M","AH0","L"});
        add_override("github",    {"G","IH1","T","HH","AH2","B"});
        add_override("linux",     {"L","IH1","N","AH0","K","S"});
        add_override("hyprland",  {"HH","AY1","P","ER0","L","AE2","N","D"});
        add_override("wayland",   {"W","EY1","L","AE2","N","D"});
        add_override("pipewire",  {"P","AY1","P","W","AY2","ER0"});
        add_override("systemd",   {"S","IH1","S","T","AH0","M","D","IY1"});
        add_override("archstar",  {"AA1","R","CH","S","T","AA2","R"});
        add_override("neurostar", {"N","UH1","R","OW0","S","T","AA2","R"});
        add_override("starlight", {"S","T","AA1","R","L","AY2","T"});
        add_override("moonlight", {"M","UW1","N","L","AY2","T"});
        add_override("qiqi",      {"CH","IY1","CH","IY1"});
        add_override("hutao",     {"HH","UW1","T","AW1"});
        add_override("zerotwo",   {"Z","IH1","R","OW0","T","UW1"});
        add_override("sovits",    {"S","OW1","V","IH1","T","S"});
        add_override("hifigan",   {"HH","AY1","F","AY2","G","AE1","N"});
        add_override("numpy",     {"N","AH1","M","P","AY2"});
        add_override("llama",     {"L","AA1","M","AH0"});
        add_override("ollama",    {"OW0","L","AA1","M","AH0"});
        add_override("qwen",      {"K","W","EH1","N"});
        add_override("gemini",    {"JH","EH1","M","AH0","N","AY2"});
        add_override("deepseek",  {"D","IY1","P","S","IY2","K"});
        add_override("openai",    {"OW1","P","AH0","N","EY1","AY1"});
        add_override("anthropic", {"AE0","N","TH","R","AA1","P","IH0","K"});
        add_override("whisper",   {"W","IH1","S","P","ER0"});
        add_override("kokoro",    {"K","OW0","K","AO1","R","OW0"});
        add_override("vulkan",    {"V","AH1","L","K","AH0","N"});
        add_override("opencl",    {"OW1","P","AH0","N","S","IY1","EH1","L"});
        add_override("adreno",    {"AH0","D","R","IY1","N","OW0"});
        add_override("ffmpeg",    {"EH1","F","EH1","F","EH1","M","P","EH1","G"});
        add_override("nvcc",      {"EH1","N","V","IY1","S","IY1","S","IY1"});
        add_override("cmake",     {"S","IY1","M","EY1","K"});
        add_override("tokio",     {"T","OW1","K","IY0","OW0"});
        add_override("tauri",     {"T","AW1","R","IY0"});
        add_override("slint",     {"S","L","IH1","N","T"});
        add_override("posix",     {"P","AA1","Z","IH0","K","S"});
        add_override("regex",     {"R","EH1","JH","EH2","K","S"});
        add_override("async",     {"EY1","S","IH2","NG","K"});
        add_override("sola",      {"S","OW1","L","AH0"});
        add_override("ttfa",      {"T","IY1","T","IY1","EH1","F","EY1"});
        add_override("pcm",       {"P","IY1","S","IY1","EH1","M"});
        add_override("wav",       {"W","AE1","V"});
        add_override("rtf",       {"AA1","R","T","IY1","EH1","F"});
        add_override("asr",       {"EY1","EH1","S","AA1","R"});
        add_override("tts",       {"T","IY1","T","IY1","EH1","S"});
        add_override("llm",       {"EH1","L","EH1","L","EH1","M"});
        add_override("api",       {"EY1","P","IY1","AY1"});
        add_override("gpu",       {"JH","IY1","P","IY1","Y","UW1"});
        add_override("cpu",       {"S","IY1","P","IY1","Y","UW1"});
        add_override("cli",       {"S","IY1","EH1","L","AY1"});
        add_override("http",      {"EY1","CH","T","IY1","T","IY1","P","IY1"});
        add_override("https",     {"EY1","CH","T","IY1","T","IY1","P","IY1","EH1","S"});
        add_override("grpc",      {"JH","IY1","AA1","R","P","IY1","S","IY1"});
        add_override("mcp",       {"EH1","M","S","IY1","P","IY1"});
    }

    static bool is_pause_sym(int32_t id) {
        return id == SYM_DOT || id == SYM_EXCL || id == SYM_QMARK || id == SYM_COMMA || id == SYM_ELLIPSIS;
    }

    static std::string int_to_words(int64_t n) {
        static const char *ones[] = {
            "zero","one","two","three","four","five","six","seven","eight","nine",
            "ten","eleven","twelve","thirteen","fourteen","fifteen","sixteen",
            "seventeen","eighteen","nineteen"
        };
        static const char *tens[] = {
            "","","twenty","thirty","forty","fifty","sixty","seventy","eighty","ninety"
        };
        if (n < 0) return "minus " + int_to_words(-n);
        if (n < 20) return ones[n];
        if (n < 100) {
            std::string r = tens[n / 10];
            if (n % 10) r += std::string(" ") + ones[n % 10];
            return r;
        }
        if (n < 1000) {
            std::string r = std::string(ones[n / 100]) + " hundred";
            if (n % 100) r += " " + int_to_words(n % 100);
            return r;
        }
        if (n < 1000000) {
            std::string r = int_to_words(n / 1000) + " thousand";
            if (n % 1000) r += " " + int_to_words(n % 1000);
            return r;
        }
        if (n < 1000000000LL) {
            std::string r = int_to_words(n / 1000000) + " million";
            if (n % 1000000) r += " " + int_to_words(n % 1000000);
            return r;
        }
        if (n < 1000000000000LL) {
            std::string r = int_to_words(n / 1000000000LL) + " billion";
            if (n % 1000000000LL) r += " " + int_to_words(n % 1000000000LL);
            return r;
        }
        return std::to_string(n);
    }

    static std::string ordinal_to_words(int64_t n) {
        static const char *ord_ones[] = {
            "zeroth","first","second","third","fourth","fifth","sixth","seventh","eighth","ninth",
            "tenth","eleventh","twelfth","thirteenth","fourteenth","fifteenth","sixteenth",
            "seventeenth","eighteenth","nineteenth"
        };
        static const char *ord_tens[] = {
            "","","twentieth","thirtieth","fortieth","fiftieth","sixtieth","seventieth","eightieth","ninetieth"
        };
        static const char *card_tens[] = {
            "","","twenty","thirty","forty","fifty","sixty","seventy","eighty","ninety"
        };
        if (n < 0) return "minus " + ordinal_to_words(-n);
        if (n < 20) return ord_ones[n];
        if (n < 100) {
            if (n % 10 == 0) return ord_tens[n / 10];
            return std::string(card_tens[n / 10]) + " " + ord_ones[n % 10];
        }
        if (n < 1000) {
            std::string r = int_to_words(n / 100) + " hundred";
            if (n % 100 == 0) return r + "th";
            return r + " " + ordinal_to_words(n % 100);
        }
        if (n < 1000000) {
            std::string r = int_to_words(n / 1000) + " thousand";
            if (n % 1000 == 0) return r + "th";
            return r + " " + ordinal_to_words(n % 1000);
        }
        return int_to_words(n) + "th";
    }

    void spell_letters(const std::string &w, std::vector<int32_t> &out) const {
        static const char *LETTERS[26][4] = {
            {"EY1",nullptr},       {"B","IY1",nullptr},   {"S","IY1",nullptr},   {"D","IY1",nullptr},
            {"IY1",nullptr},       {"EH1","F",nullptr},   {"JH","IY1",nullptr},  {"EY1","CH",nullptr},
            {"AY1",nullptr},       {"JH","EY1",nullptr},  {"K","EY1",nullptr},   {"EH1","L",nullptr},
            {"EH1","M",nullptr},   {"EH1","N",nullptr},   {"OW1",nullptr},       {"P","IY1",nullptr},
            {"K","Y","UW1",nullptr},{"AA1","R",nullptr},  {"EH1","S",nullptr},   {"T","IY1",nullptr},
            {"Y","UW1",nullptr},   {"V","IY1",nullptr},   {"D","AH1","B","AH0"}, {"EH1","K","S",nullptr},
            {"W","AY1",nullptr},   {"Z","IY1",nullptr}
        };
        const auto &sym = symbol_to_id();
        for (char ch : w) {
            char lc = (char)std::tolower((unsigned char)ch);
            if (lc < 'a' || lc > 'z') continue;
            if (lc == 'w') {
                for (const char *p : {"D","AH1","B","AH0","L","Y","UW1"}) {
                    auto it = sym.find(p);
                    if (it != sym.end()) out.push_back(it->second);
                }
                continue;
            }
            for (int k = 0; k < 4 && LETTERS[lc - 'a'][k]; ++k) {
                auto it = sym.find(LETTERS[lc - 'a'][k]);
                if (it != sym.end()) out.push_back(it->second);
            }
        }
    }

    static bool is_all_caps_alpha(const std::string &s) {
        if (s.size() < 2 || s.size() > 5) return false;
        for (char c : s) if (c < 'A' || c > 'Z') return false;
        return true;
    }

    static bool has_vowel_alpha(const std::string &s) {
        for (char c : s) {
            char lc = (char)std::tolower((unsigned char)c);
            if (lc == 'a' || lc == 'e' || lc == 'i' || lc == 'o' || lc == 'u' || lc == 'y') return true;
        }
        return false;
    }

    static std::vector<std::string> split_camel_case(const std::string &orig) {
        std::vector<std::string> parts;
        if (orig.size() < 3) return parts;
        size_t start = 0;
        for (size_t i = 1; i < orig.size(); ++i) {
            bool prev_lo = (orig[i - 1] >= 'a' && orig[i - 1] <= 'z');
            bool cur_up  = (orig[i] >= 'A' && orig[i] <= 'Z');
            bool next_lo = (i + 1 < orig.size() && orig[i + 1] >= 'a' && orig[i + 1] <= 'z');
            bool prev_up = (orig[i - 1] >= 'A' && orig[i - 1] <= 'Z');
            if ((prev_lo && cur_up) || (prev_up && cur_up && next_lo && i > start + 1)) {
                parts.push_back(orig.substr(start, i - start));
                start = i;
            }
        }
        if (start > 0) parts.push_back(orig.substr(start));
        return parts;
    }

    void append_word(const std::string &orig_word, std::vector<int32_t> &out) const {
        std::string word = orig_word;
        for (char &ch : word) ch = (char)std::tolower((unsigned char)ch);

        // 0. Built-in & user custom pronunciation overrides (tech terms, contractions)
        auto oit = overrides_.find(word);
        if (oit != overrides_.end()) {
            out.insert(out.end(), oit->second.begin(), oit->second.end());
            return;
        }

        if (word.size() == 1 && std::isalpha((unsigned char)word[0])) {
            if (orig_word == "A") {
                const auto &sym = symbol_to_id();
                auto it = sym.find("EY1");
                if (it != sym.end()) { out.push_back(it->second); return; }
            }
            auto it = lex_.find(word);
            if (it != lex_.end()) { out.insert(out.end(), it->second.begin(), it->second.end()); return; }
        }

        // ALL-CAPS acronyms (2..5 chars) without vowels or missing from CMU -> spell letter-by-letter
        if (is_all_caps_alpha(orig_word) && (!has_vowel_alpha(orig_word) || lex_.find(word) == lex_.end())) {
            spell_letters(word, out);
            return;
        }

        auto it = lex_.find(word);
        if (it != lex_.end()) { out.insert(out.end(), it->second.begin(), it->second.end()); return; }

        // CamelCase OOV compound splitting (e.g., FastAPI -> Fast + API, TypeScript -> Type + Script)
        auto camel = split_camel_case(orig_word);
        if (camel.size() >= 2) {
            for (const auto &sub : camel) append_word(sub, out);
            return;
        }

        std::string trimmed = word;
        while (!trimmed.empty() && trimmed.front() == '\'') trimmed.erase(trimmed.begin());
        while (!trimmed.empty() && trimmed.back() == '\'') trimmed.pop_back();
        if (trimmed != word && !trimmed.empty()) {
            auto it2 = lex_.find(trimmed);
            if (it2 != lex_.end()) { out.insert(out.end(), it2->second.begin(), it2->second.end()); return; }
        }

        if (trimmed.size() > 2 && trimmed.compare(trimmed.size() - 2, 2, "'s") == 0) {
            std::string base = trimmed.substr(0, trimmed.size() - 2);
            size_t before = out.size();
            append_word(base, out);
            if (out.size() > before) {
                int32_t last = out.back();
                const auto &sym = symbol_to_id();
                auto id_of = [&](const char *p) -> int32_t {
                    auto f = sym.find(p);
                    return (f != sym.end()) ? f->second : -1;
                };
                if (last == id_of("P") || last == id_of("T") || last == id_of("K") ||
                    last == id_of("F") || last == id_of("TH") || last == id_of("HH")) {
                    out.push_back(id_of("S"));
                } else if (last == id_of("S") || last == id_of("Z") || last == id_of("SH") ||
                           last == id_of("ZH") || last == id_of("CH") || last == id_of("JH")) {
                    out.push_back(id_of("AH0"));
                    out.push_back(id_of("Z"));
                } else {
                    out.push_back(id_of("Z"));
                }
                return;
            }
        }

        if (trimmed.size() <= 3 && !trimmed.empty()) {
            spell_letters(trimmed, out);
            return;
        }

        // Neural OOV GRU predictor (exact g2p_en checkpoint20.npz parity when loaded)
        if (gru_.loaded && !trimmed.empty()) {
            auto pred = gru_.predict(trimmed);
            if (!pred.empty()) {
                out.insert(out.end(), pred.begin(), pred.end());
                return;
            }
        }

        // Fallback rule-based ARPAbet
        const auto &sym = symbol_to_id();
        auto push_arpa = [&](const char *p) {
            auto f = sym.find(p);
            if (f != sym.end()) out.push_back(f->second);
        };
        for (size_t k = 0; k < trimmed.size(); ++k) {
            char c = trimmed[k];
            char n = (k + 1 < trimmed.size()) ? trimmed[k + 1] : 0;
            if (c == 's' && n == 'h') { push_arpa("SH"); ++k; continue; }
            if (c == 'c' && n == 'h') { push_arpa("CH"); ++k; continue; }
            if (c == 't' && n == 'h') { push_arpa("TH"); ++k; continue; }
            if (c == 'n' && n == 'g') { push_arpa("NG"); ++k; continue; }
            if (c == 'p' && n == 'h') { push_arpa("F");  ++k; continue; }
            if (c == 'c' && n == 'k') { push_arpa("K");  ++k; continue; }
            if (c == 'e' && n == 'e') { push_arpa("IY1"); ++k; continue; }
            if (c == 'o' && n == 'o') { push_arpa("UW1"); ++k; continue; }
            switch (c) {
                case 'a': push_arpa("AE1"); break; case 'b': push_arpa("B");   break;
                case 'c': push_arpa("K");   break; case 'd': push_arpa("D");   break;
                case 'e': push_arpa("EH1"); break; case 'f': push_arpa("F");   break;
                case 'g': push_arpa("G");   break; case 'h': push_arpa("HH");  break;
                case 'i': push_arpa("IH1"); break; case 'j': push_arpa("JH");  break;
                case 'k': push_arpa("K");   break; case 'l': push_arpa("L");   break;
                case 'm': push_arpa("M");   break; case 'n': push_arpa("N");   break;
                case 'o': push_arpa("AA1"); break; case 'p': push_arpa("P");   break;
                case 'q': push_arpa("K");   break; case 'r': push_arpa("R");   break;
                case 's': push_arpa("S");   break; case 't': push_arpa("T");   break;
                case 'u': push_arpa("AH1"); break; case 'v': push_arpa("V");   break;
                case 'w': push_arpa("W");   break; case 'x': push_arpa("K"); push_arpa("S"); break;
                case 'y': push_arpa("Y");   break; case 'z': push_arpa("Z");   break;
                default: break;
            }
        }
    }
};

} // namespace gsv2
