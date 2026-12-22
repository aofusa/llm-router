#!/usr/bin/env bash
# 画面は app-connector の ui/ が元。変更は app-connector 側で行い、ここへ写す。
#   scripts/sync-ui.sh [app-connector の場所(既定: ../app-connector)]
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
from="${1:-$root/../app-connector}/ui"
to="$root/src/llm_router/web/static/ui"
[ -f "$from/app.js" ] || { echo "$from が見つかりません" >&2; exit 1; }
mkdir -p "$to/vendor"
cp "$from"/{index.html,style.css,app.js,bridge.js,dom.js,settings.js,terminal.js} "$to/"
cp "$from"/vendor/* "$to/vendor/"
sed -i.bak "s#<title>.*</title>#<title>llm-router</title>#" "$to/index.html" && rm "$to/index.html.bak"
{
  for f in "$to"/vendor/LICENSE.*; do printf '===== %s =====\n\n' "${f##*LICENSE.}"; cat "$f"; echo; done
} > "$to/LICENSES.txt"
