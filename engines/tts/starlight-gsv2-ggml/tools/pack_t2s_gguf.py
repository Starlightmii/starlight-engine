#!/usr/bin/env python3
"""pack_t2s_gguf.py — Convert GPT-SoVITS v2/v2ProPlus Stage-1 T2S (.ckpt) to GGUF v3.
Quantizes 24-layer Transformer Linear weights + ar_predict_layer to Q8_0 (~2x smaller,
<0.001 logit drift), while keeping embeddings, LayerNorms, biases, and alpha in F32.
Also supports --synthetic to emit a tiny valid test GGUF for C++ ggml parity verification.
"""
import argparse
import os
import struct
import numpy as np

GGUF_MAGIC = b"GGUF"
GGUF_VERSION = 3
GGUF_ALIGN = 32

# GGUF value types
VT_UINT32 = 4
VT_FLOAT32 = 6
VT_STRING = 8

# GGML tensor types
GGML_TYPE_F32 = 0
GGML_TYPE_F16 = 1
GGML_TYPE_Q8_0 = 8  # block size 32: fp16 scale (2B) + 32x int8 (32B) = 34B per 32 floats


def quantize_q8_0(arr: np.ndarray) -> bytes:
    """Block-wise GGML Q8_0 quantization along the last dimension (must be divisible by 32)."""
    f = np.ascontiguousarray(arr, dtype=np.float32)
    assert f.shape[-1] % 32 == 0, f"Last dim {f.shape[-1]} not divisible by 32"
    blocks = f.reshape(-1, 32)
    amax = np.max(np.abs(blocks), axis=1, keepdims=True)
    d = amax / 127.0
    inv_d = np.where(d > 0.0, 1.0 / d, 0.0)
    qs = np.clip(np.round(blocks * inv_d), -127, 127).astype(np.int8)
    d_f16 = d.astype(np.float16).reshape(-1, 1).view(np.uint8)  # (N, 2)
    out = np.concatenate([d_f16, qs.view(np.uint8)], axis=1)    # (N, 34)
    return out.tobytes()


def dequantize_q8_0(raw: bytes, shape) -> np.ndarray:
    buf = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 34)
    d = buf[:, :2].copy().view(np.float16).astype(np.float32)
    qs = buf[:, 2:].view(np.int8).astype(np.float32)
    return (qs * d).reshape(shape)


def _pack_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("<Q", len(b)) + b


def write_gguf(out_path: str, kv: dict, tensors: list[tuple[str, np.ndarray, int]]):
    """Write a standard GGUF v3 file readable by gguf_init_from_file()."""
    header = bytearray()
    header += GGUF_MAGIC
    header += struct.pack("<IQQ", GGUF_VERSION, len(tensors), len(kv))

    for k, v in kv.items():
        header += _pack_str(k)
        if isinstance(v, str):
            header += struct.pack("<I", VT_STRING) + _pack_str(v)
        elif isinstance(v, float):
            header += struct.pack("<If", VT_FLOAT32, v)
        else:
            header += struct.pack("<II", VT_UINT32, int(v))

    # Prepare tensor payloads & info table (GGML dims are reversed vs numpy: ne[0] = innermost)
    payloads = []
    offset = 0
    for name, arr, gtype in tensors:
        if gtype == GGML_TYPE_Q8_0:
            raw = quantize_q8_0(arr)
        elif gtype == GGML_TYPE_F16:
            raw = np.ascontiguousarray(arr, dtype=np.float16).tobytes()
        else:
            raw = np.ascontiguousarray(arr, dtype=np.float32).tobytes()
        pad = (GGUF_ALIGN - (len(raw) % GGUF_ALIGN)) % GGUF_ALIGN
        ne = list(reversed(arr.shape))
        header += _pack_str(name)
        header += struct.pack("<I", len(ne))
        for d in ne:
            header += struct.pack("<Q", int(d))
        header += struct.pack("<IQ", gtype, offset)
        payloads.append(raw + b"\x00" * pad)
        offset += len(raw) + pad

    # Pad header to GGUF_ALIGN
    hpad = (GGUF_ALIGN - (len(header) % GGUF_ALIGN)) % GGUF_ALIGN
    header += b"\x00" * hpad

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(header)
        for p in payloads:
            f.write(p)


