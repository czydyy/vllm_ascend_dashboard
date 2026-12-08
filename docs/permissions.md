# 角色与权限矩阵

[backend/permissions.json](../backend/permissions.json) 是全站权限规则的**唯一事实来源**（由 [core/permissions.py](../backend/core/permissions.py) 启动加载并校验）。

- `GET /api/v1/auth/me` 下发当前用户拥有的 `permissions: list[str]`；
- `GET /api/v1/users/role-matrix` 返回实时解析后的角色与权限矩阵；
- 前端 [access.ts](../frontend/src/access.ts) 动态展开 `permissions`，新增页面时无需改动 `access.ts`。

## 角色表达式语法

在 `backend/permissions.json` 中，每个权限码通过 `roles` 字段声明允许访问的角色，支持 `|`（组合）、`!`（排除）、`*`（全部角色）：

| 表达式示例 | 生效角色 | 说明 |
| :--- | :--- | :--- |
| `"*"` | `admin`, `maintainer`, `user` | 所有已登录角色 |
| `"admin \| maintainer"` | `admin`, `maintainer` | 仅指定角色 |
| `"admin \| !user \| maintainer"` | `admin`, `maintainer` | 与 `"admin \| maintainer"` 等价 |
| `"!user"` 或 `"* \| !user"` | `admin`, `maintainer` | 除 `user` 外的所有角色 |
| `"admin"` | `admin` | 仅管理员 |

## 命名规范：`<模块>.<页面>:<动作>`

- `:view` — 菜单可见、页面可进入、数据只读查询
- `:write` — 页面内业务写操作（标注、编辑、触发同步等）
- `:manage` — 高危/管理级能力（删除、配置、用户管理）

## 新增页面 / 按钮权限的 2 步流程

1. **在 `backend/permissions.json` 加一行**：
   ```json
   "benchmark.perf:view":  { "label": "性能看板查看", "group": "Benchmark", "roles": "*" },
   "benchmark.perf:write": { "label": "性能看板操作", "group": "Benchmark", "roles": "admin | maintainer" }
   ```
   后端对应接口挂 `Depends(require_permissions("benchmark.perf:view"))` 或 `Depends(require_permissions("benchmark.perf:write"))`。

2. **在前端路由或组件直接使用同名权限码**（`access.ts` 无需修改）：
   - 路由与菜单（`frontend/config/routes.ts`）：`access: 'benchmark.perf:view'`
   - 按钮/组件（使用 `<Permission>`）：
     ```tsx
     import { Permission } from '@/components';

     // 无权限隐藏
     <Permission code="benchmark.perf:write">
       <Button type="primary">触发测试</Button>
     </Permission>

     // 无权限置灰禁用 + Tooltip 提示
     <Permission code="benchmark.perf:write" mode="disable">
       <Button type="primary">触发测试</Button>
     </Permission>
     ```
