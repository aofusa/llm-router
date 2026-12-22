#!/usr/bin/env bash
# macOS の .app と .dmg を作る(Mac で実行する)。
#   packaging/build-macos.sh aarch64|x86_64
# モデルが約 280MB あり、universal にすると 2 重に入るため、機種別に分ける。
#   MACOS_SIGN_IDENTITY   Developer ID Application の名前。なければ仮署名(ad-hoc)になり、
#                         ほかの Mac では初回に「システム設定 > プライバシーとセキュリティ」での許可が要る
#   MACOS_NOTARY_PROFILE  notarytool の保存済みプロファイル名。あれば公証まで行う
set -euo pipefail
cd "$(dirname "$0")/.."
arch="${1:?aarch64 か x86_64 を指定してください}"
target="$arch-apple-darwin"
export MACOSX_DEPLOYMENT_TARGET=12.0
# llama.cpp の OS 版の判定(@available)が使う関数。Rust のリンクでは自動で入らない
rt="$(dirname "$(xcrun clang -print-libgcc-file-name)")/libclang_rt.osx.a"
[ -f "$rt" ] || { echo "libclang_rt.osx.a が見つかりません" >&2; exit 1; }
flags="CARGO_TARGET_$(echo "$target" | tr 'a-z-' 'A-Z_')_RUSTFLAGS"
export "$flags=-C link-arg=$rt"
scripts/fetch-model.sh
cargo build --release --locked -p app-connector --features bundled-model --target "$target"
version="$(sed -n 's/^version = "\(.*\)"/\1/p' Cargo.toml | head -1)"
out=dist/macos-$arch
app="$out/app-connector.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp "${CARGO_TARGET_DIR:-target}/$target/release/app-connector" "$app/Contents/MacOS/"
cp src-tauri/icons/icon.icns "$app/Contents/Resources/"
cp licenses/GEMMA_NOTICE.txt licenses/GEMMA_TERMS.txt licenses/THIRD_PARTY.txt ../LICENSE-MIT ../LICENSE-APACHE "$app/Contents/Resources/"
sed -e "s/@VERSION@/$version/g" -e "s/@MINOS@/$MACOSX_DEPLOYMENT_TARGET/" packaging/Info.plist > "$app/Contents/Info.plist"
plutil -lint "$app/Contents/Info.plist"
if [ -n "${MACOS_SIGN_IDENTITY:-}" ]; then
  codesign --force --options runtime --timestamp --sign "$MACOS_SIGN_IDENTITY" "$app"
else
  codesign --force --sign - "$app"
fi
codesign --verify --strict "$app"
[ -e "$out/Applications" ] || ln -s /Applications "$out/Applications"
dmg="dist/app-connector-$version-macos-$arch.dmg"
hdiutil create -quiet -ov -volname app-connector -srcfolder "$out" -format UDZO "$dmg"
if [ -n "${MACOS_SIGN_IDENTITY:-}" ] && [ -n "${MACOS_NOTARY_PROFILE:-}" ]; then
  xcrun notarytool submit "$dmg" --keychain-profile "$MACOS_NOTARY_PROFILE" --wait
  xcrun stapler staple "$dmg"
fi
shasum -a 256 "$dmg"
ls -l "$dmg" "$app/Contents/MacOS/app-connector"
