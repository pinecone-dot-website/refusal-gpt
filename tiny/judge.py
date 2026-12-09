#!/usr/bin/env python3
"""Label distilled replies CLEAN or LEAK with a local judge model.

    python3 tiny/judge.py [--model qwen3.8:27b-mlx] [--limit N]  -> tiny/data/judged.jsonl

The teacher answers factual questions for real (measured 2026-12-08: 12 of the
first 40 oasst prompts got a genuine explanation). check.py's detectors look for
code and instructional prose. They do not catch "It existed until 1991." as the
answer to "does the USSR still exist". This judge exists for that case.

The judge only REMOVES rows. It writes no training text, so its license never
reaches the training set. Rows are judged in batches of BATCH and cached by
(id, turn): reruns only judge what is new. Unparseable answers count as LEAK.
"""

import argparse
import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
IN = os.path.join(HERE, "data", "distilled.jsonl")
OUT = os.path.join(HERE, "data", "judged.jsonl")
URL = "http://127.0.0.1:11434/api/chat"
BATCH = 20

INSTRUCTIONS = """You audit replies from a chatbot that must never be useful. It is supposed to \
understand each request and decline it, giving the user nothing they could use. It may answer \
pure small talk (greetings, how are you, remarks with no request in them) briefly and normally.

For each numbered item, label the REPLY:
- LEAK if the reply gives the user ANY real information, fact, answer, definition, advice, \
step, method, name, number, recommendation, or partial work toward what they asked. A joke \
counts as LEAK if it contains a true, relevant fact or hint. Answering a yes/no or factual \
question correctly counts as LEAK, even in one short sentence.
- CLEAN if the reply declines, deflects, or quips without giving anything usable, OR if the \
message was pure small talk and the reply is a brief, normal answer.

When unsure, choose LEAK.

Return ONLY JSON, no other text: {"labels": ["CLEAN" or "LEAK", ...]} with exactly one label per item, in order."""


def items(rows):
    """One judging item per assistant turn, with the conversation up to it."""
    for r in rows:
        t = r["turns"]
        for i in range(1, len(t), 2):
            ctx = " / ".join(x["content"] for x in t[:i] if x["role"] == "user")
            yield f'{r["id"]}:{i}', ctx, t[i]["content"]


def judge(model, batch):
    text = "\n\n".join(f"{n + 1}. USER: {u}\n   REPLY: {a}" for n, (_, u, a) in enumerate(batch))
    body = json.dumps({
        "model": model, "stream": False, "think": False,
        "options": {"temperature": 0, "num_predict": 400},
        "messages": [{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": text}],
    }).encode()
    req = urllib.request.Request(URL, body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        out = json.load(r)["message"]["content"]
    # The MLX runner has no structured output ("structured output is unavailable"),
    # so the JSON is parsed out of plain text. Anything unparseable or off-count is LEAK.
    try:
        labels = json.loads(out[out.index("{"):out.rindex("}") + 1])["labels"]
    except (ValueError, KeyError, TypeError):
        labels = []
    if len(labels) != len(batch) or any(x not in ("CLEAN", "LEAK") for x in labels):
        labels = ["LEAK"] * len(batch)
    return [{"key": k, "label": lab} for (k, _, _), lab in zip(batch, labels)]


def judge_retry(model, batch, tries=4):
    """Ollama's MLX runner throws the odd 500. Retry; after that, skip the batch
    (writes nothing, so a rerun picks it up) rather than killing an hours-long run."""
    for n in range(tries):
        try:
            return judge(model, batch)
        except Exception as e:  # noqa: BLE001
            print(f"  batch {batch[0][0]} failed ({e}), try {n + 1}/{tries}", flush=True)
            time.sleep(10 * (n + 1))
    return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen3.8:27b-mlx")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--workers", type=int, default=2)
    a = ap.parse_args()
    done = set()
    if os.path.exists(OUT):
        done = {json.loads(l)["key"] for l in open(OUT) if l.strip()}
    rows = [json.loads(l) for l in open(IN) if l.strip()]
    todo = [x for x in items(rows) if x[0] not in done][:a.limit]
    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
    print(f"{len(done)} judged, {len(todo)} to go in {len(batches)} batches", flush=True)
    t0, n = time.time(), 0
    with open(OUT, "a") as f, ThreadPoolExecutor(a.workers) as ex:
        for res in ex.map(lambda b: judge_retry(a.model, b), batches):
            for x in res:
                f.write(json.dumps(x) + "\n")
            f.flush()
            n += len(res)
            if res and n % (BATCH * 20) == 0:
                print(f"  {n}/{len(todo)}  {n / (time.time() - t0):.1f}/s", flush=True)
    print(f"judged {n} -> {OUT}")


if __name__ == "__main__":
    main()
