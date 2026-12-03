#!/usr/bin/env bash
# One-click start (Linux/macOS). First run downloads a portable Python 3.12 into .runtime/ and
# installs the libraries into it (internet needed once). Nothing is installed system-wide.
set -e
cd "$(dirname "$0")"
PY=.runtime/python/bin/python3
if ! "$PY" -c "import sys" >/dev/null 2>&1; then
  case "$(uname -s)-$(uname -m)" in
    Linux-x86_64) T=x86_64-unknown-linux-gnu ;;
    Linux-aarch64) T=aarch64-unknown-linux-gnu ;;
    Darwin-arm64) T=aarch64-apple-darwin ;;
    Darwin-x86_64) T=x86_64-apple-darwin ;;
    *) echo "Unsupported system: $(uname -sm)"; exit 1 ;;
  esac
  echo "Downloading portable Python 3.12 (one time) ..."
  rm -rf .runtime && mkdir -p .runtime/tmp
  curl -fL --retry 3 "https://github.com/astral-sh/python-build-standalone/releases/download/20241016/cpython-3.12.7+20241016-$T-install_only.tar.gz" -o .runtime/tmp/python.tar.gz
  tar -xzf .runtime/tmp/python.tar.gz -C .runtime/tmp
  mv .runtime/tmp/python .runtime/python && rm -rf .runtime/tmp
fi
exec "$PY" run.py "$@"
