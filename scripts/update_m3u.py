#!/usr/bin/env python3
import argparse
import concurrent.futures
import datetime
import ipaddress
import json
import os
import re
import shutil
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict

EPG_URL = "https://live.fanmingming.cn/e.xml"
LOGO_BASE = "https://live.fanmingming.cn/tv/"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

TIMEOUT_FETCH = 18
TIMEOUT_CHECK = 5.0
TIMEOUT_SEGMENT = 5.0
TIMEOUT_FFPROBE = 8.0
MAX_WORKERS_CHECK = 40
MAX_WORKERS_PROBE = 12
MAX_URLS_PER_CHANNEL_LIVE = 1
MAX_URLS_PER_CHANNEL_FULL = 2
MAX_CHECK_CANDIDATES = 4200
MAX_PER_HOST_PER_CHANNEL = 1
FFPROBE_TOP_N = 3
FFPROBE_4K_MAX_PER_CHANNEL = 8  # 标 4K 候选全部 ffprobe（每台上限，控 CI 时长）
SEGMENT_SAMPLE_BYTES = 262144  # 256 KB
DIRECT_SAMPLE_BYTES = 131072   # 128 KB
# 新鲜度：节目时间距今/未来超过该秒数判定为冻结假源（2026-12-26 实查 lantian 一族）
PDT_MAX_AGE_SEC = 1800
PDT_MAX_FUTURE_SEC = 1800
# 无 PDT 入围候选复抓间隔：按 TARGETDURATION 取，封顶避免 CI 拖长
FROZEN_RECHECK_MIN_WAIT = 6.0
FROZEN_RECHECK_MAX_WAIT = 15.0

GROUP_ORDER = ["央视频道", "卫视频道", "港澳台频道", "地方频道"]
DOMESTIC_GROUPS = {"央视频道", "卫视频道", "地方频道"}

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE

# Extra targeted multi-char replacements (avoid over-aggressive single-char mappings)
T2S_WORDS = [
    ("鳳凰", "凤凰"), ("衛視", "卫视"), ("無線", "无线"), ("無綫", "无线"),
    ("新聞", "新闻"), ("資訊", "资讯"), ("綜合", "综合"), ("娛樂", "娱乐"),
    ("電影", "电影"), ("戲劇", "戏剧"), ("體育", "体育"), ("財經", "财经"),
    ("紀實", "纪实"), ("紀錄", "纪录"), ("經典", "经典"), ("動畫", "动画"), ("育樂", "育乐"),
    ("卡通", "卡通"), ("臺視", "台视"), ("台視", "台视"), ("中視", "中视"),
    ("華視", "华视"), ("民視", "民视"), ("公視", "公视"), ("東森", "东森"),
    ("緯來", "纬来"), ("TVBS亞洲", "TVBS亚洲"), ("澳視", "澳视"), ("澳亞", "澳亚"),
    ("蓮花", "莲花"), ("臺灣", "台湾"), ("台灣", "台湾"), ("澳門", "澳门"),
    ("廣東", "广东"), ("廣西", "广西"), ("廣州", "广州"), ("重慶", "重庆"),
    ("江蘇", "江苏"), ("雲南", "云南"), ("遼寧", "辽宁"), ("陝西", "陕西"),
    ("濟南", "济南"), ("廈門", "厦门"), ("烏魯木齊", "乌鲁木齐"), ("哈爾濱", "哈尔滨"),
    ("人間衛視", "人间卫视"), ("人間", "人间"), ("大愛", "大爱"), ("龍祥", "龙祥"),
    ("愛爾達", "爱尔达"), ("壹新聞", "壹新闻"), ("鏡電視", "镜电视"), ("開電視", "开电视"),
    ("有線", "有线"), ("星衛", "星卫"), ("超視", "超视"), ("都會", "都会"),
    ("菁采", "菁采"), ("樂視", "乐视"), ("國語", "国语"), ("粵語", "粤语"),
    ("頻道", "频道"), ("電視", "电视"), ("音樂", "音乐"), ("國際", "国际"),
    ("歐洲", "欧洲"), ("美洲", "美洲"), ("亞洲", "亚洲"), ("農林", "农林"),
    ("內蒙古", "内蒙古"), ("貴州", "贵州"), ("寧夏", "宁夏"), ("黑龍江", "黑龙江"),
    ("中國", "中国"), ("教育", "教育"), ("懷舊", "怀旧"), ("劇場", "剧场"),
    ("風雲", "风云"), ("兵器", "兵器"), ("衛生", "卫生"), ("發現", "发现"),
    ("指南", "指南"), ("臺球", "台球"), ("時尚", "时尚"), ("高爾夫", "高尔夫"),
    ("網球", "网球"), ("足球", "足球"), ("第一", "第一"), ("老故事", "老故事"),
    ("經濟", "经济"), ("生活", "生活"), ("科教", "科教"), ("法制", "法制"),
    ("法治", "法治"), ("文旅", "文旅"), ("少兒", "少儿"), ("公共", "公共"),
    ("影視", "影视"), ("記錄", "纪录"), ("記録", "纪录"), ("珠江", "珠江"),
    ("嶺南", "岭南"), ("嶺南戲曲", "岭南戏曲"), ("錢江", "钱江"), ("寧波", "宁波"),
    ("蘇州", "苏州"), ("青島", "青岛"), ("大連", "大连"), ("長春", "长春"),
    ("長沙", "长沙"), ("鄭州", "郑州"), ("蘭州", "兰州"), ("武漢", "武汉"),
    ("陽", "阳"), ("港台電視", "港台电视"), ("耀才財經", "耀才财经"),
    ("寰宇", "寰宇"), ("翡翠臺", "翡翠台"), ("明珠臺", "明珠台"),
    ("華麗", "华丽"), ("千禧", "千禧"), ("美亞", "美亚"), ("環球", "环球"),
]

# Known overseas low-bitrate / unstable relay hosts for domestic channels
OVERSEAS_RELAY_HOSTS = {
    "204.12.221.218",
    "192.151.150.154",
    "173.208.212.130",
    "107.150.60.122",
    "74.91.26.218",
    "198.204.228.26",
    "63.141.230.178",
    "38.75.136.137",
    "206.187.210.30",
    "sagrad.org",
}

DOMESTIC_CDN_RE = re.compile(
    r"(\.(cn|com\.cn|net\.cn|org\.cn|gov\.cn)$|"
    r"(chinamobile|chinatelecom|chinaunicom|cmvideo|cctv|cntv|qcloudcdn|myqcloud|"
    r"cztv|cztvcloud|bestv|migu|btime|iqilu|jstv|hntv|mgtv|brtn|tv\.sohu|myalicdn|"
    r"qq\.com|aliyun|aliyuncs|jdcloud|wasu|gitv|hebyun|jlntv|kankanlive|sc\.tv|"
    r"fjtv|gdtv|cqtv|ahtv|sxrtv|nmtv|jxntv|gxntv|gzstv|yntv|xztv|qhtv|nxtv|xjtv|"
    r"lntv|hljtv|snrtv|sznews|cutv|dztv|qingting|189\.cn|sn\.chinamobile|gd\.chinamobile|"
    r"hl\.chinamobile|bj\.chinamobile|sc\.chinamobile|hb\.chinamobile))",
    re.I,
)

# Hosts that frequently timeout cross-ISP / return 403 or dead links; probe them last
DEPRIORITIZED_PROBE_HOSTS = {
    "ottrrs.hl.chinamobile.com",
    "gslbserv.itv.cmvideo.cn",
    "kkk.888.3116598.xyz",
}

# Known non-TV / game streaming / ad / dead hosts or paths
# ali-m-l.cztv.com/channels/lantian/ 一族 2026-12-26 实测 18 条全为冻结循环假源
# （节目时间写死在 2020/2023/2025 年、3 分片无限循环），整族拦截。
# event.pull.hebtv.com/jishi/ 2026-12-26 实机为 TVU 测试卡（曾被选为 CCTV-13），
# 同 host 的 /live/live101.m3u8（河北4K）不在此列，只拦 jishi 路径。
BAD_URL_RE = re.compile(
    r"(live\.metshop\.top|/huya/|/douyu/|/bilibili/|ads\.ottera\.tv|"
    r"/audio/|\.mp3($|\?)|\.aac($|\?)|50\.7\.238\.114|pluto\.tv|plex\.tv|"
    r"amtb\.cn|vod\.|trailer|preview|"
    r"ali-m-l\.cztv\.com/channels/lantian/|"
    r"event\.pull\.hebtv\.com/jishi/)",
    re.I,
)

# tsfile 运营商源台号映射：tsfile/live/NNNN_1 中 NNNN 即央视台号
# （0001=CCTV-1 ... 0013=CCTV-13 ... 0017=CCTV-17，1005=CCTV-5+）。
# 2026-12-26 审计：live 清单央视 tsfile 条目台号全对版，但上游池中存在
# 0012 标 CCTV-13、0016 标 CCTV-5+ 等错标候选，错台源画质再好也不能选。
TSFILE_CCTV_RE = re.compile(r"tsfile/live/(\d{4})_", re.I)


def cctv_expected_tsfile_code(norm_name: str) -> str | None:
    m = re.match(r"^CCTV-(\d+)(\+?)(?:\s|$)", norm_name, re.I)
    if not m:
        return None
    num = int(m.group(1))
    if m.group(2) == "+":
        return "1005" if num == 5 else None
    if 1 <= num <= 17:
        return f"{num:04d}"
    return None


