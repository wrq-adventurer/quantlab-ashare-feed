# Assayer 量化策略工作台

在项目根目录双击 `play.cmd` 打开工作台，或用 `assistant.cmd` 直接进入策略搭建器。

[工作台操作说明](replay/README.md) · [严格样本外评估与复现](replay/OOS.md)

## 环境部署

使用独立的 64 位 CPython 3.13 环境。已有 `.venv` 时可跳过创建和安装步骤。

```powershell
uv venv --python 3.13 .venv
.\.venv\Scripts\python.exe -m pip install -r .\replay\requirements.txt
```

| 目录 / 入口 | 说明 |
| --- | --- |
| `play.cmd` / `assistant.cmd` | 启动 Assayer 主工作台 / 直接打开 35 指标策略搭建器 |
| `publish_ashare_daily.py` | 开发者 A 股收盘增量行情与复权因子发布入口 |
| `sync_global_daily.py` | 港美股日线及盘中周期增量同步入口 |
| `replay/` | 工作台、行情存储、NautilusTrader 回测、严格样本外（OOS）评估及前向影子账本核心包 |
| `workspace/` | 本机行情、配置、个人策略与回放记录，不纳入版本控制 |
