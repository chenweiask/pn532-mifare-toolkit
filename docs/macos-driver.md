# 驱动说明（macOS / Linux / Windows）

结论先说：**这套硬件在 macOS 上不需要安装任何第三方驱动**，在 Linux 上也不需要
（内核自带），只有 Windows 需要一个常见串口驱动。仓库里没有、也不应该有自研内核驱动。

## macOS：系统自带 DriverKit 串口驱动

macOS 14 起（含 15/26）系统内置 `com.apple.DriverKit-AppleUSBPLCOM`，这是 Apple 用
DriverKit 写的 PL2303 驱动，跑在用户态。它**不校验芯片真伪**，所以淘宝上几块钱的
PL2303 山寨片、克隆片一样能绑定成功。

插入后直接查：

```bash
# 1. 看 USB 设备有没有枚举（067B:2303 = PL2303，1A86:7523 = CH340）
ioreg -p IOUSB -l | grep -E "USB Product Name|idVendor|idProduct"

# 2. 看设备节点
ls /dev/cu.*

# 3. 确认是 Apple 的驱动在管它
ioreg -r -c IOUSBHostDevice -n "USB-Serial Controller" -l | grep -i plcom
```

能看到 `/dev/cu.usbserial-XXXX` 就说明驱动这一层已经通了，剩下的是接线和模块。

### 三条容易吃亏的规矩

1. **不要装 App Store 上的「PL2303 Serial」之类驱动包**。那是给老系统（10.x–13）用的
   内核扩展，在 14+ 上只会添麻烦：签名弹窗、系统扩展授权、重启。系统自带的够用。
2. **用 `/dev/cu.*`，不要用 `/dev/tty.*`**。`tty` 节点会等载波检测（DCD），
   打开后会卡住；`cu` 是「call unit」，专给这类串口设备用。
3. **不要写死设备名**。后缀编码了 USB 端口位置，换个 USB 口或拔插一次就变：
   `cu.usbserial-10` → `cu.usbserial-110`。本工具的 `pn532.find_device()` 每次操作前
   重新 glob，就是为了避免「拔插一次就提示设备未连接」。
   需要固定时用 `NFC_DEVICE=/dev/cu.usbserial-110`。

### 关于「山寨 PL2303」

PL2303 克隆片在这套系统上能跑，但**硬件质量差**：连续几轮 mfoc 读写后容易进入
一种状态——串口还能打开，但回一堆 `FF` 垃圾字节，PN532 连 GetFirmwareVersion 都不答。
这不是软件能修的，拔掉转接板停几秒再插上就好。

如果反复出现，换 **FTDI FT232**（Apple 也自带驱动，`/dev/cu.usbserial-*`），
或者 CH340（`/dev/cu.wchusbserial*`）/ CP2102（`/dev/cu.SLAB_USBtoUART*`）。
本工具三个都认。

## Linux

内核自带 `pl2303` / `ch341` / `ftdi_sio` / `cp210x` 驱动，插上就是 `/dev/ttyUSB0`。
唯一要处理的是权限：

```bash
sudo usermod -aG dialout "$USER"   # 重新登录生效
# 或者临时：sudo chmod 666 /dev/ttyUSB0
```

装依赖：`bash scripts/install_deps.sh`（Debian/Ubuntu 走 apt）。

界面部分：`app.py` 在 Linux 上也能跑（浏览器打开 http://127.0.0.1:PORT），
但「另存为 / 导入文件」用的是 macOS 的 `osascript` 对话框，Linux 上会提示不可用——
直接把文件放进 `dumps/` 目录即可。`.app` 打包脚本是 macOS 专用的。

## Windows

本工具**不支持 Windows**：`pn532.py` 基于 termios，`app.py` 的对话框用 osascript，
两者都是 POSIX 的。Windows 上如果只想用 libnfc 那部分，需要自己按
`pn532_uart:COM3:115200` 配 libnfc，并且装 PL2303/CH340 的官方驱动。

顺带一提：淘宝卖家给的「上位机」Windows 程序通常就是个 libnfc GUI
（文件夹里能找到 `nfc-list.exe`、`mfoc.exe`、`libnfc.dll`），
认出来之后就没必要再用了，直接用本仓库的原生实现。