def is_tsfile_cctv_mismatch(norm_name: str, url: str) -> bool:
    """CCTV 台名与 tsfile 台号不一致 -> 错台，淘汰。非 CCTV/非 tsfile 不判。"""
    expected = cctv_expected_tsfile_code(norm_name)
    if not expected:
        return False
    m = TSFILE_CCTV_RE.search(url)
    if not m:
        return False
    code = m.group(1)
    # 只对已知央视台号段判定，避免误杀地方台 tsfile 编号
    if code not in {f"{i:04d}" for i in range(1, 18)} | {"1005"}:
        return False
    if norm_name.upper().startswith("CCTV-5+"):
        return code not in ("1005", "0005")
    return code != expected

BAD_NAME_RE = re.compile(
    r"(测试|购物|彩票|成人|18\+|福利|色情|美女|直播带货|带货|广告|广播|电台|"
    r"交通台|音乐广播|故事广播|私家车|特种兵|王者荣耀|英雄联盟|和平精英|"
    r"虎牙|斗鱼|绝地求生|吃鸡|游戏直播|佛陀|佛教|慈济|善知识|生命电视|轮播)",
    re.I,
)

HK_MO_TW_KW = re.compile(
    r"(香港|澳门|台湾|港澳台|TVB|翡翠|明珠|J2|TVB星河|无线|HOY|ViuTV|Viu|RTHK|港台|"
    r"凤凰|澳亚|莲花|澳视|民视|中视|华视|台视|公视|东森|三立|TVBS|年代|纬来|中天|"
    r"八大|非凡|大爱|好消息|壹新闻|镜电视|龙祥|靖天|爱尔达|NOW新闻|NOW财经|有线|开电视|"
    r"星卫|人间卫视|Astro|寰宇|大立|耀才|美亚|千禧经典|亚洲新闻|亚洲武侠|澳广视|TDM|"
    r"CTI|CTV|CTS|FTV|TTV|PTS|EBC|SET|TVBPlus|Golden\s*Jade|Pearl|Jade|Celestial)",
    re.I,
)
CCTV_KW = re.compile(r"^(CCTV|CGTN|中央|央视|CETV|中国教育)", re.I)
SATELLITE_KW = re.compile(r"卫视", re.I)
LOCAL_KW = re.compile(
    r"(北京|天津|上海|重庆|广东|珠江|深圳|广州|浙江|杭州|宁波|江苏|南京|苏州|"
    r"湖南|长沙|湖北|武汉|福建|厦门|福州|山东|济南|青岛|四川|成都|陕西|西安|"
    r"河南|郑州|辽宁|沈阳|大连|黑龙江|哈尔滨|吉林|长春|安徽|合肥|江西|南昌|"
    r"广西|南宁|海南|三亚|海口|贵州|贵阳|云南|昆明|山西|太原|河北|石家庄|"
    r"内蒙古|呼和浩特|新疆|西藏|青海|宁夏|甘肃|兰州|岭南|钱江|嘉佳|南方|"
    r"都市|新闻|影视频道|影视|综合|公共|经济|科教|法治|体育|少儿|文旅|生活|民生|财经|频道)",
    re.I,
)

RES_RE = re.compile(r"RESOLUTION=(\d+)x(\d+)", re.I)
BW_RE = re.compile(r"(?:AVERAGE-)?BANDWIDTH=(\d+)", re.I)
AUDIO_ONLY_CODEC_RE = re.compile(r'CODECS="([^"]+)"', re.I)
NAME_RES_RE = re.compile(r"\b(4K|2160p|1080p|720p|576i|576p|480p)\b", re.I)

CGTN_ALIASES = {
    "cgtn": "CGTN英语",
    "cgtn english": "CGTN英语",
    "cgtn英语": "CGTN英语",
    "cgtn英文": "CGTN英语",
    "cgtn news": "CGTN英语",
    "cgtn documentary": "CGTN纪录",
    "cgtn doc": "CGTN纪录",
    "cgtn纪录": "CGTN纪录",
    "cgtn记录": "CGTN纪录",
    "cgtn纪录片": "CGTN纪录",
    "cgtn russian": "CGTN俄语",
    "cgtn俄语": "CGTN俄语",
    "cgtn俄文": "CGTN俄语",
    "cgtn francais": "CGTN法语",
    "cgtn french": "CGTN法语",
    "cgtn法语": "CGTN法语",
    "cgtn法文": "CGTN法语",
    "cgtn espanol": "CGTN西语",
    "cgtn spanish": "CGTN西语",
    "cgtn西语": "CGTN西语",
    "cgtn西班牙语": "CGTN西语",
    "cgtn arabic": "CGTN阿语",
    "cgtn阿语": "CGTN阿语",
    "cgtn阿拉伯语": "CGTN阿语",
}

HKMOTW_ALIASES = {
    "tvb翡翠": "翡翠台",
    "tvb翡翠台": "翡翠台",
    "翡翠": "翡翠台",
    "翡翠台": "翡翠台",
    "tvb jade": "翡翠台",
    "jade": "翡翠台",
    "tvb明珠": "明珠台",
    "tvb明珠台": "明珠台",
    "明珠": "明珠台",
    "明珠台": "明珠台",
    "tvb pearl": "明珠台",
    "tvbpearl": "明珠台",
    "tvbplus": "TVB Plus",
    "tvb plus": "TVB Plus",
    "viutv": "ViuTV",
    "viutv6": "ViuTVsix",
    "viutvsix": "ViuTVsix",
    "viutv 6": "ViuTVsix",
    "rthk31": "港台电视31",
    "rthk 31": "港台电视31",
    "港台31": "港台电视31",
    "港台电视31": "港台电视31",
    "rthk32": "港台电视32",
    "rthk 32": "港台电视32",
    "港台32": "港台电视32",
    "港台电视32": "港台电视32",
    "rthk33": "港台电视33",
    "rthk 33": "港台电视33",
    "港台33": "港台电视33",
    "港台电视33": "港台电视33",
    "rthk34": "港台电视34",
    "港台电视34": "港台电视34",
    "rthk35": "港台电视35",
    "港台电视35": "港台电视35",
    "hoytv": "HOY TV",
    "hoy tv": "HOY TV",
    "hoy资讯": "HOY资讯台",
    "hoy资讯台": "HOY资讯台",
    "astro aod": "Astro AOD",
    "tvbs asia": "TVBS亚洲",
    "tvbs亚洲": "TVBS亚洲",
    "tvbs news": "TVBS新闻",
    "tvbs新闻": "TVBS新闻",
    "tvbs新闻台": "TVBS新闻",
    "tvb新闻": "TVB无线新闻",
    "无线新闻": "TVB无线新闻",
    "无线新闻台": "TVB无线新闻",
    "tvb无线新闻": "TVB无线新闻",
    "tvb星河": "TVB星河",
    "星河台": "TVB星河",
    "凤凰卫视中文台": "凤凰中文",
    "凤凰中文台": "凤凰中文",
    "凤凰卫视中文": "凤凰中文",
    "凤凰中文": "凤凰中文",
    "凤凰卫视资讯台": "凤凰资讯",
    "凤凰资讯台": "凤凰资讯",
    "凤凰卫视资讯": "凤凰资讯",
    "凤凰资讯": "凤凰资讯",
    "凤凰卫视香港台": "凤凰香港",
    "凤凰香港台": "凤凰香港",
    "凤凰卫视香港": "凤凰香港",
    "凤凰香港": "凤凰香港",
    "澳广视": "澳视澳门",
    "澳视澳门": "澳视澳门",
    "tdm ou mun": "澳视澳门",
    "民视新闻台": "民视新闻",
    "民视新闻": "民视新闻",
    "东森新闻台": "东森新闻",
    "东森新闻": "东森新闻",
    "三立新闻台": "三立新闻",
    "三立新闻": "三立新闻",
    "中天新闻台": "中天新闻",
    "中天新闻": "中天新闻",
    "中天综合台": "中天综合",
    "中天综合": "中天综合",
    "中天娱乐台": "中天娱乐",
    "中天娱乐": "中天娱乐",
    "中天亚洲台": "中天亚洲",
    "中天亚洲": "中天亚洲",
    "三立都会台": "三立都会",
    "三立戏剧台": "三立戏剧",
    "东森综合台": "东森综合",
    "东森超视": "东森超视",
    "八大戏剧台": "八大戏剧",
    "八大综合台": "八大综合",
    "纬来体育台": "纬来体育",
    "纬来精采台": "纬来精采",
    "中视新闻台": "中视新闻",
    "中视新闻": "中视新闻",
    "台视新闻台": "台视新闻",
    "台视新闻": "台视新闻",
    "华视新闻资讯": "华视新闻",
    "华视新闻": "华视新闻",
    "三立台湾台": "三立台湾",
    "三立综合台": "三立综合",
    "东森幼幼台": "东森幼幼",
    "东森戏剧台": "东森戏剧",
    "东森洋片台": "东森洋片",
    "东森电影台": "东森电影",
    "东森财经新闻": "东森财经",
    "东森财经新闻台": "东森财经",
    "民视台湾台": "民视台湾",
    "民视第一台": "民视第一",
    "民视旅游台": "民视旅游",
    "民视综艺台": "民视综艺",
    "民视影剧台": "民视影剧",
    "纬来日本台": "纬来日本",
    "纬来电影台": "纬来电影",
    "纬来综合台": "纬来综合",
    "纬来戏剧台": "纬来戏剧",
    "纬来育乐台": "纬来育乐",
    "纬来精彩台": "纬来精采",
    "纬来精采台": "纬来精采",
    "八大娱乐台": "八大娱乐",
    "八大综合台": "八大综合",
    "八大综艺台": "八大综艺",
    "八大精彩台": "八大精彩",
    "靖天卡通台": "靖天卡通",
    "靖天戏剧台": "靖天戏剧",
    "靖天综合台": "靖天综合",
    "靖天育乐台": "靖天育乐",
    "靖天日本台": "靖天日本",
    "靖天电影台": "靖天电影",
    "靖天资讯台": "靖天资讯",
    "靖洋戏剧台": "靖洋戏剧",
    "now新闻台": "NOW新闻",
    "now新闻": "NOW新闻",
    "now财经台": "NOW财经",
    "now财经": "NOW财经",
    "tvb entertainment news": "TVB娱乐新闻",
    "tvb娱乐新闻": "TVB娱乐新闻",
    "tvb娱乐新闻台": "TVB娱乐新闻",
    "j2": "TVB Plus",
    "翡翠台北美版": "翡翠台北美版",
    "华丽翡翠台": "华丽翡翠台",
}

