# pen-muse — an AI language coach inside a translation pen

pen-muse repurposes an iFLYTEK S11 translation pen (AIP-S11) as a daily AI language coach. The pen only records, plays and displays; the brain runs on your Mac. A Python bridge handles dual-channel speech recognition (Chinese, plus Korean for shadowing scores), routes answers through your own OpenAI-compatible model chain with automatic fallback, and synthesizes speech locally. Lessons follow a fixed format — original sentence, book translation, vocabulary, pronunciation, shadowing — and progress survives restarts.

Status: the author's own daily-use setup, published as-is. MIT licensed. Planned: Grok API as an additional route in the model chain.

中文說明見下方。

---

# pen-muse：把 muse 装进讯飞翻译笔 S11

一支翻译笔，本来只会做一件事：你说话，它翻译。

装完这套之后，它每天等你叫醒，然后一句一句教你学外语：声音是你的 AI 助手（muse）的，教材是你自己的句库，你跟读得对不对，它听得出来。这套代码就是作者本人每天在用的那一套，原样公开。

## 适用型号（先对型号，再动手）

- **科大讯飞翻译笔 S11，型号 AIP-S11**（16GB，3.7 寸触屏）
- 系统：全志 Tina Linux；笔端界面是 Qt 5 应用（eglfs，480×960 旋转屏，触控 /dev/input/event3）
- 其他型号没有验证过：路径、启动方式、显示参数都可能不一样，不要照抄

## 架构：脑不在笔里

笔的算力只做三件事：收音、播音、显示。真正的脑在你的电脑上：

```
笔（muse_qt) --HTTP--> 电脑上的桥 bridge.py（:18765）--> 你的 AI 网关（OpenAI 兼容）
                       电脑上的文件服务（:18766）<-- 笔来拿回复音频
```

- 识别开了两个通道：一个认中文，一个专门认韩语（跟读评分靠它）
- 想答案走你自己的网关和模型链，失败自动跌落下一个
- 朗读在电脑端合成（macOS 自带语音，语速用固定测试句校准到 0.8 倍）
- 教学格式由程序拼死，不靠模型临场发挥：原句 → 书里的译法 → 生词 → 读音提示 → 跟读
- 进度存档，重启不丢；还有一道电视噪音闸，背景电视声不会被当成跟读

## 一键设置

前提：一台 Mac（桥跑在 macOS 上，朗读用系统语音）、笔和电脑连同一个局域网、装好 `adb`（`brew install android-platform-tools`）。

**第一步，电脑端：**

```bash
git clone https://github.com/zardtoyou/pen-muse.git
cd pen-muse
bash install/mac-setup.sh
```

然后改 `~/pen-bridge/config.env` 里的 `PEN_GW`（你的网关地址）和 `PEN_MODELS`（模型链），再运行一次 `mac-setup.sh` 启动桥。

**第二步，进笔的门（实测定的办法）：**

笔真关机 → 按住电源键不放 → 插 USB → 进到主画面才松手。这样拿到的 adb 是 root（`adb shell id` 显示 `uid=0` 才算数）。无线 ADB（5555 端口）虽然不用授权，但系统给的 adbd 是受限版，shell 和传文件几乎全被挡，别在那条路上耗时间。

**第三步，笔端：**

```bash
bash install/pen-install.sh 192.168.1.23   # 参数是你电脑的局域网 IP
```

它会把笔端应用、韩文字体、待机图和开机接管脚本一次装好：开机停掉原厂界面、锁住唤醒、用守护进程看着应用。装好后对着笔叫一声「Muse」，它应机后说「开始」就上课。

**还原原厂（随时可拆）：**

```bash
bash install/restore-pen.sh
```

## 句库

`bridge/book/bank.sample.json` 是 3 句原创示例，装好就能试跑。想用一本书做教材，看 `bridge/book/BANK-FORMAT.md`：格式很简单，仓库里有抽取脚本。只放你自己拥有、自己学习的书的内容。

## 文件清单

| 路径 | 是什么 |
|---|---|
| `bridge/bridge.py` | 桥：识别双通道、模型链、朗读合成、教练逻辑 |
| `bridge/book/` | 句库格式说明、示例句库、抽取脚本 |
| `pen/muse_qt.cpp` | 笔端 Qt 应用源码 |
| `pen/muse_qt` | 预编译的笔端应用（aarch64，桥 IP 默认 192.168.1.100，安装脚本会改） |
| `pen/set-bridge-ip.py` | 把预编译应用里的桥 IP 换成你自己的 |
| `pen/muse_coach.init` | 开机接管脚本（START=99，procd 守护） |
| `pen/hangul.otf` | 韩文字体（笔自带字体没有韩文字形，不装会变方框） |
| `pen/shell.png`、`pen/alpaca.png` | 待机图占位图，换成你自己的图即可 |
| `pen/build_qt.sh` | 从源码交叉编译笔端应用的脚本（需要 aarch64 工具链） |
| `install/` | 一键安装与还原脚本 |

## 两代方案的教训（为什么最后长这样）

第一代是拦截原厂翻译 App 内部的调用层，借它的壳走自己的脑。实测能通，但翻了两次车：朗读那一步的接口对不上，App 每次试完就死；更伤的是重启一次，系统把启动链还原成原厂，整层消失。所以第二代索性自己写应用住进去，再加开机接管——借来的壳随时被收回，自己的应用重启最多停下，不会变回翻译。

## 诚实说明

- 安装脚本是从作者那台已经跑通的笔的部署步骤整理出来的，没有在一支空白的笔上从零重验过。动手前先确认你能用上面的办法拿到 root，还原命令先记好。
- 这是个人项目，不提供售后；改坏了用还原脚本回原厂，或者别动手。
- 本仓库不含任何书籍句库、不含任何账号密钥；网关和模型用你自己的。

## License

MIT
