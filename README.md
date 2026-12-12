# 会员空间平台 · 租约模型与工位占用互斥（S2-SPACE-003）

租约（`lease`）与租约工位关系（`lease_workstation`）的模型、Alembic 迁移、PostgreSQL 排他约束与测试。
**核心保证**：同一工位在同一时段只属于一份有效租约——由数据库排他约束（`EXCLUDE USING gist`）承担，
不是「先查再写」的应用层约定；首尾相接（前一份到期日次日起租）可以保存。

## 目录

```
space_lease/models.py            SQLAlchemy 2 模型（统一列、金额整数分、状态约束）
space_lease/schemas.py           Pydantic 入参/出参（金额 strict int，退租字段成对校验）
space_lease/services/lease_service.py  建租约/加挂工位/状态流转/软删，冲突映射 409
space_lease/queries.py           冲突探测与工位占用视图
space_lease/api/                 FastAPI 路由与租户/权限上下文
migrations/versions/0001_lease_occupancy.py   迁移：建表 + 排他约束 + occupying 触发器
tests/                           38 条 pytest（真 PostgreSQL 16）
scripts/run_tests.py             跑测试并写 evidence/tests.txt
scripts/dump_schema.py           导出约束/触发器定义到 evidence/schema.txt
scripts/smoke_http.py            起 uvicorn 走真 HTTP 冒烟，写 evidence/smoke.txt
```

## 环境与运行

- Python 3.11+（本机 3.14 验证）、PostgreSQL 16（本机 16.x 验证）、`btree_gist` 扩展（迁移自动 `CREATE EXTENSION`）。
- 连接串只从环境变量读取：`LEASE_DATABASE_URL`，例如
  `postgresql+psycopg://postgres@127.0.0.1:5432/lease`。代码里没有账号密码。

```bash
pip install -r requirements.txt
export LEASE_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5432/lease_test
python -m alembic upgrade head          # 建表 + 排他约束 + 触发器
python -m pytest -q                     # 38 passed
python scripts/run_tests.py             # 同上，并把原始输出写进 evidence/tests.txt
python -m alembic downgrade base        # 可回退（迁移测试里已验证）

uvicorn space_lease.main:app --port 8099   # 可选：真 HTTP 冒烟
python scripts/smoke_http.py               # 建租约→重叠 409→首尾相接 201→退租释放
```

## 核心实现

### 1. 排他约束（`migrations/versions/0001_lease_occupancy.py`）

```sql
ALTER TABLE lease_workstation
  ADD CONSTRAINT lws_no_overlap
  EXCLUDE USING gist (
    workstation_id WITH =,
    daterange(start_date, end_date, '[]') WITH &&
  ) WHERE (occupying AND deleted_at IS NULL);
```

- `daterange(..., '[]')` 闭区间：`2026-01-01~03-31` 与 `2026-04-01~06-30` 不相交 → 首尾相接可保存；
  若后一份也从 03-31 起租则相交 → 被拒。这条边界有专门用例。
- `WHERE (occupying AND deleted_at IS NULL)`：已终止租约、已软删的占用关系自动退出约束范围，
  历史数据保留但不再占位。
- `workstation_id WITH =` 需要 `btree_gist` 提供 GiST 操作符类，迁移里 `CREATE EXTENSION IF NOT EXISTS`。

### 2. `occupying` 只由触发器维护

`occupying` 是「该行此刻是否占位」的物化标记。应用层写入的值会被覆盖，避免绕过约束：

- `BEFORE INSERT OR UPDATE ON lease_workstation`（`lease_ws_sync_occupying`）：按 `lease.status` / `lease.deleted_at`
  重算 `occupying`，并校验占用区间必须落在租约区间内（否则 `check_violation`）。
- `AFTER UPDATE ON lease`（`lease_sync_ws_occupying`）：状态或软删变化时同步该租约全部占用行。
  **撤销退租（terminated → active）会重新占位，若工位已被别的租约拿走，UPDATE 直接命中排他冲突并整事务回滚**，
  不会出现「恢复租约把工位悄悄抢回来」。
- 两个 `BEFORE UPDATE` 的 `touch_updated_at` 触发器维护 `updated_at`。

有效租约口径：`pending / active / expiring / renewed` 都占位（`pending` 是已签待生效，若不占位会在生效当天
才发现撞车）；`terminated` 与软删不占位。该口径在 `space_lease/models.py` 的 `OCCUPYING_STATUSES` 里集中定义。

### 3. 金额一律整数分

`monthly_rent_cents` / `deposit_cents` 用 `BIGINT`，`rent_free_days` 用 `INTEGER`；Pydantic 侧 `strict=True`，
浮点（如 `1000.5`）直接 422。模型断言见 `tests/test_01_money.py::test_acceptance3_money_fields_are_integer_cents`
（`isinstance(col.type, Integer)`、不是 `Numeric/Float`、`information_schema` 里是 `bigint`）。

