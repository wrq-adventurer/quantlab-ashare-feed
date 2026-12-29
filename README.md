# Assayer 量化策略工作台

在项目根目录双击 `play.cmd` 打开终端工作台，双击 `web.cmd` 打开本地网页工作台（`127.0.0.1`），或用 `assistant.cmd` 直接进入策略搭建器。安装后亦可直接运行 `assayer` 统一命令行。

[工作台操作说明](docs/WORKBENCH.md) · [严格样本外评估与复现](docs/OOS.md)

## 环境部署

使用独立的 64 位 CPython 3.13 环境。已有 `.venv` 时可跳过创建和安装步骤。

```powershell
uv venv --python 3.13 .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

需要本地网页工作台时安装 `pip install -e ".[web]"`；需要可选 MCP 桥接时安装 `pip install -e ".[mcp]"`。云端轻量增量发布仅需 `.[feed]` 依赖集。

## 统一 CLI 入口

```powershell
.\.venv\Scripts\assayer.exe                  # 启动主终端工作台（等价于 assayer ui）
.\.venv\Scripts\assayer.exe web              # 启动本地网页工作台（127.0.0.1:8765，免 Node.js）
.\.venv\Scripts\assayer.exe assistant        # 直接打开 35 指标策略搭建器
.\.venv\Scripts\assayer.exe oos              # 直达严格 OOS 隔离研究界面
.\.venv\Scripts\assayer.exe client --help    # OOS 公共客户端 CLI
.\.venv\Scripts\assayer.exe admin --help     # OOS 管理员服务与维护 CLI
.\.venv\Scripts\assayer.exe reproduce --help # 离线结案复现包校验与复跑
.\.venv\Scripts\assayer.exe sync-global      # 港美股日线及盘中增量同步
.\.venv\Scripts\assayer.exe sync-references  # 生成并核验 A 股交易日历、基准指数、上市日与停牌表
.\.venv\Scripts\assayer.exe publish-ashare   # 开发者 A 股每日增量发布
```

## 目录架构

| 目录 / 入口 | 说明 |
| --- | --- |
| `pyproject.toml` | 标准 PEP 621 打包配置与 `assayer` CLI 入口定义 |
| `play.cmd` / `web.cmd` / `assistant.cmd` | Windows 一键启动终端工作台 / 本地网页工作台 / 35 指标策略搭建器 |
| `publish_ashare_daily.py` / `sync_global_daily.py` | A 股云端增量发布与港美股每日同步薄封装入口 |
| `assayer/core/` | 原子文件读写、快捷键配置与 Windows 同花顺凭据管理 |
| `assayer/market/` | A 股（同花顺/通达信/新浪）与港美股行情存储、复权因子、公司行动、交易日历与每日增量补丁 |
| `assayer/strategy/` | 35 类 TA-Lib 指标、声明式策略规则、NautilusTrader 撮合引擎、统一回放账本与参数敏感性诊断 |
| `assayer/oos/` | 严格样本外（OOS）隔离服务端/客户端/MCP、盲测与试错账本、前向影子账本及离线复现包 |
| `assayer/ui/` | Textual 终端工作台、双屏对比、回放界面及投研弹窗 |
| `assayer/web/` | Local-First FastAPI 本地网页工作台后端与预编译静态资源（仅绑定 `127.0.0.1`） |
| `web/` | React + TypeScript + TradingView Lightweight Charts 前端源码（开发构建用，运行期零 Node.js 依赖） |
| `docs/` | [工作台手册](docs/WORKBENCH.md)与[严格样本外评估手册](docs/OOS.md) |
| `workspace/` | 本机行情、配置、个人策略与回放记录，不纳入版本控制 |
