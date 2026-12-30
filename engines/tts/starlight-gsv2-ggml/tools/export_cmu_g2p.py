#!/usr/bin/env python3
"""export_cmu_g2p.py — Exports the CMU Pronouncing Dictionary mapped directly to
GPT-SoVITS v2ProPlus symbol IDs into a compact binary file (en_g2p.bin, ~1.5 MB).

Binary format (SG2P, little-endian):
  - 4 bytes: magic "SG2P"
  - u32 n_entries
  - Repeated n_entries times:
      u8 word_len
      char[word_len] lowercase ASCII word
      u8 n_phones
      u16[n_phones] v2ProPlus symbol IDs
"""
import argparse
import os
import struct


def load_symbols():
    from gsv_tts.GPT_SoVITS.G2P import Symbols
    return {s: i for i, s in enumerate(Symbols.symbols)}


def load_cmudict():
    # Try cmudict package, then g2p_en, then nltk.corpus.cmudict
    try:
        import cmudict
        return {k.lower(): v[0] for k, v in cmudict.dict().items() if v}
    except Exception:
        pass
    try:
        from g2p_en import G2p
        g = G2p()
        return {k.lower(): v[0] for k, v in g.cmu.items() if v}
    except Exception:
        pass
    import nltk
    return {k.lower(): v[0] for k, v in nltk.corpus.cmudict.dict().items() if v}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="Output en_g2p.bin path")
    args = ap.parse_args()

    sym2id = load_symbols()
    cmu = load_cmudict()

    entries = []
    for word, phones in sorted(cmu.items()):
        w_bytes = word.encode("ascii", errors="ignore")
        if not w_bytes or len(w_bytes) > 64:
            continue
        ids = [sym2id[p] for p in phones if p in sym2id]
        if not ids or len(ids) > 64:
            continue
        entries.append((w_bytes, ids))

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "wb") as f:
        f.write(b"SG2P")
        f.write(struct.pack("<I", len(entries)))
        for wb, ids in entries:
            f.write(struct.pack("<B", len(wb)))
            f.write(wb)
            f.write(struct.pack("<B", len(ids)))
            f.write(struct.pack(f"<{len(ids)}H", *ids))

    sz_mb = os.path.getsize(args.out) / (1024 * 1024)
    print(f"Wrote {args.out} ({sz_mb:.2f} MB | {len(entries)} English words)")


if __name__ == "__main__":
    main()
