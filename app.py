#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""门禁卡工具 - local backend (stdlib only)."""
import atexit, json, math, os, re, shutil, signal, subprocess, sys, threading, time, traceback
import socketserver
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pn532

# 仓库目录（可被 NFC_HOME 覆盖）：dumps/ tmp/ bin/ .port 都相对它
BASE = os.path.abspath(os.environ.get('NFC_HOME') or os.path.dirname(os.path.abspath(__file__)))
DUMPS = os.path.join(BASE, 'dumps')
BIN = os.path.join(BASE, 'bin')
DEV_OVERRIDE = os.environ.get('NFC_DEVICE')
HAS_OSASCRIPT = sys.platform == 'darwin'


def get_dev():
    if DEV_OVERRIDE:
        return DEV_OVERRIDE
    d = pn532.find_device()
    if not d:
        raise RuntimeError('没有找到 USB 串口设备：读卡器没插好，或系统还没枚举出来')
    return d
os.makedirs(DUMPS, exist_ok=True)

LOCK = threading.Lock()
JOB = {'id': 0, 'state': 'idle', 'log': [], 'progress': 0, 'phase': '',
       'result': None, 'error': None, 'cancel': False}
STATE = {'last_dump': None, 'last_keys': {}, 'last_card': None}
STATUS_CACHE = {'t': 0, 'fw': None}


def log(msg):
    line = time.strftime('%H:%M:%S  ') + str(msg)
    with LOCK:
        JOB['log'].append(line)
        if len(JOB['log']) > 800:
            del JOB['log'][:-800]
    print(line, flush=True)


def stage(name):
    """进度条下方只显示这一类粗粒度阶段，细节全在日志里。"""
    with LOCK:
        JOB['phase'] = name
    log('【%s】' % name)


def start_job(fn):
    with LOCK:
        if JOB['state'] == 'running':
            return False
        JOB.update({'id': JOB['id'] + 1, 'state': 'running', 'log': [], 'progress': 0,
                    'phase': '', 'result': None, 'error': None, 'cancel': False})
    threading.Thread(target=_run, args=(fn,), daemon=True).start()
    return True


def _run(fn):
    try:
        res = fn()
        with LOCK:
            JOB['result'] = res
            JOB['state'] = 'done'
            JOB['progress'] = 100
    except Exception as e:
        log('错误: %s' % e)
        traceback.print_exc()
        with LOCK:
            JOB['error'] = str(e)
            JOB['state'] = 'error'


def tool_env():
    env = dict(os.environ)
    extra = [os.path.join(os.sep, 'opt', 'homebrew', 'bin'), '/usr/local/bin']
    env['PATH'] = ':'.join([p for p in extra if os.path.isdir(p)] +
                           [env.get('PATH', '/usr/bin:/bin')])
    env['LIBNFC_DEFAULT_DEVICE'] = 'pn532_uart:%s:115200' % get_dev()
    env['TERM'] = 'dumb'
    return env


def _stats():
    try:
        with open(os.path.join(TMP, 'progress_stats.json')) as f:
            return json.load(f)
    except Exception:
        return {}


def _expected(key, default):
    """上次同类操作的实测耗时，用来校准估算曲线。"""
    v = _stats().get(key)
    return float(v) if v else float(default)


def _record(key, secs):
    st = _stats()
    old = st.get(key)
    st[key] = round(secs if old is None else old * 0.6 + secs * 0.4, 1)
    try:
        with open(os.path.join(TMP, 'progress_stats.json'), 'w') as f:
            json.dump(st, f)
    except OSError:
        pass


def advance(lo, hi, expected, poll=0.4):
    """外部命令执行期间把进度平滑推向 hi（不超过 hi-0.5）。

    mfoc 只在开始和结束各报一次，中段没有任何可用的细粒度信号，所以这一段是
    估算：按上次同类卡的实测耗时拟合一条饱和曲线，读得越久走得越慢，接近 hi 时
    收敛，避免停在某个数字上不动。
    """
    t0 = time.time()
    expected = max(3.0, float(expected))
    hi_cap = float(hi) - 0.5
    while JOB.get('state') == 'running':
        frac = 1.0 - math.exp(-(time.time() - t0) / (expected / 2.5))
        val = float(lo) + (hi_cap - float(lo)) * frac
        # 单步最多 +2%，避免曲线前段一下跳好几个百分点（观感上比卡住更糟）
        val = min(val, JOB['progress'] + 2.0, hi_cap)
        if val > JOB['progress']:
            JOB['progress'] = round(val, 1)
        if val >= hi_cap:
            break
        time.sleep(poll)


KEEP_HINTS = ('error', 'abort', 'fail', 'done', 'found', 'written', 'complete',
              'timeout', 'refused', 'denied')


def run_tool(cmd, timeout=1800):
    """跑外部工具。日志里只留关键行——整条命令和逐块输出对使用者没意义。"""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         env=tool_env(), bufsize=1, universal_newlines=True,
                         errors='replace')
    deadline = time.time() + timeout
    lines = []
    last, dup = None, 0
    for line in p.stdout:
        line = line.replace('\r', '\n').strip()
        if line:
            lines.append(line)
            if line == last:
                dup += 1
            else:
                dup, last = 0, line
            noisy = ('NP_ACTIVATE_FIELD' in line or 'error code=0x08' in line)
            keep = any(k in line.lower() for k in KEEP_HINTS)
            if keep and not (noisy and dup > 1) and dup <= 1:
                log('  ' + line[:110])
        if JOB.get('cancel'):
            p.kill()
            break
        if time.time() > deadline:
            p.kill()
            log('  (超时，已终止)')
            break
    p.wait()
    return p.returncode, lines


