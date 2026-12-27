# 宠物自媒体运营系统 · 服务端

FastAPI + LangGraph 1.x + PostgreSQL 的四层架构服务端。FastAPI 负责接入层，独立 Worker 领取 PostgreSQL 中的后台任务，执行 LangGraph 工作流与平台发布。

## 本地启动

首次使用请按下方「一次装好」配置 PostgreSQL 和 `server/.env`，并安装 Node.js 和 npm。确认数据库正在运行后，双击根目录的 `start.bat`。脚本转调 `start-postgres.bat`，执行迁移，启动 API、独立 Worker 和 Vue 工作台。

打开 [工作台](http://127.0.0.1:5174/) 填写创作要求，或访问 [API 文档](http://127.0.0.1:8010/docs)。保留启动窗口，按 Ctrl+C 停止本次启动的服务。数据库单独管理。

## 接入 DeepSeek 文字模型

在 server/.env 中填写 LLM_API_KEY，保留 LLM_PROVIDER=auto。默认使用 deepseek-flash 和 https://api.deepseek.com，密钥为空时使用离线模板。修改配置后重启 API 与 Worker。

通过 /health 查看实际文字模型。启用后会向模型发送创作要求、参考资料、候选题或改稿内容。线上接口需要可用的密钥和余额。

## 小红书插画与模板排版

批准稿件后，系统生成 5～6 张卡片，依次为 1 张封面、3～4 张内容页和 1 张总结页。每页保留已审原文摘录和画面描述 `visual_brief`。配套短文扩写清单，附互动问题和 6～8 个标签。涉及诊疗时，卡片保留适用条件、就医提示和兽医诊疗边界。

文字模型和图片模型各自选择是否联网。图片服务只收到插画提示词。Pillow 在本地排版品牌、标题、正文、页码与证据提示。封面用下半部的大幅插画，内页用右侧或右下角的小幅插画。无生图密钥时直接用纯模板，仍可预览、导出和发布。

在 `server/.env` 中设置以下变量。重启 API 与 Worker 后，访问 `/health` 查看 `image_model`，显示 `local` 表示纯模板。

| 变量 | 说明 |
| --- | --- |
| `IMAGE_PROVIDER` | 默认 `auto`。设为 `auto` 或 `dashscope` 时，有密钥才调用百炼。设为 `local` 强制纯模板。 |
| `DASHSCOPE_API_KEY` | 百炼生图密钥，仅填在本地环境。留空使用纯模板。 |
| `IMAGE_BASE_URL` | 百炼工作空间的接口根地址，沿用 `.env.example` 的兼容地址即可。 |
| `IMAGE_API_STYLE` | 默认 `auto`，按模型系列选择接口。可指定 `openai` 使用兼容接口，或 `dashscope` 使用原生接口。Wan 系列默认使用同一域名下的原生接口。 |
| `IMAGE_MODEL` | 默认 `qwen-image-3.0`，可改为工作空间已开通的 `wan2.7-image`。 |
| `IMAGE_TIMEOUT_SECONDS` | 生图请求超时秒数，默认 600。 |
| `PET_APPEARANCES` | 可选的物种形象映射，例如 `{"猫":"奶油色虎斑猫，戴浅绿色项圈","狗":"浅棕色垂耳犬，戴杏色项圈"}`。 |

创建项目时可在 `brief.pet_appearance` 填入形象描述。首次创建品牌时，系统按物种保存这项设定。品牌快照支持单个形象 `pet_appearance` 或按物种配置的 `pet_appearances`，优先于本次创作要求、环境变量和默认形象。整组图沿用同一设定。预览时请检查每页有无误生成的字符、宠物形象是否一致、文字是否清晰。

启用生图后，每页单独请求一张 1152 × 1536 像素的插画，可能产生费用。某一页请求失败、超时或渲染出错时，系统保留成功页和公众号成品。确认「重试」后仅补做失败页，成功页复用已有图片。素材元数据记录画面描述、最终提示词、模型、生成参数及是否由 AI 生成，密钥只用于请求鉴权。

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

升级旧库前先停止旧版 API 和 Worker。迁移 `004` 会删除 `workflow_runs.current_node`，项目进度仍由 `projects.current_stage` 提供。启动脚本会自动迁移，手动启动前请运行 `uv run python -m app.migrate`。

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
# 先启动 API 与 Worker。启用鉴权时在当前终端设置与服务端一致的 API_KEY。
uv run python scripts\live_acceptance.py
```

## 关键配置（.env）

| 变量 | 说明 |
| --- | --- |
| `DATABASE_URL` | PostgreSQL 连接串 |
| `STORAGE_PATH` | 图片、排版稿、导出文件目录（数据库存相对路径与校验值） |
| `LLM_PROVIDER` | `auto` 按密钥是否填写选择模型，local 强制离线，openai_compatible 要求提供 LLM_API_KEY |
| `PUBLISHER_PROVIDER` | `test` 为进程内测试平台，验收默认，不调用发布接口。文字和生图服务独立配置。`official` 正式通道需要相应平台凭证及适配支持。 |
| `API_KEY` | 业务接口使用单一密钥，通过 `X-API-Key` 请求头传入，审计统一记录 `local-operator`。 |

配置 `API_KEY` 后，每个业务请求都必须携带匹配的密钥。仅当密钥为空、`PUBLISHER_PROVIDER=test` 且请求来自本机回环地址（`127.0.0.1` 或 `::1`）时允许免密。其他未通过鉴权的请求返回 HTTP 401。健康检查 `/health` 可直接访问。

品牌列表返回全部品牌，项目列表可按 `brand_id`、`status` 和 `limit` 查询。创建项目和补证时，核对原文后可勾选已核验。系统保留 `verified` 标记并按原有证据规则核查。

## 接口与业务约定

- 创建任务返回任务、线程与后台任务标识；Worker 领取任务后启动工作流。
- 人工选择、审核、重试、发布决定写入待办后暂停；Worker 用原 `thread_id` 与 `Command(resume=...)` 恢复。
- 同一待办只接受一次有效决定。原样重试返回 `already_accepted` 和原决定、任务编号，保留首次提交的审计标识。已处理的待办收到不同动作或内容时返回 409 `stale_review_task`。
- 所有涉及诊疗的主张必须关联已核验兽医资料；模型链接只能作为待核资料。
- 两份成品来自同一已审版本；单页失败重试只补失败页，保留成功页与另一渠道成品。
- 手动发布只导出，不调用平台接口；按渠道回填链接。自动发布须完整预览并明确确认，执行前再次核对版本、确认记录与账号授权。
- 内容或账号变化后旧计划失效，重新进入预览。平台结果未知时先核对回执，禁止直接重复发送。
- 本机验收使用测试发布适配器，**不会向真实账号发布任何内容**。

创建首个项目时会返回 brand_id。该品牌后续项目在创建请求传入此 ID，即可使用品牌已有的账号和历史选题。省略 ID 会创建新品牌。已有品牌不会按名称自动合并。

公众号通过 WECHAT_ACCOUNTS 按 channel_accounts.id 配置 access_token 和 thumb_media_id。使用微信草稿、提交发布及查询接口。缺少发布编号时由运营在公众号后台核实。小红书使用手动导出。
