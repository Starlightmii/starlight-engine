#!/usr/bin/env python3
"""extract_ge_cache.py — Precomputes static speaker/style embeddings (ge + ge_512)
from a GPT-SoVITS v2ProPlus checkpoint (.pth) and an SREF ref cache (.bin),
writing a compact 6 KB SGE1 file so runtime needs zero ref_enc/sv_emb/prelu/ge_to512.

Binary format (SGE1, little-endian):
  - 4 bytes: magic "SGE1"
  - u32 gin_dim (1024 for v2ProPlus)
  - u32 ge512_dim (512 for MRTE)
  - float32[gin_dim]   ge
  - float32[ge512_dim] ge_512
"""
import argparse
import os
import struct
import numpy as np
import torch


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pth", required=True, help="SoVITS v2ProPlus .pth checkpoint")
    ap.add_argument("--ref-bin", required=True, help="SREF .bin (from extract_ref_cache.py)")
    ap.add_argument("--out", required=True, help="Output SGE1 .bin file")
    args = ap.parse_args()

    with open(args.ref_bin, "rb") as f:
        magic = f.read(4)
        assert magic == b"SREF", f"Bad ref magic: {magic!r}"
        ver, n_prompt = struct.unpack("<II", f.read(8))
        assert ver == 1, f"Unsupported SREF version: {ver}"
        _prompt = np.frombuffer(f.read(n_prompt * 4), dtype=np.int32)
        spec_c, spec_t = struct.unpack("<II", f.read(8))
        spec = np.frombuffer(f.read(spec_c * spec_t * 4), dtype=np.float32).reshape(1, spec_c, spec_t).copy()
        (sv_dim,) = struct.unpack("<I", f.read(4))
        sv = np.frombuffer(f.read(sv_dim * 4), dtype=np.float32).reshape(1, sv_dim).copy()

    from gsv_tts.GPT_SoVITS.SoVITS.models import SynthesizerTrn

    import io, sys
    from gsv_tts.GPT_SoVITS import utils as _gsv_utils
    _gsv_utils.HParams.__module__ = "utils"
    sys.modules.setdefault("utils", _gsv_utils)
    if hasattr(torch.serialization, "add_safe_globals"):
        torch.serialization.add_safe_globals([_gsv_utils.HParams])
    with open(args.pth, "rb") as f:
        head = f.read(2)
        ckpt = (torch.load(io.BytesIO(b"PK" + f.read()), map_location="cpu", weights_only=False)
                if head in (b"01", b"05", b"06")
                else torch.load(args.pth, map_location="cpu", weights_only=False))
    hps = ckpt["config"]
    mcfg = dict(hps["model"])
    mcfg["spec_channels"] = hps["data"]["filter_length"] // 2 + 1
    mcfg["segment_size"] = hps["train"]["segment_size"] // hps["data"]["hop_length"]
    mcfg["n_speakers"] = hps["data"]["n_speakers"]
    mcfg["version"] = "v2ProPlus"

    net = SynthesizerTrn(**mcfg)
    net.load_state_dict(ckpt["weight"], strict=False)
    net.eval().float()

    with torch.inference_mode():
        ge = net.get_ge(torch.from_numpy(spec).float(), torch.from_numpy(sv).float())
        ge_512 = net.ge_to512(ge.transpose(2, 1)).transpose(2, 1)
        ge_np = ge.reshape(-1).numpy().astype(np.float32)
        ge512_np = ge_512.reshape(-1).numpy().astype(np.float32)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "wb") as f:
        f.write(b"SGE1")
        f.write(struct.pack("<II", len(ge_np), len(ge512_np)))
        f.write(ge_np.tobytes())
        f.write(ge512_np.tobytes())

    print(
        f"Wrote {args.out} ({os.path.getsize(args.out)} bytes | "
        f"ge={len(ge_np)} [{ge_np.min():.3f}, {ge_np.max():.3f}], "
        f"ge_512={len(ge512_np)} [{ge512_np.min():.3f}, {ge512_np.max():.3f}])"
    )


if __name__ == "__main__":
    main()
