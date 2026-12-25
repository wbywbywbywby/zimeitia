# 宠物自媒体运营系统 · 服务端

FastAPI + LangGraph 1.x + PostgreSQL 的四层架构服务端。FastAPI 负责接入层，独立 Worker 领取 PostgreSQL 中的后台任务，执行 LangGraph 工作流与平台发布。

## 本地模拟运行

双击 `server/start-mock.bat`，或在 `server/` 下运行 `uv run --locked python scripts\run_mock.py`。已有 .venv 时，批处理直接使用其中的 Python。首次安装依赖需要 uv。

双击启动后会自动打开网页操作台（`/ui`）：填品牌、栏目、物种、受众和题目，点「开始创作」后依次选选题、审稿、预览小红书与公众号成品，再手动导出 ZIP 或模拟自动发布，全程不用抄编号或改 JSON。也可以点「体验示例项目」直接走示例流程。审稿核查未通过时，操作台会列出被拦截的主张并提供「补充兽医依据」表单，填好资料并确认已核对原文后提交即可重新核查；也可以点「退回并删除诊疗表述」绕开补证。默认使用 8000，如果该端口已有旧版模拟服务或被占用，会依次尝试 8001 和 8002。以窗口显示的地址为准：操作台是同一端口的 `/ui`，接口调试页是 `/docs`，访问 `/demo` 可查看示例项目和待办的 JSON。按 Ctrl+C 停止本次启动的服务。可用 `--port` 指定端口。

此模式使用进程内模拟记录、可配置的文字模型、LangGraph 内存检查点和测试发布器。API 内置后台任务处理，无需配置 PostgreSQL、模型密钥或单独启动 Worker。重启会清空模拟记录和临时产物，请提前下载需要的导出包。模拟数据仅供演示。

## 接入 DeepSeek 文字模型

在 server/.env 中填写 LLM_API_KEY，保留 LLM_PROVIDER=auto。默认使用 deepseek-flash 和 https://api.deepseek.com，密钥为空时使用离线模板。正式模式和模拟模式均可使用。修改配置后需重新启动对应进程。启动脚本会复用已有模拟服务，若需要重新载入密钥，可以用 start-mock.bat --port 8003 启动新实例，保留旧实例的临时数据。

通过 /health 查看实际文字模型。模拟模式启动时的示例选题使用本地模板，新建项目、换一批选题、写稿和改稿会调用模型。启用后会向模型发送创作要求、参考资料、候选题或改稿内容。小红书卡片规划和图片渲染继续在本地执行。线上接口需要可用的密钥和余额。

## 环境要求

- Windows 10/11，PowerShell 5
- [uv](https://docs.astral.sh/uv/)（管理 Python 环境与依赖）
- PostgreSQL 16（本机未安装时可使用 `scripts\manage_db.ps1` 免安装方案）

## 一次装好

在 `server/` 目录执行：

```powershell
# 1. 安装锁定依赖（生成 .venv）
uv sync --locked

# 2. 本机 PostgreSQL：下载免安装包、初始化、启动并建库
powershell -File scripts\manage_db.ps1 -Action init
powershell -File scripts\manage_db.ps1 -Action start

# 3. 配置环境（开发环境可直接复制示例）
Copy-Item .env.example .env

# 4. 执行业务表迁移与 LangGraph 检查点初始化
uv run python -m app.migrate
```

## 启动

```powershell
# API（http://127.0.0.1:8000，OpenAPI 文档 /docs）
# 使用脚本入口：Windows 上强制 Selector 事件循环（psycopg 异步不支持 Proactor）
uv run python scripts\run_api.py

# Worker（另一个终端；--drain 处理完积压任务后退出）
uv run python -m app.worker
```

停止数据库：`powershell -File scripts\manage_db.ps1 -Action stop`

## 测试与验收

```powershell
# 不依赖数据库的结构与渲染测试
uv run pytest tests\test_structure_and_rendering.py -q

# 依赖真实 PostgreSQL 的 HTTP 集成测试（覆盖八个验收场景）
# 首次创建独立测试库，迁移后再运行。测试会清空这个库。
& "$env:USERPROFILE\.cache\zimeitiai\pgsql-16.10\pgsql\bin\createdb.exe" -h 127.0.0.1 -U postgres zimeitiai_test
$env:TEST_DATABASE_URL = "postgresql://postgres:postgres@127.0.0.1:5432/zimeitiai_test"
$previousDatabase = $env:DATABASE_URL
try {
    $env:DATABASE_URL = $env:TEST_DATABASE_URL
    uv run python -m app.migrate
    if ($LASTEXITCODE) { throw "测试库迁移失败" }
} finally { $env:DATABASE_URL = $previousDatabase }
uv run pytest -q

# 在线验收：真实 API 进程 + 真实 Worker 进程跑通完整流程并导出实际文件
# （先启动 API 与 Worker，再运行脚本）
uv run python scripts\live_acceptance.py
```

## 关键配置（.env）

| 变量 | 说明 |
| --- | --- |
| `DATABASE_URL` | PostgreSQL 连接串 |
| `STORAGE_PATH` | 图片、排版稿、导出文件目录（数据库存相对路径与校验值） |
| `LLM_PROVIDER` | `auto` 按密钥是否填写选择模型，local 强制离线，openai_compatible 要求提供 LLM_API_KEY |
| `PUBLISHER_PROVIDER` | `test` 为进程内测试平台（**绝不联网**，验收默认）；`official` 正式通道需要相应平台凭证及适配支持 |
| `API_KEY` | 兼容共享服务账号，审计统一记录 service-account。个人操作请用 OPERATOR_KEYS |

个人凭据通过环境变量 `OPERATOR_KEYS` 注入，例如 `{"editor":{"key":"替换为个人密钥","role":"operator","brand_ids":["已有品牌ID"]}}`。请求同时传 X-Operator-Id 和 X-API-Key，服务端决定角色。省略 brand_ids 表示可访问所有品牌。veterinary 和 admin 可核验资料。仅在本机回环地址和测试发布模式下允许无密钥开发身份。

## 接口与业务约定

- 创建任务返回任务、线程与后台任务标识；Worker 领取任务后启动工作流。
- 人工选择、审核、重试、发布决定写入待办后暂停；Worker 用原 `thread_id` 与 `Command(resume=...)` 恢复。
- 同一待办只接受一次有效决定，重复提交返回 `already_accepted`，旧页面审批新版返回 409 `stale_*`。
- 七栏目中涉及诊疗的主张必须关联已核验兽医资料；模型链接只能作为待核资料。
- 两份成品来自同一已审版本；单页失败重试只补失败页，保留成功页与另一渠道成品。
- 手动发布只导出，不调用平台接口；按渠道回填链接。自动发布须完整预览并明确确认，执行前再次核对版本、确认记录与账号授权。
- 内容或账号变化后旧计划失效，重新进入预览。平台结果未知时先核对回执，禁止直接重复发送。
- 本机验收使用测试发布适配器，**不会向真实账号发布任何内容**。

创建首个项目时会返回 brand_id。该品牌后续项目在创建请求传入此 ID，即可使用品牌已有的账号和历史选题。省略 ID 会创建新品牌。已有品牌不会按名称自动合并。

公众号通过 WECHAT_ACCOUNTS 按 channel_accounts.id 配置 access_token 和 thumb_media_id。使用微信草稿、提交发布及查询接口。缺少发布编号时由运营在公众号后台核实。小红书使用手动导出。
