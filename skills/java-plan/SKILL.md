---
name: java-plan
description: Java 标准变更编码前按需确认方案，或在用户明确要求方案时比较真实可行的路径
---

只讨论时按需求给方案，不写文件、不建任务。判级不清查 java-12-pipeline。常规改动直接实现和验证。

需要方案时读 java-08-workflow，结合 00-architect-stance 比较真实路径。说明实际调用链、复用位置、影响范围、接口、数据、风险、验收与回滚。配置和产物分别按 java-10、11 核对。确认后由 backend-flow 执行，不为简单任务额外设审批。
