#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""门禁卡工具 - local backend (stdlib only)."""
import atexit, json, math, os, re, shutil, signal, subprocess, sys, threading, time, traceback
import selectors
import socketserver
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pn532

# 代码目录：仓库里是仓库根目录，打包进 .app 后是 Contents/Resources/app
CODE = os.path.dirname(os.path.abspath(__file__))
# 数据目录（可被 NFC_HOME 覆盖）：dumps/ tmp/ .port 都相对它。
# 直接跑仓库里这份时两者是同一个目录；.app 里 launcher 会把 NFC_HOME 指到
# ~/Library/Application Support/<名字>，免得往只读的 app 包里写。
BASE = os.path.abspath(os.environ.get('NFC_HOME') or CODE)
DUMPS = os.path.join(BASE, 'dumps')
# bin/ 的位置有两种：仓库里和 app.py 同级，.app 里在代码目录的上一层
# （Resources/app/app.py → Resources/bin）。只认前者的话，dmg 里读卡会报「mfoc 未找到」。
BIN = next((d for d in (os.path.join(CODE, 'bin'),
                        os.path.join(os.path.dirname(CODE), 'bin'))
            if os.path.isdir(d)), os.path.join(CODE, 'bin'))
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
# 界面的小状态（目前只有 lastdir）：文件对话框下次打开时从上次选的目录开始
UISTATE = os.path.join(BASE, '.uistate.json')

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


def run_tool(cmd, timeout=1800, on_line=None):
    """跑外部工具。日志里只留关键行——整条命令和逐块输出对使用者没意义。

    on_line: 每读到一行就回调一次，用来按行推进真实进度（nfckeys 逐扇区输出）。

    用 selectors 轮询管道，而不是 `for line in p.stdout`：子进程一行都不输出时
    （读卡器被拔掉、卡在选卡），直接迭代会永久阻塞，超时和「取消」都要等下一行
    才有机会检查，等于失效。
    """
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         env=tool_env(), bufsize=0)
    deadline = time.time() + timeout
    lines = []
    state = {'last': None, 'dup': 0}

    def handle(raw):
        line = raw.strip()
        if not line:
            return
        lines.append(line)
        if line == state['last']:
            state['dup'] += 1
        else:
            state['dup'], state['last'] = 0, line
        noisy = ('NP_ACTIVATE_FIELD' in line or 'error code=0x08' in line)
        keep = any(k in line.lower() for k in KEEP_HINTS)
        if keep and not (noisy and state['dup'] > 1) and state['dup'] <= 1:
            log('  ' + line[:110])
        if on_line:
            try:
                on_line(line)
            except Exception:
                pass

    fd = p.stdout.fileno()
    sel = selectors.DefaultSelector()
    sel.register(fd, selectors.EVENT_READ)
    buf = ''
    killed = None
    try:
        while True:
            if JOB.get('cancel'):
                killed = 'cancel'
                break
            if time.time() > deadline:
                killed = 'timeout'
                break
            if not sel.select(0.2):
                # 0.2 秒没输出：子进程已经退出就不用再等了（管道可能还有尾巴）
                if p.poll() is not None:
                    break
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break                      # EOF
            buf += chunk.decode('utf-8', 'replace')
            # \r 和 \n 都算换行（mfoc / nfc-mfclassic 的进度条用 \r 刷新同一行）
            parts = re.split(r'\r\n|\r|\n', buf)
            buf = parts.pop()              # 最后一段可能不完整，留到下一次
            for raw in parts:
                handle(raw)
    finally:
        sel.close()
    if buf:
        handle(buf)
    if killed:
        p.kill()
        if killed == 'timeout':
            log('  (超时，已终止)')
    try:
        p.stdout.close()
    except OSError:
        pass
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
# 用已知密钥直接读卡的读取器（不做任何破解，见 nfckeys.c）
NFCKEYS = os.environ.get('NFC_NFCKEYS') or _tool('nfckeys', os.path.join(BIN, 'nfckeys'))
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



def _uistate():
    try:
        with open(UISTATE) as f:
            return json.load(f)
    except Exception:
        return {}


def remember_dir(path):
    """记下这次在对话框里选的目录，下次从这里开始。"""
    d = os.path.dirname(path or '')
    if not d or not os.path.isdir(d):
        return
    st = _uistate()
    if st.get('lastdir') == d:
        return
    st['lastdir'] = d
    try:
        with open(UISTATE, 'w') as f:
            json.dump(st, f)
    except OSError:
        pass


def dialog_dir():
    """文件对话框的起始目录：上次选过的目录，没有（或被删掉了）就回 dumps/。"""
    d = _uistate().get('lastdir')
    return d if isinstance(d, str) and os.path.isdir(d) else DUMPS


def osa_path(p):
    """路径塞进 AppleScript 的双引号字符串里：转义反斜杠和引号。"""
    return str(p).replace('\\', '\\\\').replace('"', '\\"')


def uid_from_dump(data):
    """dump 块 0 里的 UID，格式和 pn532 扫描出来的一致（大写、无分隔）。

    4 字节 UID 卡：块 0 前 4 字节就是 UID；
    7 字节 UID 卡：PN532 报的是 `0x88 + UID0..2 + BCC + UID3..6 + BCC` 共 10 字节，
    块 0 前 10 字节排布完全相同，直接整段取。
    """
    if len(data) < 16:
        return None
    if data[0] == 0x88:
        return data[0:10].hex().upper()
    return data[0:4].hex().upper()


