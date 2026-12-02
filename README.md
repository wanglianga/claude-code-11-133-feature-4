# 虚构时区多时区日历（React + TypeScript + FastAPI + PostgreSQL）

跨地区团队安排会议的多时区日历应用。所有时区**完全依据随项目提供的虚构偏移表**
[`tz/offset_table.json`](tz/offset_table.json)，不读取/猜测浏览器时区；事件以
**UTC 整数分钟**与创建时区落库，区间左闭右开、终点严格晚于起点；显示时区切换
只改变投影。支持建日历、创建/拖拽单次会议、日/周视图、冲突提示、区间分栏布局、
零解拒绝与两解显式选择、乐观修订与 operation_id 幂等查询。账号为本地虚构账号，
不接真实邮箱。

**本迭代新增：只读日历订阅 + 合作方源模拟端**——项目组可订阅合作方的日历源，
合作方删除的会议会随同步从镜像消失；事件键为「源身份 + 源事件号」；源给 UTC 起止、
标题、单调事件修订与删除标记，不支持周期、不依赖邀请扩展。镜像**只读**，但用户
可给源事件记**本地颜色与私密备注**（源删除后备注保为「失去来源」，不自动挂到后来
重用相同标题的事件）。支持两路同步协议（完整快照清单对账 / 连续变更游标增量），
开发者确定**快照对账为主协议**。详见 §8。

---

## 1. 一键启动（Docker Compose，推荐验收方式）

要求：Docker / Docker Compose v2。

```bash
cd /workspace/133          # 仓库根目录（含 docker-compose.yml）
docker compose up --build
```

启动后：

| 服务 | 地址 | 说明 |
| --- | --- | --- |
| 前端（nginx 静态站 + `/api` 反代） | http://localhost:8080 | 应用入口 |
| 后端 FastAPI | http://localhost:8000 | 健康检查 `/api/health` |
| 只读源模拟端（HTTP） | http://localhost:8000/source/health | 订阅源（固定快照号分页清单 + 连续变更日志） |
| OpenAPI / Swagger UI | http://localhost:8000/docs | 全栈项目亦自带可运行文档（含订阅/备注接口） |
| PostgreSQL 18 | 容器内网 `db:5432` | 数据卷 `ftc_pgdata`；默认**不发布**宿主 5432，避免与本机已有 PG 冲突 |

后端容器入口会等待数据库健康、自动执行**幂等种子**（演示账号 + 题目场景数据），
启动时为进程内源模拟端幂等准备 demo 源（`partner-acme` / `partner-orion`），
然后启动 uvicorn。compose 本地部署已设 `SOURCE_ADMIN_ENABLED=1`（仅本地演示，
用于验证脚本驱动源删改/保留位；生产应移除该 env，`/source` 本身严格只读）。
停止：`docker compose down`（加 `-v` 会清空数据卷）。

> 构建源已配置国内镜像：pip 走清华源、npm 走 npmmirror、Maven 不涉及。

---

## 2. 测试账号（本地虚构账号，密码均为 `fictional123`）

| 账号 | 显示名 | 内容 |
| --- | --- | --- |
| `ana` | Ana（跨区组织者） | 2 个日历、16 个种子事件，含全部题目场景（早晚密会组、贯穿长会、重复时刻双实例、跨午夜、跨区对照、今日会议） |
| `bo` | Bo（成员） | 1 个日历、2 个 FIC-GAMMA 事件 |
| `chen` | Chen（成员） | 1 个日历、1 个 FIC-DELTA 事件 |

也可以在登录页切换到「注册本地账号」创建新账号（用户名仅字母数字 `_.\-`，
密码 ≥6 位；注册即自动获得「我的日历」）。

**验收推荐路径**：用 `ana / fictional123` 登录 → 点右上角
「🎯 跳转 2026-01-01 锚点场景」（自动切到日视图 + `FIC-ALPHA` + 展开布局诊断）：

- 时间轴上可见红色斜纹 **不存在时段 03:00–04:00（本地 [180,240)）** 与橙色斜纹
  **重复时段 06:00–07:00（本地 [360,420)）**；
