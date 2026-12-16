# rule-hub 接口文档

命令入口为 `bin/rulehub`，插件环境可用 `python3 "${CLAUDE_PLUGIN_ROOT}/bin/rulehub"`。默认在本地检查。外部模型复核会启动独立命令，需要用户对本次材料外发明确授权。

配置文件默认在 `~/.config/rulehub/config.json`，可用 `RULEHUB_CONFIG` 指定其他位置。规则源按 `--source`、`RULEHUB_SOURCE`、配置 `source` 的先后顺序选择。已指定的目录不可用时停止，避免误用其他副本。都未指定时依次查找 iCloud 文稿、本机文稿、桌面的“规则体系”目录。

配置 `source` 为独立工作副本时，可同时设置只读对照目录 `upstream` 和已核对的 `upstream_digest`。摘要按排序后的 `.mdc` 相对路径及文件内容计算 SHA-256。上游变化或无法读取时，`check` 返回 1，`doctor` 告警，`sync` 提醒后仍使用本机规则源。核对差异后再人工合并、更新基线。工具不自动回写上游。用 `--source` 或 `RULEHUB_SOURCE` 临时指定目录时不比较该上游。

## 通用参数

| 参数 | 说明 |
|---|---|
| `--source DIR` | 临时指定规则源，优先于环境变量和配置 |
| `--home DIR` | 用户主目录，默认 `~`，测试时指向临时目录 |
| `--target T` | `claude`、`codex`、`cursor`，可重复；默认三个都做（cursor 在用户目录写规则粘贴稿与复核员，项目规则需加 `--project`） |
| `--project DIR` | Cursor 目标的项目目录，规则写入 `DIR/.cursor/rules/` |

## 命令

### `rulehub sync`
生成并写入目标。附加参数：`--dry-run` 只报告不写。`--force` 会跳过规则数骤降和部分手改保护，使用前须核对准确范围；`--quiet` 只输出错误；`--hook` 给钩子用，失败时输出 `systemMessage` 提示用户且退出码恒为 0。某个目标写不进去（例如 `~/.codex` 指向未挂载的固态）只影响该目标，其余目标照常写入，最后以退出码 2 报告。

Codex 在 `.rulehub-manifest.json` 中单独保存 `AGENTS.md#rulehub` 的受管区摘要，区块外内容不参与核验。首次升级先用新版工具对未变的原规则源同步一次补齐摘要，再修改规则源。当前内容与目标一致时可重新登记。手改或来源无法确认时先合并差异。`--hook` 不能与强制覆盖一起使用。

### `rulehub check`
重新渲染并与磁盘比对，校验结构和常驻体积。包含 Codex 目标时，还检查 `~/.agents/skills` 中是否存在与生成技能同名的 `SKILL.md`，即使正文相同也报告。不会自动删除或合并。无问题退出码 0。另行核对实际加载的覆盖入口与 Hook 事件。

### `rulehub lint`
检查规则源。若存在 `00-总纲与清单/rule-manifest.json`，其中 `alwaysApply` 必须与所有常驻规则的文件名列表一致，忽略顺序，重复或缺失均报错。`--dups` 追加跨规则重复行报告。`--fix` 原地规范化格式，不改常驻清单。

### `rulehub list`
输出 `类别<TAB>id<TAB>globs`。

### `rulehub quality [--changed] [--checkstyle-report XML] FILE...`

仅读取明确列出的 UTF-8 源文件。函数、方法和构造器从声明第一行到结束行计数，含内部空行、注释和结束括号，不计前置注解、文档或装饰器。60 行允许，超长返回 1。解析失败、缺少必需的解析器、指定的报告不可用或格式不支持返回 2。仅有复核提示时返回 0，仍需逐项读代码。

`--changed` 使用 Git HEAD 与当前文件对比，覆盖暂存和未暂存变更。同仓库按最多 256 条路径一组批量读取，嵌套仓库分开处理。新文件全检，纯删除按删除位置判断。Python 函数末尾删行结合缩进判断，避免漏掉已变动的旧长函数。未动函数只作比对样本。其他人对同一文件的未提交修改也可能计入。没有可用的 HEAD 时可去掉该参数检查整份文件。

