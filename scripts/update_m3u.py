#!/usr/bin/env python3
import concurrent.futures
import datetime
import ipaddress
import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict

EPG_URL = "https://live.fanmingming.cn/e.xml"
LOGO_BASE = "https://live.fanmingming.cn/tv/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"

TIMEOUT_FETCH = 15
TIMEOUT_CHECK = 4.0
MAX_WORKERS = 48
MAX_URLS_PER_CHANNEL_LIVE = 1
MAX_URLS_PER_CHANNEL_FULL = 2
MAX_CHECK_CANDIDATES = 1800

GROUP_ORDER = ["央视频道", "卫视频道", "港澳台频道", "地方频道"]

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE

HK_MO_TW_KW = re.compile(
    r"(香港|澳门|澳門|台湾|台灣|港澳台|TVB|翡翠|明珠|J2|TVB星河|无线|無綫|HOY|ViuTV|Viu|RTHK|港台|"
    r"凤凰|鳳凰|澳亚|澳亞|莲花|蓮花|澳视|澳視|民视|民視|中视|中視|华视|華視|台视|台視|公视|公視|"
    r"东森|東森|三立|TVBS|年代|纬来|緯來|中天|八大|非凡|大爱|大愛|好消息|壹新闻|壹新聞|镜电视|鏡電視|"
    r"龙祥|龍祥|靖天|爱尔达|愛爾達|NOW新闻|NOW財經|有线|有線|开电视|開電視|星卫|星衛)",
    re.I,
)
CCTV_KW = re.compile(r"^(CCTV|CGTN|中央|央视|CETV|中国教育)", re.I)
SATELLITE_KW = re.compile(r"卫视|衛視", re.I)
LOCAL_KW = re.compile(
    r"(北京|天津|上海|重庆|重慶|广东|廣東|珠江|深圳|广州|廣州|浙江|杭州|宁波|江苏|江蘇|南京|苏州|"
    r"湖南|长沙|湖北|武汉|福建|厦门|福州|山东|濟南|济南|青岛|四川|成都|陕西|西安|河南|郑州|"
    r"辽宁|沈阳|大连|黑龙江|哈尔滨|吉林|长春|安徽|合肥|江西|南昌|广西|南宁|海南|三亚|海口|"
    r"贵州|贵阳|云南|昆明|山西|太原|河北|石家庄|内蒙古|呼和浩特|新疆|西藏|青海|宁夏|甘肃|兰州|"
    r"都市|新闻|影视频道|影视|综合|公共|经济|科教|法治|体育|少儿|文旅|生活|民生|财经|频道)",
    re.I,
)
BAD_KW = re.compile(r"(测试|购物|購物|彩票|成人|18\+|福利|色情|美女|直播带货|广告)", re.I)

RES_RE = re.compile(r"RESOLUTION=(\d+)x(\d+)", re.I)
BW_RE = re.compile(r"(?:AVERAGE-)?BANDWIDTH=(\d+)", re.I)


def is_ipv6_url(url: str) -> bool:
    try:
        host = urllib.parse.urlparse(url).hostname or ""
        if ":" in host:
            ipaddress.IPv6Address(host)
            return True
    except Exception:
        pass
    return False


def classify_channel(name: str, orig_group: str) -> str | None:
    if BAD_KW.search(name) or BAD_KW.search(orig_group):
        return None
    if CCTV_KW.search(name) or "央视" in orig_group or "央视频道" in orig_group or "CCTV" in orig_group.upper():
        if "CCTV" in name.upper() or "CGTN" in name.upper() or "央视" in name or "中央" in name or "CETV" in name.upper():
            return "央视频道"
    if HK_MO_TW_KW.search(name) or re.search(r"(香港|澳门|澳門|台湾|台灣|港澳台|HK|MO|TW)", orig_group, re.I):
        return "港澳台频道"
    if SATELLITE_KW.search(name):
        return "卫视频道"
    if LOCAL_KW.search(name) or re.search(r"(地方|省内|市级|其他频道|地方台)", orig_group):
        return "地方频道"
    return None