### 4. 错误语义

| 情况 | HTTP | code |
| --- | --- | --- |
| 工位时段被有效租约占用 | 409 | `WORKSTATION_CONFLICT`（`details` 带冲突的 lease_id/company_id/时段/请求时段） |
| 状态机不允许的流转 | 422 | `INVALID_STATUS_TRANSITION` |
| 占用区间超出租约区间 | 422 | `SLOT_OUT_OF_LEASE_PERIOD`（DB 层也会被触发器拦） |
| 缺 `X-Org-Id` / `X-Site-Id` | 401 | `TENANT_CONTEXT_MISSING` |
| 缺权限码 | 403 | `PERMISSION_DENIED` |
| 跨租户或已软删 | 404 | `LEASE_NOT_FOUND` |

## 测试与证据

```bash
python -m pytest -q          # 38 passed
```

- `evidence/tests.txt`：环境信息 + pytest 原始输出（`38 passed, 2 warnings`）。
- `evidence/schema.txt`：`pg_constraint` 里 `lws_no_overlap` 的定义、触发器与函数清单。
- `evidence/smoke.txt`：真实 uvicorn + httpx 的请求/响应全文（含 409 明细与退租后重新出租 201）。
- `evidence/arbitrary.txt`：300 组任意时段输入与独立标准答案的逐例对账记录（`300/300 一致`）。

### 任意输入 × 标准答案（循环验证）

`tests/test_07_arbitrary.py` 与 `scripts/verify_arbitrary.py` 用固定种子生成任意时段对，
与纯 Python 闭区间相交公式（`a_start <= b_end and b_start <= a_end`，独立实现、不复用被测代码）
逐例对账：标准答案判「冲突」时数据库必须抛 23P01，判「允许」时必须插入成功。任一例不一致即失败，
所以结论不依赖挑好的样例，换 seed 可复算同一序列。

```bash
python -m pytest -q tests/test_07_arbitrary.py   # 1 passed（固定边界 8 例 + 随机 40 例）
python scripts/verify_arbitrary.py               # 300/300 一致，exit 0；写 evidence/arbitrary.txt
```

与验收的对应：

| 验收 | 用例 |
| --- | --- |
| 1. 同一工位时段重叠的两份有效租约无法同时存在 | `test_acceptance1_overlap_rejected_at_database_level`、`test_acceptance1_service_returns_409_with_conflict_detail`、`test_batch_attach_is_atomic_when_one_slot_conflicts`、`test_client_cannot_bypass_constraint_by_setting_occupying`、`test_concurrent_overlapping_insert_blocks_then_conflicts`、`test_arbitrary_intervals_match_reference` |
| 2. 时段首尾相接（前一份到期日次日起租）可以保存 | `test_acceptance2_adjacent_periods_can_be_saved_at_database_level`、`test_acceptance2_adjacent_periods_via_service_and_api`、`test_same_day_boundary_is_overlap_not_adjacent`、`test_arbitrary_intervals_match_reference` |
| 3. 金额字段为整数分（模型断言） | `test_acceptance3_money_fields_are_integer_cents`、`test_money_columns_are_bigint_in_information_schema`、`test_money_roundtrip_keeps_exact_cents`、`test_api_rejects_fractional_cents` |

## 对接点（依赖工单未落地处）

- **S2-CRM 合同**：`lease.contract_id` 目前只存 UUID，不做存在性校验；CRM 合同表落地后补外键（一行迁移）。
- **工位主数据**：`lease_workstation.workstation_id` 只存 UUID，不建外键；工位档案工单落地后补 FK 与容量校验。
- **租户与权限**：`X-Org-Id` / `X-Site-Id` / `X-User-Id` / `X-Permissions` 为临时约定，
  IAM 就绪后只替换 `space_lease/api/deps.py::get_principal`，其余代码不动。
- **Redis**：本单未使用；无向境外发送数据的第三方依赖。

## 已知限制

- 本单只做租约与工位占用关系，不含租金账单、押金退款、合同签署与工位状态机（属相邻工单）。
- `occupying` 是物化标记，极端情况下（直接改 `lease.status` 绕过 ORM）也由数据库触发器兜底，但需在同一个 DB 事务内。
- **设计取舍**：排他约束的互斥键是 `workstation_id`（UUID 全局唯一），**刻意不含 `org_id`**——把 org 放进键会让
  「同一工位跨 org 重复出租」这种脏数据也能落库。若未来多租户共用同一批工位 ID，需把 `org_id` 加进约束
  （改一行迁移），这是唯一需要变更的前提。
- 未做压测；并发正确性由排他索引保证，单工位写入是串行化点。

## 测试数据

全部为虚构 UUID 与虚构企业/工位，不含任何真实个人信息或企业信息；交付物中不出现客户名称。
