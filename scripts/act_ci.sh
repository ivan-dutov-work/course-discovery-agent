#!/usr/bin/env bash
set -euo pipefail

root=$(git rev-parse --show-toplevel)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

git -C "$root" ls-files -z --cached --others --exclude-standard \
  | rsync -a --from0 --files-from=- "$root"/ "$work"/ || [ $? -eq 23 ]

if [ -n "${ACT_PG_PORT:-}" ]; then
  sed -i.bak \
    -e "s/- 5432:5432/- ${ACT_PG_PORT}:5432/" \
    -e "s#localhost:5432#localhost:${ACT_PG_PORT}#" \
    "$work/.github/workflows/ci.yml"
  rm "$work/.github/workflows/ci.yml.bak"
fi

cd "$work"
git init -q
act "$@"
