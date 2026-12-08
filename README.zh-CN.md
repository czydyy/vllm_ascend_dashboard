# vLLM Ascend Dashboard

[English](./README.md) | **简体中文**

> **vLLM Ascend** 工程看板的 0-to-1 重构版本。后端采用 **FastAPI + SQLAlchemy 2.0 + PostgreSQL**，前端采用 **Ant Design Pro 6（Umi Max 4 / React 19 / Ant Design 6）**。

相关文档：
- [English Documentation](./README.md)
- [Agent 修改约束与工程规范（AGENTS.md）](./AGENTS.md)
- [角色与权限矩阵说明](./docs/permissions.md)

---

## 1. 当前建设进度与基础能力

当前项目的基础底座已搭建完成，后续业务看板模块可直接在此之上迭代开发：

- **后端严格分层架构**：明确的有向无环依赖关系（`controller -> service -> dao -> db / models`，配合共享 `core`、`schemas`、`i18n`），并通过工作单元 `UnitOfWork` 将慢 I/O 与重计算隔离在数据库事务之外。
- **身份认证与会话安全**：
  - 本地用户名/邮箱 + 密码登录（`scrypt` 密码哈希）。
  - 基于数据库的 `HttpOnly` Session Cookie；所有写接口强制校验 CSRF 请求头（`X-Dashboard-Request: 1`），`/api/v1/auth/*` 自动下发 `Cache-Control: no-store`。
  - 支持可选的 **GitHub OAuth 登录** 与 **邮箱验证码注册**——配置持久化在 PostgreSQL `system_settings` 表中，**默认关闭**，由管理员在后台 UI 动态配置并开启（配置 `DASHBOARD_SECRET_KEY` 后敏感密钥自动加密落库）。
- **角色与权限体系（RBAC）**：
  - `backend/permissions.json` 是角色（`admin`、`maintainer`、`user`）与权限表达式（`*`、`|`、`!`）的唯一事实来源。
  - 后端使用 `Depends(require_permissions(...))` 拦截；前端 `src/access.ts` 动态展开权限点，页面元素使用 `<Permission />` 组件统一控制。
- **系统管理界面**：
  - **用户管理（`/system/users`）**：检索筛选、新建用户、行内切换角色、启用/禁用（禁用立即强制下线）、重置密码。
  - **认证设置（`/system/auth`）**：邮箱注册（SMTP / 控制台调试模式 + 发送测试邮件）与 GitHub OAuth 的可视化配置。
  - **个人能力**：修改密码、中英文实时切换（`zh-CN` / `en-US`）、主题布局抽屉。
- **可观测性、异常处理与国际化**：
  - 统一响应结构 `{ code, message, data, request_id }` 与 `X-Request-ID` 全链路透传。
  - 前后端完整支持中英文双语（`zh-CN` / `en-US`）。
  - 基于 `structlog` 的结构化日志，支持按模块前缀过滤与 JSONL 按大小轮转落盘。
  - PostgreSQL 连接池与超时保护（`lock_timeout`、`statement_timeout`）以及友好 SQLSTATE 错误映射。

---

## 2. 技术栈

| 层级 | 技术选型 |
| :--- | :--- |
| **后端** | Python 3.12+、FastAPI 0.162、SQLAlchemy 2.0、Psycopg 3、Pydantic 2、Structlog、Uvicorn |
| **数据库** | PostgreSQL 18（本地原生安装或独立实例） |
| **前端** | Node.js 22+、Ant Design Pro 6（`@umijs/max` 4.7）、React 19、Ant Design 6、ProComponents 3、TypeScript |
| **命令行工具** | `vllm-dashboard`（`backend/dashboard_cli/main.py`） |

---

## 3. 目录结构

