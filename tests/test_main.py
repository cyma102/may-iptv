"""单元测试：全部 mock 网络，不抓上游、不测活真实地址。

运行：python -m unittest discover -s tests -v
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main as iptv


def make_groups(my_channels=None):
    return [
        {"name": "央视卫视", "channels": [
            {"name": "CCTV1综合", "aliases": ["CCTV1", "央视1套"]},
            {"name": "CCTV5体育", "aliases": ["CCTV5"]},
            {"name": "CCTV5+体育赛事", "aliases": ["CCTV5+"]},
            {"name": "CCTV10科教", "aliases": ["CCTV10"]},
            {"name": "湖南卫视", "aliases": []},
        ]},
        {"name": "香港频道", "channels": [
            {"name": "翡翠台", "aliases": ["TVB翡翠台"]},
        ]},
        {"name": "我的频道", "channels": my_channels or []},
    ]


class ParseTest(unittest.TestCase):
    def test_parse_m3u(self):
        text = (
            "#EXTM3U\n"
            '#EXTINF:-1 group-title="央视",CCTV1综合\n'
            "http://example.com/cctv1.m3u8\n"
            "#EXTINF:-1,湖南卫视\n"
            "http://example.com/hunan.m3u8\n"
        )
        self.assertEqual(
            iptv.parse_channels(text),
            [("CCTV1综合", "http://example.com/cctv1.m3u8"),
             ("湖南卫视", "http://example.com/hunan.m3u8")],
        )

    def test_parse_txt_and_genre_and_suffix(self):
        text = (
            "央视卫视,#genre#\n"
            "CCTV1综合,http://example.com/cctv1.m3u8$线路1\n"
            "湖南卫视,http://example.com/hunan.m3u8\n"
            "# 注释行\n"
        )
        self.assertEqual(
            iptv.parse_channels(text),
            [("CCTV1综合", "http://example.com/cctv1.m3u8"),
             ("湖南卫视", "http://example.com/hunan.m3u8")],
        )

    def test_parse_dedupes(self):
        text = "湖南卫视,http://example.com/h.m3u8\n湖南卫视,http://example.com/h.m3u8\n"
        self.assertEqual(len(iptv.parse_channels(text)), 1)


class AdFilterTest(unittest.TestCase):
    def test_ad_substring_not_killed(self):
        # download / shadow 只是包含 ad 字母组合，不应误杀
        self.assertFalse(iptv.is_ad_url("http://example.com/download/live.m3u8"))
        self.assertFalse(iptv.is_ad_url("http://shadow.example.com/live.m3u8"))
        parsed = iptv.parse_channels("湖南卫视,http://example.com/download/h.m3u8\n")
        self.assertEqual(len(parsed), 1)

    def test_real_ad_killed(self):
        self.assertTrue(iptv.is_ad_url("http://example.com/ad/live.m3u8"))
        self.assertTrue(iptv.is_ad_url("http://ads.example.com/live.m3u8"))
        self.assertTrue(iptv.is_ad_url("http://example.com/tg/live.m3u8"))
        self.assertTrue(iptv.is_ad_channel("广告购物台", "http://example.com/x.m3u8"))


class NormalizeTest(unittest.TestCase):
    def test_cctv_aliases(self):
        self.assertEqual(iptv.normalize_cctv("CCTV-1"), "CCTV1综合")
        self.assertEqual(iptv.normalize_cctv("CCTV1综合"), "CCTV1综合")
        self.assertEqual(iptv.normalize_cctv("cctv5+"), "CCTV5+体育赛事")
        self.assertEqual(iptv.normalize_cctv("CCTV10"), "CCTV10科教")
        self.assertIsNone(iptv.normalize_cctv("湖南卫视"))

    def test_cctv1_not_matched_to_cctv10(self):
        collected = iptv.collect_channels(
            [("CCTV10", "http://example.com/10.m3u8"),
             ("CCTV-1", "http://example.com/1.m3u8"),
             ("央视1套", "http://example.com/1b.m3u8")],
            make_groups(),
        )
        channels = dict(collected[0][1])
        self.assertEqual(channels["CCTV10科教"], ["http://example.com/10.m3u8"])
        self.assertEqual(
            channels["CCTV1综合"],
            ["http://example.com/1.m3u8", "http://example.com/1b.m3u8"],
        )


class CollectTest(unittest.TestCase):
    def test_my_channel_released_by_alias(self):
        groups = make_groups(my_channels=[
            {"name": "广东珠江", "aliases": ["珠江台"]},
        ])
        collected = iptv.collect_channels(
            [("珠江台HD", "http://example.com/zj.m3u8"),
             ("某地方台", "http://example.com/other.m3u8")],  # 不在名单，应被过滤
            groups,
        )
        my = dict(collected[-1][1])
        self.assertEqual(my["广东珠江"], ["http://example.com/zj.m3u8"])

    def test_custom_merged_into_my_channel_and_deduped(self):
        collected = iptv.collect_channels(
            [("湖南卫视", "http://example.com/h.m3u8")],
            make_groups(),
            custom_channels=[
                ("我的台", "http://example.com/mine.m3u8"),
                ("我的台", "http://example.com/mine.m3u8"),  # 重复，应去重
            ],
        )
        my = dict(collected[-1][1])
        self.assertEqual(my["我的台"], ["http://example.com/mine.m3u8"])


class AliveCheckTest(unittest.TestCase):
    def _resp(self, status, chunks=()):
        resp = MagicMock()
        resp.status_code = status
        resp.iter_content.return_value = iter(chunks)
        return resp

    def test_get_error_status_not_alive(self):
        with patch.object(iptv.requests, "head", return_value=self._resp(403)), \
             patch.object(iptv.requests, "get", return_value=self._resp(403, [b"err"])):
            self.assertFalse(iptv.check_url_alive("http://example.com/x.m3u8"))

    def test_get_ok_with_data_alive(self):
        with patch.object(iptv.requests, "head", return_value=self._resp(405)), \
             patch.object(iptv.requests, "get", return_value=self._resp(200, [b"data"])):
            self.assertTrue(iptv.check_url_alive("http://example.com/x.m3u8"))


class EndToEndTest(unittest.TestCase):
    def test_main_writes_three_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "sources.txt").write_text(
                "# 注释\nhttp://upstream.example.com/live.txt\n", encoding="utf-8")
            (base / "channels.json").write_text(json.dumps(
                {"groups": make_groups(my_channels=[
                    {"name": "广东珠江", "aliases": ["珠江台"]}])},
                ensure_ascii=False), encoding="utf-8")
            (base / "custom.txt").write_text(
                "# 模板\n我的台,http://example.com/mine.m3u8\n", encoding="utf-8")

            upstream = (
                "央视卫视,#genre#\n"
                "CCTV-1,http://example.com/cctv1.m3u8\n"
                "CCTV-1,http://example.com/cctv1.m3u8\n"       # 重复
                "湖南卫视,http://example.com/dead.m3u8\n"       # 测活不过
                "珠江台,http://example.com/zj.m3u8\n"
            )
            stats = iptv.main(
                base_dir=base,
                fetch_func=lambda url: upstream,
                alive_checker=lambda url: "dead" not in url,
            )
            self.assertEqual(stats, {"total": 4, "valid": 3})

            live = (base / "live.txt").read_text(encoding="utf-8")
            result = (base / "result.txt").read_text(encoding="utf-8")
            m3u = (base / "live.m3u").read_text(encoding="utf-8")

            # 分组行与线路后缀格式
            self.assertIn("央视卫视,#genre#", live)
            self.assertIn("我的频道,#genre#", live)
            self.assertIn("CCTV1综合,http://example.com/cctv1.m3u8$线路1", live)
            # 死链只进原始版，不进测活版
            self.assertNotIn("dead.m3u8", live)
            self.assertIn("湖南卫视,http://example.com/dead.m3u8$线路1", result)
            # 原始版去重：同一地址只出现一次
            self.assertEqual(result.count("cctv1.m3u8"), 1)
            # 我的频道：上游放行 + custom 合并
            self.assertIn("广东珠江,http://example.com/zj.m3u8$线路1", live)
            self.assertIn("我的台,http://example.com/mine.m3u8$线路1", live)
            # M3U 格式
            self.assertTrue(m3u.startswith("#EXTM3U"))
            self.assertIn('#EXTINF:-1 group-title="央视卫视",CCTV1综合', m3u)
            self.assertIn('#EXTINF:-1 group-title="我的频道",我的台', m3u)


class ImproveTest(unittest.TestCase):
    def test_alias_dongnan_weishi(self):
        groups = [{"name": "央视卫视", "channels": [
            {"name": "福建卫视", "aliases": ["东南卫视", "福建东南卫视"]},
        ]}, {"name": "我的频道", "channels": []}]
        collected = iptv.collect_channels(
            [("东南卫视", "http://example.com/dn.m3u8")], groups, ())
        self.assertEqual(collected[0][1][0][1], ["http://example.com/dn.m3u8"])

    def test_max_lines_per_channel(self):
        raw = [("湖南卫视", f"http://example.com/h{i}.m3u8") for i in range(50)]
        collected = iptv.collect_channels(raw, make_groups(), ())
        hunan = dict(collected[0][1])["湖南卫视"]
        self.assertEqual(len(hunan), iptv.MAX_LINES_PER_CHANNEL)

    def test_custom_groups_preserved_and_renamed_on_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "custom.txt"
            path.write_text(
                "# 注释\n"
                "散台,http://example.com/san.m3u8\n"
                "央视卫视,#genre#\n"
                "CCTV-1综合,http://example.com/c1.m3u8\n"
                "央广广播,#genre#\n"
                "环球资讯广播,http://example.com/radio.m3u8\n",
                encoding="utf-8")
            custom = iptv.load_custom(path)
        self.assertEqual(custom, [
            ("我的频道", "散台", "http://example.com/san.m3u8"),
            ("央视卫视", "CCTV-1综合", "http://example.com/c1.m3u8"),
            ("央广广播", "环球资讯广播", "http://example.com/radio.m3u8"),
        ])
        collected = dict(iptv.collect_channels([], make_groups(), custom))
        # 与配置组重名 -> 加后缀；新组原名；无分组行 -> 我的频道
        self.assertEqual(
            dict(collected["央视卫视·自定义"])["CCTV1综合"],
            ["http://example.com/c1.m3u8"])
        self.assertEqual(
            dict(collected["央广广播"])["环球资讯广播"],
            ["http://example.com/radio.m3u8"])
        self.assertEqual(
            dict(collected["我的频道"])["散台"],
            ["http://example.com/san.m3u8"])

    def test_fetch_utf8_not_mojibake(self):
        resp = MagicMock()
        resp.content = "东南卫视,http://example.com/dn.m3u8\n".encode("utf-8")
        resp.raise_for_status = lambda: None
        with patch.object(iptv.requests, "get", return_value=resp):
            text = iptv.fetch_text("http://example.com/live.txt")
        self.assertIn("东南卫视", text)


if __name__ == "__main__":
    unittest.main()