CCTV_SPECIAL_KEEP = (
    "欧洲", "美洲", "娱乐", "第一剧场", "怀旧剧场", "风云剧场", "风云足球",
    "风云音乐", "兵器科技", "女性时尚", "央视台球", "高尔夫", "卫生健康", "央视文化",
    "世界地理", "发现之旅", "电视指南", "老故事", "中学生",
)

# 热门台保障（2026-12-26 邓洋要求补齐）：上游池里都有源，但 CHC/风云/卡通等
# 台名不含央视/卫视/地方关键词，被 classify_channel 判 None 整台丢弃；
# 五星体育/第一财经等虽归地方，地方探活配额只有 4 条，CI 海外出口常全灭。
# 热门台固定分组 + 别名归一 + 探活配额提升到央视级 + ffprobe 前 6 名，
# 新鲜度/冻结/测试卡检查不放松，测不过照样不进清单。
HOT_CHANNEL_GROUPS = {
    "CHC高清电影": "地方频道",
    "CHC家庭影院": "地方频道",
    "CHC动作电影": "地方频道",
    "五星体育": "地方频道",
    "风云足球": "央视频道",
    "高尔夫网球": "央视频道",
    "金鹰卡通": "地方频道",
    "优漫卡通": "地方频道",
    "卡酷少儿": "地方频道",
    "风云剧场": "央视频道",
    "第一财经": "地方频道",
}
HOT_CHANNEL_ALIASES = {
    "高清电影": "CHC高清电影",
    "chc-hd": "CHC高清电影",
    "chchd": "CHC高清电影",
    "家庭影院": "CHC家庭影院",
    "动作电影": "CHC动作电影",
    "newtv动作电影": "CHC动作电影",
    "电影_动作电影": "CHC动作电影",
    "电影动作电影": "CHC动作电影",
    "cctv风云足球": "风云足球",
    "cctv-风云足球": "风云足球",
    "cctv风云剧场": "风云剧场",
    "cctv-风云剧场": "风云剧场",
    "卡酷动画": "卡酷少儿",
    "北京卡酷少儿": "卡酷少儿",
    "brtv卡酷少儿": "卡酷少儿",
    "上海第一财经": "第一财经",
    "金鹰卡通(湖南)": "金鹰卡通",
    "金鹰卡通（湖南）": "金鹰卡通",
}
HOT_PROBE_QUOTA = 18
HOT_FFPROBE_TOP_N = 6

FFPROBE_BIN = shutil.which("ffprobe")


def to_simplified(s: str) -> str:
    for trad, simp in T2S_WORDS:
        if trad in s:
            s = s.replace(trad, simp)
    # Apply limited safe char-level map only for non-ASCII chars unlikely to corrupt meaning
    return s.replace("臺", "台").replace("視", "视").replace("衛", "卫").replace("鳳", "凤").replace("線", "线").replace("綫", "线")


def clean_url(url: str) -> str:
    u = url.strip()
    if "##" in u:
        u = u.split("##", 1)[0].strip()
    # Strip single-# concatenated fallback URLs like ".../cp2.m3u8#rtsp://..." or trailing bare "#"
    m_hash_proto = re.search(r"#(?:rtsp|rtmp|http|https|rtp|udp|mms)://", u, re.I)
    if m_hash_proto:
        u = u[: m_hash_proto.start()].strip()
    if u.endswith("#"):
        u = u.rstrip("#").strip()
    if "$" in u and not u.lower().endswith("$") and "token" not in u.lower():
        # Strip trailing playlist label markers like url$线路1
        parts = u.split("$", 1)
        if not parts[1].startswith(("=", "&")):
            u = parts[0].strip()
    return u


def get_host(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def is_ipv6_url(url: str) -> bool:
    host = get_host(url)
    if not host or ":" not in host:
        return False
    try:
        ipaddress.IPv6Address(host)
        return True
    except Exception:
        return False


def is_overseas_relay(url: str) -> bool:
    return get_host(url) in OVERSEAS_RELAY_HOSTS


def is_domestic_cdn(url: str) -> bool:
    host = get_host(url)
    if not host or host in OVERSEAS_RELAY_HOSTS:
        return False
    if DOMESTIC_CDN_RE.search(host):
        return True
    return False


def is_dynamic_php(url: str) -> bool:
    low = url.lower()
    return (
        ".php?" in low
        or "/play?id=" in low
        or "r.jdshipin.com" in low
        or "ktpremium.world" in low
        or ("mursor.ottiptv.cc" in low and "auth_token=" in low)
    )


def classify_channel(name: str, orig_group: str) -> str | None:
    ns = to_simplified(name)
    gs = to_simplified(orig_group)
    if BAD_NAME_RE.search(ns) or BAD_NAME_RE.search(gs):
        return None
    if ns in HOT_CHANNEL_GROUPS:
        return HOT_CHANNEL_GROUPS[ns]
    if CCTV_KW.search(ns) or any(k in gs.upper() for k in ("央视", "CCTV", "CGTN")):
        if any(k in ns.upper() for k in ("CCTV", "CGTN", "央视", "中央", "CETV", "中国教育")):
            return "央视频道"
    if HK_MO_TW_KW.search(ns) or re.search(r"(香港|澳门|台湾|港澳台|\bHK\b|\bMO\b|\bTW\b)", gs, re.I):
        # Guard against mainland places that contain ambiguous words
        if not ns.startswith(("凤凰", "澳门", "香港", "台湾")) and "卫视" in ns and "人间" not in ns and "莲花" not in ns and "澳亚" not in ns and "澳视" not in ns and "东森" not in ns and "香港" not in ns and "澳门" not in ns and "台湾" not in ns and "有线" not in ns:
            return "卫视频道"
        return "港澳台频道"
    if SATELLITE_KW.search(ns):
        return "卫视频道"
    if LOCAL_KW.search(ns) or re.search(r"(地方|省内|市级|其他频道|地方台|省级)", gs):
        return "地方频道"
    return None


def normalize_name(name: str) -> str:
    n = to_simplified(name.strip())
    n = re.sub(r"\s+", " ", n)
    # Remove trailing [Geo-blocked], [Not 24/7], (1080p), (720p), [HD], etc.
    n = re.sub(r"\s*\[[^\]]*\]\s*", " ", n)
    n = re.sub(
        r"\s*[\(（]\s*(?:HD|FHD|4K|8K|UHD|SD|高清|超清|蓝光|标清|流畅|备用|主|备|IPv4|IPv6|v4|v6|\d+p|\d+i|\d+M|HEVC|H\.?26[45]|MPEG\d?|50fps|60fps|25fps|30fps|测试|电信|联通|移动)\s*[\)）]\s*",
        " ",
        n,
        flags=re.I,
    )
    n = re.sub(r"\s+", " ", n).strip(" -_|·/")
    n = re.sub(r"\s*(?:HD|FHD|UHD|高清|超清|蓝光|标清|流畅|备用|电信|联通|移动|ipv[46]|v[46])\s*$", "", n, flags=re.I)
    n = re.sub(r"\s*\b(?:1080p|720p|576i|576p|480p|2160p)\b\s*$", "", n, flags=re.I)
    n = n.strip(" -_|·/")

    # 热门台别名归一（CHC/风云/卡酷/第一财经等变体并到标准台名）
    hot = HOT_CHANNEL_ALIASES.get(re.sub(r"\s+", "", n).lower())
    if hot:
        return hot
    if n in HOT_CHANNEL_GROUPS:
        return n

    low = n.lower()
    # CGTN canonicalization
    if low in CGTN_ALIASES:
        return CGTN_ALIASES[low]
    if low.startswith("cgtn"):
        rest = re.sub(r"^cgtn[-\s_]*", "", low)
        mapped = CGTN_ALIASES.get(f"cgtn {rest}") or CGTN_ALIASES.get(f"cgtn{rest}")
        if mapped:
            return mapped

    # CCTV explicit 4K / 8K / 16 4K / 4 Europe / 4 America
    if re.match(r"^CCTV[-\s_]*4K\b", n, re.I):
        return "CCTV-4K"
    if re.match(r"^CCTV[-\s_]*8K\b", n, re.I):
        return "CCTV-8K"
    if re.match(r"^CCTV[-\s_]*16.*4K", n, re.I):
        return "CCTV-16 4K"
    if re.match(r"^CCTV[-\s_]*4.*欧", n, re.I):
        return "CCTV-4欧洲"
    if re.match(r"^CCTV[-\s_]*4.*美", n, re.I):
        return "CCTV-4美洲"

    # Standard CCTV-1..17 / CCTV-5+
    m_cctv = re.match(r"^CCTV[-\s_]*(\d+)(\+?)(?:\s*[-_:]?\s*([\u4e00-\u9fa5A-Za-z0-9]*))?$", n, re.I)
    if m_cctv:
        num = int(m_cctv.group(1))
        plus = m_cctv.group(2)
        suffix = (m_cctv.group(3) or "").strip()
        if 1 <= num <= 17 and not any(k in n for k in CCTV_SPECIAL_KEEP):
            if suffix.upper() in ("4K", "8K"):
                return f"CCTV-{num} {suffix.upper()}"
            return f"CCTV-{num}{plus}"

    # CCTV named specialty channels
    if re.match(r"^CCTV[-\s_]+", n, re.I) and not re.match(r"^CCTV[-\s_]*\d", n, re.I):
        rest = re.sub(r"^CCTV[-\s_]+", "", n, flags=re.I).strip()
        return f"CCTV{rest}"
    n = re.sub(r"^CCTV(\d)", r"CCTV-\1", n, flags=re.I)

    # CETV normalization
    m_cetv = re.match(r"^(?:CETV|中国教育)[-\s_]*([1-4])", n, re.I)
    if m_cetv:
        return f"CETV-{m_cetv.group(1)}"

    # Satellite 4K keep distinct cleanly (e.g. 东方卫视4K)
    m_ws4k = re.match(r"^([\u4e00-\u9fa5]+卫视)\s*[-_]?\s*4K$", n, re.I)
    if m_ws4k:
        return f"{m_ws4k.group(1)}4K"

    # HK/MO/TW aliases
    low2 = re.sub(r"\s+", " ", n).lower().strip()
    if low2 in HKMOTW_ALIASES:
        return HKMOTW_ALIASES[low2]
    # Also try stripping trailing parentheses content for HK/MO/TW English names like "CTi Variety (中天综合台)"
    m_paren_zh = re.search(r"[\(（]([\u4e00-\u9fa5A-Za-z0-9\s]{2,14})[\)）]$", n)
    if m_paren_zh and re.search(r"[A-Za-z]", n[: m_paren_zh.start()]):
        zh = m_paren_zh.group(1).strip()
        zh_low = zh.lower()
        return HKMOTW_ALIASES.get(zh_low, zh)

    # Keep short, clean name
    return n.strip(" -_|·/")


def clean_logo_name(name: str) -> str:
    n = re.sub(r"CCTV[- ]?(\d+\+?)", r"CCTV\1", name, flags=re.I)
    return n.split(" ")[0]


FOUR_K_HINT_RE = re.compile(
    r"(?<![0-9])4k(?![0-9])|2160p|uhd|cctv[-_ ]?16[-_ ]?4k|cctv164k", re.I
)


def is_4k_hint(raw_name: str, url: str) -> bool:
    # 64k/128k 音频不得命中 4k；cctv164k / channel4k2160p 必须命中
    return bool(FOUR_K_HINT_RE.search(f"{raw_name} {url}"))


def hint_quality_score(raw_name: str, url: str) -> int:
    s = f"{raw_name} {url}".lower()
    if is_4k_hint(raw_name, url):
        return 300
    if any(k in s for k in ("1080p", "fhd", "蓝光", "超清")):
        return 220
    if any(k in s for k in ("720p", "高清")):
        return 160
    if any(k in s for k in ("576p", "576i", "480p", "标清", "流畅")):
        return 60
    return 100


def parse_m3u(text: str, source_url: str = "") -> list[dict]:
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
                "source": source_url,
            }
        elif not line.startswith("#") and current is not None:
            url = clean_url(line)
            if url.startswith(("http://", "https://")) and not BAD_URL_RE.search(url):
                current["url"] = url
                items.append(current)
            current = None
    return items


