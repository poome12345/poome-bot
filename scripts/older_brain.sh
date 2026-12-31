#!/usr/bin/env bash
# Lets an older version of the bot take the exam: its way of thinking, with today's exam around it.
# Only for commits that were on this branch, so that nothing else ever runs next to the keys.
set -euo pipefail
version=$1
[[ "$version" =~ ^[0-9a-f]{7,40}$ ]] || { echo "A version is the number of a commit."; exit 2; }
git merge-base --is-ancestor "$version" HEAD || { echo "$version was never on this branch."; exit 2; }
for name in $(python -c "from forecast_bot.harness import BRAIN; print(*BRAIN)"); do
  file="forecast_bot/$name.py"
  if git cat-file -e "$version:$file" 2>/dev/null; then git checkout -q "$version" -- "$file"; else rm -f "$file"; fi
done
echo "The bot now thinks as it did at $version."
