// t2s_ggml.cpp (v6) — Pure C++20 + ggml Stage-1 GPT-SoVITS v2/v2ProPlus T2S Engine
// v6 upgrades (audited against GSV-TTS-Lite + RVC-Boss/GPT-SoVITS):
//   - Deduplicated repetition_penalty (each unique token in history penalized ONCE)
//   - Exact initial_suppression_steps=10 window for [280, 486, EOS] + argmax==EOS guard
//   - Exact sampling order: rep_penalty -> top_p (raw logits, keep top-1) -> temperature -> top_k -> softmax
//   - F16 KV-cache (50% less VRAM & 2x KV bandwidth) + persistent ggml_gallocr_t (zero per-token cudaMalloc)

#include "ggml.h"
#include "gguf.h"
#include "ggml-alloc.h"
#include "ggml-backend.h"
#include "ggml-cpu.h"
#ifdef GGML_USE_CUDA
#include "ggml-cuda.h"
#endif

extern "C" void ggml_graph_set_uid(struct ggml_cgraph * cgraph, uint64_t uid);

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <map>
#include <numeric>
#include <random>
#include <sstream>
#include <string>
#include <vector>

struct T2SConfig {
    int32_t n_layer = 24;
    int32_t n_head = 16;
    int32_t hidden_dim = 512;
    int32_t ffn_dim = 2048;
    int32_t vocab_size = 1025;
    int32_t phoneme_vocab_size = 732;
    int32_t eos_token = 1024;
};

struct T2SLayer {
    ggml_tensor *qkv_w = nullptr, *qkv_b = nullptr;
    ggml_tensor *out_w = nullptr, *out_b = nullptr;
    ggml_tensor *norm1_w = nullptr, *norm1_b = nullptr;
    ggml_tensor *mlp0_w = nullptr, *mlp0_b = nullptr;
    ggml_tensor *mlp2_w = nullptr, *mlp2_b = nullptr;
    ggml_tensor *norm2_w = nullptr, *norm2_b = nullptr;
};

struct SampleParams {
    int top_k = 8;
    float top_p = 0.9f;
    float temperature = 0.9f;
    float repetition_penalty = 1.2f;
    int initial_suppression_steps = 10;
    uint32_t seed = 42;
    bool greedy = false;
};

// Degenerate-loop / babble guard: stops cleanly if T2S gets stuck in a 1-4 token cycle
static inline bool is_degenerate_loop(const std::vector<int32_t> &gen) {
    const size_t n = gen.size();
    if (n < 20) return false;
    bool same1 = true;
    for (size_t i = n - 8; i < n; ++i) {
        if (gen[i] != gen[n - 1]) { same1 = false; break; }
    }
    if (same1) return true;
    for (size_t period = 2; period <= 4; ++period) {
        const size_t span = period * 5;
        if (n < span) continue;
        bool cyc = true;
        for (size_t i = 0; i < span - period; ++i) {
            if (gen[n - span + i] != gen[n - span + i + period]) { cyc = false; break; }
        }
        if (cyc) return true;
    }
    return false;
}

