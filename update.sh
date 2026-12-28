#!/usr/bin/env bash
# Update the Pi to the latest version on GitHub:  ./update.sh
# config.json, data/ and .venv/ are not in git, so they stay as they are.
# If the new version doesn't start, the previous one is put back.
set -euo pipefail

restart_and_check() {
  sudo systemctl restart tv-remote || return 1
  for _ in $(seq 30); do
    sleep 1
    if curl -s -o /dev/null -m 3 "http://localhost:$PORT/"; then return 0; fi
  done
  return 1
}

install_libraries_if_changed() {  # between two versions
  git diff --quiet "$1" "$2" -- requirements.txt ||
    .venv/bin/pip install -q -r requirements.txt
}

main() {
  cd "$(dirname "$0")"
  PORT="$(python3 -c 'import json; print(json.load(open("config.json")).get("port", 8787))' 2>/dev/null || echo 8787)"
  if ! git diff --quiet HEAD --; then
    echo "These files were changed on this Pi, so nothing was updated:"
    git diff --name-only HEAD --
    echo "To drop those changes:  git reset --hard"
    exit 1
  fi
  git fetch -q origin main
  local old new
  old="$(git rev-parse HEAD)"
  new="$(git rev-parse origin/main)"
  if [ "$old" = "$new" ]; then
    echo "Already up to date ($(git log -1 --format='%h %s'))"
    exit 0
  fi
  if ! git merge-base --is-ancestor "$old" "$new"; then
    echo "This Pi has a version that isn't in main, so nothing was updated."
    exit 1
  fi
  echo "New in this update:"
  git log --reverse --format='  - %s' "$old..$new"
  sudo -v
  git merge -q --ff-only "$new"
  if install_libraries_if_changed "$old" "$new" && restart_and_check; then
    echo "Updated and running ($(git log -1 --format='%h'))"
    exit 0
  fi
  echo "The new version didn't start. Putting the previous one back…"
  git reset -q --hard "$old"
  install_libraries_if_changed "$new" "$old" || true
  if restart_and_check; then
    echo "The previous version is running again."
  else
    echo "It isn't answering either. See: journalctl -u tv-remote -n 50"
  fi
  exit 1
}

# In a function, so that replacing this file during the update is safe.
main "$@"; exit
