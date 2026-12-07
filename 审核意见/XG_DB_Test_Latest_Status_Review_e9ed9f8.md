# XG DB Test 最新提交审核：e9ed9f8

## 1. 当前基线

- 仓库：`xunyuxingkong/allone`
- 分支：`codex/join-model-v2`
- HEAD：`e9ed9f89acc9d118d2ba2d5959f56dc9804f8750`
- 提交：`feat: improve query MVP mission and evidence workflow`
- 父提交：`7a576bf1797a8e340fb943e2ab29256a7031da77`
- Commit：unsigned
- Branch Protection：OFF
- Required Status Checks：OFF
- GitHub Commit Status：0
- GitHub Workflow Runs：0

本次约 +2936 / -184，已经开始真正落地 Product Ready Roadmap 中的 Candidate Scope、StrategyCompletionEvidence、Multi-feature Mission、Human Signer passphrase、Final Report 自包含等能力。

## 2. 总体结论

上一轮几个关键项基本已经修复：

```text
Trial Verifier candidate_scope_ids      → 已修
Human Signer 默认无口令                 → 已修
Strategy Completion 松散 dict           → 已模型化
Final Report 缺 Candidate Scope         → 已修
Multi-feature Mission                    → 第一版已实现
```

但本轮发现新的真实 E2E P0：

> AI Application DB Worker 仍固定使用默认 JOIN Scope。Filter / Aggregate / Subquery / SortLimit Job 虽然上层 Scope 正确，真正执行 candidate.mutation / candidate.trial 时 Worker 仍会去 JOIN Candidate Root 和 JOIN Model。

另外还有两个高优先级 Product Truth 问题：候选技术复核报告与远端 Candidate 状态不一致；多个模板和 Mutation 算法已改，但版本号仍保持 v1。

因此当前还不能宣布 `Internal Tester Ready v1`。

## 3. 已解决：Trial Verifier 已支持 Job Candidate Scope

`verify_trial_artifact_index()` 新增 `candidate_ids`，Acceptance Package Verify 会把当前 Manifest 的 Candidate Set 传给 Trial Verifier。CLI 也新增 `--scope-file / --candidate-ids`。未指定 Candidate IDs 时仍保留旧的 whole-feature verifier 行为。

这修复了“其他 Job 遗留 review Candidate 污染当前验收”的问题。

## 4. 已解决：Human Signer 恢复 passphrase

`initialize_local_signer(..., passphrase=None)` 默认不再传 `ssh-keygen -N ""`，由 ssh-keygen 正常交互要求口令；测试显式传 `passphrase=""` 才生成无口令测试 Key。

这恢复了：

```text
AI 不签名
Human 持有私钥 + passphrase
Core 验签
```

的真实治理边界。

## 5. 已解决：Strategy Completion 正式模型化

新增 `StrategyCompletionEvidence`，包含：

```text
schema_version
candidate_scope_ids
generated_cases_valid
regression_pass
no_blocking_failure
budget_or_no_gap
smoke_complete
regression_result_identity
coverage_snapshot
budget
completion_reason
completed_at
completion_hash
```

并验证 Candidate Scope 不重复和 Completion Hash。`TestJob.strategy_completion` 不再是松散 dict。

## 6. 已解决：Final Report 自包含

`final-report.json` 现在写入：

```text
candidate_scope_ids
strategy_completion
```

最终报告可以说明 Job 实际拥有哪批 Candidate，以及策略为何完成。

## 7. 重大进展：Multi-feature Mission 第一版完成

新增 `MissionChildJob`，产品结构变成：

```text
Parent Mission
├── JOIN Child Job
├── Filter Child Job
├── Aggregate Child Job
├── Subquery Child Job
└── SortLimit Child Job
```

每个 Child Job 仍保持 `1 Job = 1 Feature`，Parent Mission 聚合 Feature State、Coverage、Candidate/Case/SQL/Failure、Approval、AI Findings，并支持 `retry_feature()`。

前端也已恢复多选 Feature checkbox。这个架构方向正确。

## 8. P0：Real DB Worker 仍固定在 JOIN Scope

Application Service 中 `ServiceContext` 会根据 Job Feature 正确解析不同 Scope。

但 `DatabaseExecutor.execute()` 写给 Worker 的 request 只有：

```text
operation
case_id
profile
directory
```

没有 feature/model_id/scope_id。

`db_worker.execute()` 一开始却固定：

```python
scope = resolve_scope()
```

也就是默认 JOIN Scope。

Candidate 操作随后：

```text
path = scope.candidate_root / case_id.yaml
model = scope.load_model(root)
```

因此：

```text
Filter Child Job
→ Application Context = filter
→ candidate.trial / mutation
→ Worker = JOIN Scope
→ candidates/query/join/QUERY.FILTER.xxx.yaml
→ 失败
```