| 语言 | 解析与复核范围 |
|---|---|
| Python | AST，检查函数长度、结构、相同实现、改名后的相似实现、私有转发链和常见循环数据库调用。内层函数独立计算结构。 |
| Java | 词法扫描常见声明、构造器、record、块 Lambda 和字段表达式 Lambda。提示常见 Controller 直接读写数据库、服务层反向调用、循环和部分 forEach、Stream 回调中的逐条读写。复杂注解、匿名类、别名和特殊语法需人工核对。写后 Hook 仍按整个文件提示长度。 |
| JS、JSX、TS、TSX、MJS、CJS、MTS、CTS | 使用 TypeScript 语法树计算函数、方法、构造器和箭头函数的行数、分支与嵌套。不执行源码、不加载项目配置、不做类型检查。 |

类超过 300 行或函数超过 5 个形参时复核职责和参数语义。Python 方法扣除 self 或 cls。Java 与 Python 的同一入口调用多段单次使用的短私有方法时，提示检查编号步骤和零碎拆分。具备独立含义或事务边界的短方法可保留。10 个分支或 4 层嵌套开始提示。按语言统计条件、循环、异常分支等结构，不等同于圈复杂度。先考虑提前返回、去重和清晰的分支命名。不要以拆碎函数消除提示。常见三条以上语句的实现会比较参数和局部变量改名后的结构，保留成员、调用名和常量，不能证明业务等价。

前端检查可使用 Node 和独立安装的 TypeScript。只安装到个人工具目录，不改变项目依赖。也可用 `RULEHUB_TYPESCRIPT` 指定受信任的 `lib/typescript.js` 绝对路径。不自动加载被检查项目中的依赖。

```sh
npm install --prefix "$HOME/.local/share/rulehub/frontend" --ignore-scripts --no-audit --no-fund --save-exact typescript@5.9.3
rulehub quality --changed src/Order.tsx
```

Java 优先使用本项目生成的 Checkstyle XML 报告。指定报告时，时间不得早于对应源码，文件绝对路径须覆盖所有指定 Java 文件。只读 UTF-8、无实体声明、最多 16 MiB 的 XML。仅显示规则名和行号。时间戳不能证明构建来源，须另核对实际构建及退出码。`--changed` 下报告提示按改动行筛选。无项目配置时可在隔离环境用[参考配置](../config/checkstyle.xml)评估命名和魔法值，不自动写入工程。

```sh
rulehub quality --changed --checkstyle-report build/reports/checkstyle/main.xml src/main/java/Order.java
```

### `rulehub preflight --staged REPO`

传入 Git 仓库根目录。先核对暂存清单是否只包含已授权文件。命令使用该仓库默认索引，按同一份差异的对象号读取源码，不混入尚未暂存的修改。先扫描所有暂存新增行，命中敏感项时只报告序号、行号和类别。再检查支持的新增和修改源码，超长或保密命中返回 1。仅有复核提示返回 0，仍须核实。空暂存、冲突、链接、子模块、二进制、无法解析或缺少所需解析器返回 2，须单独处理。

仅删除、仅改文件权限或不支持的语言可能没有可检查的函数。请按项目要求另验。此命令不会替代测试、检查未暂存内容、创建提交或发起网络请求。提交前若重新暂存，需要重跑。

### `rulehub privacy --staged REPO` 或 `rulehub privacy --stdin`

在本机扫描指定仓库暂存区相对 HEAD 的新增行，或读取标准输入。输出序号、行号和类别，最多展示 30 项，不回显内容或路径。暂存序号按 Git 禁用重命名检测后新增、修改和类型变化的文件顺序编号。工作区未暂存内容不参与。只处理已授权的输入，不传原文到命令行参数或日志。

检查常见令牌、口令、部分命令行参数、私有 IPv4、邮箱、手机号、疑似证件号和用户目录。占位符与示例仍需核对。未发现返回 0，发现需复核项返回 1，二进制、无法读取、空输入或没有新增行返回 2。仅删除的提交需人工核对。不会自动监听终端、读取命令历史或代替发布前人工检查。

### `rulehub add FILE --when W [--id ID] [--manual M] [--apply]`

继承下方导入的类别、路径和描述参数。触发条件可来自文件头。使用小写字母、数字和短横线的标识。默认预览，无写入和同步。追加 `--apply` 同步写分册、`extensions`、常驻列表和执行方式登记。默认人工复核。拒绝覆盖、目录越界、空正文、相同正文、技能重名、超预算和疑似凭证。语义相似或相互矛盾的规则仍需人判断。

### `rulehub audit`

只读运行生成物检查、执行方式核对和重复段落提示。存在 V4 时核对摘要、分册和路由。macOS 主仓库额外调用本地编译器重新比较完整入口。已知部分覆盖单列，运行时启用情况需查客户端。

