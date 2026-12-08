# vLLM Ascend Dashboard

**English** | [简体中文](./README.zh-CN.md)

> A ground-up 0-to-1 engineering dashboard platform for **vLLM Ascend**, built with **FastAPI + SQLAlchemy 2.0 + PostgreSQL** on the backend and **Ant Design Pro 6 (Umi Max 4 / React 19 / Ant Design 6)** on the frontend.

Related documentation:
- [简体中文文档](./README.zh-CN.md)
- [Agent Modification Constraints & Engineering Guidelines](./AGENTS.md)
- [Roles & Permissions Matrix](./docs/permissions.md)

---

## 1. Current Scope & Foundation Status

The core platform foundation is complete and ready for business dashboard modules to be built on top:

- **Strict Layered Backend Architecture**: Acyclic dependency graph (`controller -> service -> dao -> db / models`, with shared `core`, `schemas`, `i18n`) and Unit of Work (`UnitOfWork`) transaction management that keeps slow I/O and CPU-heavy operations outside DB transactions.
- **Authentication & Session Security**:
  - Local username/email + password login (`scrypt` password hashing).
  - Database-backed `HttpOnly` session cookies with mandatory CSRF header (`X-Dashboard-Request: 1`) on all mutating endpoints and `Cache-Control: no-store` on `/api/v1/auth/*`.
  - Optional **GitHub OAuth** login and **Email Verification Code** registration — both stored in PostgreSQL `system_settings`, **disabled by default**, and configurable at runtime via the Admin UI (with optional authenticated secret encryption via `DASHBOARD_SECRET_KEY`).
- **Role-Based Access Control (RBAC)**:
  - `backend/permissions.json` is the single source of truth for roles (`admin`, `maintainer`, `user`) and permission expressions (`*`, `|`, `!`).
  - Backend enforcement via `Depends(require_permissions(...))`; frontend dynamic route access via `src/access.ts` and component-level gating via `<Permission />`.
- **System Management UI**:
  - **User Management (`/system/users`)**: Search/filter, create user, inline role switch, enable/disable with immediate session revocation, password reset.
  - **Auth Settings (`/system/auth`)**: Runtime configuration for Email Registration (SMTP / Console debug mode + test email) and GitHub OAuth.
  - **Account Self-Service**: Change own password, language switcher (`zh-CN` / `en-US`), layout theme drawer.
- **Observability, Errors & I18n**:
  - Unified JSON response envelope `{ code, message, data, request_id }` and `X-Request-ID` propagation.
  - Bilingual backend & frontend i18n (`zh-CN` / `en-US`).
  - Structured logging (`structlog`) with optional module filtering and rotating JSONL file output.
  - PostgreSQL pool & timeout tuning (`lock_timeout`, `statement_timeout`) with friendly SQLSTATE error mapping.

---

## 2. Tech Stack

| Layer | Technology |
| :--- | :--- |
| **Backend** | Python 3.12+, FastAPI 0.162, SQLAlchemy 2.0, Psycopg 3, Pydantic 2, Structlog, Uvicorn |
| **Database** | PostgreSQL 18 (native local or server instance) |
| **Frontend** | Node.js 22+, Ant Design Pro 6 (`@umijs/max` 4.7), React 19, Ant Design 6, ProComponents 3, TypeScript |
| **CLI** | `vllm-dashboard` (`backend/dashboard_cli/main.py`) |

---

## 3. Repository Structure

