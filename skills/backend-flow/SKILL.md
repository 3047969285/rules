---
name: backend-flow
description: 实际变更 Java、Spring 或 MyBatis 工程时使用，按风险判级，管理阶段产物、独立评审和验证
---

先读 `java-12-pipeline` 全文，判级、测试与阶段顺序以该分册为准。只读分析不建任务、不写文件。路由提示和文件扩展名不授予修改权限。命令入口为 `rulehub`，也可在仓库根目录用 `python3 bin/rulehub`，或在已设置插件目录的环境用 `python3 "${CLAUDE_PLUGIN_ROOT}/bin/rulehub"`。

## 判级与授权

说明等级和理由，范围变化时重新判断。按产品需求说明书、接口文档、测试组织工作，无接口标明“不适用”。

- **标准**涉及接口、数据库或 SQL 行为、事务、并发、跨模块或外部对接，单文件也适用。先用 `java-plan` 确认方案，依次推进 `prd → api → tests → impl → final`。
- **极简**仅限单文件微调，不碰数据且无标准风险。简短说明后直接改，默认只执行 `mvn compile` 或等效构建，不建任务，不新增测试或过程文件。
- **小型**为其余单模块改动，命令行等级用 `小`。依次推进 `prd → tests → impl → final`。

用户明确要求直接做且需要跳过阶段时，用 `rulehub task skip --reason "<脱敏原因>"`，结束后立即 `rulehub task end-skip`。两次命令使用同一项目和会话，必要时加 `--project <项目目录>` 与 `--session-id <当前会话标识>`。跳过最长一小时，不能覆盖普通任务，不能免除判级、保密和验证。

## 代码质量

先查同类入口和公共模块的真实调用方，核对权限、事务、错误和空值后复用。单一职责、最多 60 行、不得拆碎或压行的口径见 `craft-excellence`。具备工具时用 `rulehub quality --changed 文件...` 检查改动函数、嵌套、相似实现、跨层访问和循环查询，非 Git 工程去掉 `--changed`，通读调用链判断复用、语义和性能。小型任务出现标准风险后，确认方案并执行 `rulehub task escalate --reason 原因`。已通过的文档变化时用 `rulehub task reopen 阶段`，从该阶段重新复核。

## 建立与推进任务

在对应工程执行 `rulehub task new --name "<任务名>" --level 标准 --reason "<判级理由>"`。小型将等级换为 `小`。过程文档存入 DevDocs，必要的回归测试放入工程。按授权与依赖分工，不强制并行。

| 阶段 | 交付与验证 |
|---|---|
| prd | 填写 `prd.md`，只追问无法核实且改变结果的问题 |
| api | 标准任务填写 `api.md`，列出最小文件清单、事务和异常行为。无接口说明不适用及原因 |
| tests | 填写 `test-plan.md`，小型覆盖正常、边界、异常，标准另覆盖权限、并发、幂等、数据一致性、安全、性能。用 `rulehub task red --cmd "<测试命令>"` 确认因目标行为缺失而失败 |
| impl | 实现后在相应工程执行 `rulehub task green --cmd "<全套测试命令>"`，单独核对最后一次改动后的编译结果 |
| final | 对照需求、差异、测试记录和兼容性做终审，修复后重新验证 |

每阶段先独立只读复核，再用 `rulehub task review <阶段> --local-verdict pass --note "<脱敏依据>"` 记录真实通过结论。未通过时用 `fail`，修复后重新复核。禁止代签或把跳过评审说成通过。仅在用户对本阶段的材料外发明确授权后，才可改用 `rulehub task review <阶段> --allow-external`。逐次核对材料范围，外部评审不替代本地源码检查。

通过后执行 `rulehub task advance <阶段>`。若受阻，按 `rulehub task status` 补齐缺项。完成后汇报实际改动、验证结果和未验证范围。