### `rulehub git-check --repo DIR --personal OWNER/REPO --branch NAME --commit SHA [--published]`

调用者须先核实归属和授权。仅在指定仓库执行只读 Git 命令，联网查询 GitHub 分支。可在本机配置 `work_roots` 路径数组排除工作范围。要求工作区干净，检查当前提交、上游和唯一拉取推送地址。默认校验单个待推提交的父提交和远端一致，检查差异格式，再读取这两个提交间的精确对象复核保密与代码质量。推送后加 `--published` 要求完整提交号一致。命令不推送，不能代替内容、身份、测试和授权审查。

### `rulehub import FILE`
把普通文档转成规则源 `.mdc`，默认放到规则源的 `06-导入/`，默认类别 ondemand（不占常驻上下文）。支持 `.md`、`.mdc`、`.txt`、`.markdown`、`.cursorrules`（`CLAUDE.md`、`AGENTS.md` 也走 `.md`），二进制文档不支持。已有 frontmatter 的沿用其中的 description、globs、alwaysApply、when。

| 参数 | 说明 |
|---|---|
| `--kind always\|scoped\|ondemand` | 指定类别；常驻规则会进每轮上下文，慎用 |
| `--globs G` | 适用文件，给了且未指定 kind 时视为 scoped；scoped 必须有 |
| `--id ID` | 规则 id，默认取文件名（中文名则用内容哈希） |
| `--description D`、`--when W` | 覆盖描述与触发说明 |
| `--dir D` | 规则源下的子目录，默认 `06-导入` |
| `--force` | 覆盖同名文件 |

`import` 保留直接写入行为，可加 `--dry-run` 预检。导入后运行 `rulehub sync` 才会生成到各工具。id 与现有规则重复、结果无效时拒绝并回滚。

### `rulehub stats`
按类别列出每条规则的正文字节数，用来判断常驻规则是否过重。

### `rulehub doctor`
一键体检，每行 `[ok]`、`[warn]`、`[fail]`、`[info]`：规则源与 iCloud 占位文件、各目标是否可写（含悬空链接）、生成物是否漂移、`AGENTS.md` 体积、常驻规则体积、上次同步结果、插件是否安装、`settings.json` 是否残留重复 hook、本机有无 Codex 与 Cursor 命令行。有 `fail` 时退出码 1。

### `rulehub enforcement`
读取规则源里的 `enforcers.json`（`{规则id: {"hooks": [...], "manual": "原因", "gap": "能机检但未做"}}`），把规则分为机器执行、靠自觉（已登记原因）、未登记三类，并列出已知缺口和已过期的登记。`--strict` 在有未登记或过期项时退出码 1。原则：能用机器判断的规则必须有执行者，做不到的要写明原因。

### `rulehub violations [--days N]`
汇总违规与拦截记录（`~/.local/share/rulehub/violations.jsonl`，默认最近 30 天）：按规则、按来源统计，并指出两类候选——「靠自觉却被闸门或复核抓到」的规则应升级为机器检查，「有机器执行者却长期从未触发」的规则可考虑精简。记录里不含凭证和文件内容，只有拦截类型的简短说明。

### `rulehub export OUT [--extra FILE ...]`
导出本地规则副本，仅导出 `.mdc`、`.json` 和 `.md`。从本机配置的 `export_renames` 对象读取原词到通用名的映射。导出时仅接受空项目列表或已转换为 `**/example-project` 的项目根目录，其他项目映射需先在本地脱敏。用与密钥守卫相同的规则扫描，任何文件扫到凭证就拒绝，只报文件、行号和类型，不输出任何值。先全部通过检查再写入，失败不动已有目录。OUT 由本工具独占，目录非空且没有 `.exported-by-rulehub` 标记时拒绝覆盖。`--extra` 可重复，带上规则源之外的文件（`.mdc`、`.json`、`.md`、`.txt`），放在 `OUT/extra/` 下，同样通用化和扫描，重名或不支持的类型报错。本机规则源和附加文件原文都不会被修改。导出不包含外发或发布授权。