def fetch_text(url: str, timeout: int = TIMEOUT_FETCH) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
        return r.read().decode("utf-8", errors="ignore")


def parse_master_playlist(text: str, base_url: str) -> tuple[str | None, int, int, bool]:
    """Return (best_variant_url, best_res_h, best_bandwidth, has_video_variant)."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    best = None  # (res_h, bw, url)
    saw_audio_only = False
    for i, ln in enumerate(lines):
        if ln.upper().startswith("#EXT-X-STREAM-INF"):
            m_res = RES_RE.search(ln)
            res_h = int(m_res.group(2)) if m_res else 0
            m_bw = BW_RE.search(ln)
            bw = int(m_bw.group(1)) if m_bw else 0
            m_cod = AUDIO_ONLY_CODEC_RE.search(ln)
            if m_cod:
                codecs = m_cod.group(1).lower()
                if not any(v in codecs for v in ("avc", "hvc", "hev", "vp9", "av01", "mp4v")):
                    if "mp4a" in codecs or "ac-3" in codecs:
                        saw_audio_only = True
                        continue
            # Find next non-comment URI line
            for j in range(i + 1, len(lines)):
                if not lines[j].startswith("#"):
                    vurl = urllib.parse.urljoin(base_url, lines[j])
                    cand = (res_h, bw, vurl)
                    if best is None or (cand[0], cand[1]) > (best[0], best[1]):
                        best = cand
                    break
    if best is not None:
        return best[2], best[0], best[1], True
    return None, 0, 0, not saw_audio_only


def extract_media_segment(text: str, base_url: str) -> str | None:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    # Prefer the latest segment in a live playlist (most likely hot in CDN cache)
    segs = [urllib.parse.urljoin(base_url, ln) for ln in lines if not ln.startswith("#")]
    if not segs:
        return None
    return segs[-1]


def parse_playlist_meta(text: str, base_url: str) -> dict:
    """解析媒体播放列表的新鲜度信息：PDT 窗口末端、序号、分片指纹、目标时长。

    PDT 可能只标在首个分片上，故用「最后一个 PDT + 其后分片时长之和」
    估算窗口末端，避免长 DVR 窗口被误判过期。
    """
    seq = None
    target_dur = 0.0
    endlist = False
    segs: list[tuple[float, str]] = []
    cur_dur = 0.0
    last_pdt_epoch = None
    dur_after_last_pdt = 0.0
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln:
            continue
        up = ln.upper()
        if up.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            try:
                seq = int(ln.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif up.startswith("#EXT-X-TARGETDURATION:"):
            try:
                target_dur = float(ln.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif up.startswith("#EXT-X-ENDLIST"):
            endlist = True
        elif up.startswith("#EXT-X-PROGRAM-DATE-TIME:"):
            pdt_raw = ln.split(":", 1)[1].strip()
            try:
                dt = datetime.datetime.fromisoformat(pdt_raw.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                last_pdt_epoch = dt.timestamp()
                dur_after_last_pdt = 0.0
            except ValueError:
                pass
        elif up.startswith("#EXTINF:"):
            try:
                cur_dur = float(ln.split(":", 1)[1].split(",", 1)[0])
            except ValueError:
                cur_dur = 0.0
            if last_pdt_epoch is not None:
                dur_after_last_pdt += cur_dur
        elif not ln.startswith("#"):
            segs.append((cur_dur, urllib.parse.urljoin(base_url, ln)))
            cur_dur = 0.0
    pdt_end_epoch = None
    if last_pdt_epoch is not None:
        pdt_end_epoch = last_pdt_epoch + dur_after_last_pdt
    return {
        "seq": seq,
        "target_dur": target_dur,
        "endlist": endlist,
        "segs": segs,
        "pdt_end_epoch": pdt_end_epoch,
        "fingerprint": (seq, tuple(u for _, u in segs[-5:])),
    }


def pdt_stale_reason(meta: dict, now_epoch: float | None = None) -> str | None:
    """PDT 窗口末端太旧或太超前 -> stale_pdt；无 PDT 返回 None（靠复抓判定）。"""
    end = meta.get("pdt_end_epoch")
    if end is None:
        return None
    now = time.time() if now_epoch is None else now_epoch
    if now - end > PDT_MAX_AGE_SEC or end - now > PDT_MAX_FUTURE_SEC:
        return "stale_pdt"
    return None


def recheck_frozen(rec: dict) -> tuple[bool, dict]:
    """无 PDT 入围候选复抓：序号与分片列表都不推进判定冻结。

    返回 (keep, rec)。复抓失败不淘汰，避免网络抖动误杀真源。
    """
    meta0 = rec.get("_playlist_meta")
    probe_url = rec.get("probe_url") or rec["url"]
    if not meta0 or meta0.get("pdt_end_epoch") is not None:
        return True, rec
    wait_needed = min(
        max(float(meta0.get("target_dur") or 0), FROZEN_RECHECK_MIN_WAIT),
        FROZEN_RECHECK_MAX_WAIT,
    )
    elapsed = time.time() - float(rec.get("_checked_at_epoch") or time.time())
    if elapsed < wait_needed:
        time.sleep(wait_needed - elapsed)
    try:
        req = urllib.request.Request(probe_url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=TIMEOUT_CHECK, context=SSL_CTX) as r:
            txt = r.read(DIRECT_SAMPLE_BYTES).decode("utf-8", errors="ignore")
            final = r.geturl() or probe_url
    except Exception:
        return True, {**rec, "frozen_recheck": "fetch_failed_kept"}
    meta1 = parse_playlist_meta(txt, final)
    if meta1["endlist"]:
        return False, {**rec, "reason": "vod_endlist"}
    if pdt_stale_reason(meta1):
        return False, {**rec, "reason": "stale_pdt"}
    if meta1["fingerprint"] == meta0["fingerprint"] and meta1["segs"]:
        return False, {**rec, "reason": "frozen_playlist"}
    return True, {**rec, "frozen_recheck": "advanced"}


def check_seed_stream(item: dict) -> tuple[bool, dict]:
    """种子检查 = 普通检查 + 无 PDT 时冻结复抓（与入围候选同标准）。"""
    ok, rec = check_stream(item, False)
    if not ok:
        return ok, rec
    return recheck_frozen(rec)


def check_stream(item: dict, allow_ipv6: bool = False) -> tuple[bool, dict]:
    url = item["url"]
    if BAD_URL_RE.search(url):
        return False, {**item, "reason": "blacklisted"}
    if is_tsfile_cctv_mismatch(item.get("norm_name", ""), url):
        return False, {**item, "reason": "tsfile_mismatch"}
    if is_ipv6_url(url) and not allow_ipv6:
        return False, {**item, "reason": "ipv6_skip"}

    start = time.monotonic()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Range": f"bytes=0-{DIRECT_SAMPLE_BYTES - 1}"})
        with urllib.request.urlopen(req, timeout=TIMEOUT_CHECK, context=SSL_CTX) as resp:
            status = getattr(resp, "status", 200)
            final_url = resp.geturl() or url
            if status not in (200, 206, 301, 302, 307, 308):
                return False, {**item, "reason": f"http_{status}"}
            ctype = (resp.headers.get("Content-Type") or "").lower()
            chunk = resp.read(DIRECT_SAMPLE_BYTES)
            ttfb_ms = (time.monotonic() - start) * 1000.0
            if not chunk:
                return False, {**item, "reason": "empty"}
            head_low = chunk[:512].lstrip().lower()
            if ("text/html" in ctype or head_low.startswith((b"<!doctype html", b"<html", b"<?xml"))) and b"#extm3u" not in head_low:
                return False, {**item, "reason": "html"}

            is_m3u = b"#extm3u" in head_low or b"#ext-x-" in head_low or b"#extinf" in chunk[:2048].lower()
            res_h = 0
            res_w = 0
            bw = 0
            speed_kbps = 0.0
            verified_seg = False
            probe_url = final_url
            output_url = url
            stream_bitrate_mbps = 0.0
            playlist_meta = None
            checked_at_epoch = time.time()

            if is_m3u:
                playlist_txt = chunk.decode("utf-8", errors="ignore")
                playlist_url = final_url
                # Follow master playlist up to 2 hops
                if "#ext-x-stream-inf" in playlist_txt.lower():
                    vurl, vh, vbw, has_vid = parse_master_playlist(playlist_txt, playlist_url)
                    if not has_vid:
                        return False, {**item, "reason": "pure_audio"}
                    if vurl:
                        res_h = max(res_h, vh)
                        bw = max(bw, vbw)
                        req2 = urllib.request.Request(vurl, headers={"User-Agent": UA})
                        with urllib.request.urlopen(req2, timeout=TIMEOUT_CHECK, context=SSL_CTX) as r2:
                            sub_txt = r2.read(DIRECT_SAMPLE_BYTES).decode("utf-8", errors="ignore")
                            playlist_url = r2.geturl() or vurl
                            probe_url = playlist_url
                        if "#extm3u" not in sub_txt.lower():
                            return False, {**item, "reason": "bad_variant"}
                        playlist_txt = sub_txt
                        # 输出最高画质变体直链（播放器不必自适应爬档）；
                        # 变体带 token/sign 等时效参数时保留 master，避免直链先过期。
                        if not re.search(r"(token|sign|auth|expires|key=)", playlist_url, re.I):
                            output_url = playlist_url

                # 新鲜度：ENDLIST 是点播/轮播，PDT 太旧/太超前是冻结假源
                playlist_meta = parse_playlist_meta(playlist_txt, playlist_url)
                checked_at_epoch = time.time()
                if playlist_meta["endlist"]:
                    return False, {**item, "reason": "vod_endlist"}
                stale = pdt_stale_reason(playlist_meta)
                if stale:
                    return False, {**item, "reason": stale}

                # Now sample an actual media segment from the media playlist
                seg_dur = 0.0
                seg_url = None
                if playlist_meta["segs"]:
                    seg_dur, seg_url = playlist_meta["segs"][-1]
                if not seg_url:
                    seg_url = extract_media_segment(playlist_txt, playlist_url)
                if not seg_url:
                    return False, {**item, "reason": "no_segment"}
                if BAD_URL_RE.search(seg_url):
                    return False, {**item, "reason": "bad_seg_url"}
                s_start = time.monotonic()
                s_req = urllib.request.Request(
                    seg_url,
                    headers={"User-Agent": UA, "Range": f"bytes=0-{SEGMENT_SAMPLE_BYTES - 1}"},
                )
                with urllib.request.urlopen(s_req, timeout=TIMEOUT_SEGMENT, context=SSL_CTX) as sr:
                    s_status = getattr(sr, "status", 200)
                    if s_status not in (200, 206):
                        return False, {**item, "reason": f"seg_http_{s_status}"}
                    s_ctype = (sr.headers.get("Content-Type") or "").lower()
                    s_data = sr.read(SEGMENT_SAMPLE_BYTES)
                    s_dt = max(time.monotonic() - s_start, 0.001)
                    if len(s_data) < 2048:
                        return False, {**item, "reason": "seg_too_small"}
                    s_head = s_data[:256].lstrip().lower()
                    if ("text/html" in s_ctype or s_head.startswith((b"<!doctype", b"<html", b"<?xml"))):
                        return False, {**item, "reason": "seg_html"}
                    speed_kbps = round((len(s_data) / 1024.0) / s_dt, 1)
                    verified_seg = True
                    total_ms = round((time.monotonic() - start) * 1000.0, 1)
                    # 码率估算：分片总字节（Content-Range 总长优先）÷ EXTINF 时长，
                    # 只下 256KB 样本，不下完整大分片拖慢 CI。
                    seg_total = None
                    crange = sr.headers.get("Content-Range") or ""
                    m_cr = re.search(r"/(\d+)\s*$", crange)
                    if m_cr:
                        seg_total = int(m_cr.group(1))
                    elif sr.headers.get("Content-Length"):
                        try:
                            seg_total = int(sr.headers.get("Content-Length"))
                        except ValueError:
                            seg_total = None
                    if seg_total is None and len(s_data) < SEGMENT_SAMPLE_BYTES:
                        seg_total = len(s_data)  # 整个分片已下完
                    if seg_total and seg_dur > 0:
                        stream_bitrate_mbps = round(seg_total * 8 / seg_dur / 1e6, 2)
                    elif bw > 0:
                        stream_bitrate_mbps = round(bw / 1e6, 2)
            else:
                # Direct TS/FLV stream check
                is_ts = len(chunk) >= 188 and chunk[0:1] == b"\x47"
                is_flv = chunk[:3] == b"FLV"
                is_media = any(t in ctype for t in ("video", "mp2t", "flv", "octet-stream"))
                if not (is_ts or is_flv or (is_media and len(chunk) >= 4096)):
                    return False, {**item, "reason": "unknown_content"}
                dt = max(time.monotonic() - start, 0.001)
                speed_kbps = round((len(chunk) / 1024.0) / dt, 1)
                verified_seg = is_ts or is_flv or len(chunk) >= 16384
                total_ms = round(ttfb_ms, 1)

            return True, {
                **item,
                "latency": total_ms,
                "ttfb": round(ttfb_ms, 1),
                "speed_kbps": speed_kbps,
                "verified_seg": verified_seg,
                "res_w": res_w,
                "res_h": res_h,
                "fps": 0.0,
                "codec": "",
                "has_video": None,  # set by ffprobe if run
                "bandwidth": bw,
                "probe_url": probe_url,
                "output_url": output_url,
                "stream_bitrate_mbps": stream_bitrate_mbps,
                "_playlist_meta": playlist_meta,
                "_checked_at_epoch": checked_at_epoch,
                "hint_score": hint_quality_score(item["name"], url),
            }
    except urllib.error.HTTPError as e:
        return False, {**item, "reason": f"http_{e.code}"}
    except Exception as e:
        return False, {**item, "reason": type(e).__name__}


def ffprobe_stream(rec: dict) -> dict:
    if not FFPROBE_BIN:
        return rec
    target = rec.get("probe_url") or rec["url"]
    cmd = [
        FFPROBE_BIN,
        "-v", "error",
        "-user_agent", UA,
        "-rw_timeout", str(int(TIMEOUT_FFPROBE * 1_000_000)),
        "-analyzeduration", "2000000",
        "-probesize", "1500000",
        "-allowed_extensions", "ALL",
        "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name,width,height,r_frame_rate",
        "-of", "json",
        target,
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            timeout=TIMEOUT_FFPROBE + 2.0,
            text=True,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {**rec, "has_video": False, "probe_err": (proc.stderr or "err")[:80]}
        data = json.loads(proc.stdout)
        streams = data.get("streams") or []
        if not streams:
            return {**rec, "has_video": False, "probe_err": "no_video_stream"}
        st = streams[0]
        w = int(st.get("width") or 0)
        h = int(st.get("height") or 0)
        codec = str(st.get("codec_name") or "")
        fr_raw = str(st.get("r_frame_rate") or "0/1")
        fps = 0.0
        if "/" in fr_raw:
            num, den = fr_raw.split("/", 1)
            if float(den) > 0:
                fps = round(float(num) / float(den), 2)
        if w <= 0 or h <= 0:
            return {**rec, "has_video": False, "probe_err": "zero_dim"}
        return {
            **rec,
            "has_video": True,
            "res_w": w,
            "res_h": h,
            "fps": fps,
            "codec": codec,
        }
    except Exception as e:
        return {**rec, "probe_err": type(e).__name__}


def res_bucket(h: int) -> int:
    if h >= 2000:
        return 4  # 4K
    if h >= 1000:
        return 3  # 1080p
    if h >= 700:
        return 2  # 720p
    if h >= 450:
        return 1  # 576/480p
    return 0      # unknown


def is_cgtn_url_mismatch(norm_name: str, url: str) -> bool:
    if not norm_name.startswith("CGTN"):
        return False
    low = url.lower()
    if "liveali.cgtn.com" not in low and "cgtn.com/" not in low:
        return False
    lang_hosts = {
        "CGTN西语": ("espanol",),
        "CGTN法语": ("francais", "french"),
        "CGTN俄语": ("russian",),
        "CGTN阿语": ("arabic",),
        "CGTN纪录": ("documentary", "doc"),
        "CGTN英语": ("english", "news"),
    }
    expected = lang_hosts.get(norm_name, ())
    if not expected:
        return False
    for other_name, kws in lang_hosts.items():
        if other_name != norm_name and any(k in low for k in kws):
            return True
    return False


def pre_rank_candidate(rec: dict) -> tuple:
    grp = rec["group_norm"]
    url = rec["url"]
    host = get_host(url)
    domestic = grp in DOMESTIC_GROUPS
    dead_host_pen = 1 if host in DEPRIORITIZED_PROBE_HOSTS else 0
    relay_pen = 1 if (domestic and is_overseas_relay(url)) else 0
    cdn_bonus = 0 if (domestic and is_domestic_cdn(url) and dead_host_pen == 0) else 1
    php_pen = 1 if is_dynamic_php(url) else 0
    # Prefer curated sources for HK/MO/TW
    src = (rec.get("source") or "").lower()
    hkmotw_src_bonus = 0 if (grp == "港澳台频道" and ("jamsluuuuu" in src or "iptv-org" in src)) else 1
    # 画质提示提前：标 4K/1080 的候选优先进入实测配额，不被 CDN 加分挤掉
    return (dead_host_pen, relay_pen, hkmotw_src_bonus, -rec.get("hint_score", 100), cdn_bonus, php_pen)


def effective_res_bucket(e: dict) -> int:
    """分辨率档按码率修正：低码率不得仅凭分辨率胜出。

    - 真 4K 但码率 <6 Mbps 降到 1080 档（实测深圳卫视 4K 5.69 Mbps，
      不应压过 8 Mbps 的 1080p50）；
    - 1080p 码率 <1.5 Mbps 降到 720 档，<0.8 Mbps 降到 SD 档
      （实测湖南卫视现行源 1080p 仅 0.5 Mbps）。
    码率未知（0）不降档，避免误杀测不到码率的源。
    """
    bucket = res_bucket(int(e.get("res_h", 0) or 0))
    br = float(e.get("stream_bitrate_mbps", 0) or 0)
    if br <= 0:
        return bucket
    if bucket >= 4 and br < 6.0:
        return 3
    if bucket == 3 and br < 0.8:
        return 1
    if bucket == 3 and br < 1.5:
        return 2
    if bucket == 2 and br < 0.5:
        return 1
    return bucket


def quality_rank_key(e: dict) -> tuple:
    grp = e.get("group_norm", "")
    url = e["url"]
    domestic = grp in DOMESTIC_GROUPS
    # 1. Verified video track first (False records are dropped before ranking)
    hv = e.get("has_video")
    hv_rank = 0 if hv is True else (1 if hv is None else 2)
    # 2. For domestic channels: domestic direct MUST beat overseas relay
    relay_pen = 1 if (domestic and is_overseas_relay(url)) else 0
    cdn_rank = 0 if (domestic and is_domestic_cdn(url)) else 1
    # 3. 有效分辨率档（已按码率修正，见 effective_res_bucket）
    rb = -effective_res_bucket(e)
    # 4. 码率优先（同档内）：未知码率按 2 Mbps 中性值，
    #    已知低码（0.5）排在未知之后，已知高码（8）排在未知之前
    br = float(e.get("stream_bitrate_mbps", 0) or 0)
    br_key = -min(br, 30.0) if br > 0 else -2.0
    # 5. High FPS bonus (50/60fps > 25/30fps)
    fps_rank = 0 if float(e.get("fps", 0)) >= 48.0 else 1
    # 6. Direct stream beats dynamic php proxy
    php_pen = 1 if is_dynamic_php(url) else 0
    # 7. Throughput & latency
    spd = float(e.get("speed_kbps", 0.0))
    spd_bucket = 0 if spd >= 1200 else (1 if spd >= 500 else (2 if spd >= 180 else 3))
    lat = float(e.get("latency", 9999.0))
    # 8. Exact res height, bandwidth, IPv4 preference
    return (
        hv_rank,
        relay_pen,
        rb,
        br_key,
        fps_rank,
        php_pen,
        cdn_rank,
        spd_bucket,
        -int(e.get("res_h", 0) or 0),
        -int(e.get("bandwidth", 0) or 0),
        lat,
        1 if is_ipv6_url(url) else 0,
    )


def sort_channel_key(name: str):
    if name == "CCTV-4K":
        return (0, 18, 0, name)
    if name == "CCTV-8K":
        return (0, 19, 0, name)
    m = re.match(r"^CCTV-(\d+)(\+?)", name, re.I)
    if m:
        return (0, int(m.group(1)), 1 if m.group(2) else 0, name)
    if name.upper().startswith("CGTN"):
        return (1, 0, 0, name)
    if name.upper().startswith("CETV"):
        return (1, 1, 0, name)
    return (2, 0, 0, name)



def inject_cctv_tsfile_candidates(candidates: list[dict], seed_items: list[dict], seen_urls: set) -> int:
    """CCTV 种子候选注入：用池中已见的 tsfile 主机拼正确台号。

    上游池常缺 CCTV-13 等台的正确 tsfile 条目（2026-12-26 只剩测试卡胜出），
    但同族主机 0001-0017 台号规律明确。取出现次数最多的至多 3 个 tsfile
    模板 URL，为 CCTV-1..17/5+ 合成正确台号候选进探活池，实测不过自然淘汰。
    """
    from collections import Counter
    templates: Counter = Counter()
    template_url: dict[str, str] = {}
    for rec in list(candidates) + list(seed_items):
        url = rec["url"]
        m = TSFILE_CCTV_RE.search(url)
        if not m or is_tsfile_cctv_mismatch(rec.get("norm_name", ""), url):
            continue
        if not cctv_expected_tsfile_code(rec.get("norm_name", "")):
            continue
        host = get_host(url)
        templates[host] += 1
        template_url.setdefault(host, url)
    added = 0
    for host, _cnt in templates.most_common(3):
        tmpl = template_url[host]
        for num in list(range(1, 18)) + ["5+"]:
            name = f"CCTV-{num}"
            code = cctv_expected_tsfile_code(name)
            if not code:
                continue
            url = TSFILE_CCTV_RE.sub(f"tsfile/live/{code}_", tmpl, count=1)
            if url in seen_urls or BAD_URL_RE.search(url):
                continue
            seen_urls.add(url)
            candidates.append({
                "name": name, "tvg_name": name.replace("-", ""), "tvg_logo": "",
                "group": "央视频道", "source": "cctv-tsfile-seed",
                "url": url, "norm_name": name, "group_norm": "央视频道",
                "latency": 9999.0, "speed_kbps": 0.0, "verified_seg": False,
                "res_w": 0, "res_h": 0, "fps": 0.0, "codec": "",
                "has_video": None, "bandwidth": 0, "stream_bitrate_mbps": 0.0,
                "output_url": url, "hint_score": 220,
            })
            added += 1
    return added

def build_probe_list(candidates: list[dict]) -> list[dict]:
    quota = {
        "央视频道": 18,
        "卫视频道": 18,
        "港澳台频道": 10,
        "地方频道": 4,
    }
    group_prio = {g: i for i, g in enumerate(GROUP_ORDER)}
    # Group candidates by (group, channel) and sort each channel's own candidates by pre_rank
    by_ch: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in candidates:
        by_ch[(r["group_norm"], r["norm_name"])].append(r)
    for key in by_ch:
        by_ch[key].sort(key=pre_rank_candidate)

    probe_list: list[dict] = []
    # Guarantee every channel in each group gets round-robin probe slots before extra backups
    # 热门台配额提升到央视级（18），且地方组内热门台排在普通地方台之前，
    # 避免 MAX_CHECK_CANDIDATES 截断时热门台被挤掉。
    for grp in GROUP_ORDER:
        ch_keys = sorted(
            (k for k in by_ch if k[0] == grp),
            key=lambda k: (0 if k[1] in HOT_CHANNEL_GROUPS else 1, k[1]),
        )
        max_q = max(quota.get(grp, 4), HOT_PROBE_QUOTA)
        per_ch_host: dict[tuple[tuple[str, str], str], int] = defaultdict(int)
        per_ch_idx: dict[tuple[str, str], int] = defaultdict(int)
        per_ch_picked: dict[tuple[str, str], int] = defaultdict(int)
        for _round in range(max_q):
            progressed = False
            for k in ch_keys:
                if len(probe_list) >= MAX_CHECK_CANDIDATES:
                    return probe_list
                ch_quota = HOT_PROBE_QUOTA if k[1] in HOT_CHANNEL_GROUPS else quota.get(grp, 4)
                if per_ch_picked[k] >= ch_quota:
                    continue
                lst = by_ch[k]
                idx = per_ch_idx[k]
                while idx < len(lst):
                    cand = lst[idx]
                    idx += 1
                    hk = (k, get_host(cand["url"]))
                    if per_ch_host[hk] < MAX_PER_HOST_PER_CHANNEL:
                        per_ch_host[hk] += 1
                        per_ch_picked[k] += 1
                        probe_list.append(cand)
                        progressed = True
                        break
                per_ch_idx[k] = idx
            if not progressed:
                break
    return probe_list


def load_seed_entries(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    try:
        txt = open(path, encoding="utf-8").read()
        items = parse_m3u(txt, source_url="seed")
        out = []
        for it in items:
            if BAD_URL_RE.search(it["url"]):
                continue  # 黑名单种子不得靠保留逻辑续命
            norm = normalize_name(it["name"])
            grp = classify_channel(norm, it["group"])
            if not norm or not grp:
                continue
            if is_tsfile_cctv_mismatch(norm, it["url"]):
                continue  # 错台种子不得续命
            out.append({
                **it,
                "norm_name": norm,
                "group_norm": grp,
                "latency": 9999.0,
                "speed_kbps": 0.0,
                "verified_seg": False,
                "res_w": 0,
                "res_h": 0,
                "fps": 0.0,
                "codec": "",
                "has_video": None,
                "bandwidth": 0,
                "stream_bitrate_mbps": 0.0,
                "output_url": it["url"],
                "hint_score": hint_quality_score(it["name"], it["url"]),
                "is_seed": True,
            })
        return out
    except Exception:
        return []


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
            seen_ch_url = set()
            kept = 0
            for e in ch_items:
                out_url = e.get("output_url") or e["url"]
                if out_url in seen_ch_url:
                    continue
                seen_ch_url.add(out_url)
                logo = e.get("tvg_logo") or f"{LOGO_BASE}{urllib.parse.quote(clean_logo_name(ch_name))}.png"
                tvg_name = clean_logo_name(ch_name) if ch_name.startswith("CCTV-") else ch_name
                lines.append(
                    f'#EXTINF:-1 tvg-name="{tvg_name}" tvg-logo="{logo}" group-title="{grp}",{ch_name}'
                )
                lines.append(out_url)
                total += 1
                grp_count += 1
                kept += 1
                if kept >= max_per_ch:
                    break
        by_group_counts[grp] = grp_count
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return total, by_group_counts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("local", "ci"), default="local")
    ap.add_argument("--no-ffprobe", action="store_true")
    args = ap.parse_args()

    global FFPROBE_BIN
    if args.no_ffprobe:
        FFPROBE_BIN = None

    print(f"[INIT] mode={args.mode} ffprobe={'yes' if FFPROBE_BIN else 'no'}")

    with open("sources.txt", "r", encoding="utf-8") as f:
        sources = [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]

    raw_items = []
    ok_sources = 0
    for src in sources:
        try:
            txt = fetch_text(src)
            parsed = parse_m3u(txt, source_url=src)
            raw_items.extend(parsed)
            ok_sources += 1
            print(f"[FETCH] OK {len(parsed):4d} entries from {src}")
        except Exception as e:
            print(f"[FETCH] FAIL {e} from {src}")

    seed_items = load_seed_entries("live.m3u") if args.mode == "ci" else []
    if seed_items:
        print(f"[SEED] Loaded {len(seed_items)} existing live.m3u entries for CI geo-preservation")

    seen_urls = set()
    candidates = []
    ipv6_candidates = []
    for item in raw_items:
        url = clean_url(item["url"])
        if url in seen_urls or BAD_URL_RE.search(url):
            continue
        norm = normalize_name(item["name"])
        if not norm or len(norm) > 28 or is_cgtn_url_mismatch(norm, url):
            continue
        if is_tsfile_cctv_mismatch(norm, url):
            continue  # tsfile 台号与台名不一致 = 错台源（如 0012 标 CCTV-13）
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
            "speed_kbps": 0.0,
            "verified_seg": False,
            "res_w": 0,
            "res_h": 0,
            "fps": 0.0,
            "codec": "",
            "has_video": None,
            "bandwidth": 0,
            "stream_bitrate_mbps": 0.0,
            "output_url": url,
            "hint_score": hint_quality_score(item["name"], url),
        }
        if is_ipv6_url(url):
            ipv6_candidates.append(rec)
        else:
            candidates.append(rec)

    injected = inject_cctv_tsfile_candidates(candidates, seed_items, seen_urls)
    if injected:
        print(f"[SEED] Injected {injected} CCTV tsfile candidates from known hosts")
    probe_list = build_probe_list(candidates)
    print(f"[INFO] Sources={ok_sources}/{len(sources)}, Unique IPv4={len(candidates)}, IPv6={len(ipv6_candidates)}, Probing={len(probe_list)}")

    live_grouped = defaultdict(list)
    ok_count = 0
    fail_reasons = defaultdict(int)
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS_CHECK) as ex:
        futs = [ex.submit(check_stream, r, False) for r in probe_list]
        for fut in concurrent.futures.as_completed(futs):
            ok, rec = fut.result()
            if ok:
                live_grouped[rec["group_norm"]].append(rec)
                ok_count += 1
            else:
                fail_reasons[rec.get("reason", "err")] += 1

    print(f"[STAGE1] SegVerifiedLive={ok_count}/{len(probe_list)} FailReasons={dict(sorted(fail_reasons.items(), key=lambda x: -x[1])[:10])}")

    # Stage 1.5: 无 PDT 入围候选冻结复抓（每台前 FFPROBE_TOP_N 名 + 标 4K 候选，
    # 与 Stage2 ffprobe 集合一致；并行复抓，等待封顶，CI 增量约 1 分钟内）
    frozen_dropped = 0
    recheck_targets: list[dict] = []
    recheck_ids: set[int] = set()
    for grp in GROUP_ORDER:
        by_name_tmp = defaultdict(list)
        for rec in live_grouped[grp]:
            by_name_tmp[rec["norm_name"]].append(rec)
        for ch_name, recs in by_name_tmp.items():
            ranked_tmp = sorted(recs, key=quality_rank_key)
            top_n = HOT_FFPROBE_TOP_N if ch_name in HOT_CHANNEL_GROUPS else FFPROBE_TOP_N
            finalists = list(ranked_tmp[:top_n])
            finalists += [r for r in ranked_tmp[top_n:] if r.get("hint_score", 0) >= 300]
            for rec in finalists:
                meta = rec.get("_playlist_meta")
                if meta and meta.get("pdt_end_epoch") is None and id(rec) not in recheck_ids:
                    recheck_ids.add(id(rec))
                    recheck_targets.append(rec)
    if recheck_targets:
        dropped_ids: set[int] = set()
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS_CHECK) as ex:
            fut_map = {ex.submit(recheck_frozen, r): r for r in recheck_targets}
            for fut in concurrent.futures.as_completed(fut_map):
                keep, rec = fut.result()
                if not keep:
                    dropped_ids.add(id(fut_map[fut]))
                    frozen_dropped += 1
                    fail_reasons[rec.get("reason", "frozen_playlist")] += 1
        if dropped_ids:
            for grp in GROUP_ORDER:
                live_grouped[grp] = [r for r in live_grouped[grp] if id(r) not in dropped_ids]
    print(f"[STAGE1.5] FrozenRecheck targets={len(recheck_targets)} dropped={frozen_dropped}")

    # Stage 2: ffprobe real resolution/codec/fps；每台前 N 名 + 标 4K 候选全部
    to_probe = []
    other_live = defaultdict(list)
    for grp in GROUP_ORDER:
        by_name = defaultdict(list)
        for rec in live_grouped[grp]:
            by_name[rec["norm_name"]].append(rec)
        for ch_name, recs in by_name.items():
            ranked = sorted(recs, key=quality_rank_key)
            top_n = HOT_FFPROBE_TOP_N if ch_name in HOT_CHANNEL_GROUPS else FFPROBE_TOP_N
            probe_set = list(ranked[:top_n])
            extra_4k = [
                r for r in ranked[top_n:]
                if r.get("hint_score", 0) >= 300 or int(r.get("res_h", 0) or 0) >= 2000
            ][:FFPROBE_4K_MAX_PER_CHANNEL]
            probe_set += extra_4k
            probe_ids = {id(r) for r in probe_set}
            to_probe.extend(probe_set)
            for rec in ranked:
                if id(rec) not in probe_ids:
                    other_live[grp].append(rec)

    probed_results = defaultdict(list)
    dropped_audio_or_bad = 0
    res_stats = defaultdict(int)
    if FFPROBE_BIN and to_probe:
        print(f"[STAGE2] ffprobe checking {len(to_probe)} top candidates...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS_PROBE) as ex:
            futs = [ex.submit(ffprobe_stream, r) for r in to_probe]
            for fut in concurrent.futures.as_completed(futs):
                rec = fut.result()
                if rec.get("has_video") is False:
                    dropped_audio_or_bad += 1
                    continue
                probed_results[rec["group_norm"]].append(rec)
                rh = int(rec.get("res_h", 0))
                if rh >= 2000:
                    res_stats["4K"] += 1
                elif rh >= 1000:
                    res_stats["1080p"] += 1
                elif rh >= 700:
                    res_stats["720p"] += 1
                elif rh > 0:
                    res_stats["SD"] += 1
                else:
                    res_stats["unknown"] += 1
        print(f"[STAGE2] VerifiedVideo={sum(len(v) for v in probed_results.values())}, DroppedBad={dropped_audio_or_bad}, Res={dict(res_stats)}")
    else:
        for rec in to_probe:
            probed_results[rec["group_norm"]].append(rec)

    # Combine verified top + remaining live
    final_grouped = defaultdict(list)
    for grp in GROUP_ORDER:
        final_grouped[grp].extend(probed_results[grp])
        final_grouped[grp].extend(other_live[grp])

    # In CI mode (overseas GitHub runner), preserve existing domestic direct seeds if only timed out (not 404/410/html/pure_audio)
    geo_preserved = 0
    if args.mode == "ci" and seed_items:
        # 新鲜度/黑名单类失败绝不保留种子（防冻结假源续命）
        dead_reasons = {
            "http_404", "http_410", "html", "pure_audio", "bad_seg_url",
            "blacklisted", "stale_pdt", "vod_endlist", "frozen_playlist", "tsfile_mismatch",
        }
        have_ch_url = {(r["group_norm"], r["norm_name"]): r for grp in GROUP_ORDER for r in final_grouped[grp]}
        with concurrent.futures.ThreadPoolExecutor(max_workers=24) as ex:
            seed_futs = {ex.submit(check_seed_stream, s): s for s in seed_items if is_domestic_cdn(s["url"])}
            for fut in concurrent.futures.as_completed(seed_futs):
                s = seed_futs[fut]
                ok, rec = fut.result()
                key = (s["group_norm"], s["norm_name"])
                if ok:
                    final_grouped[s["group_norm"]].append(rec)
                else:
                    reason = rec.get("reason", "")
                    if reason not in dead_reasons:
                        # Keep domestic direct seed if no verified domestic replacement beat it
                        cur = have_ch_url.get(key)
                        if cur is None or is_overseas_relay(cur["url"]):
                            s["latency"] = 200.0
                            s["has_video"] = True
                            final_grouped[s["group_norm"]].append(s)
                            geo_preserved += 1
        print(f"[SEED] Geo-preserved {geo_preserved} domestic direct seed streams")

    live_total, live_by_group = write_m3u("live.m3u", final_grouped, max_per_ch=MAX_URLS_PER_CHANNEL_LIVE)

    # For live_full.m3u: strictly use verified live streams (max 2 per ch), no dead unverified IPv6 spam
    full_total, full_by_group = write_m3u("live_full.m3u", final_grouped, max_per_ch=MAX_URLS_PER_CHANNEL_FULL)

    # Quality metrics on final live.m3u winners
    win_domestic_cnt = 0
    win_domestic_total = 0
    win_overseas_relay_cnt = 0
    win_res = defaultdict(int)
    win_speeds = []
    win_lats = []
    win_bitrates_main = []  # 央视+卫视 winner 码率（Mbps，已知码率才计）
    for grp in GROUP_ORDER:
        by_name = defaultdict(list)
        for e in final_grouped[grp]:
            by_name[e["norm_name"]].append(e)
        for ch_name, recs in by_name.items():
            best = sorted(recs, key=quality_rank_key)[0]
            if grp in DOMESTIC_GROUPS:
                win_domestic_total += 1
                if is_domestic_cdn(best["url"]):
                    win_domestic_cnt += 1
                if is_overseas_relay(best["url"]):
                    win_overseas_relay_cnt += 1
            rh = int(best.get("res_h", 0))
            if rh >= 2000:
                win_res["4K"] += 1
            elif rh >= 1000:
                win_res["1080p"] += 1
            elif rh >= 700:
                win_res["720p"] += 1
            elif rh > 0:
                win_res["SD"] += 1
            else:
                win_res["unknown"] += 1
            if best.get("speed_kbps", 0) > 0:
                win_speeds.append(best["speed_kbps"])
            if best.get("latency", 9999) < 9000:
                win_lats.append(best["latency"])
            if grp in ("央视频道", "卫视频道") and float(best.get("stream_bitrate_mbps", 0) or 0) > 0:
                win_bitrates_main.append(float(best["stream_bitrate_mbps"]))

    avg_speed = round(sum(win_speeds) / len(win_speeds), 1) if win_speeds else 0.0
    avg_lat = round(sum(win_lats) / len(win_lats), 1) if win_lats else 0.0
    win_bitrates_main.sort()
    median_bitrate_main = (
        round(win_bitrates_main[len(win_bitrates_main) // 2], 2) if win_bitrates_main else 0.0
    )
    dropped_stale = fail_reasons.get("stale_pdt", 0) + fail_reasons.get("vod_endlist", 0)
    dropped_frozen = fail_reasons.get("frozen_playlist", 0)

    now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    stats = {
        "updated_at": now_utc,
        "mode": args.mode,
        "ffprobe_enabled": bool(FFPROBE_BIN),
        "sources_fetched": f"{ok_sources}/{len(sources)}",
        "raw_total": len(raw_items),
        "probed": len(probe_list),
        "live_raw_ok": ok_count,
        "dropped_no_video": dropped_audio_or_bad,
        "geo_preserved_seeds": geo_preserved,
        "live_m3u_entries": live_total,
        "live_by_group": live_by_group,
        "full_m3u_entries": full_total,
        "full_by_group": full_by_group,
        "winner_resolution": dict(win_res),
        "domestic_cdn_winners": f"{win_domestic_cnt}/{win_domestic_total}",
        "overseas_relay_in_domestic": win_overseas_relay_cnt,
        "avg_segment_speed_kbps": avg_speed,
        "avg_latency_ms": avg_lat,
        "dropped_stale_pdt_or_vod": dropped_stale,
        "dropped_frozen_playlist": dropped_frozen,
        "winner_bitrate_median_mbps_cctv_satellite": median_bitrate_main,
        "winner_bitrate_known_cctv_satellite": len(win_bitrates_main),
        "hot_channels_present": sorted(
            {e["norm_name"] for grp in GROUP_ORDER for e in final_grouped[grp]}
            & set(HOT_CHANNEL_GROUPS)
        ),
    }
    with open("stats.json", "w", encoding="utf-8", newline="\n") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)

    readme = f"""# iptv-m3u

