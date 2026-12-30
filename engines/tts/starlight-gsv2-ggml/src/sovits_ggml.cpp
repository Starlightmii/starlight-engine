// sovits_ggml.cpp (v4) — Complete Native C++20 + ggml CUDA/CPU GPT-SoVITS v2ProPlus Stage-2 Engine
// Implements full SynthesizerTrn.decode():
//   1. quantizer.decode(codes) + 2x nearest upsample
//   2. enc_p: ssl_proj -> encoder_ssl -> text_embedding -> encoder_text -> MRTE -> encoder2 -> [speed interp] -> proj
//   3. z_p = m_p + randn * exp(logs_p) * noise_scale
//   4. flow: reverse ResidualCouplingBlock (Flip + WN gated dilated conv, mean_only=True)
//   5. dec:  HiFi-GAN Generator (conv_pre + cond(ge) -> 5x ConvTranspose1d + ResBlock1 -> conv_post -> tanh)
// Zero PyTorch, zero ONNX Runtime, zero Python at runtime.

#include "ggml.h"
#include "ggml-alloc.h"
#include "ggml-backend.h"
#include "ggml-cpu.h"
#include "gguf.h"
#ifdef GGML_USE_CUDA
#include "ggml-cuda.h"
#endif

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <random>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace sovits_ns {

constexpr float LRELU_SLOPE = 0.1f;
constexpr float FINAL_LRELU_SLOPE = 0.01f;
constexpr float LN_EPS = 1e-5f;

std::vector<int> parse_csv_ints(const std::string &s) {
    std::vector<int> out;
    std::stringstream ss(s);
    std::string tok;
    while (std::getline(ss, tok, ',')) {
        if (!tok.empty()) out.push_back(std::stoi(tok));
    }
    return out;
}

std::string kv_str(const gguf_context *ctx, const char *key, const std::string &def) {
    int64_t idx = gguf_find_key(ctx, key);
    if (idx < 0) return def;
    return gguf_get_val_str(ctx, idx);
}

int kv_int(const gguf_context *ctx, const char *key, int def) {
    int64_t idx = gguf_find_key(ctx, key);
    if (idx < 0) return def;
    auto t = gguf_get_kv_type(ctx, idx);
    if (t == GGUF_TYPE_INT32)  return gguf_get_val_i32(ctx, idx);
    if (t == GGUF_TYPE_UINT32) return (int)gguf_get_val_u32(ctx, idx);
    if (t == GGUF_TYPE_INT64)  return (int)gguf_get_val_i64(ctx, idx);
    if (t == GGUF_TYPE_UINT64) return (int)gguf_get_val_u64(ctx, idx);
    return def;
}

struct SoVITSConfig {
    int sample_rate = 32000;
    int inter_channels = 192;
    int hidden_channels = 192;
    int filter_channels = 768;
    int n_heads = 2;
    int n_layers = 6;
    int kernel_size = 3;
    int window_size = 4;
    int gin_channels = 1024;
    int mrte_hidden = 512;
    int mrte_heads = 4;
    int n_flows = 4;
    int flow_layers = 4;
    int ups_init_ch = 768;
    std::vector<int> ups_rates = {10, 8, 2, 2, 2};
    std::vector<int> ups_kernels = {20, 16, 8, 2, 2};
    std::vector<int> res_kernels = {3, 7, 11};
    int res_dils[3] = {1, 3, 5};
};

struct SoVITSModel {
    SoVITSConfig cfg;
    ggml_backend_t backend = nullptr;
    bool owns_backend = true;
    bool is_cuda = false;
    ggml_backend_buffer_t weight_buf = nullptr;
    ggml_context *weight_ctx = nullptr;
    std::unordered_map<std::string, ggml_tensor *> w;
    ggml_context *poly_ctx = nullptr;
    ggml_backend_buffer_t poly_buf = nullptr;
    std::vector<ggml_tensor *> ups_poly_w;
    ggml_gallocr_t work_allocr = nullptr;
    bool owns_allocr = true;

    ~SoVITSModel() {
        if (work_allocr && owns_allocr) ggml_gallocr_free(work_allocr);
        if (poly_buf) ggml_backend_buffer_free(poly_buf);
        if (poly_ctx) ggml_free(poly_ctx);
        if (weight_buf) ggml_backend_buffer_free(weight_buf);
        if (weight_ctx) ggml_free(weight_ctx);
        if (backend && owns_backend) ggml_backend_free(backend);
    }

    ggml_tensor *get(const std::string &name) const {
        auto it = w.find(name);
        if (it == w.end()) {
            std::cerr << "ERROR: missing tensor: " << name << "\n";
            std::exit(1);
        }
        return it->second;
    }

    bool load(const std::string &path, bool use_cuda, int n_threads,
              ggml_backend_t shared_backend = nullptr, bool shared_is_cuda = false,
              ggml_gallocr_t shared_allocr = nullptr) {
        if (shared_backend) {
            backend = shared_backend;
            owns_backend = false;
            is_cuda = shared_is_cuda;
        } else {
            owns_backend = true;
#ifdef GGML_USE_CUDA
            if (use_cuda) {
                backend = ggml_backend_cuda_init(0);
                if (backend) is_cuda = true;
                else std::cerr << "WARN: CUDA init failed, falling back to CPU\n";
            }
#else
            (void)use_cuda;
#endif
            if (!backend) {
                backend = ggml_backend_cpu_init();
                ggml_backend_cpu_set_n_threads(backend, n_threads);
                is_cuda = false;
            }
        }

        ggml_context *meta_ctx = nullptr;
        gguf_init_params gp{};
        gp.no_alloc = true;
        gp.ctx = &meta_ctx;
        gguf_context *gctx = gguf_init_from_file(path.c_str(), gp);
        if (!gctx) {
            std::cerr << "ERROR: failed to open GGUF: " << path << "\n";
            return false;
        }

        cfg.sample_rate     = kv_int(gctx, "gsv2.sample_rate", 32000);
        cfg.inter_channels  = kv_int(gctx, "gsv2.inter_channels", 192);
        cfg.hidden_channels = kv_int(gctx, "gsv2.hidden_channels", 192);
        cfg.filter_channels = kv_int(gctx, "gsv2.filter_channels", 768);
        cfg.n_heads         = kv_int(gctx, "gsv2.n_heads", 2);
        cfg.n_layers        = kv_int(gctx, "gsv2.n_layers", 6);
        cfg.kernel_size     = kv_int(gctx, "gsv2.kernel_size", 3);
        cfg.window_size     = kv_int(gctx, "gsv2.window_size", 4);
        cfg.gin_channels    = kv_int(gctx, "gsv2.gin_channels", 1024);
        cfg.mrte_hidden     = kv_int(gctx, "gsv2.mrte_hidden", 512);
        cfg.mrte_heads      = kv_int(gctx, "gsv2.mrte_heads", 4);
        cfg.n_flows         = kv_int(gctx, "gsv2.n_flows", 4);
        cfg.flow_layers     = kv_int(gctx, "gsv2.flow_layers", 4);
        cfg.ups_init_ch     = kv_int(gctx, "gsv2.upsample_initial_channel", 768);
        cfg.ups_rates       = parse_csv_ints(kv_str(gctx, "gsv2.upsample_rates", "10,8,2,2,2"));
        cfg.ups_kernels     = parse_csv_ints(kv_str(gctx, "gsv2.upsample_kernels", "20,16,8,2,2"));
        cfg.res_kernels     = parse_csv_ints(kv_str(gctx, "gsv2.resblock_kernels", "3,7,11"));

        weight_ctx = meta_ctx;
        weight_buf = ggml_backend_alloc_ctx_tensors(weight_ctx, backend);
        if (!weight_buf) {
            std::cerr << "ERROR: failed to allocate weight buffer\n";
            gguf_free(gctx);
            return false;
        }

        std::ifstream fin(path, std::ios::binary);
        if (!fin) {
            std::cerr << "ERROR: cannot reopen GGUF\n";
            gguf_free(gctx);
            return false;
        }
        size_t data_off = gguf_get_data_offset(gctx);
        int64_t n_tensors = gguf_get_n_tensors(gctx);
        std::vector<uint8_t> tmp;
        for (int64_t i = 0; i < n_tensors; ++i) {
            const char *name = gguf_get_tensor_name(gctx, i);
            ggml_tensor *t = ggml_get_tensor(weight_ctx, name);
            size_t nb = ggml_nbytes(t);
            size_t off = data_off + gguf_get_tensor_offset(gctx, i);
            tmp.resize(nb);
            fin.seekg((std::streamoff)off, std::ios::beg);
            fin.read(reinterpret_cast<char *>(tmp.data()), (std::streamsize)nb);
            if (!fin) {
                std::cerr << "ERROR: truncated GGUF tensor: " << name << "\n";
                gguf_free(gctx);
                return false;
            }
            ggml_backend_tensor_set(t, tmp.data(), 0, nb);
            w[name] = t;
        }
        gguf_free(gctx);

        // Precompute polyphase F16 weights for dec.ups.* (replaces naive scalar conv_transpose_1d with cuBLAS Tensor Cores)
        {
            int n_ups = (int)cfg.ups_rates.size();
            ups_poly_w.assign(n_ups, nullptr);
            int n_poly = 0;
            for (int i = 0; i < n_ups; ++i) {
                int u = cfg.ups_rates[i];
                int k = cfg.ups_kernels[i];
                std::string wn = "dec.ups." + std::to_string(i) + ".weight";
                if (u > 0 && k > 0 && (k % u == 0) && w.count(wn)) ++n_poly;
            }
            if (n_poly > 0) {
                ggml_init_params pp{};
                pp.mem_size = ggml_tensor_overhead() * (size_t)(n_poly + 4) + 4096;
                pp.mem_buffer = nullptr;
                pp.no_alloc = true;
                poly_ctx = ggml_init(pp);
                struct PolyItem { int idx; ggml_tensor *src; ggml_tensor *dst; int u; int m; };
                std::vector<PolyItem> items;
                for (int i = 0; i < n_ups; ++i) {
                    int u = cfg.ups_rates[i];
                    int k = cfg.ups_kernels[i];
                    std::string wn = "dec.ups." + std::to_string(i) + ".weight";
                    if (u > 0 && k > 0 && (k % u == 0) && w.count(wn)) {
                        ggml_tensor *src = w.at(wn);
                        int64_t K = src->ne[0], OC = src->ne[1], IC = src->ne[2];
                        if (K == k) {
                            int M = k / u;
                            ggml_tensor *dst = ggml_new_tensor_3d(poly_ctx, GGML_TYPE_F16, M, IC, (int64_t)u * OC);
                            ups_poly_w[i] = dst;
                            items.push_back({i, src, dst, u, M});
                        }
                    }
                }
                poly_buf = ggml_backend_alloc_ctx_tensors(poly_ctx, backend);
                if (poly_buf) {
                    for (const auto &it : items) {
                        int64_t K = it.src->ne[0], OC = it.src->ne[1], IC = it.src->ne[2];
                        int S = it.u, M = it.m;
                        std::vector<float> src_f32((size_t)(K * OC * IC));
                        if (it.src->type == GGML_TYPE_F32) {
                            ggml_backend_tensor_get(it.src, src_f32.data(), 0, src_f32.size() * sizeof(float));
                        } else if (it.src->type == GGML_TYPE_F16) {
                            std::vector<ggml_fp16_t> src_f16((size_t)(K * OC * IC));
                            ggml_backend_tensor_get(it.src, src_f16.data(), 0, src_f16.size() * sizeof(ggml_fp16_t));
                            for (size_t z = 0; z < src_f16.size(); ++z) src_f32[z] = ggml_fp16_to_fp32(src_f16[z]);
                        } else {
                            ups_poly_w[it.idx] = nullptr;
                            continue;
                        }
                        std::vector<ggml_fp16_t> dst_f16((size_t)(M * IC * S * OC));
                        for (int64_t ic = 0; ic < IC; ++ic) {
                            for (int64_t oc = 0; oc < OC; ++oc) {
                                for (int r = 0; r < S; ++r) {
                                    int64_t c_poly = oc * S + r;
                                    for (int m = 0; m < M; ++m) {
                                        int q = M - 1 - m;
                                        float val = src_f32[(size_t)((m * S + r) + K * (oc + OC * ic))];
                                        dst_f16[(size_t)(q + M * (ic + IC * c_poly))] = ggml_fp32_to_fp16(val);
                                    }
                                }
                            }
                        }
                        ggml_backend_tensor_set(it.dst, dst_f16.data(), 0, dst_f16.size() * sizeof(ggml_fp16_t));
                    }
                } else {
                    ups_poly_w.assign(n_ups, nullptr);
                }
            }
        }

        if (shared_allocr) {
            work_allocr = shared_allocr;
            owns_allocr = false;
        } else {
            auto buft = ggml_backend_get_default_buffer_type(backend);
            work_allocr = ggml_gallocr_new(buft);
            owns_allocr = true;
        }
        return work_allocr != nullptr;
    }
};

// ---------------------------------------------------------------------------
// ggml building blocks (all 1D feature maps in [T, C] layout)
// ---------------------------------------------------------------------------
ggml_tensor *conv1d_fast_n1(ggml_context *ctx, ggml_tensor *w, ggml_tensor *x,
                            int stride, int pad, int dil) {
    // For batch N=1 ([T, IC]), ggml_mul_mat(im2col, w) ALREADY produces contiguous [OL, OC].
    // Skips ggml_conv_1d's unconditional ggml_cont(ggml_permute(...)) (~120 full-tensor GPU copies!).
    if (x->ne[2] == 1 && x->ne[3] == 1) {
        ggml_tensor *im2col = ggml_im2col(
            ctx, w, x, stride, 0, pad, 0, dil, 0, false,
            w->type == GGML_TYPE_BF16 ? GGML_TYPE_F32 : GGML_TYPE_F16
        );
        return ggml_mul_mat(
            ctx,
            ggml_reshape_2d(ctx, im2col, im2col->ne[0], im2col->ne[1]),
            ggml_reshape_2d(ctx, w, w->ne[0] * w->ne[1], w->ne[2])
        );
    }
    return ggml_conv_1d(ctx, w, x, stride, pad, dil);
}

ggml_tensor *conv1d_k(ggml_context *ctx, ggml_tensor *x, ggml_tensor *w,
                      ggml_tensor *b, int stride, int pad, int dil) {
    ggml_tensor *y = nullptr;
    if (w->ne[0] == 1 && stride == 1 && pad == 0 && dil == 1) {
        // Fast 1x1 conv via direct cuBLAS GEMM (skips im2col alloc + kernel)
        int64_t T = x->ne[0], IC = w->ne[1], OC = w->ne[2];
        ggml_tensor *w_2d = ggml_reshape_2d(ctx, w, IC, OC);
        ggml_tensor *x_t  = (T == 1) ? ggml_reshape_2d(ctx, x, IC, 1)
                                     : ggml_cont(ctx, ggml_transpose(ctx, x));
        ggml_tensor *z = ggml_mul_mat(ctx, w_2d, x_t); // [OC, T]
        y = (T == 1) ? ggml_reshape_2d(ctx, z, 1, OC)
                     : ggml_cont(ctx, ggml_transpose(ctx, z));
    } else {
        y = conv1d_fast_n1(ctx, w, x, stride, pad, dil);
    }
    if (b) {
        y = ggml_add_inplace(ctx, y, ggml_reshape_2d(ctx, b, 1, b->ne[0]));
    }
    return y;
}

ggml_tensor *conv_transpose1d_k(ggml_context *ctx, ggml_tensor *x, ggml_tensor *w,
                                ggml_tensor *b, int stride, int pad,
                                ggml_tensor *w_poly = nullptr) {
    ggml_tensor *y = nullptr;
    if (w_poly) {
        // Polyphase cuBLAS FP16 Tensor Core implementation (exact match to ConvTranspose1d when K % stride == 0)
        int64_t T_in = x->ne[0];
        int64_t M    = w_poly->ne[0];
        int64_t IC   = w_poly->ne[1];
        int64_t S    = stride;
        int64_t OC   = w_poly->ne[2] / S;
        if (M == 1) {
            ggml_tensor *w_2d = ggml_reshape_2d(ctx, w_poly, IC, S * OC);
            ggml_tensor *x_t  = ggml_cont(ctx, ggml_transpose(ctx, x)); // [IC, T_in]
            ggml_tensor *z    = ggml_mul_mat(ctx, w_2d, x_t);           // [S*OC, T_in]
            z = ggml_reshape_3d(ctx, z, S, OC, T_in);                   // [S, OC, T_in]
            z = ggml_cont(ctx, ggml_permute(ctx, z, 0, 2, 1, 3));       // [S, T_in, OC]
            y = ggml_reshape_2d(ctx, z, S * T_in, OC);                  // [S*T_in, OC]
        } else {
            ggml_tensor *z = conv1d_fast_n1(ctx, w_poly, x, 1, (int)(M - 1), 1); // [T_in+M-1, S*OC]
            int64_t L_blk = z->ne[0];
            z = ggml_reshape_3d(ctx, z, L_blk, S, OC);                         // [L_blk, S, OC]
            z = ggml_cont(ctx, ggml_permute(ctx, z, 1, 0, 2, 3));              // [S, L_blk, OC]
            y = ggml_reshape_2d(ctx, z, S * L_blk, OC);                        // [S*L_blk, OC]
        }
    } else {
        y = ggml_conv_transpose_1d(ctx, w, x, stride, 0, 1);
    }
    if (pad > 0) {
        int64_t t_out = y->ne[0] - 2 * pad;
        int64_t c_out = y->ne[1];
        y = ggml_cont(ctx, ggml_view_2d(ctx, y, t_out, c_out, y->nb[1], (size_t)pad * y->nb[0]));
    }
    if (b) {
        y = ggml_add_inplace(ctx, y, ggml_reshape_2d(ctx, b, 1, b->ne[0]));
    }
    return y;
}

ggml_tensor *layer_norm_ch(ggml_context *ctx, ggml_tensor *x,
                           ggml_tensor *gamma, ggml_tensor *beta) {
    // x: [T, C] -> [C, T] -> norm over C -> [T, C]
    ggml_tensor *xt = ggml_cont(ctx, ggml_transpose(ctx, x));
    xt = ggml_norm_inplace(ctx, xt, LN_EPS);
    xt = ggml_add_inplace(ctx, ggml_mul_inplace(ctx, xt, gamma), beta);
    return ggml_cont(ctx, ggml_transpose(ctx, xt));
}

ggml_tensor *get_rel_emb(ggml_context *ctx, ggml_tensor *emb_3d,
                         ggml_tensor *zeros_pad, int64_t L, int W) {
    // emb_3d: [d_k, 2*W+1, 1] -> [d_k, 2*L-1]
    int64_t dk = emb_3d->ne[0];
    int64_t n_rel = emb_3d->ne[1];
    ggml_tensor *emb = ggml_reshape_2d(ctx, emb_3d, dk, n_rel);
    int64_t pad_len = std::max<int64_t>(L - (W + 1), 0);
    int64_t s0 = std::max<int64_t>((W + 1) - L, 0);
    if (pad_len > 0) {
        // Left-pad and right-pad along dim 1 with zeros_pad [dk, pad_len]
        emb = ggml_concat(ctx, zeros_pad, emb, 1);
        emb = ggml_concat(ctx, emb, zeros_pad, 1);
    }
    return ggml_cont(ctx, ggml_view_2d(ctx, emb, dk, 2 * L - 1, emb->nb[1], (size_t)s0 * emb->nb[1]));
}

ggml_tensor *rel_to_abs(ggml_context *ctx, ggml_tensor *x, int64_t L, int64_t H) {
    // x: [2*L-1, L, H] -> [L, L, H]
    x = ggml_pad(ctx, x, 1, 0, 0, 0);                  // [2*L, L, H]
    x = ggml_reshape_2d(ctx, x, 2 * L * L, H);         // [2*L*L, H]
    x = ggml_pad(ctx, x, (int)(L - 1), 0, 0, 0);       // [(L+1)*(2*L-1), H]
    x = ggml_reshape_3d(ctx, x, 2 * L - 1, L + 1, H);  // [2*L-1, L+1, H]
    return ggml_cont(ctx, ggml_view_3d(ctx, x, L, L, H, x->nb[1], x->nb[2], (size_t)(L - 1) * x->nb[0]));
}

ggml_tensor *abs_to_rel(ggml_context *ctx, ggml_tensor *x,
                        ggml_tensor *zeros_L, int64_t L, int64_t H) {
    // x: [L, L, H] -> [2*L-1, L, H]
    x = ggml_pad(ctx, x, (int)(L - 1), 0, 0, 0);       // [2*L-1, L, H]
    x = ggml_reshape_2d(ctx, x, L * (2 * L - 1), H);   // [L*(2*L-1), H]
    x = ggml_concat(ctx, zeros_L, x, 0);               // [2*L*L, H]
    x = ggml_reshape_3d(ctx, x, 2 * L, L, H);          // [2*L, L, H]
    return ggml_cont(ctx, ggml_view_3d(ctx, x, 2 * L - 1, L, H, x->nb[1], x->nb[2], x->nb[0]));
}

ggml_tensor *mha_block(ggml_context *ctx, const SoVITSModel &M,
                       const std::string &prefix,
                       ggml_tensor *xq, ggml_tensor *xkv,
                       int n_heads, int window_size,
                       ggml_tensor *zeros_rel_pad, ggml_tensor *zeros_L) {
    ggml_tensor *q = conv1d_k(ctx, xq,  M.get(prefix + ".conv_q.weight"), M.get(prefix + ".conv_q.bias"), 1, 0, 1);
    ggml_tensor *k = conv1d_k(ctx, xkv, M.get(prefix + ".conv_k.weight"), M.get(prefix + ".conv_k.bias"), 1, 0, 1);
    ggml_tensor *v = conv1d_k(ctx, xkv, M.get(prefix + ".conv_v.weight"), M.get(prefix + ".conv_v.bias"), 1, 0, 1);

    int64_t Tq = q->ne[0];
    int64_t Tk = k->ne[0];
    int64_t D  = q->ne[1];
    int64_t dk = D / n_heads;

    // [T, D] -> [T, dk, H] -> permute to [dk, T, H]
    ggml_tensor *Q = ggml_cont(ctx, ggml_permute(ctx, ggml_reshape_3d(ctx, q, Tq, dk, n_heads), 1, 0, 2, 3));
    ggml_tensor *K = ggml_cont(ctx, ggml_permute(ctx, ggml_reshape_3d(ctx, k, Tk, dk, n_heads), 1, 0, 2, 3));
    ggml_tensor *V = ggml_reshape_3d(ctx, v, Tk, dk, n_heads); // [Tk, dk, H]

    ggml_tensor *Qs = ggml_scale(ctx, Q, 1.0f / std::sqrt((float)dk));
    ggml_tensor *scores = ggml_mul_mat(ctx, K, Qs); // [Tk, Tq, H]

    ggml_tensor *used_ev = nullptr;
    if (window_size > 0) {
        ggml_tensor *used_ek = get_rel_emb(ctx, M.get(prefix + ".emb_rel_k"), zeros_rel_pad, Tk, window_size);
        ggml_tensor *rel_logits = ggml_mul_mat(ctx, used_ek, Qs); // [2*Tk-1, Tk, H]
        scores = ggml_add(ctx, scores, rel_to_abs(ctx, rel_logits, Tk, n_heads));
        used_ev = get_rel_emb(ctx, M.get(prefix + ".emb_rel_v"), zeros_rel_pad, Tk, window_size);
    }

    ggml_tensor *p_attn = ggml_soft_max(ctx, scores); // [Tk, Tq, H]
    ggml_tensor *out = ggml_mul_mat(ctx, V, p_attn);  // [dk, Tq, H]

    if (used_ev) {
        ggml_tensor *rw = abs_to_rel(ctx, p_attn, zeros_L, Tk, n_heads); // [2*Tk-1, Tk, H]
        ggml_tensor *ev_t = ggml_cont(ctx, ggml_transpose(ctx, used_ev)); // [2*Tk-1, dk]
        out = ggml_add(ctx, out, ggml_mul_mat(ctx, ev_t, rw));            // [dk, Tk, H]
    }

    // [dk, Tq, H] -> [Tq, dk, H] -> [Tq, D]
    out = ggml_cont(ctx, ggml_permute(ctx, out, 1, 0, 2, 3));
    out = ggml_reshape_2d(ctx, out, Tq, D);
    return conv1d_k(ctx, out, M.get(prefix + ".conv_o.weight"), M.get(prefix + ".conv_o.bias"), 1, 0, 1);
}

ggml_tensor *encoder_stack(ggml_context *ctx, const SoVITSModel &M,
                           const std::string &prefix, ggml_tensor *x,
                           int n_layers, ggml_tensor *zeros_rel_pad, ggml_tensor *zeros_L) {
    int pad = (M.cfg.kernel_size - 1) / 2;
    for (int i = 0; i < n_layers; ++i) {
        std::string idx = std::to_string(i);
        ggml_tensor *y = mha_block(ctx, M, prefix + ".attn_layers." + idx, x, x,
                                   M.cfg.n_heads, M.cfg.window_size, zeros_rel_pad, zeros_L);
        x = layer_norm_ch(ctx, ggml_add(ctx, x, y),
                          M.get(prefix + ".norm_layers_1." + idx + ".gamma"),
                          M.get(prefix + ".norm_layers_1." + idx + ".beta"));

        ggml_tensor *h = conv1d_k(ctx, x,
                                  M.get(prefix + ".ffn_layers." + idx + ".conv_1.weight"),
                                  M.get(prefix + ".ffn_layers." + idx + ".conv_1.bias"),
                                  1, pad, 1);
        h = ggml_relu(ctx, h);
        h = conv1d_k(ctx, h,
                     M.get(prefix + ".ffn_layers." + idx + ".conv_2.weight"),
                     M.get(prefix + ".ffn_layers." + idx + ".conv_2.bias"),
                     1, pad, 1);
        x = layer_norm_ch(ctx, ggml_add(ctx, x, h),
                          M.get(prefix + ".norm_layers_2." + idx + ".gamma"),
                          M.get(prefix + ".norm_layers_2." + idx + ".beta"));
    }
    return x;
}

ggml_tensor *resblock1_graph(ggml_context *ctx, const SoVITSModel &M,
                             ggml_tensor *x, int rb_idx, int k,
                             ggml_tensor *x_lrelu0 = nullptr) {
    std::string p = "dec.resblocks." + std::to_string(rb_idx);
    for (int m = 0; m < 3; ++m) {
        int d = M.cfg.res_dils[m];
        int pad1 = (k * d - d) / 2;
        int pad2 = (k - 1) / 2;
        std::string ms = std::to_string(m);
        ggml_tensor *xt = (m == 0 && x_lrelu0) ? x_lrelu0
                                               : ggml_leaky_relu(ctx, x, LRELU_SLOPE, false);
        xt = conv1d_k(ctx, xt, M.get(p + ".convs1." + ms + ".weight"),
                      M.get(p + ".convs1." + ms + ".bias"), 1, pad1, d);
        xt = ggml_leaky_relu(ctx, xt, LRELU_SLOPE, true);
        xt = conv1d_k(ctx, xt, M.get(p + ".convs2." + ms + ".weight"),
                      M.get(p + ".convs2." + ms + ".bias"), 1, pad2, 1);
        x = ggml_add_inplace(ctx, xt, x);
    }
    return x;
}

// ---------------------------------------------------------------------------
// File I/O helpers
// ---------------------------------------------------------------------------
bool read_i32_file(const std::string &path, std::vector<int32_t> &out) {
    std::ifstream f(path, std::ios::binary | std::ios::ate);
    if (!f) return false;
    size_t n = (size_t)f.tellg() / sizeof(int32_t);
    f.seekg(0);
    out.resize(n);
    f.read(reinterpret_cast<char *>(out.data()), (std::streamsize)(n * sizeof(int32_t)));
    return true;
}

bool read_sge1(const std::string &path, std::vector<float> &ge, std::vector<float> &ge512) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    char magic[4]{};
    f.read(magic, 4);
    if (!f || std::memcmp(magic, "SGE1", 4) != 0) return false;
    uint32_t d_ge = 0, d_512 = 0;
    f.read(reinterpret_cast<char *>(&d_ge), 4);
    f.read(reinterpret_cast<char *>(&d_512), 4);
    if (!f || d_ge == 0 || d_ge > 4096 || d_512 == 0 || d_512 > 4096) return false;
    ge.resize(d_ge);
    ge512.resize(d_512);
    f.read(reinterpret_cast<char *>(ge.data()), (std::streamsize)(d_ge * sizeof(float)));
    f.read(reinterpret_cast<char *>(ge512.data()), (std::streamsize)(d_512 * sizeof(float)));
    return (bool)f;
}