### `rulehub experiment start|stop|verdict|report`：规则试运行
- `start RULE`：规则开始试运行，写入 `~/.config/rulehub/config.json` 的 `experimental`（保留其他配置）。试运行的规则所有钩子只记日志（带 `trial` 标记），不拦截、不提醒；同一文件里其他规则不受影响。规则 id 不存在或已在试运行时报错。
- `stop RULE`：转正，恢复拦截。
- `verdict RULE upheld|rejected [--note 理由]`：记录你对复核或闸门意见的裁决，属实记 `upheld`，不属实记 `rejected`。裁决也写入违规日志（来源 `verdict`），不算触发次数。
- `report [--days N]`：按规则列出触发、采纳、驳回、待裁决、精度。待裁决 = 复核员与证据闸门提出的意见数减去已记录的裁决数，用来发现没人裁决的意见。试运行规则只统计开始之后的记录，并给建议：触发 ≥ 10 且裁决 ≥ 5 且精度 ≥ 80% 为「可转正」，裁决 ≥ 5 且精度 < 50% 为「建议下线或改写」，其余「继续观察」。正式规则只列数字不给建议。

闭环三处：复核与证据闸门的拦截文本末尾附记录裁决的命令；报告显示待裁决数；会话开始时（路由钩子）若有试运行规则可转正或建议下线，提示一次，24 小时内不重复，时间戳存 `~/.cache/rulehub/experiment_notice`，没有可决定的不打扰。

涉及密钥的 `security-confidentiality` 也可以试运行，但试运行期间该规则的拦截全部失效，仅在用户明确要求时使用。

### `rulehub task <动作>`

在 Maven 或 Gradle 工程内运行，可用 `--project DIR` 指定项目。文档和状态存入 `devdocs_root/<项目>/<时间-任务名>/`，默认目录为 `~/DevDocs`，可用 `RULEHUB_DEVDOCS` 覆盖配置。活动任务按工程真实路径区分，同名工程互相隔离。

判级和验证以 `java-12-pipeline` 为准。极简微调不建任务，默认只编译。小型按 `prd → tests → impl → final` 推进。标准级先确认真实可行方案，再按 `prd → api → tests → impl → final` 推进。没有接口时注明“不适用”。只读分析不建任务。

| 动作 | 行为 |
|---|---|
| `new --name N --level 小\|标准 --reason R` | 写明判级理由，生成模板。同一工程不能同时开启两个普通任务 |
| `skip --reason R` | 用户明确要求直接做时记录脱敏原因。仅本项目本会话有效，最长一小时，保留验证要求 |
| `end-skip` | 提前结束本会话的跳过授权，不能终止普通任务 |
| `status` | 查看当前任务、下一阶段、产物问题或本会话跳过的到期时间 |
| `red --cmd C` | 执行测试，失败才记录。须确认失败源于目标行为缺失 |
| `green --cmd C` | 本工程独立 Maven 或 Gradle 全套命令。先使旧证据失效，再核验工程、源码、退出状态和有效用例。缺少控制台汇总时检查本轮标准 JUnit XML。失败、跳过、超时或无有效用例需重跑 |
| `escalate --reason R` | 小型升标准，保留原文、补足模板并从需求复核 |
| `reopen STAGE` | 重开已通过的阶段，撤销该阶段和后续结论。文件清单使用项目相对路径 |
| `review <阶段> --local-verdict pass\|fail --note "<脱敏依据>"` | 独立只读复核后记录真实结论。不得在未评审时代签 |
| `review <阶段> --allow-external` | 仅在用户明确同意本次阶段材料外发时使用，与本地结论互斥 |
| `advance <阶段>` | 检查产物、红绿记录和评审状态。推进到 `final` 后结束任务 |

跳过授权的会话标识优先取 `--session-id`，否则依次取 `RULEHUB_SESSION_ID`、`CODEX_THREAD_ID`、`CLAUDE_CODE_SESSION_ID`。命令与 Hook 的 `session_id` 应一致，记录只存标识摘要。缺失标识时不允许跳过。工作结束立即执行 `end-skip`。旧版无会话摘要的记录保留且不再生效。不能跳过在途普通任务，新普通任务会取代旧授权，完成后旧授权也不恢复。

阶段复核默认不外发。启用评审时，若未记录本地结论且没有本次外发授权，`review` 返回错误。外部阶段评审按需使用脱敏并限长的任务文档、红绿退出码、登记的相对文件名和前序评审结论。无需发送整库差异、原始测试输出或命令。代码与测试失败原因仍在本地复核。`hooks.stage_review` 显式关闭时，未提供本地结论可记为 `skipped`，这是跳过记录，不得宣称已独立评审。