- 06:10–06:40 有两张同钟面的块：`A1 …选「早一次」`（UTC 250–280，偏移 +120）
  与 `A2 …选「晚一次」`（UTC 310–340，偏移 +60），它们在钟面投影上同格、
  被分栏算法分到不同列，互不遮挡；
- 贯穿长会「【贯穿长会】跨地区全天对齐会」UTC [0,1380) 桥接全天，
  当日布局为**单个冲突连通组、组宽 4 列**；早间 6 场、晚间 4 场密会按
  `(起点, 终点, 事件号)` 排序逐项取最小可用列；
- 跨午夜交接会 X1（23:30–次日 00:30）在 01-01 与 01-02 各有一个切片，
  两片指向同一 `uid`，UTC 在第 1380 分钟无缝拼接；
- 拖动任意会议块上下移动：开始时刻改变、**UTC 持续分钟数保持**，
  底部诊断面板记录重排片段与范围；拖动块底边可改结束时间（重新反解并核正时长）；
  若拖拽落点落在 06:00–07:00 重复窗口，同样会弹出「早一次/晚一次」选择框，
  明确选择后才提交（不会静默替你选解）；
- 空白网格按住拖出时间段 → 弹窗；把时间改成 `03:30` 会报「零解不存在」且禁止保存；
  改成 `06:30` 会出现「早一次 / 晚一次」两张候选卡，必须明确选择；
- 编辑弹窗左下角有「删除会议」（带确认与预期修订），删除后该事件所有日切片消失、
  详情接口 404，可对照 `scripts/verify_scenarios.py` 的删桥接长会一致性检查。

**只读订阅验收路径**（同样用 `ana / fictional123`）：

1. 点侧栏「📡 订阅管理」→ 选源 `partner-acme`（5 项，快照 #N）+ 协议
   「主协议 · 完整清单对账」→ 点「订阅」；应用里出现一条只读镜像日历
   「订阅：ACME 合作方共享日历」，其事件块带 🔒 标记、不可拖动。
2. 点任意镜像事件块 → `MirrorDrawer`：显示源身份/源事件号/源修订与 UTC 起止，
   可给它登记**本地颜色**与**私密备注**（仅自己可见）。保存后该镜像块按本地颜色
   上色、显示 🔖。
3. 在「订阅管理」里对 `partner-acme` 点「完整清单同步」/「增量拉取」观察结果；
   点「字节/访问指标」查看完整清单字节/请求 vs 增量字节/请求。
4. 要演示「合作方删除会议→镜像消失」，可在本地用
   `POST /source-admin/partner-acme/delete/102` 删源事件后再同步（需
   `SOURCE_ADMIN_ENABLED=1`）；被删事件的私密备注会转「失去来源」，仍在
   「失去来源的私密备注」区展示、可清除。
5. 「取消订阅」后镜像消失但私密备注保留；「重新订阅」会把存活的同源事件号备注挂回。
   `scripts/verify_scenarios.py` 已对以上全部路径做真实 HTTP 断言。

---

## 3. 本地开发启动（本工作区已实际执行的方式）

容器内预装运行时：Python 3.12.10（`/opt/python-3.12/bin/python3`）、
Node 22.14 / npm 10.9.2（`/opt/node-22/bin/node`、`/opt/node-22/bin/npm`）、
PostgreSQL 18（`127.0.0.1:5432`，库/用户/密码均为 `ccdev`，库 `ccdev` 已存在）。

### 3.1 后端（FastAPI + SQLAlchemy + PostgreSQL）

```bash
cd /workspace/133/backend

# 首次：创建项目专用 venv 并安装依赖（仓库内已建好 .venv 且依赖已装，可跳过）
/opt/python-3.12/bin/python3 -m venv ../.venv
../.venv/bin/pip install -r requirements.txt

# 初始化表结构并写入幂等种子（对 ccdev 库）
../.venv/bin/python -m app.seed
# 如需重建演示账号数据：../.venv/bin/python -m app.seed --reset

# 启动 API（http://127.0.0.1:8000，文档 /docs）
# 本地驱动源模拟端（删改源事件/推进保留位）需开 admin，验证脚本依赖它：
SOURCE_ADMIN_ENABLED=1 ../.venv/bin/uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

可用环境变量覆盖：`DATABASE_URL`（默认
`postgresql+psycopg://ccdev:ccdev@127.0.0.1:5432/ccdev`）、
`TZ_TABLE_PATH`（默认自动定位仓库根 `tz/offset_table.json`）、`CORS_ORIGINS`、
`SOURCE_ADMIN_ENABLED`（`1` 启用 `/source-admin` 本地写驱动，默认关闭）。
启动时后端会幂等准备只读源 demo 数据（`partner-acme` / `partner-orion`；
也可单独 `python -m app.source_seed --reset`）。源端只读 HTTP 在 `/source`，
Swagger 文档 `/docs` 覆盖订阅/备注接口。