void write_f32_file(const std::string &path, const std::vector<float> &v) {
    std::ofstream f(path, std::ios::binary);
    f.write(reinterpret_cast<const char *>(v.data()), (std::streamsize)(v.size() * sizeof(float)));
}

void write_wav_pcm16(const std::string &path, const std::vector<float> &samples, int sample_rate) {
    std::ofstream f(path, std::ios::binary);
    uint32_t n = (uint32_t)samples.size();
    uint32_t data_bytes = n * 2;
    uint32_t riff_size = 36 + data_bytes;
    uint16_t fmt = 1, ch = 1, bps = 16, align = 2;
    uint32_t fmt_sz = 16, sr = (uint32_t)sample_rate, byte_rate = sr * 2;
    f.write("RIFF", 4); f.write((char *)&riff_size, 4);
    f.write("WAVEfmt ", 8); f.write((char *)&fmt_sz, 4);
    f.write((char *)&fmt, 2); f.write((char *)&ch, 2);
    f.write((char *)&sr, 4); f.write((char *)&byte_rate, 4);
    f.write((char *)&align, 2); f.write((char *)&bps, 2);
    f.write("data", 4); f.write((char *)&data_bytes, 4);
    std::vector<int16_t> pcm(n);
    for (uint32_t i = 0; i < n; ++i) {
        float v = std::max(-1.0f, std::min(1.0f, samples[i]));
        pcm[i] = (int16_t)std::lrintf(v * 32767.0f);
    }
    f.write((char *)pcm.data(), data_bytes);
}

