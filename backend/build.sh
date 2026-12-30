#!/bin/bash
# Compile both input modules into $1. Runs in the container that scripts/build.sh starts.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
OUT=$1
flags() { pkg-config "$@" | sed 's/-I/-isystem /g'; }
gcc -shared -fPIC -O2 -Wall -Wextra -Wno-unused-parameter $(flags --cflags gtk+-3.0 xi) \
  -o "$OUT/im-autokbd.so" gtk/im-autokbd.c -Wl,--as-needed $(pkg-config --libs gtk+-3.0 xi) -lm

QT=$(pkg-config --variable=includedir Qt6Gui)
VERSION=$(pkg-config --modversion Qt6Gui)
MOC=$(mktemp -d)
"$(pkg-config --variable=libexecdir Qt6Core)/moc" -I"$QT/QtGui/$VERSION/QtGui" -I"$QT/QtCore" -I"$QT/QtGui" qt/autokbd.cpp -o "$MOC/autokbd.moc"
g++ -std=c++17 -shared -fPIC -O2 -Wall -Wextra -fvisibility=hidden -fno-exceptions $(flags --cflags Qt6Gui) \
  -isystem "$QT/QtGui/$VERSION" -isystem "$QT/QtGui/$VERSION/QtGui" -isystem "$QT/QtCore/$VERSION" -isystem "$QT/QtCore/$VERSION/QtCore" -I"$MOC" -Iqt \
  -o "$OUT/libautokbd.so" qt/autokbd.cpp -Wl,--as-needed $(pkg-config --libs Qt6Gui)
strip "$OUT"/*.so
echo "Built with GTK $(pkg-config --modversion gtk+-3.0) and Qt $VERSION"