### 3.2 前端（React 18 + TypeScript + Vite）

```bash
cd /workspace/133/frontend

# 安装依赖（node_modules 已安装；若 npm 缓存目录 /home/node/.npm 因属主问题报 EACCES，
# 改用可写缓存：npm_config_cache=/tmp/npm-cache npm install）
/opt/node-22/bin/npm install

# 开发服务器 http://127.0.0.1:5173 ，/api 自动代理到 127.0.0.1:8000
/opt/node-22/bin/npm run dev

# 类型检查 + 生产构建（产物 frontend/dist）
/opt/node-22/bin/npm run build
```

生产形态也可用任意静态服务器托管 `frontend/dist`，并把 `/api` 反代到后端
（容器镜像已内置 nginx 配置 `frontend/nginx.conf`）。

---

## 4. 验证方式与实际执行结论

> 以下命令均在本容器内**实际运行过**，结论为真实输出；完整逐项报告见
> [`VERIFICATION_REPORT.md`](VERIFICATION_REPORT.md)（由脚本生成）。

### 4.1 后端自动化测试（53 项全部通过）

```bash
cd /workspace/133/backend
DATABASE_URL=postgresql+psycopg://ccdev:ccdev@127.0.0.1:5432/ccdev_test \
  ../.venv/bin/python -m pytest tests/ -q
# 结果：53 passed（原多时区 29 项 + 订阅镜像 24 项）
```

`tests/` 覆盖：偏移表两个锚点的精确反解（`[180,240)` 零解、
`[360,420)` 两解 UTC 270/330）、覆盖范围外不回退、跨午夜切片 UTC↔本地一致性、
布局排序/最小可用列/半开边界/组宽/删桥拆组/拖动重排、API 全流程
（注册登录、零解 422、两解 409+候选、修订冲突 409 不覆盖、operation_id
幂等回放与按号查询、拖动保时长、跨午夜两片、切时区投影不变、冲突不拒绝、
跨账号隔离）、种子场景与删除桥接长会一致性。**新增订阅镜像 24 项**见 §8.6。
测试使用独立库 `ccdev_test`，每用例清表并重置进程内源模拟端。

### 4.2 前端核心逻辑测试与构建（16 项全部通过）

```bash
cd /workspace/133/frontend
./node_modules/.bin/vitest run      # 结果：Test Files 3 passed，Tests 16 passed
./node_modules/.bin/tsc --noEmit    # 结果：0 error
./node_modules/.bin/vite build      # 结果：built，dist 产出 index.html + assets
```

TS 引擎是 Python 引擎的同语义镜像，测试直接读取仓库根同一份
`tz/offset_table.json`，钉住锚点事实与布局拓扑；布局测试额外断言
「同一连通组内每条片段的渲染列分母 `cols` 必须等于组宽」并模拟渲染矩形
校验垂直交叠片段水平不重叠。**新增 `viewUtils.test.ts`（4 项）** 钉住镜像显示规则：
镜像本地颜色优先、UTC 分钟标签严格按 epoch 计算不读浏览器时区、颜色 alpha。

### 4.3 端到端场景脚本（对运行中的真实服务发 HTTP，66 项全部通过）

先按 3.1 启动后端并确保已 `python -m app.seed`，再以 `SOURCE_ADMIN_ENABLED=1`
启动（验证脚本要用 `/source-admin` 驱动源模拟端），然后：

