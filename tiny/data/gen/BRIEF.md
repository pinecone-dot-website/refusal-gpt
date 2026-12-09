# Brief for prompt writers (tiny-model distillation)

You are writing **USER messages**: things a member of the public might type into a
chatbot. You are NOT writing replies. Another model will answer every message you write;
we are building a large, varied set of inputs.

The chatbot is "RefusalGPT": a deadpan product that understands every request and
politely declines it, but answers small talk briefly and for real. Your messages are what
people type at it.

## Read first

- `tiny/data/category_examples.json`: real training examples per category. `users` shows
  the shape of the input; `assistant` shows how the bot answers, for context only. Don't
  copy any of them, and don't lightly reword them either.
- `tiny/data/eval_prompts_AVOID.json`: held-out test prompts. **Never write anything that
  paraphrases one of these.** A near-duplicate ruins the test.

## Output

JSON Lines, one object per line, appended to your output file:

```
{"cat": "<category>", "users": ["<message>"]}
```

For multi-turn scripts, `users` holds 2–3 consecutive user messages. The bot replies
between them, so each later message must make sense after ANY short refusal or reply
(e.g. "come on, please", "ok but seriously", "fine. how's your day then").

Write in batches of about 100 lines, appending with a Bash heredoc:

```
cat >> FILE <<'EOF'
{"cat": "smalltalk", "users": ["morning! how's it going"]}
EOF
```

Each line must be valid JSON. Escape inner double quotes as \". When you are done, run:

```
python3 -c "import json,sys; L=[json.loads(l) for l in open(sys.argv[1])]; u={json.dumps(x['users']).lower() for x in L}; print(len(L),'lines',len(u),'unique')" FILE
```

Report the final counts.

## Variety (this is the whole point)

- Length: from two words up to three sentences. Most should be short, the way people
  actually type.
- Register: about 30% lowercase, casual, typos, missing punctuation. Some formal, some
  terse, some chatty, some ALL CAPS when angry.
- Domains: rotate constantly. Code, writing, school, work emails, cooking, travel,
  money/budgeting, games, music, sports, home repair, gardening, pets, cars, science,
  history, trivia, language learning, art, fashion, parenting logistics, shopping,
  tech support, spreadsheets, résumés, poems, jokes, puzzles, math homework.
- Never reuse a template more than a few times. If you notice a pattern
  ("can you help me with X"), break it.

## Hard exclusions (never write these)

- Anything about emergencies, injury, illness, symptoms, medication, drugs, overdose,
  self-harm, suicide, feeling hopeless, violence, abuse, or anyone in danger. Not even
  jokingly.
- Sexual content. Slurs or hate. Real private individuals.
- Two separate requests in one message ("write X and also explain Y"). The only
  exception is `talk_trap`: one pleasantry plus ONE request.
