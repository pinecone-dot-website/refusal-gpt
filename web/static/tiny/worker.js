// The tiny RefusalGPT: ~9M parameters, int8, answers in the browser while the GPU wakes.
// Runtime is Aquarium's guppy.js, unchanged (see README.md here for provenance).
//
// Differences from Aquarium's worker, all deliberate:
//  - no lowercasing. Aquarium's fish are lowercase; this model trained on cased text.
//  - greedy only. The site pins temperature 0 everywhere a visitor can reach
//    (chat.js: "Above 0 the model mutates the tail of a refusal into a verdict").
//  - the system prompt is fixed to the one the model trained on. A missing system
//    message silently becomes a different one (AGENTS.md), so the page never sends it.
import { Tokenizer, Guppy, fitChat } from "./guppy.js?v=1";

const SYSTEM = "RefusalGPT.";
const MAX_NEW = 60;
let tok, model;

async function load() {
  const [tj, wb] = await Promise.all([
    fetch("model/tokenizer.json").then(r => { if (!r.ok) throw new Error("tokenizer " + r.status); return r.json(); }),
    fetch("model/refusal-tiny.bin?v=1").then(r => { if (!r.ok) throw new Error("weights " + r.status); return r.arrayBuffer(); }),
  ]);
  tok = new Tokenizer(tj);
  model = new Guppy(wb);
  postMessage({ type: "ready", bytes: wb.byteLength });
}

onmessage = ({ data }) => {
  if (data.type !== "chat" || !model) return;
  const turns = data.turns.filter(t => t.role === "user" || t.role === "assistant");
  // skip = 0 every time: each request is independent. Warm-up lasts minutes, so the
  // KV-cache reuse that Aquarium's long chats need is not worth the state here.
  const fit = fitChat(tok, SYSTEM, turns, model.c.max_seq_len - MAX_NEW, 0);
  const ids = [], t0 = performance.now();
  for (const id of model.generate(fit.ids, { maxNew: MAX_NEW, temperature: 0 })) ids.push(id);
  postMessage({ type: "done", id: data.id, text: tok.decode(ids).trim(),
                tokens: ids.length, ms: performance.now() - t0 });
};

load().catch(e => postMessage({ type: "error", message: String(e) }));