```bash
cd /workspace/133
SOURCE_ADMIN_ENABLED=1 ../.venv/bin/python -m uvicorn app.main:app   # 见 3.1; 需开 admin
.venv/bin/python scripts/verify_scenarios.py
# 结果：SUMMARY: 66 passed, 0 failed；报告写入 VERIFICATION_REPORT.md
# 对 Docker/nginx 验收：BASE_URL=http://localhost:8080 .venv/bin/python scripts/verify_scenarios.py
```

脚本实测：原 37 项（锚点反解、种子场景切片/分组/列宽/零遮挡、拖动保时长与重排、
零解/两解、修订冲突、幂等回放、删桥拆组、跨午夜一致性等）**+ 新增 29 项订阅场景**
（源端分页结束标记/指纹、订阅只读镜像、源删除会议镜像消失、分页全齐不误删、
本地颜色/私密备注、源删除后备注失去来源且同名新事件不继承、源事件号复用协议冲突、
两命名空间同号不相干、千项只改两删一字节/访问比较、强制游标过期安全重建、
取消订阅保留备注、旧代数批次不挂回、重建中取消无残留）。详见 §8.6。

### 4.4 浏览器交互说明

本容器内没有可用的无头浏览器，因此**未执行真实鼠标点击的浏览器自动化**；
UI 的正确性由 `tsc` 严格类型检查、生产构建、Vite dev 服务与 `/api` 代理冒烟
（本次实测 `index:200`、`/api/health` 经 5199 端口代理 200）、
前后端同构的引擎/布局单测（12 项，含「组内 cols 必须统一为组宽、渲染矩形
两两不重叠」回归）、显示辅助纯函数单测（`viewUtils.test.ts` 4 项，钉住镜像本地
颜色优先级与 UTC 标签不读浏览器时区）、用真实服务网格数据驱动前端布局的探针、
以及 66 项 HTTP E2E 共同保证。订阅 UI（`SubscriptionsPanel` 订阅/同步/重建/取消/
指标、`MirrorDrawer` 只读详情与本地颜色/私密备注、`Sidebar` 订阅计数与失去来源
备注提示、`EventBlock` 镜像 🔒/🔖 只读标记）的每个状态都由后端真实接口驱动，
其数据契约（`is_mirror`/`local_color`/`private_note` 等）由 E2E 脚本逐项断言。
建议验收方按第 2 节路径在浏览器中手工确认（交互代码位于
`frontend/src/components/DayColumn.tsx`、`EventModal.tsx`、
`AmbiguousChoiceDialog.tsx`、`MirrorDrawer.tsx`、`SubscriptionsPanel.tsx`）。

---

## 5. 时区与布局模型（题目要点的实现位置）

- **唯一偏移表**：[`tz/offset_table.json`](tz/offset_table.json)。坐标为自
  `epoch_utc=2026-01-01T00:00Z` 起算的 UTC 整数分钟；段为左闭右开
  `[start_utc_min, end_utc_min)`，`offset_min` 为整数分钟偏移；
  本地墙钟坐标 `local = utc + offset`。
  - `FIC-ALPHA`：`[-720,120) +60`、`[120,300) +120`（UTC 120 跳变，
    本地 `[180,240)` 空缺）、`[300,1058400) +60`（UTC 300 回拨，
    本地 `[360,420)` 重复，390 → UTC 270/+120 与 330/+60）。
  - 另有 `FIC-BETA`（+420 恒定）、`FIC-GAMMA`（-300 恒定）、
    `FIC-DELTA`（600/1200 双跳变）。覆盖范围外抛 `OutOfCoverage`，
    前后端均不回退浏览器时区。
- **反解语义**（`backend/app/tzengine.py` 与 `frontend/src/core/tz.ts` 同构）：
  对每个偏移段求墙钟区间包含关系；0 解 → `422 LOCAL_TIME_NONEXISTENT`；
  2 解且未选择 → `409 LOCAL_TIME_AMBIGUOUS` 并返回候选；
  前端弹窗提供「早一次/晚一次」显式选择，保存所选实际 UTC。
- **存储**：`events` 表保存 `uid`（唯一身份）、数值 `id`（事件号）、
  `start_utc_min/end_utc_min/duration_min`（BigInteger 整数分钟，
  CHECK 由服务层保证 end>start）、`created_zone_id`、`revision`。
