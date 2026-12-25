# May直播源

央视 / 卫视 / 香港 / 少儿直播源自动采集：每 6 小时从上游播放列表抓取，按频道名单分组、去重、测活后生成订阅文件。GitHub Actions 全自动运行，不需要服务器。

基于 [yanghanhanyingshi/iptv](https://github.com/yanghanhanyingshi/iptv)（MIT 许可证）修改，改为可配置版本。本项目只整理公开播放列表的链接，不保存、不转发视频流；频道版权归各权利方所有，请仅供个人学习使用。

## 订阅地址

把下面地址填到电视盒子 / 播放器的直播源设置里：

- TXT 版（测活通过的线路，推荐）：`https://raw.githubusercontent.com/cyma102/may-iptv/main/live.txt`
- M3U 版（内容同上，M3U 格式）：`https://raw.githubusercontent.com/cyma102/may-iptv/main/live.m3u`
- 原始版（未测活、线路更多但死链也多）：`https://raw.githubusercontent.com/cyma102/may-iptv/main/result.txt`

## 三个配置文件（在 GitHub 网页上点开就能改，改完提交即可）

### 1. `channels.json` —— 加频道（上游源里有的频道）

分组和频道名单。频道可以是纯字符串，也可以带别名：

```json
{"name": "广东珠江", "aliases": ["珠江台"]}
```

原始频道名包含频道名或任一别名，就归入该频道。想加的频道直接加进「我的频道」组的 `channels` 数组里（注意 JSON 逗号和引号别写错），下一次自动更新就会放行上游源里的这个频道。频道在文件里的先后顺序就是播放列表里的顺序。

### 2. `custom.txt` —— 加自己固定的频道

一行一个，格式「频道名,播放地址」，支持分组行「组名,#genre#」：

```
广东珠江,https://example.com/zhujiang.m3u8
央广广播,#genre#
环球资讯广播,http://example.com/radio.m3u8
```

分组行之前的频道进「我的频道」组，分组行之后的进该组；自定义组名与已有分组重名时自动加「·自定义」后缀。同样测活，同一频道写多行就是多条备用线路。`#` 开头为注释。

### 3. `sources.txt` —— 加上游源

一行一个上游播放列表地址（m3u / txt 都行），`#` 开头为注释。不想用某个源，在它前面加 `#`。

## 自动更新与手动运行

- 自动：每 6 小时运行一次（北京时间约 02:00 / 08:00 / 14:00 / 20:00），生成文件有变化才提交回仓库。
- 手动：打开仓库的 **Actions** 页 → 左侧选「May直播源自动更新」→ 右侧 **Run workflow** → 点绿色按钮。第一次推送后建议手动跑一次，确认 `live.txt` 生成正常再填订阅地址。
- 如果 Actions 页提示需要启用，点「I understand my workflows, go ahead and enable them」启用即可。

## 本地运行（可选）

```bash
pip install -r requirements.txt
python main.py
```

## 文件说明

- `main.py` 采集整理脚本
- `sources.txt` / `channels.json` / `custom.txt` 三个配置文件
- `live.txt` / `live.m3u` 测活版订阅文件（自动生成）
- `result.txt` 原始版订阅文件（自动生成，已去重）
- `tests/` 单元测试：`python -m unittest discover -s tests -v`