```text
vllm_ascend_dashboard_refactor/
├── AGENTS.md                        # Agent 修改约束与工程开发红线
├── README.md                        # 英文说明文档
├── README.zh-CN.md                  # 中文说明文档（本文件）
├── docs/
│   └── permissions.md               # 角色与权限表达式详细说明
├── backend/
│   ├── main.py                      # FastAPI 应用入口、lifespan、中间件与路由装配
│   ├── routes.json                  # 路由前缀与 OpenAPI 分组统一配置
│   ├── permissions.json             # 全站角色与权限点唯一事实来源
│   ├── pyproject.toml               # 包配置与 `vllm-dashboard` CLI 入口
│   ├── requirements.txt             # Python 依赖清单
│   ├── .env.example                 # 环境变量模板
│   ├── controller/                  # HTTP 接口层（认证、用户、系统设置）
│   ├── service/                     # 业务逻辑与跨步流程编排层
│   ├── dao/                         # 数据访问层与工作单元（`uow.py`）
│   ├── db/                          # 引擎、连接池、会话上下文与咨询锁
│   ├── models/                      # 纯 SQLAlchemy ORM 模型定义
│   ├── schemas/                     # 纯 Pydantic 请求/响应模型定义
│   ├── core/                        # 配置、上下文、日志、加解密、异常、中间件、依赖注入、权限解析
│   ├── i18n/                        # 后端双语提示文案（`zh-CN` / `en-US`）
│   ├── dashboard_cli/               # 运维 CLI（`init-db`、`create-admin`、`cleanup-auth`）
│   └── tests/                       # 后端测试套件
└── frontend/
    ├── config/
    │   ├── config.ts                # Umi Max 配置（关闭 Mock、Ant Design 主题与字体）
    │   ├── defaultSettings.ts       # 默认导航布局与主题配置
    │   ├── proxy.ts                 # 本地开发代理（`/api` -> `http://127.0.0.1:8009`）
    │   └── routes.ts                # 路由与菜单定义
    └── src/
        ├── app.tsx                  # 运行时布局、初始化状态、403 提示页
        ├── access.ts                # 基于 `/api/v1/auth/me` 动态展开的权限表
        ├── requestErrorConfig.ts    # 请求拦截（`X-Dashboard-Request`、`Accept-Language`）与统一错误处理
        ├── global.less              # 系统级中英文字体栈与全局样式
        ├── components/              # 通用组件（`Permission`、`Footer`、`AvatarDropdown` 等）
        ├── locales/                 # 双语词条（`zh-CN/dashboard.ts`、`en-US/dashboard.ts`）
        ├── services/                # 类型安全的 API 封装（`auth.ts`、`users.ts`、`systemSettings.ts`）
        └── pages/
            ├── home/                # 首页容器（待接入业务模块）
            ├── user/                # 登录与注册页
            └── system/              # 系统管理页（`users/`、`auth/`）