// Matches GSV-TTS-Lite GPT/utils.py + RVC-Boss/GPT-SoVITS AR/models/t2s_model.py:
//   1. Suppress [280, 486, EOS] ONLY for step_idx < initial_suppression_steps (10)
//   2. Repetition penalty applied ONCE per unique token in history (gather/scatter semantics)
//   3. top_p on raw logits BEFORE temperature & top_k (always keeping top-1)
//   4. temperature scaling
//   5. top_k cutoff
//   6. softmax + multinomial sample
// Zero-allocation hot path using thread_local scratch buffers.
static int32_t sample_token(
    const std::vector<float> &logits,
    const std::vector<int32_t> &history,
    const SampleParams &sp,
    int32_t eos_token,
    int step_idx,
    std::mt19937 &rng,
    bool *out_argmax_is_eos = nullptr
) {
    const size_t V = logits.size();
    thread_local std::vector<float> scores;
    thread_local std::vector<uint8_t> seen;
    thread_local std::vector<size_t> order;
    thread_local std::vector<float> raw_probs;
    thread_local std::vector<size_t> idx;
    thread_local std::vector<float> probs;

    scores.assign(logits.begin(), logits.end());

    // 1. Initial suppression window (first 10 tokens = 0.4s)
    if (step_idx < sp.initial_suppression_steps) {
        if (280 < V) scores[280] = -1e9f;
        if (486 < V) scores[486] = -1e9f;
        if (eos_token >= 0 && static_cast<size_t>(eos_token) < V) {
            scores[static_cast<size_t>(eos_token)] = -1e9f;
        }
    }

    // Check raw argmax==EOS after suppression window (matches official GPT-SoVITS)
    if (out_argmax_is_eos) {
        size_t raw_top1 = static_cast<size_t>(
            std::max_element(scores.begin(), scores.end()) - scores.begin()
        );
        *out_argmax_is_eos = (step_idx >= sp.initial_suppression_steps &&
                              eos_token >= 0 && raw_top1 == static_cast<size_t>(eos_token));
    }

    // 2. Deduplicated repetition penalty (each unique token penalized ONCE)
    if (sp.repetition_penalty > 1.0f && !history.empty()) {
        seen.assign(V, 0);
        for (int32_t tok : history) {
            if (tok >= 0 && static_cast<size_t>(tok) < V && !seen[static_cast<size_t>(tok)]) {
                seen[static_cast<size_t>(tok)] = 1;
                float &s = scores[static_cast<size_t>(tok)];
                s = (s < 0.0f) ? (s * sp.repetition_penalty) : (s / sp.repetition_penalty);
            }
        }
    }

    if (sp.greedy || sp.temperature <= 1e-5f) {
        return static_cast<int32_t>(
            std::max_element(scores.begin(), scores.end()) - scores.begin()
        );
    }

    // 3. top_p on raw logits BEFORE temperature & top_k (always keeping index 0)
    // 4. Temperature scaling + 5. top_k cutoff (reuses sorted `order` when top_p active -> zero 2nd sort!)
    const float inv_t = 1.0f / std::max(sp.temperature, 1e-5f);
    size_t k = (sp.top_k > 0 && static_cast<size_t>(sp.top_k) < V) ? static_cast<size_t>(sp.top_k) : V;

    if (sp.top_p > 0.0f && sp.top_p < 1.0f) {
        order.resize(V);
        std::iota(order.begin(), order.end(), 0);
        std::sort(order.begin(), order.end(),
                  [&](size_t a, size_t b) { return scores[a] > scores[b]; });

        float max_raw = scores[order[0]];
        raw_probs.resize(V);
        float raw_sum = 0.0f;
        for (size_t i = 0; i < V; ++i) {
            float e = (scores[order[i]] <= -1e8f) ? 0.0f : std::exp(scores[order[i]] - max_raw);
            raw_probs[i] = e;
            raw_sum += e;
        }
        float inv_sum = 1.0f / std::max(raw_sum, 1e-9f);
        float cum = 0.0f;
        size_t keep_p = 1;
        for (size_t i = 0; i < V; ++i) {
            float prev_cum = cum;
            cum += raw_probs[i] * inv_sum;
            if (i == 0 || prev_cum <= sp.top_p) {
                keep_p = i + 1;
            } else {
                break;
            }
        }
        size_t eff_k = std::min(k, keep_p);
        idx.assign(order.begin(), order.begin() + static_cast<std::ptrdiff_t>(eff_k));
        for (size_t id : idx) {
            if (scores[id] > -1e8f) scores[id] *= inv_t;
        }
        k = eff_k;
    } else {
        idx.resize(V);
        std::iota(idx.begin(), idx.end(), 0);
        std::partial_sort(idx.begin(), idx.begin() + static_cast<std::ptrdiff_t>(k), idx.end(),
                          [&](size_t a, size_t b) { return scores[a] > scores[b]; });
        idx.resize(k);
        for (size_t id : idx) {
            if (scores[id] > -1e8f) scores[id] *= inv_t;
        }
    }

    // 6. Softmax + multinomial sample
    float max_l = scores[idx[0]];
    probs.resize(k);
    float sum = 0.0f;
    for (size_t i = 0; i < k; ++i) {
        probs[i] = (scores[idx[i]] <= -1e8f) ? 0.0f : std::exp(scores[idx[i]] - max_l);
        sum += probs[i];
    }
    if (sum <= 1e-9f) return static_cast<int32_t>(idx[0]);
    for (float &p : probs) p /= sum;

    std::discrete_distribution<size_t> dist(probs.begin(), probs.end());
    return static_cast<int32_t>(idx[dist(rng)]);
}

static bool load_prompt_from_ref_cache(const std::string &path, std::vector<int32_t> &prompt_out) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    char magic[4]{};
    uint32_t ver = 0, n_prompt = 0;
    f.read(magic, 4);
    f.read(reinterpret_cast<char *>(&ver), 4);
    f.read(reinterpret_cast<char *>(&n_prompt), 4);
    if (!f || std::memcmp(magic, "SREF", 4) != 0 || ver != 1 || n_prompt == 0 || n_prompt > 1000000) return false;
    prompt_out.resize(n_prompt);
    f.read(reinterpret_cast<char *>(prompt_out.data()), static_cast<std::streamsize>(n_prompt * sizeof(int32_t)));
    return static_cast<bool>(f);
}

struct T2SModel {
    T2SConfig cfg;
    ggml_backend_t backend = nullptr;
    bool owns_backend = true;
    bool is_cuda = false;
    ggml_context *ctx_w = nullptr;
    ggml_backend_buffer_t buf_w = nullptr;

    // Persistent KV-cache allocated once on backend:
    //   k_cache: [Dh, max_seq, H] F16
    //   v_cache: [Dh, max_seq, H] F32 (enables zero-transpose ggml_out_prod + ggml_set_rows + CUDA Graphs!)
    int32_t max_seq = 1024;
    ggml_context *ctx_kv = nullptr;
    ggml_backend_buffer_t buf_kv = nullptr;
    std::vector<ggml_tensor *> k_cache; // each [Dh, max_seq, H] F16
    std::vector<ggml_tensor *> v_cache; // each [Dh, max_seq, H] F32

    // Persistent per-bucket decode graphs (zero per-token ggml_init/alloc + permanent per-bucket CUDA Graphs)
    struct DecodeBucketGraph {
        int kv_cap = 0;
        std::vector<uint8_t> gbuf;
        ggml_context *ctx = nullptr;
        ggml_cgraph *gf = nullptr;
        ggml_gallocr_t allocr = nullptr;
        ggml_tensor *inp = nullptr;
        ggml_tensor *msk = nullptr;
        ggml_tensor *t_kv_pos = nullptr;
        ggml_tensor *logits = nullptr;
    };
    std::map<int, DecodeBucketGraph> decode_buckets;

    // Single shared persistent graph allocator (shared across prefill, decode, and optionally SoVITS)
    ggml_gallocr_t work_allocr = nullptr;
    bool owns_allocr = true;
    std::vector<uint8_t> graph_gbuf;

