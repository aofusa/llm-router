#!/usr/bin/env bash
# 同梱する FunctionGemma を models/ に置く。ハッシュが合わなければ使わない。
set -euo pipefail
cd "$(dirname "$0")/.."
f=models/functiongemma-270m-it-q8_0.gguf
sum=83940d4dd9676710856f43523bed096164a595a96f6b34771610a03937de5270
hash() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }
mkdir -p models
if [ ! -f "$f" ]; then
  curl -fL --retry 3 -o "$f.part" https://huggingface.co/ggml-org/functiongemma-270m-it-GGUF/resolve/main/functiongemma-270m-it-q8_0.gguf
  [ "$(hash "$f.part")" = "$sum" ] || { echo "モデルのハッシュが合いません" >&2; exit 1; }
  mv "$f.part" "$f"
fi
[ "$(hash "$f")" = "$sum" ] || { echo "$f のハッシュが合いません" >&2; exit 1; }
echo "$f: OK"
