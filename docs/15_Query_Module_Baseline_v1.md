# Query 模块交付口径与 JOIN 基线 v1

> 对应 [AI 驱动交付路线图](../审核意见/XG_DB_Test_AI_Driven_Delivery_Roadmap_32c6cf2.md) 阶段一。
> 本文只记录可复查的事实与口径，不宣称任何未经验证的覆盖结论。

## 1. 交付口径的三条硬规则

1. **分母来自能力清单**，不来自“当前有多少用例”。必测能力未建模时，模块不得报完成。
2. **策略不能互相顶替**。`pairwise` 与 `all_values` 是两个分母，一次运行的结论只能记在它实际使用的策略下。
3. **包完整不等于已交付**。正式验收结论由晋升后回归、发布检查与治理政策推导，`HOLD` 必须阻断任务。

## 2. Query 模块能力清单

权威数据：`models/query/capabilities.yaml`；加载与校验：`src/xgtest/product/capabilities.py`。

| 功能 | 必测 | 可用性 | 支持策略 | 模型 / 模板 |
|---|---|---|---|---|
| join | 是 | available | all_values, pairwise | `models/query/join.yaml` v2 / `join.yaml` v4 |
| filter | 是 | available | all_values, pairwise | `models/query/filter.yaml` / `filter.yaml` v2 |
| aggregate | 是 | available | all_values, pairwise | `models/query/aggregate.yaml` / `aggregate.yaml` |
| subquery | 是 | available | all_values, pairwise | `models/query/subquery.yaml` / `subquery.yaml` v2 |
| sort_limit | 是 | available | all_values, pairwise | `models/query/sort_limit.yaml` / `sort_limit.yaml` |
| union | 否 | not_modelled | — | 无模型与模板，仅作选测范围名称 |

清单的每一行都要过校验，否则任务不启动：

```text
CAPABILITY_MODEL_FILE_MISSING / CAPABILITY_TEMPLATE_FILE_MISSING
CAPABILITY_MODEL_UNLOADABLE / CAPABILITY_TEMPLATE_MISMATCH
CAPABILITY_STRATEGY_UNSUPPORTED / CAPABILITY_STRATEGY_UNDECLARED / CAPABILITY_STRATEGY_DRIFT
CAPABILITY_UNAVAILABLE_WITH_ASSETS / CAPABILITY_REASON_MISSING
CAPABILITY_FEATURE_UNKNOWN / CAPABILITY_DUPLICATE
```

```powershell
xgtest capability verify
xgtest capability show --module query
```

`union` 是 **必测为否** 的已知缺口：它出现在 `tracked_unmodelled_scope`，不计入 Query 模块必测分母，但也不隐藏。要把它纳入分母，必须先有模型、模板与预期值来源评审。

## 3. Mission 范围与模块状态

`MissionService.view` 不再返回固定的 `unmodelled_scope: []` 与固定的 `completeness_note`，改为按清单计算：

| 字段 | 含义 |
|---|---|
| `scope_classes.requested` | 用户本次请求的范围 |
| `scope_classes.testable` | 本次可测（可用性 available 且未被用户排除） |
| `scope_classes.unmodelled` | 请求了但尚未建模 |
| `scope_classes.environment_unsupported` | 建模了但当前环境不支持 |
| `scope_classes.excluded` | 用户显式排除 |
| `scope_classes.unknown` | 清单无法解析的请求项（不会从分母消失） |
| `unmodelled_scope` | 模块必测但未建模的能力（已排除的不计） |
| `tracked_unmodelled_scope` | 已知但不必测的未建模能力（如 `union`） |
| `coverage_by_strategy.<strategy>` | **本次请求范围**的达标状态：`ACHIEVED` / `NOT_ACHIEVED` / `NOT_COMPUTED` |
| `module_scope.coverage` | **模块必测范围**的达标状态，含 `missing` 与 `not_run_in_this_mission` |
| `module_scope.coverage_by_strategy` | 每个策略各自的模块级达标状态 |

未应用的策略固定为 `NOT_COMPUTED` 并写明原因，避免用 pairwise 字段表达 all-values 结果。清单无效或缺失时，模块状态报 `MODULE_SCOPE_UNKNOWN`，不会退化成“无缺口”。

`completeness_note` 的取值：`MODULE_SCOPE_UNKNOWN` / `MODULE_FULL_INCOMPLETE` / `MODULE_FULL_COMPLETE`。

**范围达标不等于模块完成。** 只选 JOIN 并覆盖达标时，`coverage_by_strategy.pairwise` 为 `ACHIEVED`、`generation_progress.strategy_complete` 为 `true`，但 `module_scope.coverage` 仍是 `NOT_ACHIEVED`，`missing` 列出 filter / aggregate / subquery / sort_limit，`completeness_note` 保持 `MODULE_FULL_INCOMPLETE`。只有必测能力全部可用 **且** 必测范围内每个功能都有达标的覆盖结果，才给 `MODULE_FULL_COMPLETE`。

