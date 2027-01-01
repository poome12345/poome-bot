# Setting up the bot

Do the steps in order. Keys go only into GitHub's secret boxes: never into a file, a message or a chat.

## 1. The repository

1. On [github.com/new](https://github.com/new), make a **public** repository, for example `forecast-bot`, without any files.
   It has to be public: the pause between runs and the running time are only free there.
2. Push this folder to its `main` branch. The branch must have that name.

   ```sh
   git remote add origin https://github.com/YOUR-NAME/forecast-bot.git
   git branch -M main
   git push -u origin main
   ```

3. Open the **Actions** tab. The `CI` run should turn green. It needs no keys.

## 2. The environment `bot`

It keeps the keys, and only the `main` branch may use them.

1. **Settings > Environments > New environment**, name it `bot`, then **Configure environment**.
2. Under **Deployment branches and tags**, choose **Selected branches and tags**, click **Add deployment branch or tag
   rule**, type `main`, and click **Add rule**.

## 3. The environment `chain-timer`

It is the pause between two runs.

1. **Settings > Environments > New environment**, name it `chain-timer`, then **Configure environment**.
2. Tick **Wait timer**, enter `25`, and click **Save protection rules**.

## 4. The keys

In the environment `bot`, click **Add environment secret** for each one. The names must match exactly.

| Name | Needed | Where to get it |
|---|---|---|
| `METACULUS_TOKEN` | yes | Make a bot account at [metaculus.com/futureeval/participate](https://www.metaculus.com/futureeval/participate/). Fill in the participation form there too, before the first real tournament. |
| `GEMINI_API_KEY` | yes | [aistudio.google.com/apikey](https://aistudio.google.com/apikey). Use a project without billing, so it can never cost money. |
| `CLAUDE_CODE_OAUTH_TOKEN` | for Claude | On your own computer, with [Claude Code](https://code.claude.com/docs) installed, run `claude setup-token` and sign in. Copy the token it shows. It works like a password for your plan. |
| `KEENABLE_API_KEY` | recommended | A free key from [Keenable](https://docs.keenable.ai). Without one, the bot shares a limit with everyone on the same address. |
| `ASKNEWS_CLIENT_ID`, `ASKNEWS_SECRET` | if you get them | See the [Metaculus resources page](https://www.metaculus.com/notebooks/38928/ai-benchmark-resources/) for how tournament bots apply. Then [my.asknews.app](https://my.asknews.app) > Settings > API Credentials: OAuth2 client credentials with the scope `news`, not an API key. |
| `FRED_API_KEY` | optional | [fred.stlouisfed.org/docs/api/api_key.html](https://fred.stlouisfed.org/docs/api/api_key.html), free. |

In your Claude account settings, look for paid usage credits (also called extra usage) and leave them **off**. Then
nothing can be charged on top of your plan, whatever this bot does.

## 5. The plan test

It asks Claude ten sample questions and shows what they cost. Do this before the bot asks Claude anything else.

1. **Actions > Plan test > Run workflow**. Don't use Claude yourself until it ends.
2. Open the run and read the last lines of the step **Plan test**.
   - `PASSED`: ten calls cost 2.5 points of your week or less. Go on.
   - `FAILED`: set the variable `CLAUDE_LEVEL` to `0` (step 8), or lower `CLAUDE_WEEKLY_CALLS`.
   - `NOT CLEAR`: the meter moves in steps that are too coarse. Run it again with 20 calls, another day.
   - `the meter could not be read`: the bot can still count its calls, but the cost is unknown. Compare the usage page of
     your Claude account before and after the test.

Before January 3, 2027, 4 p.m. Pacific, usage counts half, and the test doubles its result by itself. The log of this
test shows your meter, and anyone can read it. You can delete the run afterwards (**...** > **Delete workflow run**).

## 6. Practice

Without the variable `TOURNAMENTS`, the bot only forecasts in Metaculus's
[practice area](https://www.metaculus.com/tournament/bot-testing-area/).

1. **Actions > Forecast > Run workflow**. This is the only start by hand. Each run then starts the next one, about 25
   minutes after it ends.
2. Open the run. Its summary lists each question, the models used, and whether Claude was used or why not.
3. Let it go for two days. Each practice question is forecast only once, so most runs will find nothing to do. That is
   fine: they show that the chain holds.

Go on when two days have passed without a red run that you can't explain.

## 7. Going live

**Settings > Secrets and variables > Actions > Variables > New repository variable**: name `TOURNAMENTS`, value `live`.
The next run then forecasts MiniBench and every open FutureEval season. To go back to practice, delete the variable.

## 8. The exam switch

Add the variable `CLAUDE_LEVEL` with the value `0`. From the next run on, the bot does not touch your Claude plan, and the
free models carry on alone. Runs start about every half hour; to be sure at once, also cancel the run in progress and
start **Forecast** again. Delete the variable to bring Claude back.

## 9. Stopping the bot

1. **Actions > Forecast**, then the **...** menu, then **Disable workflow**. The watchdog respects this.
2. If a run is in progress, open it and click **Cancel workflow**.

To start again: **Enable workflow**, then **Run workflow**.

If you ever think that a key has leaked, delete it where you got it, make a new one, and replace the secret. For the
Claude token, look in your Claude account settings for the places that are signed in, and in Claude Code's documentation.

## When something looks wrong

| What the run says | What to do |
|---|---|
| `the sign-in was refused` | Run `claude setup-token` again and replace the secret. |
| `the record of earlier calls was not restored` | Usually a short problem at GitHub. If it stays, look at the step **Mark the bot's memory as in use**. |
| `the record of earlier calls can't be read` | On the branch `state`, delete the file `claude.json`. The bot then forgets its counts, so check your usage page first. |
| `switched off for good: paid usage credits were in use` | Turn paid credits off in your Claude account. Then delete `claude.json` on the branch `state`. |
| `the most calls for 24 hours were made` after a quiet day | A run died before it could save. The bot assumes that it used a whole day, and Claude comes back a day later. |
| `the chain-timer environment has no wait timer` | Do step 3, then start **Forecast** once. |
| No runs at all for over an hour | Start **Forecast** once by hand. If GitHub switched off the **Watchdog** (it does so after 60 quiet days), enable it. |