def find_key_for_any(keys_map):
    for s, (k, kt) in sorted(keys_map.items()):
        return k.hex().upper()
    return None


BLOCK_RE = re.compile(r'^Block\s+(\d+),\s*type\s+([AB]),\s*key\s+([0-9a-fA-F]+)')


# Homebrew 前缀：Apple Silicon 在 /opt/homebrew，Intel 在 /usr/local。
# .app 由 Finder 启动时 PATH 只有 /usr/bin:/bin:/usr/sbin:/sbin，所以这里主动补齐，
# 否则 Intel 机器上会用 which() 找不到 nfc-list / nfc-mfclassic。
BREW_BINS = [os.path.join(p, 'bin') for p in ('/opt/homebrew', '/usr/local')
             if os.path.isdir(os.path.join(p, 'bin'))]
if BREW_BINS:
    os.environ['PATH'] = os.pathsep.join(BREW_BINS + [os.environ.get('PATH', '')])


def _tool(name, *cands):
    for c in list(cands) + [os.path.join(d, name) for d in BREW_BINS]:
        if c and os.path.exists(c):
            return c
    return shutil.which(name) or ''


MFOC = os.environ.get('NFC_MFOC') or _tool('mfoc', os.path.join(BIN, 'mfoc'))
MFCUK = _tool('mfcuk', os.path.join(BIN, 'mfcuk'))
MFCLASSIC = _tool('nfc-mfclassic', os.path.join(BIN, 'nfc-mfclassic'))
TMP = os.path.join(BASE, 'tmp')
os.makedirs(TMP, exist_ok=True)


def resolve(name):
    if not name:
        raise RuntimeError('没有指定文件')
    if os.path.isabs(name) and os.path.exists(name):
        return name
    base = os.path.basename(name)
    for d in (TMP, DUMPS):
        p = os.path.join(d, base)
        if os.path.exists(p):
            return p
    raise RuntimeError('文件不存在: %s' % name)



def expected_blocks(sak):
    return 256 if sak == 0x18 else 64


def sector_of_block(b, sak):
    if sak == 0x18:
        return b // 4 if b < 128 else 32 + (b - 128) // 16
    return b // 4


def scan_card():
    pn = pn532.PN532(get_dev())
    try:
        return pn.list_passive()
    finally:
        pn.close()


def parse_block_keys(lines):
    """mfoc 逐块打印 “Block NN, type A|B, key HEX”：记下每块是用哪一把钥匙读出来的。"""
    out = {}
    for ln in lines:
        m = BLOCK_RE.match(ln)
        if m:
            out[int(m.group(1))] = (m.group(3).upper(), m.group(2))
    return out


def norm_keys(keys):
    """密钥表统一成 {扇区: {'a': hex|None, 'b': hex|None}}。

    老 sidecar 记的是 {扇区: [hex, 'A']}——只有打开扇区时用的那一把，
    没有 KeyA/KeyB 的区分（这本身就是原来标错类型的原因）。
    """
    out = {}
    for s, v in (keys or {}).items():
        slot = {'a': None, 'b': None}
        if isinstance(v, dict):
            if v.get('a'):
                slot['a'] = str(v['a']).upper()
            if v.get('b'):
                slot['b'] = str(v['b']).upper()
        elif isinstance(v, (list, tuple)) and v:
            kt = str(v[1]).upper() if len(v) > 1 else 'A'
            slot['b' if kt == 'B' else 'a'] = str(v[0]).upper()
        elif isinstance(v, str) and v:
            slot['a'] = v.upper()
        out[str(s)] = slot
    return out


def sector_keys(data, sak=None):
    """从 dump 的扇区尾块取每扇区的 KeyA / KeyB。

    mfoc 0.10.7 对每个扇区先攻 KeyA 再攻 KeyB，并把解出来的两把都写回 dump 的
    尾块（读卡时卡只在尾块返回 00），所以完整 dump 里两把钥匙都在。00 表示这一把
    没解出来——门禁侧也可能真的用全零密钥，这种卡无法区分，按未解出处理更安全。
    """
    if sak is None:
        sak = 0x18 if len(data) > 1024 else (0x09 if len(data) <= 320 else 0x08)
    out = {}
    for sno, blocks in pn532.sectors_for(sak):
        t = blocks[-1] * 16
        if t + 16 > len(data):
            continue
        ka, kb = data[t:t + 6], data[t + 10:t + 16]
        out[sno] = {'a': ka.hex().upper() if ka.strip(b'\x00') else None,
                    'b': kb.hex().upper() if kb.strip(b'\x00') else None}
    return out


