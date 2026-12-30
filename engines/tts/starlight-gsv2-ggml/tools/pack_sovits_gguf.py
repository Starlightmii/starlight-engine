#!/usr/bin/env python3
"""pack_sovits_gguf.py (v4) — Packs GPT-SoVITS v2ProPlus Stage-2 (.pth) into GGUF v3:
  - Automatically folds PyTorch weight_norm (weight_g + weight_v -> weight)
  - Drops training-only enc_q.* and precomputed ref_enc/sv_emb/prelu/ge_to512/ssl_proj
    (use extract_ge_cache.py to precompute ge + ge_512 into a 6 KB SGE1 file)
  - Keeps dec.ups.* (ConvTranspose1d), embeddings, relative pos tables, norms, biases in F32
  - Stores Conv1d kernels in F16 (required by ggml_conv_1d im2col, ~2x smaller)
  - Embeds full Stage-2 hyperparameters (enc_p, MRTE, flow, dec) in GGUF KV metadata
  - Supports --synthetic-full to generate a tiny complete SynthesizerTrn GGUF + exact NumPy
    reference (codes, text, ge, m_p, logs_p, z_flow, wav) for end-to-end C++ parity testing.
"""
import argparse
import math
import os
import struct
import sys
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pack_t2s_gguf import GGML_TYPE_F16, GGML_TYPE_F32, write_gguf


