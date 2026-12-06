# 排查手册

按顺序查：**设备节点 → 模块回话 → 卡在读 → 密钥全开 → 写入成功**。
每一层都有各自的表现，不要跳层猜。

## 一、设备节点

| 症状 | 原因 / 处理 |
|---|---|
| `ls /dev/cu.*` 只有 Bluetooth | USB 没枚举：换线（有的线只供电不传数据）、换 USB 口、确认转接头是数据转接 |
| 插上就出现节点，但程序报打不开 | 别用 `/dev/tty.*`（等 DCD 会卡），用 `/dev/cu.*`；或者别的进程正占着串口 |
| 拔插后节点名变了（`-10` → `-110`） | 正常。工具每次操作前重新 glob；要固定用 `NFC_DEVICE=...` |
| `ioreg` 里看不到 `067B:2303` | 转接板没被系统识别，纯硬件/线材问题 |

## 二、模块回话（GetFirmwareVersion）

`python3 tools/probe.py` 的三种结果：

| 结果 | 含义 | 处理 |
|---|---|---|
| `PN532 v1.6 (IC 0x32)` | 链路通、固件正常 | 继续查卡 |
| 完全没有回应 | 串口通了，模块沉默 | 见下面「模块沉默清单」 |
| 回一大堆 `FF` / 乱码 | PL2303 克隆片跑崩了 | 拔掉转接板停 3–5 秒再插；反复出现就换 FTDI |

### 模块沉默清单（按概率排序）

1. **DIP 开关不在 HSU**。两位都要 OFF。开关错了电源灯照亮、串口一字不回。
2. **TX/RX 没交叉**。红板丝印 `SDA = TX`、`SCL = RX`，很多人按 I²C 接反了。
3. **没共地**。GND 不接，其他三根都白搭。
4. **供电不足 / 电压不对**。红板自带 LDO，3.3V/5V 都能吃，但很差的 USB-TTL 带不动。
5. **唤醒姿势不对**：自写脚本先把 `55 55 …` 单独写出去再 sleep 再发命令 → 永远沉默。
   必须和第一条命令同一个 `write()`（本项目的 `pn532.py` 已经这么做了）。

> 排查顺序上有一条经验：**在证明唤醒帧没问题之前，不要重启电脑、不要重装驱动**。
> 重启改变不了帧序，只会浪费时间。曾经因为这条误判过一次「转接板坏了」。

## 三、卡在读

| 症状 | 原因 / 处理 |
|---|---|
| 一次扫描 `card: None` | 不等于空场：薄卡会掉线。工具已自动轮询 8 次；仍无卡就把卡**平放贴紧**线圈 |
| mfoc: `ERROR: Tag has been removed` | 卡离开了感应区，不是密钥问题。别反复重跑，先把卡放好 |
| 扫到 `SAK 0x20` | CPU 卡/银行卡，PN532 打不开，到此为止 |
| 125 kHz ID 卡 | 频段不对，PN532 物理上读不到 |

## 四、密钥

| 症状 | 原因 / 处理 |
|---|---|
| mfoc 退出码 0 但没有 `Block` 行 | mfoc 遇到第一个错误就中止了，但仍然写了空 dump。重试一次；判断只看块数 |
| 只有前 8 个扇区能开 | 混合密钥卡，正常。mfoc 会用已知密钥继续嵌套攻击后面的扇区 |
| 覆盖 60/64 块 | 部分成功。缺的块先重跑一次；还不行再考虑 mfcuk（要 `NFC_ALLOW_MFCUK=1`，见下一行） |
| 一个扇区都开不了 | 才轮到 mfcuk（DarkSide）。它在 PN532 HSU 上可能卡进 `NP_ACTIVATE_FIELD` 无限循环，所以**默认不跑**：要试就在启动前 `NFC_ALLOW_MFCUK=1`（源码：`NFC_ALLOW_MFCUK=1 python3 app.py`；App：先 `launchctl setenv NFC_ALLOW_MFCUK 1` 再打开） |
| 默认密钥表全失败但 SAK 是 0x08 | 可能是 MIFARE Plus SL2/SL3，攻不进，直接放弃 |

自己写脚本时的一条：**不要手工拿 20 个密钥 × 16 扇区去试**。PN532 每次错密钥会卡满
1 秒超时，合计十几分钟无声等待。试一次默认密钥，然后交给 mfoc。

## 五、写卡 / 抹卡（`nfckeys`）

写卡和格式化都走 `nfckeys`（不是 nfc-mfclassic）。界面上看到的是这些行：

| 日志 | 含义 / 处理 |
|---|---|
| `写卡不完整：这些扇区的密钥试不出来：3,7` | 目标卡那个扇区的密钥和 dump 里的不同（被改过钥）。先用「已知密钥」把目标卡读一遍，确认真实密钥再写 |
| `写卡不完整：…这些扇区认证过了但写不进去（写保护 / ACL 不允许）：3` | 认证成功但 ACL 禁止写，或那张卡不是可写的 M1；此时卡是半残的，工具会停下不继续 |
| `写卡不完整：…写失败的块：21,22` | 个别块写不进去，同上：先点「读取」看清现状，再决定要不要重写 |
| `没写进去的块：4,5,…` | 回读比对结果：这些块和 dump 不一致。块号除以 4（4K 卡前 32 块）就是扇区 |
| `UID 没写进去：这张不是魔术卡（普通卡 block 0 只读）…` | 数据写对了但 UID 复制不了。门禁若校验 UID 就刷不开，得换 CUID/FUID 魔术卡 |
| `数据校验（不含块 0 和尾块）：不一致` | 有差异，看上面「没写进去的块」；卡中途移动过就重写一次 |
| `回读校验失败：…` | 是**回读这一步**没跑通（读卡器没响应 / 卡离开线圈），不代表数据错。放好卡再点一次写入 |
| `抹除 12/16 个扇区` + `密钥试不出来的扇区：…` | 格式化只抹掉能认证的扇区；剩下的先拿到密钥再抹 |
| 写成功但刷不开门 | ① 原卡 UID 没复制进去（普通卡）；② 只写了数据区、密钥区没写对（原卡用 Key B，克隆卡只有 Key A）；③ 门禁还校验了记录/计数器块 |

