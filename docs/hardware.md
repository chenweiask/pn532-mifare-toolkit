# 硬件与接线 / Hardware & wiring

这套工具用的是最便宜的方案：一块 PN532 模块 + 一块 USB-TTL 转接小板，
总成本约 30–50 元。不需要专用读卡器。

## 采购清单 / Bill of materials

| 部件 | 说明 | 参考价 |
|---|---|---|
| PN532 NFC 模块 | 淘宝搜「PN532 V3 红板」，13.56 MHz，NXP PN532 芯片，板载天线。红板带 2 位 DIP 开关选择 HSU/I2C/SPI | ~25 元 |
| USB-TTL 转接小板 | PL2303 / CH340 / CP2102 / FTDI 均可。**优先 FTDI FT232**，PL2303 山寨片连续读写几次会挂（见排查文档） | ~8 元 |
| 杜邦线 ×4 | 母对母，接 VCC/GND/TX/RX | ~2 元 |
| USB-C 转 USB-A 转接头 | 仅 MacBook 需要（必须是数据转接，不能只供电） | ~15 元 |
| M1 魔术卡（可选） | 要复制门禁卡才需要：**必须是 CUID/FUID 可写 UID 的卡**，普通空白 M1 写不了 block 0 | ~3 元/张 |

不需要买：任何「门禁卡复制机」成品、专用驱动光盘、第三方驱动。

## 接线 / Wiring

```
   Mac                          USB-TTL 小板                PN532 红板
 ┌─────────┐                  ┌──────────────┐            ┌──────────────┐
 │  USB-A  ├──────────────────┤ USB-A 插头    │            │              │
 │  端口    │                  │              │            │   PN532 芯片 │
 └─────────┘                  │  PL2303 芯片  │            │   + 天线线圈  │
                              │              │            │              │
                              │  VCC ●───────┼────────────┼─● VCC  3.3V  │
                              │  GND ●───────┼────────────┼─● GND        │
                              │  TXD ●───────┼────────────┼─● RX   (SDA) │
                              │  RXD ●───────┼────────────┼─● TX   (SCL) │
                              └──────────────┘            └──────────────┘
```

| USB-TTL | PN532 红板丝印 | 说明 |
|---|---|---|
| VCC | VCC | 3.3V 或 5V 都行（红板自带稳压/LDO）；先试 3.3V |
| GND | GND | 必须共地，否则一切都不通 |
| TXD | **RX**（丝印 SDA） | **交叉**：转接板的 TX 接模块的 RX |
| RXD | **TX**（丝印 SCL） | **交叉**：转接板的 RX 接模块的 TX |

两个最容易踩的坑：

1. **红板丝印写的是 SDA / SCL，不是 TX / RX**。它把 UART 的 TX 标成 SDA、RX 标成 SCL，
   很容易被当成 I2C 接（I2C 是 SDA↔SDA、SCL↔SCL，正好接反）。按上表交叉接。
2. **PN532 的 DIP 开关必须在 HSU**。两位都拨到 OFF 才是 UART 模式。开关拨错时电源灯照常亮，
   但串口一个字节都不回，看起来像模块坏了。

## 上电顺序

1. 先把 4 根线接好，检查 VCC/GND 没有接反。
2. 再把 USB-TTL 插到电脑。模块电源灯（红色 LED）亮。
3. 电脑上出现串口设备节点：
   `ls /dev/cu.usbserial*`（PL2303）、`/dev/cu.wchusbserial*`（CH340）、`/dev/cu.SLAB_USBtoUART*`（CP2102）
4. `python3 tools/probe.py` 应该打印 `PN532 v1.6 (IC 0x32)`。

## 卡片与线圈

- 卡要**平放、贴紧**线圈（距离 < 2 cm）。斜着、悬空、中间隔一层厚卡套都可能掉线。
- 读卡中途 `Tag has been removed` 不是密钥问题，是卡离开感应区了。
- PN532 只处理 13.56 MHz：M1（Classic 1K/4K）、Ultralight/NTAG。
  **125 kHz 的 ID 卡（EM4100/T5577）它读不了**，那是另一套频段。
- 手机 NFC 贴着卡片会干扰（手机自己在发场），别把手机放线圈上。

## 换成独立读卡器行不行

行。任何 libnfc 支持的读卡器（ACR122U、PN532 USB 版等）都能用本工具的 libnfc 部分，
把 `LIBNFC_DEFAULT_DEVICE` 换成对应后端即可（例如 `acr122_usb`）。
只有 `pn532.py`（原生 HSU 驱动）和 App 的设备自检是绑 PN532 串口的。

## 适配与验证范围

**实机验证过的只有一种组合**：PN532 V3 红板 + 山寨 PL2303 USB-TTL（USB ID `067B:2303`）
+ Apple Silicon Mac。下表其余都是按协议和节点名推断的「理论可用」，没有上手试过。

| 场景 | 状态 | 依据 |
|---|---|---|
| 换 USB 口、拔插后节点改名、过 USB hub | 实测可用 | 每次操作重新 glob `/dev/cu.*` |
| 同一台 Mac 换一套同型 PN532 + PL2303 | 理论可用 | 协议一致，节点名同类 |
| 换另一台 Mac（Apple Silicon / Intel） | 理论可用 | 需重跑 `install_deps.sh` + `build_app.sh` |
| CH340 / CP2102 / FTDI 转接板 | 理论可用 | 节点 `wchusbserial*` / `SLAB_USBtoUART*` / `usbserial*` 都在探测列表 |
| PN532 v1.5、克隆固件、不同批次红板 | 理论可用 | 不校验固件版本，只显示 |
| DIP 不在 HSU，或出厂预置 I2C / 9600 | 不可用 | HSU 模式是前提；波特率需改 `baud=` |

两个实际注意点：

- **丝印不统一**：同一款红板不同批次把 UART 标成 `SDA/SCL`（早期常见）、`TXD/RXD`、
  `TX/RX` 都有。一律按「模块 TX → 转接板 RX，模块 RX → 转接板 TX」接，别照字面接。
- **两套设备同时插**：探测取排序后的第一个，不一定是想要的那个。
  用 `NFC_DEVICE=/dev/cu.usbserial-110`（或 `.app` 启动前 export）显式指定。
- **Intel Mac**：Homebrew 在 `/usr/local` 而不是 `/opt/homebrew`。`app.py` 两个前缀都会找，
  launcher 也把两个前缀写进 PATH，不需要手工改代码。