Aggregate/Subquery/SortLimit 同理。

当前实际能力应准确表述为：

```text
Mission 创建             ✓
Child Job 创建           ✓
Coverage / Product View  ✓
Candidate Generation     ✓
Static Validation        ✓
Mutation / Trial         ✗（Non-JOIN Real Worker Scope）
```

### 修复建议

Worker Request 显式绑定可信 Feature Identity：

```text
model_id / scope_id
```

Worker 必须验证：

```text
Job Feature
Request Model/Scope
Case ID Prefix
Candidate Provenance
Model ID
```

一致，再执行 Trial/Mutation。

优先级：**P0 Real E2E Blocker**。

## 9. P0：Candidate 技术复核报告与远端状态冲突

新增技术复核文档声明：

```text
131 candidates
121 review
10 draft
Filter: 44 review / 0 draft
```

并称 121 条已具备真实双跑、Raw Rows、Mutation、Build/Hash/Profile 一致性证据。

但当前远端 e9ed9f8 中至少：

```text
QUERY.FILTER.109D2ED9
QUERY.FILTER.23880389
```

仍明确是 `status: draft`。

所以该 Markdown 至少与当前 Remote Tree 不完全一致。最可能是审核基于本地 Working Tree/Artifacts，但对应 Candidate 状态没有完整提交。

### 建议

技术复核必须绑定：

```text
repo_commit
source_state_id
candidate_manifest_hash
candidate sha list
runtime_profile_id
contract_set_id
artifact manifest
script version/hash
```

最好生成 `candidate-review-index.json`，Markdown 只做说明，不做 Truth。

优先级：**P0 Product/Evidence Truth**。

## 10. P0/P1：模板语义已改，但 Template Version 仍为 v1

本次实际改变了：

```text
Filter：Date arithmetic / conversion / NULL 3VL
Subquery：correlated/un-correlated EXISTS/ANY/ALL/NULL
SortLimit：默认 NULL ordering
```

但 Plugin 仍是：

```text
filter template_version = 1
subquery template_version = 1
sort_limit template_version = 1
```

Candidate ID 又依赖 Template ID + Version。于是同一 Assignment 在模板实现变化后仍得到同一 ID，却可能生成不同 SQL/Expected，已有 Candidate 会触发 `CANDIDATE_ID_CONTENT_CONFLICT`，更严重的是 provenance 中同一个 v1 实际代表两套语义。

### 建议

凡 SQL Rendering / Expected Rows / Comparison Semantics 变化：

```text
Template Version +1
```

建议本次受影响模板升级 v2，并重新生成/重验受影响 Candidate。

## 11. P0/P1：Mutation 算法变化但 Spec Version 仍为 v1

本次修改了 Filter mutation applicability 和 Subquery `flip_in_negation` 实现，但 `MutationSpec(..., "1", ...)` 未升级。

Mutation Evidence 本来就记录 `spec_versions`，如果代码算法变了却不升版本，版本字段失去治理意义。

建议：

```text
Filter replace_lt_with_le → v2
Subquery flip_in_negation → v2
```

让旧 Evidence 自动 stale 并真实重跑。

## 12. P1：Multi-feature Mission 缺针对性测试

本次 Mission Service 新增大量语义：

```text
多 Feature Child Job 创建
Parent State 聚合
Feature Retry
Feature Summary
Approval Aggregation
AI Summary Aggregation
```

但当前 `test_product_missions.py` 仍以单 Feature 测试为主，没有覆盖这套新状态机。

建议新增：

```text
test_multi_feature_mission_creates_one_child_per_feature
test_children_share_mission_id_and_keep_feature_scope
test_parent_state_aggregation
test_parent_completed_only_when_all_latest_children_complete
test_retry_creates_next_attempt
test_old_attempt_cannot_resume_after_superseded
test_second_parent_mission_still_blocked
test_feature_summary_aggregates_case_sql_failure_counts
```

## 13. P1：Retry 需要 Superseded Attempt 语义

当前 retry 后 Parent 只把新 Attempt 作为 latest，但旧 Attempt 本身没有 `SUPERSEDED / superseded_by`。

而 JobController 对同一 mission_id 的 mutable slot 会放行，所以理论上 attempt 2 创建后，attempt 1 仍可能再次 resume/execute。两个同 Feature Job 共用同一个 Candidate Root，会重新产生交叉污染风险。

建议 retry 时把旧 Attempt 标为 terminal superseded，或者拒绝 non-latest Attempt 的 resume/execute。

## 14. P1：Multi-feature Approval 仍混合“聚合状态 + 单 Child 证据”

