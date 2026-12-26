#!/usr/bin/env python3
"""Refresh UHD (卫视真4K) signed URLs and merge into live.m3u.

Architecture (single subscription address, unchanged):
- live_base.m3u : static selection output (6h workflow), internal base only.
- live.m3u      : THE subscription. Base entries + 超高清 group on top,
                  refreshed every 20 min by uhd-refresh workflow.
Signed URLs from 中国视听 columnId=350 expire in ~1h. On API failure we
still merge static UHD lines; if base is missing/short we keep the
previous live.m3u untouched (never commit an empty/broken playlist).
"""
from __future__ import annotations
import argparse, base64, json, os, re, sys, time
import urllib.parse, urllib.request

API_URL = 'https://api.chinaaudiovisual.cn/column/getColumnAllList'
API_URL_ALT = 'https://api.chinaaudiovisual.cn/column/getColumnList'
API_VISITOR_URL = 'https://api.chinaaudiovisual.cn/web/user/getVisitor'
API_KEY = b'01234567890123450123456789012345'
API_UA = 'okhttp/3.11.0'
REFERER = 'https://api.chinaaudiovisual.cn/'
ALIPLAYER_UA = ('aliplayer(appv=1.1.4&av=7.2.0&av2=7.2.0&os=android&ov=7.1.1'
                '&dm=sdk_google_phone_armv7)')
UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/120.0 Safari/537.36')

# 真4K 10台. static: 官方静态源(免签名,首选); api_key: 接口标题匹配词
CHANNELS = [
    ('北京卫视4K', '北京卫视', None),
    ('东方卫视4K', '东方卫视', None),
    ('江苏卫视4K', '江苏卫视', None),
    ('浙江卫视4K', '浙江卫视', 'http://ali-xwl.cztv.com/live/channel4k2160p.m3u8'),
    ('江西卫视4K', '江西卫视', 'https://play4k-live-hls.jxtvcn.com.cn/live-city/tv_jxtv1.m3u8'),
    ('山东卫视4K', '山东卫视', None),
    ('重庆卫视4K', '重庆卫视', 'https://lwhtest.cbgcloud.cn/live/cqtv_4k_test.m3u8'),
    ('贵州卫视4K', '贵州卫视', 'https://gc6b9g2jvpee.gzstv.com/live/20261203zbtest_4K.m3u8'),
    ('深圳卫视4K', '深圳卫视', None),
    ('河北卫视4K', '河北卫视', 'https://event.pull.hebtv.com/live/live101.m3u8'),
]
STATIC_FALLBACK = {'深圳卫视4K': 'http://livepull-tcyzb.sztv.com.cn/4KBack.m3u8'}
# 静态首选(免签名最稳): 接口只作其余台
STATIC_PREFERRED = {'江西卫视4K', '重庆卫视4K', '贵州卫视4K', '河北卫视4K', '浙江卫视4K'}