def dump_uid_matches(data, uid):
    """dump 块 0 里的 UID 是不是这张卡。

    4 字节卡取前 4 字节；7 字节卡 PN532 报的是含 CT/BCC 的 10 字节。
    两种长度都比一遍——UID 恰好以 0x88 开头的 1K 卡也不会漏。
    """
    if len(data) < 16 or not uid:
        return False
    want = str(uid).upper()
    return data[0:4].hex().upper() == want or data[0:10].hex().upper() == want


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
    # 只写一个文件：密钥已经在尾块里（mfoc 把解出来的 KeyA/KeyB 回填了），
    # 不再另存 sidecar json，免得「保存为 dump」出来两个文件。
    with open(fn, 'wb') as f:
        f.write(dump)
    STATE['last_dump'] = fn
    log('数据已就绪（要留存点「保存为 dump…」）')
    return {'file': os.path.basename(fn), 'path': fn, 'card': card, 'dump': dump.hex(),
            'size': size, 'blocks': len(bk), 'need': need, 'complete': len(bk) >= need,
            'keys': {str(s): v for s, v in keys.items()}}


HEXKEY_RE = re.compile(r'^[0-9A-F]{12}$')
# 显式带类型的密钥：A=... / B=... / AB=...，密钥本身允许 : - _ 分隔
TYPED_KEY_RE = re.compile(r'([AaBb]{1,2})\s*=\s*([0-9A-Fa-f][0-9A-Fa-f:\-_]*)')
# 扇区前缀：0: / 0-7: / 0,1,5:
SECTOR_PREFIX_RE = re.compile(r'^([0-9][0-9,\-\s]*)\s*:\s*(.+)$')


def _norm_key(s):
    """去掉分隔符并大写；不是 12 位十六进制就返回 None。"""
    k = re.sub(r'[\s:\-_]', '', s or '').upper()
    return k if HEXKEY_RE.match(k) else None


def _parse_keyspec(rest):
    """'A=KEY B=KEY' / 'AB=KEY' / 'KEY' -> [(slot, keyhex)]；看不懂返回 None。"""
    if '=' in rest:
        out = []
        for m in TYPED_KEY_RE.finditer(rest):
            k = _norm_key(m.group(2))
            if not k:
                return None
            out.append((m.group(1).lower(), k))
        return out or None
    k = _norm_key(rest)
    return [('ab', k)] if k else None


def _parse_sectors(s):
    """'0' / '0-7' / '0,1,5' -> [扇区号]；解析不了返回 None。"""
    out = []
    for part in re.split(r'[,\s]+', s.strip()):
        if not part:
            continue
        if '-' in part:
            a, _, b = part.partition('-')
            if not a.isdigit() or not b.isdigit():
                return None
            lo, hi = sorted((int(a), int(b)))
            out.extend(range(lo, hi + 1))
        elif part.isdigit():
            out.append(int(part))
        else:
            return None
    return out or None


def parse_user_keys(text):
    """把用户输入的密钥文本解析成 [{'line', 'sectors', 'keys', 'plain'}]。

    sectors 为 None 表示「所有扇区都试」。plain 表示这一行是裸密钥（既没写扇区号
    也没写 A=/B=）——全是裸密钥且行数等于扇区数时按位置对应扇区，见 expand_user_keys。
    每行支持：
        FFFFFFFFFFFF            裸密钥（一行一个扇区时按位置对应，否则所有扇区都试）
        0: A=001122334455       扇区 0 的 KeyA
        0-7: B=AABBCCDDEEFF     扇区 0..7 的 KeyB
        3: 001122334455         扇区 3，A 和 B 都试
    """
    entries = []
    for lineno, raw in enumerate((text or '').splitlines(), 1):
        line = raw.split('#', 1)[0].strip()
        if not line or line.startswith('//'):
            continue
        m = SECTOR_PREFIX_RE.match(line)
        if m:
            secs = _parse_sectors(m.group(1))
            ks = _parse_keyspec(m.group(2)) if secs else None
            if secs and ks:
                entries.append({'line': lineno, 'sectors': secs, 'keys': ks,
                                'plain': False})
                continue
            # 形如 00:11:22:33:44:55 的裸密钥会被误当成扇区前缀，落回整行解析
        ks = _parse_keyspec(line)
        if not ks:
            raise RuntimeError(
                '第 %d 行看不懂：%s\n'
                '每行写一把 12 位十六进制密钥，或「扇区: A=密钥」「0-7: B=密钥」这种写法。'
                % (lineno, raw.strip()))
        entries.append({'line': lineno, 'sectors': None, 'keys': ks,
                        'plain': '=' not in line})
    if not entries:
        raise RuntimeError('没有输入任何密钥')
    return entries


def card_sectors(sak):
    """这张卡实际有哪些扇区。

    pn532.sectors_for() 只认 4K，对 Mini（SAK 0x09，320 字节）也返回 16 个扇区，
    位置模式会因此判定「行数对不上」。这里按容量纠正成 5 个扇区。
    """
    if sak == 0x09:
        return [(s, [s * 4 + i for i in range(4)]) for s in range(5)]
    return pn532.sectors_for(sak)


def expand_user_keys(entries, sak):
    """铺成 {扇区: {'a': hex|None, 'b': hex|None}}，返回 (keymap, mode)。

    两种模式：
      positional — 全是裸密钥、且行数正好等于扇区数：第 N 行对应扇区 N。
                   16 行配 1K 卡就是最常见的「一扇区一行」写法。
      global     — 其余情况：裸密钥对所有扇区生效，指定扇区的覆盖它。
    """
    valid = [s for s, _ in card_sectors(sak)]
    out = {s: {'a': None, 'b': None} for s in valid}

    if entries and all(e['plain'] for e in entries) and len(entries) == len(valid):
        for e, s in zip(entries, valid):
            for slot, k in e['keys']:
                if slot in ('a', 'ab'):
                    out[s]['a'] = k
                if slot in ('b', 'ab'):
                    out[s]['b'] = k
        return out, 'positional'

    for want_specific in (False, True):
        for e in entries:
            secs = e['sectors']
            if (secs is not None) != want_specific:
                continue
            for s in (valid if secs is None else secs):
                if s not in out:
                    raise RuntimeError('第 %d 行：这张卡没有扇区 %d（可用扇区 0–%d）'
                                       % (e['line'], s, max(valid)))
                for slot, k in e['keys']:
                    if slot in ('a', 'ab'):
                        out[s]['a'] = k
                    if slot in ('b', 'ab'):
                        out[s]['b'] = k
    return out, 'global'