Mission 已聚合每个 Feature 的 `approval_status`，但 Mission-level approval_review 的 manifest_id、plan_hash、candidate_count、coverage、trial/mutation 详细证据仍来自某一个 Child Job，然后只覆盖 aggregate status/reason。

这会让用户误以为一个 Child Manifest 是整个 Mission 的审批包。

建议 Multi-feature 时返回：

```text
approval_reviews_by_feature
```

当前不必做 Parent Approval Bundle，先按 Feature 展示最诚实。

## 15. Test Content 有真实进展，但 Active Library 仍未完成

新增复核文档报告本地状态：

```text
JOIN          21 review
Filter        44 review
Aggregate     17 review + 10 draft blocked
Subquery      27 review
Sort/Limit    12 review
Total         121 review + 10 draft
```

且报告声称 121 条真实 Trial 双跑 PASS，Mutation 18 KILLED / 103 NOT_APPLICABLE。

这是明显进步，但 Human Review / Signed Approval / Promotion / Post Regression / Final Acceptance 仍未完成。

报告自己也写明当前正式 `cases/query` 只有 30 条；即使 121 全部晋升，也只有 151 条，仍低于路线图最低 180 Active Cases，还至少差 29 条完整过门禁的非重复用例。

## 16. Aggregate 还有 10 条真实阻塞

### 7 条 NUMERIC 精度/Driver Mapping

当前 Xugu/driver 对 NUMERIC 返回 Python float，出现大整数精度损失。不能放宽 Runtime Profile。

需要产品决策：

```text
A. 只验证精确值 → CAST 为 VARCHAR，失去 native NUMERIC type 证明
B. 同时验证 native NUMERIC → 先解决 Decimal 精确映射
```

### 3 条 NULL Aggregate E17091

需要确认 E17091 是服务端 Error、Warning，还是 Driver 把 Warning 映射成异常。在语义未确认前保持 Draft 是正确的。

## 17. CI 仍未建立

当前：

```text
Branch Protection = OFF
Required Checks = OFF
Commit unsigned
Statuses = 0
Workflow Runs = 0
```

这次接近 3000 行改动且引入 Multi-feature Orchestrator，没有远端独立 CI Gate，风险已经明显高于前几版。

## 18. 当前成熟度

| 维度 | 当前 |
|---|---:|
| Deterministic Core | 9.0 |
| Evidence / Acceptance | 9.2 |
| Candidate Ownership | 8.8 |
| Strategy Completion | 9.0 |
| Human Approval | 8.7 |
| Product Mission Layer | 8.8 |
| Multi-feature Orchestration | 7.5 |
| Test Content | 7.5 |
| Active Case Library | 5.5 |
| Failure / Report UX | 6.0 |
| AI Exploratory Loop | 5.5 |
| Real Multi-feature AI E2E | 4.5 |
| CI / Team Reliability | 3.5 |

技术 Product MVP：约 **93~95%**。

真正面向测试人员长期使用：约 **76~80%**。

## 19. 下一提交优先级

```text
P0-1  DB Worker Feature Scope 真正贯通
P0-2  Template / Mutation Version bump
P0-3  从 clean SHA 重建 Candidate Review Index
P1-1  Multi-feature Mission 状态机测试
P1-2  Retry Supersede
P1-3  Approval Evidence 按 Feature 展示
P1-4  Aggregate 10 条语义决策
P1-5  Human Review / Sign / Promotion
P1-6  Active Library 补到 ≥180
P1-7  Real Xugu 五 Feature Standard Mission E2E
```

## 20. 推荐执行顺序

```text
DB Worker feature scope
↓
Template / Mutation version bump
↓
重跑受影响 Candidate static/mutation/trial
↓
从 clean SHA 重建 Candidate Review Index
↓
Multi-feature Mission framework tests
↓
Retry supersede
↓
Human Review
↓
Local Operator Sign
↓
Promotion
↓
Post Regression / Acceptance
↓
Active Cases ≥180
↓
真实五 Feature Standard Mission E2E
```

在这条链跑通前，不建议继续加 Window、CTE、Set Operation、Multi-Agent 或 Remote ArtifactStore。

## 21. 最终判断

`e9ed9f8` 是一笔非常关键的产品化提交。Parent Mission + 单 Feature Child Job 的方向正确，Candidate Scope / Strategy Completion / Signer Safety 也明显成熟。

当前最大的现实问题已经变成：**Product Layer 已经支持五 Feature，但 Real DB Worker Candidate Execution 仍停留在 JOIN 默认 Scope。**

下一步应该停止继续扩 UI，先把 Feature Identity 从 Mission → Job → Application → Worker → Candidate/Model 全链路贯穿。这个 P0 修掉，再修版本化和 Review Truth，项目才真正进入 Real Multi-feature Product E2E 阶段。
