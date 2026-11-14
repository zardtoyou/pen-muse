#!/bin/bash
# 一键设置（笔端）：笔要用 USB 连着电脑、并且已经拿到 adb root。
# 拿 root 的办法（实测定的）：笔真关机 -> 按住电源键不放 -> 插 USB ->
# 进到主画面才松手，然后 adb 就有 root 了。adb shell 里 id 显示 uid=0 才算数。
set -e
cd "$(dirname "$0")/.."
command -v adb >/dev/null || { echo "先装 adb（brew install android-platform-tools）"; exit 1; }
adb get-state >/dev/null 2>&1 || { echo "adb 看不到笔：检查 USB 连接和上面的进门步骤"; exit 1; }
adb shell id | grep -q "uid=0" || { echo "还没拿到 root：按脚本顶部注释的办法重进一次"; exit 1; }
IP="${1:-}"
if [ -n "$IP" ]; then python3 pen/set-bridge-ip.py "$IP" pen/muse_qt; fi
adb push pen/muse_qt /iflytek/app/translator/muse_qt
adb push pen/hangul.otf /iflytek/app/translator/hangul.otf
adb push pen/shell.png /iflytek/app/translator/shell.png
adb push pen/alpaca.png /iflytek/app/translator/alpaca.png
adb push pen/muse_coach.init /etc/init.d/muse_coach.init
adb shell chmod +x /iflytek/app/translator/muse_qt /etc/init.d/muse_coach.init
adb shell /etc/init.d/muse_coach.init enable
adb shell /etc/init.d/muse_coach.init start
echo "装好了。笔应该已经停掉原厂界面、进入 muse 待机画面。"
echo "在电脑上对着笔叫一声「Muse」，它应机之后说「开始」就上课。"
echo "还原原厂：运行 install/restore-pen.sh"