def do_read():
    log('检查读卡器 ...')
    fw = None
    try:
        pn = pn532.PN532(get_dev())
        fw = pn.firmware()
        pn.close()
    except Exception as e:
        log('读卡器异常: %s' % e)
    if not fw:
        raise RuntimeError('读卡器没有响应（串口掉线）。请把 USB 转接头拔下来、等 2 秒再插上，然后重试。')
    log('读卡器正常（%s）' % fw)
    stage('找卡')
    card = scan_card()
    if not card:
        raise RuntimeError('没有检测到卡片，请把卡放到模块线圈上')
    log('找到卡：%s  %s' % (card['uid'], card['type']))
    STATE['last_card'] = card
    if card['sak'] == 0x20:
        raise RuntimeError('这是 CPU 卡（ISO14443-4），PN532 无法破解/复制')
    need = expected_blocks(card['sak'])
    tmp = os.path.join(DUMPS, '_tmp.mfd')
    for f in (tmp, os.path.join(DUMPS, '_tmp2.mfd')):
        if os.path.exists(f):
            os.remove(f)

    with LOCK:
        JOB['progress'] = 12
    stage('破解密钥（最慢的一步）')
    if not MFOC:
        raise RuntimeError('mfoc 未找到：先运行 scripts/install_deps.sh（会编译到 bin/mfoc）')
    exp = _expected('mfoc_%d' % need, 40.0)
    eta = threading.Thread(target=advance, args=(12, 84, exp), daemon=True)
    t_mfoc = time.time()
    eta.start()
    rc, lines = run_tool([MFOC, '-O', tmp, '-P', '100'], timeout=2400)
    bk = parse_block_keys(lines)
    if len(bk) < need and not any('Tag has been removed' in l for l in lines):
        log('读到一半断了（%d/%d 块），重试一次' % (len(bk), need))
        time.sleep(2)
        rc, lines = run_tool([MFOC, '-O', tmp, '-P', '100'], timeout=2400)
        bk = parse_block_keys(lines)
    if len(bk) >= need:
        _record('mfoc_%d' % need, time.time() - t_mfoc)
    with LOCK:
        JOB['progress'] = max(JOB['progress'], 85)
    log('已拿到 %d/%d 块（%.0f 秒）' % (len(bk), need, time.time() - t_mfoc))
    if any('Tag has been removed' in l for l in lines):
        raise RuntimeError('卡片中途离开感应区了。把卡贴紧线圈（不要悬空、不要移动），再点一次读取。')

    if len(bk) < need and not JOB.get('cancel'):
        if os.environ.get('NFC_ALLOW_MFCUK') != '1':
            log('DarkSide 在这颗固件上跑不了，跳过；还差 %d/%d 块' % (need - len(bk), need))
        elif not MFCUK:
            log('没装 mfcuk，跳过 DarkSide')
        else:
            stage('DarkSide 攻击（可能几分钟）')
            tmp2 = os.path.join(DUMPS, '_tmp2.mfd')
            time.sleep(0.8)
            rc2, out2 = run_tool([MFCUK, '-C', '-R', '0:A', '-o', tmp2,
                                  '-M', '8' if card['sak'] != 0x18 else '24'], timeout=2400)
            if any('connecting to NFC reader' in l for l in out2):
                log('读卡器没响应，重连后再试')
                time.sleep(2.0)
                rc2, out2 = run_tool([MFCUK, '-C', '-R', '0:A', '-o', tmp2,
                                      '-M', '8' if card['sak'] != 0x18 else '24'], timeout=2400)
            known = None
            if os.path.exists(tmp2):
                rec = pn532.parse_keys_from_dump(open(tmp2, 'rb').read()[:1024])
                known = find_key_for_any(rec)
            if known:
                log('DarkSide 拿回一把密钥 %s，继续扩展' % known)
                rc, lines = run_tool([MFOC, '-O', tmp, '-P', '200', '-k', known.lower()],
                                     timeout=2400)
                bk.update(parse_block_keys(lines))
            else:
                log('DarkSide 也没拿到密钥')

    if len(bk) == 0:
        raise RuntimeError('没有读到任何数据块：所有密钥都试过且自动破解失败。这张卡可能不是普通 M1（MIFARE Plus/CPU 卡），或者密钥被厂商自定义。')
    if not os.path.exists(tmp):
        raise RuntimeError('破解失败：没有生成 dump（这张卡可能抗攻击，或不是 MIFARE Classic）')
    raw = open(tmp, 'rb').read()
    size = 4096 if card['sak'] == 0x18 else 1024
    dump = raw[:size]
    if len(dump) < size:
        dump = dump + b'\x00' * (size - len(dump))

    keys = {}
    for b, (k, kt) in bk.items():
        s = sector_of_block(b, card['sak'])
        slot = keys.setdefault(s, {'a': None, 'b': None})
        if not slot[kt.lower()]:
            slot[kt.lower()] = k
    # 尾块是权威来源（mfoc 把每个扇区解出来的 KeyA/KeyB 都写回去了）；
    # 日志里逐块的认证结果只用来补尾块缺的那一把（mfoc 中途断掉时）。
    tail = sector_keys(dump, card['sak'])
    for s, slot in tail.items():
        cur = keys.setdefault(s, {'a': None, 'b': None})
        cur['a'] = cur['a'] or slot['a']
        cur['b'] = cur['b'] or slot['b']
    keys = {s: v for s, v in sorted(keys.items())}
    both = sum(1 for v in keys.values() if v['a'] and v['b'])
    one = sum(1 for v in keys.values() if bool(v['a']) != bool(v['b']))
    log('密钥：%d 个扇区 KeyA/KeyB 两把都拿到，%d 个只有一把'
        % (both, one))
    log('破解完成：%d/%d 块' % (len(bk), need))
    with LOCK:
        JOB['progress'] = 85

    stamp = time.strftime('%Y%m%d-%H%M%S')
    fn = os.path.join(TMP, 'card_%s_%s.mfd' % (card['uid'], stamp))
    with open(fn, 'wb') as f:
        f.write(dump)
    with open(fn + '.json', 'w') as f:
        json.dump({'card': card, 'keys': {str(s): v for s, v in keys.items()}}, f)
    STATE['last_dump'] = fn
    log('数据已就绪（要留存点「保存为 dump…」）')
    return {'file': os.path.basename(fn), 'path': fn, 'card': card, 'dump': dump.hex(),
            'size': size, 'blocks': len(bk), 'need': need, 'complete': len(bk) >= need,
            'keys': {str(s): v for s, v in keys.items()}}