    ggml_tensor *ar_text_emb = nullptr;
    ggml_tensor *ar_text_alpha = nullptr;
    ggml_tensor *ar_audio_emb = nullptr;
    ggml_tensor *ar_audio_alpha = nullptr;
    ggml_tensor *bert_proj_b = nullptr;
    ggml_tensor *ar_predict_w = nullptr;
    std::vector<T2SLayer> layers;

    float text_alpha = 1.0f;
    float audio_alpha = 1.0f;
    std::vector<float> text_emb_cpu;
    std::vector<float> audio_emb_cpu;
    std::vector<float> bert_bias_cpu;
    std::vector<float> text_pe_table;  // [max_seq, D] precomputed alpha * sin/cos PE
    std::vector<float> audio_pe_table; // [max_seq, D] precomputed alpha * sin/cos PE

    bool load(const std::string &path, bool use_cuda, int n_threads, int32_t max_seq_len = 1024,
              ggml_backend_t shared_backend = nullptr, bool shared_is_cuda = false,
              ggml_gallocr_t shared_allocr = nullptr) {
        max_seq = max_seq_len;
        if (shared_backend) {
            backend = shared_backend;
            owns_backend = false;
            is_cuda = shared_is_cuda;
        } else {
            owns_backend = true;
#ifdef GGML_USE_CUDA
            if (use_cuda) {
                backend = ggml_backend_cuda_init(0);
                if (backend) {
                    is_cuda = true;
                    std::cerr << "[t2s_ggml] Using CUDA backend (GPU 0)\n";
                }
            }
#else
            (void)use_cuda;
#endif
            if (!backend) {
                backend = ggml_backend_cpu_init();
                ggml_backend_cpu_set_n_threads(backend, n_threads);
                is_cuda = false;
                std::cerr << "[t2s_ggml] Using CPU backend (" << n_threads << " threads)\n";
            }
        }

        gguf_init_params params{true, &ctx_w};
        gguf_context *gctx = gguf_init_from_file(path.c_str(), params);
        if (!gctx) {
            std::cerr << "[t2s_ggml] Failed to load GGUF: " << path << "\n";
            return false;
        }

        auto get_u32 = [&](const char *k, int32_t def) -> int32_t {
            int64_t id = gguf_find_key(gctx, k);
            return id >= 0 ? static_cast<int32_t>(gguf_get_val_u32(gctx, id)) : def;
        };
        cfg.n_layer            = get_u32("gsv2.n_layer", 24);
        cfg.n_head             = get_u32("gsv2.n_head", 16);
        cfg.hidden_dim         = get_u32("gsv2.hidden_dim", 512);
        cfg.ffn_dim            = get_u32("gsv2.ffn_dim", 2048);
        cfg.vocab_size         = get_u32("gsv2.vocab_size", 1025);
        cfg.phoneme_vocab_size = get_u32("gsv2.phoneme_vocab_size", 732);
        cfg.eos_token          = get_u32("gsv2.eos_token", 1024);

        buf_w = ggml_backend_alloc_ctx_tensors(ctx_w, backend);
        if (!buf_w) { gguf_free(gctx); return false; }

        FILE *fp = std::fopen(path.c_str(), "rb");
        if (!fp) { gguf_free(gctx); return false; }
        size_t data_off = gguf_get_data_offset(gctx);
        int64_t n_tensors = gguf_get_n_tensors(gctx);
        std::vector<uint8_t> staging;
        for (int64_t i = 0; i < n_tensors; ++i) {
            const char *name = gguf_get_tensor_name(gctx, i);
            ggml_tensor *t = ggml_get_tensor(ctx_w, name);
            size_t nbytes = ggml_nbytes(t);
            staging.resize(nbytes);
            std::fseek(fp, static_cast<long>(data_off + gguf_get_tensor_offset(gctx, i)), SEEK_SET);
            if (std::fread(staging.data(), 1, nbytes, fp) != nbytes) {
                std::fclose(fp); gguf_free(gctx); return false;
            }
            ggml_backend_tensor_set(t, staging.data(), 0, nbytes);
        }
        std::fclose(fp);
        gguf_free(gctx);

        auto req = [&](const std::string &name) -> ggml_tensor * {
            return ggml_get_tensor(ctx_w, name.c_str());
        };
        ar_text_emb    = req("ar_text_emb.weight");
        ar_text_alpha  = req("ar_text_pos.alpha");
        ar_audio_emb   = req("ar_audio_emb.weight");
        ar_audio_alpha = req("ar_audio_pos.alpha");
        bert_proj_b    = req("bert_proj.bias");
        ar_predict_w   = req("ar_predict.weight");

        layers.resize(cfg.n_layer);
        for (int i = 0; i < cfg.n_layer; ++i) {
            std::string p = "blk." + std::to_string(i) + ".";
            layers[i].qkv_w   = req(p + "qkv.weight");
            layers[i].qkv_b   = req(p + "qkv.bias");
            layers[i].out_w   = req(p + "out_proj.weight");
            layers[i].out_b   = req(p + "out_proj.bias");
            layers[i].norm1_w = req(p + "norm1.weight");
            layers[i].norm1_b = req(p + "norm1.bias");
            layers[i].mlp0_w  = req(p + "mlp0.weight");
            layers[i].mlp0_b  = req(p + "mlp0.bias");
            layers[i].mlp2_w  = req(p + "mlp2.weight");
            layers[i].mlp2_b  = req(p + "mlp2.bias");
            layers[i].norm2_w = req(p + "norm2.weight");
            layers[i].norm2_b = req(p + "norm2.bias");
        }

        if (!ar_text_emb || !ar_text_alpha || !ar_audio_emb || !ar_audio_alpha || !bert_proj_b || !ar_predict_w) {
            std::cerr << "[t2s_ggml] ERROR: missing required root tensors in GGUF\n";
            return false;
        }
        for (int i = 0; i < cfg.n_layer; ++i) {
            const auto &ly = layers[i];
            if (!ly.qkv_w || !ly.qkv_b || !ly.out_w || !ly.out_b ||
                !ly.norm1_w || !ly.norm1_b || !ly.mlp0_w || !ly.mlp0_b ||
                !ly.mlp2_w || !ly.mlp2_b || !ly.norm2_w || !ly.norm2_b) {
                std::cerr << "[t2s_ggml] ERROR: missing tensor in layer " << i << "\n";
                return false;
            }
        }
        ggml_backend_tensor_get(ar_text_alpha, &text_alpha, 0, sizeof(float));
        ggml_backend_tensor_get(ar_audio_alpha, &audio_alpha, 0, sizeof(float));
        text_emb_cpu.resize(static_cast<size_t>(cfg.phoneme_vocab_size) * cfg.hidden_dim);
        audio_emb_cpu.resize(static_cast<size_t>(cfg.vocab_size) * cfg.hidden_dim);
        bert_bias_cpu.resize(cfg.hidden_dim);
        ggml_backend_tensor_get(ar_text_emb, text_emb_cpu.data(), 0, text_emb_cpu.size() * sizeof(float));
        ggml_backend_tensor_get(ar_audio_emb, audio_emb_cpu.data(), 0, audio_emb_cpu.size() * sizeof(float));
        ggml_backend_tensor_get(bert_proj_b, bert_bias_cpu.data(), 0, bert_bias_cpu.size() * sizeof(float));

        // Precompute sinusoidal PE tables once at load (zero sin/cos/exp per decode token)
        {
            const int D = cfg.hidden_dim;
            text_pe_table.assign(static_cast<size_t>(max_seq) * D, 0.0f);
            audio_pe_table.assign(static_cast<size_t>(max_seq) * D, 0.0f);
            std::vector<float> div_term(D / 2);
            const float log_step = -(std::log(10000.0f) / static_cast<float>(D));
            for (int j = 0; j < D; j += 2) div_term[j / 2] = std::exp(static_cast<float>(j) * log_step);
            for (int pos = 0; pos < max_seq; ++pos) {
                float *tp = &text_pe_table[static_cast<size_t>(pos) * D];
                float *ap = &audio_pe_table[static_cast<size_t>(pos) * D];
                for (int j = 0; j < D; j += 2) {
                    float ang = static_cast<float>(pos) * div_term[j / 2];
                    float s = std::sin(ang), c = std::cos(ang);
                    tp[j] = text_alpha * s;   tp[j + 1] = text_alpha * c;
                    ap[j] = audio_alpha * s;  ap[j + 1] = audio_alpha * c;
                }
            }
        }

        // Persistent F16 KV-cache (~70 MB at max_seq=1500)
        const int Dh = cfg.hidden_dim / cfg.n_head;
        const int H  = cfg.n_head;
        size_t kv_meta = ggml_tensor_overhead() * static_cast<size_t>(cfg.n_layer * 2 + 4);
        ggml_init_params kv_p{kv_meta, nullptr, true};
        ctx_kv = ggml_init(kv_p);
        k_cache.resize(cfg.n_layer);
        v_cache.resize(cfg.n_layer);
        for (int i = 0; i < cfg.n_layer; ++i) {
            k_cache[i] = ggml_new_tensor_3d(ctx_kv, GGML_TYPE_F16, Dh, max_seq, H);
            v_cache[i] = ggml_new_tensor_3d(ctx_kv, GGML_TYPE_F32, Dh, max_seq, H);
        }
        buf_kv = ggml_backend_alloc_ctx_tensors(ctx_kv, backend);
        if (!buf_kv) return false;
        ggml_backend_buffer_clear(buf_kv, 0);

        // Single shared persistent graph allocator & metadata scratch buffer
        if (shared_allocr) {
            work_allocr = shared_allocr;
            owns_allocr = false;
        } else {
            ggml_backend_buffer_type_t buft = ggml_backend_get_default_buffer_type(backend);
            work_allocr = ggml_gallocr_new(buft);
            owns_allocr = true;
        }
        size_t mem_sz = ggml_tensor_overhead() * 2048 + ggml_graph_overhead_custom(4096, false);
        graph_gbuf.resize(mem_sz);
        return work_allocr != nullptr;
    }

