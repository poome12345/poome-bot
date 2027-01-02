# poome-bot, for every Claude that works on it

A forecasting bot for Metaculus's bot tournaments. Free models search, read and forecast, and Claude judges each question
once on the owner's normal plan. README.md says how it works.

**Start here:** `python -m forecast_bot harness` says where the project stands and which rule is broken. Never start from
memory. Look things up in the owner's foundation doc first (private: ask him).

## Rules

`forecast_bot/harness.py` checks what a program can check. The supervisor looks at the rest.

1. **One change at a time.** Each gets a line in `harness/versions.jsonl`, and the next waits until it is decided.
2. **The exam decides, not a feeling.** Each run compares itself with the version before and signs its verdict.
3. **No change because of a few misses, or after one round.** Ideas come from 100 answers or more: the worst ones are
   mostly bad luck. The bootcamps show which kind of question is weak. Read only the study half (`notes FILE --worst 5`
   marks it), and never look up what the closed half asks.
4. **The real team counts:** Claude and the stronger Gemini models. The small models alone only show what broke.
5. **The owner's plan comes first.** Nothing may loosen `plan_guard.py`.
6. **No human in the loop.** Nobody reads a forecast on an open question and then changes the bot.
7. **This repository is public.** No score, no key, no private word about anyone.
8. **When something goes wrong, add a check** to `harness.py`, not a paragraph here.
9. **Lead.** Bring the owner an issue only with possible solutions and why each would work. He decides. The judges are
   yours to choose, from `harness/team.json`.

## Before a change counts

1. `ruff check . && python -m pytest -q`
2. The study half, then the closed half, for this version and the one it has to beat (Actions > Replay).
3. The supervisor: give `.claude/agents/supervisor.md` to a fresh agent that has not seen your chat. It can stop you.
4. Decide in `versions.jsonl`: kept or dropped. Going live is the owner's decision alone.