def ensure_blank_keys():
    p = os.path.join(BASE, 'blank_keys.mfd')
    if not os.path.exists(p):
        d = bytearray(1024)
        for s in range(16):
            t = (s * 4 + 3) * 16
            d[t:t + 16] = bytes.fromhex('FFFFFFFFFFFF' + 'FF078069' + 'FFFFFFFFFFFF')
        with open(p, 'wb') as f:
            f.write(d)
    return p



def fix_trailers(data):
    """MIFARE 读 trailer 时 Key A 恒为 0（读保护）。直接写回会让新卡的 Key A 真的变成全零，
    门禁若改用 Key A 认证就打不开。这里用同一扇区已知可用的 Key B 回填 Key A。"""
    d = bytearray(data)
    n = len(d) // 64
    fixed = 0
    for s in range(min(n, 256)):
        t = (s * 4 + 3) * 16
        if t + 16 > len(d):
            break
        ka = d[t:t + 6]
        kb = d[t + 10:t + 16]
        if ka == b'\x00' * 6:
            d[t:t + 6] = kb if any(kb) else b'\xff' * 6
            fixed += 1
    return bytes(d), fixed


def do_write(params):
    name = params.get('file')
    if not name:
        raise RuntimeError('没有选择 dump 文件')
    path = resolve(name)
    stage('检查 dump 文件')
    data = open(path, 'rb').read()
    data, fixed = fix_trailers(data)
    if fixed:
        log('修补了 %d 个扇区的 Key A（防止新卡 Key A 变全零）' % fixed)
    stage('找目标卡')
    card = scan_card()
    if not card:
        raise RuntimeError('没有检测到目标卡，请把要写入的卡放到线圈上')
    # dump 和目标卡必须先对得上：把 4K 的 dump 写进 1K 卡（或反过来）会静默截断/补零，
    # 结果是一张看着写完、实际半残的卡。这里按容量直接拒绝，并说清差在哪。
    CAP = {0x09: 320, 0x08: 1024, 0x18: 4096}
    NAME = {320: 'MIFARE Classic Mini（320 字节 / 5 扇区）',
            1024: 'MIFARE Classic 1K（16 扇区）',
            4096: 'MIFARE Classic 4K（40 扇区，后 8 个 16 块）'}
    dump_size = len(data)
    if dump_size not in NAME:
        raise RuntimeError('这个文件不是完整的 MIFARE Classic dump：读到 %d 字节，'
                           '正常应是 320 / 1024 / 4096 字节。换一个 dump 试试。' % dump_size)
    cap = CAP.get(card['sak'])
    if cap is None:
        raise RuntimeError('目标卡 SAK=0x%02X，不是 MIFARE Classic（1K/4K/Mini），无法用这种方式写入。'
                           % card['sak'])
    if dump_size != cap:
        bigger = 'dump 比卡大' if dump_size > cap else 'dump 比卡小'
        raise RuntimeError(
            '文件和卡不匹配（%s）：\n'
            '  dump：%s，%d 字节\n'
            '  目标卡：SAK=0x%02X，%s，%d 字节\n'
            '写入会截断或补零，做出一张半残的卡，已中止。请换成与这张卡容量一致的 dump。'
            % (bigger, NAME[dump_size], dump_size, card['sak'], NAME[cap], cap))
    # dump 里的 block 0 自带 ATQA/SAK，和目标卡报的不一致说明 dump 本身来自别的卡型，
    # 容量虽然凑得上，写进去也是错卡，日志里明确提示（不拦，可能是魔术卡改造过）。
    dump_sak = data[5]
    if dump_sak != card['sak']:
        log('提醒：dump 是 0x%02X 的卡，这张是 0x%02X，不是同一种卡（故意改造可忽略）'
            % (dump_sak, card['sak']))
    size = cap
    log('容量匹配：%s（%d 字节）' % (NAME[size], size))
    tmp = os.path.join(DUMPS, '_write.mfd')
    with open(tmp, 'wb') as f:
        f.write(data[:size])
    # 目标卡不一定是空白卡：写过的卡密钥已被改成厂商密钥，出厂密钥认证不过。
    # 先用出厂密钥探测，不行再拿源 dump 的密钥试——两条覆盖空白卡和已写卡。
    probe = os.path.join(DUMPS, '_probe.mfd')
    # 写卡阶段同样拿不到细粒度事件：nfc-mfclassic 的逐块进度条是同一个行内输出，
    # 按上次同类卡的实测耗时推进，命中关键节点时再用真实值兜底。
    t_w = time.time()
    threading.Thread(target=advance, args=(5, 68, _expected('write_%d' % size, 15.0)), daemon=True).start()
    kf, kf_label = None, None
    for label, cand in (('dump 里的密钥', tmp),
                        ('出厂密钥 FFFFFFFFFFFF', ensure_blank_keys())):
        log('试密钥：%s' % label)
        rc_p, _ = run_tool([MFCLASSIC, 'r', 'a', 'u', probe, cand, 'f'], timeout=240)
        if rc_p == 0 and os.path.exists(probe):
            got = os.path.getsize(probe)
            kf, kf_label = cand, label
            with LOCK:
                JOB['progress'] = max(JOB['progress'], 25)
            log('  对上了（%s）' % label)
            # 认证过了但读不满：卡实际没有 dump 里那么多扇区（见过 4K 文件写 8 扇区卡）
            if got < size:
                raise RuntimeError(
                    '这张卡比 dump 小：dump 有 %d 字节（%s），卡上只读到 %d 字节（约 %d 个扇区）。\n'
                    '常见于把 4K 的 dump 往 1K/8 扇区的卡上写，写进去也是半残的卡，已中止。'
                    % (size, NAME[size], got, got // 64))
            break
        log('  不对，换下一套')
    if not kf:
        raise RuntimeError('目标卡的密钥试不出来：它不是 MIFARE Classic，'
                           '或者密钥被改成了别的值（这种卡无法直接重写）')

    # UID 一律尝试写入：魔术卡（CUID/FUID）能改，普通卡 block 0 只读、写不进去，
    # 回读对比能直接看出来，所以不需要让用户在界面上做选择。
    stage('写卡')
    log('正在写卡（用%s）' % kf_label)
    # 末尾的 f = force：nfc-mfclassic 会拿 keys.mfd 里的 UID 和目标卡比对，
    # 密钥文件的 UID 往往和目标卡不同，不加 f 会直接 Aborting。
    # W = 解锁写（能改 block 0 的 UID，但只对可解锁的国产克隆卡有效；
    # 普通卡/不可解锁卡在 block 4 就报 Failure to write）。
    # 先试 W 拿到 UID，失败就用 w 普通写把数据补完——两步覆盖「克隆卡」和「普通卡」。
    rc, lines = run_tool([MFCLASSIC, 'W', 'a', 'u', tmp, kf, 'f'], timeout=900)
    last = lines
    if any('Failure to write' in l or 'Aborting' in l for l in lines):
        log('解锁写（W）不适用这张卡，改用普通写入')
        rc, lines2 = run_tool([MFCLASSIC, 'w', 'a', 'u', tmp, kf, 'f'], timeout=900)
        lines = lines + lines2
        last = lines2
    with open(os.path.join(TMP, 'last_write.log'), 'w') as f:
        f.write('\n'.join(lines))
    # nfc-mfclassic 逐块失败时仍可能返回 0，只看返回码会把没写成的卡当成写成功。
    # 两处证据都要看：逐块报错行，以及结尾的 "Done, X of Y blocks written"。
    bad = [l.strip() for l in last
           if 'Failure to write' in l or 'Failed to write' in l or 'Aborting' in l]
    short = None
    for l in last:
        m = re.search(r'Done, (\d+) of (\d+) blocks written', l)
        if m:
            short = (int(m.group(1)), int(m.group(2)))
    if short and short[0] == short[1]:
        short = None
    if short and short[0] < short[1]:
        log('卡只写进了 %d/%d 块（少 %d 块）' % (short[0], short[1], short[1] - short[0]))
    if rc != 0 or bad:
        blocks = sorted({int(b) for b in re.findall(r'block (\d+)', ' '.join(bad))})
        def sec_of(b):
            return b // 4 if b < 128 else 32 + (b - 128) // 16
        secs = sorted({sec_of(b) for b in blocks})
        detail = ('写不进去的块：%s（扇区 %s）'
                  % (','.join(str(b) for b in blocks[:12]), ','.join(str(x) for x in secs[:8]))
                  if blocks else (bad[0] if bad else '读卡器返回错误'))
        raise RuntimeError('写卡失败：%s\n\n'
                           '这几块认证不上或写不进去，常见原因：\n'
                           '· 卡上这些扇区的密钥不是 dump 里的值（先「读取并破解」这张卡，拿到当前密钥再写）\n'
                           '· 卡是只读/一次性卡，或扇区被写保护\n'
                           '· UID 写不进去（不是魔术卡）不影响数据块，数据块失败另算'
                           % detail)
    _record('write_%d' % size, time.time() - t_w)
    with LOCK:
        JOB['progress'] = 70
    log('写卡完成（%.0f 秒），可以拿去门禁上试' % (time.time() - t_w))
    if not params.get('verify', True):
        log('跳过回读校验（没勾「写入后校验」）')
        with LOCK:
            JOB['progress'] = 100
        return {'verified': None, 'verify_skipped': True, 'uid_wrote': None, 'card': card}

    stage('回读校验')
    chk = os.path.join(DUMPS, '_verify.mfd')
    # 回读要用「刚写进去的 dump」里的密钥：卡上的密钥此刻就是 dump 里的值，
    # 沿用写卡时那套（可能是出厂密钥）会在改过密钥的卡上认证失败，误报「没读到卡」。
    vkf = os.path.join(DUMPS, '_vkey.mfd')
    with open(vkf, 'wb') as f:
        f.write(data[:size])
    t_v = time.time()
    threading.Thread(target=advance, args=(70, 97, _expected('verify', 25.0)), daemon=True).start()
    # 回读优先用刚认证成功的那套密钥直接读（快、确定），不行再退回 mfoc。
    # 之前只看 mfoc 有没有生成文件，它中途失败时留下 0 字节文件，
    # 于是每次都被判成「数据不一致 / UID 没写进去」——实际卡是写成功的。
    # 注意：'f'（force）只对写模式有效，读模式多给一个 f 会被当成密钥文件名，
    # 直接报 "Could not open keys file: f"，于是永远读不回来。
    rc_v = 1
    for attempt in (1, 2):
        rc_v, _ = run_tool([MFCLASSIC, 'r', 'a', 'u', chk, vkf, 'f'], timeout=300)
        if rc_v == 0 and os.path.exists(chk) and os.path.getsize(chk) >= size:
            break
        if attempt == 1:
            log('回读没成功，重试一次')
            time.sleep(2)
    ver = None
    if os.path.exists(chk) and os.path.getsize(chk) >= size:
        ver = open(chk, 'rb').read()[:size]
    _record('verify', time.time() - t_v)

    if ver is None:
        log('回读失败：没读到卡（卡可能被挪走了）')
        with LOCK:
            JOB['progress'] = 100
        return {'verified': None, 'uid_wrote': None, 'card': card}

    # 块 0 单独算 UID（普通卡写不进去，不该算进「数据不一致」）；
    # 其余块逐块比，能说出到底哪些块没写进去。
    def blk_diff(a, b):
        return [i // 16 for i in range(16, len(a), 16) if a[i:i+16] != b[i:i+16]]
    diffs = blk_diff(data[:size], ver)
    same = not diffs
    if diffs:
        log('没写进去的块：%s' % ','.join(str(b) for b in diffs[:12])
            + ('' if len(diffs) <= 12 else ' …共 %d 块' % len(diffs)))
    # 只比 UID 本身（4 字节；7 字节级联卡取到 BCC 前）。块 0 的 BCC 和第 5~15 字节
    # 由卡自己维护，魔术卡写 UID 后会重算，拿整块 16 字节比会误报没写进去。
    def uid_part(blk):
        if not blk:
            return b''
        return blk[0:10] if blk[0] == 0x88 else blk[0:4]
    uid_src, uid_now = uid_part(data[:16]), uid_part(ver[:16])
    uid_ok = bool(uid_now) and uid_now == uid_src
    log('数据校验（不含块 0）：%s' % ('一致 ✓' if same else '不一致'))
    log('UID 对比：dump %s / 卡上 %s' % (
        ' '.join('%02X' % b for b in uid_src), ' '.join('%02X' % b for b in uid_now)))
    if not uid_ok:
        log('UID 没写进去：这张不是魔术卡（普通卡 block 0 只读），门禁若校验 UID 就刷不开')
    res = {'verified': same, 'uid_wrote': uid_ok, 'card': card,
           'diff_blocks': diffs[:24]}
    for junk in (chk, vkf, os.path.join(DUMPS, '_probe.mfd'), tmp):
        try:
            os.remove(junk)
        except OSError:
            pass
    return res



def do_format(params):
    """把卡抹成空白状态：数据全 00，16 个扇区密钥恢复 FFFFFFFFFFFF，ACL 恢复默认。
    用 nfc-mfclassic 的 f（format）模式，A/B 各跑一遍再补一遍，覆盖混合密钥的卡。"""
    stage('找卡')
    card = scan_card()
    if not card:
        raise RuntimeError('没有检测到卡，请把要抹除的卡放到线圈上')
    if card['sak'] == 0x20:
        raise RuntimeError('这是 CPU 卡（ISO14443-4），不能格式化')
    log('找到卡：%s  %s' % (card['uid'], card['type']))
    stage('确认密钥')
    size = 4096 if card['sak'] == 0x18 else 1024

    zero = os.path.join(DUMPS, '_zero.mfd')
    with open(zero, 'wb') as f:
        f.write(b'\x00' * size)

    # 找出能用哪套密钥认证这张卡
    probe = os.path.join(DUMPS, '_probe.mfd')
    blank = ensure_blank_keys()
    kf, kf_label = None, None
    for label, cand in (('出厂密钥 FFFFFFFFFFFF', blank),):
        log('试密钥：%s' % label)
        rc_p, _ = run_tool([MFCLASSIC, 'r', 'a', 'u', probe, cand, 'f'], timeout=240)
        if rc_p == 0 and os.path.exists(probe) and os.path.getsize(probe) >= size:
            kf, kf_label = cand, label
            break
    if not kf:
        # 已写过的卡：扇区 9-15 用的是厂商密钥，用现有 dump 的密钥文件试
        for f_ in sorted(os.listdir(DUMPS), reverse=True):
            if not f_.endswith('.mfd') or f_.startswith('_'):
                continue
            cand = os.path.join(DUMPS, f_)
            log('试 %s 里的密钥' % f_)
            rc_p, _ = run_tool([MFCLASSIC, 'r', 'a', 'u', probe, cand, 'f'], timeout=240)
            if rc_p == 0 and os.path.exists(probe) and os.path.getsize(probe) >= size:
                kf, kf_label = cand, f_
                break
    if not kf:
        raise RuntimeError('这张卡的密钥试不出来，无法格式化（可能不是 M1 卡，或密钥未知）')
    stage('抹除')
    log('用 %s 认证成功，开始抹除' % kf_label)

    t_f = time.time()
    threading.Thread(target=advance, args=(5, 88, _expected('format_%d' % size, 25.0)), daemon=True).start()
    for i, kt in enumerate(('A', 'B'), 1):
        log('第 %d/3 遍：用 Key %s 抹' % (i, kt))
        rc, lines = run_tool([MFCLASSIC, 'f', kt, 'u', zero, kf, 'f'], timeout=600)
        log('  %s' % ('这一遍成功' if rc == 0 else '这一遍有块没抹动（返回码 %d）' % rc))
        with LOCK:
            JOB['progress'] = max(JOB['progress'], 35 * i)
    log('第 3/3 遍：出厂密钥补扫')
    run_tool([MFCLASSIC, 'f', 'A', 'u', zero, blank, 'f'], timeout=600)

    _record('format_%d' % size, time.time() - t_f)
    with LOCK:
        JOB['progress'] = 90
    stage('回读验证')
    log('读一遍确认')
    chk = os.path.join(DUMPS, '_verify.mfd')
    rc, lines = run_tool([MFCLASSIC, 'r', 'a', 'u', chk, blank, 'f'], timeout=240)
    data = open(chk, 'rb').read()[:size] if os.path.exists(chk) else b''
    if not data:
        log('回读失败：没读到卡')
        return {'ok': False, 'card': card}
    dirty = [i for i in range(1, len(data) // 16)
             if any(data[i * 16:(i + 1) * 16])]
    ok = not dirty
    log('结果：%s' % ('全部为 00，密钥回到出厂值 ✓' if ok
                     else '还有 %d 个块没清掉（%s）' % (len(dirty),
                                                     ','.join(str(i) for i in dirty[:8]))))
    return {'ok': ok, 'card': card, 'dirty': dirty[:24]}


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype='application/json; charset=utf-8'):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get('Content-Length') or 0)
        if not n:
            return {}
        return json.loads(self.rfile.read(n).decode() or '{}')

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        try:
            if p in ('/', '/index.html'):
                html = open(os.path.join(BASE, 'static', 'index.html'), 'rb').read()
                return self._send(200, html, 'text/html; charset=utf-8')
            if p == '/api/ping':
                return self._send(200, {'ok': True, 'pid': os.getpid()})
            if p == '/api/status':
                now = time.time()
                if now - STATUS_CACHE['t'] > 30:
                    fw = None
                    try:
                        pn = pn532.PN532(get_dev())
                        fw = pn.firmware()
                        pn.close()
                    except Exception:
                        fw = None
                    STATUS_CACHE.update({'t': now, 'fw': fw})
                return self._send(200, {'device': get_dev(), 'firmware': STATUS_CACHE['fw'],
                                        'ok': bool(STATUS_CACHE['fw']), 'job': self._job()})
            if p == '/api/job':
                return self._send(200, self._job())
            if p == '/api/dumps':
                items = []
                for f in sorted(os.listdir(DUMPS), reverse=True):
                    if f.lower().endswith(('.mfd', '.dump')) and not f.startswith('_'):
                        fp = os.path.join(DUMPS, f)
                        items.append({'name': f, 'size': os.path.getsize(fp),
                                      'mtime': time.strftime('%Y-%m-%d %H:%M',
                                                             time.localtime(os.path.getmtime(fp)))})
                return self._send(200, {'items': items})
            if p == '/api/dump':
                name = parse_qs(u.query).get('f', [''])[0]
                try:
                    fp = resolve(name)
                except Exception:
                    return self._send(404, {'error': 'not found'})
                data = open(fp, 'rb').read()
                # 尾块优先（现有 dump 里两把钥匙都在，老 sidecar 只记了一把，
                # 而且那把的类型当年被写死成 'A'），sidecar 只用来补尾块为空的位置。
                keys = sector_keys(data)
                side = fp + '.json'
                card = None
                if os.path.exists(side):
                    try:
                        meta = json.load(open(side))
                    except Exception:
                        meta = {}
                    card = meta.get('card')
                    for s, v in norm_keys(meta.get('keys')).items():
                        if not s.isdigit():
                            continue
                        slot = keys.setdefault(int(s), {'a': None, 'b': None})
                        slot['a'] = slot['a'] or v['a']
                        slot['b'] = slot['b'] or v['b']
                return self._send(200, {'name': name, 'size': len(data),
                                        'hex': data.hex(),
                                        'keys': {str(s): v for s, v in sorted(keys.items())},
                                        'card': card})
            return self._send(404, {'error': 'not found'})
        except Exception as e:
            return self._send(500, {'error': str(e)})

    def _job(self):
        with LOCK:
            return {'id': JOB['id'], 'state': JOB['state'], 'log': list(JOB['log']),
                    'progress': JOB['progress'], 'phase': JOB['phase'],
                    'result': JOB['result'], 'error': JOB['error']}

    def do_POST(self):
        p = urlparse(self.path).path
        try:
            b = self._body()
            if p in ('/api/saveas', '/api/import', '/api/pickdump') and not HAS_OSASCRIPT:
                return self._send(200, {'ok': False, 'error':
                    '文件对话框不可用（本工具只支持 macOS）'})
            if p == '/api/ping':
                return self._send(200, {'ok': True, 'pid': os.getpid()})
            if p == '/api/saveas':
                try:
                    src = resolve(b.get('file'))
                except Exception as e:
                    return self._send(400, {'ok': False, 'error': str(e)})
                default = os.path.basename(src)
                r = subprocess.run(['osascript', '-e',
                                    'POSIX path of (choose file name with prompt "另存为 dump 文件" default name "%s" default location (POSIX file "%s"))' % (default, DUMPS)],
                                   capture_output=True, text=True)
                if r.returncode != 0:
                    return self._send(200, {'ok': False})
                dst = r.stdout.strip()
                if not dst:
                    return self._send(200, {'ok': False})
                if not dst.lower().endswith(('.mfd', '.dump')):
                    dst += '.mfd'
                shutil.copy(src, dst)
                if os.path.exists(src + '.json'):
                    shutil.copy(src + '.json', dst + '.json')
                log('已另存为 %s' % dst)
                return self._send(200, {'ok': True, 'path': dst})
            if p == '/api/scan':
                pn = pn532.PN532(get_dev())
                try:
                    card = pn.list_passive()
                finally:
                    pn.close()
                return self._send(200, {'card': card})
            if p == '/api/read':
                ok = start_job(do_read)
                return self._send(200, {'started': ok})
            if p == '/api/format':
                ok = start_job(lambda: do_format(b))
                return self._send(200, {'started': ok})
            if p == '/api/write':
                ok = start_job(lambda: do_write(b))
                return self._send(200, {'started': ok})
            if p == '/api/cancel':
                JOB['cancel'] = True
                return self._send(200, {'ok': True})
            if p == '/api/pickdump':
                r = subprocess.run(['osascript', '-e',
                                    'POSIX path of (choose file with prompt "选择要写入的 dump 文件" '
                                    'of type {"mfd", "bin", "dat"} default location POSIX file "%s")'
                                    % DUMPS.replace('"', '\\"')],
                                   capture_output=True, text=True)
                if r.returncode != 0:
                    return self._send(200, {'cancelled': True})
                path = r.stdout.strip()
                if not os.path.exists(path):
                    return self._send(200, {'error': '文件不存在：' + path})
                sz = os.path.getsize(path)
                if sz not in (320, 1024, 4096):
                    return self._send(200, {'error': 'dump 大小 %d 字节，不是 MIFARE Classic 的完整镜像'
                                                     '（应为 320 / 1024 / 4096 字节）' % sz})
                return self._send(200, {'path': path, 'size': sz})
            if p == '/api/import':
                r = subprocess.run(['osascript', '-e',
                                    'POSIX path of (choose file with prompt "选择 dump 文件")'],
                                   capture_output=True, text=True)
                if r.returncode != 0:
                    return self._send(200, {'ok': False})
                src = r.stdout.strip()
                dst = os.path.join(DUMPS, os.path.basename(src))
                shutil.copy(src, dst)
                return self._send(200, {'ok': True, 'name': os.path.basename(dst)})
            if p == '/api/quit':
                threading.Timer(0.3, lambda: os._exit(0)).start()
                return self._send(200, {'ok': True})
            return self._send(404, {'error': 'not found'})
        except Exception as e:
            traceback.print_exc()
            return self._send(500, {'error': str(e)})


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        # HTTP 的 server_bind 会调 socket.getfqdn() 做反查，在没有反解的机器上
        # 能卡住十几秒（启动看起来像挂了）。本地工具不需要这个名字，直接跳过。
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = '127.0.0.1', self.server_address[1]


def free_port(start=8765):
    import socket
    for port in range(start, start + 30):
        s = socket.socket()
        try:
            s.bind(('127.0.0.1', port))
            return port
        except OSError:
            continue
        finally:
            s.close()
    return start


def main():
    port = free_port(int(os.environ.get('NFC_PORT') or 8765))
    url = 'http://127.0.0.1:%d' % port
    srv = Server(('127.0.0.1', port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    portfile = os.path.join(BASE, '.port')

    def cleanup():
        try:
            if os.path.exists(portfile) and open(portfile).read().strip() == str(port):
                os.remove(portfile)
        except OSError:
            pass

    atexit.register(cleanup)
    signal.signal(signal.SIGTERM, lambda *a: (cleanup(), os._exit(0)))
    signal.signal(signal.SIGINT, lambda *a: (cleanup(), os._exit(0)))
    with open(portfile, 'w') as f:
        f.write(str(port))
    print('listening on', url, flush=True)
    if os.environ.get('NFC_NO_GUI') != '1':
        # 直接 python3 app.py 时用浏览器打开；.app 外壳会设置 NFC_NO_GUI=1 自己开原生窗口
        try:
            import webbrowser
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
        except Exception:
            pass
    while True:
        time.sleep(1)


if __name__ == '__main__':
    main()
