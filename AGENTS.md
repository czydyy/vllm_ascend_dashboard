# AGENTS.md — Engineering Guidelines & Modification Constraints

> 本文档定义所有开发者与 AI Coding Agent 在本仓库中设计、修改与提交代码时**必须遵守**的工程约束。
> This specification defines mandatory architectural, UI, security, and verification rules for all contributors and AI coding agents working in this repository.

---

## 1. 工程与协作原则（Engineering Principles）

1. **务实与克制（Pragmatism Over Over-Engineering）**
   - 保持实现直接、清晰、可维护；禁止引入缺乏明确工程收益的抽象层、过度封装或过早优化。
   - **禁止未经讨论引入重量级基础设施或组件**（如 Docker、Redis、Celery、Alembic、动态数据库 RBAC 表等）。
2. **重大变更先对齐方案（Design Alignment Before Major Changes）**
   - 涉及以下范围时，须先提出设计方案与取舍说明，确认后再开始编码：
     - 新增业务模块、数据库表结构变更、核心认证与权限机制调整；
     - 新增 Python 或 npm 第三方依赖；
     - 大范围页面交互重构或全局视觉风格调整。
   - 明确的缺陷修复、局部样式/文案修正及已确认的细节可直接实施。
3. **安全与权限边界不可弱化（Security Invariants）**
   - 严禁移除或绕过 CSRF 请求头校验（`X-Dashboard-Request: 1`）、`HttpOnly` Session Cookie、权限守卫（`require_permissions`）或敏感配置加密逻辑。
   - 生产代码（特别是 `backend/core/deps.py`）禁止混入仅用于测试的后门或 override 逻辑。

---

## 2. 后端架构与事务红线（Backend Constraints）

### 2.1 有向无环分层依赖（Strict Acyclic Layering）

```text
controller  ──▶  core, fastapi, models, schemas, service
service     ──▶  core, dao, models
dao         ──▶  db, models, sqlalchemy
db          ──▶  core, i18n, sqlalchemy
models      ──▶  sqlalchemy
schemas     ──▶  core, i18n, pydantic
```

- `backend/controller/`：**禁止**直接 import `db`、`dao`、`sqlalchemy`；仅负责参数解析、依赖注入、调用 `service` 与封装 `ApiResponse`。
- `backend/service/`：**禁止** import `fastapi`、`starlette`、`sqlalchemy`、`db.session`；仅依赖 `core`、`dao`、`models`。
- `backend/dao/`：仅承担数据持久化查询与锁操作，不编排多阶段业务流程。
- `backend/db/`：仅提供引擎、连接池、会话上下文、锁原语与 SQLSTATE 错误翻译，**禁止**依赖业务 `dao` 或 `service`。
- `backend/models/`：纯 SQLAlchemy 2.0 ORM 表结构定义，不含业务逻辑。
- `backend/schemas/`：纯 Pydantic 数据契约，**禁止**构造 FastAPI `JSONResponse`（统一由 `core/error_handlers.py` 处理）。

### 2.2 事务边界与慢 I/O 隔离（Transactions & Slow I/O）

- 简单单步 CRUD 使用 `DbSession`（`get_database_session`）。
- 凡涉及**慢操作**（`scrypt` 密码哈希、SMTP 发信、GitHub/外部 HTTP 调用）或**多阶段事务**的逻辑，必须使用 `UnitOfWork`（`backend/dao/uow.py`）：
  - **严禁在持有数据库连接或事务锁期间执行外部网络 I/O 或重 CPU 计算**。
  - 只读鉴权与查询路径须使用 `uow.readonly()` 并显式调用 `detach()`；写操作须在新事务中按主键重新加载受管实体，禁止直接修改已脱离（detached）的 ORM 实例。
  - 严禁在持有 `SELECT ... FOR UPDATE` 行锁的事务内部开启第二个写事务修改同一行（会导致 PostgreSQL 自死锁）。

### 2.3 API 契约、异常与日志（API, Errors & Logging）

- **路由注册**：新增路由分组前缀与 OpenAPI tag 必须注册在 `backend/routes.json` 并在 `backend/main.py` 装配。
- **统一响应**：所有接口返回 `ApiResponse[T]`（`{ code, message, data, request_id }`），分页列表返回 `PageData[T]`。
- **CSRF 防护**：所有 `POST` / `PUT` / `PATCH` / `DELETE` 接口必须挂载 `dependencies=[Depends(verify_csrf_header)]`。
- **异常与双语提示**：业务错误统一抛出 `backend/core/exceptions.py` 中的 `AppError` 子类（`BadRequestError`、`AuthError`、`ForbiddenError`、`NotFoundError`、`ConflictError`、`ServiceUnavailableError`），并在 `backend/i18n/messages.py` **同时维护 `zh-CN` 与 `en-US` 文案**。
- **结构化日志**：统一使用 `from core.logging import get_logger`，以关键字参数输出结构化字段；**严禁在日志或错误响应中输出明文密码、密钥、Session Token 或原始输入载荷**。

### 2.4 数据库演进与配置边界（Schema & Configuration）

- **表结构演进**：当前阶段不使用 Alembic；变更表结构时直接编辑 `backend/models/*.py`，同步核对 `backend/dashboard_cli/main.py` 的建表列表，本地通过 `vllm-dashboard init-db --reset` 与 `create-admin` 重建开发库。
- **配置分层**：
  - `backend/.env` 仅承载启动级基础设施配置（`DATABASE_URL`、`DASHBOARD_SECRET_KEY`、`DASHBOARD_COOKIE_SECURE`、连接池、日志等）；新增环境变量必须同步更新 `backend/.env.example` 与 [`docs/zh-CN/configuration.md`](./docs/zh-CN/configuration.md) / [`docs/en/configuration.md`](./docs/en/configuration.md)。
  - 业务与第三方运行时配置（如邮箱注册、GitHub OAuth）存 PostgreSQL `system_settings` 表，默认关闭，由后台页面管理；敏感字段经 `backend/core/crypto.py` 加解密。