自动化聚合、分片测活、`ffprobe` 真画质核验的中文直播源仓库（每 6 小时由 GitHub Actions 自动更新）。

## 订阅地址

- **精简高清源（推荐，每台 1 条实测最优线路）**  
  `https://raw.githubusercontent.com/xiaotian112233/iptv-m3u/main/live.m3u`
- **双线备用源（每台最多 2 条已测活线路）**  
  `https://raw.githubusercontent.com/xiaotian112233/iptv-m3u/main/live_full.m3u`

## 核心优化（已淘汰假高清与纯音频/游戏流）

1. **真实 HLS 分片测活**：不再只读主清单前 32KB；自动跟踪 master playlist 最高画质变体，并实测下载媒体分片验证吞吐速度与起播延迟。
2. **新鲜度核验（防冻结假源）**：节目时间（PROGRAM-DATE-TIME）距今超过 30 分钟、带 ENDLIST 的点播/轮播直接淘汰；无节目时间的入围候选间隔复抓，播放列表序号与分片不变判定冻结淘汰。已知冻结源族整族拦截，种子保留同样过新鲜度检查。
3. **`ffprobe` 真画质 + 码率核验**：每频道前 3 条候选与全部标 4K 候选做视频轨、真实分辨率、帧率探测；分片码率实测进打分，低码 4K 不压高码 1080p、低码 1080p 重罚，剔除纯音频流与假 4K/8K。
4. **国内直连优先**：央视/卫视/地方台优先国内直连 CDN 线路，海外低码率中转站仅在无国内可用源时兜底；港澳台采用每日抽帧核验与官方直连源优先。
5. **严格去重与过滤**：统一 CCTV / CGTN / 港澳台繁简别名，拦截游戏直播、广告流、购物台、广播电台及 `##` 脏拼接 URL。

