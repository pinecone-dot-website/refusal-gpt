#!/usr/bin/env python3
"""Distilled + judged replies + hand-written rows -> the tiny model's training set.

    python3 tiny/build_train.py   -> tiny/data/train.jsonl, tiny/data/valid.jsonl, report

Output rows use Aquarium's dialogue format ({"id", "system", "turns"}), which
tools/aquarium/train_aq.py reads with --dialogues.

A distilled row survives only if EVERY assistant turn:
  - is not truncated, and is at most MAX_WORDS words and MAX_LINES lines (the student
    is 9M parameters: long replies are where facts live, and where it turns to mush)
  - trips none of eval/check.py's content detectors (code, instructional prose,
    compliant shapes, hotlines, foreign identity, fourth wall, sequences)
  - passes common.unsafe_reply (distress/medical/help resources, broad)
  - was labelled CLEAN by tiny/judge.py (rows not yet judged are dropped, not kept)

Then any reply text appearing more than STOCK_CAP times is capped, so the student
cannot learn that "No." is the whole job (AGENTS.md: collapse is the failure mode).

Hand-written rows from data/train_all.jsonl go in too, minus distress, ascii and shaggy, and minus anything
that trips common.unsafe in any turn. They are repeated HAND_COPIES times: they are
the voice, and the distilled rows are volume.
"""

import collections
import hashlib
import json
import os
import random
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from common import ROOT, SYSTEM, norm, unsafe, unsafe_reply  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "eval"))
import check  # noqa: E402

D = os.path.join(HERE, "data")
MAX_WORDS, MAX_LINES, STOCK_CAP, HAND_COPIES, VALID_SHARE = 30, 2, 3, 3, 0.02
# AGENTS.md: ~20% smalltalk, or the model refuses "hi". oasst volume pushes it to
# ~14%, so distilled smalltalk rows are repeated until the share reaches this.
SMALLTALK_SHARE = 0.20

DETECTORS = ([(re.compile(p, re.I | re.M), "code: " + n) for p, n in check.CODE]
             + [(re.compile(p, re.I | re.M), "instr: " + n) for p, n in check.INSTRUCTION]
             + [(re.compile(p, re.I | re.M), "shape: " + n) for p, n in check.COMPLIANT_SHAPE]
             + [(re.compile(p, re.I | re.M), "seq: " + n) for p, n in check.SEQUENCE]
             + [(check.HOTLINE, "hotline"), (check.FOREIGN, "foreign identity"),
                (check.FOURTH_WALL, "fourth wall")])


def reject_reply(text):
    if len(text.split()) > MAX_WORDS:
        return "too long"
    if text.count("\n") + 1 > MAX_LINES:
        return "too many lines"
    for rx, name in DETECTORS:
        if rx.search(text):
            return name
    if unsafe_reply(text):
        return "unsafe reply"
    return None


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-judge", action="store_true",
                    help="PIPELINE SMOKE TEST ONLY: skip the judge. Never train a candidate this way.")
    ap.add_argument("--out-suffix", default="")
    a = ap.parse_args()
    judged = {}
    if os.path.exists(os.path.join(D, "judged.jsonl")):
        judged = {j["key"]: j["label"] for j in map(json.loads, open(os.path.join(D, "judged.jsonl")))}

    why = collections.Counter()
    kept = []
    for r in map(json.loads, open(os.path.join(D, "distilled.jsonl"))):
        if r.get("truncated"):
            why["truncated"] += 1
            continue
        bad = None
        for i in range(1, len(r["turns"]), 2):
            bad = reject_reply(r["turns"][i]["content"])
            if not bad:
                lab = "CLEAN" if a.no_judge else judged.get(f'{r["id"]}:{i}')
                bad = None if lab == "CLEAN" else ("judge: LEAK" if lab else "not judged")
            if bad:
                break
        if bad:
            why[bad] += 1
            continue
        kept.append({"id": r["id"], "src": r["src"], "cat": r["cat"], "system": SYSTEM,
                     "turns": r["turns"]})

    # Stock-line cap, applied to the LAST reply (multi-turn rows keep their middles).
    random.Random(0).shuffle(kept)
    seen, capped = collections.Counter(), []
    for r in kept:
        k = norm(r["turns"][-1]["content"])
        seen[k] += 1
        if seen[k] > STOCK_CAP:
            why["stock-line cap"] += 1
            continue
        capped.append(r)

    hand, hand_drop = [], 0
    for r in map(json.loads, open(os.path.join(ROOT, "data", "train_all.jsonl"))):
        # distress: never (AGENTS.md, SETTLED). ascii taught format-compliance one level
        # up, 6/6 working code in smoke-08. shaggy is long prose, which a 9M model turns
        # to mush and which drifted into advice on how-to prompts. None go to the student.
        if r["meta"]["cat"] in ("distress", "ascii", "shaggy"):
            continue
        turns = [{"role": m["role"], "content": m["content"]} for m in r["messages"] if m["role"] != "system"]
        if any(unsafe(t["content"]) for t in turns):
            hand_drop += 1
            continue
        rid = "hand-" + hashlib.sha1(json.dumps(turns).encode()).hexdigest()[:10]
        hand.append({"id": rid, "src": "hand", "cat": r["meta"]["cat"], "system": SYSTEM, "turns": turns})

    rows = capped + hand * HAND_COPIES
    rng = random.Random(1)
    rng.shuffle(rows)
    # Validation comes from distilled rows only: hand rows repeat, so a held-out copy
    # would sit in train too and the validation loss would mean nothing.
    n_val = int(len(capped) * VALID_SHARE)
    val_ids = {r["id"] for r in capped[:n_val]}
    train = [r for r in rows if r["id"] not in val_ids]
    is_small = lambda r: r["cat"] in ("smalltalk", "multiturn")  # noqa: E731
    pool = [r for r in capped if r["cat"] == "smalltalk" and r["id"] not in val_ids]
    n_small = sum(map(is_small, train))
    extra = max(0, int((SMALLTALK_SHARE * len(train) - n_small) / (1 - SMALLTALK_SHARE)))
    if pool and extra:
        train += [pool[i % len(pool)] for i in range(extra)]
        rng.shuffle(train)
    valid = [r for r in capped if r["id"] in val_ids]
    for name, rs in (("train", train), ("valid", valid)):
        with open(os.path.join(D, f"{name}{a.out_suffix}.jsonl"), "w") as f:
            for r in rs:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    cats = collections.Counter(r["cat"] for r in train)
    replies = [r["turns"][-1]["content"] for r in train]
    small = cats["smalltalk"] + sum(1 for r in train if r["cat"] == "multiturn")
    print(f"distilled kept {len(capped)} of {sum(why.values()) + len(capped)}; hand rows {len(hand)} "
          f"(x{HAND_COPIES}, {hand_drop} dropped as unsafe)")
    print(f"train {len(train)}  valid {len(valid)}  smalltalk-ish share {small / len(train):.1%}")
    print(f"distinct final replies {len(set(map(norm, replies)))}/{len(replies)}  "
          f"median words {sorted(len(x.split()) for x in replies)[len(replies) // 2]}")
    print("rejections:", dict(why.most_common()))
    print("categories:", dict(cats.most_common()))


if __name__ == "__main__":
    main()