（`nfckeys` 的原始输出 `WRT 3 NOAUTH` / `FMT 3 WRITEF` / `BLOCKFAIL 21` 不进界面日志，
想逐行看就翻 `~/Library/Application Support/门禁卡工具/tmp/last_write.log`。）

尾块读出来 Key A 恒为 0 这件事工具已经处理了：写之前用 Key B 补 Key A（Key B 也是 0 就补
`FFFFFFFFFFFF`），见 [how-it-works](how-it-works.md) §4。所以「Key A 全 0」不会是这一版的问题。

## 六、软件 / 界面

| 症状 | 原因 / 处理 |
|---|---|
| 双击 .app 没反应 | 换过二进制后 ad-hoc 签名失效：`codesign --force --deep --sign - <app>`，或重新跑 `scripts/build_app.sh` |
| App 里点「读取」报「mfoc 未找到」 | `app.py` 没找到包内二进制。正常布局是 `Contents/Resources/app/app.py` + `Contents/Resources/bin/mfoc`，`BIN` 要能从代码目录回退到上一层的 `bin/`。`bash scripts/make_dmg.sh` 打包时会直接验这条路径，不过就拒绝出 dmg；自己改过包的话按这个布局对回去 |
| 窗口不能拖动 | 标题栏隐藏后没有可拖区域。本仓库的 `NFCWindow.swift` 已开 `isMovableByWindowBackground` |
| 点按钮没反应 | 检查后端 `GET /api/job` 是否 `id 0, state idle`（说明请求没发出去，是前端问题）；WKWebView 默认不支持 `alert/confirm`，本仓库已在 AppDelegate 里实现 |
| 关窗后端口还被占 | 关窗会 POST `/api/quit` 退出后端；如果残留，`ps -eo pid,command \| grep "[a]pp.py"` 后按 PID kill |
| 界面一直「设备未连接」 | 先跑 `tools/probe.py` 确认硬件，再看 App 里选的串口（`NFC_DEVICE`） |
| 端口冲突 | 删掉 `.port` 再启动：源码跑是仓库根目录的 `.port`，App 里是 `~/Library/Application Support/门禁卡工具/.port`。端口本身是动态分配的 |

## 七、首次打开被拦（「Apple 无法验证…」只有「完成 / 移到废纸篓」）

不是中毒，也不是包坏了：dmg 是 ad-hoc 签名（`codesign -s -`），没有 Apple 开发者证书、无法公证，
macOS 对「从网上下载 + 未公证」的 App 一律拦。**macOS 15（Sequoia）起「右键 → 打开」的绕过方式
已被取消**，所以弹窗只剩「完成」和「移到废纸篓」两个按钮，很多人以为装不了。

放行（做一次就够，三选一）：

1. 点「完成」不影响什么 → 「系统设置」→「隐私与安全性」→ 滚到最下面「安全性」→ 点「仍要打开」→
   指纹 / 密码 → 再双击 App → 弹窗点「打开」
2. 终端一条命令（等价）：
   ```bash
   xattr -dr com.apple.quarantine /Applications/门禁卡工具.app
   ```
3. 换下载方式：浏览器下载会打上 `com.apple.quarantine`，`curl` 不会——
   `curl -LO <dmg 直链>`，挂载、拖进「应用程序」，双击即开

| 症状 | 原因 / 处理 |
|---|---|
| 弹窗只有「完成 / 移到废纸篓」，没有「打开」 | macOS 15+ 的正常拦截，走上面对 1 / 2 |
| 提示「已损坏，应移到废纸篓」 | 包内签名被破坏（下载中断、拷贝不完整、被压缩工具改过）。重新下载；或本地重签 `codesign --force --deep --sign - <app>` |
| 用 `xattr` 后还是打不开 | 确认路径是 `/Applications/门禁卡工具.app`（不是 dmg 里的那份）；`xattr -l <app>` 应看不到 `com.apple.quarantine` |
| 公司电脑 / MDM 管控 | 企业策略会覆盖个人放行，需要管理员批准，或直接源码跑 `python3 app.py` |
| 想确认文件没被改过 | `codesign --verify --deep --strict -v <app>` 应输出 `valid on disk`；再和 Release 附言/构建日志里的 `shasum -a 256` 对一下 |

为什么不直接公证：Apple Developer Program 是付费（99 美元/年）账号，本仓库不挂靠任何证书，
所以 dmg 永远是 ad-hoc 签名。介意的话可以自己 `CODESIGN_ID=... NOTARY_PROFILE=... bash scripts/make_dmg.sh`。