# --- pure-python AES-256-ECB for request sign (no third-party deps) ---
_SBOX = (99,124,119,123,242,107,111,197,48,1,103,43,254,215,171,118,202,130,201,125,250,89,71,240,173,212,162,175,156,164,114,192,183,253,147,38,54,63,247,204,52,165,229,241,113,216,49,21,4,199,35,195,24,150,5,154,7,18,128,226,235,39,178,117,9,131,44,26,27,110,90,160,82,59,214,179,41,227,47,132,83,209,0,237,32,252,177,91,106,203,190,57,74,76,88,207,208,239,170,251,67,77,51,133,69,249,2,127,80,60,159,168,81,163,64,143,146,157,56,245,188,182,218,33,16,255,243,210,205,12,19,236,95,151,68,23,196,167,126,61,100,93,25,115,96,129,79,220,34,42,144,136,70,238,184,20,222,94,11,219,224,50,58,10,73,6,36,92,194,211,172,98,145,149,228,121,231,200,55,109,141,213,78,169,108,86,244,234,101,122,174,8,186,120,37,46,28,166,180,198,232,221,116,31,75,189,139,138,112,62,181,102,72,3,246,14,97,53,87,185,134,193,29,158,225,248,152,17,105,217,142,148,155,30,135,233,206,85,40,223,140,161,137,13,191,230,66,104,65,153,45,15,176,84,187,22)
_RCON = (1,2,4,8,16,32,64,128,27,54)
def _xtime(a): return (a << 1 ^ 283) & 255 if a & 128 else a << 1 & 255
def _rk(key):
    w = [int.from_bytes(key[i:i+4], 'big') for i in range(0, 32, 4)]
    for i in range(8, 60):
        t = w[i-1]
        if i % 8 == 0:
            t = (_SBOX[t>>16&255]<<24 | _SBOX[t>>8&255]<<16 | _SBOX[t&255]<<8 | _SBOX[t>>24&255]) ^ (_RCON[i//8-1]<<24)
        elif i % 8 == 4:
            t = _SBOX[t>>24&255]<<24 | _SBOX[t>>16&255]<<16 | _SBOX[t>>8&255]<<8 | _SBOX[t&255]
        w.append(w[i-8] ^ t)
    return [b''.join(x.to_bytes(4,'big') for x in w[i:i+4]) for i in range(0,60,4)]
def _enc(rk, block):
    s = bytearray(block)
    for i in range(16): s[i] ^= rk[0][i]
    for rnd in range(1,14):
        for i in range(16): s[i] = _SBOX[s[i]]
        s[1],s[5],s[9],s[13] = s[5],s[9],s[13],s[1]
        s[2],s[6],s[10],s[14] = s[10],s[14],s[2],s[6]
        s[3],s[7],s[11],s[15] = s[15],s[3],s[7],s[11]
        for c in range(4):
            a0,a1,a2,a3 = s[4*c],s[4*c+1],s[4*c+2],s[4*c+3]
            s[4*c] = _xtime(a0)^(_xtime(a1)^a1)^a2^a3
            s[4*c+1] = a0^_xtime(a1)^(_xtime(a2)^a2)^a3
            s[4*c+2] = a0^a1^_xtime(a2)^(_xtime(a3)^a3)
            s[4*c+3] = _xtime(a0)^a0^a1^a2^_xtime(a3)
        for i in range(16): s[i] ^= rk[rnd][i]
    for i in range(16): s[i] = _SBOX[s[i]]
    s[1],s[5],s[9],s[13] = s[5],s[9],s[13],s[1]
    s[2],s[6],s[10],s[14] = s[10],s[14],s[2],s[6]
    s[3],s[7],s[11],s[15] = s[15],s[3],s[7],s[11]
    for i in range(16): s[i] ^= rk[14][i]
    return bytes(s)
def _sign(url, params):
    qs = '&'.join('%s=%s' % (k, urllib.parse.quote_plus(str(params[k]), safe='*')) for k in sorted(params))
    plain = json.dumps({'time': str(int(time.time()*1000)), 'params': qs, 'url': url},
                       separators=(',',':'), ensure_ascii=False)
    plain = plain.replace('&','\\u0026').replace('=','\\u003d').replace('<','\\u003c').replace('>','\\u003e')
    data = plain.encode(); pad = 16 - len(data) % 16; data += bytes([pad])*pad
    rk = _rk(API_KEY)
    return base64.b64encode(b''.join(_enc(rk, data[i:i+16]) for i in range(0,len(data),16))).decode()

def _post(url, params):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(params).encode(), method='POST',
        headers={'sign': _sign(url, params), 'Content-Type': 'application/x-www-form-urlencoded',
                 'User-Agent': API_UA})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=10) as r:
        return json.loads(r.read(1024*1024).decode('utf-8','replace'))

