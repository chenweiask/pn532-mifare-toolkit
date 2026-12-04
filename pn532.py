#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PN532 HSU (UART) driver + MIFARE Classic helpers, Python stdlib only.

Speaks the PN532 HSU frame protocol directly over a USB-TTL adapter, so no
libnfc / pyserial / compiled extension is needed to talk to the module.

POSIX only (macOS + Linux): it uses termios. Windows is not supported.
"""
import os, time, select, termios

# Set NFC_DEVICE=/dev/ttyUSB0 to skip auto-detection.
DEFAULT_DEV = os.environ.get('NFC_DEVICE') or None


def find_device():
    """Return the first plausible USB-serial device node, or None.

    macOS exposes adapters as /dev/cu.*, Linux as /dev/ttyUSB* or /dev/ttyACM*.
    Never hardcode the node name: it changes after a replug.
    """
    import glob
    pats = ['/dev/cu.usbserial*', '/dev/cu.PL2303*', '/dev/cu.wchusbserial*',
            '/dev/cu.SLAB_USBtoUART*', '/dev/cu.usbmodem*',
            '/dev/ttyUSB*', '/dev/ttyACM*']
    out = []
    for p in pats:
        for c in glob.glob(p):
            if c not in out and 'Bluetooth' not in c and 'debug-console' not in c:
                out.append(c)
    return sorted(out)[0] if out else None
BAUD_MAP = {9600: termios.B9600, 19200: termios.B19200, 38400: termios.B38400,
            57600: termios.B57600, 115200: termios.B115200, 230400: termios.B230400}

COMMON_KEYS = [
    b'\xff\xff\xff\xff\xff\xff',
    bytes.fromhex('A0A1A2A3A4A5'), bytes.fromhex('D3F7D3F7D3F7'),
    b'\x00\x00\x00\x00\x00\x00', bytes.fromhex('B0B1B2B3B4B5'),
    bytes.fromhex('4D3A99C351DD'), bytes.fromhex('1A982C7E459A'),
    bytes.fromhex('AABBCCDDEEFF'), bytes.fromhex('714C5C886E97'),
    bytes.fromhex('587EE5F9350F'), bytes.fromhex('A0478CC39091'),
    bytes.fromhex('533CB6C723F6'), bytes.fromhex('8FD0A4F256E9'),
    bytes.fromhex('0000014B5C31'), bytes.fromhex('B578F38A5C61'),
    bytes.fromhex('96A301BCE267'), bytes.fromhex('5C8FF9990DA2'),
    bytes.fromhex('75CCB59C9BED'), bytes.fromhex('D01AFEEB890A'),
    bytes.fromhex('4B791BEA7BCC'),
]

STATUS = {0x00: 'OK', 0x01: '超时（卡不在感应区？）', 0x02: 'CRC 错误', 0x03: '奇偶校验错误',
          0x04: '位计数错误', 0x05: '帧错误', 0x06: '冲突', 0x07: '缓冲区太小',
          0x08: '字节不完整', 0x09: '长度错误', 0x0A: '协议错误', 0x0B: '重试过多',
          0x0C: '不允许', 0x0D: '不接受', 0x0E: '状态错误', 0x0F: '认证失败（密钥错误）',
          0x10: 'NAD 缺失', 0x11: '卡片移开'}


class PN532:
    def __init__(self, dev=None, baud=115200, verbose=False):
        dev = dev or DEFAULT_DEV or find_device()
        if not dev:
            raise RuntimeError('没有找到 USB 串口设备：读卡器没插好，或系统还没枚举出来'
                               '（可用 NFC_DEVICE=/dev/ttyUSB0 手动指定）')
        self.dev, self.verbose = dev, verbose
        self.fd = os.open(dev, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        a = termios.tcgetattr(self.fd)
        a[0] = 0
        a[1] = 0
        a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        a[3] = 0
        a[4] = a[5] = BAUD_MAP[baud]
        a[6][termios.VMIN] = 0
        a[6][termios.VTIME] = 0
        termios.tcsetattr(self.fd, termios.TCSANOW, a)
        termios.tcflush(self.fd, termios.TCIOFLUSH)
        time.sleep(0.3)
        self._drain()
        # PN532 HSU 唤醒必须与第一条命令在同一次 write 中发出。
        # 分两次写（先 55.. 再命令）实测会让模块完全不回应。
        self._need_wake = True
        # 唤醒 + SAMConfiguration 合并发出；缺了这一步 InListPassiveTarget 会一直超时
        self.call(0x14, bytes([0x01, 0x14, 0x01]))

    def _drain(self):
        try:
            while select.select([self.fd], [], [], 0)[0]:
                os.read(self.fd, 4096)
        except OSError:
            pass

    def _frame(self, cmd, params=b''):
        body = bytes([0xD4, cmd]) + bytes(params)
        ln = len(body)
        return (b'\x00\x00\xff' + bytes([ln, (0x100 - ln) & 0xFF]) + body +
                bytes([(0x100 - (sum(body) & 0xFF)) & 0xFF, 0x00]))

    def _extract(self, buf):
        i = buf.find(b'\x00\x00\xff')
        if i < 0:
            return (max(0, len(buf) - 2), None)
        if i > 0:
            return i, None
        if len(buf) < 6:
            return None
        ln, lcs = buf[3], buf[4]
        if (ln + lcs) & 0xFF:
            return 1, None
        if ln == 0:
            return 6, None
        if len(buf) < 5 + ln + 2:
            return None
        body = buf[5:5 + ln]
        dcs = buf[5 + ln]
        if (sum(body) + dcs) & 0xFF or not body or body[0] != 0xD5:
            return 1, None
        return 5 + ln + 2, (body[1], body[2:])

    WAKE = b'\x55' * 10 + b'\x00' * 10

    def call(self, cmd, params=b'', timeout=2.0):
        data = self._frame(cmd, params)
        if self._need_wake:
            data = self.WAKE + data
            self._need_wake = False
        os.write(self.fd, data)
        buf, end = b'', time.time() + timeout
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], 0.05)
            if r:
                try:
                    buf += os.read(self.fd, 512)
                except OSError:
                    break
            while buf:
                got = self._extract(buf)
                if got is None:
                    break
                n, frame = got
                if n == 0:
                    break
                buf = buf[n:]
                if frame and frame[0] == (cmd + 1):
                    return frame[1]
        return None

    def firmware(self):
        r = self.call(0x02)
        if not r or len(r) < 4:
            return None
        return 'PN532 v%d.%d (IC 0x%02x)' % (r[1], r[2], r[0])

    def list_passive(self, timeout=1.2):
        r = self.call(0x4A, bytes([0x01, 0x00]), timeout=timeout)
        if not r or len(r) < 7 or r[0] != 0x01:
            return None
        p = r[1:]
        if len(p) < 5:
            return None
        uidlen = p[4]
        uid = p[5:5 + uidlen]
        sak = p[3]
        return {'uid': uid.hex().upper(), 'atqa': p[1:3].hex().upper(),
                'sak': sak, 'type': card_type(sak)}

    def in_data_exchange(self, data, timeout=1.0):
        r = self.call(0x40, bytes([0x01]) + bytes(data), timeout=timeout)
        if not r or len(r) < 2:
            return None, None
        return r[1:-1], r[-1]

    def auth(self, block, key, keytype=0x60):
        _, st = self.in_data_exchange(bytes([keytype, block]) + key)
        return st == 0x00

    def read_block(self, block):
        payload, st = self.in_data_exchange(bytes([0x30, block]))
        if st != 0x00 or payload is None or len(payload) < 16:
            return None, st
        return bytes(payload[:16]), st

    def write_block(self, block, data):
        _, st = self.in_data_exchange(bytes([0xA2, block]) + bytes(data))
        return st

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


def card_type(sak):
    return {0x08: 'MIFARE Classic 1K', 0x18: 'MIFARE Classic 4K',
            0x09: 'MIFARE Mini', 0x00: 'Ultralight / NTAG',
            0x20: 'ISO 14443-4 (CPU 卡/银行卡)'}.get(sak, '未知 (SAK 0x%02X)' % sak)


def sectors_for(sak):
    """Return [(sector_no, [block numbers])] for MIFARE Classic."""
    if sak == 0x18:      # 4K: 32 sectors of 4 blocks + 8 sectors of 16 blocks
        out = [(s, [s * 4 + i for i in range(4)]) for s in range(32)]
        for i in range(8):
            base = 128 + i * 16
            out.append((32 + i, [base + j for j in range(16)]))
        return out
    return [(s, [s * 4 + i for i in range(4)]) for s in range(16)]


def dump_size(sak):
    return 4096 if sak == 0x18 else 1024


def read_card(dev=None, keys=None, log=None, baud=115200):
    """Scan + read every sector whose key is in `keys`."""
    keys = list(keys or []) + COMMON_KEYS
    pn = PN532(dev, baud)
    try:
        card = pn.list_passive()
        if not card:
            return None
        log = log or (lambda *a: None)
        log('检测到卡片 UID=%s  %s' % (card['uid'], card['type']))
        secs = sectors_for(card['sak'])
        size = dump_size(card['sak'])
        dump = bytearray(size)
        keys_found, unread = {}, []
        for sidx, (sno, blocks) in enumerate(secs):
            got = None
            for k in keys:
                for kt in (0x60, 0x61):
                    if pn.auth(blocks[0], k, kt):
                        got = (k, kt)
                        break
                if got:
                    break
            if not got:
                unread.append(sno)
                continue
            keys_found[sno] = got
            for b in blocks:
                if b * 16 + 16 > size:
                    continue
                data, st = pn.read_block(b)
                if data is None:
                    log('  扇区 %d 块 %d 读失败: %s' % (sno, b, STATUS.get(st, st)))
                    pn.auth(blocks[0], got[0], got[1])
                else:
                    dump[b * 16:b * 16 + 16] = data
            log('  扇区 %2d  Key%s=%s' % (sno, 'A' if got[1] == 0x60 else 'B', got[0].hex().upper()))
        return {'card': card, 'dump': bytes(dump), 'keys': keys_found, 'unread': unread}
    finally:
        pn.close()


def write_card(dev=None, data=b'', keys=None, log=None, write_block0=False, baud=115200):
    pn = PN532(dev, baud)
    log = log or (lambda *a: None)
    try:
        card = pn.list_passive()
        if not card:
            return {'ok': False, 'error': '未检测到卡片'}
        log('目标卡 UID=%s  %s' % (card['uid'], card['type']))
        secs = sectors_for(card['sak'])
        ok = fail = 0
        for sno, blocks in secs:
            key = keys.get(sno)
            if not key:
                log('  扇区 %d 没有密钥，跳过' % sno)
                fail += len(blocks)
                continue
            k, kt = key
            for b in blocks:
                if b == 0 and not write_block0:
                    continue
                if b * 16 + 16 > len(data):
                    continue
                if not pn.auth(blocks[0], k, kt):
                    log('  扇区 %d 重新认证失败' % sno)
                    fail += 1
                    continue
                st = pn.write_block(b, data[b * 16:b * 16 + 16])
                if st == 0x00:
                    ok += 1
                else:
                    fail += 1
                    log('  块 %d 写入失败: %s' % (b, STATUS.get(st, st)))
        return {'ok': True, 'written': ok, 'failed': fail, 'card': card}
    finally:
        pn.close()


def parse_keys_from_dump(dump):
    """Recover keys stored in sector trailers of an mfoc-style dump."""
    out = {}
    for sno, blocks in sectors_for(0x08 if len(dump) <= 1024 else 0x18):
        t = blocks[-1] * 16
        if t + 16 > len(dump):
            continue
        ka, kb = dump[t:t + 6], dump[t + 10:t + 16]
        if ka != b'\x00' * 6:
            out[sno] = (bytes(ka), 0x60)
        elif kb != b'\x00' * 6:
            out[sno] = (bytes(kb), 0x61)
    return out
