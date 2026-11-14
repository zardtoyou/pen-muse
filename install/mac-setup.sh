#!/bin/bash
# 一键设置（电脑端）：把桥装到 ~/pen-bridge 并启动。
# 桥 = bridge.py（:18765 教练接口）+ 静态文件服务（:18766，笔来拿回复音频）
set -e
cd "$(dirname "$0")/.."
DEST=~/pen-bridge
mkdir -p "$DEST"
cp bridge/bridge.py "$DEST/"
[ -f "$DEST/bank.json" ] || cp bridge/book/bank.sample.json "$DEST/bank.json"
[ -f "$DEST/config.env" ] || cp install/config.example.env "$DEST/config.env"
echo "已装到 $DEST"
echo "先改 $DEST/config.env 里的 PEN_GW / PEN_MODELS（你的网关和模型），然后重新运行本脚本启动。"
# 停旧的再起新的
pkill -f "bridge.py" 2>/dev/null || true
pkill -f "http.server 18766" 2>/dev/null || true
sleep 1
set -a; [ -f "$DEST/config.env" ] && . "$DEST/config.env"; set +a
cd "$DEST"
nohup python3 bridge.py > bridge.log 2>&1 &
nohup python3 -m http.server 18766 --bind 0.0.0.0 > fileserver.log 2>&1 &
sleep 2
curl -s http://127.0.0.1:18765/health && echo " <- 桥已启动" || { echo "桥没起来，看 $DEST/bridge.log"; exit 1; }
echo "下一步：把笔用 USB 连上电脑，运行 install/pen-install.sh"