def do_read_keys(params):
    """用用户提供的密钥直接读卡，不跑 mfoc / mfcuk，完全跳过破解。"""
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
    if not NFCKEYS:
        raise RuntimeError('nfckeys 未找到：先运行 scripts/install_deps.sh（会编译到 bin/nfckeys）')

    stage('找卡')
    card = scan_card()
    if not card:
        raise RuntimeError('没有检测到卡片，请把卡放到模块线圈上')
    log('找到卡：%s  %s' % (card['uid'], card['type']))
    STATE['last_card'] = card
    if card['sak'] == 0x20:
        raise RuntimeError('这是 CPU 卡（ISO14443-4），PN532 无法读取')
    size = {0x09: 320, 0x08: 1024, 0x18: 4096}.get(card['sak'])
    if size is None:
        raise RuntimeError('SAK=0x%02X 不是 MIFARE Classic（1K/4K/Mini），'
                           '「用已知密钥读取」只适用于 M1 卡。' % card['sak'])

    entries = parse_user_keys(params.get('keys'))
    keymap, mode = expand_user_keys(entries, card['sak'])
    total = len(keymap)
    given = sum(1 for v in keymap.values() if v['a'] or v['b'])
    log('已接受 %d 行密钥，覆盖 %d/%d 个扇区' % (len(entries), given, total))
    if mode == 'positional':
        log('  按位置对应：第 N 行 = 扇区 N')
    elif all(e['plain'] for e in entries):
        # 全是裸密钥但行数对不上：最容易误以为「一行一个扇区」，必须说清楚
        log('  注意：行数（%d）和扇区数（%d）对不上，已按「每把密钥都试所有扇区」处理。'
            '想一扇区一行请写满 %d 行，或用「0-8: A=密钥」这种写法。'
            % (len(entries), total, total))
    if not given:
        raise RuntimeError('没有解析出可用的密钥')

    need = size // 16
    spec = os.path.join(DUMPS, '_keyspec.txt')
    out = os.path.join(DUMPS, '_keys.mfd')
    for f in (spec, out):
        if os.path.exists(f):
            os.remove(f)
    with open(spec, 'w') as f:
        f.write('# 扇区 keyA keyB\n')
        for s in sorted(keymap):
            v = keymap[s]
            f.write('%d %s %s\n' % (s, v['a'] or '-', v['b'] or '-'))

    stage('用已知密钥读取')
    with LOCK:
        JOB['progress'] = 10
    opened, failed, skipped, blockfail = {}, [], [], []

    def on_line(ln):
        m = re.match(r'^SECTOR (\d+) (A|B) ([0-9A-F]+)$', ln)
        if m:
            opened[int(m.group(1))] = (m.group(3).upper(), m.group(2))
            with LOCK:
                JOB['progress'] = min(92, 10 + 80.0 * len(opened) / max(total, 1))
            return
        m = re.match(r'^SECTOR (\d+) FAIL$', ln)
        if m:
            failed.append(int(m.group(1)))
            return
        m = re.match(r'^SECTOR (\d+) SKIP$', ln)
        if m:
            skipped.append(int(m.group(1)))
            return
        m = re.match(r'^BLOCKFAIL (\d+)$', ln)
        if m:
            blockfail.append(int(m.group(1)))

    t0 = time.time()
    rc, lines = run_tool([NFCKEYS, 'read', out, spec], timeout=900, on_line=on_line)
    for ln in lines:
        if ln.startswith('ERR '):
            raise RuntimeError('读取失败：%s' % ln[4:].strip())
    if not opened:
        raise RuntimeError('你给的密钥一个扇区都没打开。确认密钥是 12 位十六进制、'
                           '没有写错，并且这张卡确实是 MIFARE Classic。')

    raw = open(out, 'rb').read() if os.path.exists(out) else b''
    dump = raw[:size] + b'\x00' * (size - len(raw[:size]))

    blocks = None
    for ln in lines:
        m = re.match(r'^DONE (\d+)/(\d+)$', ln)
        if m:
            blocks = int(m.group(1))
    if blocks is None:      # 工具没跑到 DONE（被取消/超时）：按已开的扇区推
        blocks = sum(len(bl) for s, bl in pn532.sectors_for(card['sak']) if s in opened)
        blocks = max(0, blocks - len(blockfail))

    keys = {}
    for s, (k, kt) in opened.items():
        keys.setdefault(s, {'a': None, 'b': None})[kt.lower()] = k
    # 尾块是权威来源（nfckeys 把已知密钥回填进去了），日志只用来补尾块缺的那把
    for s, slot in sector_keys(dump, card['sak']).items():
        cur = keys.setdefault(s, {'a': None, 'b': None})
        cur['a'] = cur['a'] or slot['a']
        cur['b'] = cur['b'] or slot['b']
    # 两把都没拿到的扇区不进密钥表：否则「已读扇区」计数和「复制密钥表」会多出空行
    keys = {s: v for s, v in sorted(keys.items()) if v['a'] or v['b']}

    log('读到 %d/%d 个扇区（%.0f 秒）' % (len(opened), total, time.time() - t0))
    # 用户给的就是 FFFFFFFFFFFF = 这个扇区根本没加密，单独点出来
    unenc = sorted(s for s, v in keys.items()
                   if (v['a'] or v['b']) and
                   all(k == 'FFFFFFFFFFFF' for k in (v['a'], v['b']) if k))
    if unenc:
        log('未加密的扇区（出厂密钥）：%s' % ','.join(str(s) for s in unenc))
    if failed:
        log('密钥不对的扇区：%s' % ','.join(str(s) for s in sorted(failed)))
    if skipped:
        log('没给密钥的扇区：%s' % ','.join(str(s) for s in sorted(skipped)))
    if blockfail:
        log('认证过但读不出的块：%s' % ','.join(str(b) for b in sorted(blockfail)[:12]))

    stamp = time.strftime('%Y%m%d-%H%M%S')
    fn = os.path.join(TMP, 'card_%s_%s.mfd' % (card['uid'], stamp))
    # 同上：nfckeys 已经把用过的密钥回填进尾块，一个 .mfd 就够了
    with open(fn, 'wb') as f:
        f.write(dump)
    STATE['last_dump'] = fn
    for junk in (spec, out):
        try:
            os.remove(junk)
        except OSError:
            pass
    with LOCK:
        JOB['progress'] = 100
    log('数据已就绪（要留存点「保存为 dump…」）')
    return {'file': os.path.basename(fn), 'path': fn, 'card': card, 'dump': dump.hex(),
            'size': size, 'blocks': blocks, 'need': need, 'complete': blocks >= need,
            'keys': {str(s): v for s, v in keys.items()}, 'mode': 'keys',
            'failed_sectors': sorted(failed), 'skipped_sectors': sorted(skipped),
            'failed_blocks': sorted(blockfail)}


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