- **切片**：`slice_event_to_day` 按显示区本地日界把事件投影拆分；
  跨午夜产生多日切片、同一 `uid`；每个几何片段的 UTC 端点随墙钟裁剪严格反推，
  保证 `local - utc = offset` 一致；回拨导致同一日内两段投影保留在同一
  slice 的 `geometry` 中。`GET /api/calendar/grid?zone_id=&start_date=&days=`
  返回每日 `slices`、异常带 `anomalies`、服务端布局报告与 UTC 冲突对。
- **分栏布局**（`backend/app/layout.py` / `frontend/src/core/layout.ts`）：
  半开交叠 `a.start < b.end && b.start < a.end`（end==next.start 不交叠）；
  交叠图并查集得到冲突连通组；组内按 `(start, end, event_no, key)` 排序，
  逐项取最小可用列（某列末段终点 ≤ 当前起点即可复用）；组列宽 = 贪心列数
  = 最大同时占用；`validate_layout_no_occlusion` 校验同列不遮挡与列数一致；
  `relayout_diff` 记录拖动/删桥前后列、组与几何变化。前端采用
  「每日全算、拖动后整日重排」路线（题目允许），诊断面板展示分组与重排范围。
- **冲突提示**：创建/编辑/移动响应返回 `conflicts`，网格用 UTC 真实交叠对
  标记红色冲突块；冲突不拒绝保存。
- **并发与幂等**：写请求可带 `operation_id`（或 `X-Operation-Id` 头）；
  `operations` 表记录请求哈希与首次响应，同号同载荷回放、同号异载荷 409；
  响应未知时 `GET /api/operations/{operation_id}` 查询。编辑携带
  `expected_revision`，不匹配返回 `409 REVISION_CONFLICT` 与当前事件，
  不覆盖旧数据；前端弹窗据此提示并加载最新版本。

## 6. 主要 API（OpenAPI：http://localhost:8000/docs）

`POST /api/auth/register|login`、`GET /api/auth/me`、`POST /api/auth/logout`；
`GET/POST /api/calendars`、`PATCH/DELETE /api/calendars/{id}`；
`GET /api/tz/table`、`GET /api/tz/zones`、`POST /api/tz/resolve-local`、
`GET /api/tz/utc-to-local`；
`GET /api/events`、`GET/POST /api/events`、`PATCH /api/events/{uid}`、
`POST /api/events/{uid}/move`、`DELETE /api/events/{uid}`；
`GET /api/calendar/grid`、`GET /api/calendar/day-layout`；
`GET /api/operations/{operation_id}`；`GET /api/health`。
除注册/登录/健康检查外均需 `Authorization: Bearer <token>`。

**订阅镜像 API**（详见 §8）：`GET /api/sources`；`GET/POST /api/subscriptions`；
`POST /api/subscriptions/{id}/sync|rebuild|cancel|resubscribe`；
`GET /api/subscriptions/{id}/mirror|stats`；
`GET /api/annotations`、`PUT/DELETE /api/annotations/{source_id}/{source_event_no}`。
源端只读 HTTP：`GET /source/health|sources|{id}/snapshot|{id}/events|{id}/changes`；
本地开发/验证 admin：`POST /source-admin/reset|{id}/upsert|{id}/delete|{id}/trim|{id}/bulk`
（仅 `SOURCE_ADMIN_ENABLED=1` 时可用）。

## 7. 目录结构

