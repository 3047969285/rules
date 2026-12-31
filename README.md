# rule-hub

一份规则源生成 Codex、Claude Code 和 Cursor 的规则文件。主目录提供同步、检查、离线打包、Java 流程和本地复核工具。macOS 版 Codex 可以另用 `codex-profile/` 启用 V4 分层入口。

## 从哪里开始

| 你想做什么 | 建议入口 | 重点检查 |
| --- | --- | --- |
| 先了解工作方式 | [架构说明](docs/Architecture.md) | 规则源如何生成各客户端文件 |
| 在自己的机器上试用 | [在临时目录验收](#在临时目录验收) | 保持 `--home` 指向临时目录，先同步，再核对生成结果 |
| 接入脚本或排查命令 | [命令与格式](docs/API.md) | 参数、输出及失败条件 |
| 调整 macOS 上 Codex 的分层入口 | [codex-profile](codex-profile/) | 区分检查、启用、验收与恢复脚本 |
| 修改一条规则 | [维护规则原文](#维护规则原文) | 找到负责该行为的源文件，改完后重新生成并验证 |

检查通过后，选一个真实任务在目标客户端开新会话，观察规则是否加载、是否改变了预期行为。只检查生成文件无法判断对话中的实际效果。

常驻分册保存通用要求，专业分册只写差异。模型结合当前对话选用分册，入口钩子核对同步状态、完整性和会话版本。普通请求无需填提示词模板。改规则先查[索引](rules-source/00-总纲与清单/00-rule-index.mdc)，只在负责这项行为的分册改原文。同步、打包和审计共用客户端生成逻辑。

## 写出容易维护的代码

按职责和可测性决定拆分。默认超过 60 行只提示，项目明确规定上限时用 `--max-function-lines N`。只用一次的一两行简单逻辑直接留在调用处。主流程按业务顺序组织，优先复用语义相同的公共实现，避免为行数制造转发函数。架构优先选择成熟稳定、满足实际性能要求的方案。详见[代码规范](rules-source/02-安全与执行/craft-excellence.mdc)。

简单逻辑直接写。只有实际差异需要独立变化，才按需查[架构与设计模式](rules-source/03-架构与技术说明/00-architect-stance.mdc)。例如移动速度用参数，移动算法可替换，攻击和移动各自组合。

相同功能优先复用组件和默认参数，只为有意义的差异设置覆盖。非 Java 只改文案、注释或排版时核对实际效果。低风险参数看默认值、覆盖和边界，影响明确的单模块低风险小修跑定向测试和相关回归。涉及公共实现、兼容、权限、数据行为或范围不清时跑已有全套。Java 按第 12 分册判级。

[连续对话](docs/PRD.md#连续对话验收)由常驻的 [prompt-optimize](rules-source/00-总纲与清单/prompt-optimize.mdc) 处理。补充、纠正、取消按对象生效，无需额外口令或建任务。

前端新建、改版、还原与评审按需读取[界面验收分册](rules-source/03-架构与技术说明/frontend-ui.mdc)。配套[前端设计技能](skills/frontend-design/SKILL.md)提供八类场景、控件交互与浏览器复验方法。独立安装时将整个 skills/frontend-design 目录复制到 Codex 技能目录，保留 references。规则同步仅管理 rs- 分册。纯文案和仅后端任务不触发。

游戏创作、续做和体验评审按需读取[游戏创作与试玩](rules-source/03-架构与技术说明/game-design.mdc)。修改从指定版本或最接近目标的可用成果出发。允许大改，保留已经做好的部分。三维修改按[建模与复验](skills/game-reference-modeling/SKILL.md)在相同视角比较参考、起点和结果。见[体验验收情境](docs/PRD.md#游戏创作的体验验收)。

用 `rulehub --version` 查看工具版本。4.20.0 移除按回复措辞拦截和逐条裁决。结束时仍核对实际源码与 Java 构建。4.21.0 对应插件 0.10.7。同次写入共用配置，写后按需加载检查。默认原地更新，不生成备份。常规开发直接实现和验证，不按文件数建任务。结束时风格问题只提示，提交检查仍严格执行。变更同步程序或受管路径后更新插件版本，刷新已安装的客户端并复验。

低风险且有相关用例的单模块小改可以选用 `rulehub task new --level 小 --brief --name 名称 --reason 理由`。登记验证结果并完成一次本地终审即可。接口、SQL 行为、事务、跨模块等仍走标准流程。见[命令说明](docs/API.md)。

升级 Codex V4 请在同步规则源后运行 `codex-profile/升级到V4.command`。它先在隔离环境验收候选版本，再部署并检查本机入口。最后核对客户端本地路由和各项检查的信任状态。

修复前先确定受影响的入口，保留能复现旧问题的反例和应通过的对照。本工具发布前在候选版本上运行全套测试，并从入口验证完整操作。遇到未支持的测试输出、缺少客户端或无法实测的环境，单独说明验证范围。

- `rulehub quality [--changed] [--reuse-root DIR] FILE...` 检查 Java、Python 和已配置解析器的 JS、TS 系列文件。`--changed` 只看指定文件相对 Git HEAD 的改动。Java 结构检查使用独立 JDK 17+，可通过 `RULEHUB_JAVA` 指定 java 绝对路径。原项目仍用既有 JDK。超长函数和明确的单次短函数返回失败。分支、嵌套、相似实现、转发链和数据访问提示供人复核。参见[能力范围和接入方式](docs/API.md)。
- `rulehub preflight --staged .` 在仓库根目录核对实际暂存版本，先检查保密，再核对支持的源码。推送前 `git-check` 会按待推提交号重新检查。命令不会提交或推送。
- `rulehub privacy --staged .` 本地扫描暂存新增行。`--stdin` 从标准输入读取待检查的文本。仅显示位置和类型，不记录内容。
- `rulehub add FILE --id ID --when 触发条件` 预览重复条款、常驻占用和三端文件变动数。已有分册优先补充原文。见[维护规则](rules-source/00-总纲与清单/rule-maintenance.mdc)和[架构与验收](docs/Architecture.md)。
- `rulehub audit` 检查入口、分册、生成物、已安装的独立能力及执行方式。测试、信任及真实运行证据分开核对。

## 在临时目录验收

在仓库根目录执行以下命令。临时目录内的规则和模拟用户目录均可在验收后移除。

```sh
sandbox="$(mktemp -d)"
python3 -B -m unittest discover -s tests
python3 -B bin/rulehub --source rules-source --home "$sandbox" sync
python3 -B bin/rulehub --source rules-source --home "$sandbox" check
python3 -B bin/rulehub --source rules-source package "$sandbox/packages"
python3 -B bin/rulehub --source rules-source package "$sandbox/packages" --check
```

macOS 安装 Codex CLI 后，可以继续在上面的临时目录中验证 V4。验收脚本检查新装、升级、恢复、规则漂移和 Codex 实际组装的提示内容。

```sh
CODEX_HOME="$sandbox/.codex" /usr/bin/python3 -B codex-profile/profile.py deploy
CODEX_HOME="$sandbox/.codex" ./codex-profile/验收Codex规则.command
```

## 使用与升级

用 [交付对照](docs/API.md#规则效果对照) 比较真实任务的首次交付和最终结果。同一任务首次交付退步时单独提示复核，保留最终验收结论。

- 先阅读 [需求说明](docs/PRD.md) 和 [命令与格式](docs/API.md)。配置个人规则源后运行 `rulehub sync --dry-run`，核对范围再执行 `rulehub sync` 和 `rulehub check`。Claude Code 可先用 `claude plugin marketplace add <本目录>` 注册，再执行 `claude plugin install rule-hub@rule-hub`。
- 会话同步、入口异常提示、Java 检查、密钥检查、阶段检查、编译与源码质量检查由客户端按事件触发。验证客户端启用、信任和匹配情况后再判断实际覆盖范围。默认本地复核，外部复核需要单次明确授权。
- macOS Codex V4 保留个人前后文。更新本地 Hook 后在设置中审查 Local Codex routing v4 的 UserPromptSubmit 与 SessionStart。启用后，旧会话在下次提交或恢复时刷新。同版去重。原生入口正在加载时只提示核对版本，下一轮仍缺失就补发全文。压缩和分叉后直接补发。客户端未触发事件时无法自动送达。用 `codex-profile/检查Codex规则.command` 核对文件和发送记录。参见[会话入口检查](docs/API.md#会话入口检查)。切回原入口用 `codex-profile/恢复原始规则.command`。
- `rulehub package <输出目录>` 生成 Mac、Windows 两个平台各三套规则包。输出目录须在规则源之外，支持 `--check` 和 `--dry-run`。Windows 个人仓库另有 PowerShell 同步入口。
- 个人非工作项目通过规定验证和保密检查后，按用户授权只推送本次变更，核对远端后再清理已确认被替代的旧件。工作项目不自动推送。此约定用于任务交付，不会遍历或发布其他仓库。

### 首轮上下文

Codex 将 Java 分册收在一个入口下，沿相对路径按需读取，各册仍单独校验。已核对完整常驻入口时跳过重复补发。验证受管入口和可选环境块，证据不全时保留补发。

本机运行 `python3 -B codex-profile/context_audit.py` 可抽查与当前入口一致的桌面首轮记录。只输出样本数、全文重复次数、实记输入中位数及各可识别片段的字节中位数。缺少记录时不推断效果。字节数不能直接折算账单。改动前后按同类任务比较输入、首次交付与最终验收，另查专项能力和旧会话续接。

日常复核用 `rulehub quality --changed 文件`。长度默认提示。项目指定硬上限时，质量检查、暂存预检与推送前核验均传 `--max-function-lines N`。

## 维护规则原文

`rules-source/` 是公开分发副本。维护者先修改本机规则源，再从仓库根目录运行 `rulehub export rules-source --extra ~/.claude/rules/personal-rules.md --extra ~/.claude/rule-system/USER-RULES-NO-FIGHT-PASTE.txt`。项目别名只在本机 `export_renames` 配置。发布前还需人工检查项目材料、个人信息和提交范围。
