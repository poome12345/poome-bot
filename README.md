# poome-bot

A bot for the Metaculus bot tournaments (MiniBench and the FutureEval seasons). It researches with free models and free
sources, asks Claude for one careful judgment on each question, and posts the plain mean. It runs by itself on GitHub
Actions. Claude runs on the owner's normal Claude plan, and the bot is built so that it can't use that plan up.

To set it up, follow [SETUP.md](SETUP.md).

## What it does with a question

1. **First search.** Keenable, SearXNG, Google News, Wikipedia, the pages the question names, Manifold and Polymarket
   prices, and AskNews and FRED if their keys exist. All free, all at once. A source that fails is left out.
2. **A free model plans, searches and reads.** Before it sees any news it writes down a base rate and up to 8 searches.
   The bot runs them. The model then lists facts with exact quotes, says what is missing, and forecasts. If something is
   missing, there is one more search.
3. **Quotes are checked by code.** A quote that isn't on its page is removed, and its claim is marked "not verified".
4. **A second free model** forecasts from the same facts.
5. **Claude judges once**, if the plan guard allows it. It gets a short brief of at most 4,000 tokens with the question
   and the facts. It does not see what the free models think.
6. **The plain mean is posted**, then one private comment with the reasoning. Yes/no forecasts stay between 3% and 97%,
   and every option of a multiple-choice question gets at least 1%.

Each question is forecast once. If no model works, nothing is posted, because a skipped question scores 0 and a blind
guess scores less.

## Watch it work

Watch the bot answer one yes/no question, step by step: its plan, its searches, the facts it checked, and what each
free model says. This posts nothing and never asks Claude. On Windows, open PowerShell and paste one line at a time.

