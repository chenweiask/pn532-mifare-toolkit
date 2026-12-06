# PN532 / MIFARE 门禁卡工具（macOS 原生 App）

用一块 25 块钱的 PN532 模块 + 一块 USB-TTL 转接板，在 Mac 上读取、破解、备份、复制
13.56 MHz 门禁卡（MIFARE Classic 1K/4K）。带原生窗口界面，双击即用，不需要装任何第三方驱动。

[English](README.en.md) · [硬件接线](docs/hardware.md) · [驱动说明](docs/macos-driver.md) ·
[原理](docs/how-it-works.md) · [排查手册](docs/troubleshooting.md)

![界面](docs/screenshot.png)

## 能做什么

- 识别卡片：UID / ATQA / SAK / 卡型，并当场判断「这张卡能不能搞」
- 读卡与破解：默认密钥表 + 嵌套攻击，支持混合密钥卡（前 8 扇区出厂密钥、后面厂商密钥）
- 界面里逐扇区列出 **Key A 和 Key B 两把密钥**（mfoc 每个扇区先攻 A 再攻 B，都拿到就都填上），点一下复制，另有「复制密钥表」导出整张卡的扇区→A/B 对照
- 十六进制查看器看块内容
- 把 dump 写到 **CUID/FUID 魔术卡**（连 block 0 的 UID 一起写），写完自动读回比对
- 导出 dump（「保存为 dump…」）/ 从 dump 文件写卡：一个 `.mfd` / `.dump` 文件就够（1024 / 4096 字节原始镜像，mfoc、nfc-mifare-classic 通用）。密钥不另存——读卡时 mfoc / nfckeys 会把解出来的 KeyA/KeyB 回填进扇区尾块，卡信息（UID / ATQA / SAK）本来就在块 0
- 保存 / 选择 dump 的文件对话框会记住上次用过的目录
- 打包成 `~/Applications/门禁卡工具.app`，原生 WKWebView 窗口 + 本地 Python 后端

## 硬件

| 部件 | 说明 |
|---|---|
| PN532 V3 模块（红板） | 13.56 MHz，板载天线，DIP 开关拨到 HSU（两位 OFF） |
| USB-TTL 转接板 | PL2303 / CH340 / CP2102 / FTDI 都行，**FTDI 最稳** |
| 杜邦线 ×4 | VCC / GND / TX / RX（TX-RX 交叉） |
| CUID 魔术卡（可选） | 要复制才需要；普通空白 M1 写不了 UID |

```
Mac ──USB──> USB-TTL(PL2303) ──VCC/GND/TX/RX──> PN532 红板 ──> 13.56MHz 线圈
                                 TX ↔ RX 交叉
```

完整接线图、采购清单和坑在 [docs/hardware.md](docs/hardware.md)。

## 快速开始（macOS）

```bash
git clone https://github.com/chenweiask/pn532-mifare-toolkit.git
cd pn532-mifare-toolkit

bash scripts/install_deps.sh      # brew 装 libnfc + mfcuk，源码编 mfoc / nfckeys 到 bin/
python3 tools/probe.py            # 应输出 PN532 v1.6 (IC 0x32) + 卡的 UID
python3 app.py                    # 起界面，浏览器自动打开
bash scripts/build_app.sh         # 或者打包成 .app 双击用
bash scripts/make_dmg.sh          # 打包成能发给别人的 dmg（见下一节）
```

`install_deps.sh` 会做四件事：装 `libnfc`、装 `mfcuk`、从源码编译 `mfoc`（Homebrew
不打包）、编译 `nfckeys`（用已知密钥读卡 / 写卡 / 格式化）。不想跑脚本就手动：

```bash
brew install libnfc mfcuk
bash scripts/build_mfoc.sh && bash scripts/build_nfckeys.sh
```

## 打包分发（DMG）