// PyTorch-compatible 1D linear interpolation (align_corners=False) on [C, T_in] -> [C, T_out]
std::vector<float> linear_interp_1d(const std::vector<float> &in, int C, int T_in, int T_out) {
    std::vector<float> out((size_t)C * T_out);
    float scale = (float)T_in / (float)T_out;
    for (int c = 0; c < C; ++c) {
        const float *src = in.data() + (size_t)c * T_in;
        float *dst = out.data() + (size_t)c * T_out;
        for (int i = 0; i < T_out; ++i) {
            float x = (i + 0.5f) * scale - 0.5f;
            if (x <= 0.0f) {
                dst[i] = src[0];
            } else if (x >= (float)(T_in - 1)) {
                dst[i] = src[T_in - 1];
            } else {
                int i0 = (int)std::floor(x);
                float t = x - (float)i0;
                dst[i] = src[i0] * (1.0f - t) + src[i0 + 1] * t;
            }
        }
    }
    return out;
}

} // namespace sovits_ns


namespace sovits_ns {

struct DecodeResult {
    std::vector<float> wav;
    double enc_p_ms = 0.0;
    double flow_dec_ms = 0.0;
    int64_t frames = 0;
    std::string error;
};

inline DecodeResult sovits_decode_audio(
    const SoVITSModel &M,
    const std::vector<int32_t> &codes,
    const std::vector<int32_t> &text,
    const std::vector<float> &ge_host,
    const std::vector<float> &ge512_host,
    float noise_scale = 0.5f,
    float speed = 1.0f,
    uint32_t seed = 1234
) {
    DecodeResult out;
    if (codes.empty() || text.empty()) return out;
    if ((int)ge_host.size() != M.cfg.gin_channels || (int)ge512_host.size() != M.cfg.mrte_hidden) {
        std::cerr << "ERROR: ge/ge512 dimension mismatch\n";
        return out;
    }

    int32_t max_code = (int32_t)M.get("quantizer.vq.layers.0._codebook.embed")->ne[1] - 1;
    int32_t max_text = (int32_t)M.get("enc_p.text_embedding.weight")->ne[1] - 1;
    std::vector<int32_t> codes_2x(codes.size() * 2);
    for (size_t i = 0; i < codes.size(); ++i) {
        int32_t c = std::max<int32_t>(0, std::min<int32_t>(codes[i], max_code));
        codes_2x[2 * i]     = c;
        codes_2x[2 * i + 1] = c;
    }
    std::vector<int32_t> text_safe(text.size());
    for (size_t i = 0; i < text.size(); ++i) {
        text_safe[i] = std::max<int32_t>(0, std::min<int32_t>(text[i], max_text));
    }
    int64_t T_y = (int64_t)codes_2x.size();
    int64_t T_text = (int64_t)text.size();
    int64_t dk = M.cfg.hidden_channels / M.cfg.n_heads;

    auto build_flow_dec = [&](ggml_context *ctx, ggml_tensor *t_zp,
                              ggml_tensor *t_ge, ggml_tensor *t_flip,
                              int64_t T_lat) -> ggml_tensor * {
        int half = M.cfg.inter_channels / 2;
        int hc   = M.cfg.hidden_channels;
        ggml_tensor *x = t_zp;
        for (int fi = M.cfg.n_flows - 1; fi >= 0; --fi) {
            x = ggml_get_rows(ctx, x, t_flip);

            ggml_tensor *x0 = ggml_cont(ctx, ggml_view_2d(ctx, x, T_lat, half, x->nb[1], 0));
            ggml_tensor *x1 = ggml_cont(ctx, ggml_view_2d(ctx, x, T_lat, half, x->nb[1], (size_t)half * x->nb[1]));

            std::string p = "flow.flows." + std::to_string(fi * 2);
            ggml_tensor *h = conv1d_k(ctx, x0, M.get(p + ".pre.weight"), M.get(p + ".pre.bias"), 1, 0, 1);
            ggml_tensor *g_all = conv1d_k(ctx, t_ge, M.get(p + ".enc.cond_layer.weight"),
                                          M.get(p + ".enc.cond_layer.bias"), 1, 0, 1);
            ggml_tensor *out_wn = nullptr;
            for (int l = 0; l < M.cfg.flow_layers; ++l) {
                std::string ls = std::to_string(l);
                ggml_tensor *xin = conv1d_k(ctx, h, M.get(p + ".enc.in_layers." + ls + ".weight"),
                                            M.get(p + ".enc.in_layers." + ls + ".bias"), 1, 2, 1);
                ggml_tensor *gl = ggml_view_2d(ctx, g_all, 1, 2 * hc, g_all->nb[1],
                                               (size_t)(l * 2 * hc) * g_all->nb[1]);
                ggml_tensor *act = ggml_add_inplace(ctx, xin, gl);
                ggml_tensor *t_a = ggml_tanh(ctx, ggml_cont(ctx, ggml_view_2d(ctx, act, T_lat, hc, act->nb[1], 0)));
                ggml_tensor *s_a = ggml_sigmoid(ctx, ggml_cont(ctx, ggml_view_2d(ctx, act, T_lat, hc, act->nb[1],
                                                                                 (size_t)hc * act->nb[1])));
                ggml_tensor *acts = ggml_mul_inplace(ctx, t_a, s_a);
                ggml_tensor *rs = conv1d_k(ctx, acts, M.get(p + ".enc.res_skip_layers." + ls + ".weight"),
                                           M.get(p + ".enc.res_skip_layers." + ls + ".bias"), 1, 0, 1);
                if (l < M.cfg.flow_layers - 1) {
                    ggml_tensor *r_act = ggml_cont(ctx, ggml_view_2d(ctx, rs, T_lat, hc, rs->nb[1], 0));
                    ggml_tensor *s_sk  = ggml_cont(ctx, ggml_view_2d(ctx, rs, T_lat, hc, rs->nb[1], (size_t)hc * rs->nb[1]));
                    h = ggml_add_inplace(ctx, r_act, h);
                    out_wn = out_wn ? ggml_add_inplace(ctx, out_wn, s_sk) : s_sk;
                } else {
                    out_wn = out_wn ? ggml_add_inplace(ctx, out_wn, rs) : rs;
                }
            }
            ggml_tensor *m = conv1d_k(ctx, out_wn, M.get(p + ".post.weight"), M.get(p + ".post.bias"), 1, 0, 1);
            ggml_tensor *x1_new = ggml_sub(ctx, x1, m);
            x = ggml_concat(ctx, x0, x1_new, 1);
        }

        ggml_tensor *d = conv1d_k(ctx, x, M.get("dec.conv_pre.weight"), M.get("dec.conv_pre.bias"), 1, 3, 1);
        ggml_tensor *gc = conv1d_k(ctx, t_ge, M.get("dec.cond.weight"), M.get("dec.cond.bias"), 1, 0, 1);
        d = ggml_add_inplace(ctx, d, gc);
        int n_ups = (int)M.cfg.ups_rates.size();
        int n_k   = (int)M.cfg.res_kernels.size();
        for (int i = 0; i < n_ups; ++i) {
            int u = M.cfg.ups_rates[i];
            int k = M.cfg.ups_kernels[i];
            d = ggml_leaky_relu(ctx, d, LRELU_SLOPE, true);
            std::string up = "dec.ups." + std::to_string(i);
            ggml_tensor *wp = (i < (int)M.ups_poly_w.size()) ? M.ups_poly_w[i] : nullptr;
            d = conv_transpose1d_k(ctx, d, M.get(up + ".weight"), M.get(up + ".bias"), u, (k - u) / 2, wp);
            ggml_tensor *d_lrelu = ggml_leaky_relu(ctx, d, LRELU_SLOPE, false);
            ggml_tensor *xs = nullptr;
            for (int j = 0; j < n_k; ++j) {
                ggml_tensor *r = resblock1_graph(ctx, M, d, i * n_k + j, M.cfg.res_kernels[j], d_lrelu);
                xs = xs ? ggml_add_inplace(ctx, xs, r) : r;
            }
            d = ggml_scale_inplace(ctx, xs, 1.0f / (float)n_k);
        }
        d = ggml_leaky_relu(ctx, d, FINAL_LRELU_SLOPE, true);
        ggml_tensor *post_b = M.w.count("dec.conv_post.bias") ? M.w.at("dec.conv_post.bias") : nullptr;
        d = conv1d_k(ctx, d, M.get("dec.conv_post.weight"), post_b, 1, 3, 1);
        ggml_tensor *wav = ggml_tanh(ctx, d);
        ggml_set_output(wav);
        return wav;
    };

    thread_local std::vector<int32_t> flip_idx;
    if ((int)flip_idx.size() != M.cfg.inter_channels) {
        flip_idx.resize(M.cfg.inter_channels);
        for (int c = 0; c < M.cfg.inter_channels; ++c) flip_idx[c] = M.cfg.inter_channels - 1 - c;
    }

    // Fast unified single-graph GPU path when speed == 1.0:
    // Fuses enc_p + z_p sampling + flow + HiFi-GAN dec into ONE graph & ONE GPU sync!
    if (std::fabs(speed - 1.0f) < 1e-4f) {
        auto t0 = std::chrono::steady_clock::now();
        int64_t T_lat = T_y;
        size_t n_lat = (size_t)M.cfg.inter_channels * (size_t)T_lat;
        thread_local std::vector<float> eps_host;
        if (noise_scale != 0.0f) {
            eps_host.resize(n_lat);
            std::mt19937 rng(seed);
            std::normal_distribution<float> nd(0.0f, 1.0f);
            for (size_t i = 0; i < n_lat; ++i) eps_host[i] = nd(rng) * noise_scale;
        }

        size_t meta_sz = ggml_tensor_overhead() * 6144 + ggml_graph_overhead_custom(6144, false);
        thread_local std::vector<uint8_t> meta_buf_uni;
        if (meta_buf_uni.size() < meta_sz) meta_buf_uni.resize(meta_sz);
        ggml_init_params gp{meta_sz, meta_buf_uni.data(), true};
        ggml_context *ctx = ggml_init(gp);

        ggml_tensor *t_codes = ggml_new_tensor_1d(ctx, GGML_TYPE_I32, T_y);
        ggml_tensor *t_text  = ggml_new_tensor_1d(ctx, GGML_TYPE_I32, T_text);
        ggml_tensor *t_ge512 = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, 1, M.cfg.mrte_hidden);
        ggml_tensor *t_ge    = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, 1, M.cfg.gin_channels);
        ggml_tensor *t_flip  = ggml_new_tensor_1d(ctx, GGML_TYPE_I32, M.cfg.inter_channels);
        ggml_tensor *t_eps   = (noise_scale != 0.0f)
            ? ggml_new_tensor_2d(ctx, GGML_TYPE_F32, T_lat, M.cfg.inter_channels)
            : nullptr;