## 4. 正式验收的传播

`AcceptanceService.post_verify` 原先只看 `package_integrity`，包完整就返回 `PASS`，即使单独生成的 `final-acceptance` 是 `HOLD`。已改为：

- 包完整 **且** 正式结论不是 `HOLD` → `PASS`
- 包完整但正式结论为 `HOLD` → `BLOCKED`，并把 `formal_final.blockers` 的 code 传播到任务阻塞原因
- 包不完整 → `FAIL`（即使正式结论同时为 `HOLD` 也报 `FAIL`：包自身的哈希都对不上，不能降级成“等人处理”）

因此“验证步骤执行过”与“交付通过”不再是同一件事：`HOLD` 的任务不会进入 `COMPLETED`。

## 5. JOIN 基线快照

```powershell
xgtest baseline inspect --feature join `
  --runtime-profile artifacts/runtime-profile-v15.json `
  --output artifacts/baseline/query.join.json
```

| 项 | 值 |
|---|---|
| commit | `32c6cf2` |
| contract_set_id | `663374ea…6f7dba6` |
| model / template | `query.join` v2 / `query.join.default` v4 |
| runtime profile | `5375e270…bfba597`（v15） |
| profile 绑定的数据库版本 / build 时间 | `BETA-Beta` / `2026-10-08 12:11:05` |
| 候选 | 22 条：**reusable 22、stale 0**、promoted 0、missing_evidence 0 |

盘点结论基于本地制品可验证的部分：制品存在性、SHA-256、Contract Set、Runtime Profile、模型/模板版本。两条必须说明的限制：

- **变异证据不在默认目录**：5 条候选的变异证据位于 `artifacts/mutation-runs`，而 CLI 默认写 `artifacts/mutations`。哈希与 Contract Set 仍然匹配，因此判为 reusable，但报告标注 `MUTATION_EVIDENCE_STORE_NON_DEFAULT`。证据本身不记录存储根目录，这是追溯缺口，建议后续把存储根写入证据。
- **build 对照**：数据库版本和 build 时间来自 v15 的 `identity.target`。22 条 JOIN 候选的试跑制品记录与 v15 一致。这是本地制品对照。新测试库的 build 为 `2026-11-02 12:11:06 BETA-Beta`，需要为该库单独采集 Runtime Profile 后重跑。

以下三项本地无法验证，`unverifiable_without_live_db` 会显式列出：双跑行值与行数、数据库 build 的重新探测、变异结果的重新执行。

### 5.1 复核补充：Filter 基线（同一命令 `--feature filter`）

阶段一只固定 JOIN，复核时顺带盘了 Filter，结果是 **88 条候选：44 reusable、44 stale**，stale 全部为 `TEMPLATE_VERSION_STALE`，原因是这批候选由 filter 模板 v1 生成，而当前模板为 v2（`query.filter.default`/v2）。这不是本次改动引入的：模板版本号未变，44 条 v2 候选仍可复用。Filter 的重新生成属于阶段五范围，此处只记录事实，不做结论。

## 6. 冻结包与当前基线的差异

`acceptance/query-generation-mvp/trial-run-index.json` 是历史冻结包。当前验收回归验证了它与当前候选和证据不匹配时会被拒绝。

| 项 | 冻结包 | 当前 |
|---|---|---|
| contract_set_id | `f7589aab…ca172680` | `663374ea…6f7dba6` |
| runtime profile | `15f80cc0…d05a7ea`（v14） | `5375e270…bfba597`（v15） |
| 数据库 build | `BETA-11679_11665`（2026-05-18 12:11） | `BETA-Beta`（2026-10-08 12:11:05，v15） |
| 候选数 | 21 | 22 |

由此产生 `TRIAL:INDEX_CONTRACT_SET_STALE`、`TRIAL:INDEX_RUNTIME_PROFILE_STALE`、`TRIAL:CANDIDATE_MISSING_FROM_INDEX`（`QUERY.JOIN.72A63D70`）、`MUTATION_INDEX_INVALID`、`COVERAGE_SUMMARY_STALE`。

重建冻结包需要为真实 Xugu 目标采集匹配的 Runtime Profile，再执行双跑和变异验证。正式交付仍需对新冻结包完成复核签名与晋升后回归。

## 7. 阶段一状态

| 工作包 | 状态 |
|---|---|
| 能力清单与校验 | 完成（含 CLI、单测） |
| Mission 范围接入清单 | 完成（五分类、策略分离、模块状态） |
| 正式验收传播 `HOLD` | 完成（含单测） |
| JOIN 基线：描述符与前端构建 | 完成，`npm run build` 修复两处 TS 错误后通过 |
| JOIN 基线：候选盘点 | 完成，22/22 本地可复用 |
| JOIN 基线：重跑与重新冻结 | 待为已连通的新 Xugu 目标采集匹配的 Runtime Profile，并重跑双跑与变异验证 |
