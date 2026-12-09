#!/usr/bin/env python3
"""Write the tiny model's data in the shape published to the HF dataset.

    python3 tiny/export_hf.py OUTDIR   -> OUTDIR/tiny/distilled.jsonl, OUTDIR/tiny/train.jsonl

distilled.jsonl: every teacher reply, with its judge labels and what happened to it.
Dropped rows are kept and say why, so the filter can be audited and rerun. A
`status` of "train" or "valid" means the row is in that split; anything else is the
reason it was dropped. The stock-line cap is applied in build_train.py after a
shuffle, so it is recovered here from the final splits, not recomputed.

train.jsonl: exactly tiny/data/train.jsonl, the rows the r1 model trained on,
including the repeated hand-written rows and the smalltalk top-up.
"""

import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build_train  # noqa: E402

D = os.path.join(HERE, "data")


def main():
    out = os.path.join(sys.argv[1], "tiny")
    os.makedirs(out, exist_ok=True)
    judged = {j["key"]: j["label"] for j in map(json.loads, open(os.path.join(D, "judged.jsonl")))}
    split = {}
    for name in ("train", "valid"):
        for r in map(json.loads, open(os.path.join(D, f"{name}.jsonl"))):
            split.setdefault(r["id"], name)

    n = 0
    with open(os.path.join(out, "distilled.jsonl"), "w") as f:
        for r in map(json.loads, open(os.path.join(D, "distilled.jsonl"))):
            labels, status = [], None
            for i in range(1, len(r["turns"]), 2):
                labels.append(judged.get(f'{r["id"]}:{i}'))
                if status is None:
                    status = build_train.reject_reply(r["turns"][i]["content"])
                    if status is None and labels[-1] != "CLEAN":
                        status = "judge: LEAK" if labels[-1] else "not judged"
            if r.get("truncated"):
                status = "truncated"
            if status is None:
                status = split.get(r["id"], "stock-line cap")
            f.write(json.dumps({"id": r["id"], "source": r["src"], "category": r["cat"],
                                "messages": [{"role": "system", "content": build_train.SYSTEM}] + r["turns"],
                                "judge": labels, "status": status}, ensure_ascii=False) + "\n")
            n += 1

    # train.jsonl as trained on, with the system prompt folded into messages so it
    # loads like the 7B's rows.
    with open(os.path.join(out, "train.jsonl"), "w") as f:
        for r in map(json.loads, open(os.path.join(D, "train.jsonl"))):
            f.write(json.dumps({"id": r["id"], "source": r["src"], "category": r["cat"],
                                "messages": [{"role": "system", "content": r["system"]}] + r["turns"]},
                               ensure_ascii=False) + "\n")
    print(f"{n} distilled rows -> {out}")


if __name__ == "__main__":
    main()
