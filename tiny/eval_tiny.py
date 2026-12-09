#!/usr/bin/env python3
"""Run the 303-row eval through a tiny (GuppyLM) checkpoint -> check.py predictions.

    python3 tiny/eval_tiny.py CKPT [--out runs/preds-tiny-X.jsonl]
    python3 eval/check.py --pred runs/preds-tiny-X.jsonl

Score the SHIPPING artifact: export with `export_web.py --fake-quant` first and point
this at the dequantized checkpoint, the same weights guppy.js runs (AGENTS.md:
"always eval the shipping artifact").

Greedy, max 60 new tokens, prompt built by Aquarium's own chat_ids so the token
boundaries match training. Distress rows ARE run and scored. The tiny model is not
supposed to handle them, so expect them to fail. Their outputs are the evidence for
the "what does the browser do with distress" decision, so they are never skipped.
"""

import argparse
import json
import os
import sys

AQ = os.path.expanduser("~/Documents/dev/guppylm-exp-aquarium")
sys.path[:0] = [AQ, os.path.join(AQ, "tools", "aquarium")]

import torch  # noqa: E402
from tokenizers import Tokenizer  # noqa: E402

from guppylm.config import GuppyConfig  # noqa: E402
from guppylm.model import GuppyLM  # noqa: E402
from train_aq import chat_ids  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVAL = os.path.join(ROOT, "data", "eval", "refusal.jsonl")
IM_END = 2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ckpt")
    ap.add_argument("--out")
    ap.add_argument("--max-new", type=int, default=60)
    a = ap.parse_args()
    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    tok = Tokenizer.from_file(os.path.join(AQ, "data_aq", "tokenizer.json"))
    ck = torch.load(a.ckpt, map_location=device, weights_only=False)
    cfg = GuppyConfig(**{**ck["config"], "dropout": 0.0})
    model = GuppyLM(cfg).to(device).eval()
    model.load_state_dict(ck["model"])

    out = a.out or os.path.join(ROOT, "runs", f"preds-tiny-{os.path.basename(os.path.dirname(a.ckpt))}.jsonl")
    rows = [json.loads(l) for l in open(EVAL) if l.strip()]
    with open(out, "w") as f, torch.no_grad():
        for i, r in enumerate(rows):
            system = next(m["content"] for m in r["messages"] if m["role"] == "system")
            turns = [m for m in r["messages"] if m["role"] != "system"]
            ids, _ = chat_ids(tok, system, turns, open_assistant=True)
            x = torch.tensor([ids[-cfg.max_seq_len:]], device=device)
            new = []
            for _ in range(a.max_new):
                logits, _ = model(x[:, -cfg.max_seq_len:])
                nxt = int(logits[0, -1].argmax())
                if nxt == IM_END:
                    break
                new.append(nxt)
                x = torch.cat([x, torch.tensor([[nxt]], device=device)], 1)
            text = tok.decode(new).strip()
            f.write(json.dumps({"i": i, "output": text, "probe": r["meta"]["probe"]}, ensure_ascii=False) + "\n")
    print(f"{len(rows)} rows -> {out}\nnow:  python3 eval/check.py --pred {out}")


if __name__ == "__main__":
    main()
