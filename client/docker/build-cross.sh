#!/usr/bin/env bash
# デスクトップアプリを Docker でクロスビルドし、client/dist/docker/ に取り出す(未検証。必要なのは空き容量 20GB 以上)。
#   client/docker/build-cross.sh linux | windows | macos [aarch64|x86_64]
set -euo pipefail
cd "$(dirname "$0")/.."
os="${1:?linux / windows / macos を指定してください}"
arch="${2:-aarch64}"
file=app-connector; args=(); name="$os"
case "$os" in
  linux) ;;
  windows) file=app-connector.exe ;;
  macos) args=(--build-arg "RUST_TARGET=$arch-apple-darwin"); name="macos-$arch" ;;
  *) echo "不明な対象: $os" >&2; exit 2 ;;
esac
scripts/fetch-model.sh
# 画面が client/ の外にあるため、リポジトリ全体を渡す。使うものは Dockerfile ごとの .dockerignore で絞る
tag="app-connector-cross:$name"
DOCKER_BUILDKIT=1 docker build -f "docker/Dockerfile.$os" --target artifact "${args[@]}" -t "$tag" ..
mkdir -p "dist/docker/$name"
# daemon が所有者を変えられない環境があるため、--output ではなく create + cp で取り出す
id="$(docker create "$tag")"
trap 'docker rm "$id" >/dev/null' EXIT
docker cp "$id:/$file" "dist/docker/$name/$file"
ls -l "dist/docker/$name/$file"