def collect_write_keys(card, data, params):
    """写卡时每个扇区的候选认证密钥。

    认证要用目标卡「当前」的密钥，它不一定是 dump 里的值（空白卡 / 已写过的卡 /
    混合密钥卡都不同），所以每个扇区给一批候选，让 nfckeys 逐个试。
    顺序：用户填的 > dump 尾块里的 > 目标卡之前读出的 > 常见默认密钥。
    """
    valid = [s for s, _ in card_sectors(card['sak'])]
    out = {s: [] for s in valid}

    def add(s, kt, k):
        if s not in out or not k:
            return
        item = (kt, str(k).upper())
        if item not in out[s]:
            out[s].append(item)

    text = (params or {}).get('keys')
    if text and text.strip():
        try:
            km, _ = expand_user_keys(parse_user_keys(text), card['sak'])
            for s, v in km.items():
                add(s, 'A', v['a'])
                add(s, 'B', v['b'])
        except RuntimeError as e:
            log('「已知密钥」里的内容用不上：%s' % str(e).split('\n')[0])

    # dump 尾块里的密钥（目标卡可能就是这张 dump 的原卡）
    for s, blocks in card_sectors(card['sak']):
        t = blocks[-1] * 16
        if t + 16 > len(data):
            continue
        ka, kb = data[t:t + 6], data[t + 10:t + 16]
        if any(ka):
            add(s, 'A', ka.hex().upper())
        if any(kb):
            add(s, 'B', kb.hex().upper())

    # 目标卡之前读出来的（同 UID 的 dump 尾块里）+ 常见默认密钥（含出厂密钥）
    for s, lst in collect_format_keys(card, {}).items():
        for kt, k in lst:
            add(s, kt, k)
    return out


def sectors_for_size(n):
    """按 dump 字节数反推扇区数（1K=16、4K=40、Mini=5）。"""
    return {1024: 16, 4096: 40, 320: 5}.get(n)


