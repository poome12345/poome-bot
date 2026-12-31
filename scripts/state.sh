#!/usr/bin/env bash
# Keeps the bot's memory (claude.json and posted.json) on the `state` branch between runs.
#
#   state.sh restore   fetch it, or confirm that there is none yet
#   state.sh begin     mark it as in use and push that mark; only after this may Claude be asked
#   state.sh save      clear the mark and push what the run remembered
#
# Any doubt ends in an error, and the workflow then leaves Claude out. If a run dies before it saves, its mark stays
# on the branch, and the next run assumes that it used up a whole day of calls (plan_guard.py, begin_run).
set -euo pipefail

dir=${STATE_DIR:-state}
remote=${STATE_REMOTE:-https://github.com/${GITHUB_REPOSITORY:-}.git}

# The token reaches git through its environment, so it is never an argument and never in a file.
if [ -n "${GH_TOKEN:-}" ]; then
  export GIT_CONFIG_COUNT=1
  export GIT_CONFIG_KEY_0="http.https://github.com/.extraheader"
  GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$GH_TOKEN" | base64 -w0)"
  export GIT_CONFIG_VALUE_0
fi
export GIT_TERMINAL_PROMPT=0
export GIT_AUTHOR_NAME="github-actions[bot]"
export GIT_AUTHOR_EMAIL="41898282+github-actions[bot]@users.noreply.github.com"
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL

restore() {
  local found=0
  rm -rf "$dir"
  git init -q "$dir"
  git ls-remote --exit-code --heads "$remote" refs/heads/state >/dev/null 2>&1 || found=$?
  case $found in
    0)
      git -C "$dir" fetch -q --depth 1 "$remote" refs/heads/state
      git -C "$dir" checkout -q -B state FETCH_HEAD
      echo "The bot's memory is restored."
      ;;
    2)
      git -C "$dir" checkout -q --orphan state
      echo "There is no state branch yet, so the bot starts with an empty memory."
      ;;
    *)
      echo "The state branch could not be looked up."
      return 1
      ;;
  esac
}

push() {
  local wait
  git -C "$dir" add -A
  git -C "$dir" diff --cached --quiet || git -C "$dir" commit -q -m "$1"
  for wait in ${STATE_WAITS:-0 10 30}; do
    sleep "$wait"
    # Never forced: if anything else wrote to the branch in between, this fails and the doubt is kept.
    if git -C "$dir" push -q "$remote" HEAD:refs/heads/state 2>/dev/null; then return 0; fi
  done
  echo "The bot's memory could not be pushed to the state branch."
  return 1
}

case "${1:-}" in
  restore) restore ;;
  begin)
    python -m forecast_bot state-begin
    push "A run begins"
    echo "ready=1" >> "${GITHUB_OUTPUT:-/dev/stdout}"
    ;;
  save)
    python -m forecast_bot state-end
    push "A run ends"
    ;;
  *)
    echo "usage: state.sh restore | begin | save"
    exit 2
    ;;
esac
