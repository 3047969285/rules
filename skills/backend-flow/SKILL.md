---
name: backend-flow
description: Java、Spring 或 MyBatis 变更涉及高风险、需要阶段记录或已有任务时使用
---

普通改动直接实现和验证，无需执行以下命令。判级不清查 java-12-pipeline。标准任务有未决取舍再查 java-plan。

## 命令入口

使用 `rulehub`、仓库内的 `python3 bin/rulehub` 或 `python3 "${CLAUDE_PLUGIN_ROOT}/bin/rulehub"`。在对应工程运行。低风险且需要记录时可在 new 加 --brief，用 green 登记相关用例，本地独立 review final 加 --advance。以下命令前缀为 `rulehub task`。

| 操作 | 命令 |
|---|---|
| 创建和查看 | `new --name "<任务名>" --level 小 --reason "<判级理由>"`，标准改用 `--level 标准`。用 `status` 查当前阶段和缺项 |
| 需求和接口 | prd 对应 prd.md，标准任务的 api 对应 api.md。无接口写不适用及原因 |
| 测试与实现 | tests 填写 test-plan.md 并用 `red --cmd "<测试命令>"`。impl 用 `green --cmd "<全套测试命令>"`。final 对照需求和证据终审 |
| 阶段复核 | 独立只读复核后 `review <阶段> --local-verdict pass --note "<脱敏依据>"`，未通过用 `fail`，通过后单独 advance 或在 review 加 --advance。仅本阶段材料获明确外发授权时可用 `--allow-external`，保留本地源码检查 |
| 变更与豁免 | 风险升级用 `escalate --reason <脱敏理由>`，材料变更用 `reopen <受影响阶段>`。仅用户明确豁免阶段时用 `skip --reason <脱敏理由> --session-id <会话标识>`，限本工程本会话一小时内，结束立即 `end-skip`。不覆盖既有任务、授权与验证要求 |
