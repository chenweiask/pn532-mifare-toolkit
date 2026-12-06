#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重新生成 README 里的界面截图 docs/screenshot.png。

不需要读卡器：往真实的 static/index.html 里塞一份演示数据，用无头 Chrome 按
应用默认窗口大小截一张图。界面改了以后跑一次，截图就跟着最新版走：

    python3 tools/screenshot.py                 # 1240x940 @2x → docs/screenshot.png
    python3 tools/screenshot.py 1440 960        # 换窗口大小（逻辑像素）
    python3 tools/screenshot.py 1240 940 1      # 第三个参数是缩放倍数（默认 2）

依赖：本机装了 Chrome / Chromium / Edge 任意一个即可，不用联网、不碰 dumps/。
"""
import json
import os
import shutil
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.join(REPO, 'tmp', 'shot')
# app.py 在 import 时就会建 dumps/：把它指到 tmp/ 下，别碰真实数据目录
os.environ.setdefault('NFC_HOME', os.path.join(TMP, 'home'))
sys.path.insert(0, REPO)
import app  # noqa: E402  借它的 uid_from_dump / sector_keys，和界面保持同一套解析

CHROMES = [
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium',
    '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
    shutil.which('chromium'), shutil.which('google-chrome'),
]

KA_VENDOR = bytes.fromhex('CCC6BB050624')
KB_VENDOR = bytes.fromhex('A0A1A2A3A4A5')
ACCESS = bytes.fromhex('FF078069')
FACTORY = bytes.fromhex('FFFFFFFFFFFF')


def demo_dump():
    """造一张长得像真卡的 1K dump：扇区 0 出厂密钥，其余扇区 A/B 两把厂商密钥。"""
    data = bytearray(1024)
    uid = bytes([0x11, 0x22, 0x33, 0x44])
    bcc = uid[0] ^ uid[1] ^ uid[2] ^ uid[3]
    # 块 0：UID + BCC + SAK 08 + ATQA 0400 + 厂商数据
    data[0:16] = uid + bytes([bcc, 0x08, 0x04, 0x00]) + bytes.fromhex('626364656667') + b'\x00\x00'
    for s in range(16):
        t = ((s + 1) * 4 - 1) * 16          # 每个扇区的尾块
        data[t:t + 16] = (FACTORY + ACCESS + FACTORY) if s == 0 else (KA_VENDOR + ACCESS + KB_VENDOR)
    for blk, txt in ((4, 'MIFARE 1K DEMO'), (5, 'CARD NO. 11223344'), (6, '2026-12-06 16:40'),
                     (8, 'ACCESS LEVEL: 03'), (9, 'VALID TO 2027-06'), (10, 'DEPT: R&D / LAB')):
        b = txt.encode('ascii')[:16]
        data[blk * 16:blk * 16 + len(b)] = b
    return bytes(data)


def demo_job():
    """一份读卡完成后的 JOB，字段和 app.py 的 do_read() 返回值一致。"""
    dump = demo_dump()
    card = {'uid': app.uid_from_dump(dump), 'sak': dump[5],
            'atqa': dump[6:8].hex().upper(), 'type': 'MIFARE Classic 1K'}
    keys = {str(s): v for s, v in sorted(app.sector_keys(dump, card['sak']).items())}
    # 日志用 app.py 里真实的措辞（log()/stage() 的格式：时间 + 两个空格 + 内容）
    log = [
        '16:39:41  检查读卡器 ...',
        '16:39:41  读卡器正常（PN532 v1.6 (IC 0x32)）',
        '16:39:41  【找卡】',
        '16:39:42  找到卡：%s  %s' % (card['uid'], card['type']),
        '16:39:42  【破解密钥（最慢的一步）】',
        '16:39:47  已拿到 36/64 块（5 秒）',
        '16:39:53  已拿到 52/64 块（11 秒）',
        '16:40:00  已拿到 64/64 块（18 秒）',
        '16:40:01  密钥：16 个扇区 KeyA/KeyB 两把都拿到，0 个只有一把',
        '16:40:01  破解完成：64/64 块',
        '16:40:02  数据已就绪（要留存点「保存为 dump…」）',
    ]
    return {'id': 7, 'state': 'done', 'progress': 100, 'phase': '', 'error': None, 'log': log,
            'result': {'file': 'card_%s_20261206-164003.mfd' % card['uid'], 'card': card,
                       'dump': dump.hex(), 'size': 1024, 'blocks': 64, 'need': 64,
                       'complete': True, 'keys': keys, 'mode': 'crack'}}


HARNESS = """
<script>
(async function(){
  // 截图用：弹窗会卡住无头浏览器，直接吞掉；/api/status、/api/job 换成演示数据
  window.alert = function(){}; window.confirm = function(){ return false; };
  const JOBSTATE = __JOB__;
  const realFetch = window.fetch.bind(window);
  const jr = o => new Response(JSON.stringify(o), {headers:{'Content-Type':'application/json'}});
  window.fetch = function(u, o){
    const s = String(u);
    if (s.indexOf('/api/status') === 0)
      return Promise.resolve(jr({device:'/dev/tty.usbserial-A10NLQ2P',
                                 firmware:'PN532 v1.6 (IC 0x32)', ok:true, job:JOBSTATE}));
    if (s.indexOf('/api/job') === 0) return Promise.resolve(jr(JOBSTATE));
    return realFetch(u, o);
  };
  refreshStatus();
  await new Promise(r => setTimeout(r, 30));   // 等 refreshStatus 的 await 落地
  // 照 poll() 的 done 分支把成品状态画上去：卡片信息、扇区表、日志、进度
  const R = JOBSTATE.result;
  LAST = R; CURFILE = R.file;
  applyResult(R);
  setBusy(false);
  const log = document.getElementById('log');
  log.innerHTML = JOBSTATE.log.map(l=>{
    const e = esc(l);
    return l.includes('【') ? '<span class="stg">' + e + '</span>' : e;
  }).join('\\n');
  log.scrollTop = log.scrollHeight;
  document.getElementById('stateTxt').textContent = '完成';
  document.getElementById('bar').style.width = '100%';
  document.getElementById('pmeta').textContent = '已完成';
  document.getElementById('ptime').textContent = '用时 43 秒';
})().catch(function(e){ document.title = 'SCREENSHOT-ERR: ' + e.message; });
</script>
"""


def build_page(job):
    html = open(os.path.join(REPO, 'static', 'index.html'), encoding='utf-8').read()
    inject = HARNESS.replace('__JOB__', json.dumps(job, ensure_ascii=False))
    return html.replace('</body>', inject + '\n</body>')


def main():
    w = int(sys.argv[1]) if len(sys.argv) > 1 else 1240
    h = int(sys.argv[2]) if len(sys.argv) > 2 else 940
    scale = int(sys.argv[3]) if len(sys.argv) > 3 else 2
    chrome = next((c for c in CHROMES if c and os.path.exists(c)), None)
    if not chrome:
        sys.exit('没找到 Chrome / Chromium / Edge：装一个，或者自己传一张截图进 docs/')

    shutil.rmtree(TMP, ignore_errors=True)
    os.makedirs(TMP, exist_ok=True)
    page = os.path.join(TMP, 'index.html')
    with open(page, 'w', encoding='utf-8') as f:
        f.write(build_page(demo_job()))

    raw = os.path.join(TMP, 'screen.png')
    profile = os.path.join(TMP, 'chrome-profile')
    cmd = [chrome, '--headless=new', '--disable-gpu', '--hide-scrollbars',
           '--force-device-scale-factor=%d' % scale,
           '--window-size=%d,%d' % (w, h),
           '--virtual-time-budget=8000',
           '--user-data-dir=' + profile,
           '--screenshot=' + raw,
           'file://' + page]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if not os.path.exists(raw) or os.path.getsize(raw) == 0:
        sys.exit('截图失败：Chrome 没写出文件（检查一下 Chrome 能不能跑无头模式）')

    dst = os.path.join(REPO, 'docs', 'screenshot.png')
    shutil.copy(raw, dst)
    shutil.rmtree(profile, ignore_errors=True)
    print('wrote %s（%dx%d @%dx，%.0f KB）'
          % (os.path.relpath(dst, REPO), w, h, scale, os.path.getsize(dst) / 1024))


if __name__ == '__main__':
    main()