def convert_ckpt(ckpt_path: str, out_path: str, quant_q8: bool = True):
    import torch
    ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=False)
    cfg = ckpt["config"]["model"]
    sd = ckpt["weight"]

    n_layer = int(cfg["n_layer"])
    n_head = int(cfg["head"])
    hidden = int(cfg["embedding_dim"])
    vocab_size = int(cfg["vocab_size"])
    phoneme_vocab = int(cfg["phoneme_vocab_size"])
    eos = int(cfg["EOS"])

    kv = {
        "general.architecture": "gsv2_t2s",
        "gsv2.n_layer": n_layer,
        "gsv2.n_head": n_head,
        "gsv2.hidden_dim": hidden,
        "gsv2.ffn_dim": hidden * 4,
        "gsv2.vocab_size": vocab_size,
        "gsv2.phoneme_vocab_size": phoneme_vocab,
        "gsv2.eos_token": eos,
    }

    def get_np(k):
        if k in sd:
            return sd[k].detach().float().cpu().numpy()
        alt = k[6:] if k.startswith("model.") else "model." + k
        return sd[alt].detach().float().cpu().numpy()

    w_type = GGML_TYPE_Q8_0 if quant_q8 else GGML_TYPE_F32
    tensors = [
        ("ar_text_emb.weight",  get_np("model.ar_text_embedding.word_embeddings.weight"), GGML_TYPE_F32),
        ("ar_text_pos.alpha",   get_np("model.ar_text_position.alpha").reshape(1),        GGML_TYPE_F32),
        ("ar_audio_emb.weight", get_np("model.ar_audio_embedding.word_embeddings.weight"), GGML_TYPE_F32),
        ("ar_audio_pos.alpha",  get_np("model.ar_audio_position.alpha").reshape(1),       GGML_TYPE_F32),
        ("bert_proj.weight",    get_np("model.bert_proj.weight"),                         w_type),
        ("bert_proj.bias",      get_np("model.bert_proj.bias"),                           GGML_TYPE_F32),
        ("ar_predict.weight",   get_np("model.ar_predict_layer.weight"),                  w_type),
    ]

    for i in range(n_layer):
        p = f"model.h.layers.{i}"
        tensors.extend([
            (f"blk.{i}.qkv.weight",      get_np(f"{p}.self_attn.in_proj_weight"), w_type),
            (f"blk.{i}.qkv.bias",        get_np(f"{p}.self_attn.in_proj_bias"),   GGML_TYPE_F32),
            (f"blk.{i}.out_proj.weight", get_np(f"{p}.self_attn.out_proj.weight"), w_type),
            (f"blk.{i}.out_proj.bias",   get_np(f"{p}.self_attn.out_proj.bias"),   GGML_TYPE_F32),
            (f"blk.{i}.norm1.weight",    get_np(f"{p}.norm1.weight"),              GGML_TYPE_F32),
            (f"blk.{i}.norm1.bias",      get_np(f"{p}.norm1.bias"),                GGML_TYPE_F32),
            (f"blk.{i}.mlp0.weight",     get_np(f"{p}.linear1.weight"),            w_type),
            (f"blk.{i}.mlp0.bias",       get_np(f"{p}.linear1.bias"),              GGML_TYPE_F32),
            (f"blk.{i}.mlp2.weight",     get_np(f"{p}.linear2.weight"),            w_type),
            (f"blk.{i}.mlp2.bias",       get_np(f"{p}.linear2.bias"),              GGML_TYPE_F32),
            (f"blk.{i}.norm2.weight",    get_np(f"{p}.norm2.weight"),              GGML_TYPE_F32),
            (f"blk.{i}.norm2.bias",      get_np(f"{p}.norm2.bias"),                GGML_TYPE_F32),
        ])

    write_gguf(out_path, kv, tensors)
    sz_mb = os.path.getsize(out_path) / (1024 * 1024)
    print(f"Wrote {out_path} ({sz_mb:.2f} MB, {len(tensors)} tensors, quant={'Q8_0' if quant_q8 else 'F32'})")