def hint_quality_score(raw_name: str, url: str) -> int:
    s = f"{raw_name} {url}".lower()
    if any(k in s for k in ("4k", "2160p", "2160", "uhd")):
        return 400
    if any(k in s for k in ("1080p", "1080", "fhd", "蓝光", "超清", "12m", "8m")):
        return 300
    if any(k in s for k in ("720p", "720", "hd", "高清")):
        return 200
    if any(k in s for k in ("576p", "480p", "sd", "标清", "流畅")):
        return 50
    return 100


def normalize_name(name: str) -> str:
    n = name.strip()
    n = re.sub(r"\s+", " ", n)
    # Remove trailing quality / backup / IP tags
    n = re.sub(
        r"[\[\(（](?:HD|FHD|4K|UHD|8K|高清|超清|蓝光|标清|流畅|备用|主|备|IPv4|IPv6|v4|v6|\d+p|\d+M|HEVC|H\.?26[45])[\]\)）]",
        "",
        n,
        flags=re.I,
    )
    n = re.sub(r"\s*(?:HD|FHD|UHD|高清|超清|标清|流畅|备用)\s*$", "", n, flags=re.I)
    # Unify CCTV names cleanly while keeping CCTV-5+ distinct from CCTV-5
    m_cctv = re.match(r"^CCTV[-\s]*(\d+)(\+?)(?:\s*[-_:]?\s*[\u4e00-\u9fa5A-Za-z0-9]*)?$", n, re.I)
    if m_cctv:
        num = m_cctv.group(1)
        plus = m_cctv.group(2)
        if not any(k in n for k in ("欧洲", "美洲", "娱乐", "戏曲", "第一剧场", "怀旧", "风云", "兵器", "女性", "央视台球", "高尔夫", "卫生", "文化")):
            return f"CCTV-{num}{plus}"
    n = re.sub(r"^CCTV(\d)", r"CCTV-\1", n, flags=re.I)
    return n.strip(" -_|")


def clean_logo_name(name: str) -> str:
    n = re.sub(r"CCTV[- ]?(\d+\+?)", r"CCTV\1", name, flags=re.I)
    return n.split(" ")[0]


def fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT_FETCH, context=SSL_CTX) as r:
        return r.read().decode("utf-8", errors="ignore")


def parse_m3u(text: str) -> list[dict]:
    items = []
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            attrs = dict(re.findall(r'([a-zA-Z0-9-]+)="([^"]*)"', line))
            title = line.rsplit(",", 1)[-1].strip() if "," in line else attrs.get("tvg-name", "")
            current = {
                "name": title or attrs.get("tvg-name", ""),
                "tvg_name": attrs.get("tvg-name", ""),
                "tvg_logo": attrs.get("tvg-logo", ""),
                "group": attrs.get("group-title", ""),
            }
        elif not line.startswith("#") and current is not None:
            if line.startswith(("http://", "https://")):
                current["url"] = line
                items.append(current)
            current = None
    return items


def check_stream(item: dict) -> tuple[bool, dict]:
    url = item["url"]
    if is_ipv6_url(url):
        return False, {**item, "reason": "ipv6_skip"}
    start = time.monotonic()
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": UA,
                "Range": "bytes=0-32767",
            },
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT_CHECK, context=SSL_CTX) as resp:
            status = getattr(resp, "status", 200)
            if status not in (200, 206, 301, 302, 307, 308):
                return False, {**item, "reason": f"http_{status}"}
            ctype = (resp.headers.get("Content-Type") or "").lower()
            chunk = resp.read(32768)
            elapsed_ms = (time.monotonic() - start) * 1000.0
            if not chunk:
                return False, {**item, "reason": "empty"}
            head_low = chunk[:512].lstrip().lower()
            if "text/html" in ctype or head_low.startswith((b"<!doctype html", b"<html", b"<?xml")):
                if b"#extm3u" not in head_low:
                    return False, {**item, "reason": "html"}

            is_m3u = b"#extm3u" in chunk.lower() or b"#extinf" in chunk.lower() or ".m3u8" in url.lower()
            is_media = any(t in ctype for t in ("video", "mpegurl", "octet-stream", "mp2t", "flv", "audio"))
            is_ts = len(chunk) > 188 and chunk[0:1] == b"\x47"
            if not (is_m3u or is_media or is_ts or (status in (200, 206) and len(chunk) >= 256)):
                return False, {**item, "reason": "unknown_content"}

            # Extract highest resolution and bandwidth from HLS master playlist if present
            res_h = 0
            bw = 0
            if b"#ext-x-stream-inf" in chunk.lower():
                txt = chunk.decode("utf-8", errors="ignore")
                for m in RES_RE.finditer(txt):
                    h = int(m.group(2))
                    if h > res_h:
                        res_h = h
                for m in BW_RE.finditer(txt):
                    b = int(m.group(1))
                    if b > bw:
                        bw = b

            return True, {
                **item,
                "latency": round(elapsed_ms, 1),
                "res_h": res_h,
                "bandwidth": bw,
                "hint_score": hint_quality_score(item["name"], url),
            }
    except Exception as e:
        return False, {**item, "reason": type(e).__name__}