    static void add_sin_pe(float *dst, int pos, int dim, float alpha) {
        for (int j = 0; j < dim; j += 2) {
            float div = std::exp(static_cast<float>(j) * -(std::log(10000.0f) / static_cast<float>(dim)));
            float ang = static_cast<float>(pos) * div;
            dst[j]     += alpha * std::sin(ang);
            dst[j + 1] += alpha * std::cos(ang);
        }
    }

    // Prefill: processes full prompt (text + audio) and writes K/V into F16 cache[0..L-1]
    std::vector<float> prefill(const std::vector<int32_t> &text_ids,
                               const std::vector<int32_t> &audio_ids) {
        const int x_len = static_cast<int>(text_ids.size());
        const int y_len = static_cast<int>(audio_ids.size());
        const int L = x_len + y_len;
        if (L <= 0 || L > max_seq) {
            std::cerr << "[t2s_ggml] ERROR: prefill length " << L << " exceeds max_seq " << max_seq << "\n";
            return {};
        }
        const int D = cfg.hidden_dim;
        const int H = cfg.n_head;
        const int Dh = D / H;
        const float scale = 1.0f / std::sqrt(static_cast<float>(Dh));

        std::vector<float> h_in(static_cast<size_t>(L) * D, 0.0f);
        for (int t = 0; t < x_len; ++t) {
            int32_t tid = std::max(0, std::min(text_ids[t], cfg.phoneme_vocab_size - 1));
            float *row = &h_in[static_cast<size_t>(t) * D];
            const float *emb = &text_emb_cpu[static_cast<size_t>(tid) * D];
            const float *pe  = &text_pe_table[static_cast<size_t>(t) * D];
            for (int j = 0; j < D; ++j) row[j] = emb[j] + bert_bias_cpu[j] + pe[j];
        }
        for (int t = 0; t < y_len; ++t) {
            int32_t aid = std::max(0, std::min(audio_ids[t], cfg.vocab_size - 1));
            float *row = &h_in[static_cast<size_t>(x_len + t) * D];
            const float *emb = &audio_emb_cpu[static_cast<size_t>(aid) * D];
            const float *pe  = &audio_pe_table[static_cast<size_t>(t) * D];
            for (int j = 0; j < D; ++j) row[j] = emb[j] + pe[j];
        }

        std::vector<float> mask_data(static_cast<size_t>(L) * L, -1e9f);
        for (int q = 0; q < x_len; ++q)
            for (int k = 0; k < x_len; ++k)
                mask_data[static_cast<size_t>(q) * L + k] = 0.0f;
        for (int q = x_len; q < L; ++q)
            for (int k = 0; k <= q; ++k)
                mask_data[static_cast<size_t>(q) * L + k] = 0.0f;

        ggml_init_params gparams{graph_gbuf.size(), graph_gbuf.data(), true};
        ggml_context *ctx = ggml_init(gparams);
        ggml_cgraph *gf = ggml_new_graph_custom(ctx, 4096, false);

        ggml_tensor *inp = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, D, L);
        ggml_tensor *msk = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, L, L);
        ggml_tensor *h = inp;

        for (int i = 0; i < cfg.n_layer; ++i) {
            const auto &ly = layers[i];
            ggml_tensor *res = h;

            ggml_tensor *qkv = ggml_add(ctx, ggml_mul_mat(ctx, ly.qkv_w, h), ly.qkv_b);
            ggml_tensor *q = ggml_view_2d(ctx, qkv, D, L, qkv->nb[1], 0);
            ggml_tensor *k = ggml_view_2d(ctx, qkv, D, L, qkv->nb[1], static_cast<size_t>(D) * sizeof(float));
            ggml_tensor *v = ggml_view_2d(ctx, qkv, D, L, qkv->nb[1], static_cast<size_t>(2 * D) * sizeof(float));

            q = ggml_permute(ctx, ggml_reshape_3d(ctx, ggml_cont(ctx, q), Dh, H, L), 0, 2, 1, 3); // [Dh, L, H]
            k = ggml_permute(ctx, ggml_reshape_3d(ctx, ggml_cont(ctx, k), Dh, H, L), 0, 2, 1, 3); // [Dh, L, H]
            ggml_tensor *v_3d = ggml_reshape_3d(ctx, ggml_cont(ctx, v), Dh, H, L);
            ggml_tensor *v_nc = ggml_permute(ctx, v_3d, 0, 2, 1, 3); // [Dh, L, H]
            ggml_tensor *v_t  = ggml_cont(ctx, ggml_permute(ctx, v_3d, 1, 2, 0, 3)); // [L, Dh, H]

            // Store into persistent F16 KV-cache slices [0..L-1] (both [Dh, max_seq, H])
            ggml_tensor *kc_dst = ggml_view_3d(ctx, k_cache[i], Dh, L, H, k_cache[i]->nb[1], k_cache[i]->nb[2], 0);
            ggml_tensor *vc_dst = ggml_view_3d(ctx, v_cache[i], Dh, L, H, v_cache[i]->nb[1], v_cache[i]->nb[2], 0);
            ggml_build_forward_expand(gf, ggml_cpy(ctx, k, kc_dst));
            ggml_build_forward_expand(gf, ggml_cpy(ctx, v_nc, vc_dst));

            ggml_tensor *kq = ggml_mul_mat(ctx, k, q);
            kq = ggml_soft_max_ext(ctx, kq, msk, scale, 0.0f);
            ggml_tensor *kqv = ggml_mul_mat(ctx, v_t, kq);
            ggml_tensor *attn = ggml_reshape_2d(ctx, ggml_cont(ctx, ggml_permute(ctx, kqv, 0, 2, 1, 3)), D, L);

            ggml_tensor *proj = ggml_add_inplace(ctx, ggml_mul_mat(ctx, ly.out_w, attn), ly.out_b);
            h = ggml_add_inplace(ctx, proj, res);
            h = ggml_add_inplace(ctx, ggml_mul_inplace(ctx, ggml_norm_inplace(ctx, h, 1e-5f), ly.norm1_w), ly.norm1_b);

            ggml_tensor *mlp = ggml_relu_inplace(ctx, ggml_add_inplace(ctx, ggml_mul_mat(ctx, ly.mlp0_w, h), ly.mlp0_b));
            mlp = ggml_add_inplace(ctx, ggml_mul_mat(ctx, ly.mlp2_w, mlp), ly.mlp2_b);
            h = ggml_add_inplace(ctx, mlp, h);
            h = ggml_add_inplace(ctx, ggml_mul_inplace(ctx, ggml_norm_inplace(ctx, h, 1e-5f), ly.norm2_w), ly.norm2_b);
        }

        ggml_tensor *last_h = ggml_view_1d(ctx, h, D, static_cast<size_t>(L - 1) * h->nb[1]);
        ggml_tensor *logits = ggml_mul_mat(ctx, ar_predict_w, last_h);
        ggml_build_forward_expand(gf, logits);

        if (!ggml_gallocr_alloc_graph(work_allocr, gf)) { ggml_free(ctx); return {}; }
        ggml_backend_tensor_set_async(backend, inp, h_in.data(), 0, h_in.size() * sizeof(float));
        ggml_backend_tensor_set_async(backend, msk, mask_data.data(), 0, mask_data.size() * sizeof(float));
        ggml_backend_graph_compute_async(backend, gf);

        std::vector<float> out(cfg.vocab_size);
        ggml_backend_tensor_get_async(backend, logits, out.data(), 0, out.size() * sizeof(float));
        ggml_backend_synchronize(backend);
        ggml_free(ctx);
        return out;
    }

    int select_kv_bucket(int kv_len) const {
        static const int buckets[] = {256, 384, 512, 768, 1024};
        for (int b : buckets) {
            if (kv_len <= b && b <= max_seq) return b;
        }
        return max_seq;
    }

    // Pre-build & capture CUDA Graphs for all KV buckets at startup (eliminates first-request stalls)
    void warmup_buckets() {
        static const int buckets[] = {256, 384, 512, 768, 1024};
        for (int b : buckets) {
            if (b <= max_seq) {
                (void)decode_step(0, 0, b - 1);
            }
        }
    }

    // Lazily build and permanently cache a decode_step graph for a fixed kv_cap bucket.
    // Dedicated allocator + stable tensor/node pointers => zero per-token graph build/alloc
    // AND permanent per-(voice, bucket) CUDA Graph replay with zero v_cache transpose!
    DecodeBucketGraph *get_or_build_decode_bucket(int kv_cap) {
        auto it = decode_buckets.find(kv_cap);
        if (it != decode_buckets.end()) return &it->second;

        const int D = cfg.hidden_dim;
        const int H = cfg.n_head;
        const int Dh = D / H;
        const float scale = 1.0f / std::sqrt(static_cast<float>(Dh));

        auto &bg = decode_buckets[kv_cap];
        bg.kv_cap = kv_cap;
        size_t mem_sz = ggml_tensor_overhead() * 2048 + ggml_graph_overhead_custom(4096, false);
        bg.gbuf.resize(mem_sz);

        ggml_init_params gparams{bg.gbuf.size(), bg.gbuf.data(), true};
        bg.ctx = ggml_init(gparams);
        bg.gf = ggml_new_graph_custom(bg.ctx, 4096, false);

        ggml_context *ctx = bg.ctx;
        ggml_cgraph *gf = bg.gf;

        bg.inp      = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, D, 1);
        bg.msk      = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, kv_cap, 1);
        bg.t_kv_pos = ggml_new_tensor_1d(ctx, GGML_TYPE_I64, 1);
        ggml_tensor *h = bg.inp;

        for (int i = 0; i < cfg.n_layer; ++i) {
            const auto &ly = layers[i];
            ggml_tensor *res = h;

            ggml_tensor *qkv = ggml_add_inplace(ctx, ggml_mul_mat(ctx, ly.qkv_w, h), ly.qkv_b); // [3D, 1]
            ggml_tensor *q = ggml_view_1d(ctx, qkv, D, 0);
            ggml_tensor *k = ggml_view_1d(ctx, qkv, D, static_cast<size_t>(D) * sizeof(float));
            ggml_tensor *v = ggml_view_1d(ctx, qkv, D, static_cast<size_t>(2 * D) * sizeof(float));

            // Zero-copy L=1 views: [D] contiguous == [Dh, 1, H] (CUDA Graph invariant!)
            q = ggml_reshape_3d(ctx, q, Dh, 1, H);
            k = ggml_reshape_3d(ctx, k, Dh, 1, H);
            v = ggml_reshape_3d(ctx, v, Dh, 1, H);

            // Dynamic row scatter into KV-cache via ggml_set_rows -> constant tensor pointers for 100% CUDA Graph replay
            ggml_build_forward_expand(gf, ggml_set_rows(ctx, k_cache[i], k, bg.t_kv_pos));
            ggml_build_forward_expand(gf, ggml_set_rows(ctx, v_cache[i], v, bg.t_kv_pos));

            // Attend over fixed bucket [0 .. kv_cap-1] masked to [0 .. kv_pos]
            ggml_tensor *k_view = ggml_view_3d(ctx, k_cache[i], Dh, kv_cap, H,
                k_cache[i]->nb[1], k_cache[i]->nb[2], 0);
            ggml_tensor *v_view = ggml_view_3d(ctx, v_cache[i], Dh, kv_cap, H,
                v_cache[i]->nb[1], v_cache[i]->nb[2], 0);

            ggml_tensor *kq   = ggml_mul_mat(ctx, k_view, q); // [kv_cap, 1, H]
            kq = ggml_soft_max_ext(ctx, kq, bg.msk, scale, 0.0f);
            // Zero-copy reshape [kv_cap, 1, H] -> [1, kv_cap, H] + ggml_out_prod(v_view, kq_r):
            // Single cublasSgemmStridedBatched with ZERO transpose and ZERO ggml_cont!
            ggml_tensor *kq_r = ggml_reshape_3d(ctx, kq, 1, kv_cap, H);
            ggml_tensor *kqv  = ggml_out_prod(ctx, v_view, kq_r); // [Dh, 1, H]
            ggml_tensor *attn = ggml_reshape_2d(ctx, kqv, D, 1);

            ggml_tensor *proj = ggml_add_inplace(ctx, ggml_mul_mat(ctx, ly.out_w, attn), ly.out_b);
            h = ggml_add_inplace(ctx, proj, res);
            h = ggml_add_inplace(ctx, ggml_mul_inplace(ctx, ggml_norm_inplace(ctx, h, 1e-5f), ly.norm1_w), ly.norm1_b);

            ggml_tensor *mlp = ggml_relu_inplace(ctx, ggml_add_inplace(ctx, ggml_mul_mat(ctx, ly.mlp0_w, h), ly.mlp0_b));
            mlp = ggml_add_inplace(ctx, ggml_mul_mat(ctx, ly.mlp2_w, mlp), ly.mlp2_b);
            h = ggml_add_inplace(ctx, mlp, h);
            h = ggml_add_inplace(ctx, ggml_mul_inplace(ctx, ggml_norm_inplace(ctx, h, 1e-5f), ly.norm2_w), ly.norm2_b);
        }

        ggml_tensor *last_h = ggml_view_1d(ctx, h, D, 0);
        bg.logits = ggml_mul_mat(ctx, ar_predict_w, last_h);
        ggml_build_forward_expand(gf, bg.logits);

        ggml_backend_buffer_type_t buft = ggml_backend_get_default_buffer_type(backend);
        bg.allocr = ggml_gallocr_new(buft);
        if (!bg.allocr || !ggml_gallocr_alloc_graph(bg.allocr, bg.gf)) {
            if (bg.allocr) ggml_gallocr_free(bg.allocr);
            ggml_free(bg.ctx);
            decode_buckets.erase(kv_cap);
            return nullptr;
        }
        // Unique non-zero graph UID -> O(1) CUDA Graph reuse (skips 400-node compatibility + memcmp every token!)
        static std::atomic<uint64_t> next_graph_uid{1};
        ggml_graph_set_uid(bg.gf, next_graph_uid.fetch_add(1, std::memory_order_relaxed));
        return &bg;
    }

    // Incremental 1-token KV-cache decode step using cached bucket graph + CUDA Graphs
    std::vector<float> decode_step(int32_t audio_token, int audio_pos, int kv_pos) {
        const int D = cfg.hidden_dim;
        if (kv_pos < 0 || kv_pos >= max_seq) {
            std::cerr << "[t2s_ggml] ERROR: kv_pos " << kv_pos << " out of bounds [0," << max_seq << ")\n";
            return {};
        }
        const int kv_len = kv_pos + 1;
        const int kv_cap = select_kv_bucket(kv_len);

        DecodeBucketGraph *bg = get_or_build_decode_bucket(kv_cap);
        if (!bg) return {};

        int32_t aid = std::max(0, std::min(audio_token, cfg.vocab_size - 1));
        thread_local std::vector<float> h_in;
        h_in.resize(D);
        const float *emb = &audio_emb_cpu[static_cast<size_t>(aid) * D];
        if (audio_pos >= 0 && audio_pos < max_seq) {
            const float *pe = &audio_pe_table[static_cast<size_t>(audio_pos) * D];
            for (int j = 0; j < D; ++j) h_in[j] = emb[j] + pe[j];
        } else {
            std::memcpy(h_in.data(), emb, static_cast<size_t>(D) * sizeof(float));
            add_sin_pe(h_in.data(), audio_pos, D, audio_alpha);
        }

        thread_local std::vector<float> mask_data;
        if (static_cast<int>(mask_data.size()) < kv_cap) mask_data.resize(static_cast<size_t>(kv_cap));
        std::fill_n(mask_data.data(), kv_len, 0.0f);
        if (kv_len < kv_cap) std::fill_n(mask_data.data() + kv_len, kv_cap - kv_len, -1e9f);

        int64_t pos64 = static_cast<int64_t>(kv_pos);
        ggml_backend_tensor_set_async(backend, bg->inp, h_in.data(), 0, h_in.size() * sizeof(float));
        ggml_backend_tensor_set_async(backend, bg->msk, mask_data.data(), 0, static_cast<size_t>(kv_cap) * sizeof(float));
        ggml_backend_tensor_set_async(backend, bg->t_kv_pos, &pos64, 0, sizeof(int64_t));
        ggml_backend_graph_compute_async(backend, bg->gf);

        std::vector<float> out(cfg.vocab_size);
        ggml_backend_tensor_get_async(backend, bg->logits, out.data(), 0, out.size() * sizeof(float));
        ggml_backend_synchronize(backend);
        return out;
    }

    ~T2SModel() {
        for (auto &kv : decode_buckets) {
            if (kv.second.allocr) ggml_gallocr_free(kv.second.allocr);
            if (kv.second.ctx) ggml_free(kv.second.ctx);
        }
        decode_buckets.clear();
        if (work_allocr && owns_allocr) ggml_gallocr_free(work_allocr);
        if (buf_kv) ggml_backend_buffer_free(buf_kv);
        if (ctx_kv) ggml_free(ctx_kv);
        if (buf_w) ggml_backend_buffer_free(buf_w);
        if (ctx_w) ggml_free(ctx_w);
        if (backend && owns_backend) ggml_backend_free(backend);
    }
};

