# AGENTS.md — AI Agent 操作规范

> 本文件定义 AI Agent（包括 opencode、自动化脚本等）在本项目中的操作红线和规范。
> **所有 Agent 必须严格遵守，违反红线可能导致数据丢失。**

## 生产环境部署红线

### 绝对禁止的操作

1. **禁止直接删除数据库文件**（删除 MySQL 数据卷）
2. **禁止在生产环境运行 `database/bootstrap.py` 时不加 `--no-users` 参数**（会重置所有用户）
3. **禁止在未备份数据库的情况下执行部署/升级操作**
4. **禁止直接修改数据库表结构**（必须通过迁移脚本）
5. **禁止在未验证备份的情况下继续部署**

### 生产访问

- 仅在用户授权的范围内操作。通过本机受管的 SSH 配置经跳板访问生产计算节点，先核对目标环境、项目根目录和 Compose 项目。跳板机只负责转发。
- 连接信息从仓库外的私有配置获取。不要将真实主机地址、登录命令、密钥路径、密码或令牌写入仓库、日志或回复。缺少目标配置时先确认，不从历史文档猜测。
- 使用 [生产升级指南](docs/current/production-upgrade-guide.md) 和项目脚本。不要自行拉取代码后重启服务。

### 部署前必须执行的步骤

1. 在生产项目根目录运行 `bash operations/production/backup.sh`。部署脚本只检查已有备份。
2. 运行 `bash operations/production/backup.sh --check-latest --core`，确认隔离恢复成功、SHA-256 校验通过、用户数和表数均大于零。整库恢复需要单独创建并验证全量备份。
3. 记录当前用户数、表数、Git 提交和运行镜像。运行 `bash operations/production/deploy.sh --dry-run`，核对目标版本、迁移和服务范围。

### 部署与验收

- 只通过 `bash operations/production/deploy.sh` 发布。生产迁移的唯一入口是 `bash operations/production/migrate.sh`，由部署脚本按需调用。
- 检查 Docker Compose 服务状态、前端页面、后端容器内的 `/health` 和 `/readyz`，确认管理员登录成功。
- 在受控终端核对脚本打印的完整用户列表。与部署前逐项对照，确认用户数、表数均未减少。不要把用户名单复制到公开输出。
- 用户数减少时立即停止发布并按升级指南处理。仅兼容的快速发布支持应用自动回退或 `bash operations/production/deploy.sh --rollback`。该命令不会恢复数据库。未经明确授权不得覆盖生产数据。

## 开发环境命令

### 后端
```bash
cd backend
uv sync                    # 安装依赖
uv run pytest              # 运行测试
uv run ruff check .        # 代码检查
uv run mypy .              # 类型检查
uv run uvicorn api.main:app --reload  # 开发服务器
```

### 前端
```bash
cd frontend
pnpm install               # 安装依赖
pnpm dev                   # 开发服务器
pnpm build                 # 构建生产版本
pnpm lint                  # 代码检查
```