def fetch_api_urls():
    """Return {channel_name: signed_url}. Raises on failure."""
    token = ''
    try:
        p = _post(API_VISITOR_URL, {})
        if p.get('code') == 0 and isinstance(p.get('data'), dict):
            token = str(p['data'].get('token') or '')
    except Exception as e:
        print('visitor token failed:', type(e).__name__, str(e)[:120])
    params = {'columnId':'350','cityId':'0','provinceId':'0','version':'1.1.4','token':token}
    payload = _post(API_URL, params)
    if payload.get('code') != 0 or not isinstance(payload.get('data'), list):
        alt = _post(API_URL_ALT, params)
        if alt.get('code') == 0 and isinstance(alt.get('data'), list):
            payload = alt
    if payload.get('code') != 0 or not isinstance(payload.get('data'), list):
        raise RuntimeError('api bad payload code=%s msg=%s' % (payload.get('code'), str(payload.get('msg'))[:80]))
    found = {}
    for item in payload['data']:
        ma = item.get('mediaAsset') or {}
        title, url = str(ma.get('title') or ''), str(ma.get('url') or '')
        if not title or not url.startswith(('http://','https://')):
            continue
        for name, key, _ in CHANNELS:
            if key in title and name not in found:
                found[name] = url
    return found

def headers_for(name, url, from_api):
    host = (urllib.parse.urlsplit(url).hostname or '').lower()
    ua = ALIPLAYER_UA if host == 'play4k-live-hls.jxtvcn.com.cn' else UA
    ref = REFERER if (from_api or host in ('play4k-live-hls.jxtvcn.com.cn','lwhtest.cbgcloud.cn')) else None
    return ua, ref

def uhd_entries(api_urls):
    lines, got = [], []
    for name, _key, static in CHANNELS:
        if name in STATIC_PREFERRED and static:
            url, from_api = static, False
        elif api_urls.get(name):
            url, from_api = api_urls[name], True
        elif static or STATIC_FALLBACK.get(name):
            url, from_api = static or STATIC_FALLBACK[name], False
        else:
            continue
        ua, ref = headers_for(name, url, from_api)
        lines.append('#EXTINF:-1 tvg-name="%s" group-title="超高清",%s' % (name, name))
        lines.append('#EXTVLCOPT:http-user-agent=%s' % ua)
        if ref:
            lines.append('#EXTVLCOPT:http-referrer=%s' % ref)
        lines.append(url)
        got.append(name + ('(签名)' if from_api else '(静态)'))
    return lines, got

def read_base(path):
    text = open(path, encoding='utf-8', errors='replace').read()
    lines = text.splitlines()
    header = lines[0] if lines and lines[0].startswith('#EXTM3U') else '#EXTM3U'
    body, skip = [], False
    for ln in lines[1:]:
        if ln.startswith('#EXTINF'):
            skip = 'group-title="超高清"' in ln
        if skip:
            if ln and not ln.startswith('#'):
                skip = False
            continue
        if ln.strip():
            body.append(ln)
    count = sum(1 for ln in body if ln.startswith('#EXTINF'))
    return header, body, count

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--probe', action='store_true')
    ap.add_argument('--base', default='live_base.m3u')
    ap.add_argument('--out', default='live.m3u')
    args = ap.parse_args()
    try:
        api_urls = fetch_api_urls()
        print('API OK, signed channels:', len(api_urls), sorted(api_urls))
        for n, u in sorted(api_urls.items()):
            print(' ', n, urllib.parse.urlsplit(u).hostname)
    except Exception as e:
        api_urls = {}
        print('API FAIL:', type(e).__name__, str(e)[:200])
    if args.probe:
        lines, got = uhd_entries(api_urls)
        print('UHD entries would be:', len(got), got)
        return 0 if api_urls else 2
    base_path = args.base if os.path.exists(args.base) else args.out
    header, body, count = read_base(base_path)
    print('base', base_path, 'entries', count)
    if count < 500:
        print('base too short, keep previous', args.out, 'untouched')
        return 0
    lines, got = uhd_entries(api_urls)
    print('UHD merged:', len(got), got)
    if len(got) < 4:
        print('UHD too few, degrade to pure static base')
        lines = []
    out = [header] + lines + body
    tmp = args.out + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(out) + '\n')
    os.replace(tmp, args.out)
    total = sum(1 for ln in out if ln.startswith('#EXTINF'))
    print('wrote', args.out, 'total entries', total)
    return 0

if __name__ == '__main__':
    sys.exit(main())