在 `prd.md` 中依模板填写，小型 4 节、标准 8 节。标准另填 `api.md`，保留接口清单、新增与修改文件清单、事务与并发、错误码与异常。涉及接口时写清路径、方法、参数、校验、响应、状态码、鉴权和幂等。无接口时，在“接口清单”中单独写一行 `不适用，本次仅调整查询条件` 等真实原因，保留文件清单和其他章节。`test-plan.md` 覆盖正常、边界、异常，标准还需覆盖权限、并发、幂等、数据一致性、安全和性能。不适用项写明原因。

### `rulehub package OUT [--dry-run | --check]`

从唯一 `.mdc` 规则源生成可分发安装包，输出目录必须在规则源目录之外：

```text
OUT/
  Mac/{codex,Claude,cursor}/
  Windows/{codex,Claude,cursor}/
```

各工具子目录按原生结构保存文件，并带 `INSTALL.md`；Codex 提供可合并的 `AGENTS.rulehub.md` 受管区块，Cursor 同时提供项目规则和用户规则粘贴稿。平台目录中的规则内容来自同一规则源，安装路径说明按 macOS/Windows 区分。规则源之外手工维护的适配文件不会自动包含。

| 参数 | 说明 |
|---|---|
| `OUT` | 安装包根目录；非空且没有 `.rulehub-package.json` 所有权标记时拒绝覆盖 |
| `--dry-run` | 不写入，只报告预计生成文件数 |
| `--check` | 只比较输出文件与当前规则源，漂移或缺失时退出码为 1 |

重新运行会更新由本工具管理的整个安装包目录；不要在该目录存放个人文件或手改生成内容。源规则不会被改动。

### `rulehub history` 与 `rulehub restore SNAPSHOT --yes`
每次实际同步前在 `~/.local/share/rulehub/snapshots/` 保存变化过的规则和受管元数据。快照包含分册、已有清单、执行方式、使用说明和兼容粘贴稿。恢复前验证摘要、格式和清单，保存当前状态，成功后再轮换。按规则源真实路径的摘要分别轮换，每个源常规保留最近 30 份。跨源恢复新格式快照会被拒绝。受保护或无法核实的快照可能暂时超过上限。旧版仅含分册的快照保留现有元数据，冲突时停止。恢复后还需核对差异并同步。

### `rulehub launchd print|install|uninstall`
后台自动 `sync`：监听规则源目录及其所有子目录的变化（WatchPaths，间隔至少 10 秒），并每 10 分钟定时跑一次作为兜底（目录监听感知不到子目录里文件的原地编辑），加载时也跑一次。日志在 `~/.local/share/rulehub/launchd.log`。`print` 只输出 plist；`install` 写入 `~/Library/LaunchAgents/com.rulehub.sync.plist` 并加载，是常驻后台配置，必须由用户在终端主动执行；`uninstall` 卸载。launcher 路径取自运行 `install` 的那份 `bin/rulehub`，建议从源码目录执行以免插件升级后路径失效。**限制（实测）**：规则源在 iCloud Drive、桌面、文稿等受 macOS 隐私保护的位置时，后台任务读不到文件，同步会失败。只有规则源放在不受保护的目录（如 `~/项目` 下），或给 `/usr/bin/python3` 授予完全磁盘访问权限（系统安全设置，需用户自己操作）时才可用。装好后用 `doctor` 和日志确认。

## 退出码

| 码 | 含义 |
|---|---|
| 0 | 成功 |
| 1 | 检查发现问题、评审未通过或不可用，具体取决于子命令 |
| 2 | 规则源缺失或无效、护栏触发、参数错误、缺少授权或阶段前置条件等 |

## Hook 开关

配置文件的 `hooks` 对象按名称控制检查，如 `{"hooks": {"rule_router": false}}`。未显式关闭时保留检查，实际运行还取决于客户端注册、信任和事件匹配。开启检查不授予外发权限。

- `rule_router` 提供按需加载提示，不能扩大用户授权。
- `secret_guard` 检查写入内容，固定格式凭证会被拒绝，疑似明文口令会触发询问。部分配置、占位符及例外有不同处理，须另做人工保密检查。
- `java_guard` 检查 Java 和 Mapper 代码，按条件询问测试文件或新建配置文件。配置 `java_scope` 后，`java_guard` 和 `stop_gate` 按真实路径限定范围。
- `stage_gate` 检查开发阶段，`stage_review` 控制阶段评审。`stop_gate` 关联构建证据，`evidence_gate` 核对交付声明，`rule_review` 单独控制结束时的模型复核。
- `reviewers` 可配置各平台复核模型。模型选择、复核启用和外发授权分别判断。