```text
vllm_ascend_dashboard_refactor/
├── AGENTS.md                        # Mandatory rules for coding agents & contributors
├── README.md                        # English documentation (this file)
├── README.zh-CN.md                  # Chinese documentation
├── docs/
│   └── permissions.md               # Role & permission expression reference
├── backend/
│   ├── main.py                      # FastAPI app factory, lifespan, middleware & router wiring
│   ├── routes.json                  # Centralized API route prefixes & OpenAPI tags
│   ├── permissions.json             # Single source of truth for roles & permission codes
│   ├── pyproject.toml               # Package metadata & `vllm-dashboard` CLI entrypoint
│   ├── requirements.txt             # Pinned Python dependencies
│   ├── .env.example                 # Environment variable template
│   ├── controller/                  # HTTP layer (auth, users, system settings)
│   ├── service/                     # Business logic & multi-step orchestration
│   ├── dao/                         # Data access objects & UnitOfWork (`uow.py`)
│   ├── db/                          # Engine, pool, session context managers, advisory locks
│   ├── models/                      # Pure SQLAlchemy ORM models
│   ├── schemas/                     # Pure Pydantic request/response contracts
│   ├── core/                        # Config, context, logging, crypto, exceptions, middleware, deps, permissions
│   ├── i18n/                        # Bilingual backend message catalog (`zh-CN` / `en-US`)
│   ├── dashboard_cli/               # Admin & maintenance CLI (`init-db`, `create-admin`, `cleanup-auth`)
│   └── tests/                       # Backend test suite
└── frontend/
    ├── config/
    │   ├── config.ts                # Umi Max configuration (mock disabled, Ant Design theme & typography)
    │   ├── defaultSettings.ts       # Default layout & visual settings
    │   ├── proxy.ts                 # Dev proxy (`/api` -> `http://127.0.0.1:8009`)
    │   └── routes.ts                # Route & menu definitions
    └── src/
        ├── app.tsx                  # Runtime layout, initial state, 403 handler
        ├── access.ts                # Dynamic permission map expanded from `/api/v1/auth/me`
        ├── requestErrorConfig.ts    # Request interceptors (`X-Dashboard-Request`, `Accept-Language`) & error handling
        ├── global.less              # System CJK/Latin font stack & global styles
        ├── components/              # Shared UI (`Permission`, `Footer`, `AvatarDropdown`, etc.)
        ├── locales/                 # Bilingual locale dictionaries (`zh-CN/dashboard.ts`, `en-US/dashboard.ts`)
        ├── services/                # Typed API clients (`auth.ts`, `users.ts`, `systemSettings.ts`)
        └── pages/
            ├── home/                # Dashboard landing page (ready for business widgets)
            ├── user/                # Login & registration pages
            └── system/              # Admin pages (`users/`, `auth/`)