1. Only once: install [uv](https://docs.astral.sh/uv/), which brings its own Python. Then open a new PowerShell window.

   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```

2. The demo. It needs no key, and what it shows is made up. The first start downloads a little less than 100 MB.

   ```powershell
   uvx --python 3.13 --from "forecast-bot[run] @ https://github.com/poome12345/poome-bot/archive/refs/heads/main.zip" poome-bot watch --demo
   ```

3. A real question. The bot asks for your Gemini key. Paste it with a right-click: it stays hidden and is not saved.

   ```powershell
   uvx --python 3.13 --from "forecast-bot[run] @ https://github.com/poome12345/poome-bot/archive/refs/heads/main.zip" poome-bot watch "Will it snow in Montreal on January 3, 2027?" --closes 2027-01-03
   ```

Good to know:

- `--closes` is the question's last day (without it: 30 days from now). `--rules "..."` says how it is decided.
- Without a question, it asks for one. Do that if yours has a `$` in it, because PowerShell changes `$` between quotes.
- A question uses 3 or 4 of the key's free requests for the day, more if a model fails. The live bot shares them if it
  has the same key.
- Ctrl+C stops it. `uvx --refresh` in place of `uvx` gets the newest version of the bot.
- For a short command, run `uv tool install --python 3.13 "forecast-bot[run] @ ..."` once, with the same address. After
  that, `poome-bot watch` is enough, and `uv tool upgrade --reinstall forecast-bot` updates it.

Tested on Linux with a copy of that zip. The view was also tested with the Windows version of Python under Wine, with a
stand-in for numpy. **Not tested yet:** a real Windows PC, the lines above, the address on GitHub, and a real key.

## How it protects the Claude plan

- **It counts.** At most 30 calls in any 24 hours and 90 in any 7 days. A call is written down before it starts.
- **It reads the plan's meter** after every call. At 50% of the week, or 40% of the five hours, it stops until that
  window starts again.
- **It never pays.** No API key can reach Claude, only the plan's sign-in. If paid usage credits are ever in use, the bot
  switches Claude off until you delete its record.
- **One call is one request.** One at a time, one for each question, never repeated, with a limit on the answer.
- **When in doubt, no.** If the record of earlier calls is missing, damaged or was not saved, Claude is left out and the
  free models carry on.

The limits have ceilings in the code (`forecast_bot/plan_guard.py`), so a typing mistake can only make them stricter.

## Settings

Set these under **Settings > Secrets and variables > Actions > Variables**. All are optional, and the next run uses them.

| Variable | Default | Meaning |
|---|---|---|
| `TOURNAMENTS` | `bot-testing-area` | `live` means MiniBench and every open FutureEval season; or names with commas |
| `CLAUDE_LEVEL` | 1 | 0 = never ask Claude. Any word, such as `off`, also means 0 |
| `CLAUDE_WEEK_STOP` | 0.50 (at most 0.60) | stop when the weekly meter reads this; `50` means the same |
| `CLAUDE_SESSION_STOP` | 0.40 (at most 0.50) | stop when the five-hour meter reads this |
| `CLAUDE_DAILY_CALLS` | 30 (at most 40) | most calls in any 24 hours |
| `CLAUDE_WEEKLY_CALLS` | 90 (at most 120) | most calls in any 7 days |
| `CLAUDE_MODEL`, `CLAUDE_EFFORT` | `claude-opus-5-6`, `medium` | effort can be `low`, `medium` or `high` |
| `GEMINI_MODEL`, `GEMINI_FALLBACK_MODELS` | see `config.py` | the free models, best first |
| `GEMINI_RPM` | 10 | free requests a minute |
| `WEB_SEARCH` | `searxng` | `off` leaves the SearXNG container out |
| `BINARY_SHRINK` | 1 | below 1 pulls yes/no forecasts toward 50% |
| `RUN_BUDGET_MINUTES` | 35 | a run starts no new question after this |

## What is not proven yet

- **It has never run for real.** It was built without any connection to Metaculus, Google, the news sources or Claude.
  Everything was tested against stand-ins. The workflows have not run on GitHub.
- **The meter's format comes from a local stand-in.** If the real one looks different, the bot can't read it. Then only
  the call counts protect the plan, and the run summary says so.
- **What a call costs on the plan is unknown** until the plan test in SETUP.md is done.
- **Nothing shows that it forecasts well.** The bot it started from did not beat a constant 50% in its author's test.

## Privacy

The logs of a public repository are public, also while a question is open. The bot logs question numbers, links, model
names and whether Claude was used. It never logs a forecast, reasoning, research, a key or the meter. The plan test is the
exception: it prints the meter, and only you can start it. The `state` branch holds times and question numbers.

## For developers

Python 3.12 or newer.

```sh
pip install --require-hashes -r requirements-dev.txt
python -m pytest -q                        # offline; uses the real Claude Code against a stand-in if it is installed
ruff check .
python dev/simulate.py --seeds 40          # whole rounds with a pretend world, and one table
python -m forecast_bot watch --demo        # the live view with made-up data
python -m forecast_bot run --dry-run --sample 3 --out x.private.json     # closed questions, posts nothing
python -m forecast_bot backtest --closed-after 2026-11-01 --limit 30     # free models only, dated news only
```

Start reading at `forecast_bot/pipeline.py`, then `loop.py`, `plan_guard.py` and `claude_plan.py`. The pinned packages
come from `pip-compile --generate-hashes --strip-extras pyproject.toml`: alone for `requirements-due.txt`, with
`--extra run` for `requirements.txt`, and with `--extra run --extra dev` for `requirements-dev.txt`.

## Credits

Built on [charrua-forecaster](https://github.com/agustin-recoba-agent/charrua-forecaster) by agustin-recoba, which is a fork of
[nostreambot](https://github.com/No-Stream/metaculus-bot) by No-Stream. The Keenable client follows Metaculus's
[metac-bot-template](https://github.com/Metaculus/metac-bot-template). All are MIT licensed, see [LICENSE](LICENSE).
[SearXNG](https://github.com/searxng/searxng) (AGPL-3.0) runs unchanged in its own container.
