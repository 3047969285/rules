## Java 变更
仅实际修改 Java、Spring、MyBatis 工程时适用，单凭 XML、YAML 后缀不触发。先读 rs-java-12-pipeline，按该分册判级并说明理由。个人分册的流程冲突以 12 为准，代码规范和实际检查照常执行。
- 标准风险优先判定，即使只改一个文件也要检查接口、数据库、事务、并发、跨模块和外部对接。标准变更按 08-workflow 确认方案，只比较真实可行的选项。
- 极简改动默认仅编译，调参可加跑相关已有用例。小型和标准允许必要测试，先红再绿、跑全套并做阶段独立复核，过程文档进 DevDocs。复核默认在本地进行，不代签、不自动外发。
- 明确要求直接做时只跳过本项目本次任务的流程，按 12 记录脱敏原因并在结束时关闭豁免，保留验证。范围变化重新判级。按改动读 01-arch、02-controller-service、03-mapper-xml、04-naming-constants、05-code-style、06-error-log-security。改方法必读 07-javadoc，配置查 10-config-boundary，产物查 11-artifact-boundary。按 09-checklist 交付，核实最后改动后对应工程编译成功。
