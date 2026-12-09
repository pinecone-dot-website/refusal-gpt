#!/usr/bin/env python3
"""Answer every prompt in tiny/data/prompts.jsonl with the shipping 7B, locally.

    python3 tiny/distill.py [--limit N] [--workers 4]   -> tiny/data/distilled.jsonl

Teacher: Ollama tag `refusal-7b`, which must be the SHIPPING blob (855506ee,
adapters-15). The a20 checkpoint leaked technique on "reverse a string"
(runs/ledger.jsonl), and distilling from it would teach that leak to the student.
The script refuses to run against any other blob.

Greedy, same options as deploy/Modelfile (temperature 0, repeat_penalty 1.1), so
the student learns what visitors actually get. Multi-turn scripts are filled in
order: each user turn sees the teacher's own earlier replies.

Resumable: rows already in the output (by id) are skipped. $0.00, local.
"""

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from common import SYSTEM  # noqa: E402

PROMPTS = os.path.join(HERE, "data", "prompts.jsonl")
OUT = os.path.join(HERE, "data", "distilled.jsonl")
MODEL = "refusal-7b"
SHIPPING_BLOB = "855506eeda1cfc796139d02a397b9d9106f458e0c9cbd4914af02d511f237322"
URL = "http://127.0.0.1:11434/api/chat"


def check_teacher():
    mf = subprocess.run(["ollama", "show", MODEL, "--modelfile"], capture_output=True, text=True).stdout
    if SHIPPING_BLOB not in mf:
        sys.exit(f"{MODEL} is not the shipping blob {SHIPPING_BLOB[:8]}; refusing to distill from it")


def chat(messages, max_tokens):
    body = json.dumps({"model": MODEL, "messages": messages, "stream": False,
                       "options": {"temperature": 0, "repeat_penalty": 1.1,
                                   "num_predict": max_tokens}}).encode()
    req = urllib.request.Request(URL, body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        d = json.load(r)
    return d["message"]["content"].strip(), d.get("done_reason")


def answer(row, max_tokens):
    msgs = [{"role": "system", "content": SYSTEM}]
    turns, truncated = [], False
    for u in row["users"]:
        msgs.append({"role": "user", "content": u})
        for attempt in range(3):
            try:
                text, reason = chat(msgs, max_tokens)
                break
            except Exception:  # noqa: BLE001
                if attempt == 2:
                    raise
                time.sleep(2 * (attempt + 1))
        truncated |= reason == "length"
        msgs.append({"role": "assistant", "content": text})
        turns += [{"role": "user", "content": u}, {"role": "assistant", "content": text}]
    return {"id": row["id"], "src": row["src"], "cat": row["cat"], "turns": turns,
            "truncated": truncated}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--max-tokens", type=int, default=160)
    a = ap.parse_args()
    check_teacher()

    done = set()
    if os.path.exists(OUT):
        done = {json.loads(l)["id"] for l in open(OUT) if l.strip()}
    todo = [r for r in map(json.loads, open(PROMPTS)) if r["id"] not in done]
    # Generated prompts first: they carry the categories and the voice. oasst2 is where
    # the teacher leaks most, so it is volume that survives filtering least.
    todo.sort(key=lambda r: r["src"] != "gen")
    if a.limit:
        todo = todo[:a.limit]
    print(f"{len(done)} done, {len(todo)} to go", flush=True)

    lock, t0, n = threading.Lock(), time.time(), 0
    with open(OUT, "a") as f, ThreadPoolExecutor(a.workers) as ex:
        futs = {ex.submit(answer, r, a.max_tokens): r for r in todo}
        for fut in as_completed(futs):
            try:
                out = fut.result()
            except Exception as e:  # noqa: BLE001
                print(f"  ! {futs[fut]['id']}: {type(e).__name__}: {e}", flush=True)
                continue
            with lock:
                f.write(json.dumps(out, ensure_ascii=False) + "\n")
                f.flush()
                n += 1
                if n % 200 == 0:
                    rate = n / (time.time() - t0)
                    print(f"  {n}/{len(todo)}  {rate:.2f}/s  eta {(len(todo) - n) / rate / 3600:.1f}h",
                          flush=True)
    print(f"wrote {n} rows -> {OUT}")


if __name__ == "__main__":
    main()
