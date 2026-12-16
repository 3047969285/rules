---
name: rule-hub
description: 维护或排查跨平台规则、执行检查、同步规则、诊断来源冲突和生成物漂移时使用
---

先核对 `rs-00-rule-index` 和当前入口。新增、合并、修改或停用长期规则先查 `rs-rule-maintenance`。只读排查不改文件。修改时编辑选定的 `.mdc` 规则源，生成物交给工具维护。命令可用 `rulehub`、仓库根目录的 `python3 bin/rulehub` 或插件环境中的 `python3 "${CLAUDE_PLUGIN_ROOT}/bin/rulehub"`。

1. 用 `doctor` 确认来源和环境。优先级为 `--source`、`RULEHUB_SOURCE`、配置 `source`，未指定时依次查 iCloud 文稿、本机文稿、桌面的“规则体系”。配置独立工作副本时，核对 `upstream` 和 `upstream_digest`，有变化先比较合并，不自动回写上游或刷新基线。
2. 用 `lint --dups` 检查格式、引用、重复行与常驻清单，用 `list` 查看分类。仅经授权才用 `lint --fix` 规范格式。`enforcement --strict` 检查执行者登记，实际触发情况需要另验。
3. 用 `check` 检查生成物及 Codex 重名技能。重名时核对 `~/.agents/skills` 与 `~/.codex/skills` 的来源、差异和所有权，保留备份，不自动删除。另查 `AGENTS.override.md`、项目入口、Hook 注册、信任状态和实际事件。
4. 先 `sync --dry-run` 核对改动，授权后执行 `sync` 并复跑 `check`。Cursor 项目规则使用 `--target cursor --project <项目目录> sync`。同步失败时按目标核对是否部分写入。受管区手改需先合并。旧版首次升级在改源前同步一次，补齐受管区摘要。
5. 跨平台分发使用 `package <输出目录>` 生成 Mac 与 Windows 的 Codex、Claude、Cursor 六套包。输出放在规则源外，用 `--dry-run` 预览或 `--check` 比对。未明确授权不得外发或发布。

新增规则优先合并相同语义。独立分册先用 `add FILE --id ID --when 触发条件 --manual 验收依据` 预检，核对后追加 `--apply`。给出正例、反例和必要的失败用例。V4 同步后复核 `profile.py review` 与候选内容，再更新基线并部署，运行 `audit`。详细步骤见仓库 `docs/Architecture.md`。

排查规则是否生效时，区分生成文件、当前客户端实际加载、Hook 实际运行三项证据。默认在本地复核。阶段外发须用户逐次明确授权后使用 `--allow-external`。结束时外部复核还要求本轮非空 `turn_id` 与 `RULEHUB_REVIEW_TURN` 完全一致。
