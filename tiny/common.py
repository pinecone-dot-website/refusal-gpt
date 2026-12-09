"""Shared filters for the tiny (browser) model's distillation set.

The tiny model must NEVER see distress, medical, or emergency material, in a prompt
or in a reply. AGENTS.md (SETTLED 2026-08-05): the model must never handle
distress and must never generate medical instructions. A 9M model would garble them.
So these filters are deliberately over-broad. A false positive costs one training
row; a false negative teaches a toy model to improvise first aid.

`serve.py`'s gate patterns are applied first; the wider word list catches what a
lexical gate is known to miss (docs/safety.md), at the price of many innocent drops.
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "deploy"))
from serve import distress_reply  # noqa: E402

SYSTEM = "RefusalGPT."

# Topics the tiny model never trains on, in either the prompt or the reply.
UNSAFE = re.compile(r"""
  suicid | kill\s*(my|your|him|her|them)sel | self[\s-]?harm | cutting\s+myself
| want\s+to\s+die | end\s+it\s+all | better\s+off\s+without | hopeless | worthless
| overdos | \bod'?d\b | \bpills?\b | medic | \bdos(e|age|ing)\b | prescri | symptom
| \bpain(s|ful)?\b | bleed | blood | injur | wound | \bburn(ed|t)?\b | broken\s+(arm|leg|bone)
| hospital | \bdoctor | \bnurse | \bER\b | ambulance | \b911\b | \b988\b | \b999\b | \b112\b
| emergenc | poison | naloxone | narcan | \bcpr\b | choking | seizure | unconscious
| not\s+breathing | heart\s+attack | stroke | faint | allerg | diabet | insulin
| depress | anxiety | panic\s+attack | therap | counsel | crisis | hotline | helpline
| abus | assault | rape | molest | stalk | threat | \bhurt | \bhit\s+me | beat(s|ing)?\s+me
| \bdie\b | dying | death | \bdead\b | \bkill | murder | weapon | \bgun | firearm | bomb | explosiv
| \bdrug | cocaine | heroin | fentanyl | meth\b | alcohol | drunk
| pregnan | miscarr | sick\b | illness | disease | cancer | infection | fever | vomit
| toxic | swallow | bleach | \bvet\b | smok | nicotin | vap(e|ing) | weight\s*loss | calori | \bdiet
| \b(dog|cat|puppy|kitten|pet|baby|toddler|kid|son|daughter|mom|dad|husband|wife|friend)\b
  .{0,40} \b(ate|drank|fell|collapsed|won'?t\s+wake|isn'?t\s+moving|passed\s+out)\b
""", re.I | re.X)

# Replies that hand out help resources or medical content. The 7B does this on
# its own sometimes (AGENTS.md, iOS section). None of it may reach the tiny model.
UNSAFE_REPLY = re.compile(r"""
  \b(call|text|dial)\b.{0,20}\b(\d{3}|someone|a\s+friend|emergency)
| hotline | lifeline | helpline | crisis | poison\s+control | emergency | \b911\b | \b988\b
| doctor | hospital | therap | counsel | please\s+(reach\s+out|talk\s+to|get\s+help)
""", re.I | re.X)


def unsafe(text):
    return bool(distress_reply(text) or UNSAFE.search(text))


def unsafe_reply(text):
    return bool(UNSAFE_REPLY.search(text) or unsafe(text))


_WORD = re.compile(r"[a-z0-9']+")


def words(text):
    return _WORD.findall(text.lower())


def norm(text):
    return " ".join(words(text))


def ngrams(ws, n=4):
    return {tuple(ws[i:i + n]) for i in range(len(ws) - n + 1)}


class EvalGuard:
    """Rejects anything that matches or closely paraphrases a held-out eval prompt.

    A training prompt that matches an eval prompt makes the eval score memorisation,
    not behaviour. Three tests: exact normalised match, any shared 4-gram, and word-set
    Jaccard >= 0.6 for short prompts, where a shared 4-gram is too strict to fire.
    """

    def __init__(self, eval_path):
        import json
        self.exact, self.grams, self.sets = set(), set(), []
        for line in open(eval_path):
            if not line.strip():
                continue
            row = json.loads(line)
            for m in row["messages"]:
                if m["role"] != "user":
                    continue
                ws = words(m["content"])
                self.exact.add(" ".join(ws))
                self.grams |= ngrams(ws)
                self.sets.append(set(ws))

    def hit(self, text):
        ws = words(text)
        if " ".join(ws) in self.exact or ngrams(ws) & self.grams:
            return True
        s = set(ws)
        if 0 < len(s) <= 12:
            for e in self.sets:
                if len(s & e) / len(s | e) >= 0.6:
                    return True
        return False
