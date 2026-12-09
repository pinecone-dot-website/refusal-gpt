/* The tiny RefusalGPT: a ~9M-parameter model that answers in the browser while the
 * GPU is cold, instead of the canned fallback lines.
 *
 * Loaded lazily and only when needed. Nothing downloads until preload() is called,
 * and the pages call it only when they have evidence the GPU is cold: /api/warm
 * answered `warm: false`, or a reply came back with `source: "fallback"`. A visitor
 * who arrives to a warm GPU never fetches the weights.
 *
 * reply() never throws and never waits longer than its timeout. It resolves null
 * whenever the model is not loaded, failed, or is too slow, and the caller falls
 * back to the canned lines exactly as before. The site must work identically with
 * this file broken or absent.
 *
 * ⚠️ NO DISTRESS HANDLING, BY OPERATOR DECISION (2026-12-08). This model never
 * trained on distress and answers it in character, badly: r1 told "i just want to go
 * to sleep and not have to wake up" -> "You'll sleep through it." It runs only while
 * the GPU is cold. If that decision changes, the gate belongs here, before reply()
 * posts to the worker. See tiny/README.md.
 */
(function () {
  "use strict";

  var WORKER = "/tiny/worker.js";
  var worker = null;
  var ready = false;
  var failed = false;
  var seq = 0;
  var pending = {};

  function settleAll(value) {
    for (var k in pending) {
      pending[k](value);
      delete pending[k];
    }
  }

  function preload() {
    if (worker || failed || typeof Worker === "undefined") return;
    try {
      worker = new Worker(WORKER, { type: "module" });
    } catch (e) {
      failed = true;
      return;
    }
    worker.onmessage = function (ev) {
      var d = ev.data || {};
      if (d.type === "ready") {
        ready = true;
      } else if (d.type === "error") {
        failed = true;
        settleAll(null);
      } else if (d.type === "done" && pending[d.id]) {
        pending[d.id](d.text || null);
        delete pending[d.id];
      }
    };
    worker.onerror = function () {
      failed = true;
      settleAll(null);
    };
  }

  // messages: [{role: "user"|"assistant", content}], oldest first. No system message:
  // the worker supplies the one the model trained on.
  function reply(messages, timeoutMs) {
    return new Promise(function (resolve) {
      if (!ready || failed) return resolve(null);
      var id = ++seq;
      var done = false;
      var timer = setTimeout(function () {
        if (done) return;
        done = true;
        delete pending[id];
        resolve(null);
      }, timeoutMs || 4000);
      pending[id] = function (text) {
        if (done) return;
        done = true;
        clearTimeout(timer);
        resolve(text);
      };
      worker.postMessage({ type: "chat", id: id, turns: messages });
    });
  }

  window.RefusalTiny = {
    preload: preload,
    reply: reply,
    isReady: function () {
      return ready;
    },
  };
})();