- **依赖约束**：优先使用 Python 标准库与 `backend/requirements.txt` 已有依赖，新增第三方包须先讨论并同步更新 `requirements.txt`。

---

## 3. 权限系统约束（Permissions Single Source of Truth）

- `backend/permissions.json` 是全站权限规则的唯一事实来源（详见 [中文](./docs/zh-CN/permissions.md) / [English](./docs/en/permissions.md)）。
- 权限码命名统一为 `<模块>.<页面>:<动作>`（`:view` / `:write` / `:manage`），角色表达式支持 `*`、`|`、`!`。
- 新增页面或操作权限遵循两步接入：
  1. 在 `backend/permissions.json` 声明权限码，并在后端接口挂载 `Depends(require_permissions("..."))`；
  2. 在 `frontend/config/routes.ts` 配置 `access: '...'`，页面局部按钮/区域使用 `<Permission code="..." mode="hide|disable" />`。
- **禁止**在 `frontend/src/access.ts` 中为单个业务页面编写硬编码权限判断（`access.ts` 已自动展开后端下发的 `permissions`）。

---

## 4. 前端与 UI 设计约束（Frontend & UI Standards）

### 4.1 极简文字原则（Minimalist UI Text — CRITICAL）

**界面应依靠布局层级与视觉状态传达信息，文字能省则省。**

- **禁止**在非必填表单项标签后附加 `（可选）` / `(optional)` —— 缺少红色必填星号 `*` 本身即表示可选。
- **禁止**堆砌解释性说明段落、引导横幅、帮助长句或与面包屑重复的标题：
  - 页面统一使用 `<PageContainer title={false}>`；
  - `ProTable` 不写与页面或面包屑重复的 `headerTitle`。
- **禁止**使用冗长的解释型 `placeholder`（如“如不填写将默认使用用户名”“留空则保持当前密钥不变”），保持极短词组或留空。
- **精简按钮与状态标签**：例如使用「新建」而非「新建用户」，角色标签直接显示「管理员 / 维护者 / 普通用户」而不附带括号英文码。

### 4.2 强制双语国际化（Mandatory i18n）

- **严禁**在前端 TSX/TS 中硬编码中文或英文业务文案。
- 所有可见文案必须通过 `useIntl()` / `getIntl()` 读取，并**成对维护**于：
  - `frontend/src/locales/zh-CN/dashboard.ts`
  - `frontend/src/locales/en-US/dashboard.ts`
- 新增菜单项须同步更新 `zh-CN/menu.ts` 与 `en-US/menu.ts`。

### 4.3 布局、主题与请求封装（Layout, Theme & HTTP Client）

- **保持一致的成熟布局模式**：
  - 管理列表页统一使用全宽 `ProTable`；
  - 系统配置页采用全宽 `ProCard` Tabs + 简洁水平表单 + 左对齐底部操作栏；
  - 状态与角色交互保持克制统一（如 `<Tag>` + `<Dropdown>`）。
- **主题与字体**：
  - 保持 `frontend/config/config.ts` 中 `mock: false`、`antd.configProvider.variant: 'outlined'` 及系统级中英文字体栈（禁止引入仅含拉丁字符的外部 WebFont）；
  - 默认布局与主题写在 `frontend/config/defaultSettings.ts`，`src/app.tsx` 必须尊重 `initialState.settings`，不得硬编码覆盖 `SettingDrawer` 可调开关（如 `footerRender`）。
- **请求封装**：
  - 所有接口调用封装在 `frontend/src/services/*.ts`，通过 `@umijs/max` 的 `request` 发起（`src/requestErrorConfig.ts` 自动注入 `X-Dashboard-Request: 1`、`Accept-Language` 并统一处理 401 与错误提示）。
  - 禁止将模板遗留示例页暴露到 `frontend/config/routes.ts` 主菜单。

---

## 5. 交付前验证与 Git 规范（Verification & Git Hygiene）

### 5.1 必检清单

- **修改后端代码后**：
  1. 确认未违反 2.1 节分层依赖规则（无跨层 import）；
  2. 确认 FastAPI 应用与 OpenAPI 路由装配正常；
  3. 同步更新或补充单元测试（`backend/tests/`）并运行验证：
     ```powershell
     cd backend
     .\.venv\Scripts\python.exe -m unittest discover -s tests -v
     ```
- **修改前端代码后**：
  1. 执行 TypeScript 类型检查且 0 报错：
     ```bash
     cd frontend
     npm run tsc
     ```
  2. 确认 `zh-CN/dashboard.ts` 与 `en-US/dashboard.ts` 词条 key 完全一致，无硬编码文案与冗余 UI 提示。

### 5.2 Git 提交规范

- **严禁提交**敏感配置与本地产物：`.env`、`*.log`、`.idea/`、`.vscode/`、`__pycache__/`、`.venv/`、`node_modules/`、`dist/`。
- 提交前核对 `git status` 与 `git diff --cached`，保证变更边界干净。
- 提交信息遵循 Conventional Commits 规范（如 `feat(backend): ...`、`fix(frontend): ...`、`docs: ...`、`chore: ...`）。
