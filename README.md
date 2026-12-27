# aclaw-intel-overseas — 境外采集节点

aClaw 技术情报平台（服务器在国内）自己连不上的信源，由这个仓库在 GitHub Actions 上（境外）定时抓取，再整批推回服务器的情报库。

- **频率**：配置是每 2 小时一次（UTC 偶数点的第 37 分，避开 Actions 定时任务最拥挤的整点），也可在 Actions 页面手动运行。GitHub 的定时是尽力而为——12-25 到 12-27 实测，一天 12 个时段里只送达 1～4 次，延迟 5 分钟到 2 小时不等。服务器超过 12 小时没收到批次才记为故障，并在群里提醒（24 小时内最多一条）。想让它准时，需要一个只对本仓库有 Actions 读写权限的细粒度令牌来按点触发（放在服务器上或本仓库的 Secret 里）；另外这个账号是免费套餐，每月 2000 分钟 Actions 额度，节点每运行一次约 2 分钟。
- **抓什么**：`sources.json` —— Reddit、YouTube、Hugging Face、Mistral / Cohere / xAI / Google Research、欧盟数字政策、Ars Technica，以及几个只能整页代取的模型文档页；每天一次 Bing（国际版）主动搜索；以及 Agent Reach 读到的 B 站 AI 视频搜索、YouTube AI 视频搜索、V2EX 热议（只留 AI 相关的）。（Substack 自建站、NIST、ai.meta.com 在节点上同样取不到，已移出；Reddit 要等应用凭据。）
- **怎么推**：`collect.py` 把条目打成一批，用 `INGEST_SECRET` 做 HMAC-SHA256 签名，POST 到服务器情报页面的投递口（`INGEST_URL`，形如 `http://<服务器>:8089/ui/ingest/overseas`）。服务器验签、防重放后落进收件箱，采集器每 30 分钟导入一次。
- **只用标准库**：工作流本身只用 Python；另外装了一个固定的第三方只读工具 Agent Reach（官方 GitHub Release v1.6.3，不是 PyPI 上同名的那个包），用来搜 B 站 / YouTube 和读 V2EX 热议——这三类不需要登录；X / Reddit / 小红书要真人在浏览器里登录，节点上用不了。
- **单个信源坏了不影响整批**：每个信源的状态写进批次的 `health`，服务器上会在"信源健康"页逐个显示（名称以 `ov_` 开头）；Actions 的运行摘要里也有一张表。没到运行时间的信源（每天一次的 Bing 主动搜索）在其余批次里记为一行 `skipped`：服务器据此知道它还在，不会把它当成节点上已删掉而停用。

## 仓库设置（已配置好，换服务器或换口令时才需要动）

| 类型 | 名称 | 含义 |
|---|---|---|
| Secret | `INGEST_SECRET` | 投递口令，与服务器 `/data/aclaw-intel/compose/.env` 里的 `OVERSEAS_INGEST_SECRET` 相同 |
| Variable | `INGEST_URL` | 投递地址，服务器情报页面的 `/ui/ingest/overseas` |

## 本地试跑

```bash
python collect.py --dry-run      # 抓一遍，结果写到 batch.json，不推送
python -m unittest test_collect  # 解析与签名的单元测试
```
