# iptv-m3u

自动化聚合、检测并剔除失效链接的中文直播源仓库（每 6 小时由 GitHub Actions 自动更新）。

## 订阅地址

- **精简可用源（推荐，已测速排序、剔除失效链接）**  
  `https://raw.githubusercontent.com/xiaotian112233/iptv-m3u/main/live.m3u`
- **完整双栈源（已验证 IPv4 优先 + IPv6 备用）**  
  `https://raw.githubusercontent.com/xiaotian112233/iptv-m3u/main/live_full.m3u`

## 最新统计（2026-12-18 05:25 UTC）

| 分类 | 可用频道数 | 保留线路数 |
| --- | ---: | ---: |
| 央视频道 | 52 | 203 |
| 卫视频道 | 44 | 167 |
| 港澳台频道 | 58 | 134 |
| 地方频道 | 326 | 521 |

- `live.m3u` 总条目：**823**
- `live_full.m3u` 总条目：**864**（含 65 条 IPv6 备用候选）
- 抓取上游源：8 个（共 4226 条原始条目，本次实测 1713 条，可用 1025 条）

> 说明：GitHub Actions 在海外节点执行探测，可能过滤掉部分仅限中国大陆/运营商 IPv6 访问的优质源；如家宽支持 IPv6，可同时订阅 `live_full.m3u`。