def fold_weight_norm(sd_np: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Fold all *.weight_g + *.weight_v pairs into *.weight: w = g * v / ||v||_dim0."""
    out = {}
    consumed = set()
    for k, v in sd_np.items():
        if k.endswith(".weight_g"):
            prefix = k[:-len(".weight_g")]
            vk = prefix + ".weight_v"
            if vk in sd_np:
                g = v.astype(np.float32)
                wv = sd_np[vk].astype(np.float32)
                norm_axes = tuple(range(1, wv.ndim))
                norm = np.sqrt(np.sum(wv * wv, axis=norm_axes, keepdims=True) + 1e-12)
                out[prefix + ".weight"] = (g * wv / norm).astype(np.float32)
                consumed.add(k)
                consumed.add(vk)
                continue
        if k not in consumed:
            out[k] = v
    return out


def should_keep_inference_tensor(k: str) -> bool:
    if k.startswith(("dec.", "flow.", "enc_p.")):
        return True
    if k == "quantizer.vq.layers.0._codebook.embed":
        return True
    return False


def choose_ggml_type(k: str, arr: np.ndarray) -> int:
    keep_f32 = (
        k.startswith("dec.ups.")
        or k == "quantizer.vq.layers.0._codebook.embed"
        or k == "enc_p.text_embedding.weight"
        or k.endswith((".emb_rel_k", ".emb_rel_v", ".gamma", ".beta", ".bias"))
        or arr.ndim <= 1
    )
    return GGML_TYPE_F32 if keep_f32 else GGML_TYPE_F16


def _to_plain(obj):
    if isinstance(obj, dict):
        return {k: _to_plain(v) for k, v in obj.items()}
    if hasattr(obj, "__dict__") and not hasattr(obj, "detach"):
        return {k: _to_plain(v) for k, v in vars(obj).items()}
    return obj


def load_sovits_pth(pth_path: str):
    """Load GPT-SoVITS .pth, including version-prefixed ('01'/'05'/'06') archives."""
    import io
    import torch
    from gsv_tts.GPT_SoVITS import utils as _gsv_utils
    _gsv_utils.HParams.__module__ = "utils"
    sys.modules.setdefault("utils", _gsv_utils)
    if hasattr(torch.serialization, "add_safe_globals"):
        torch.serialization.add_safe_globals([_gsv_utils.HParams])
    with open(pth_path, "rb") as f:
        head = f.read(2)
        ckpt = (torch.load(io.BytesIO(b"PK" + f.read()), map_location="cpu", weights_only=False)
                if head in (b"01", b"05", b"06")
                else torch.load(pth_path, map_location="cpu", weights_only=False))
    return _to_plain(ckpt)


def convert_sovits(pth_path: str, out_path: str, keep_all: bool = False):
    import torch
    ckpt = load_sovits_pth(pth_path)
    sd = ckpt.get("weight", ckpt.get("model", ckpt))
    cfg = ckpt.get("config", {})
    mcfg = cfg.get("model", {})

    sd_np = {k: v.detach().float().cpu().numpy() for k, v in sd.items() if hasattr(v, "detach")}
    sd_folded = fold_weight_norm(sd_np)

    ups_rates = mcfg.get("upsample_rates", [10, 8, 2, 2, 2])
    ups_kernels = mcfg.get("upsample_kernel_sizes", [20, 16, 8, 2, 2])
    res_kernels = mcfg.get("resblock_kernel_sizes", [3, 7, 11])
    kv = {
        "general.architecture": "gsv2_sovits",
        "gsv2.version": str(cfg.get("version", "v2ProPlus")),
        "gsv2.sample_rate": int(cfg.get("data", {}).get("sampling_rate", 32000)),
        "gsv2.inter_channels": int(mcfg.get("inter_channels", 192)),
        "gsv2.hidden_channels": int(mcfg.get("hidden_channels", 192)),
        "gsv2.filter_channels": int(mcfg.get("filter_channels", 768)),
        "gsv2.n_heads": int(mcfg.get("n_heads", 2)),
        "gsv2.n_layers": int(mcfg.get("n_layers", 6)),
        "gsv2.kernel_size": int(mcfg.get("kernel_size", 3)),
        "gsv2.window_size": 4,
        "gsv2.gin_channels": int(mcfg.get("gin_channels", 1024)),
        "gsv2.mrte_hidden": 512,
        "gsv2.mrte_heads": 4,
        "gsv2.n_flows": 4,
        "gsv2.flow_layers": 4,
        "gsv2.upsample_initial_channel": int(mcfg.get("upsample_initial_channel", 768)),
        "gsv2.num_upsamples": len(ups_rates),
        "gsv2.num_kernels": len(res_kernels),
        "gsv2.upsample_rates": ",".join(str(x) for x in ups_rates),
        "gsv2.upsample_kernels": ",".join(str(x) for x in ups_kernels),
        "gsv2.resblock_kernels": ",".join(str(x) for x in res_kernels),
    }

    tensors = []
    n_f32 = n_f16 = n_dropped = 0
    for k, arr in sd_folded.items():
        if not keep_all and not should_keep_inference_tensor(k):
            n_dropped += 1
            continue
        gtype = choose_ggml_type(k, arr)
        if gtype == GGML_TYPE_F32:
            n_f32 += 1
        else:
            n_f16 += 1
        tensors.append((k, arr, gtype))

    write_gguf(out_path, kv, tensors)
    sz_mb = os.path.getsize(out_path) / (1024 * 1024)
    print(
        f"Wrote {out_path} ({sz_mb:.2f} MB | {len(tensors)} tensors: "
        f"{n_f32} F32, {n_f16} F16 | dropped {n_dropped} train/ref tensors)"
    )


# ---------------------------------------------------------------------------
# Pure-NumPy reference implementation for --synthetic-full end-to-end parity
# ---------------------------------------------------------------------------
def _conv1d_np(x, w, b=None, stride=1, pad=0, dil=1):
    # x: (C_in, T), w: (C_out, C_in, K)
    cin, T = x.shape
    cout, _, K = w.shape
    if pad > 0:
        x = np.pad(x, ((0, 0), (pad, pad)))
    T_p = x.shape[1]
    T_out = (T_p - dil * (K - 1) - 1) // stride + 1
    out = np.zeros((cout, T_out), dtype=np.float32)
    for k in range(K):
        sl = x[:, k * dil : k * dil + T_out * stride : stride]
        out += w[:, :, k] @ sl
    if b is not None:
        out += b[:, None]
    return out


def _conv_transpose1d_np(x, w, b=None, stride=1, pad=0):
    # x: (C_in, T), w: (C_in, C_out, K)
    cin, T = x.shape
    _, cout, K = w.shape
    T_full = (T - 1) * stride + K
    out = np.zeros((cout, T_full), dtype=np.float32)
    for t in range(T):
        # out[:, t*stride : t*stride+K] += sum_c x[c, t] * w[c, :, :]
        out[:, t * stride : t * stride + K] += np.tensordot(x[:, t], w, axes=([0], [0]))
    if pad > 0:
        out = out[:, pad:-pad]
    if b is not None:
        out += b[:, None]
    return out


def _layer_norm_np(x, gamma, beta, eps=1e-5):
    # x: (C, T)
    mean = x.mean(axis=0, keepdims=True)
    var = ((x - mean) ** 2).mean(axis=0, keepdims=True)
    y = (x - mean) / np.sqrt(var + eps)
    return y * gamma[:, None] + beta[:, None]


def _softmax_np(x, axis=-1):
    m = np.max(x, axis=axis, keepdims=True)
    e = np.exp(x - m)
    return e / np.sum(e, axis=axis, keepdims=True)


def _get_rel_emb_np(emb, L, W):
    # emb: (1, 2*W+1, dk)
    pad_len = max(L - (W + 1), 0)
    s0 = max((W + 1) - L, 0)
    s1 = s0 + 2 * L - 1
    if pad_len > 0:
        emb = np.pad(emb, ((0, 0), (pad_len, pad_len), (0, 0)))
    return emb[:, s0:s1, :]


def _rel_to_abs_np(x):
    # x: (H, L, 2L-1) -> (H, L, L)
    H, L, _ = x.shape
    x = np.pad(x, ((0, 0), (0, 0), (0, 1)))
    x = x.reshape(H, L * 2 * L)
    x = np.pad(x, ((0, 0), (0, L - 1)))
    x = x.reshape(H, L + 1, 2 * L - 1)[:, :L, L - 1 :]
    return x


def _abs_to_rel_np(x):
    # x: (H, L, L) -> (H, L, 2L-1)
    H, L, _ = x.shape
    x = np.pad(x, ((0, 0), (0, 0), (0, L - 1)))
    x = x.reshape(H, L * (2 * L - 1))
    x = np.pad(x, ((0, 0), (L, 0)))
    x = x.reshape(H, L, 2 * L)[:, :, 1:]
    return x


def _mha_np(xq, xkv, raw, prefix, n_heads, window_size=None):
    q = _conv1d_np(xq, raw[f"{prefix}.conv_q.weight"], raw[f"{prefix}.conv_q.bias"])
    k = _conv1d_np(xkv, raw[f"{prefix}.conv_k.weight"], raw[f"{prefix}.conv_k.bias"])
    v = _conv1d_np(xkv, raw[f"{prefix}.conv_v.weight"], raw[f"{prefix}.conv_v.bias"])
    D, Tq = q.shape
    Tk = k.shape[1]
    dk = D // n_heads
    Q = q.reshape(n_heads, dk, Tq).transpose(0, 2, 1)  # (H, Tq, dk)
    K = k.reshape(n_heads, dk, Tk).transpose(0, 2, 1)  # (H, Tk, dk)
    V = v.reshape(n_heads, dk, Tk).transpose(0, 2, 1)  # (H, Tk, dk)
    Qs = Q / math.sqrt(dk)
    scores = np.matmul(Qs, K.transpose(0, 2, 1))       # (H, Tq, Tk)
    if window_size is not None:
        ek = _get_rel_emb_np(raw[f"{prefix}.emb_rel_k"], Tk, window_size)  # (1, 2L-1, dk)
        rel_logits = np.matmul(Qs, ek.transpose(0, 2, 1))
        scores = scores + _rel_to_abs_np(rel_logits)
    p_attn = _softmax_np(scores, axis=-1)
    out = np.matmul(p_attn, V)                         # (H, Tq, dk)
    if window_size is not None:
        rw = _abs_to_rel_np(p_attn)
        ev = _get_rel_emb_np(raw[f"{prefix}.emb_rel_v"], Tk, window_size)
        out = out + np.matmul(rw, ev)
    out = out.transpose(0, 2, 1).reshape(D, Tq)
    return _conv1d_np(out, raw[f"{prefix}.conv_o.weight"], raw[f"{prefix}.conv_o.bias"])


def _encoder_np(x, raw, prefix, n_layers, n_heads, kernel_size, window_size):
    pad = (kernel_size - 1) // 2
    for i in range(n_layers):
        y = _mha_np(x, x, raw, f"{prefix}.attn_layers.{i}", n_heads, window_size)
        x = _layer_norm_np(
            x + y, raw[f"{prefix}.norm_layers_1.{i}.gamma"], raw[f"{prefix}.norm_layers_1.{i}.beta"]
        )
        h = _conv1d_np(
            x, raw[f"{prefix}.ffn_layers.{i}.conv_1.weight"], raw[f"{prefix}.ffn_layers.{i}.conv_1.bias"], 1, pad, 1
        )
        h = np.maximum(h, 0.0)
        h = _conv1d_np(
            h, raw[f"{prefix}.ffn_layers.{i}.conv_2.weight"], raw[f"{prefix}.ffn_layers.{i}.conv_2.bias"], 1, pad, 1
        )
        x = _layer_norm_np(
            x + h, raw[f"{prefix}.norm_layers_2.{i}.gamma"], raw[f"{prefix}.norm_layers_2.{i}.beta"]
        )
    return x


def make_synthetic_full(out_gguf: str, ref_dir: str):
    """Tiny complete SynthesizerTrn (quantizer + enc_p + flow + dec) + NumPy reference."""
    os.makedirs(ref_dir, exist_ok=True)
    rng = np.random.default_rng(1234)

    ssl_dim = 16
    ic = 12       # inter_channels (must be even)
    hc = 12       # hidden_channels
    fc = 24       # filter_channels
    n_heads = 2
    n_layers = 2  # encoder_ssl: 1, encoder_text: 2, encoder2: 1
    k_enc = 3
    W = 4
    gin = 16
    mrte_h = 16
    mrte_heads = 4
    n_flows = 2
    flow_layers = 2
    ch0 = 16
    ups_rates = [4, 2]
    ups_kernels = [8, 4]
    res_kernels = [3, 5]
    res_dils = [[1, 3, 5], [1, 3, 5]]
    vocab = 32
    bins = 32

    def rw(*s, scale=0.1):
        return (rng.standard_normal(s) * scale).astype(np.float32)

    raw = {
        "quantizer.vq.layers.0._codebook.embed": rw(bins, ssl_dim, scale=0.3),
        "enc_p.ssl_proj.weight": rw(hc, ssl_dim, 1),
        "enc_p.ssl_proj.bias": rw(hc, scale=0.05),
        "enc_p.text_embedding.weight": rw(vocab, hc, scale=0.3),
        "enc_p.proj.weight": rw(ic * 2, hc, 1),
        "enc_p.proj.bias": rw(ic * 2, scale=0.05),
        # MRTE
        "enc_p.mrte.c_pre.weight": rw(mrte_h, hc, 1),
        "enc_p.mrte.c_pre.bias": rw(mrte_h, scale=0.05),
        "enc_p.mrte.text_pre.weight": rw(mrte_h, hc, 1),
        "enc_p.mrte.text_pre.bias": rw(mrte_h, scale=0.05),
        "enc_p.mrte.c_post.weight": rw(hc, mrte_h, 1),
        "enc_p.mrte.c_post.bias": rw(hc, scale=0.05),
    }
    for proj in ("conv_q", "conv_k", "conv_v", "conv_o"):
        raw[f"enc_p.mrte.cross_attention.{proj}.weight"] = rw(mrte_h, mrte_h, 1)
        raw[f"enc_p.mrte.cross_attention.{proj}.bias"] = rw(mrte_h, scale=0.05)

    def add_encoder(prefix, nl):
        dk = hc // n_heads
        for i in range(nl):
            raw[f"{prefix}.attn_layers.{i}.emb_rel_k"] = rw(1, 2 * W + 1, dk)
            raw[f"{prefix}.attn_layers.{i}.emb_rel_v"] = rw(1, 2 * W + 1, dk)
            for p in ("conv_q", "conv_k", "conv_v", "conv_o"):
                raw[f"{prefix}.attn_layers.{i}.{p}.weight"] = rw(hc, hc, 1)
                raw[f"{prefix}.attn_layers.{i}.{p}.bias"] = rw(hc, scale=0.05)
            raw[f"{prefix}.norm_layers_1.{i}.gamma"] = np.ones(hc, np.float32) + rw(hc, scale=0.05)
            raw[f"{prefix}.norm_layers_1.{i}.beta"] = rw(hc, scale=0.05)
            raw[f"{prefix}.ffn_layers.{i}.conv_1.weight"] = rw(fc, hc, k_enc)
            raw[f"{prefix}.ffn_layers.{i}.conv_1.bias"] = rw(fc, scale=0.05)
            raw[f"{prefix}.ffn_layers.{i}.conv_2.weight"] = rw(hc, fc, k_enc)
            raw[f"{prefix}.ffn_layers.{i}.conv_2.bias"] = rw(hc, scale=0.05)
            raw[f"{prefix}.norm_layers_2.{i}.gamma"] = np.ones(hc, np.float32) + rw(hc, scale=0.05)
            raw[f"{prefix}.norm_layers_2.{i}.beta"] = rw(hc, scale=0.05)

    add_encoder("enc_p.encoder_ssl", n_layers // 2)
    add_encoder("enc_p.encoder_text", n_layers)
    add_encoder("enc_p.encoder2", n_layers // 2)

    # Flow (n_flows coupling layers at even indices 0, 2, ...)
    half = ic // 2
    for f_i in range(n_flows):
        idx = f_i * 2
        p = f"flow.flows.{idx}"
        raw[f"{p}.pre.weight"] = rw(hc, half, 1)
        raw[f"{p}.pre.bias"] = rw(hc, scale=0.05)
        raw[f"{p}.enc.cond_layer.weight"] = rw(2 * hc * flow_layers, gin, 1)
        raw[f"{p}.enc.cond_layer.bias"] = rw(2 * hc * flow_layers, scale=0.05)
        for l in range(flow_layers):
            raw[f"{p}.enc.in_layers.{l}.weight"] = rw(2 * hc, hc, 5)
            raw[f"{p}.enc.in_layers.{l}.bias"] = rw(2 * hc, scale=0.05)
            rs_out = 2 * hc if l < flow_layers - 1 else hc
            raw[f"{p}.enc.res_skip_layers.{l}.weight"] = rw(rs_out, hc, 1)
            raw[f"{p}.enc.res_skip_layers.{l}.bias"] = rw(rs_out, scale=0.05)
        raw[f"{p}.post.weight"] = rw(half, hc, 1)
        raw[f"{p}.post.bias"] = rw(half, scale=0.05)

    # Dec (HiFi-GAN)
    raw["dec.conv_pre.weight"] = rw(ch0, ic, 7)
    raw["dec.conv_pre.bias"] = rw(ch0, scale=0.05)
    raw["dec.cond.weight"] = rw(ch0, gin, 1)
    raw["dec.cond.bias"] = rw(ch0, scale=0.05)
    for i, (u, k) in enumerate(zip(ups_rates, ups_kernels)):
        c_in = ch0 // (2 ** i)
        c_out = ch0 // (2 ** (i + 1))
        raw[f"dec.ups.{i}.weight"] = rw(c_in, c_out, k)
        raw[f"dec.ups.{i}.bias"] = rw(c_out, scale=0.05)
        for j, rk in enumerate(res_kernels):
            rb = i * len(res_kernels) + j
            for m in range(3):
                raw[f"dec.resblocks.{rb}.convs1.{m}.weight"] = rw(c_out, c_out, rk)
                raw[f"dec.resblocks.{rb}.convs1.{m}.bias"] = rw(c_out, scale=0.05)
                raw[f"dec.resblocks.{rb}.convs2.{m}.weight"] = rw(c_out, c_out, rk)
                raw[f"dec.resblocks.{rb}.convs2.{m}.bias"] = rw(c_out, scale=0.05)
    c_last = ch0 // (2 ** len(ups_rates))
    raw["dec.conv_post.weight"] = rw(1, c_last, 7)

    kv = {
        "general.architecture": "gsv2_sovits",
        "gsv2.version": "v2ProPlus",
        "gsv2.sample_rate": 32000,
        "gsv2.inter_channels": ic,
        "gsv2.hidden_channels": hc,
        "gsv2.filter_channels": fc,
        "gsv2.n_heads": n_heads,
        "gsv2.n_layers": n_layers,
        "gsv2.kernel_size": k_enc,
        "gsv2.window_size": W,
        "gsv2.gin_channels": gin,
        "gsv2.mrte_hidden": mrte_h,
        "gsv2.mrte_heads": mrte_heads,
        "gsv2.n_flows": n_flows,
        "gsv2.flow_layers": flow_layers,
        "gsv2.upsample_initial_channel": ch0,
        "gsv2.num_upsamples": len(ups_rates),
        "gsv2.num_kernels": len(res_kernels),
        "gsv2.upsample_rates": ",".join(str(x) for x in ups_rates),
        "gsv2.upsample_kernels": ",".join(str(x) for x in ups_kernels),
        "gsv2.resblock_kernels": ",".join(str(x) for x in res_kernels),
    }

    tensors = []
    # Quantize to F16 where GGUF stores F16 so NumPy reference matches GGUF weights
    ref_w = {}
    for k, arr in raw.items():
        gtype = choose_ggml_type(k, arr)
        tensors.append((k, arr, gtype))
        ref_w[k] = arr.astype(np.float16).astype(np.float32) if gtype == GGML_TYPE_F16 else arr.astype(np.float32)

    write_gguf(out_gguf, kv, tensors)

    # Run NumPy reference forward pass (noise_scale = 0.0)
    codes = rng.integers(0, bins, size=(6,), dtype=np.int32)
    text = rng.integers(0, vocab, size=(9,), dtype=np.int32)
    ge = rw(gin, 1, scale=0.3)
    ge_512 = rw(mrte_h, 1, scale=0.3)

    # 1. Quantizer decode + 2x nearest
    q = ref_w["quantizer.vq.layers.0._codebook.embed"][codes].T  # (ssl_dim, T_code)
    q2 = np.repeat(q, 2, axis=1)                                 # (ssl_dim, 2*T_code)

    # 2. enc_p
    y = _conv1d_np(q2, ref_w["enc_p.ssl_proj.weight"], ref_w["enc_p.ssl_proj.bias"])
    y = _encoder_np(y, ref_w, "enc_p.encoder_ssl", n_layers // 2, n_heads, k_enc, W)
    te = ref_w["enc_p.text_embedding.weight"][text].T
    te = _encoder_np(te, ref_w, "enc_p.encoder_text", n_layers, n_heads, k_enc, W)
    # MRTE
    c_pre = _conv1d_np(y, ref_w["enc_p.mrte.c_pre.weight"], ref_w["enc_p.mrte.c_pre.bias"])
    t_pre = _conv1d_np(te, ref_w["enc_p.mrte.text_pre.weight"], ref_w["enc_p.mrte.text_pre.bias"])
    ca = _mha_np(c_pre, t_pre, ref_w, "enc_p.mrte.cross_attention", mrte_heads, None)
    y = _conv1d_np(ca + c_pre + ge_512, ref_w["enc_p.mrte.c_post.weight"], ref_w["enc_p.mrte.c_post.bias"])
    y = _encoder_np(y, ref_w, "enc_p.encoder2", n_layers // 2, n_heads, k_enc, W)
    stats = _conv1d_np(y, ref_w["enc_p.proj.weight"], ref_w["enc_p.proj.bias"])
    m_p = stats[:ic]
    logs_p = stats[ic:]

    # 3. Flow (reverse, mean_only=True)
    x = m_p.copy()
    for f_i in range(n_flows - 1, -1, -1):
        # Flip channels
        x = x[::-1, :].copy()
        p = f"flow.flows.{f_i * 2}"
        x0, x1 = x[:half], x[half:]
        h = _conv1d_np(x0, ref_w[f"{p}.pre.weight"], ref_w[f"{p}.pre.bias"])
        g_all = _conv1d_np(ge, ref_w[f"{p}.enc.cond_layer.weight"], ref_w[f"{p}.enc.cond_layer.bias"])
        out_wn = np.zeros_like(h)
        for l in range(flow_layers):
            xin = _conv1d_np(h, ref_w[f"{p}.enc.in_layers.{l}.weight"], ref_w[f"{p}.enc.in_layers.{l}.bias"], 1, 2, 1)
            gl = g_all[l * 2 * hc : (l + 1) * 2 * hc, :]
            act = xin + gl
            acts = np.tanh(act[:hc]) * (1.0 / (1.0 + np.exp(-act[hc:])))
            rs = _conv1d_np(acts, ref_w[f"{p}.enc.res_skip_layers.{l}.weight"], ref_w[f"{p}.enc.res_skip_layers.{l}.bias"])
            if l < flow_layers - 1:
                h = h + rs[:hc]
                out_wn = out_wn + rs[hc:]
            else:
                out_wn = out_wn + rs
        m = _conv1d_np(out_wn, ref_w[f"{p}.post.weight"], ref_w[f"{p}.post.bias"])
        x1 = x1 - m
        x = np.concatenate([x0, x1], axis=0)
    z_flow = x

    # 4. Dec (HiFi-GAN)
    d = _conv1d_np(z_flow, ref_w["dec.conv_pre.weight"], ref_w["dec.conv_pre.bias"], 1, 3, 1)
    d = d + _conv1d_np(ge, ref_w["dec.cond.weight"], ref_w["dec.cond.bias"])
    for i, (u, k) in enumerate(zip(ups_rates, ups_kernels)):
        d = np.where(d > 0, d, d * 0.1)
        d = _conv_transpose1d_np(d, ref_w[f"dec.ups.{i}.weight"], ref_w[f"dec.ups.{i}.bias"], u, (k - u) // 2)
        xs = None
        for j, (rk, dils) in enumerate(zip(res_kernels, res_dils)):
            rb = i * len(res_kernels) + j
            xr = d.copy()
            for m, dl in enumerate(dils):
                xt = np.where(xr > 0, xr, xr * 0.1)
                xt = _conv1d_np(xt, ref_w[f"dec.resblocks.{rb}.convs1.{m}.weight"], ref_w[f"dec.resblocks.{rb}.convs1.{m}.bias"], 1, (rk * dl - dl) // 2, dl)
                xt = np.where(xt > 0, xt, xt * 0.1)
                xt = _conv1d_np(xt, ref_w[f"dec.resblocks.{rb}.convs2.{m}.weight"], ref_w[f"dec.resblocks.{rb}.convs2.{m}.bias"], 1, (rk - 1) // 2, 1)
                xr = xr + xt
            xs = xr if xs is None else xs + xr
        d = xs / len(res_kernels)
    d = np.where(d > 0, d, d * 0.01)
    d = _conv1d_np(d, ref_w["dec.conv_post.weight"], None, 1, 3, 1)
    wav = np.tanh(d).reshape(-1).astype(np.float32)

    codes.tofile(os.path.join(ref_dir, "codes.i32"))
    text.tofile(os.path.join(ref_dir, "text.i32"))
    with open(os.path.join(ref_dir, "ge.bin"), "wb") as f:
        f.write(b"SGE1")
        f.write(struct.pack("<II", gin, mrte_h))
        f.write(ge.reshape(-1).astype(np.float32).tobytes())
        f.write(ge_512.reshape(-1).astype(np.float32).tobytes())
    m_p.astype(np.float32).tofile(os.path.join(ref_dir, "m_p.f32"))
    logs_p.astype(np.float32).tofile(os.path.join(ref_dir, "logs_p.f32"))
    z_flow.astype(np.float32).tofile(os.path.join(ref_dir, "z_flow.f32"))
    wav.tofile(os.path.join(ref_dir, "wav_ref.f32"))
    print(f"Synthetic full SoVITS written: {out_gguf} + refs in {ref_dir} (wav samples={len(wav)})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pth")
    ap.add_argument("--out", required=True)
    ap.add_argument("--keep-all", action="store_true", help="Keep train/ref tensors too")
    ap.add_argument("--synthetic-full", action="store_true")
    ap.add_argument("--ref-dir", default="/tmp/sovits_full_ref")
    args = ap.parse_args()

    if args.synthetic_full:
        make_synthetic_full(args.out, args.ref_dir)
    else:
        assert args.pth, "--pth required unless --synthetic-full"
        convert_sovits(args.pth, args.out, keep_all=args.keep_all)


if __name__ == "__main__":
    main()
