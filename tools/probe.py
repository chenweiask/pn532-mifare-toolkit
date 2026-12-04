#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""链路自检 + 快速找卡。

用法:
  python3 tools/probe.py              # 自动找串口
  python3 tools/probe.py /dev/cu.usbserial-110   # 指定串口
  NFC_DEVICE=/dev/cu.usbserial-110 python3 tools/probe.py

先证明「模块活了」再查「卡在不在」，两步分开报，避免把接线问题误判成卡片问题。
"""
import os, sys, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pn532  # noqa: E402


def main():
    dev = sys.argv[1] if len(sys.argv) > 1 else (os.environ.get('NFC_DEVICE') or pn532.find_device())
    if not dev:
        print('✗ 没找到 USB 串口设备。检查：读卡器是否插好 / 转接头是否只供电')
        return 2
    print('串口: %s' % dev)

    try:
        pn = pn532.PN532(dev)
    except Exception as e:
        print('✗ 打不开串口: %s' % e)
        return 2

    try:
        fw = pn.firmware()
        if not fw:
            print('✗ 模块没有回应 GetFirmwareVersion（串口通了但 PN532 不说话）')
            print('  1) 检查 PN532 上的 DIP 开关是否在 HSU（两位都 OFF）')
            print('  2) 检查 VCC/GND/TX/RX 是否接好且 TX-RX 交叉')
            print('  3) 红板丝印 SDA=TX、SCL=RX，别当 I2C 接')
            print('  4) 换个 USB 口 / 拔插一次转接头')
            return 1
        print('✓ 模块: %s' % fw)

        card = None
        for i in range(8):                     # 卡片会掉线，多试几次
            card = pn.list_passive()
            if card:
                break
            time.sleep(0.2)
        if not card:
            print('· 线圈上没有卡（已轮询 8 次）。把卡平放在线圈上再试。')
            return 0

        print('✓ 卡片: UID=%s  ATQA=%s  SAK=0x%02X  %s'
              % (card['uid'], card['atqa'], card['sak'], card['type']))
        sak = card['sak']
        if sak == 0x20:
            print('! 这是 ISO14443-4（CPU 卡/银行卡）：PN532 无法破解或复制，到此为止。')
        elif sak in (0x08, 0x18):
            print('· MIFARE Classic，可以读取/破解/复制（克隆需要 UID 可写的魔术卡）。')
        elif sak == 0x00:
            print('· Ultralight / NTAG：没有 Crypto1，本工具链不适用。')
        else:
            print('· 未知卡型，先试读；若所有密钥都失败即为 MIFARE Plus / CPU 卡。')
        return 0
    finally:
        pn.close()


if __name__ == '__main__':
    sys.exit(main())
