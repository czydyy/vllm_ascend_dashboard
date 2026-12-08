# AGENTS.md — Agent Modification Constraints & Engineering Guidelines

> 本文件定义所有 AI Coding Agent 与开发者在本仓库修改代码时**必须遵守**的约束红线。
> Any AI coding agent working in this repository **MUST** follow these rules before proposing or editing code.

---

## 1. 核心工程原则（Core Philosophy）

1. **没有技术收益的事，不做（No Over-Engineering）**
   - 保持设计克制、直接、实用，拒绝仅为“看起来高级”的抽象层、工厂模式或过早优化。
   - **禁止擅自引入未讨论的基础设施或重量级组件**（如 Docker、Redis、Celery、Alembic、动态 RBAC 数据库表等）。
2. **重大改动先讨论，再编码（Discuss Before Large Changes）**
   - 涉及以下变更时，必须先输出方案与取舍并与用户对齐，确认后再动手：
     - 新增业务模块、数据库表结构变更、核心认证/权限机制调整；
     - 引入新的 Python 或 npm 第三方依赖；
     - 大范围页面交互重构或布局风格变更。
   - 明确的 bug 修复、小范围样式/文案调整、已拍板的细节可直接实施。
3. **禁止绕过安全与权限机制（Security Boundaries）**
   - 不得弱化或移除 CSRF 请求头校验（`X-Dashboard-Request: 1`）、Session Cookie 保护、权限校验（`require_permissions`）或密码/密钥加密逻辑。
   - 生产代码（尤其是 `backend/core/deps.py`）禁止加入仅服务于测试的后门或 override 逻辑。

---

## 2. 后端严格分层与工程红线（Backend Constraints）

### 2.1 有向无环分层依赖（Strict Acyclic Layering — MUST NOT VIOLATE）

```text
controller  ──▶  core, fastapi, models, schemas, service
service     ──▶  core, dao, models
dao         ──▶  db, models, sqlalchemy
db          ──▶  core, i18n, sqlalchemy
models      ──▶  sqlalchemy
schemas     ──▶  core, i18n, pydantic
```

- `backend/controller/`：**禁止**直接 import `db`、`dao`、`sqlalchemy`。只负责参数解析、依赖注入、调用 `service`、封装 `ApiResponse`。
- `backend/service/`：**禁止** import `fastapi`、`starlette`、`sqlalchemy`、`db.session`。只依赖 `core`、`dao`、`models`。
- `backend/dao/`：只负责数据库 CRUD、查询与锁操作，不编排多步业务流程。
- `backend/db/`：只提供连接池、会话上下文、锁原语与数据库错误翻译，**禁止**依赖具体业务 `dao` 或 `service`。
- `backend/models/`：纯 SQLAlchemy ORM 定义，不含业务逻辑。
- `backend/schemas/`：纯 Pydantic 数据契约，**禁止**放 `JSONResponse` 或 FastAPI 响应构造器（统一放 `core/error_handlers.py`）。

### 2.2 事务与慢 I/O 隔离（Transactions & Slow I/O）

- 简单单步 CRUD 使用 `DbSession`（`get_database_session`）。
- 凡涉及**慢操作**（`scrypt` 密码哈希、SMTP 发邮件、GitHub/外部 HTTP 调用）或**多阶段事务**的业务，必须使用 `UnitOfWork`（`backend/dao/uow.py`）：
  - **严禁在持有数据库连接/事务锁期间执行外部网络请求或重 CPU 计算**。
  - 只读鉴权与查询路径使用 `uow.readonly()` 并显式 `detach()`；写操作必须在新事务中按主键重新加载受管实体，禁止直接修改已脱离（detached）的 ORM 对象。
  - 严禁在持有 `SELECT ... FOR UPDATE` 行锁的事务内部开启第二个写事务修改同一行（会导致 PostgreSQL 自死锁）。

### 2.3 API 契约、异常与日志（API, Errors & Logging）

- **路由集中管理**：新增路由分组前缀与 OpenAPI tag 必须注册在 `backend/routes.json` 并在 `backend/main.py` 装配。
- **统一响应格式**：所有接口返回 `ApiResponse[T]`（`{ code, message, data, request_id }`），列表分页返回 `PageData[T]`。
- **CSRF 强制保护**：所有 `POST` / `PUT` / `PATCH` / `DELETE` 接口必须挂载 `dependencies=[Depends(verify_csrf_header)]`。
- **统一异常与双语提示**：业务错误一律抛出 `backend/core/exceptions.py` 中的 `AppError` 子类（`BadRequestError`、`AuthError`、`ForbiddenError`、`NotFoundError`、`ConflictError`、`ServiceUnavailableError`），并在 `backend/i18n/messages.py` **同时补充 `zh-CN` 和 `en-US` 文案**。
- **结构化日志**：统一使用 `from core.logging import get_logger`，以关键字参数输出结构化字段；**严禁在日志或错误响应中打印明文密码、密钥、Session Token 或原始校验输入**。

### 2.4 数据库演进与配置边界（Schema & Config）

- **0-to-1 阶段不使用 Alembic**：调整表结构时直接编辑 `backend/models/*.py`，同步检查 `backend/dashboard_cli/main.py` 中的 `tables` 建表列表，本地通过 `vllm-dashboard init-db --reset` + `create-admin` 重建开发库。
- **配置分层**：
  - `backend/.env` 只放启动级基础设施配置（`DATABASE_URL`、`DASHBOARD_SECRET_KEY`、`DASHBOARD_COOKIE_SECURE`、连接池、日志等）；新增环境变量必须同步更新 `backend/.env.example`。
  - 业务/第三方运行时配置（如邮件注册、GitHub OAuth）存 PostgreSQL `system_settings` 表，默认关闭，由后台页面配置；敏感字段使用 `backend/core/crypto.py` 加解密。
