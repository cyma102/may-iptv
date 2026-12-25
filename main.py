#!/usr/bin/env python3
"""May 直播源：采集上游播放列表，按 channels.json 分组筛选、去重、测活后
生成 live.txt / result.txt / live.m3u。

配置都在同目录的三个文件里，不用改代码：
- sources.txt   上游源地址，一行一个，# 开头为注释
- channels.json 分组与频道名单（白名单 + 顺序 + 别名）
- custom.txt    自己固定的频道，一行「频道名,播放地址」

基于 yanghanhanyingshi/iptv（MIT 许可证）修改。
"""

import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}

TEST_TIMEOUT = 3
MAX_WORKERS = 30
# 每频道最多保留的线路数：央视等热门频道上游能匹配到几十条，
# 全留会让测活和播放列表都膨胀，20 条备用足够。
MAX_LINES_PER_CHANNEL = 20
CUSTOM_GROUP = "我的频道"

# CCTV 频道号 -> 展示名（归一化用）
CCTV_NAME_FULL = {
    "1": "CCTV1综合",
    "2": "CCTV2财经",
    "3": "CCTV3综艺",
    "4": "CCTV4中文国际",
    "5": "CCTV5体育",
    "5+": "CCTV5+体育赛事",
    "6": "CCTV6电影",
    "7": "CCTV7国防军事",
    "8": "CCTV8电视剧",
    "9": "CCTV9纪录",
    "10": "CCTV10科教",
    "11": "CCTV11戏曲",
    "12": "CCTV12社会与法",
    "13": "CCTV13新闻",
    "14": "CCTV14少儿",
    "15": "CCTV15音乐",
    "17": "CCTV17农业农村",
}

# ---------------------------------------------------------------------------
# 广告过滤
# 英文词按「词段」匹配：把文本按非字母数字切开，某个词段与关键词完全相等
# 才算广告。这样 download、shadow 这类只是包含 ad 字母组合的词不会误杀，
# 而 example.com/ad/、ads.example.com 这类仍会被拦。
# ---------------------------------------------------------------------------
AD_WORDS = {
    "ad", "ads", "advert", "advertise", "advertising", "promo", "promotion",
    "guanggao", "click", "track", "tracking", "banner", "push", "market",
    "shop", "mall", "catvod", "tg",
}
AD_NAME_KEYWORDS = ["广告", "推广", "招商", "购物", "商城", "优惠", "带货", "营销"]


def _segments(text):
    return [s for s in re.split(r"[^a-z0-9]+", str(text).lower()) if s]


def is_ad_url(url):
    return any(seg in AD_WORDS for seg in _segments(url))


def is_ad_channel(name, url=""):
    if any(k in str(name) for k in AD_NAME_KEYWORDS):
        return True
    if any(seg in AD_WORDS for seg in _segments(name)):
        return True
    return bool(url) and is_ad_url(url)


# ---------------------------------------------------------------------------
# 配置加载
# ---------------------------------------------------------------------------
def load_sources(path):
    """sources.txt：一行一个上游源地址，# 开头为注释。"""
    sources = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            sources.append(line)
    return sources