def read_card_structure(card, cands):
    """写前把目标卡整卡读一遍，拿到结构信息（每扇区用哪把密钥能开）。

    只读，不改卡。返回 {'keys': {扇区: (A|B, hex)}, 'error': None|原因}。
    """
    spec = os.path.join(DUMPS, '_wrspec.txt')
    out = os.path.join(DUMPS, '_wrread.mfd')
    if os.path.exists(out):
        os.remove(out)
    with open(spec, 'w') as f:
        for s in sorted(cands):
            for kt, k in cands[s]:
                f.write('%d %s %s\n' % (s, kt, k))
    keys = {}

    def on_line(ln):
        m = re.match(r'^SECTOR (\d+) ([AB]) ([0-9A-F]+)$', ln)
        if m:
            keys[int(m.group(1))] = (m.group(2), m.group(3))

    rc, lines = run_tool([NFCKEYS, 'read', out, spec], timeout=300, on_line=on_line)
    errs = [l[4:].strip() for l in lines if l.startswith('ERR ')]
    for p in (spec, out):
        try:
            os.remove(p)
        except OSError:
            pass
    return {'keys': keys, 'error': errs[0] if errs else None}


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

    # 目标卡当前用的密钥不一定是 dump 里的值（空白卡 / 已写过的卡 / 混合密钥卡都不同），
    # 所以每个扇区给一批候选，让 nfckeys 逐个试——认证过就用它写。
    stage('准备密钥')
    cands = collect_write_keys(card, data, params)
    total = len(cands)
    log('每个扇区最多 %d 个候选密钥' % max(len(v) for v in cands.values()))

    # 写前必须先把卡读一遍：确认结构跟 dump 对得上，并拿到当前 UID。
    stage('写前读卡')
    struct = read_card_structure(card, cands)
    if struct['error']:
        raise RuntimeError('写前读卡失败：%s\n\n读不到卡就没法确认结构，已中止写入。'
                           % struct['error'])
    log('写前读卡：%d/%d 个扇区可读' % (len(struct['keys']), total))
    if len(struct['keys']) < total:
        miss = sorted(set(cands) - set(struct['keys']))
        log('注意：扇区 %s 读不出来（密钥未知），这些扇区会写不进去'
            % ','.join(str(s) for s in miss[:12]))

    # 结构一致性：扇区数必须和 dump 一样，否则写进去也是半残的卡
    dump_secs = sectors_for_size(dump_size)
    card_secs = sectors_for_size(cap)
    if dump_secs is None or card_secs is None or dump_secs != card_secs:
        raise RuntimeError(
            '卡和 dump 的结构对不上，已中止写入：\n'
            '  dump：%d 字节 / %s 个扇区\n'
            '  目标卡：%d 字节 / %s 个扇区'
            % (dump_size, dump_secs, cap, card_secs))
    log('结构一致：%d 个扇区' % card_secs)

    # UID 比对：确认时界面上显示的卡，和现在读卡器上的是不是同一张。
    # 不一致说明中途被调换过——默认不写，让用户决定取消还是强制写入。
    expected = str(params.get('expected_uid') or '').strip().upper()
    if expected and re.fullmatch(r'[0-9A-F]{8,14}', expected):
        if card['uid'].upper() != expected and not params.get('force'):
            log('检测到卡片被调换：确认时是 %s，现在读卡器上是 %s'
                % (expected, card['uid']))
            return {'swap_detected': True, 'expected_uid': expected,
                    'actual_uid': card['uid'], 'card': card}
        if card['uid'].upper() != expected:
            log('卡片被调换（确认时 %s，现在是 %s），已按「强制写入」继续'
                % (expected, card['uid']))

    spec = os.path.join(DUMPS, '_wspec.txt')
    with open(spec, 'w') as f:
        f.write('# 扇区 类型 密钥\n')
        for s in sorted(cands):
            for kt, k in cands[s]:
                f.write('%d %s %s\n' % (s, kt, k))

    stage('写卡')
    t_w = time.time()
    with LOCK:
        JOB['progress'] = 10
    ok, noauth, writef, blockfail = [], [], [], []
    uid_wrote = None

    def on_line(ln):
        nonlocal uid_wrote
        m = re.match(r'^WRT (\d+) OK ([AB]) ([0-9A-F]+)$', ln)
        if m:
            ok.append(int(m.group(1)))
        else:
            m = re.match(r'^WRT (\d+) (NOAUTH|WRITEF)$', ln)
            if m:
                (noauth if m.group(2) == 'NOAUTH' else writef).append(int(m.group(1)))
            else:
                m = re.match(r'^BLOCKFAIL (\d+)$', ln)
                if not m:
                    m = re.match(r'^UID ([01])$', ln)
                    if m:
                        uid_wrote = m.group(1) == '1'
                    return
                blockfail.append(int(m.group(1)))
        with LOCK:
            done = len(ok) + len(noauth) + len(writef)
            JOB['progress'] = min(68, 10 + 58.0 * done / max(total, 1))

    rc, lines = run_tool([NFCKEYS, 'write', tmp, spec], timeout=900, on_line=on_line)
    with open(os.path.join(TMP, 'last_write.log'), 'w') as f:
        f.write('\n'.join(lines))
    for ln in lines:
        if ln.startswith('ERR '):
            raise RuntimeError('写卡失败：%s' % ln[4:].strip())
    if not ok and not noauth and not writef:
        raise RuntimeError('一个扇区都没写：读卡器没响应，或卡中途离开了感应区')

    log('写入 %d/%d 个扇区（%.0f 秒）' % (len(ok), total, time.time() - t_w))
    if noauth or writef or blockfail:
        parts = []
        if noauth:
            parts.append('这些扇区的密钥试不出来：%s'
                         % ','.join(str(s) for s in sorted(noauth)))
        if writef:
            parts.append('这些扇区认证过了但写不进去（写保护 / ACL 不允许）：%s'
                         % ','.join(str(s) for s in sorted(writef)))
        if blockfail:
            parts.append('写失败的块：%s'
                         % ','.join(str(b) for b in sorted(set(blockfail))[:12]))
        raise RuntimeError('写卡不完整：\n\n' + '\n'.join(parts) +
                           '\n\n卡上数据可能是半残的。请先「读取」确认现状，再决定是否重写。')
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
    # 写完之后卡上的密钥就是 dump 里的值，但没写成功的扇区还是旧密钥，
    # 所以回读的候选密钥要把两边都带上，逐扇区试。
    t_v = time.time()
    vspec = os.path.join(DUMPS, '_vspec.txt')
    vout = os.path.join(DUMPS, '_verify.mfd')
    with open(vspec, 'w') as f:
        for s in sorted(cands):
            for kt, k in cands[s]:
                f.write('%d %s %s\n' % (s, kt, k))
    vkeys = {}
    unread = set()

    def v_on_line(ln):
        m = re.match(r'^SECTOR (\d+) ([AB]) ([0-9A-F]+)$', ln)
        if m:
            vkeys[int(m.group(1))] = (m.group(2), m.group(3))
            return
        m = re.match(r'^BLOCKFAIL (\d+)$', ln)
        if m:
            unread.add(int(m.group(1)))

    # 刚写完就回读，某些块可能瞬时读失败。读失败的块在 dump 里是全 0，
    # 直接跟源 dump 比会被误判成「没写进去」——所以：
    #   1) BLOCKFAIL 也要触发重试（之前只有「一个扇区都没读到 / ERR 行」才重试）；
    #   2) 最终仍读不回来的块单独报「读不回来」，不算进「没写进去」。
    verify_err = '没读到任何扇区'
    for attempt in (1, 2, 3):
        if os.path.exists(vout):
            os.remove(vout)
        vkeys = {}
        unread = set()
        time.sleep(0.5 * attempt)
        rc_v, vlines = run_tool([NFCKEYS, 'read', vout, vspec], timeout=300,
                                on_line=v_on_line)
        errs = [l[4:].strip() for l in vlines if l.startswith('ERR ')]
        verify_err = (errs[0] if errs else '没读到任何扇区') if not vkeys or errs else None
        if verify_err is None and not unread:
            break
        if attempt < 3:
            if verify_err:
                log('回读没成功（%s），重试第 %d 次' % (verify_err, attempt + 1))
            else:
                log('有 %d 个块没读出来（%s），重试第 %d 次'
                    % (len(unread), ','.join(str(b) for b in sorted(unread)[:8]),
                       attempt + 1))

    vdata = open(vout, 'rb').read() if os.path.exists(vout) else b''
    for junk in (spec, vspec, vout, tmp):
        try:
            os.remove(junk)
        except OSError:
            pass
    _record('verify', time.time() - t_v)
    with LOCK:
        JOB['progress'] = 100

    if verify_err:
        # 验证本身没跑成，不能说「数据不一致」——那是误报
        log('回读校验失败：%s' % verify_err)
        log('写入动作已执行（%d/%d 个扇区），但没能读回来确认，请重新读一次卡核对'
            % (len(ok), total))
        return {'verified': None, 'uid_wrote': uid_wrote, 'card': card}

    ver = vdata[:size] + b'\x00' * (size - len(vdata[:size]))
    trailers = {bl[-1] for _, bl in card_sectors(card['sak'])}
    # 尾块读回来 KeyA 恒为 0（读保护），没法逐字节比；改判「这个扇区能不能用
    # dump 里的密钥打开」——能打开就说明尾块（密钥）写对了。
    # 读不回来的块（unread）不能算「没写进去」，那只是这次没读成功，单独报。
    unreadable = sorted(b for b in unread if b not in trailers)
    diffs = [b for b in range(1, size // 16)
             if b not in trailers and b not in unread
             and data[b * 16:(b + 1) * 16] != ver[b * 16:(b + 1) * 16]]
    badkeys = []
    for s, blocks in card_sectors(card['sak']):
        t = blocks[-1] * 16
        want = {('A', data[t:t + 6].hex().upper()),
                ('B', data[t + 10:t + 16].hex().upper())}
        if vkeys.get(s) not in want:
            badkeys.append(s)
    same = not diffs and not badkeys and not unreadable
    if diffs:
        log('没写进去的块：%s' % ','.join(str(b) for b in diffs[:12])
            + ('' if len(diffs) <= 12 else ' …共 %d 块' % len(diffs)))
    if badkeys:
        log('密钥没写成 dump 里的值的扇区：%s' % ','.join(str(s) for s in badkeys))
    if unreadable:
        log('这些块读不回来，无法确认是否写成功：%s'
            % ','.join(str(b) for b in unreadable[:12]))
    # 只比 UID 本身（4 字节；7 字节级联卡取到 BCC 前）。块 0 的 BCC 和第 5~15 字节
    # 由卡自己维护，魔术卡写 UID 后会重算，拿整块 16 字节比会误报没写进去。
    def uid_part(blk):
        if not blk:
            return b''
        return blk[0:10] if blk[0] == 0x88 else blk[0:4]
    uid_src, uid_now = uid_part(data[:16]), uid_part(ver[:16])
    uid_ok = bool(uid_now) and uid_now == uid_src
    log('数据校验（不含块 0 和尾块）：%s' % ('一致 ✓' if not diffs else '不一致'))
    log('扇区密钥校验：%s' % ('全部写成 dump 里的值 ✓' if not badkeys else '不一致'))
    log('UID 对比：dump %s / 卡上 %s' % (
        ' '.join('%02X' % b for b in uid_src), ' '.join('%02X' % b for b in uid_now)))
    if not uid_ok:
        log('UID 没写进去：这张不是魔术卡（普通卡 block 0 只读），门禁若校验 UID 就刷不开')
    return {'verified': same, 'uid_wrote': uid_ok, 'card': card,
            'diff_blocks': diffs[:24], 'badkey_sectors': badkeys,
            'unreadable_blocks': unreadable[:24]}



def collect_format_keys(card, params):
    """收集每个扇区的候选密钥，按「最可能对」排序。

    顺序：用户在「已知密钥」里填的 > 这张卡之前读出的密钥 > 常见默认密钥表。
    每把密钥 A/B 两种类型都试——很多国产卡只有 KeyB 能开（实测就是这样）。
    """
    valid = [s for s, _ in card_sectors(card['sak'])]
    out = {s: [] for s in valid}

    def add(s, kt, k):
        if s not in out or not k:
            return
        item = (kt, str(k).upper())
        if item not in out[s]:
            out[s].append(item)

    # 1) 用户在「已知密钥」里填的
    text = (params or {}).get('keys')
    if text and text.strip():
        try:
            km, _ = expand_user_keys(parse_user_keys(text), card['sak'])
            for s, v in km.items():
                add(s, 'A', v['a'])
                add(s, 'B', v['b'])
        except RuntimeError as e:
            log('「已知密钥」里的内容用不上：%s' % str(e).split('\n')[0])

    # 2) 这张卡之前读出来的密钥。dump 的尾块里就带着（读卡时 mfoc/nfckeys 回填过），
    #    所以直接按 UID 找同卡的 dump，从尾块取密钥——不再依赖 sidecar json。
    seen = set()
    for d in (TMP, DUMPS):
        try:
            names = sorted(os.listdir(d), reverse=True)
        except OSError:
            continue
        for fn in names:
            fp = os.path.join(d, fn)
            low = fn.lower()
            if low.endswith(('.mfd', '.dump')):
                if fp in seen:
                    continue
                seen.add(fp)
                try:
                    with open(fp, 'rb') as f:
                        raw = f.read()
                except OSError:
                    continue
                if not dump_uid_matches(raw, card['uid']):
                    continue
                for s, v in sector_keys(raw).items():
                    add(int(s), 'A', v['a'])
                    add(int(s), 'B', v['b'])
            elif low.endswith('.mfd.json'):
                # 老版本留下的 sidecar：还认，只是不再新生成
                try:
                    with open(fp) as f:
                        meta = json.load(f)
                except Exception:
                    continue
                if (meta.get('card') or {}).get('uid') != card['uid']:
                    continue
                for s, v in norm_keys(meta.get('keys')).items():
                    if str(s).isdigit():
                        add(int(s), 'A', v['a'])
                        add(int(s), 'B', v['b'])

    # 3) 常见默认密钥表，A/B 都试
    for s in valid:
        for k in pn532.COMMON_KEYS:
            h = k.hex().upper()
            add(s, 'A', h)
            add(s, 'B', h)
    return out


def do_format(params):
    """把卡抹成空白：数据块全 00，每个扇区密钥回 FFFFFFFFFFFF，ACL 回默认。

    用 nfckeys 的 format 模式逐扇区处理：每个扇区把候选密钥逐个试（先 A 后 B），
    认证过就把该扇区抹掉，认证不过 / 写不进去就报出来继续下一个扇区。

    不用 nfc-mfclassic 的 f 模式，因为：它只认一套密钥文件，混合密钥卡上加密扇区
    必然写不进去却仍返回 0；它的写循环从块 4 起步，扇区 0 永远抹不掉。
    """
    stage('找卡')
    card = scan_card()
    if not card:
        raise RuntimeError('没有检测到卡，请把要抹除的卡放到线圈上')
    if card['sak'] == 0x20:
        raise RuntimeError('这是 CPU 卡（ISO14443-4），不能格式化')
    log('找到卡：%s  %s' % (card['uid'], card['type']))
    if not NFCKEYS:
        raise RuntimeError('nfckeys 未找到：先运行 scripts/install_deps.sh（会编译到 bin/nfckeys）')
    size = {0x09: 320, 0x08: 1024, 0x18: 4096}.get(card['sak'])
    if size is None:
        raise RuntimeError('SAK=0x%02X 不是 MIFARE Classic（1K/4K/Mini），不能格式化'
                           % card['sak'])

    stage('准备密钥')
    cands = collect_format_keys(card, params)
    total = len(cands)
    log('每个扇区最多 %d 个候选密钥' % max(len(v) for v in cands.values()))

    spec = os.path.join(DUMPS, '_fmtspec.txt')
    with open(spec, 'w') as f:
        f.write('# 扇区 类型 密钥\n')
        for s in sorted(cands):
            for kt, k in cands[s]:
                f.write('%d %s %s\n' % (s, kt, k))

    stage('抹除')
    with LOCK:
        JOB['progress'] = 10
    ok, noauth, writef, skipped, blockfail = [], [], [], [], []

    def on_line(ln):
        m = re.match(r'^FMT (\d+) OK ([AB]) ([0-9A-F]+)$', ln)
        if m:
            ok.append(int(m.group(1)))
        else:
            m = re.match(r'^FMT (\d+) (NOAUTH|WRITEF|SKIP)$', ln)
            if m:
                {'NOAUTH': noauth, 'WRITEF': writef, 'SKIP': skipped}[m.group(2)].append(
                    int(m.group(1)))
            else:
                m = re.match(r'^BLOCKFAIL (\d+)$', ln)
                if not m:
                    return
                blockfail.append(int(m.group(1)))
        with LOCK:
            done = len(ok) + len(noauth) + len(writef) + len(skipped)
            JOB['progress'] = min(92, 10 + 80.0 * done / max(total, 1))

    t0 = time.time()
    rc, lines = run_tool([NFCKEYS, 'format', spec], timeout=900, on_line=on_line)
    for ln in lines:
        if ln.startswith('ERR '):
            raise RuntimeError('抹除失败：%s' % ln[4:].strip())
    if not ok and not noauth and not writef:
        raise RuntimeError('一个扇区都没处理：读卡器没响应，或卡中途离开了感应区')
    log('抹除 %d/%d 个扇区（%.0f 秒）' % (len(ok), total, time.time() - t0))
    if noauth:
        log('密钥试不出来的扇区：%s' % ','.join(str(s) for s in sorted(noauth)))
    if writef:
        log('认证过了但写不进去的扇区（写保护 / ACL 不允许）：%s'
            % ','.join(str(s) for s in sorted(writef)))
    if blockfail:
        log('写失败的块：%s' % ','.join(str(b) for b in sorted(set(blockfail))[:12]))

    # 回读验证：抹成功的扇区现在应该能用出厂密钥打开，且数据块全 0
    stage('回读验证')
    log('用出厂密钥读一遍确认')
    vspec = os.path.join(DUMPS, '_fmtvspec.txt')
    vout = os.path.join(DUMPS, '_fmtv.mfd')
    with open(vspec, 'w') as f:
        for s in sorted(cands):
            f.write('%d A FFFFFFFFFFFF\n' % s)
            f.write('%d B FFFFFFFFFFFF\n' % s)

    def v_on_line(ln, sink):
        m = re.match(r'^SECTOR (\d+) ([AB]) ', ln)
        if m:
            sink.add(int(m.group(1)))

    # 刚写完尾块就读回，可能撞上串口还没释放 / 卡还没稳，失败要重试。
    # 关键：验证本身没跑成时绝不能报「密钥没回到出厂值」——那是误报。
    opened, verify_err = set(), '没读到任何扇区'
    for attempt in (1, 2):
        if os.path.exists(vout):
            os.remove(vout)
        opened = set()
        time.sleep(0.5)
        rc_v, vlines = run_tool([NFCKEYS, 'read', vout, vspec], timeout=300,
                                on_line=lambda ln: v_on_line(ln, opened))
        errs = [l[4:].strip() for l in vlines if l.startswith('ERR ')]
        if opened and not errs:
            verify_err = None
            break
        verify_err = errs[0] if errs else '没读到任何扇区'
        if attempt == 1:
            log('回读没成功（%s），重试一次' % verify_err)

    # 先把 dump 读进内存再清理临时文件（否则 dirty 会被算成空）
    vdata = open(vout, 'rb').read() if os.path.exists(vout) else b''

    for junk in (spec, vspec, vout):
        try:
            os.remove(junk)
        except OSError:
            pass
    with LOCK:
        JOB['progress'] = 100

    if verify_err:
        log('回读验证失败：%s' % verify_err)
        log('抹除动作已执行（%d/%d 个扇区），但没能读回来确认，请重新读一次卡核对'
            % (len(ok), total))
        return {'ok': False, 'card': card, 'verify_failed': True,
                'verify_error': verify_err, 'dirty': [],
                'formatted_sectors': sorted(ok),
                'noauth_sectors': sorted(noauth), 'writefail_sectors': sorted(writef)}

    data = vdata[:size] + b'\x00' * (size - len(vdata[:size]))
    trailers = {bl[-1] for _, bl in card_sectors(card['sak'])}
    dirty = [b for b in range(1, size // 16)
             if b not in trailers and any(data[b * 16:(b + 1) * 16])]
    locked = sorted(set(cands) - opened)      # 出厂密钥打不开 = 密钥没回到出厂值
    allok = not dirty and not locked
    if allok:
        log('结果：全部为 00，密钥回到出厂值 ✓')
    else:
        if dirty:
            log('还有 %d 个块没清掉（%s）'
                % (len(dirty), ','.join(str(b) for b in dirty[:8])))
        if locked:
            log('密钥没回到出厂值的扇区：%s' % ','.join(str(s) for s in locked))
    return {'ok': allok, 'card': card, 'dirty': dirty[:24], 'locked_sectors': locked,
            'noauth_sectors': sorted(noauth), 'writefail_sectors': sorted(writef),
            'formatted_sectors': sorted(ok)}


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
                html = open(os.path.join(CODE, 'static', 'index.html'), 'rb').read()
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
                # 尾块就是权威密钥表（读卡时 mfoc/nfckeys 把解出来的 KeyA/KeyB 都回填了），
                # UID/SAK/ATQA 又都在块 0 里——单个 .mfd/.dump 自己就够了。
                keys = sector_keys(data)
                card = None
                if len(data) >= 16:
                    seven = data[0] == 0x88
                    card = {'uid': uid_from_dump(data),
                            'sak': data[10] if seven else data[5],
                            'atqa': (data[11:13] if seven else data[6:8]).hex().upper()}
                side = fp + '.json'
                if os.path.exists(side):
                    # 老版本留下的 sidecar：仍然读（补块 0 里没有的信息、尾块为空的密钥），
                    # 只是不再新生成
                    try:
                        meta = json.load(open(side))
                    except Exception:
                        meta = {}
                    card = dict(card or {}, **(meta.get('card') or {}))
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
                                    'POSIX path of (choose file name with prompt "另存为 dump 文件" '
                                    'default name "%s" default location (POSIX file "%s"))'
                                    % (osa_path(default), osa_path(dialog_dir()))],
                                   capture_output=True, text=True)
                if r.returncode != 0:
                    return self._send(200, {'ok': False})
                dst = r.stdout.strip()
                if not dst:
                    return self._send(200, {'ok': False})
                if not dst.lower().endswith(('.mfd', '.dump')):
                    dst += '.mfd'
                # 只拷 dump 本身：密钥在尾块里，不再跟着复制 sidecar json
                shutil.copy(src, dst)
                remember_dir(dst)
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
            if p == '/api/readkeys':
                ok = start_job(lambda: do_read_keys(b))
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
                                    % osa_path(dialog_dir())],
                                   capture_output=True, text=True)
                if r.returncode != 0:
                    return self._send(200, {'cancelled': True})
                path = r.stdout.strip()
                if not os.path.exists(path):
                    return self._send(200, {'error': '文件不存在：' + path})
                remember_dir(path)
                sz = os.path.getsize(path)
                if sz not in (320, 1024, 4096):
                    return self._send(200, {'error': 'dump 大小 %d 字节，不是 MIFARE Classic 的完整镜像'
                                                     '（应为 320 / 1024 / 4096 字节）' % sz})
                return self._send(200, {'path': path, 'size': sz})
            if p == '/api/import':
                r = subprocess.run(['osascript', '-e',
                                    'POSIX path of (choose file with prompt "选择 dump 文件" '
                                    'default location POSIX file "%s")' % osa_path(dialog_dir())],
                                   capture_output=True, text=True)
                if r.returncode != 0:
                    return self._send(200, {'ok': False})
                src = r.stdout.strip()
                dst = os.path.join(DUMPS, os.path.basename(src))
                shutil.copy(src, dst)
                remember_dir(src)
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
