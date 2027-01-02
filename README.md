# poome-bot

[![CI](https://github.com/poome12345/poome-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/poome12345/poome-bot/actions/workflows/ci.yml)

A bot for the Metaculus bot tournaments (MiniBench and the FutureEval seasons). It researches with free models and free
sources, asks Claude for one careful judgment on each question, and posts the plain mean. It runs by itself on GitHub
Actions. Claude runs on the owner's normal Claude plan, and the bot is built so that it can't use that plan up.

To set it up, follow [SETUP.md](SETUP.md).

## What it does with a question

1. **First search.** Keenable, SearXNG, Google News, Wikipedia, the pages the question names, Manifold and Polymarket
   prices, and AskNews and FRED if their keys exist. All free, all at once. A source that fails is left out.
   This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of St. Louis.
2. **A free model plans, searches and reads.** Before it sees any news it writes down what a Yes means, how often such
   a thing happens in the days that are left, and up to 8 searches. The bot runs them. The model then lists facts with
   exact quotes and writes a draft.
3. **Code checks the facts.** A quote that isn't on its page is removed, and its claim is marked "not verified". Every
   fact gets its age and the sites that report it. If a price has to reach a level, code works out how likely such a
   move is in the time left.
4. **It searches a second time, always**, for another site with the same news and for anything newer. Then it asks itself
   four questions: How much of the time is over, and what has already happened? Is this the only site that says so? Is
   the change that is still needed normal in so few days? If others expect something else, what do I know that they
   don't? What doesn't hold up is marked "doubtful".
5. **A second free model** forecasts from the same facts.
6. **Claude judges once**, if the plan guard allows it. It gets a short brief of at most 4,000 tokens with the question
   and the facts. It does not see what the free models think.
7. **The plain mean is posted**, then one private comment with the reasoning. Yes/no forecasts stay between 3% and 97%,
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

Tested on Linux with the address on GitHub, and with the Windows version of Python under Wine, with a stand-in for numpy.
**Not tested yet:** a real Windows PC, and a real key in this view.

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

## What is proven, and what is not

- **It runs.** Since December 31, 2026 it has run on GitHub in the practice area: every open question got a forecast and a
  comment, and the chain restarts itself.
- **The plan guard works on a real Claude plan.** Ten calls moved the weekly meter by less than one point.
- **Nothing shows yet that it forecasts well.** The bot it started from did not beat a constant 50% in its author's test.
  The Replay workflow is how this bot is measured.
- **Tried and dropped:** making every yes/no answer surer, and moving every one toward No. Both looked right on questions we
  had read. On new ones neither gained anything.

## Measuring it: the exam

**Actions > Replay > Run workflow** lets the bot forecast closed questions as if they were new. It sees only pages dated
before the day replayed, posts nothing, and asks Claude only if you tick that box, always within the plan guard. A replay
knows less than the live bot: not the page a question names, no market prices, no data series. The Forecast job waits
while a replay runs, so don't start one on a day with many open questions.

Every version of the bot takes the same exam, `harness/exam.json`: questions from Polymarket that were open on a past day
and due to end within about two weeks, with the market's price at that moment as the number to beat. (Metaculus shows the
answer to an old question only to a bot that forecast it.) The exam has two halves:

- `study` may be read, question by question, to learn from the misses.
- `closed` only ever gives points. Nobody can see which question went wrong, so a change that merely learned the study
  half by heart shows up there.

By default the two free models with the biggest quotas take it, and each keeps its job, so that a difference between two
versions is not a difference between two models. The run compares itself with the version it has to beat. The verdict is
better or worse only if the difference is more than luck could do, and the run signs its notes with it.

The exam only has yes/no questions, while about half of a real round asks for a number. For those there are rounds such as
`numbers-2026-11-24`: what will the 10-year yield, the oil price or 28 other public series be about ten days later? The
yardstick is plain statistics, the last value moved as far as it usually moves. A bot that reads the news should beat it.

The **bootcamps** show where the bot is weak. `harness/bootcamp.json` holds 27 rounds of ten questions, each round of one
kind: yes/no, multiple choice or numbers, about the economy, politics, science, culture, weather or sports. They come from
Kalshi, a public market, and from ALFRED, which knows every official statistic as it stood on a past day. `bootcamp-1` to
`bootcamp-3` take nine rounds each. From January 2, 2027 the watchdog starts two a day, until each was taken twice. They are for
learning only: whether a change counts is still up to the exam, and none of their questions is in it.

How a whole round goes, in every type, only shows in the **rehearsal**: tick `dry_run`, and the bot meets the open questions of the practice area,
which has every type, as if they had just opened, with live search, its own list of models, and Claude if you tick that
box. Nothing is posted. Name a tournament such as `minibench` for its closed questions instead. Metaculus shows their
rules only to bots that forecast them in time, so this works for rounds the bot took part in. With `list_only` ticked too,
the run only says which parts of the questions Metaculus sends.

After a `;` under `models` you can name judges on trial, for example
`gemini-3.5-flash-lite,gemini-3.1-flash-lite;gemini-helium,claude-sonnet-5-6:medium`. They answer from the same facts for
one request each. The notes keep what they said, and the forecast ignores it. `harness/team.json` lists every model that
could get a job. `team:a+b+c` stands for the judges of a planned upgrade: two of them answer, as they would live. The run
adds its questions to those of the earlier trials and signs its notes with the verdict over them all.

`fresh` under `rounds`, with `dry_run` ticked, is a rehearsal with a yardstick. It takes questions that are open on Kalshi
today, half of them for a number. Nobody knows their answers yet, so the bot searches as it does in a round, except that it
sees no page that quotes a betting market. How far its forecasts are from the prices tells at once how good they are. Only
totals are read before these questions are decided.

## The harness

`python -m forecast_bot harness` says where the project stands and which of its own rules are broken. The same checks run on
every push, and the page of each CI run shows every rule with a tick or a cross. The badge above is green while all hold.
`harness/versions.jsonl` lists every way of thinking the bot has had, and only one may be on trial at a time. When something
goes wrong, a check is added. `CLAUDE.md` is the short rule book for any Claude that works here, and
`.claude/agents/supervisor.md` is the one that checks its work.

An **upgrade** has four steps. Its line says what changes and what that should do, with a number, before anybody has tried
it, and nobody may rewrite that later. It goes live only after it has won a trial on 50 questions or more. Then it is
followed. On a day that was set before, what it did stands next to what we expected, and it is kept or taken back.

## Privacy

The logs of a public repository are public, also while a question is open. The bot logs question numbers, links, model
names, whether Claude was used, and how many searches and pages worked. It never logs a forecast, reasoning, research, a
key or the meter. The plan test is the exception: it prints the meter, and only you can start it. The `state` branch holds
times and question numbers.

What the bot read and thought, and the scores of a replay, are kept as encrypted files on the run's page for 90 days.
Only the key that belongs to `forecast_bot/notes.crt` opens them. Put your own certificate there if you copy this bot:

```sh
openssl req -x509 -newkey rsa:3072 -nodes -keyout notes.key -out forecast_bot/notes.crt -days 3650 -subj "/CN=my notes"
python -m forecast_bot notes scores.sealed --key notes.key     # the scores and the five biggest misses
```

## For developers

Python 3.12 or newer.

```sh
pip install --require-hashes -r requirements-dev.txt
python -m pytest -q                        # offline; uses the real Claude Code against a stand-in if it is installed
ruff check .
python dev/simulate.py --seeds 40          # whole rounds with a pretend world, and one table
python -m forecast_bot watch --demo        # the live view with made-up data
python -m forecast_bot run --dry-run --sample 3 --out x.private.json     # practice questions as if new, posts nothing
python -m forecast_bot replay --rounds polymarket-2026-12-08 --list      # how many closed questions there are
```

Start reading at `forecast_bot/pipeline.py`, then `loop.py`, `plan_guard.py` and `claude_plan.py`. The pinned packages
come from `pip-compile --generate-hashes --strip-extras pyproject.toml`: alone for `requirements-due.txt`, with
`--extra run` for `requirements.txt`, and with `--extra run --extra dev` for `requirements-dev.txt`.

## Credits

Built on [charrua-forecaster](https://github.com/agustin-recoba-agent/charrua-forecaster) by agustin-recoba, which is a fork of
[nostreambot](https://github.com/No-Stream/metaculus-bot) by No-Stream. The Keenable client follows Metaculus's
[metac-bot-template](https://github.com/Metaculus/metac-bot-template). All are MIT licensed, see [LICENSE](LICENSE).
[SearXNG](https://github.com/searxng/searxng) (AGPL-3.0) runs unchanged in its own container.
