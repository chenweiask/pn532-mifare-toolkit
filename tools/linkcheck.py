#!/usr/bin/env python3
"""PN532 <-> PL2303 链路诊断。
用法:
  python3 linkcheck.py            # 探模块（wakeup + GetFirmwareVersion，多波特率）
  python3 linkcheck.py loop       # 回环测试（需把 PL2303 的 TX 和 RX 短接）
"""
import os, sys, time, select, termios, glob

DEV_PATS = ['/dev/cu.usbserial*', '/dev/cu.PL2303*', '/dev/cu.wchusbserial*',
            '/dev/cu.usbmodem*', '/dev/ttyUSB*', '/dev/ttyACM*']

def find_device():
    out = []
    for p in DEV_PATS:
        for c in glob.glob(p):
            if c not in out and 'Bluetooth' not in c and 'debug-console' not in c:
                out.append(c)
    return sorted(out)[0] if out else None

BAUDS = [(termios.B115200, 115200), (termios.B57600, 57600),
         (termios.B38400, 38400), (termios.B9600, 9600)]

WAKE = b'\x55' * 10 + b'\x00' * 10
GET_FW = bytes.fromhex('0000ff02fed4022a00')   # preamble, start, len=2, TFI, cmd 0x02, DCS, postamble


def open_port(dev, baud):
    fd = os.open(dev, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    a = termios.tcgetattr(fd)
    a[0] = 0; a[1] = 0
    a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
    a[3] = 0
    a[4] = a[5] = baud
    a[6][termios.VMIN] = 0; a[6][termios.VTIME] = 0
    termios.tcsetattr(fd, termios.TCSANOW, a)
    termios.tcflush(fd, termios.TCIOFLUSH)
    return fd


def read_for(fd, secs):
    buf = b''
    end = time.time() + secs
    while time.time() < end:
        if select.select([fd], [], [], 0.1)[0]:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
    return buf


def probe(dev):
    print(f'设备: {dev}')
    for b, rate in BAUDS:
        fd = open_port(dev, b)
        try:
            os.write(fd, WAKE + GET_FW)
            r = read_for(fd, 1.0)
        finally:
            os.close(fd)
        print(f'  {rate:>6} baud -> 收到 {len(r)} 字节  {r[:32].hex()}')
        if r:
            if b'\xd5\x03' in r:
                i = r.index(b'\xd5\x03')
                ic, ver, rev, sup = r[i+2:i+6]
                print(f'  ✅ PN532 有回应: IC=0x{ic:02x} Ver={ver}.{rev} 支持=0x{sup:02x}')
            else:
                print('  ⚠️ 收到字节但不是 PN532 应答帧（多为波特率/接线/干扰问题）')
            return True
    print('  ❌ 所有波特率都没有任何字节返回')
    return False


def loop(dev):
    print(f'设备: {dev}  [回环模式：TX 与 RX 必须已短接]')
    fd = open_port(dev, termios.B115200)
    try:
        payload = bytes(range(0x41, 0x51))   # ABCDEFGHIJKLMNOP
        time.sleep(0.1)
        os.write(fd, payload)
        r = read_for(fd, 1.0)
    finally:
        os.close(fd)
    print(f'  发送 {len(payload)} 字节, 收到 {len(r)} 字节: {r.hex()}')
    if r == payload:
        print('  ✅ 适配器收发正常 -> 问题在 PN532 侧（拨码开关/接线/模块）')
        return True
    if r:
        print('  ⚠️ 收到但不一致 -> 波特率或电平问题')
    else:
        print('  ❌ 零回读 -> 适配器 TX 或 RX 通道有问题（或短接没接触上）')
    return False


if __name__ == '__main__':
    d = find_device()
    if not d:
        print('没有找到 USB 串口设备')
        sys.exit(2)
    ok = loop(d) if 'loop' in sys.argv else probe(d)
    sys.exit(0 if ok else 1)
