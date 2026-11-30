#!/usr/bin/env bash
set -euo pipefail

# Give the UI its own build context without changing the job's ignore rules.
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
build_context="$(mktemp -d)"
trap 'rm -rf -- "$build_context"' EXIT

mkdir "$build_context/UI"
cp "$repo_root/UI/Dockerfile" "$build_context/Dockerfile"
cp "$repo_root/db_store.py" "$build_context/db_store.py"
for file in requirements.txt __init__.py app.py database.py; do
    cp "$repo_root/UI/$file" "$build_context/UI/$file"
done

docker build "$@" "$build_context"
