# aclaw-intel-overseas — 境外采集节点

aClaw 技术情报平台（服务器在国内）自己连不上的信源，由这个仓库在 GitHub Actions 上（境外）定时抓取，再整批推回服务器的情报库。

- **频率**：每 2 小时一次（UTC 整点偶数点），也可在 Actions 页面手动运行。
- **抓什么**：`sources.json` —— Reddit、YouTube、Hugging Face、Substack 专栏、Meta AI / Mistral / Cohere / xAI / Google Research、NIST、欧盟数字政策、Ars Technica，以及几个只能整页代取的模型文档页；每天一次 Bing（国际版）主动搜索。
- **怎么推**：`collect.py` 把条目打成一批，用 `INGEST_SECRET` 做 HMAC-SHA256 签名，POST 到服务器情报页面的投递口（`INGEST_URL`，形如 `http://<服务器>:8089/ui/ingest/overseas`）。服务器验签、防重放后落进收件箱，采集器每 30 分钟导入一次。
- **只用标准库**：工作流除了 Python 不需要装任何东西。
- **单个信源坏了不影响整批**：每个信源的状态写进批次的 `health`，服务器上会在"信源健康"页逐个显示（名称以 `ov_` 开头）；Actions 的运行摘要里也有一张表。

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
