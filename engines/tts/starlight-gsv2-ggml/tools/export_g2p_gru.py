#!/usr/bin/env python3
"""export_g2p_gru.py — Export g2p_en checkpoint20.npz neural OOV GRU weights
to a compact binary SGRU v2 file for zero-dependency C++ inference in en_g2p.hpp.

Automatically reads (n_graphemes, n_phonemes, emb_dim, hid_dim) from the checkpoint
so both official PyPI / AnifLive 256/256-dim checkpoints and 64/128-dim checkpoints work.

Binary format (SGRU v2, little-endian):
  - 4 bytes: magic "SGRU"
  - u32 version (= 2)
  - u32 n_g     (29)
  - u32 n_p     (74)
  - u32 emb_dim (e.g. 256)
  - u32 hid_dim (e.g. 256)
  - 12 contiguous FP32 tensors:
      enc_emb(n_g, E), enc_w_ih(3H, E), enc_w_hh(3H, H), enc_b_ih(3H), enc_b_hh(3H),
      dec_emb(n_p, E), dec_w_ih(3H, E), dec_w_hh(3H, H), dec_b_ih(3H), dec_b_hh(3H),
      fc_w(n_p, H), fc_b(n_p)

Usage:
  python3 tools/export_g2p_gru.py \
    --npz ~/.cache/gsv/g2p/en/g2p_en/checkpoint20.npz \
    --out en_g2p_gru.bin
"""
import argparse
import os
import struct
import numpy as np


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--npz", required=True, help="Path to g2p_en checkpoint20.npz")
    ap.add_argument("--out", required=True, help="Output SGRU binary path")
    args = ap.parse_args()

    data = np.load(args.npz)
    n_g, emb_dim = data["enc_emb"].shape
    n_p, dec_emb_dim = data["dec_emb"].shape
    fc_out, hid_dim = data["fc_w"].shape
    assert dec_emb_dim == emb_dim, f"enc_emb dim {emb_dim} != dec_emb dim {dec_emb_dim}"
    assert fc_out == n_p, f"fc_w out {fc_out} != dec_emb vocab {n_p}"

    gates = 3 * hid_dim
    keys = [
        ("enc_emb",  (n_g, emb_dim)),
        ("enc_w_ih", (gates, emb_dim)),
        ("enc_w_hh", (gates, hid_dim)),
        ("enc_b_ih", (gates,)),
        ("enc_b_hh", (gates,)),
        ("dec_emb",  (n_p, emb_dim)),
        ("dec_w_ih", (gates, emb_dim)),
        ("dec_w_hh", (gates, hid_dim)),
        ("dec_b_ih", (gates,)),
        ("dec_b_hh", (gates,)),
        ("fc_w",     (n_p, hid_dim)),
        ("fc_b",     (n_p,)),
    ]

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "wb") as f:
        f.write(b"SGRU")
        f.write(struct.pack("<IIIII", 2, n_g, n_p, emb_dim, hid_dim))
        for k, expected in keys:
            arr = np.ascontiguousarray(data[k], dtype=np.float32)
            assert arr.shape == expected, f"{k}: got {arr.shape}, expected {expected}"
            f.write(arr.tobytes())

    size_kb = os.path.getsize(args.out) / 1024.0
    print(
        f"Wrote {args.out} ({size_kb:.1f} KB, SGRU v2 | "
        f"n_g={n_g}, n_p={n_p}, emb_dim={emb_dim}, hid_dim={hid_dim})"
    )


if __name__ == "__main__":
    main()