## 最新统计（{now_utc}，模式 `{args.mode}`）

| 分类 | `live.m3u`（每台1条） | `live_full.m3u`（最多2条） |
| --- | ---: | ---: |
| 央视频道 | {live_by_group['央视频道']} | {full_by_group['央视频道']} |
| 卫视频道 | {live_by_group['卫视频道']} | {full_by_group['卫视频道']} |
| 港澳台频道 | {live_by_group['港澳台频道']} | {full_by_group['港澳台频道']} |
| 地方频道 | {live_by_group['地方频道']} | {full_by_group['地方频道']} |

- `live.m3u` 总频道数：**{live_total}**
- `live_full.m3u` 总线路数：**{full_total}**
- 上游源：{ok_sources}/{len(sources)} 个（原始 {len(raw_items)} 条，分片实测 {len(probe_list)} 条，可用 {ok_count} 条，剔除无视频轨 {dropped_audio_or_bad} 条）
- `live.m3u` 实测画质分布：`4K={win_res['4K']}` / `1080p={win_res['1080p']}` / `720p={win_res['720p']}` / `SD={win_res['SD']}` / `未知={win_res['unknown']}`
- 国内台直连域名占比：**{win_domestic_cnt}/{win_domestic_total}**（海外中转兜底：{win_overseas_relay_cnt}）
- 平均分片吞吐：**{avg_speed} KB/s**，平均起播耗时：**{avg_lat} ms**
- 央视+卫视 winner 码率中位数：**{median_bitrate_main} Mbps**（已知码率 {len(win_bitrates_main)} 台）；本轮淘汰冻结/过期源：节目时间过期或点播 {dropped_stale} 条、播放列表冻结 {dropped_frozen} 条
"""
    with open("README.md", "w", encoding="utf-8", newline="\n") as f:
        f.write(readme)

    print(
        f"[DONE] live={live_total}, full={full_total}, domestic_cdn={win_domestic_cnt}/{win_domestic_total}, "
        f"overseas_relay={win_overseas_relay_cnt}, res={dict(win_res)}, avg_spd={avg_speed}KB/s, avg_lat={avg_lat}ms"
    )


if __name__ == "__main__":
    main()