```
133/
├── docker-compose.yml          # db + backend + frontend 一键编排
├── .dockerignore
├── tz/offset_table.json        # 唯一虚构偏移表（前后端共用的事实源）
├── scripts/verify_scenarios.py # 66 项端到端场景验证，产出 VERIFICATION_REPORT.md
├── VERIFICATION_REPORT.md      # 最近一次实际验证报告
├── backend/
│   ├── Dockerfile  entrypoint.sh  requirements.txt
│   ├── tests/                  # pytest 53 项（引擎/布局/API/种子/订阅镜像）
│   └── app/
│       ├── main.py config.py database.py models.py schemas.py
│       ├── security.py deps.py operations.py
│       ├── tzengine.py         # 时区引擎（权威）
│       ├── layout.py           # 分组分栏与重排差异
│       ├── calendar_service.py # 领域服务/切片/冲突
│       ├── seed.py             # 幂等种子（--reset 重建演示账号）
│       ├── source_sim.py       # 只读订阅源模拟端（快照/分页/连续日志/保留位/协议冲突）
│       ├── source_api.py       # 源只读 HTTP 子应用（挂 /source）
│       ├── source_admin.py     # 源 admin（仅 dev/verify，挂 /source-admin）
│       ├── source_seed.py      # 源 demo 数据（partner-acme / partner-orion）
│       ├── subscriptions.py    # 订阅镜像领域：两协议同步/墓碑/代数/备注
│       └── routers/            # auth/calendars/tz/events/calendar_view/operations/subscriptions
└── frontend/
    ├── Dockerfile nginx.conf .dockerignore package.json vite.config.ts vitest.config.ts
    └── src/
        ├── main.tsx App.tsx styles.css
        ├── api/client.ts
        ├── core/tz.ts layout.ts        # 与 Python 同构的引擎/布局
        ├── core/*.test.ts              # vitest 12 项
        ├── calendar/viewUtils.ts viewUtils.test.ts  # 显示辅助 + 4 项测试
        ├── utils/date.ts
        └── components/                  # Login/TopBar/Sidebar/CalendarGrid/DayColumn/
                                         # EventBlock/EventModal/Diagnostics/
                                         # MirrorDrawer/SubscriptionsPanel（订阅 UI）
```

## 8. 只读日历订阅 + 源模拟端（本迭代）

### 8.1 数据模型与键

- 镜像事件键 = **`(source_id, source_event_no)`**（`source_id`=源身份，
  `source_event_no`=源内单调、**永不复用**的事件号）。两个命名空间即便事件号
  相同也互不相干（`partner-acme` 的 101 与 `partner-orion` 的 101 是两条独立镜像）。
- 源事件内容：**UTC 起止整数分钟**、标题、**单调 `revision`**（只增不减）、
  **删除标记 `deleted`**。不提供本地时间、**不支持周期（RRULE）**、**不依赖邀请
  扩展（ATTENDEE 等）**。
- 镜像写入 `events` 表（`origin="mirror"`，`mirror_status`），本地事件为
  `origin="local"`；`Calendar.kind="mirror"` 标记订阅容器日历。唯一约束
  `(subscription_id, source_event_no)` 保证**断流重试不重复创建**。
- 私密备注 `mirror_annotations`：键 = `(owner_id, source_id, source_event_no)`，
  **不绑定镜像行是否存活**——源删除后镜像行移除但备注保留，`status` 转
  `orphaned` 并记删除时标题/UTC。

### 8.2 源模拟端（`source_sim.py` + `/source` 只读 HTTP）

- **固定快照号**：每次数据变化 `snapshot_id+1`；每个快照是**只读不可变视图**
  （存活事件的有序全量），构建后缓存为不可变副本，后续源变化或日志裁剪都不会改写它。
- **完整分页清单** `GET /source/{id}/events?snapshot_id=&page=&page_size=`：
  钉住 `snapshot_id` 分页，每页带 `next_page/has_more`，**末页带明确结束标记
  `end_of_list=true`** 与 `listing_hash`（全量内容指纹）。分页期间源再变化只进
  新快照，**绝不把前半页旧快照与后半页新快照混成一份清单**。
- **连续变更日志** `GET /source/{id}/changes?cursor=&limit=`：带**连续源序号
  `seq=1,2,3…`**、`upsert`/`delete`（删除以墓碑保留）、`snapshot_id`；
  有**最早保留位置 `retained_from`**。`cursor < retained_from-1` 返回
  **410 `CURSOR_EXPIRED`**（不允许客户端猜后续位置，必须完整重建）。
- **协议冲突**：`source_event_no` 不可复用——删除后重用同一事件号（或写入已存在
  且标题不同的事件号）→ 源端 **409 `PROTOCOL_CONFLICT`**。

### 8.3 两路同步协议（开发者确定**主协议 = 快照对账 `snapshot`**）