        int64_t pad_y = std::max<int64_t>(T_y - (M.cfg.window_size + 1), 1);
        int64_t pad_t = std::max<int64_t>(T_text - (M.cfg.window_size + 1), 1);
        ggml_tensor *z_pad_y = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, dk, pad_y);
        ggml_tensor *z_pad_t = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, dk, pad_t);
        ggml_tensor *z_Ly    = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, T_y, M.cfg.n_heads);
        ggml_tensor *z_Lt    = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, T_text, M.cfg.n_heads);

        ggml_set_input(t_codes); ggml_set_input(t_text); ggml_set_input(t_ge512);
        ggml_set_input(t_ge);    ggml_set_input(t_flip);
        if (t_eps) ggml_set_input(t_eps);
        ggml_set_input(z_pad_y); ggml_set_input(z_pad_t);
        ggml_set_input(z_Ly);    ggml_set_input(z_Lt);

        ggml_tensor *q = ggml_get_rows(ctx, M.get("quantizer.vq.layers.0._codebook.embed"), t_codes);
        q = ggml_cont(ctx, ggml_transpose(ctx, q));
        ggml_tensor *y = conv1d_k(ctx, q, M.get("enc_p.ssl_proj.weight"), M.get("enc_p.ssl_proj.bias"), 1, 0, 1);
        y = encoder_stack(ctx, M, "enc_p.encoder_ssl", y, M.cfg.n_layers / 2, z_pad_y, z_Ly);

        ggml_tensor *te = ggml_get_rows(ctx, M.get("enc_p.text_embedding.weight"), t_text);
        te = ggml_cont(ctx, ggml_transpose(ctx, te));
        te = encoder_stack(ctx, M, "enc_p.encoder_text", te, M.cfg.n_layers, z_pad_t, z_Lt);

        ggml_tensor *c_pre = conv1d_k(ctx, y,  M.get("enc_p.mrte.c_pre.weight"),    M.get("enc_p.mrte.c_pre.bias"),    1, 0, 1);
        ggml_tensor *t_pre = conv1d_k(ctx, te, M.get("enc_p.mrte.text_pre.weight"), M.get("enc_p.mrte.text_pre.bias"), 1, 0, 1);
        ggml_tensor *ca = mha_block(ctx, M, "enc_p.mrte.cross_attention", c_pre, t_pre,
                                    M.cfg.mrte_heads, 0, nullptr, nullptr);
        ggml_tensor *m_in = ggml_add_inplace(ctx, ggml_add_inplace(ctx, ca, c_pre), t_ge512);
        y = conv1d_k(ctx, m_in, M.get("enc_p.mrte.c_post.weight"), M.get("enc_p.mrte.c_post.bias"), 1, 0, 1);
        y = encoder_stack(ctx, M, "enc_p.encoder2", y, M.cfg.n_layers / 2, z_pad_y, z_Ly);

        ggml_tensor *stats = conv1d_k(ctx, y, M.get("enc_p.proj.weight"), M.get("enc_p.proj.bias"), 1, 0, 1);
        int C = M.cfg.inter_channels;
        ggml_tensor *m_p    = ggml_view_2d(ctx, stats, T_lat, C, stats->nb[1], 0);
        ggml_tensor *t_zp   = m_p;
        if (t_eps) {
            ggml_tensor *logs_p = ggml_view_2d(ctx, stats, T_lat, C, stats->nb[1], (size_t)C * stats->nb[1]);
            t_zp = ggml_add(ctx, m_p, ggml_mul_inplace(ctx, ggml_exp(ctx, logs_p), t_eps));
        }

        ggml_tensor *wav = build_flow_dec(ctx, t_zp, t_ge, t_flip, T_lat);

        ggml_cgraph *gf = ggml_new_graph_custom(ctx, 6144, false);
        ggml_build_forward_expand(gf, wav);
        if (!ggml_gallocr_alloc_graph(M.work_allocr, gf)) { out.error = "SoVITS unified alloc failed"; ggml_free(ctx); return out; }

        size_t z_need = std::max({(size_t)(dk * pad_y), (size_t)(dk * pad_t),
                                  (size_t)(T_y * M.cfg.n_heads), (size_t)(T_text * M.cfg.n_heads)});
        thread_local std::vector<float> zbuf;
        if (zbuf.size() < z_need) zbuf.assign(z_need, 0.0f);

        ggml_backend_tensor_set_async(M.backend, t_codes, codes_2x.data(),   0, ggml_nbytes(t_codes));
        ggml_backend_tensor_set_async(M.backend, t_text,  text_safe.data(),  0, ggml_nbytes(t_text));
        ggml_backend_tensor_set_async(M.backend, t_ge512, ge512_host.data(), 0, ggml_nbytes(t_ge512));
        ggml_backend_tensor_set_async(M.backend, t_ge,    ge_host.data(),    0, ggml_nbytes(t_ge));
        ggml_backend_tensor_set_async(M.backend, t_flip,  flip_idx.data(),   0, ggml_nbytes(t_flip));
        if (t_eps) ggml_backend_tensor_set_async(M.backend, t_eps, eps_host.data(), 0, ggml_nbytes(t_eps));
        if (z_pad_y->buffer) ggml_backend_tensor_set_async(M.backend, z_pad_y, zbuf.data(), 0, ggml_nbytes(z_pad_y));
        if (z_pad_t->buffer) ggml_backend_tensor_set_async(M.backend, z_pad_t, zbuf.data(), 0, ggml_nbytes(z_pad_t));
        ggml_backend_tensor_set_async(M.backend, z_Ly, zbuf.data(), 0, ggml_nbytes(z_Ly));
        ggml_backend_tensor_set_async(M.backend, z_Lt, zbuf.data(), 0, ggml_nbytes(z_Lt));

        if (ggml_backend_graph_compute_async(M.backend, gf) != GGML_STATUS_SUCCESS) {
            out.error = "SoVITS unified compute failed";
            ggml_free(ctx);
            return out;
        }
        out.wav.resize(ggml_nelements(wav));
        ggml_backend_tensor_get_async(M.backend, wav, out.wav.data(), 0, ggml_nbytes(wav));
        ggml_backend_synchronize(M.backend);
        ggml_free(ctx);

        auto t1 = std::chrono::steady_clock::now();
        out.enc_p_ms = 0.0;
        out.flow_dec_ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
        out.frames = T_lat;
        return out;
    }

    std::vector<float> y_enc_host;
    {
        size_t meta_sz = ggml_tensor_overhead() * 4096 + ggml_graph_overhead_custom(4096, false);
        thread_local std::vector<uint8_t> meta_buf;
        if (meta_buf.size() < meta_sz) meta_buf.resize(meta_sz);
        ggml_init_params gp{meta_sz, meta_buf.data(), true};
        ggml_context *ctx = ggml_init(gp);

        ggml_tensor *t_codes = ggml_new_tensor_1d(ctx, GGML_TYPE_I32, T_y);
        ggml_tensor *t_text  = ggml_new_tensor_1d(ctx, GGML_TYPE_I32, T_text);
        ggml_tensor *t_ge512 = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, 1, M.cfg.mrte_hidden);

        int64_t pad_y = std::max<int64_t>(T_y - (M.cfg.window_size + 1), 1);
        int64_t pad_t = std::max<int64_t>(T_text - (M.cfg.window_size + 1), 1);
        ggml_tensor *z_pad_y = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, dk, pad_y);
        ggml_tensor *z_pad_t = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, dk, pad_t);
        ggml_tensor *z_Ly    = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, T_y, M.cfg.n_heads);
        ggml_tensor *z_Lt    = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, T_text, M.cfg.n_heads);

        ggml_set_input(t_codes); ggml_set_input(t_text); ggml_set_input(t_ge512);
        ggml_set_input(z_pad_y); ggml_set_input(z_pad_t);
        ggml_set_input(z_Ly);    ggml_set_input(z_Lt);

        ggml_tensor *q = ggml_get_rows(ctx, M.get("quantizer.vq.layers.0._codebook.embed"), t_codes);
        q = ggml_cont(ctx, ggml_transpose(ctx, q));
        ggml_tensor *y = conv1d_k(ctx, q, M.get("enc_p.ssl_proj.weight"), M.get("enc_p.ssl_proj.bias"), 1, 0, 1);
        y = encoder_stack(ctx, M, "enc_p.encoder_ssl", y, M.cfg.n_layers / 2, z_pad_y, z_Ly);

        ggml_tensor *te = ggml_get_rows(ctx, M.get("enc_p.text_embedding.weight"), t_text);
        te = ggml_cont(ctx, ggml_transpose(ctx, te));
        te = encoder_stack(ctx, M, "enc_p.encoder_text", te, M.cfg.n_layers, z_pad_t, z_Lt);

        ggml_tensor *c_pre = conv1d_k(ctx, y,  M.get("enc_p.mrte.c_pre.weight"),    M.get("enc_p.mrte.c_pre.bias"),    1, 0, 1);
        ggml_tensor *t_pre = conv1d_k(ctx, te, M.get("enc_p.mrte.text_pre.weight"), M.get("enc_p.mrte.text_pre.bias"), 1, 0, 1);
        ggml_tensor *ca = mha_block(ctx, M, "enc_p.mrte.cross_attention", c_pre, t_pre,
                                    M.cfg.mrte_heads, 0, nullptr, nullptr);
        ggml_tensor *m_in = ggml_add_inplace(ctx, ggml_add_inplace(ctx, ca, c_pre), t_ge512);
        y = conv1d_k(ctx, m_in, M.get("enc_p.mrte.c_post.weight"), M.get("enc_p.mrte.c_post.bias"), 1, 0, 1);
        y = encoder_stack(ctx, M, "enc_p.encoder2", y, M.cfg.n_layers / 2, z_pad_y, z_Ly);

        ggml_tensor *out_t = y;
        ggml_set_output(out_t);

        ggml_cgraph *gf = ggml_new_graph_custom(ctx, 4096, false);
        ggml_build_forward_expand(gf, out_t);
        if (!ggml_gallocr_alloc_graph(M.work_allocr, gf)) { out.error = "SoVITS enc_p alloc failed"; ggml_free(ctx); return out; }

        ggml_backend_tensor_set_async(M.backend, t_codes, codes_2x.data(), 0, ggml_nbytes(t_codes));
        ggml_backend_tensor_set_async(M.backend, t_text,  text_safe.data(), 0, ggml_nbytes(t_text));
        ggml_backend_tensor_set_async(M.backend, t_ge512, ge512_host.data(), 0, ggml_nbytes(t_ge512));
        size_t z_need = std::max({(size_t)(dk * pad_y), (size_t)(dk * pad_t),
                                  (size_t)(T_y * M.cfg.n_heads), (size_t)(T_text * M.cfg.n_heads)});
        thread_local std::vector<float> zbuf;
        if (zbuf.size() < z_need) zbuf.assign(z_need, 0.0f);
        if (z_pad_y->buffer) ggml_backend_tensor_set_async(M.backend, z_pad_y, zbuf.data(), 0, ggml_nbytes(z_pad_y));
        if (z_pad_t->buffer) ggml_backend_tensor_set_async(M.backend, z_pad_t, zbuf.data(), 0, ggml_nbytes(z_pad_t));
        ggml_backend_tensor_set_async(M.backend, z_Ly,    zbuf.data(), 0, ggml_nbytes(z_Ly));
        ggml_backend_tensor_set_async(M.backend, z_Lt,    zbuf.data(), 0, ggml_nbytes(z_Lt));

        if (ggml_backend_graph_compute_async(M.backend, gf) != GGML_STATUS_SUCCESS) {
            out.error = "SoVITS enc_p compute failed";
            ggml_free(ctx);
            return out;
        }
        y_enc_host.resize(ggml_nelements(out_t));
        ggml_backend_tensor_get_async(M.backend, out_t, y_enc_host.data(), 0, ggml_nbytes(out_t));
        ggml_backend_synchronize(M.backend);
        ggml_free(ctx);
    }

    int64_t T_lat = std::max<int64_t>(1, (int64_t)((float)T_y / std::max(speed, 0.25f)) + 1);
    std::vector<float> y_interp = linear_interp_1d(y_enc_host, M.cfg.hidden_channels, (int)T_y, (int)T_lat);
    std::vector<float> stats_host;
    {
        size_t meta_sz = ggml_tensor_overhead() * 128 + ggml_graph_overhead_custom(128, false);
        thread_local std::vector<uint8_t> meta_buf_spd;
        if (meta_buf_spd.size() < meta_sz) meta_buf_spd.resize(meta_sz);
        ggml_init_params gp{meta_sz, meta_buf_spd.data(), true};
        ggml_context *ctx = ggml_init(gp);
        ggml_tensor *t_y = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, T_lat, M.cfg.hidden_channels);
        ggml_set_input(t_y);
        ggml_tensor *st = conv1d_k(ctx, t_y, M.get("enc_p.proj.weight"), M.get("enc_p.proj.bias"), 1, 0, 1);
        ggml_set_output(st);
        ggml_cgraph *gf = ggml_new_graph_custom(ctx, 128, false);
        ggml_build_forward_expand(gf, st);
        if (!ggml_gallocr_alloc_graph(M.work_allocr, gf)) { out.error = "SoVITS proj alloc failed"; ggml_free(ctx); return out; }
        ggml_backend_tensor_set_async(M.backend, t_y, y_interp.data(), 0, ggml_nbytes(t_y));
        if (ggml_backend_graph_compute_async(M.backend, gf) != GGML_STATUS_SUCCESS) {
            out.error = "SoVITS proj compute failed";
            ggml_free(ctx);
            return out;
        }
        stats_host.resize(ggml_nelements(st));
        ggml_backend_tensor_get_async(M.backend, st, stats_host.data(), 0, ggml_nbytes(st));
        ggml_backend_synchronize(M.backend);
        ggml_free(ctx);
    }
    size_t n_lat = (size_t)M.cfg.inter_channels * (size_t)T_lat;
    std::vector<float> z_p(n_lat);
    if (noise_scale == 0.0f) {
        std::copy(stats_host.begin(), stats_host.begin() + n_lat, z_p.begin());
    } else {
        std::mt19937 rng(seed);
        std::normal_distribution<float> nd(0.0f, 1.0f);
        for (size_t i = 0; i < n_lat; ++i) {
            z_p[i] = stats_host[i] + nd(rng) * std::exp(stats_host[n_lat + i]) * noise_scale;
        }
    }

    {
        size_t meta_sz = ggml_tensor_overhead() * 4096 + ggml_graph_overhead_custom(4096, false);
        thread_local std::vector<uint8_t> meta_buf_fd;
        if (meta_buf_fd.size() < meta_sz) meta_buf_fd.resize(meta_sz);
        ggml_init_params gp{meta_sz, meta_buf_fd.data(), true};
        ggml_context *ctx = ggml_init(gp);

        ggml_tensor *t_zp   = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, T_lat, M.cfg.inter_channels);
        ggml_tensor *t_ge   = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, 1, M.cfg.gin_channels);
        ggml_tensor *t_flip = ggml_new_tensor_1d(ctx, GGML_TYPE_I32, M.cfg.inter_channels);
        ggml_set_input(t_zp); ggml_set_input(t_ge); ggml_set_input(t_flip);

        ggml_tensor *wav = build_flow_dec(ctx, t_zp, t_ge, t_flip, T_lat);

        ggml_cgraph *gf = ggml_new_graph_custom(ctx, 4096, false);
        ggml_build_forward_expand(gf, wav);
        if (!ggml_gallocr_alloc_graph(M.work_allocr, gf)) { out.error = "SoVITS flow+dec alloc failed"; ggml_free(ctx); return out; }

        ggml_backend_tensor_set_async(M.backend, t_zp,   z_p.data(),      0, ggml_nbytes(t_zp));
        ggml_backend_tensor_set_async(M.backend, t_ge,   ge_host.data(),  0, ggml_nbytes(t_ge));
        ggml_backend_tensor_set_async(M.backend, t_flip, flip_idx.data(), 0, ggml_nbytes(t_flip));
        if (ggml_backend_graph_compute_async(M.backend, gf) != GGML_STATUS_SUCCESS) {
            out.error = "SoVITS flow+dec compute failed";
            ggml_free(ctx);
            return out;
        }

        out.wav.resize(ggml_nelements(wav));
        ggml_backend_tensor_get_async(M.backend, wav, out.wav.data(), 0, ggml_nbytes(wav));
        ggml_backend_synchronize(M.backend);
        ggml_free(ctx);
    }
    out.frames = T_lat;
    return out;
}

} // namespace sovits_ns