[[maybe_unused]] static std::vector<int32_t> parse_csv_ints(const std::string &s) {
    std::vector<int32_t> out;
    std::stringstream ss(s);
    std::string tok;
    while (std::getline(ss, tok, ',')) if (!tok.empty()) out.push_back(std::atoi(tok.c_str()));
    return out;
}

#ifndef STARLIGHT_NO_MAIN
int main(int argc, char **argv) {
    std::string model_path, ref_cache_path, dump_logits_path, dump_tokens_path;
    std::string text_csv = "3,7,11,2";
    std::string audio_csv = "5,19,42";
    bool use_cuda = true;
    int n_threads = 4;
    int max_tokens = 1;
    SampleParams sp;

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--model" && i + 1 < argc) model_path = argv[++i];
        else if (a == "--ref-cache" && i + 1 < argc) ref_cache_path = argv[++i];
        else if (a == "--text-ids" && i + 1 < argc) text_csv = argv[++i];
        else if (a == "--audio-ids" && i + 1 < argc) audio_csv = argv[++i];
        else if (a == "--max-tokens" && i + 1 < argc) max_tokens = std::atoi(argv[++i]);
        else if (a == "--top-k" && i + 1 < argc) sp.top_k = std::atoi(argv[++i]);
        else if (a == "--top-p" && i + 1 < argc) sp.top_p = std::strtof(argv[++i], nullptr);
        else if (a == "--temp" && i + 1 < argc) sp.temperature = std::strtof(argv[++i], nullptr);
        else if (a == "--rep-penalty" && i + 1 < argc) sp.repetition_penalty = std::strtof(argv[++i], nullptr);
        else if (a == "--seed" && i + 1 < argc) sp.seed = static_cast<uint32_t>(std::strtoul(argv[++i], nullptr, 10));
        else if (a == "--greedy") sp.greedy = true;
        else if (a == "--dump-logits" && i + 1 < argc) dump_logits_path = argv[++i];
        else if (a == "--dump-tokens" && i + 1 < argc) dump_tokens_path = argv[++i];
        else if (a == "--cpu") use_cuda = false;
        else if (a == "--threads" && i + 1 < argc) n_threads = std::atoi(argv[++i]);
    }
    if (model_path.empty()) {
        std::cerr << "Usage: t2s_ggml --model <file.gguf> [--max-tokens 64] [--greedy] [--cpu]\n";
        return 1;
    }

    auto text_ids = parse_csv_ints(text_csv);
    auto audio_ids = parse_csv_ints(audio_csv);
    if (!ref_cache_path.empty()) {
        if (!load_prompt_from_ref_cache(ref_cache_path, audio_ids)) {
            std::cerr << "[t2s_ggml] Failed to read ref cache: " << ref_cache_path << "\n";
            return 1;
        }
    }

    T2SModel m;
    auto t0 = std::chrono::steady_clock::now();
    if (!m.load(model_path, use_cuda, n_threads, std::max(1500, static_cast<int>(text_ids.size() + audio_ids.size()) + max_tokens + 16))) {
        return 1;
    }
    double load_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();

    std::mt19937 rng(sp.seed);
    auto t1 = std::chrono::steady_clock::now();
    auto logits = m.prefill(text_ids, audio_ids);
    double prefill_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t1).count();

    std::vector<int32_t> generated;
    std::vector<int32_t> history = audio_ids;
    bool eos_hit = false;
    bool argmax_eos = false;

    int32_t tok = sample_token(logits, history, sp, m.cfg.eos_token, 0, rng, &argmax_eos);
    if (tok == m.cfg.eos_token || argmax_eos) {
        eos_hit = true;
    } else {
        generated.push_back(tok);
        history.push_back(tok);
    }

    int kv_pos = static_cast<int>(text_ids.size() + audio_ids.size());
    int audio_pos = static_cast<int>(audio_ids.size());

    auto t2 = std::chrono::steady_clock::now();
    for (int step = 1; step < max_tokens && !eos_hit; ++step) {
        logits = m.decode_step(tok, audio_pos, kv_pos);
        ++kv_pos;
        ++audio_pos;
        tok = sample_token(logits, history, sp, m.cfg.eos_token, step, rng, &argmax_eos);
        if (tok == m.cfg.eos_token || argmax_eos) {
            eos_hit = true;
            break;
        }
        generated.push_back(tok);
        history.push_back(tok);
    }
    double decode_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t2).count();
    int decode_steps = std::max(0, static_cast<int>(generated.size()) - 1);
    double tok_s = (decode_steps > 0 && decode_ms > 0.0) ? (decode_steps * 1000.0 / decode_ms) : 0.0;

    int top1 = static_cast<int>(std::max_element(logits.begin(), logits.end()) - logits.begin());
    std::cout << "{\"load_ms\":" << load_ms
              << ",\"prefill_ms\":" << prefill_ms
              << ",\"decode_ms\":" << decode_ms
              << ",\"n_tokens\":" << generated.size()
              << ",\"tok_per_sec\":" << tok_s
              << ",\"eos_hit\":" << (eos_hit ? "true" : "false")
              << ",\"top1\":" << top1
              << ",\"max_logit\":" << logits[top1] << "}\n";

    if (!dump_logits_path.empty()) {
        FILE *f = std::fopen(dump_logits_path.c_str(), "wb");
        if (f) { std::fwrite(logits.data(), sizeof(float), logits.size(), f); std::fclose(f); }
    }
    if (!dump_tokens_path.empty()) {
        FILE *f = std::fopen(dump_tokens_path.c_str(), "wb");
        if (f) { std::fwrite(generated.data(), sizeof(int32_t), generated.size(), f); std::fclose(f); }
    }
    return 0;
}

#endif // STARLIGHT_NO_MAIN