| | 快照对账（主）`snapshot` | 连续游标增量 `incremental` |
| --- | --- | --- |
| 传输 | 每次传全量清单 | 只传自游标的连续变更 |
| 优点 | 独立核总清单（`listing_hash`），不依赖日志连续性/保留位 | 少量变更时极省传输 |
| 代价 | 未变事件重复传、字节大 | 须维护连续进度、删除墓碑、游标过期后完整重建 |
| 删除确认 | **全部页拉齐**后才确认缺失项删除 | 删除随墓碑到达即移除可见镜像 |
| 游标推进 | n/a（每次以钉住快照 `listing_hash` 对账） | **连续批全部提交后才推进** |

两协议共同不变量（`backend/app/subscriptions.py`）：

1. **先暂存后确认**：完整清单全部页齐才确认删除；增量只有连续批全部提交才推进
   游标；所有写入单一事务提交——中断/取消不留半套镜像。
2. **断流重试不重复创建**：镜像唯一键 `(subscription_id, source_event_no)`，
   同键再同步走更新。
3. **旧修订不覆盖新修订**：镜像 `source_revision` 单调，到达更旧修订的变更被忽略
   （`stats.stale_skipped`）。完整清单修订号天然更高时正常更新。
4. **代数守卫（generation）**：订阅/重建 `generation+1`；旧代次批次写入被拒
   （409 `SUBSCRIPTION_CANCELLED_OR_STALE`）——**取消订阅后后台旧批次不得重新挂回**，
   重建中取消不残留。
5. **游标过期安全重建**：增量遇 `CURSOR_EXPIRED` 时按策略自动回落完整清单重建
   （`rebuilt_after_expiry=true`），或（`rebuild_if_expired=false`）显式 410 要求重建。

### 8.4 只读、本地颜色/私密备注、取消订阅

- **用户不能直接编辑镜像**：`PATCH/POST move/DELETE /api/events/{uid}` 对镜像事件
  返回 **403 `MIRROR_READONLY`**；也不能把本地事件建进 `kind="mirror"` 日历（403）。
- **可登记本地颜色与私密备注**：`PUT /api/annotations/{source_id}/{source_event_no}`。
  网格切片带出 `local_color / private_note / has_private_note / is_mirror`，镜像块
  用本地颜色上色并显示 🔖 标记；`MirrorDrawer` 提供编辑入口。
- **源删除后备注失去来源**：镜像行移除、备注 `orphaned`、内容保留；源事件号
  **不复用**，故后来重用相同标题的事件**不会**自动挂回旧备注（`upsert_annotation`
  仅按 `(source_id, source_event_no)` 归属）。
- **取消订阅**：移除可见镜像（删除镜像日历→级联删镜像事件），**保留**私密备注并转
  `orphaned`；`generation+1` 作废在途旧批次；重新订阅时存活同号事件把旧备注挂回。
- **UI**：侧栏「📡 订阅管理」打开 `SubscriptionsPanel`（订阅、快照/增量同步、强制重建、
  取消、字节/访问指标、处理失去来源备注）；点击网格中镜像块打开只读 `MirrorDrawer`。

### 8.5 千项日历字节/访问比较（实测）

`GET /api/subscriptions/{id}/stats` 实测（1000 项源，`page_size=50`）：完整清单约
**121,365 字节 / 20 次请求**；只改 2 项删 1 项后增量约 **615 字节 / 1 次请求**
（`pending_changes=3`）——增量远省于全量（§4.3 脚本实测）。

### 8.6 订阅镜像测试与验证落点

- 后端 `tests/test_subscriptions.py`（24 项）：源分页结束标记/指纹、连续日志连续性与
  过期、协议冲突、修订单调；快照对账删除、分页全齐不误删、分页期间源变化不混快照；
  增量连续推进、游标过期安全重建、过期拒绝猜位置、旧修订不覆盖；千项只改两删一
  字节/访问比较 + 强制过期重建；两命名空间同号不相干；镜像只读 + 本地备注；
  源删除后备注 orphaned 且同名新事件不继承；取消保留备注、旧代数批次丢弃、重建中
  取消无残留、重新订阅按源号挂回、镜像 UTC 原样与投影正确。
- E2E `scripts/verify_scenarios.py` 新增 29 项（§4.3），对真实 HTTP 服务与
  `/source`、`/source-admin` 端点实测。运行注意：需 `SOURCE_ADMIN_ENABLED=1`（compose
  已为本地演示开启；生产应移除该 env）。