#ifndef STARLIGHT_NO_MAIN
using namespace sovits_ns;
int main(int argc, char **argv) {
    std::string model_path;
    std::string codes_bin, text_bin, ge_bin;
    std::string out_wav, dump_mp, dump_flow, dump_wav_f32;
    int n_codes_syn = 50;
    int n_text_syn = 24;
    float noise_scale = 0.5f;
    float speed = 1.0f;
    uint32_t seed = 1234;
    bool use_cuda = true;
    int threads = 4;

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if      (a == "--model" && i + 1 < argc)        model_path = argv[++i];
        else if (a == "--codes-bin" && i + 1 < argc)    codes_bin = argv[++i];
        else if (a == "--text-bin" && i + 1 < argc)     text_bin = argv[++i];
        else if (a == "--ge-bin" && i + 1 < argc)       ge_bin = argv[++i];
        else if (a == "--n-codes" && i + 1 < argc)      n_codes_syn = std::atoi(argv[++i]);
        else if (a == "--n-text" && i + 1 < argc)       n_text_syn = std::atoi(argv[++i]);
        else if (a == "--noise-scale" && i + 1 < argc)  noise_scale = std::strtof(argv[++i], nullptr);
        else if (a == "--speed" && i + 1 < argc)        speed = std::strtof(argv[++i], nullptr);
        else if (a == "--seed" && i + 1 < argc)         seed = (uint32_t)std::strtoul(argv[++i], nullptr, 10);
        else if (a == "--out-wav" && i + 1 < argc)      out_wav = argv[++i];
        else if (a == "--dump-mp" && i + 1 < argc)      dump_mp = argv[++i];
        else if (a == "--dump-flow" && i + 1 < argc)    dump_flow = argv[++i];
        else if (a == "--dump-wav-f32" && i + 1 < argc) dump_wav_f32 = argv[++i];
        else if (a == "--cpu")                          use_cuda = false;
        else if (a == "--threads" && i + 1 < argc)      threads = std::atoi(argv[++i]);
    }
    if (model_path.empty()) {
        std::cerr << "Usage: sovits_ggml --model <sovits.gguf> [--codes-bin c.i32] [--text-bin t.i32] "
                     "[--ge-bin ge.bin] [--noise-scale 0.5] [--speed 1.0] [--out-wav out.wav] [--cpu]\n";
        return 1;
    }

    auto t0 = std::chrono::steady_clock::now();
    SoVITSModel M;
    if (!M.load(model_path, use_cuda, threads)) return 1;
    auto t1 = std::chrono::steady_clock::now();

    std::vector<int32_t> codes, text;
    if (!codes_bin.empty()) {
        if (!read_i32_file(codes_bin, codes)) { std::cerr << "ERROR: cannot read " << codes_bin << "\n"; return 1; }
    } else {
        codes.resize(n_codes_syn);
        int mc = (int)M.get("quantizer.vq.layers.0._codebook.embed")->ne[1]; for (int i = 0; i < n_codes_syn; ++i) codes[i] = (i * 17) % mc;
    }
    if (!text_bin.empty()) {
        if (!read_i32_file(text_bin, text)) { std::cerr << "ERROR: cannot read " << text_bin << "\n"; return 1; }
    } else {
        text.resize(n_text_syn);
        int mt = (int)M.get("enc_p.text_embedding.weight")->ne[1]; for (int i = 0; i < n_text_syn; ++i) text[i] = (i * 13) % mt;
    }

    std::vector<float> ge_host(M.cfg.gin_channels, 0.0f);
    std::vector<float> ge512_host(M.cfg.mrte_hidden, 0.0f);
    if (!ge_bin.empty()) {
        if (!read_sge1(ge_bin, ge_host, ge512_host)) {
            std::cerr << "ERROR: bad SGE1 file: " << ge_bin << "\n";
            return 1;
        }
    }

    // Repeat semantic codes 2x (identical to F.interpolate(..., scale=2, mode='nearest'))
    std::vector<int32_t> codes_2x(codes.size() * 2);
    for (size_t i = 0; i < codes.size(); ++i) {
        codes_2x[2 * i]     = codes[i];
        codes_2x[2 * i + 1] = codes[i];
    }
    int64_t T_y = (int64_t)codes_2x.size();
    int64_t T_text = (int64_t)text.size();
    int64_t dk = M.cfg.hidden_channels / M.cfg.n_heads;

    // -----------------------------------------------------------------------
    // Graph 1: enc_p (quantizer -> encoder_ssl -> encoder_text -> MRTE -> encoder2 -> [proj])
    // -----------------------------------------------------------------------
    auto t_enc0 = std::chrono::steady_clock::now();
    std::vector<float> y_enc_host;
    {
        size_t meta_sz = ggml_tensor_overhead() * 4096 + ggml_graph_overhead_custom(4096, false);
        std::vector<uint8_t> meta_buf(meta_sz);
        ggml_init_params gp{meta_sz, meta_buf.data(), true};
        ggml_context *ctx = ggml_init(gp);

        ggml_tensor *t_codes = ggml_new_tensor_1d(ctx, GGML_TYPE_I32, T_y);
        ggml_tensor *t_text  = ggml_new_tensor_1d(ctx, GGML_TYPE_I32, T_text);
        ggml_tensor *t_ge512 = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, 1, M.cfg.mrte_hidden);

        // Zero-pad helper tensors for relative attention on y and text
        int64_t pad_y = std::max<int64_t>(T_y - (M.cfg.window_size + 1), 1);
        int64_t pad_t = std::max<int64_t>(T_text - (M.cfg.window_size + 1), 1);
        ggml_tensor *z_pad_y = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, dk, pad_y);
        ggml_tensor *z_pad_t = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, dk, pad_t);
        ggml_tensor *z_Ly    = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, T_y, M.cfg.n_heads);
        ggml_tensor *z_Lt    = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, T_text, M.cfg.n_heads);

        ggml_set_input(t_codes); ggml_set_input(t_text); ggml_set_input(t_ge512);
        ggml_set_input(z_pad_y); ggml_set_input(z_pad_t);
        ggml_set_input(z_Ly);    ggml_set_input(z_Lt);

        // Quantizer decode: embed [ssl_dim, bins] -> get_rows [ssl_dim, T_y] -> transpose [T_y, ssl_dim]
        ggml_tensor *q = ggml_get_rows(ctx, M.get("quantizer.vq.layers.0._codebook.embed"), t_codes);
        q = ggml_cont(ctx, ggml_transpose(ctx, q));
        ggml_tensor *y = conv1d_k(ctx, q, M.get("enc_p.ssl_proj.weight"), M.get("enc_p.ssl_proj.bias"), 1, 0, 1);
        y = encoder_stack(ctx, M, "enc_p.encoder_ssl", y, M.cfg.n_layers / 2, z_pad_y, z_Ly);

        // Text embedding + encoder_text
        ggml_tensor *te = ggml_get_rows(ctx, M.get("enc_p.text_embedding.weight"), t_text);
        te = ggml_cont(ctx, ggml_transpose(ctx, te));
        te = encoder_stack(ctx, M, "enc_p.encoder_text", te, M.cfg.n_layers, z_pad_t, z_Lt);

        // MRTE
        ggml_tensor *c_pre = conv1d_k(ctx, y,  M.get("enc_p.mrte.c_pre.weight"),    M.get("enc_p.mrte.c_pre.bias"),    1, 0, 1);
        ggml_tensor *t_pre = conv1d_k(ctx, te, M.get("enc_p.mrte.text_pre.weight"), M.get("enc_p.mrte.text_pre.bias"), 1, 0, 1);
        ggml_tensor *ca = mha_block(ctx, M, "enc_p.mrte.cross_attention", c_pre, t_pre,
                                    M.cfg.mrte_heads, 0, nullptr, nullptr);
        ggml_tensor *m_in = ggml_add(ctx, ggml_add(ctx, ca, c_pre), t_ge512);
        y = conv1d_k(ctx, m_in, M.get("enc_p.mrte.c_post.weight"), M.get("enc_p.mrte.c_post.bias"), 1, 0, 1);

        // encoder2
        y = encoder_stack(ctx, M, "enc_p.encoder2", y, M.cfg.n_layers / 2, z_pad_y, z_Ly);

        // If speed == 1.0, run proj directly on GPU; otherwise output y for linear interp first
        ggml_tensor *out_t = (std::fabs(speed - 1.0f) < 1e-4f)
            ? conv1d_k(ctx, y, M.get("enc_p.proj.weight"), M.get("enc_p.proj.bias"), 1, 0, 1)
            : y;
        ggml_set_output(out_t);

        ggml_cgraph *gf = ggml_new_graph_custom(ctx, 4096, false);
        ggml_build_forward_expand(gf, out_t);

        ggml_gallocr_t alloc = ggml_gallocr_new(ggml_backend_get_default_buffer_type(M.backend));
        if (!ggml_gallocr_alloc_graph(alloc, gf)) {
            std::cerr << "ERROR: enc_p graph alloc failed\n";
            return 1;
        }

        ggml_backend_tensor_set(t_codes, codes_2x.data(), 0, ggml_nbytes(t_codes));
        ggml_backend_tensor_set(t_text,  text.data(),     0, ggml_nbytes(t_text));
        ggml_backend_tensor_set(t_ge512, ge512_host.data(), 0, ggml_nbytes(t_ge512));
        std::vector<float> zbuf(std::max({(size_t)(dk * pad_y), (size_t)(dk * pad_t),
                                          (size_t)(T_y * M.cfg.n_heads), (size_t)(T_text * M.cfg.n_heads)}), 0.0f);
        if (z_pad_y->buffer) ggml_backend_tensor_set(z_pad_y, zbuf.data(), 0, ggml_nbytes(z_pad_y));
        if (z_pad_t->buffer) ggml_backend_tensor_set(z_pad_t, zbuf.data(), 0, ggml_nbytes(z_pad_t));
        ggml_backend_tensor_set(z_Ly,    zbuf.data(), 0, ggml_nbytes(z_Ly));
        ggml_backend_tensor_set(z_Lt,    zbuf.data(), 0, ggml_nbytes(z_Lt));

        ggml_backend_graph_compute(M.backend, gf);
        y_enc_host.resize(ggml_nelements(out_t));
        ggml_backend_tensor_get(out_t, y_enc_host.data(), 0, ggml_nbytes(out_t));

        ggml_gallocr_free(alloc);
        ggml_free(ctx);
    }

    int64_t T_lat = T_y;
    std::vector<float> stats_host;
    if (std::fabs(speed - 1.0f) < 1e-4f) {
        stats_host = std::move(y_enc_host);
    } else {
        // Linear interpolate y [hidden, T_y] -> [hidden, T_lat], then run enc_p.proj
        T_lat = (int64_t)((float)T_y / speed) + 1;
        std::vector<float> y_interp = linear_interp_1d(y_enc_host, M.cfg.hidden_channels, (int)T_y, (int)T_lat);
        size_t meta_sz = ggml_tensor_overhead() * 128 + ggml_graph_overhead_custom(128, false);
        std::vector<uint8_t> meta_buf(meta_sz);
        ggml_init_params gp{meta_sz, meta_buf.data(), true};
        ggml_context *ctx = ggml_init(gp);
        ggml_tensor *t_y = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, T_lat, M.cfg.hidden_channels);
        ggml_set_input(t_y);
        ggml_tensor *st = conv1d_k(ctx, t_y, M.get("enc_p.proj.weight"), M.get("enc_p.proj.bias"), 1, 0, 1);
        ggml_set_output(st);
        ggml_cgraph *gf = ggml_new_graph_custom(ctx, 128, false);
        ggml_build_forward_expand(gf, st);
        ggml_gallocr_t alloc = ggml_gallocr_new(ggml_backend_get_default_buffer_type(M.backend));
        ggml_gallocr_alloc_graph(alloc, gf);
        ggml_backend_tensor_set(t_y, y_interp.data(), 0, ggml_nbytes(t_y));
        ggml_backend_graph_compute(M.backend, gf);
        stats_host.resize(ggml_nelements(st));
        ggml_backend_tensor_get(st, stats_host.data(), 0, ggml_nbytes(st));
        ggml_gallocr_free(alloc);
        ggml_free(ctx);
    }
    auto t_enc1 = std::chrono::steady_clock::now();

    // Split stats [2*inter, T_lat] into m_p and logs_p, sample z_p
    size_t n_lat = (size_t)M.cfg.inter_channels * (size_t)T_lat;
    std::vector<float> m_p(stats_host.begin(), stats_host.begin() + n_lat);
    std::vector<float> logs_p(stats_host.begin() + n_lat, stats_host.end());
    if (!dump_mp.empty()) write_f32_file(dump_mp, m_p);

    std::vector<float> z_p(n_lat);
    if (noise_scale == 0.0f) {
        z_p = m_p;
    } else {
        std::mt19937 rng(seed);
        std::normal_distribution<float> nd(0.0f, 1.0f);
        for (size_t i = 0; i < n_lat; ++i) {
            z_p[i] = m_p[i] + nd(rng) * std::exp(logs_p[i]) * noise_scale;
        }
    }

    // -----------------------------------------------------------------------
    // Graph 2: Fused flow (reverse ResidualCouplingBlock) + dec (HiFi-GAN)
    // -----------------------------------------------------------------------
    auto t_fd0 = std::chrono::steady_clock::now();
    std::vector<float> wav_host, z_flow_host;
    {
        size_t meta_sz = ggml_tensor_overhead() * 4096 + ggml_graph_overhead_custom(4096, false);
        std::vector<uint8_t> meta_buf(meta_sz);
        ggml_init_params gp{meta_sz, meta_buf.data(), true};
        ggml_context *ctx = ggml_init(gp);

        ggml_tensor *t_zp   = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, T_lat, M.cfg.inter_channels);
        ggml_tensor *t_ge   = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, 1, M.cfg.gin_channels);
        ggml_tensor *t_flip = ggml_new_tensor_1d(ctx, GGML_TYPE_I32, M.cfg.inter_channels);
        ggml_set_input(t_zp); ggml_set_input(t_ge); ggml_set_input(t_flip);

        // Reverse ResidualCouplingBlock
        int half = M.cfg.inter_channels / 2;
        int hc = M.cfg.hidden_channels;
        ggml_tensor *x = t_zp;
        for (int f_i = M.cfg.n_flows - 1; f_i >= 0; --f_i) {
            // Flip channels: [T_lat, inter] -> reversed channels
            x = ggml_get_rows(ctx, x, t_flip);
            ggml_tensor *x0 = ggml_cont(ctx, ggml_view_2d(ctx, x, T_lat, half, x->nb[1], 0));
            ggml_tensor *x1 = ggml_cont(ctx, ggml_view_2d(ctx, x, T_lat, half, x->nb[1], (size_t)half * x->nb[1]));

            std::string p = "flow.flows." + std::to_string(f_i * 2);
            ggml_tensor *h = conv1d_k(ctx, x0, M.get(p + ".pre.weight"), M.get(p + ".pre.bias"), 1, 0, 1);
            ggml_tensor *g_all = conv1d_k(ctx, t_ge, M.get(p + ".enc.cond_layer.weight"),
                                          M.get(p + ".enc.cond_layer.bias"), 1, 0, 1);
            ggml_tensor *out_wn = nullptr;
            for (int l = 0; l < M.cfg.flow_layers; ++l) {
                std::string ls = std::to_string(l);
                ggml_tensor *xin = conv1d_k(ctx, h, M.get(p + ".enc.in_layers." + ls + ".weight"),
                                            M.get(p + ".enc.in_layers." + ls + ".bias"), 1, 2, 1);
                ggml_tensor *gl = ggml_view_2d(ctx, g_all, 1, 2 * hc, g_all->nb[1],
                                               (size_t)(l * 2 * hc) * g_all->nb[1]);
                ggml_tensor *act = ggml_add(ctx, xin, gl);
                ggml_tensor *t_a = ggml_tanh(ctx, ggml_cont(ctx, ggml_view_2d(ctx, act, T_lat, hc, act->nb[1], 0)));
                ggml_tensor *s_a = ggml_sigmoid(ctx, ggml_cont(ctx, ggml_view_2d(ctx, act, T_lat, hc, act->nb[1],
                                                                                 (size_t)hc * act->nb[1])));
                ggml_tensor *acts = ggml_mul(ctx, t_a, s_a);
                ggml_tensor *rs = conv1d_k(ctx, acts, M.get(p + ".enc.res_skip_layers." + ls + ".weight"),
                                           M.get(p + ".enc.res_skip_layers." + ls + ".bias"), 1, 0, 1);
                if (l < M.cfg.flow_layers - 1) {
                    ggml_tensor *r_act = ggml_cont(ctx, ggml_view_2d(ctx, rs, T_lat, hc, rs->nb[1], 0));
                    ggml_tensor *s_sk  = ggml_cont(ctx, ggml_view_2d(ctx, rs, T_lat, hc, rs->nb[1], (size_t)hc * rs->nb[1]));
                    h = ggml_add(ctx, h, r_act);
                    out_wn = out_wn ? ggml_add(ctx, out_wn, s_sk) : s_sk;
                } else {
                    out_wn = out_wn ? ggml_add(ctx, out_wn, rs) : rs;
                }
            }
            ggml_tensor *m = conv1d_k(ctx, out_wn, M.get(p + ".post.weight"), M.get(p + ".post.bias"), 1, 0, 1);
            ggml_tensor *x1_new = ggml_sub(ctx, x1, m);
            x = ggml_concat(ctx, x0, x1_new, 1);
        }
        ggml_tensor *z_flow = x;
        if (!dump_flow.empty()) ggml_set_output(z_flow);

        // HiFi-GAN Generator (dec)
        ggml_tensor *d = conv1d_k(ctx, z_flow, M.get("dec.conv_pre.weight"), M.get("dec.conv_pre.bias"), 1, 3, 1);
        ggml_tensor *gc = conv1d_k(ctx, t_ge, M.get("dec.cond.weight"), M.get("dec.cond.bias"), 1, 0, 1);
        d = ggml_add(ctx, d, gc);

        int n_ups = (int)M.cfg.ups_rates.size();
        int n_k   = (int)M.cfg.res_kernels.size();
        for (int i = 0; i < n_ups; ++i) {
            int u = M.cfg.ups_rates[i];
            int k = M.cfg.ups_kernels[i];
            d = ggml_leaky_relu(ctx, d, LRELU_SLOPE, false);
            std::string up = "dec.ups." + std::to_string(i);
            ggml_tensor *wp = (i < (int)M.ups_poly_w.size()) ? M.ups_poly_w[i] : nullptr;
            d = conv_transpose1d_k(ctx, d, M.get(up + ".weight"), M.get(up + ".bias"), u, (k - u) / 2, wp);
            ggml_tensor *xs = nullptr;
            for (int j = 0; j < n_k; ++j) {
                ggml_tensor *r = resblock1_graph(ctx, M, d, i * n_k + j, M.cfg.res_kernels[j]);
                xs = xs ? ggml_add(ctx, xs, r) : r;
            }
            d = ggml_scale(ctx, xs, 1.0f / (float)n_k);
        }
        d = ggml_leaky_relu(ctx, d, FINAL_LRELU_SLOPE, false);
        ggml_tensor *post_b = M.w.count("dec.conv_post.bias") ? M.w.at("dec.conv_post.bias") : nullptr;
        d = conv1d_k(ctx, d, M.get("dec.conv_post.weight"), post_b, 1, 3, 1);
        ggml_tensor *wav = ggml_tanh(ctx, d);
        ggml_set_output(wav);

        ggml_cgraph *gf = ggml_new_graph_custom(ctx, 4096, false);
        if (!dump_flow.empty()) ggml_build_forward_expand(gf, z_flow);
        ggml_build_forward_expand(gf, wav);

        ggml_gallocr_t alloc = ggml_gallocr_new(ggml_backend_get_default_buffer_type(M.backend));
        if (!ggml_gallocr_alloc_graph(alloc, gf)) {
            std::cerr << "ERROR: flow+dec graph alloc failed\n";
            return 1;
        }

        std::vector<int32_t> flip_idx(M.cfg.inter_channels);
        for (int c = 0; c < M.cfg.inter_channels; ++c) flip_idx[c] = M.cfg.inter_channels - 1 - c;

        ggml_backend_tensor_set(t_zp,   z_p.data(),      0, ggml_nbytes(t_zp));
        ggml_backend_tensor_set(t_ge,   ge_host.data(),  0, ggml_nbytes(t_ge));
        ggml_backend_tensor_set(t_flip, flip_idx.data(), 0, ggml_nbytes(t_flip));

        ggml_backend_graph_compute(M.backend, gf);

        if (!dump_flow.empty()) {
            z_flow_host.resize(ggml_nelements(z_flow));
            ggml_backend_tensor_get(z_flow, z_flow_host.data(), 0, ggml_nbytes(z_flow));
            write_f32_file(dump_flow, z_flow_host);
        }
        wav_host.resize(ggml_nelements(wav));
        ggml_backend_tensor_get(wav, wav_host.data(), 0, ggml_nbytes(wav));

        ggml_gallocr_free(alloc);
        ggml_free(ctx);
    }
    auto t_fd1 = std::chrono::steady_clock::now();

    if (!dump_wav_f32.empty()) write_f32_file(dump_wav_f32, wav_host);
    if (!out_wav.empty()) write_wav_pcm16(out_wav, wav_host, M.cfg.sample_rate);

    double load_ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
    double enc_ms  = std::chrono::duration<double, std::milli>(t_enc1 - t_enc0).count();
    double fd_ms   = std::chrono::duration<double, std::milli>(t_fd1 - t_fd0).count();
    double total_ms = enc_ms + fd_ms;
    double audio_s = (double)wav_host.size() / (double)M.cfg.sample_rate;
    double rtf = (audio_s > 0.0) ? ((total_ms / 1000.0) / audio_s) : 0.0;

    std::cout << "{\"load_ms\":" << load_ms
              << ",\"enc_p_ms\":" << enc_ms
              << ",\"flow_dec_ms\":" << fd_ms
              << ",\"total_ms\":" << total_ms
              << ",\"codes\":" << codes.size()
              << ",\"frames\":" << T_lat
              << ",\"samples\":" << wav_host.size()
              << ",\"audio_s\":" << audio_s
              << ",\"rtf\":" << rtf << "}\n";
    return 0;
}

#endif // STARLIGHT_NO_MAIN
