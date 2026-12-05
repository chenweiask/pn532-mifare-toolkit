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
- 导出 / 导入 dump，密钥表单独存成 `.json`（MIFARE 不会把密钥从卡上读出来，只能从攻击过程里抓；老 json 是 `[密钥, "A"]` 单把格式，界面读老文件时以 dump 尾块里的两把为准）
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

bash scripts/install_deps.sh      # brew 装 libnfc + mfcuk，源码编 mfoc 到 bin/
python3 tools/probe.py            # 应输出 PN532 v1.6 (IC 0x32) + 卡的 UID
python3 app.py                    # 起界面，浏览器自动打开
bash scripts/build_app.sh         # 或者打包成 .app 双击用
```

`install_deps.sh` 会做三件事：装 `libnfc`、装 `mfcuk`、从源码编译 `mfoc`
（Homebrew 不打包 mfoc）。不想跑脚本就手动：

```bash
brew install libnfc mfcuk && bash scripts/build_mfoc.sh
```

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
4. 读完后左边列出每个扇区的 Key A / Key B / 状态，点扇区看块内容。
5. 复制：把 CUID 魔术卡放上去，选一个 dump，点「写入」。写完自动读回逐块比对。

数据放在仓库目录下：`dumps/` 存 dump 和密钥 json，`tmp/` 存临时读卡结果。

## 平台

macOS 14 及以上（Apple Silicon / Intel 都行）。原生 `.app` 外壳用 WKWebView，
宿主机只需要系统自带的 Python 3 和 Xcode Command Line Tools。

## 兼容性与验证边界

**只有一种组合是实机验证过的**：PN532 V3 红板 + 山寨 PL2303 USB-TTL。
下表其余硬件是按协议和节点名推断的「理论可用」，没有上手试过。

| 场景 | 状态 |
|---|---|
| 换 CH340 / CP2102 / FTDI 转接板 | ⚠️ 理论可用（节点在探测列表内） |
| PN532 v1.5 或克隆固件 | ⚠️ 理论可用（不校验固件版本） |
| 模块 DIP 不在 HSU，或出厂预置成 I2C / 9600 | ❌ 不可用 |

为什么不写死设备名：串口节点每次操作重新 glob `/dev/cu.*`，子进程（mfoc / mfcuk /
nfc-list）通过 `LIBNFC_DEFAULT_DEVICE` 跟着当前节点走，插拔、换板子都不用改配置。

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
nfcblock.c          libnfc 的 C 辅助（按块读写）
scripts/            install_deps.sh / build_mfoc.sh / build_app.sh
tools/              probe.py（链路自检）/ linkcheck.py（串口诊断）/ gen_icon.py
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