```

---

## 4. 后端分层与事务设计

后端严格遵循有向无环依赖规则：

```text
controller  ──▶  core, fastapi, models, schemas, service
service     ──▶  core, dao, models
dao         ──▶  db, models, sqlalchemy
db          ──▶  core, i18n, sqlalchemy
models      ──▶  sqlalchemy
schemas     ──▶  core, i18n, pydantic
```

核心设计要点：
- **短事务边界**：常规 CRUD 直接注入 `DbSession`（`get_database_session`）；涉及慢操作（密码 `scrypt` 计算、SMTP 发信、GitHub OAuth 网络请求）或多阶段提交的流程使用 `UnitOfWork`（`dao/uow.py`），确保数据库事务中不夹杂慢 I/O 或重 CPU 计算。
- **只读鉴权隔离**：`GET /api/v1/auth/me` 与鉴权依赖通过 `uow.readonly()` 读取并通过 `detach()` 脱离会话，避免只读路径产生隐式写入。
- **0-to-1 阶段数据库演进**：当前阶段刻意不引入 Alembic 迁移脚本，直接修改 `backend/models/*.py`，本地通过 `vllm-dashboard init-db --reset` + `vllm-dashboard create-admin` 重建开发库。
- **PostgreSQL 保护机制**：默认开启 `pool_pre_ping=True`、`pool_size=10`、`max_overflow=20`、`pool_timeout=10`、`pool_recycle=1800`，并为每次连接设置 `lock_timeout=5000ms` 与 `statement_timeout=30000ms`；关键 SQLSTATE（`42P01`、`42703`、`23505`、`55P03`、`57014`）统一翻译为可读的双语 HTTP 错误。

---

## 5. 快速开始（本地开发）

### 环境准备

- **PostgreSQL 18**（本地已启动并创建开发数据库，如 `vllm_dashboard_dev`）
- **Python 3.12+**
- **Node.js 22+** 与 `npm`

### 第一步：配置并初始化后端

将 `backend/.env.example` 复制为 `backend/.env`，至少填写 `DATABASE_URL`，本地 HTTP 调试需将 `DASHBOARD_COOKIE_SECURE` 设为 `false`：

```env
DATABASE_URL=postgresql+psycopg://dashboard:your-password@127.0.0.1:5432/vllm_dashboard_dev
DASHBOARD_COOKIE_SECURE=false
```

创建虚拟环境、安装依赖、初始化数据表并创建初始管理员：

**Windows（PowerShell）：**
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\vllm-dashboard.exe init-db
.\.venv\Scripts\vllm-dashboard.exe create-admin
```

**Linux / macOS：**
```bash
cd backend
python3.12 -m venv .venv
./.venv/bin/python -m pip install -e .
./.venv/bin/vllm-dashboard init-db
./.venv/bin/vllm-dashboard create-admin
```

### 第二步：启动后端 API 服务

**Windows（PowerShell）：**
```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8009
```

**Linux / macOS：**
```bash
cd backend
./.venv/bin/python -m uvicorn main:app --reload --port 8009
```

启动后可访问 `http://127.0.0.1:8009/docs` 查看交互式 OpenAPI 文档。

### 第三步：启动前端开发服务

```bash
cd frontend
npm install
npm run dev
```

浏览器打开 `http://localhost:8000`，使用第一步创建的管理员账号登录。
所有 `/api/*` 请求均由 `frontend/config/proxy.ts` 代理到 `http://127.0.0.1:8009`。

> **本地调试 GitHub OAuth 提示**：由于 Umi 开发代理会把 `Host` 改为 `127.0.0.1:8009`，在「系统管理 → 认证设置 → GitHub」中将**自定义回调地址**填为 `http://localhost:8000/api/v1/auth/github/callback`（与 GitHub OAuth App 配置保持一致）即可完成本地联调。

---

## 6. 配置与环境变量说明

`backend/.env` 仅承载启动期基础设施配置（严禁将 `.env` 提交到代码仓）：

| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `DATABASE_URL` | *(必填)* | SQLAlchemy PostgreSQL 连接串（`postgresql+psycopg://...`） |
| `DASHBOARD_SECRET_KEY` | *(空)* | 可选主密钥，用于加密 `system_settings` 中的敏感字段（`enc:v1:...`），生产环境强烈建议配置 |
| `DASHBOARD_ENV` | `development` | 运行环境标识（`development` / `staging` / `production`） |
| `DASHBOARD_COOKIE_SECURE` | `true` | **仅**在本地 HTTP 开发时设为 `false`，生产 HTTPS 保持 `true` |
| `DASHBOARD_COOKIE_PATH` | `/api` | Session Cookie 生效路径 |
| `DASHBOARD_SESSION_TTL_HOURS` | `8` | Session 有效期（小时） |
| `DASHBOARD_LANGUAGE` | *(自动识别)* | 指定 CLI/后端默认语言（`zh-CN` 或 `en-US`） |
| `DB_POOL_SIZE` | `10` | 数据库连接池常驻大小 |
| `DB_MAX_OVERFLOW` | `20` | 连接池允许的最大溢出连接数 |
| `DB_POOL_TIMEOUT` | `10` | 获取连接超时时间（秒） |
| `DB_POOL_RECYCLE` | `1800` | 连接回收周期（秒） |
| `DB_LOCK_TIMEOUT_MS` | `5000` | PostgreSQL 锁等待超时（毫秒） |
| `DB_STATEMENT_TIMEOUT_MS` | `30000` | PostgreSQL 单语句执行超时（毫秒） |
| `DASHBOARD_LOG_LEVEL` | `INFO` | 业务日志级别（`DEBUG` / `INFO` / `WARNING` / `ERROR`） |
| `DASHBOARD_LOG_MODULE` | *(空)* | 可选模块前缀过滤（如 `service.auth_service`） |
| `DASHBOARD_LOG_FILE` | *(空)* | 可选 JSONL 日志输出路径（配置后自动按大小轮转） |
| `DASHBOARD_LOG_MAX_BYTES` | `10485760` | 单个日志文件上限（默认 10 MB） |
| `DASHBOARD_LOG_BACKUP_COUNT` | `5` | 轮转历史文件保留份数 |

业务运行时配置（邮箱注册 / SMTP / GitHub OAuth）统一通过后台 `/system/auth` 页面管理并存于数据库，不写入 `.env`。

---

## 7. API 接口总览

所有接口均返回统一结构 `{ "code": 0, "message": "ok", "data": ..., "request_id": "..." }`。
所有状态变更请求（`POST`、`PUT`、`PATCH`、`DELETE`）均须携带请求头 `X-Dashboard-Request: 1`。

| 模块 | 方法与路径 | 权限 / 访问级别 | 说明 |
| :--- | :--- | :--- | :--- |
| **认证** | `GET /api/v1/auth/providers` | 公开 | 查询当前已启用的认证方式（邮箱注册、GitHub） |
| | `POST /api/v1/auth/login` | 公开 | 用户名/邮箱 + 密码登录 |
| | `POST /api/v1/auth/register/code` | 公开 | 发送 6 位邮箱注册验证码（开启后可用） |
| | `POST /api/v1/auth/register` | 公开 | 邮箱验证码注册并自动登录 |
| | `GET /api/v1/auth/github/login` | 公开 | 发起 GitHub OAuth 授权跳转 |
| | `GET /api/v1/auth/github/callback` | 公开 | GitHub OAuth 回调并签发会话 |
| | `GET /api/v1/auth/me` | 已登录 | 获取当前用户信息与生效权限列表 `permissions` |
| | `POST /api/v1/auth/password` | 已登录 | 修改当前登录账号密码 |
| | `POST /api/v1/auth/logout` | 已登录 | 注销当前会话并清理 Cookie |
| **用户** | `GET /api/v1/users/role-matrix` | 已登录 | 获取由 `permissions.json` 实时解析的角色权限矩阵 |
| | `GET /api/v1/users` | `system.users:manage` | 分页查询用户列表（支持关键词、角色筛选） |
| | `POST /api/v1/users` | `system.users:manage` | 管理员新建用户 |
| | `PATCH /api/v1/users/{user_id}` | `system.users:manage` | 调整用户角色或启停状态（禁用时立即踢下线） |
| | `POST /api/v1/users/{user_id}/reset-password` | `system.users:manage` | 管理员重置用户密码并注销其历史会话 |
| **系统** | `GET /api/v1/system/auth-settings` | `system.auth:manage` | 读取邮箱与 GitHub 认证配置（敏感密钥脱敏） |
| | `PUT /api/v1/system/auth-settings/email` | `system.auth:manage` | 保存邮箱注册与 SMTP 配置 |
| | `POST /api/v1/system/auth-settings/email/test` | `system.auth:manage` | 使用当前 SMTP 配置发送测试邮件 |
| | `PUT /api/v1/system/auth-settings/github` | `system.auth:manage` | 保存 GitHub OAuth 配置 |

---

## 8. 命令行工具与日志调试

### 管理 CLI（`vllm-dashboard`）

```powershell
# 初始化缺失的数据表
.\.venv\Scripts\vllm-dashboard.exe init-db

# 删除并重建所有表（本地开发重置）
.\.venv\Scripts\vllm-dashboard.exe init-db --reset

# 创建初始管理员（若已存在管理员则自动跳过）
.\.venv\Scripts\vllm-dashboard.exe create-admin

# 清理过期的 Session 与验证码记录
.\.venv\Scripts\vllm-dashboard.exe cleanup-auth
```

### 结构化日志调试示例（PowerShell）

```powershell
$env:DASHBOARD_LOG_LEVEL = "DEBUG"
$env:DASHBOARD_LOG_MODULE = "service.auth_service"
$env:DASHBOARD_LOG_FILE = "logs/dashboard.jsonl"
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8009
```

---

## 9. 校验与测试

- **前端 TypeScript 类型检查**：
  ```bash
  cd frontend
  npm run tsc
  ```
- **后端单元测试与接口测试**：
  ```powershell
  cd backend
  .\.venv\Scripts\python.exe -m unittest discover -s tests -v
  ```

---

## 10. 开发与 Agent 修改规范

在参与开发或使用 AI Coding Agent 修改本仓库代码前，请务必先阅读 **[AGENTS.md](./AGENTS.md)** 与 **[docs/permissions.md](./docs/permissions.md)**，严格遵守后端分层依赖、UI 极简文字、前后端双语国际化及提交前校验清单。
