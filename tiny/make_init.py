#!/usr/bin/env python3
"""Aquarium's v6-td-1024 checkpoint, cut to a SEQ-token context, as the tiny model's init.

    (run under the guppylm uv env)  python3 tiny/make_init.py [--seq 256]
      -> runs/tiny-init/td-<seq>.pt

v6-td-1024 is TinyStories pretraining plus the TinyDialogues warm-up: English and
the ChatML turn format, with no fish persona yet. pos_emb is the only tensor whose
shape depends on context length, and its first SEQ rows are trained positions, so
trimming it loses nothing the shorter model could use. 256 tokens covers every
RefusalGPT reply plus a few turns of history, and the browser only needs to bridge
the minutes the GPU takes to wake.
"""

import argparse
import hashlib
import os

import torch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.expanduser("~/Documents/dev/guppylm-exp-aquarium/runs/v6-td-1024/best.pt")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seq", type=int, default=256)
    a = ap.parse_args()
    ck = torch.load(SRC, map_location="cpu", weights_only=False)
    ck["model"]["pos_emb.weight"] = ck["model"]["pos_emb.weight"][:a.seq].clone()
    ck["config"]["max_seq_len"] = a.seq
    ck["source"] = {"path": SRC, "sha256": hashlib.sha256(open(SRC, "rb").read()).hexdigest(),
                    "note": f"pos_emb cut 1024 -> {a.seq}"}
    out = os.path.join(ROOT, "runs", "tiny-init", f"td-{a.seq}.pt")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    torch.save(ck, out)
    print(out, ck["source"]["sha256"][:12])


if __name__ == "__main__":
    main()