`bash scripts/make_dmg.sh` 生成 `dist/门禁卡工具-<版本>-<架构>.dmg`，拖进「应用程序」就能双击用。
不想自己打的话，直接下 [Releases](https://github.com/chenweiask/pn532-mifare-toolkit/releases)
里的 dmg（Apple Silicon）。
和 `build_app.sh` 的区别：`build_app.sh` 的 `.app` 只是个壳，跑的是**仓库里**那份 `app.py`，
换台机器、挪个路径就废了；`make_dmg.sh` 打的是自包含的包：

- `Contents/Resources/app/`：`app.py`、`pn532.py`、`static/index.html`（纯 stdlib，目标机只要有系统 Python 3）
- `Contents/Resources/bin/`：`mfoc`、`nfckeys`
- `Contents/Resources/lib/`：`libnfc` + `libusb` 的 dylib，`install_name_tool` 改成
  `@executable_path/../lib`、`@loader_path`，目标机**不用装 Homebrew / libnfc**
- 数据（`dumps/`、`tmp/`、`.port`、`.uistate.json`、`server.log`）写在
  `~/Library/Application Support/门禁卡工具/`，不往 app 包里写——所以直接从 dmg 里跑也行

脚本会自己验一遍再出 dmg：检查包内没有残留的 `/opt/homebrew` 依赖、真的跑一次 `mfoc --help`、
真起一次后端 ping `/`、并确认后端起得来时能定位到包里的 `mfoc` / `nfckeys`
（`app.py` 在 `Resources/app/`、二进制在 `Resources/bin/`，路径算错的话读卡会报「mfoc 未找到」），
任何一项不过就退出，不出 dmg。

```bash
APP_NAME="Card Tool" bash scripts/make_dmg.sh          # 换名字
APP_VERSION=1.2.0 bash scripts/make_dmg.sh             # 指定版本号
DMG_NAME=card-tool-1.2.0.dmg bash scripts/make_dmg.sh  # 只换 dmg 文件名
```

Release 里的资产是 ASCII 名（GitHub 会把中文吃掉）：`pn532-mifare-toolkit-<版本>-arm64.dmg`。

推 `v*` tag 会触发 `.github/workflows/release.yml`：在 macos-latest（Apple Silicon）上打一个
dmg，自动附到 GitHub Release；`Actions → release → Run workflow` 也能手动出一版，只当构建产物
不发版。Intel 机器上直接跑 `bash scripts/make_dmg.sh` 就是 x86_64 版本。

**签名**：默认 ad-hoc 签名（`codesign -s -`），自己打包自己用没问题；别人从网上下载的 dmg，
第一次打开会被 Gatekeeper 挡下，弹「Apple 无法验证…」并且**只有「完成」和「移到废纸篓」**。
这是没做公证的正常现象，不是中毒。macOS 15 起「右键 → 打开」这条老路已经取消，得走系统设置：

1. 点「完成」（千万别点「移到废纸篓」）
2. 「系统设置」→「隐私与安全性」，滚到最下面「安全性」
3. 那里写着「"门禁卡工具" 已被阻止…」，点「仍要打开」，输指纹 / 密码
4. 再双击 App，弹窗里点「打开」，之后就不再问了

不想点这些就直接抹掉隔离标记（等价效果）：

```bash
xattr -dr com.apple.quarantine /Applications/门禁卡工具.app
```

或者干脆别用浏览器下：**浏览器**会给下载的文件打上 `com.apple.quarantine`，`curl` 不会——
`curl -LO <release 里 dmg 的直链>`，挂载后拖进「应用程序」，双击即开，一次都不弹。
（打出来的 dmg 里也附了一份「首次打开说明.txt」。）

要彻底免警告得有 Apple 开发者证书（付费）并公证：

```bash
CODESIGN_ID="Developer ID Application: 你的名字 (TEAMID)" \
NOTARY_PROFILE=notary-profile-name bash scripts/make_dmg.sh
```

**架构**：dmg 里的 `mfoc`/`libnfc` 是打包这台机器的架构（Apple Silicon 出 arm64）。
要给 Intel Mac 用，就在 Intel Mac（或 `arch -x86_64` + Intel Homebrew）上跑一遍同样的脚本。

**授权**：本仓库是 MIT，但打进去的 `mfoc` 是 GPL-2.0、`libnfc` 是 LGPL-2.1。
自己用或团队内部发无所谓；公开发这个 dmg 时，按 GPL 附上 mfoc 的源码或获取方式
（`scripts/build_mfoc.sh` 里就是上游地址）。

## 进度条和日志怎么分工

两处信息颗粒度不同：

- **进度条下方**只显示当前大类——检查读卡器 / 找卡 / 破解密钥 / 写卡 / 回读校验。
- **运行日志**保留细节，并按 `【阶段】` 分段；mfoc、libnfc 的逐块输出和整条命令行不再进日志，
  只留关键行（错误、重试、完成），单行超过 110 字符会截断。

mfoc 中段没有细粒度事件，所以**百分比是估算**：后端按同类卡的历史实测耗时拟合一条饱和曲线，
每 0.5 秒推进一次、单步不超过 2%；写卡、回读校验这些阶段则是真实进度。

## 用法

1. 插好读卡器，双击 App。右上角显示「设备已连接」+ 固件版本。
2. 把卡平放在线圈上，点「扫描」——显示 UID / SAK 之后才继续。
3. 点「读取并破解」。默认密钥表先过一遍，失败再走嵌套攻击；进度和日志实时刷。
   全都攻不进时才轮到 mfcuk（DarkSide）——它在 PN532 HSU 上容易卡进
   `NP_ACTIVATE_FIELD` 死循环，所以**默认关闭**，要试就 `NFC_ALLOW_MFCUK=1 python3 app.py`
   （或者 `launchctl setenv NFC_ALLOW_MFCUK 1` 后再开 App）启动。
4. 读完后左边列出每个扇区的 Key A / Key B / 状态，点扇区看块内容。
5. 复制：把 CUID 魔术卡放上去，选一个 dump，点「写入」。写完自动读回逐块比对。

数据放在仓库目录下：`dumps/` 存 dump（一个文件一份），`tmp/` 存临时读卡结果。保存 / 选择 dump 的对话框会记住上次用过的目录。

## 平台

macOS 14 及以上（Apple Silicon / Intel 都行）。原生 `.app` 外壳用 WKWebView，
宿主机只需要系统自带的 Python 3 和 Xcode Command Line Tools（dmg 版把 libnfc、mfoc
都打进去了，但 Python 3 用的是系统那份——没装命令行工具时启动器会提示并帮你拉起安装）。

## 安卓 / iOS？

没做，短期内也不打算做。卡点不在界面（`static/index.html` 塞进 WebView 就能用），而在设备访问层：

- 非 root 的安卓应用拿不到 `/dev/ttyUSBx`，USB-TTL 只能走 `usb-serial-for-android`，libnfc 的
  `pn532_uart`（termios）直接不可用。于是 `mfoc` 要么用 NDK 重编并给 libnfc 写一个「USB fd 后端」，
  要么照着它重写一遍 Crypto1 认证/攻击层——后者在这里已经踩过坑（见下一节）。
- 换用手机自带 NFC（`android.nfc.tech.MifareClassic`）可以省掉 dongle，但不少机型的 NFC 芯片
  根本不支持 MIFARE Classic，而且 nested / darkside 攻击得靠认证超时差异去推密钥，比 mfoc 慢、更吃机型。
- 两条路都是「重写设备层 + 重写业务层」：dongle 路线 5–8 周，手机 NFC 路线 4–6 周（含逐机型验证），
  维护成本远高于现在这套 macOS 版。

只想在手机上读写 / 格式化**已经有密钥**的卡，用开源的 MIFARE Classic Tool（MCT）就够，不用 root；
遇到不认识密钥的卡还是回到 mac 上用这个工具破一次最省事。

## 兼容性与验证边界

**只有一种组合是实机验证过的**：PN532 V3 红板 + 山寨 PL2303 USB-TTL。
下表其余硬件是按协议和节点名推断的「理论可用」，没有上手试过。

| 场景 | 状态 |
|---|---|
| 换 CH340 / CP2102 / FTDI 转接板 | ⚠️ 理论可用（节点在探测列表内） |
| PN532 v1.5 或克隆固件 | ⚠️ 理论可用（不校验固件版本） |
| 模块 DIP 不在 HSU，或出厂预置成 I2C / 9600 | ❌ 不可用 |

为什么不写死设备名：串口节点每次操作重新 glob `/dev/cu.*`，子进程（mfoc / nfckeys，
以及传了 `NFC_ALLOW_MFCUK=1` 时的 mfcuk）通过 `LIBNFC_DEFAULT_DEVICE` 跟着当前节点走，
插拔、换板子都不用改配置。

已知会出问题的地方：

- 不同批次的板子把 UART 标成 `SDA/SCL`、`TXD/RXD`、`TX/RX` 都有，按「模块 TX → 转接板 RX」接，别照字面。
- 山寨 PL2303 连续大量读写后可能开始吐 `FF`／乱码，拔插等待 3–5 秒；仍复现就换 FTDI。
- 两套设备同时插着时会取排序第一个，不一定是想要的那个，用 `NFC_DEVICE=/dev/cu.usbserial-110` 指定。

## 为什么自己写驱动

`pn532.py` 是纯标准库的 PN532 HSU 帧实现（不依赖 pyserial/libnfc），只负责
**设备自检、找卡、识卡**这几件轻活；真正的认证/读块/写块交给 libnfc + mfoc。
原因很实在：PN532 的 `InDataExchange` 在这些模块上做 MIFARE 认证会静默失败，
手搓 Crypto1 认证层只会得到「逻辑正确但永远不通」的代码。细节和两个致命坑
（HSU 唤醒必须和第一条命令同一个 write、SAMConfiguration 必须先发）在
[docs/how-it-works.md](docs/how-it-works.md)。

## 做不到的

| 卡型 | 结果 |
|---|---|
| MIFARE Classic 1K (SAK 0x08) / 4K (0x18) | 可以读、破解、复制 |
| Ultralight / NTAG (SAK 0x00) | 没有 Crypto1，本工具不适用 |
| CPU 卡 / 银行卡 / 部分新版门禁卡 (SAK 0x20) | PN532 打不开，做不到 |
| 125 kHz ID 卡（EM4100/T5577） | 频段不同，PN532 读不到 |

另外：有些门禁系统校验 UID，普通空白卡写不进 block 0，必须用 CUID/FUID 魔术卡。
买卡之前先确认这一点，别买错了。

## 目录

```
app.py              本地 HTTP 后端（stdlib ThreadingHTTPServer，只监听 127.0.0.1）
pn532.py            PN532 HSU 帧协议 + MIFARE 读块辅助（纯 stdlib，POSIX）
static/index.html   单文件前端（深色主题，扇区表 + hex 查看器 + 实时日志）
NFCWindow.swift     原生 WKWebView 窗口（~90 行，不依赖 Chrome）
nfckeys.c           用已知密钥读 / 写 / 格式化卡（libnfc，不做破解；dmg 里带的就是它）
scripts/            install_deps.sh / build_mfoc.sh / build_nfckeys.sh / build_app.sh / make_dmg.sh
tools/              probe.py（链路自检）/ linkcheck.py（串口诊断）/ gen_icon.py / screenshot.py（重生成 README 截图）
docs/               接线、驱动、原理、排查
```

## 合法使用

**只用于你自己拥有或已获授权管理的卡片。** 复制别人的门禁卡、破解不属于你的系统，
在大多数国家和地区都是违法的，本仓库不为此承担任何责任。

仓库里不含任何真实卡片数据、密钥或 dump。门禁卡的扇区密钥属于具体物业系统，
不要提交到公开仓库。

## 致谢

- [libnfc](https://github.com/nfc-tools/libnfc) — MIFARE 认证与块读写
- [mfoc](https://github.com/nfc-tools/mfoc) — 嵌套攻击与密钥恢复
- [mfcuk](https://github.com/nfc-tools/mfcuk) — DarkSide 兜底攻击

## License

MIT
