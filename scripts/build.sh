#!/bin/bash
# Build everything and pack out/decky-auto-keyboard.zip, ready for Decky.
# Needs Node and podman. The input modules are compiled in a container.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
NAME=decky-auto-keyboard
rm -rf bin dist out
mkdir -p bin "out/$NAME"

{
  podman build -q -t auto-keyboard-build backend >/dev/null
  podman run --rm -v "$PWD/backend:/src:ro,Z" -v "$PWD/bin:/out:Z" localhost/auto-keyboard-build /src/build.sh /out
} &
modules=$!
export CI=true # pnpm asks questions otherwise
npx -y pnpm@9 install --frozen-lockfile
npx -y pnpm@9 run typecheck
npx -y pnpm@9 run build
wait "$modules"

mkdir "out/$NAME/py_modules"
cp -r plugin.json package.json main.py LICENSE README.md bin dist "out/$NAME/"
cp py_modules/*.py "out/$NAME/py_modules/"
rm -f "out/$NAME/dist/"*.map
(cd out && python3 -m zipfile -c "$NAME.zip" "$NAME")
python3 -m zipfile -l "out/$NAME.zip"
