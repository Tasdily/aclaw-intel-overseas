# aclaw-intel-overseas — 境外采集节点

aClaw 技术情报平台（服务器在国内）自己连不上的信源，由这个仓库在 GitHub Actions 上（境外）定时抓取，再整批推回服务器的情报库。

- **频率**：约每 2 小时真正采集一次，由节点自己把关。GitHub 的定时是尽力而为（12-25 到 12-27 实测：按 2 小时配的定时，一天 12 个时段只送达 1～4 次，延迟 5 分钟到 2 小时），所以时钟改成每 15 分钟响一次（UTC 的 :08 / :23 / :38 / :53，避开最拥挤的整点和半点），每次运行先看"上一次真实采集"距今多久——不满 100 分钟就结束，这种运行预计只占十来秒（免费）。时钟响不响仍由 GitHub 决定：12-27 晚改成这样之后，头一个小时里一个时段都没有派发；要保证节拍，需要服务器端持令牌按时触发（手动触发的运行一律采集）。上次采集的时间存在仓库的 Actions 缓存里；推送失败的运行 30 分钟后再试；在 Actions 页面手动运行则一律采集。服务器超过 12 小时没收到批次才记为故障，并在群里提醒（24 小时内最多一条）。本仓库是公开的（2026-12-27 起），公开仓库的 Actions 分钟数不计费；另外公开仓库连续 60 天没有提交会被 GitHub 停掉定时，所以每月 1 日、15 日的采集会顺手留一个小提交（`KEEPALIVE` 文件）。
- **抓什么**：`sources.json` —— Reddit、YouTube、Hugging Face、Mistral / Cohere / xAI / Google Research、欧盟数字政策、Ars Technica，以及几个只能整页代取的模型文档页；每天一次 Bing（国际版）主动搜索；以及 Agent Reach 读到的 B 站 AI 视频搜索、YouTube AI 视频搜索、V2EX 热议（只留 AI 相关的）。（Substack 自建站、NIST、ai.meta.com 在节点上同样取不到，已移出；Reddit 要等应用凭据。）
- **怎么推**：`collect.py` 把条目打成一批，用 `INGEST_SECRET` 做 HMAC-SHA256 签名，POST 到服务器情报页面的投递口（`INGEST_URL`，形如 `http://<服务器>:8089/ui/ingest/overseas`）。服务器验签、防重放后落进收件箱，采集器每 30 分钟导入一次。
- **只用标准库**：工作流本身只用 Python；另外装了一个固定的第三方只读工具 Agent Reach（官方 GitHub Release v1.6.3，不是 PyPI 上同名的那个包），用来搜 B 站 / YouTube 和读 V2EX 热议——这三类不需要登录；X / Reddit / 小红书要真人在浏览器里登录，节点上用不了。
- **单个信源坏了不影响整批**：每个信源的状态写进批次的 `health`，服务器上会在"信源健康"页逐个显示（名称以 `ov_` 开头）；Actions 的运行摘要里也有一张表。没到运行时间的信源（每天一次的 Bing 主动搜索）在其余批次里记为一行 `skipped`：服务器据此知道它还在，不会把它当成节点上已删掉而停用。

## 仓库设置（已配置好，换服务器或换口令时才需要动）

| 类型 | 名称 | 含义 |
|---|---|---|
| Secret | `INGEST_SECRET` | 投递口令，与服务器 `/data/aclaw-intel/compose/.env` 里的 `OVERSEAS_INGEST_SECRET` 相同 |
| Secret | `INGEST_URL` | 投递地址，服务器情报页面的 `/ui/ingest/overseas`（仓库公开后改为 Secret，不再用 Variable） |

## 本地试跑

```bash
python collect.py --dry-run      # 抓一遍，结果写到 batch.json，不推送
python -m unittest test_collect  # 解析与签名的单元测试
```