```

---

## 4. Backend Layering & Transaction Design

The backend enforces an acyclic dependency graph:

```text
controller  ──▶  core, fastapi, models, schemas, service
service     ──▶  core, dao, models
dao         ──▶  db, models, sqlalchemy
db          ──▶  core, i18n, sqlalchemy
models      ──▶  sqlalchemy
schemas     ──▶  core, i18n, pydantic
```

Key design decisions:
- **Short DB Transactions**: Simple CRUD uses `DbSession` (`get_database_session`). Multi-step flows or flows containing slow operations (`scrypt` password hashing, SMTP sending, GitHub OAuth HTTP calls) use `UnitOfWork` (`dao/uow.py`) so DB connections are released before slow work and re-acquired only for short reads/writes.
- **Read-Only Auth Lookup**: `GET /api/v1/auth/me` and authenticated request guards run inside `uow.readonly()` and return detached ORM entities (`detach()`), preventing accidental writes during read paths.
- **Database Schema Evolution (0-to-1 Stage)**: During initial development, Alembic is intentionally omitted. Schema changes are made directly in `backend/models/*.py` and applied locally via `vllm-dashboard init-db --reset` + `vllm-dashboard create-admin`.
- **PostgreSQL Safety**: Connection pooling (`pool_pre_ping=True`, `pool_size=10`, `max_overflow=20`, `pool_timeout=10`, `pool_recycle=1800`) and per-connection timeouts (`lock_timeout=5000ms`, `statement_timeout=30000ms`) are enabled by default. Key SQLSTATE codes (`42P01`, `42703`, `23505`, `55P03`, `57014`) are translated into localized HTTP errors.

---

## 5. Quick Start (Local Development)

### Prerequisites

- **PostgreSQL 18** (running locally with a created database, e.g. `vllm_dashboard_dev`)
- **Python 3.12+**
- **Node.js 22+** and `npm`

### Step 1: Configure & Initialize the Backend

Copy `backend/.env.example` to `backend/.env` and set at least `DATABASE_URL` and `DASHBOARD_COOKIE_SECURE=false` (for local HTTP development):

```env
DATABASE_URL=postgresql+psycopg://dashboard:your-password@127.0.0.1:5432/vllm_dashboard_dev
DASHBOARD_COOKIE_SECURE=false
```

Create a virtual environment, install dependencies, initialize tables, and create the initial admin user:

**Windows (PowerShell):**
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\vllm-dashboard.exe init-db
.\.venv\Scripts\vllm-dashboard.exe create-admin
```

**Linux / macOS:**
```bash
cd backend
python3.12 -m venv .venv
./.venv/bin/python -m pip install -e .
./.venv/bin/vllm-dashboard init-db
./.venv/bin/vllm-dashboard create-admin
```

### Step 2: Start the Backend API Server

**Windows (PowerShell):**
```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8009
```

**Linux / macOS:**
```bash
cd backend
./.venv/bin/python -m uvicorn main:app --reload --port 8009
```

Interactive OpenAPI docs are available at `http://127.0.0.1:8009/docs`.

### Step 3: Start the Frontend Dev Server

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:8000` and sign in with the admin account created in Step 1.
All `/api/*` requests are proxied to `http://127.0.0.1:8009` via `frontend/config/proxy.ts`.

> **Tip for local GitHub OAuth**: Because the Umi dev proxy rewrites the `Host` header to `127.0.0.1:8009`, set the custom callback URL in **System Management -> Auth Settings -> GitHub** to `http://localhost:8000/api/v1/auth/github/callback` (matching your GitHub OAuth App callback URL).

---

## 6. Configuration & Environment Variables

Startup infrastructure settings live in `backend/.env` (never commit `.env`):

| Variable | Default | Description |
| :--- | :--- | :--- |
| `DATABASE_URL` | *(required)* | SQLAlchemy PostgreSQL DSN (`postgresql+psycopg://...`) |
| `DASHBOARD_SECRET_KEY` | *(empty)* | Optional master key for encrypting secrets stored in `system_settings` (`enc:v1:...`); recommended in production |
| `DASHBOARD_ENV` | `development` | Environment identifier (`development` / `staging` / `production`) |
| `DASHBOARD_COOKIE_SECURE` | `true` | Set to `false` **only** for local HTTP development |
| `DASHBOARD_COOKIE_PATH` | `/api` | Session cookie path |
| `DASHBOARD_SESSION_TTL_HOURS` | `8` | Session expiration duration in hours |
| `DASHBOARD_LANGUAGE` | *(auto)* | Override default CLI/API language (`zh-CN` or `en-US`) |
| `DB_POOL_SIZE` | `10` | SQLAlchemy connection pool base size |
| `DB_MAX_OVERFLOW` | `20` | Max extra connections above `DB_POOL_SIZE` |
| `DB_POOL_TIMEOUT` | `10` | Seconds to wait for a pooled connection |
| `DB_POOL_RECYCLE` | `1800` | Connection recycle interval in seconds |
| `DB_LOCK_TIMEOUT_MS` | `5000` | PostgreSQL `lock_timeout` in milliseconds |
| `DB_STATEMENT_TIMEOUT_MS` | `30000` | PostgreSQL `statement_timeout` in milliseconds |
| `DASHBOARD_LOG_LEVEL` | `INFO` | Application log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |
| `DASHBOARD_LOG_MODULE` | *(empty)* | Optional module prefix filter (e.g. `service.auth_service`) |
| `DASHBOARD_LOG_FILE` | *(empty)* | Optional JSONL log file path (enables rotating file output) |
| `DASHBOARD_LOG_MAX_BYTES` | `10485760` | Max log file size before rotation (10 MB) |
| `DASHBOARD_LOG_BACKUP_COUNT` | `5` | Number of rotated log backups to keep |

Runtime feature settings (Email Registration / SMTP / GitHub OAuth) are managed in the database via `/system/auth` rather than `.env`.

---

## 7. API Overview

All responses follow `{ "code": 0, "message": "ok", "data": ..., "request_id": "..." }`.
All mutating endpoints (`POST`, `PUT`, `PATCH`, `DELETE`) require header `X-Dashboard-Request: 1`.

| Group | Method & Path | Permission / Access | Description |
| :--- | :--- | :--- | :--- |
| **Auth** | `GET /api/v1/auth/providers` | Public | Query enabled auth providers (email register, GitHub OAuth) |
| | `POST /api/v1/auth/login` | Public | Sign in with username/email + password |
| | `POST /api/v1/auth/register/code` | Public | Send 6-digit email verification code (when enabled) |
| | `POST /api/v1/auth/register` | Public | Register with email verification code and sign in |
| | `GET /api/v1/auth/github/login` | Public | Start GitHub OAuth authorization flow |
| | `GET /api/v1/auth/github/callback` | Public | GitHub OAuth callback and session issuance |
| | `GET /api/v1/auth/me` | Authenticated | Get current user profile & resolved `permissions` |
| | `POST /api/v1/auth/password` | Authenticated | Change current user password |
| | `POST /api/v1/auth/logout` | Authenticated | Revoke current session and clear cookie |
| **Users** | `GET /api/v1/users/role-matrix` | Authenticated | Get resolved role & permission matrix from `permissions.json` |
| | `GET /api/v1/users` | `system.users:manage` | Paginated user list with keyword & role filters |
| | `POST /api/v1/users` | `system.users:manage` | Create a new user |
| | `PATCH /api/v1/users/{user_id}` | `system.users:manage` | Update user role or active status (revokes sessions when disabled) |
| | `POST /api/v1/users/{user_id}/reset-password` | `system.users:manage` | Admin password reset (revokes existing sessions) |
| **System** | `GET /api/v1/system/auth-settings` | `system.auth:manage` | Read email & GitHub auth settings (secrets masked) |
| | `PUT /api/v1/system/auth-settings/email` | `system.auth:manage` | Update email registration & SMTP settings |
| | `POST /api/v1/system/auth-settings/email/test` | `system.auth:manage` | Send a test email with current SMTP settings |
| | `PUT /api/v1/system/auth-settings/github` | `system.auth:manage` | Update GitHub OAuth settings |

---

## 8. CLI & Logging

### Management CLI (`vllm-dashboard`)

```powershell
# Create missing database tables
.\.venv\Scripts\vllm-dashboard.exe init-db

# Drop and recreate all tables (local dev reset)
.\.venv\Scripts\vllm-dashboard.exe init-db --reset

# Create the initial admin account (skips if an admin already exists)
.\.venv\Scripts\vllm-dashboard.exe create-admin

# Clean up expired sessions and verification codes
.\.venv\Scripts\vllm-dashboard.exe cleanup-auth
```

### Structured Logging Example (PowerShell)

```powershell
$env:DASHBOARD_LOG_LEVEL = "DEBUG"
$env:DASHBOARD_LOG_MODULE = "service.auth_service"
$env:DASHBOARD_LOG_FILE = "logs/dashboard.jsonl"
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8009
```

---

## 9. Verification & Testing

- **Frontend TypeScript Check**:
  ```bash
  cd frontend
  npm run tsc
  ```
- **Backend Unit & API Tests**:
  ```powershell
  cd backend
  .\.venv\Scripts\python.exe -m unittest discover -s tests -v
  ```

---

## 10. Contributing & Agent Rules

Before making changes (whether as a developer or an AI coding agent), read **[AGENTS.md](./AGENTS.md)** and **[docs/permissions.md](./docs/permissions.md)** to follow the strict backend layering rules, UI minimalism standards, mandatory i18n pairing, and verification checklist.