def load_channels_config(path):
    """channels.json -> [{"name": 组名, "channels": [{"name":..., "aliases":[...]}]}]

    频道条目可以是纯字符串，也可以是 {"name": "...", "aliases": [...]}。
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    raw_groups = data.get("groups", []) if isinstance(data, dict) else data
    groups = []
    for raw_group in raw_groups:
        channels = []
        for entry in raw_group.get("channels", []):
            if isinstance(entry, str):
                channels.append({"name": entry, "aliases": []})
            else:
                channels.append({
                    "name": entry["name"],
                    "aliases": list(entry.get("aliases", [])),
                })
        groups.append({"name": raw_group["name"], "channels": channels})
    return groups


def load_custom(path):
    """custom.txt：一行「频道名,播放地址」，# 开头为注释。

    支持分组行「组名,#genre#」：其后的频道进该组，直到下一个分组行；
    第一个分组行之前的频道进「我的频道」组。
    返回 [(group, name, url)]。
    """
    path = Path(path)
    if not path.exists():
        return []
    items = []
    group = CUSTOM_GROUP
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith(",#genre#"):
            group = line[: -len(",#genre#")].strip() or CUSTOM_GROUP
            continue
        if "," in line:
            name, url = line.split(",", 1)
            name, url = name.strip(), url.strip()
            if name and url.startswith(("http://", "https://")):
                items.append((group, name, clean_url(url)))
    return items


# ---------------------------------------------------------------------------
# 解析上游播放列表（m3u / txt / csv / 混在 HTML 里的链接）
# ---------------------------------------------------------------------------
def clean_url(url):
    """去掉播放地址后面 $ 开头的线路标注（如 $线路1）。"""
    return url.split("$", 1)[0].strip()


def parse_channels(text):
    """解析成 [(频道名, 播放地址)]，已过滤广告、已去重（保留首次出现）。"""
    channels = []
    name = None
    text = (text or "").replace("\ufeff", "")

    def add(ch_name, url):
        url = clean_url(url)
        if ch_name and url and not is_ad_channel(ch_name, url):
            channels.append((ch_name.strip(), url))

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        # m3u 频道信息行
        if line.startswith("#EXTINF"):
            name = line.rsplit(",", 1)[-1].strip() if "," in line else None
            if name and is_ad_channel(name):
                name = None
            continue
        if line.startswith("#"):
            continue

        # 分组行：组名,#genre#
        if line.endswith(",#genre#"):
            name = None
            continue

        # 纯地址行（承接上一行 #EXTINF 的频道名）
        if line.startswith(("http://", "https://")):
            if name:
                add(name, line)
                name = None
            else:
                m = re.search(r"/([^/?]+)\.(?:m3u8|ts|m3u)", line)
                add(m.group(1) if m else "未知频道", line)
            continue

        # txt/csv 行：频道名,播放地址
        if "," in line and "http" in line:
            ch_name, _, rest = line.partition(",")
            rest = rest.strip()
            if rest.startswith(("http://", "https://")):
                add(ch_name.strip(), rest)
                continue

        # HTML/JS 里混着的链接兜底提取
        if "http" in line and any(ext in line for ext in (".m3u8", ".ts", ".m3u")):
            for url in re.findall(r"https?://[^\s\"'<>]+", line):
                m = re.search(r"/([^/?]+)\.(?:m3u8|ts|m3u)", url)
                add(m.group(1) if m else "解析源", url)

    seen = set()
    unique = []
    for item in channels:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def _fetch_once(url):
    headers = dict(HEADERS)
    headers.update({
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
    })
    resp = requests.get(url, headers=headers, timeout=20, allow_redirects=True)
    resp.raise_for_status()
    # 优先按 UTF-8 解码：apparent_encoding 对中文播放列表经常误判成
    # 西欧编码，导致频道名乱码、匹配不上。UTF-8 解不开再退回猜测编码。
    try:
        return resp.content.decode("utf-8-sig")
    except UnicodeDecodeError:
        resp.encoding = resp.apparent_encoding or "utf-8"
        return resp.text


def fetch_text(url):
    """抓取一个上游源的文本，失败返回空字符串。

    raw.githubusercontent.com 直连经常超时，失败时自动经 gh-proxy 代理重试一次。
    """
    try:
        return _fetch_once(url)
    except Exception as exc:  # 单个源失败不影响其他源
        if "raw.githubusercontent.com" in url:
            try:
                return _fetch_once(f"https://gh-proxy.org/{url}")
            except Exception:
                pass
        print(f"[源抓取失败] {url} | {exc}")
        return ""


# ---------------------------------------------------------------------------
# 频道归类
# ---------------------------------------------------------------------------
_CCTV_RE = re.compile(r"CCTV[-_ ]?(\d+)(\+)?", re.IGNORECASE)


def normalize_cctv(name):
    """CCTV-1 / CCTV1综合 / cctv5+ 等归一化为展示名；非 CCTV 返回 None。"""
    m = _CCTV_RE.search(str(name).upper().replace(" ", ""))
    if not m:
        return None
    key = m.group(1) + ("+" if m.group(2) else "")
    return CCTV_NAME_FULL.get(key, f"CCTV{key}")


def _match_channel(raw_name, groups):
    """把原始频道名匹配到配置里的 (组名, 频道展示名)，匹配不上返回 None。

    规则：频道名或别名被原始名包含即归入该频道（不区分大小写、忽略空格）。
    CCTV 特殊处理：先归一化再精确匹配，避免 CCTV1 误配 CCTV10。
    """
    canonical = normalize_cctv(raw_name)
    raw_compact = str(raw_name).upper().replace(" ", "")
    for group in groups:
        for channel in group["channels"]:
            candidates = [channel["name"]] + channel["aliases"]
            if canonical:
                for cand in candidates:
                    if cand == canonical or normalize_cctv(cand) == canonical:
                        return group["name"], channel["name"]
                continue
            for cand in candidates:
                cand_compact = str(cand).upper().replace(" ", "")
                if cand_compact and cand_compact in raw_compact:
                    return group["name"], channel["name"]
    return None


def collect_channels(raw_channels, groups, custom_channels=()):
    """归类并去重，返回 [(组名, [(频道名, [地址...]), ...]), ...]（保持配置顺序）。

    custom_channels（custom.txt）条目为 (组名, 频道名, 地址)，
    旧式 (频道名, 地址) 进「我的频道」组。自定义组名与配置组重名时
    自动加「·自定义」后缀区分，自定义组排在配置组之后（按出现顺序）。
    """
    # group_name -> {channel_name: [urls]}，dict 保序
    collected = {}
    for group in groups:
        collected[group["name"]] = {ch["name"]: [] for ch in group["channels"]}
    if CUSTOM_GROUP not in collected:
        collected[CUSTOM_GROUP] = {}
    config_group_names = {group["name"] for group in groups}

    def put(group_name, channel_name, url):
        urls = collected.setdefault(group_name, {}).setdefault(channel_name, [])
        if url not in urls and len(urls) < MAX_LINES_PER_CHANNEL:
            urls.append(url)

    for raw_name, url in raw_channels:
        matched = _match_channel(raw_name, groups)
        if matched:
            put(matched[0], matched[1], url)

    for item in custom_channels:
        if len(item) == 3:
            group_name, raw_name, url = item
        else:
            group_name, (raw_name, url) = CUSTOM_GROUP, item
        if group_name in config_group_names and group_name != CUSTOM_GROUP:
            group_name = f"{group_name}·自定义"
        display = normalize_cctv(raw_name) or raw_name
        put(group_name, display, url)

    return [
        (group_name, list(channels.items()))
        for group_name, channels in collected.items()
    ]


# ---------------------------------------------------------------------------
# 测活
# ---------------------------------------------------------------------------
def check_url_alive(url, timeout=TEST_TIMEOUT):
    """HEAD 或 GET 有正常响应（状态码 <400 且能读到数据）才算活。"""
    if is_ad_url(url):
        return False
    try:
        resp = requests.head(url, timeout=timeout, headers=HEADERS, allow_redirects=True)
        if resp.status_code < 400:
            return True
    except Exception:
        pass
    try:
        resp = requests.get(
            url, timeout=timeout, headers=HEADERS, stream=True, allow_redirects=True
        )
        if resp.status_code >= 400:
            return False
        for chunk in resp.iter_content(chunk_size=1024):
            if chunk:
                return True
        return False
    except Exception:
        return False


def batch_check_alive(urls, checker=check_url_alive):
    """并发测活，保持原顺序，只返回活的地址。"""
    if not urls:
        return []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        results = list(executor.map(checker, urls))
    return [url for url, ok in zip(urls, results) if ok]


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------
def build_outputs(collected, valid_map):
    """生成 (live.txt, result.txt, live.m3u) 三份文本。

    collected: collect_channels 的返回值（原始、已去重）
    valid_map: {(组名, 频道名): [测活通过的地址]}
    """
    live_lines, result_lines, m3u_lines = [], [], ["#EXTM3U"]
    for group_name, channels in collected:
        live_lines.append(f"{group_name},#genre#")
        result_lines.append(f"{group_name},#genre#")
        for channel_name, urls in channels:
            for idx, url in enumerate(urls, 1):
                result_lines.append(f"{channel_name},{url}$线路{idx}")
            for idx, url in enumerate(valid_map.get((group_name, channel_name), []), 1):
                live_lines.append(f"{channel_name},{url}$线路{idx}")
                m3u_lines.append(f'#EXTINF:-1 group-title="{group_name}",{channel_name}')
                m3u_lines.append(url)
    return (
        "\n".join(live_lines) + "\n",
        "\n".join(result_lines) + "\n",
        "\n".join(m3u_lines) + "\n",
    )


def process_and_write(base_dir, raw_channels, groups, custom_channels=(),
                      alive_checker=check_url_alive):
    """归类 -> 测活 -> 写三份文件，返回统计 dict。"""
    base_dir = Path(base_dir)
    collected = collect_channels(raw_channels, groups, custom_channels)

    valid_map = {}
    total = valid_total = 0
    for group_name, channels in collected:
        for channel_name, urls in channels:
            total += len(urls)
            valid = batch_check_alive(urls, checker=alive_checker)
            valid_map[(group_name, channel_name)] = valid
            valid_total += len(valid)
            print(f"[{group_name}] {channel_name}: {len(valid)}/{len(urls)} 条可用")

    live_txt, result_txt, live_m3u = build_outputs(collected, valid_map)
    (base_dir / "live.txt").write_text(live_txt, encoding="utf-8")
    (base_dir / "result.txt").write_text(result_txt, encoding="utf-8")
    (base_dir / "live.m3u").write_text(live_m3u, encoding="utf-8")
    print(f"完成：共 {total} 条线路（已去重），测活通过 {valid_total} 条")
    return {"total": total, "valid": valid_total}


def main(base_dir=BASE_DIR, fetch_func=fetch_text, alive_checker=check_url_alive):
    base_dir = Path(base_dir)
    sources = load_sources(base_dir / "sources.txt")
    groups = load_channels_config(base_dir / "channels.json")
    custom_channels = load_custom(base_dir / "custom.txt")

    raw_channels = []
    for src in sources:
        print(f"正在抓取源: {src}")
        text = fetch_func(src)
        parsed = parse_channels(text) if text else []
        print(f"  解析到 {len(parsed)} 个频道条目")
        raw_channels.extend(parsed)
    print(f"总共解析到 {len(raw_channels)} 个频道条目（已过滤广告）")

    if custom_channels:
        print(f"custom.txt 自有频道 {len(custom_channels)} 条")

    return process_and_write(
        base_dir, raw_channels, groups, custom_channels,
        alive_checker=alive_checker,
    )


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
