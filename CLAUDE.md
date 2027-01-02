# poome-bot, for every Claude working on it

A forecasting bot for Metaculus's bot tournaments. Free models search, read and forecast. Claude judges each question
once, on the owner's plan. See README.md.

**Start here:** `python -m forecast_bot harness` says where the project stands and which rule is broken. Never start from
memory. Look things up in the owner's foundation doc first (private: ask him).

## Rules

The harness checks what a program can check, and the supervisor the rest.

1. **One change at a time.** Each gets a line in `harness/versions.jsonl`, and the next waits until it is decided.
2. **A test decides, not a feeling.** Each run signs its own verdict.
3. **No change because of a few misses, or after one round.** Ideas come from 100 answers or more. Read only the study
   half (`notes FILE --worst 5` marks it), and never look up the closed half.
4. **The real team counts:** Claude and the stronger Gemini models. Small models alone only show what broke.
5. **The owner's plan comes first.** Nothing may loosen `plan_guard.py`.
6. **No human in the loop.** Nobody reads a forecast on an open question and then changes the bot.
7. **This repository is public.** No score, no key, no private word about anyone.
8. **When something goes wrong, add a check** to `harness.py`, not a paragraph here.
9. **Lead.** Bring the owner issues only with possible solutions and why each would work. He decides. The judges are
   yours to choose, from `harness/team.json`.

## An upgrade, when we see a need

1. First write down what changes and what it should do, with a number: a `planned` line, pushed before the trial.
2. Live only after a won trial on 50 questions or more, and a go from a fresh `.claude/agents/supervisor.md`.
3. The old way runs along in its shadow. On the day in `look`: keep it, or go back and try something else.

Without a trial, a version takes the whole exam. Always first: `ruff check . && python -m pytest -q`.
Going live in a tournament is the owner's decision alone.