def sort_channel_key(name: str):
    m = re.match(r"^CCTV-(\d+)(\+?)", name, re.I)
    if m:
        return (0, int(m.group(1)), 1 if m.group(2) else 0, name)
    if name.upper().startswith("CGTN"):
        return (1, 0, 0, name)
    return (2, 0, 0, name)


def quality_rank_key(e: dict):
    # Higher resolution first -> higher bandwidth -> higher HD hint -> faster latency -> prefer IPv4
    return (
        -int(e.get("res_h", 0)),
        -int(e.get("bandwidth", 0)),
        -int(e.get("hint_score", 0)),
        float(e.get("latency", 9999.0)),
        1 if is_ipv6_url(e["url"]) else 0,
    )


def write_m3u(path: str, grouped: dict[str, list[dict]], max_per_ch: int) -> tuple[int, dict[str, int]]:
    total = 0
    by_group_counts = {}
    lines = [f'#EXTM3U x-tvg-url="{EPG_URL}"']
    for grp in GROUP_ORDER:
        entries = grouped.get(grp, [])
        by_name = defaultdict(list)
        for e in entries:
            by_name[e["norm_name"]].append(e)
        grp_count = 0
        for ch_name in sorted(by_name.keys(), key=sort_channel_key):
            ch_items = sorted(by_name[ch_name], key=quality_rank_key)
            for e in ch_items[:max_per_ch]:
                logo = e["tvg_logo"] or f"{LOGO_BASE}{urllib.parse.quote(clean_logo_name(ch_name))}.png"
                tvg_name = e["tvg_name"] or ch_name
                lines.append(
                    f'#EXTINF:-1 tvg-name="{tvg_name}" tvg-logo="{logo}" group-title="{grp}",{ch_name}'
                )
                lines.append(e["url"])
                total += 1
                grp_count += 1
        by_group_counts[grp] = grp_count
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return total, by_group_counts


