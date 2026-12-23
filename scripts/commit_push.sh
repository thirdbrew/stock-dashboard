#!/usr/bin/env bash
# commit_push.sh MESSAGE PATH... : commit only the given paths and push HEAD to main.
# Used by the nightly and weekly workflows. Prints no URL and no token.
set -euo pipefail

if [ "$#" -lt 2 ]; then
  echo "usage: commit_push.sh MESSAGE PATH..." >&2
  exit 2
fi
message="$1"
shift

paths=()
for p in "$@"; do
  if [ -e "$p" ]; then
    paths+=("$p")
  fi
done
if [ "${#paths[@]}" -eq 0 ]; then
  echo "nothing to commit"
  exit 0
fi

# Check the push credentials before anything is committed, so a failure leaves no local commit.
if [ -z "${STOCKDASH_PUSH_URL:-}" ] && { [ -z "${GH_TOKEN:-}" ] || [ -z "${GITHUB_REPOSITORY:-}" ]; }; then
  echo "commit_push.sh: GH_TOKEN and GITHUB_REPOSITORY must both be set (or STOCKDASH_PUSH_URL)" >&2
  exit 2
fi

git config user.name "github-actions[bot]"
git config user.email "41898214+github-actions[bot]@users.noreply.github.com"

git add -- "${paths[@]}"
if git diff --cached --quiet -- "${paths[@]}"; then
  echo "nothing to commit"
  exit 0
fi
git commit -q -m "$message" -- "${paths[@]}"

if [ -n "${STOCKDASH_PUSH_URL:-}" ]; then
  target="$STOCKDASH_PUSH_URL"
else
  target="https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}"
fi

# Run a git command against the target; show its output with the target hidden.
run_hidden() {
  local out rc=0
  out=$("$@" 2>&1) || rc=$?
  printf '%s\n' "${out//"$target"/<remote>}"
  return "$rc"
}

if ! run_hidden git push "$target" HEAD:main; then
  echo "push rejected; rebasing once and retrying"
  run_hidden git pull --rebase "$target" main
  run_hidden git push "$target" HEAD:main
fi
echo "pushed"