def make_synthetic(out_path: str, ref_npz: str, quant_q8: bool = True):
    """Build a small 2-layer T2S GGUF + exact NumPy reference logits for automated C++ parity check."""
    rng = np.random.default_rng(1234)
    n_layer, n_head, hidden, ffn = 2, 4, 64, 256
    vocab, pvocab, eos = 128, 64, 127
    w_type = GGML_TYPE_Q8_0 if quant_q8 else GGML_TYPE_F32

    def randw(*s):
        return (rng.standard_normal(s) * 0.08).astype(np.float32)

    kv = {
        "general.architecture": "gsv2_t2s",
        "gsv2.n_layer": n_layer,
        "gsv2.n_head": n_head,
        "gsv2.hidden_dim": hidden,
        "gsv2.ffn_dim": ffn,
        "gsv2.vocab_size": vocab,
        "gsv2.phoneme_vocab_size": pvocab,
        "gsv2.eos_token": eos,
    }
    raw_tensors = {
        "ar_text_emb.weight":  randw(pvocab, hidden),
        "ar_text_pos.alpha":   np.array([1.0], dtype=np.float32),
        "ar_audio_emb.weight": randw(vocab, hidden),
        "ar_audio_pos.alpha":  np.array([1.0], dtype=np.float32),
        "bert_proj.weight":    randw(hidden, 64),
        "bert_proj.bias":      randw(hidden),
        "ar_predict.weight":   randw(vocab, hidden),
    }
    for i in range(n_layer):
        raw_tensors[f"blk.{i}.qkv.weight"]      = randw(hidden * 3, hidden)
        raw_tensors[f"blk.{i}.qkv.bias"]        = randw(hidden * 3)
        raw_tensors[f"blk.{i}.out_proj.weight"] = randw(hidden, hidden)
        raw_tensors[f"blk.{i}.out_proj.bias"]   = randw(hidden)
        raw_tensors[f"blk.{i}.norm1.weight"]    = np.ones(hidden, dtype=np.float32)
        raw_tensors[f"blk.{i}.norm1.bias"]      = np.zeros(hidden, dtype=np.float32)
        raw_tensors[f"blk.{i}.mlp0.weight"]     = randw(ffn, hidden)
        raw_tensors[f"blk.{i}.mlp0.bias"]       = randw(ffn)
        raw_tensors[f"blk.{i}.mlp2.weight"]     = randw(hidden, ffn)
        raw_tensors[f"blk.{i}.mlp2.bias"]       = randw(hidden)
        raw_tensors[f"blk.{i}.norm2.weight"]    = np.ones(hidden, dtype=np.float32)
        raw_tensors[f"blk.{i}.norm2.bias"]      = np.zeros(hidden, dtype=np.float32)

    q_names = {k for k in raw_tensors if k.endswith(".weight") and not any(x in k for x in ("emb", "norm"))}
    tlist = [(k, v, w_type if k in q_names else GGML_TYPE_F32) for k, v in raw_tensors.items()]
    write_gguf(out_path, kv, tlist)

    # Compute exact reference logits using dequantized weights (so we test C++ graph math directly)
    W = {k: (dequantize_q8_0(quantize_q8_0(v), v.shape) if (quant_q8 and k in q_names) else v)
         for k, v in raw_tensors.items()}

    def sin_pe(length, dim):
        pos = np.arange(length, dtype=np.float32)[:, None]
        div = np.exp(np.arange(0, dim, 2, dtype=np.float32) * -(np.log(10000.0) / dim))
        pe = np.zeros((length, dim), dtype=np.float32)
        pe[:, 0::2] = np.sin(pos * div)
        pe[:, 1::2] = np.cos(pos * div)
        return pe

    def ln(x, g, b, eps=1e-5):
        m = x.mean(axis=-1, keepdims=True)
        v = ((x - m) ** 2).mean(axis=-1, keepdims=True)
        return (x - m) / np.sqrt(v + eps) * g + b

    text_ids = np.array([3, 7, 11, 2], dtype=np.int32)
    audio_ids = np.array([5, 19, 42], dtype=np.int32)
    x_len, y_len = len(text_ids), len(audio_ids)

    x_emb = W["ar_text_emb.weight"][text_ids] + W["ar_text_pos.alpha"][0] * sin_pe(x_len, hidden)
    # English BERT is all zeros -> bert_proj(0) = bert_proj.bias
    x_emb = x_emb + W["bert_proj.bias"][None, :]
    y_emb = W["ar_audio_emb.weight"][audio_ids] + W["ar_audio_pos.alpha"][0] * sin_pe(y_len, hidden)
    h = np.concatenate([x_emb, y_emb], axis=0)  # (L, hidden)
    L = x_len + y_len

    # T2S mask: text attends to all text; audio attends to all text + causal audio
    mask = np.full((L, L), -1e9, dtype=np.float32)
    mask[:x_len, :x_len] = 0.0
    for r in range(x_len, L):
        mask[r, :r + 1] = 0.0

    head_dim = hidden // n_head
    for i in range(n_layer):
        res = h
        qkv = h @ W[f"blk.{i}.qkv.weight"].T + W[f"blk.{i}.qkv.bias"]
        q, k, v = np.split(qkv, 3, axis=-1)
        q = q.reshape(L, n_head, head_dim).transpose(1, 0, 2)
        k = k.reshape(L, n_head, head_dim).transpose(1, 0, 2)
        v = v.reshape(L, n_head, head_dim).transpose(1, 0, 2)
        scores = (q @ k.transpose(0, 2, 1)) / np.sqrt(head_dim) + mask[None, :, :]
        scores = scores - scores.max(axis=-1, keepdims=True)
        probs = np.exp(scores) / np.exp(scores).sum(axis=-1, keepdims=True)
        attn = (probs @ v).transpose(1, 0, 2).reshape(L, hidden)
        h = ln(res + (attn @ W[f"blk.{i}.out_proj.weight"].T + W[f"blk.{i}.out_proj.bias"]),
               W[f"blk.{i}.norm1.weight"], W[f"blk.{i}.norm1.bias"])
        mlp = np.maximum(0.0, h @ W[f"blk.{i}.mlp0.weight"].T + W[f"blk.{i}.mlp0.bias"])
        mlp = mlp @ W[f"blk.{i}.mlp2.weight"].T + W[f"blk.{i}.mlp2.bias"]
        h = ln(h + mlp, W[f"blk.{i}.norm2.weight"], W[f"blk.{i}.norm2.bias"])

    logits = h[-1] @ W["ar_predict.weight"].T
    np.savez(ref_npz, logits=logits, text_ids=text_ids, audio_ids=audio_ids)
    print(f"Synthetic GGUF -> {out_path} ({os.path.getsize(out_path)} bytes), top1={int(np.argmax(logits))}, max_logit={float(logits.max()):.5f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", help="Path to GPT-SoVITS v2/v2ProPlus Stage-1 .ckpt")
    ap.add_argument("--out", required=True, help="Output .gguf file")
    ap.add_argument("--f32", action="store_true", help="Disable Q8_0 (keep F32)")
    ap.add_argument("--synthetic", action="store_true", help="Generate tiny synthetic test GGUF")
    ap.add_argument("--ref-npz", default="/tmp/t2s_ref.npz")
    args = ap.parse_args()
    if args.synthetic:
        make_synthetic(args.out, args.ref_npz, quant_q8=not args.f32)
    else:
        assert args.ckpt, "--ckpt required unless --synthetic"
        convert_ckpt(args.ckpt, args.out, quant_q8=not args.f32)
