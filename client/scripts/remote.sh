#!/usr/bin/env bash
# .env の接続先へソースを送り、そこでコマンドを実行する。
#   client/scripts/remote.sh mac sync
#   client/scripts/remote.sh win run 'cargo test'      (win は PowerShell として実行。どちらも client/ で実行する)
# 接続先の作業ディレクトリには、このリポジトリのうちアプリに要る部分(client/・画面・ライセンス)だけを同じ配置で置く。
# 同期は上書きだけで、接続先のファイルは消さない。
# ビルドの生成物・キャッシュ・データはすべて接続先の作業ディレクトリ内の .work/ に収める。
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
set -a; . "$root/.env"; set +a
host="$1"; action="$2"; shift 2
pack() {
  cd "$root/.."
  git ls-files -co --exclude-standard -- client src/llm_router/web/static/ui src/llm_router/services tests/services LICENSE-MIT LICENSE-APACHE | while IFS= read -r f; do if [ -e "$f" ]; then printf '%s\n' "$f"; fi; done | tar -cf - -T -
}

case "$host" in
mac)
  S=(ssh -i "${BUILD_MACOS_KEY/#\~/$HOME}" -o BatchMode=yes -o ConnectTimeout=15 "$BUILD_MACOS_SSH")
  if [ "$action" = sync ]; then
    pack | "${S[@]}" "cd $BUILD_MACOS_DIR && tar xf -"
  else
    printf '%s\n' "$1" | "${S[@]}" "cd $BUILD_MACOS_DIR && W=\$PWD/.work && mkdir -p \$W/tmp \$W/data && cd client && \
      export CARGO_HOME=\$W/cargo CARGO_TARGET_DIR=\$W/target WORK=\$W TMPDIR=\$W/tmp APP_CONNECTOR_DATA_DIR=\$W/data \
      APP_CONNECTOR_SECRET_STORE=file PATH=\$HOME/.cargo/bin:/opt/homebrew/bin:\$HOME/.local/bin:\$PATH && bash -s"
  fi ;;
win)
  S=(ssh -o BatchMode=yes -o ConnectTimeout=15 "$BUILD_WINDOWS_SSH")
  ps() { "${S[@]}" "powershell -NoProfile -NonInteractive -EncodedCommand $(printf %s "$1" | iconv -t UTF-16LE | base64 -w0)" 2> >(grep -v -E '^#< CLIXML|^<Objs' >&2); }
  if [ "$action" = sync ]; then
    # PowerShell を挟むとバイナリが壊れるため cmd で受ける
    pack | "${S[@]}" "cmd /c \"cd /d $BUILD_WINDOWS_DIR && tar xf -\""
  else
    ps "\$ProgressPreference='SilentlyContinue';[Console]::OutputEncoding=[Text.Encoding]::UTF8;\$W='$BUILD_WINDOWS_DIR\\.work'
New-Item -ItemType Directory -Force \"\$W\\tmp\",\"\$W\\data\" | Out-Null
\$env:CARGO_HOME=\"\$W\\cargo\";\$env:CARGO_TARGET_DIR=\"\$W\\target\";\$env:TEMP=\"\$W\\tmp\";\$env:TMP=\"\$W\\tmp\"
\$env:APP_CONNECTOR_DATA_DIR=\"\$W\\data\";\$env:APP_CONNECTOR_SECRET_STORE='file';\$env:WEBVIEW2_USER_DATA_FOLDER=\"\$W\\webview2\"
\$env:LIBCLANG_PATH='$BUILD_WINDOWS_DIR\\tools\\libclang\\libclang-18.1.1.data\\platlib\\clang\\native'
Set-Location '$BUILD_WINDOWS_DIR\\client'
$1
exit \$LASTEXITCODE"
  fi ;;
*) echo "usage: $0 mac|win sync|run [cmd]" >&2; exit 2 ;;
esac