def main():
    with open("sources.txt", "r", encoding="utf-8") as f:
        sources = [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]

    raw_items = []
    for src in sources:
        try:
            txt = fetch_text(src)
            parsed = parse_m3u(txt)
            raw_items.extend(parsed)
            print(f"[FETCH] OK {len(parsed):4d} entries from {src}")
        except Exception as e:
            print(f"[FETCH] FAIL {e} from {src}")

    seen_urls = set()
    candidates = []
    ipv6_candidates = []
    for item in raw_items:
        url = item["url"].strip()
        if url in seen_urls:
            continue
        norm = normalize_name(item["name"])
        if not norm or len(norm) > 36:
            continue
        grp = classify_channel(norm, item["group"])
        if not grp:
            continue
        seen_urls.add(url)
        rec = {
            **item,
            "url": url,
            "norm_name": norm,
            "group_norm": grp,
            "latency": 9999.0,
            "res_h": 0,
            "bandwidth": 0,
            "hint_score": hint_quality_score(item["name"], url),
        }
        if is_ipv6_url(url):
            ipv6_candidates.append(rec)
        else:
            candidates.append(rec)

    # Probe up to 8 candidates per channel so we can pick the highest-HD working one
    per_ch_count = defaultdict(int)
    probe_list = []
    for rec in sorted(candidates, key=lambda x: (-x["hint_score"], x["group_norm"], x["norm_name"])):
        key = (rec["group_norm"], rec["norm_name"])
        if per_ch_count[key] < 8 and len(probe_list) < MAX_CHECK_CANDIDATES:
            per_ch_count[key] += 1
            probe_list.append(rec)

    print(f"[INFO] Unique IPv4={len(candidates)}, IPv6={len(ipv6_candidates)}, Probing={len(probe_list)}")

    live_grouped = defaultdict(list)
    ok_count = 0
    with_res_count = 0
    fail_reasons = defaultdict(int)
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futs = [ex.submit(check_stream, r) for r in probe_list]
        for fut in concurrent.futures.as_completed(futs):
            ok, rec = fut.result()
            if ok:
                live_grouped[rec["group_norm"]].append(rec)
                ok_count += 1
                if rec.get("res_h", 0) > 0:
                    with_res_count += 1
            else:
                fail_reasons[rec.get("reason", "err")] += 1

    print(f"[CHECK] Live={ok_count}/{len(probe_list)} (explicit_res={with_res_count}) FailReasons={dict(fail_reasons)}")

    full_grouped = defaultdict(list)
    for grp in GROUP_ORDER:
        full_grouped[grp].extend(live_grouped[grp])
    for rec in ipv6_candidates:
        rec["latency"] = 5000.0
        full_grouped[rec["group_norm"]].append(rec)

    live_total, live_by_group = write_m3u("live.m3u", live_grouped, max_per_ch=MAX_URLS_PER_CHANNEL_LIVE)
    full_total, full_by_group = write_m3u("live_full.m3u", full_grouped, max_per_ch=MAX_URLS_PER_CHANNEL_FULL)

    now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    stats = {
        "updated_at": now_utc,
        "mode": "1-best-hd-per-channel",
        "sources_fetched": len(sources),
        "raw_total": len(raw_items),
        "probed": len(probe_list),
        "live_raw_ok": ok_count,
        "streams_with_explicit_resolution": with_res_count,
        "live_m3u_entries": live_total,
        "live_by_group": live_by_group,
        "full_m3u_entries": full_total,
        "full_by_group": full_by_group,
        "ipv6_fallback_count": len(ipv6_candidates),
    }
    with open("stats.json", "w", encoding="utf-8", newline="\n") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)

    readme = f"""# iptv-m3u

自动化聚合、检测并剔除失效链接的中文直播源仓库（每 6 小时由 GitHub Actions 自动更新）。

## 订阅地址

- **精简高清源（推荐，每个频道仅保留 1 条最高清且可用的线路）**  
  `https://raw.githubusercontent.com/xiaotian112233/iptv-m3u/main/live.m3u`
- **双栈备用源（已验证最高清 IPv4 优先，每个频道最多保留 2 条，含 IPv6 备用）**  
  `https://raw.githubusercontent.com/xiaotian112233/iptv-m3u/main/live_full.m3u`

## 选源规则

1. 自动剔除 404 / 超时 / 空内容 / HTML 错误页。
2. 对每个频道的全部可用线路按优先级排序：**真实 HLS 分辨率（4K > 1080p > 720p）→ 码率 → 高清标识 → 响应延迟**。
3. `live.m3u` 严格执行**每个频道只保留 1 条最优可用线路**。

## 最新统计（{now_utc}）

| 分类 | `live.m3u` 频道数（每台1条） | `live_full.m3u` 线路数 |
| --- | ---: | ---: |
| 央视频道 | {live_by_group['央视频道']} | {full_by_group['央视频道']} |
| 卫视频道 | {live_by_group['卫视频道']} | {full_by_group['卫视频道']} |
| 港澳台频道 | {live_by_group['港澳台频道']} | {full_by_group['港澳台频道']} |
| 地方频道 | {live_by_group['地方频道']} | {full_by_group['地方频道']} |

- `live.m3u` 总条目：**{live_total}**（共 {live_total} 个独立频道）
- `live_full.m3u` 总条目：**{full_total}**（含 {len(ipv6_candidates)} 条 IPv6 备用候选）
- 抓取上游源：{len(sources)} 个（原始 {len(raw_items)} 条，实测 {len(probe_list)} 条，可用 {ok_count} 条，其中 {with_res_count} 条返回明确 HLS 分辨率标签）
"""
    with open("README.md", "w", encoding="utf-8", newline="\n") as f:
        f.write(readme)

    print(f"[DONE] live.m3u={live_total} (1 per ch), live_full.m3u={full_total}")


if __name__ == "__main__":
    main()
