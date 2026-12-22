#!/usr/bin/env python3
"""配布物に入る crate と画面のライブラリのライセンスを licenses/THIRD_PARTY.txt にまとめる。

    python3 scripts/licenses.py     (cargo と、取得済みの crate が必要)
"""
import json
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
TARGETS = ["aarch64-apple-darwin", "x86_64-apple-darwin", "x86_64-pc-windows-msvc"]
NAMES = ("LICENSE", "LICENCE", "COPYING", "NOTICE", "COPYRIGHT", "UNLICENSE")


def crates():
    """実行時に使う crate だけを集める(ビルド専用・試験専用は除く)。"""
    found = {}
    for target in TARGETS:
        cmd = ["cargo", "metadata", "--format-version", "1", "--locked", "--filter-platform", target]
        meta = json.loads(subprocess.run(cmd, cwd=ROOT, check=True, stdout=subprocess.PIPE).stdout)
        packages = {p["id"]: p for p in meta["packages"]}
        nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
        todo = [i for i, p in packages.items() if p["name"] == "app-connector"]
        seen = set()
        while todo:
            i = todo.pop()
            if i in seen:
                continue
            seen.add(i)
            for d in nodes[i]["deps"]:
                if any(k["kind"] is None for k in d["dep_kinds"]):
                    todo.append(d["pkg"])
        found.update({i: packages[i] for i in seen if packages[i]["source"]})
    return sorted(found.values(), key=lambda p: (p["name"], p["version"]))


def texts(folder):
    for f in sorted(folder.iterdir()):
        if f.is_file() and f.name.upper().startswith(NAMES):
            yield f.read_text(encoding="utf-8", errors="replace").strip()


by_text, missing, summary = {}, [], []
for p in crates():
    label = f"{p['name']} {p['version']}"
    summary.append(f"{label}  ({p['license'] or 'ライセンス表記なし'})  {p['repository'] or ''}".rstrip())
    folder = pathlib.Path(p["manifest_path"]).parent
    found = list(texts(folder))
    if p["name"] == "llama-cpp-sys-2":
        found += list(texts(folder / "llama.cpp"))
    if not found:
        missing.append(f"{label}  ({p['license']})")
    for t in found:
        by_text.setdefault(" ".join(t.split()), (t, []))[1].append(label)
for f in sorted((ROOT.parent / "src/llm_router/web/static/ui/vendor").glob("LICENSE.*")):
    name = {"xterm": "xterm.js", "fit": "@xterm/addon-fit", "marked": "marked", "purify": "DOMPurify"}[f.suffix[1:]]
    summary.append(f"{name}  (画面に同梱)")
    t = f.read_text(encoding="utf-8").strip()
    by_text.setdefault(" ".join(t.split()), (t, []))[1].append(name)

line = "=" * 72
out = ["このアプリが使用しているソフトウェア", "", *summary]
if missing:
    out += ["", "次の crate は配布物にライセンス文を含んでいません。表記されたライセンスに従います。", *missing]
for t, users in sorted(by_text.values(), key=lambda v: v[1][0].lower()):
    out += ["", line, ", ".join(users), line, t]
(ROOT / "licenses/THIRD_PARTY.txt").write_text("\n".join(out) + "\n", encoding="utf-8")
print(f"{len(summary)} 件、ライセンス文 {len(by_text)} 種、文なし {len(missing)} 件")
