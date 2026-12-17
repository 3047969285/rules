---
name: backend-flow
description: 实际变更 Java、Spring 或 MyBatis 工程时使用，按风险判级，管理阶段产物、独立评审和验证
---

先读 java-12-pipeline 全文，由该分册判级和确定阶段。只读不写文件、不建任务。标准方案查 java-plan。按对应客户端读取 rs-java-* 技能或原始 .mdc，质量标准见 craft-excellence。

## 命令入口

使用 `rulehub`、仓库内的 `python3 bin/rulehub` 或 `python3 "${CLAUDE_PLUGIN_ROOT}/bin/rulehub"`。在对应工程运行。极简不建任务。第 12 分册允许的低风险小型任务在 new 加 --brief，用 green 登记相关用例，本地独立 review final 加 --advance。其他任务按需使用下表，前缀为 `rulehub task`。

| 操作 | 命令 |
|---|---|
| 创建和查看 | `new --name "<任务名>" --level 小 --reason "<判级理由>"`，标准改用 `--level 标准`。用 `status` 查当前阶段和缺项 |
| 需求和接口 | prd 对应 prd.md，标准任务的 api 对应 api.md。无接口写不适用及原因 |
| 测试与实现 | tests 填写 test-plan.md 并用 `red --cmd "<测试命令>"`。impl 用 `green --cmd "<全套测试命令>"`。final 对照需求和证据终审 |
| 阶段复核 | 独立只读复核后 `review <阶段> --local-verdict pass --note "<脱敏依据>"`，未通过用 `fail`，通过后单独 advance 或在 review 加 --advance。仅本阶段材料获明确外发授权时可用 `--allow-external`，保留本地源码检查 |
| 变更与豁免 | `escalate`、`reopen`、`skip` 和 `end-skip` 按第 12 分册执行，必要时传 `--project <项目目录>` 和 `--session-id <当前会话标识>` |