- **依赖克制**：优先使用 Python 标准库与 `backend/requirements.txt` 中已有依赖，不随意引入新包（如需新增须先讨论并同步更新 `requirements.txt`）。

---

## 3. 权限系统约束（Permissions Single Source of Truth）

- `backend/permissions.json` 是全站权限规则的**唯一事实来源**（详见 [docs/permissions.md](./docs/permissions.md)）。
- 权限码命名必须遵循 `<模块>.<页面>:<动作>`（`:view` / `:write` / `:manage`），角色表达式支持 `*`、`|`、`!`。
- 新增页面或操作权限时只需两步：
  1. 在 `backend/permissions.json` 声明权限码，并在后端接口挂 `Depends(require_permissions("..."))`；
  2. 在前端 `frontend/config/routes.ts` 配置 `access: '...'`，页面内按钮/区域使用 `<Permission code="..." mode="hide|disable" />`。
- **禁止**在 `frontend/src/access.ts` 中为单个业务页面写硬编码判断逻辑（`access.ts` 已自动展开后端下发的 `permissions`）。

---

## 4. 前端与 UI 设计红线（Frontend & UI Constraints）

### 4.1 极简文字原则（Minimalist UI Text — CRITICAL）

**文字在 UI 上是负担，能减少就减少，能不写就不写。**

- **禁止**在非必填表单项标签后写 `（可选）` / `(optional)` —— 没有红色必填 `*` 本身就已经表达了“可选”。
- **禁止**添加多余的说明性段落、功能介绍横幅、帮助长句或重复标题：
  - 页面统一使用 `<PageContainer title={false}>`，避免与顶部面包屑重复显示标题；
  - 表格（`ProTable`）不写与页面/面包屑重复的 `headerTitle`。
- **禁止**在输入框写啰嗦的解释型 `placeholder`（如“如不填写将默认使用用户名”“留空则保持当前已保存的密钥不变”），保持极短词组或直接省略。
- **按钮与状态文案精简**：例如使用「新建」而非「新建用户」，角色标签直接写「管理员 / 维护者 / 普通用户」而不附带括号英文码。

### 4.2 强制前后端双语国际化（Mandatory i18n）

- **严禁**在前端 TSX/TS 中硬编码中文或英文业务文案。
- 所有可见文案必须通过 `useIntl()` / `getIntl()` 读取，并**成对维护**在：
  - `frontend/src/locales/zh-CN/dashboard.ts`
  - `frontend/src/locales/en-US/dashboard.ts`
- 新增菜单项时同步更新 `zh-CN/menu.ts` 与 `en-US/menu.ts`。

### 4.3 布局、样式与组件一致性（Layout & Component Standards）

- **保持既有成熟布局模式**：
  - 管理列表页统一使用全宽 `ProTable`（不要替换成窄卡片自定义 `antd Table`）；
  - 系统配置页使用全宽 `ProCard` Tabs + 简洁水平表单 + 底部左对齐操作栏；
  - 状态/角色变更尽量采用清爽一致的标签交互（如 `<Tag>` + `<Dropdown>`），避免混杂风格突兀的控件。
- **全局视觉与主题配置**：
  - 保持 `config/config.ts` 中 `mock: false`、`antd.configProvider.variant: 'outlined'` 以及系统级中英文字体栈（不要重新引入仅含拉丁字符的外部 WebFont）；
  - 默认导航/主题配置统一写在 `frontend/config/defaultSettings.ts`，`src/app.tsx` 必须尊重 `initialState.settings`（不得硬编码覆盖 `SettingDrawer` 可调开关，如 `footerRender`）。
- **请求封装**：
  - 所有接口调用统一封装在 `frontend/src/services/*.ts`，使用 `@umijs/max` 的 `request`（由 `src/requestErrorConfig.ts` 自动注入 `X-Dashboard-Request: 1`、`Accept-Language` 并处理 401 跳转与统一报错）。
  - 不要将 Ant Design Pro 模板遗留示例页暴露到 `config/routes.ts` 主菜单中。

---

## 5. 修改后必做验证与 Git 规范（Verification & Git Hygiene）

### 5.1 交付前必检清单

- **修改后端代码后**：
  1. 确认未违反 2.1 节分层依赖规则（严禁跨层 import）；
  2. 确认 FastAPI 应用可正常装配且 OpenAPI 路由注册无误；
  3. 同步更新或补充单元测试（`backend/tests/`），本地运行：
     ```powershell
     cd backend
     .\.venv\Scripts\python.exe -m unittest discover -s tests -v
     ```
- **修改前端代码后**：
  1. 必须执行 TypeScript 类型检查且 0 报错：
     ```bash
     cd frontend
     npm run tsc
     ```
  2. 核对 `zh-CN/dashboard.ts` 与 `en-US/dashboard.ts` 的 key 完全一致，无硬编码中文/英文文本，无冗余提示文字。

### 5.2 Git 提交规范

- **严禁提交**敏感文件与本地生成物：`.env`、`*.log`、`.idea/`、`.vscode/`、`__pycache__/`、`.venv/`、`node_modules/`、`dist/`。
- 提交前先检查 `git status` 与 `git diff --cached`，确保只包含本次任务的干净变更。
- Commit message 使用清晰的 Conventional Commits 格式（如 `feat(backend): ...`、`fix(frontend): ...`、`docs: ...`、`chore: ...`）。
