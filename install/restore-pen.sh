#!/bin/bash
# 还原原厂界面（三步，随时可拆，实测有效）
set -e
adb shell /etc/init.d/muse_coach.init stop
adb shell /etc/init.d/muse_coach.init disable
adb shell /etc/init.d/ifly_launcher.init start
echo "已还原原厂翻译界面。"
