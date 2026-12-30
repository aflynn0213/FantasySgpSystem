#!/usr/bin/env bash
set -euo pipefail

# Give the UI its own build context without changing the job's ignore rules.
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
build_context="$(mktemp -d)"
trap 'rm -rf -- "$build_context"' EXIT

mkdir "$build_context/UI" "$build_context/publication" "$build_context/processing"
cp "$repo_root/UI/Dockerfile" "$build_context/Dockerfile"
cp -R "$repo_root/publication/." "$build_context/publication/"
cp -R "$repo_root/processing/." "$build_context/processing/"
for file in requirements.txt __init__.py app.py database.py job_launcher.py; do
    cp "$repo_root/UI/$file" "$build_context/UI/$file"
done

docker build "$@" "$build_context"
