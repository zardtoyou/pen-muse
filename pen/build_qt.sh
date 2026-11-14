#!/bin/bash
# Build a Qt Widgets app for the pen (aarch64, Qt 5.12.9, symbol caps applied after)
set -e
TC=~/workspace/toolchain/arm-gnu-toolchain-13.3.rel1-x86_64-aarch64-none-linux-gnu/bin
QT=~/workspace/pen-app/qtbase3
SRC=$1
OUT=$2
$TC/aarch64-none-linux-gnu-g++ -O2 -fPIC -std=c++14 \
  -I/home/hatch/workspace/pen-app/qtheaders -I$QT/include -I$QT/include/QtCore -I$QT/include/QtGui -I$QT/include/QtWidgets \
  "$SRC" -o "$OUT" \
  -L/home/hatch/workspace/pen-app/qtlibs -lQt5Widgets -lQt5Gui -lQt5Core -lpthread -ldl -Wl,--allow-shlib-undefined -Wl,-z,now
echo "built: $OUT"
$TC/aarch64-none-linux-gnu-readelf -V "$OUT" 2>/dev/null | grep -oE "(GLIBC|GLIBCXX|CXXABI)_[0-9.]+" | sort -uV | tail -8
