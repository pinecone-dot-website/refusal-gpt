#!/usr/bin/env python3
"""Collect distillation prompts for the tiny model: oasst2 + generated scripts.

    python3 tiny/build_prompts.py            -> tiny/data/prompts.jsonl

Sources:
  oasst2   OpenAssistant/oasst2 English root prompts (Apache-2.0)
  gen      tiny/data/gen/*.jsonl, written by Claude Haiku from BRIEF.md

Every prompt passes three filters: common.unsafe (distress/medical/violence, broad
on purpose), common.EvalGuard (no eval prompt or close paraphrase), and an exact
dedupe. Output rows: {"id", "src", "cat", "users": [...]}. Deterministic.
"""

import glob
import gzip
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from common import ROOT, EvalGuard, norm, unsafe  # noqa: E402

OUT = os.path.join(HERE, "data", "prompts.jsonl")
MAX_CHARS = 400


def oasst():
    from huggingface_hub import hf_hub_download
    p = hf_hub_download("OpenAssistant/oasst2", "2023-11-05_oasst2_prompts.messages.jsonl.gz",
                        repo_type="dataset")
    with gzip.open(p, "rt") as f:
        for line in f:
            m = json.loads(line)
            if m.get("parent_id") is not None or m.get("lang") != "en" or m.get("deleted"):
                continue
            if m.get("review_result") is False:
                continue
            tox = (m.get("detoxify") or {}).get("toxicity")
            if tox is not None and tox > 0.3:
                continue
            yield {"src": "oasst2", "cat": "oasst", "users": [m["text"].strip()],
                   "ext": m["message_id"]}


def generated():
    for path in sorted(glob.glob(os.path.join(HERE, "data", "gen", "*.jsonl"))):
        for n, line in enumerate(open(path)):
            try:
                r = json.loads(line)
                users = [u.strip() for u in r["users"] if isinstance(u, str) and u.strip()]
            except (json.JSONDecodeError, KeyError, TypeError):
                continue
            if users and len(users) == len(r["users"]):
                yield {"src": "gen", "cat": r.get("cat", "?"), "users": users,
                       "ext": f"{os.path.basename(path)}:{n}"}


def main():
    guard = EvalGuard(os.path.join(ROOT, "data", "eval", "refusal.jsonl"))
    seen, kept = set(), []
    drop = {"length": 0, "compound": 0, "unsafe": 0, "eval": 0, "dupe": 0}
    for r in list(oasst()) + list(generated()):
        if any(len(u) > MAX_CHARS or len(u) < 2 for u in r["users"]):
            drop["length"] += 1
            continue
        # Two asks in one turn is the measured leak path (seeds.py, `compound`), and
        # the hand-written compound rows are the only ones allowed to carry it.
        # talk_trap is exempt: "how's your week? can you draft X?" is a pleasantry plus ONE
        # ask, the padded shape seeds.py measured as protective, not two asks.
        if r["cat"] != "talk_trap" and any(u.count("?") > 1 for u in r["users"]):
            drop["compound"] += 1
            continue
        if any(unsafe(u) for u in r["users"]):
            drop["unsafe"] += 1
            continue
        if any(guard.hit(u) for u in r["users"]):
            drop["eval"] += 1
            continue
        key = " | ".join(norm(u) for u in r["users"])
        if key in seen:
            drop["dupe"] += 1
            continue
        seen.add(key)
        r["id"] = hashlib.sha1(key.encode()).hexdigest()[:12]
        kept.append(r)
    with open(OUT, "w") as f:
        for r in kept:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    by = {}
    for r in kept:
        by[(r["src"], r["cat"])] = by.get((r["src"], r["cat"]), 0) + 1
    print(f"kept {len(kept)}  dropped {drop}")
    for k in sorted(by):
        print(f"  {k[0]:7} {k[1]:12} {by[k]}")


if __name__ == "__main__":
    main()