## 规则源格式

`.mdc` 文件，LF 换行，开头为 frontmatter：

```
---
description: 一行描述
globs: **/*.java,**/*.{xml,yml}   # 可选，逗号分隔，支持花括号
alwaysApply: false                # true 或 false
when: 何时使用的补充说明           # 可选，只追加到技能描述，Cursor 忽略
---
正文
```

规则 id 为文件名去掉 `.mdc`，全局唯一。

## 阶段检查与构建证据

`stage_gate` 检查 Maven、Gradle 工程的 Java 和 Mapper XML 写入。无任务时，同一工程同一会话写第二个不同源文件、一次补丁写多个源文件，或首个文件中识别到接口映射、事务注解、Mapper SQL 等明显变更，都会触发拦截。未匹配到这些特征也要按实际风险分级。

- 小型在需求阶段通过后可写测试，标准需先通过接口阶段。通过测试阶段后才能写实现。标准任务还须遵守文件清单。
- 有效的会话跳过仅放行相应阶段检查。直接写入受保护的状态、红绿记录和评审文件仍会被拒绝。
- DevDocs 不可用时阶段检查放行并记录。未挂载的工具、未匹配的操作和直接使用 Shell 写文件不受该写前检查保证。

`stop_gate` 核对本轮修改过 Java 或 Mapper XML 的各个工程。最后一次修改后，每个工程都要有对应的成功构建结果。建议在目标工程单独执行 `mvn compile`、`gradle build` 或项目等效命令。工具结果缺失、构建失败、修改前的构建和其他工程的成功记录均不算通过。识别到构建成功仍要按任务等级核对完整测试。

## 证据检查与独立复核

结束时，`evidence_gate` 只对可识别并成功的本轮编辑做本地质量提示。路径须位于本轮工作目录内且是支持的常规源码文件，遵守 `quality_scope` 与 Java 的 `java_scope`。Git 文件按当前差异检查，其他文件全检。最多展示五条，客户端是否展示取决于事件支持。不会扫描其他暂存文件。Shell 间接写入、客户端未记录或已经提交的改动需要通过交付检查另验。试运行只记录脱敏的事件类别。

`evidence_gate` 先在本地核对交付声明与本轮可识别的工具调用、修改和测试命令。检查覆盖范围取决于客户端事件格式。无法识别、超时或未触发都不能作为复核通过的依据。

结束时外部复核默认不发送材料。只有用户明确同意本轮发送脱敏后的提问、工具操作与部分输出、回答草稿，才可为该轮设置 `RULEHUB_REVIEW_TURN`。必须启用相关检查，且事件中的非空 `turn_id` 与变量完全匹配。不得持久设置、沿用其他轮次标识或用阶段授权代替。若没有可核对的轮次标识，改用本地独立复核。

生成的复核员定义可按授权使用。主代理负责核对意见和证据。配置、文件或插件存在不代表客户端已执行检查。

## 同步状态

每次 `sync` 把结果写入 `~/.config/rulehub/state.json`。上次失败时，规则路由钩子在之后每一轮都提示一次，直到下次同步成功。

## 生效时机

Claude Code 在会话启动时读取规则，而 SessionStart 钩子跑在读取之后，所以启动时同步出的变化要到**下一个会话**才生效。插件因此在 SessionEnd 也同步一次，会话期间改了规则源，结束时就生成好，下个会话直接生效。需要立刻生效时手动 `rulehub sync` 并重开会话。

## 生成物

| 目标 | 路径 | 说明 |
|---|---|---|
| claude | `~/.claude/rules/rs-<id>.md`、`~/.claude/skills/rs-<id>/SKILL.md` | 清单 `~/.claude/.rulehub-manifest.json` |
| codex | `~/.codex/skills/rs-<id>/SKILL.md`、`~/.codex/AGENTS.md` 中 `<!-- rulehub:begin -->` 到 `<!-- rulehub:end -->` 区块 | 清单 `~/.codex/.rulehub-manifest.json` |
| cursor | `<project>/.cursor/rules/rs-<id>.mdc`（frontmatter 不加引号；带 globs 的规则不写 description；Codex 技能描述截到 500 字符）、`~/.cursor/rulehub/user-rules-paste.txt` | 粘贴稿用于 Cursor 设置里的 User Rules；清单在 `.cursor/.rulehub-manifest.json` |

每个生成文件带 `rulehub:generated` 标记，勿手改。
