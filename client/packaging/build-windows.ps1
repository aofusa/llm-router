# Windows の単一 exe を作る(Windows で実行する)。
# Visual C++ 再頒布パッケージのない PC でも動くよう、C ランタイムを静的に入れる。
#   WINDOWS_SIGN_THUMBPRINT  コード署名証明書の拇印。なければ未署名になり、初回に SmartScreen の警告が出る
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)
$model = 'models\functiongemma-270m-it-q8_0.gguf'
if ((Get-FileHash $model -Algorithm SHA256).Hash -ne '83940d4dd9676710856f43523bed096164a595a96f6b34771610a03937de5270') { throw "$model がないか、ハッシュが合いません(scripts/fetch-model.sh)" }
$env:LLAMA_STATIC_CRT = '1'
$env:CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_RUSTFLAGS = '-C target-feature=+crt-static'
cmd /c "cargo build --release --locked -p app-connector --features bundled-model --target x86_64-pc-windows-msvc 2>&1"
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$version = [regex]::Match((Get-Content Cargo.toml -Raw), '(?m)^version = "(.+?)"').Groups[1].Value
$target = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { 'target' }
New-Item -ItemType Directory -Force dist | Out-Null
$exe = "dist\app-connector-$version-windows-x86_64.exe"
Copy-Item "$target\x86_64-pc-windows-msvc\release\app-connector.exe" $exe -Force
if ($env:WINDOWS_SIGN_THUMBPRINT) { & signtool sign /sha1 $env:WINDOWS_SIGN_THUMBPRINT /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 $exe }
Get-Item $exe | Select-Object Name, Length | Format-List
(Get-FileHash $exe -Algorithm SHA256).Hash
exit 0
