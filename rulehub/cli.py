"""命令行入口"""
import argparse
import json
import os
import sys

from . import targets as T, preflight, privacy, quality, release, review_run, __version__
from . import audit, files as managed, enforcers, experiment, export, history, launchd, package, status, task
from .config import TRIAL_TTL, backups_enabled, config, read_violations, reviewers, trial_rules
from .importer import ImportFailed, RuleDraft, plan_import
from .model import ALWAYS_BUDGET, always_bytes, duplicate_lines, fix_source, load_rules

CANDIDATES = [
    "~/Library/Mobile Documents/com~apple~CloudDocs/Documents/规则体系",
    "~/Documents/规则体系",
    "~/Desktop/规则体系",
]


class Fatal(Exception):
    pass


def resolve_source(arg):
    explicit = arg or os.environ.get("RULEHUB_SOURCE") or config().get("source")
    if explicit and not isinstance(explicit, str):
        raise Fatal("规则源路径必须是字符串")
    candidates = [explicit] if explicit else CANDIDATES
    for cand in candidates:
        if os.path.isdir(os.path.expanduser(cand)):
            return os.path.expanduser(cand)
    raise Fatal("找不到规则源目录 已有规则保持不变")


def upstream_warning(args):
    """本机已指定独立工作副本时，提示合并上游变化，绝不回写上游。"""
    settings = config()
    upstream = settings.get("upstream")
    if args.source or os.environ.get("RULEHUB_SOURCE") or not settings.get("source") or not upstream:
        return ""
    try:
        path = os.path.expanduser(upstream)
        if os.path.isdir(path) and history.digest(path) == settings.get("upstream_digest"):
            return ""
    except (OSError, TypeError):
        pass
    return "上游规则有变化或无法读取，请与本机规则源核对后再更新基线。"


def load(args, src=None):
    try:
        rules, issues = load_rules(src or resolve_source(args.source))
    except OSError as e:
        raise Fatal(f"读取规则源失败(无权限或 iCloud 文件未下载; 后台任务读 iCloud 需要完全磁盘访问权限): {e}")
    errors = [i for i in issues if i[0] == "error"]
    if errors:
        raise Fatal("规则源有错误 先修复:\n  " + "\n  ".join(f"{f}: {m}" for _, f, m in errors))
    if not rules:
        raise Fatal("规则源里没有任何规则 已有规则保持不变")
    return rules, issues


def plan(args, rules):
    """每个目标渲染成 [(根目录, 文件表)] 以及 Codex 区块"""
    home = os.path.expanduser(args.home)
    out, block = [], None
    models = reviewers()
    for target in dict.fromkeys(args.target or ("claude", "codex", "cursor")):
        root = os.path.join(home, "." + target)
        out.append((root, T.user_files(target, rules, models)))
        if target == "codex":
            block = (os.path.join(root, "AGENTS.md"), T.agents_block(rules))
        elif target == "cursor" and args.project:
            out.append((os.path.join(os.path.expanduser(args.project), ".cursor"), T.render_cursor(rules, user_rules=args.cursor_user_rules)))
    return out, block


def cmd_sync(args):
    if args.hook and args.force:
        raise Fatal("自动同步不能强制覆盖手动修改")
    src = resolve_source(args.source)
    original = None if args.dry_run else history.collect(src)
    warning = upstream_warning(args)
    stamp = ""
    if args.hook and not (args.dry_run or args.target or args.project or warning):
        try:
            stamp = status.signature(args.home, src, original, reviewers())
        except (T.GuardError, managed.Conflict, OSError, ValueError):
            stamp = ""
        previous = status.last(args.home)
        if stamp and isinstance(previous, dict) and previous.get("ok") and previous.get("signature") == stamp:
            return 0
    rules, _ = load(args, src)
    if warning:
        if args.hook:
            print(json.dumps({"systemMessage": warning}, ensure_ascii=False))
        else:
            print(warning, file=sys.stderr)
    roots, block = plan(args, rules)
    prepared, failed, completed = [], [], []
    errors = (OSError, ValueError, managed.Conflict, T.GuardError)
    for root, rendered in roots:
        entry = block[1] if block and root == os.path.dirname(block[0]) else None
        try:
            prepared.append((root, T.prepare(root, rendered, args.force, entry)))
        except errors as exc:
            failed.append(f"{os.path.basename(root)}: {exc}")
    if not args.dry_run and prepared:
        if backups_enabled():
            history.snapshot(src, args.home, expected=original)
        elif history.collect(src) != original:
            raise managed.Conflict("预检期间规则源已改变，请重新核对后再试")
    for root, changes in prepared:
        try:
            rep = T.publish(changes, args.dry_run)
        except errors as exc:
            failed.append(f"{os.path.basename(root)}: {exc}")
            continue
        if rep["written"] or rep["removed"] or rep["agents"]:
            stamp = ""
        completed.append(os.path.basename(root))
        if not args.quiet:
            print(f"{root}: 写入 {len(rep['written'])} 删除 {len(rep['removed'])} 未变 {rep['unchanged']}")
            if block and root == os.path.dirname(block[0]):
                print(f"{block[0]}: {'已更新' if rep['agents'] else '未变'}")
    if failed:
        raise Fatal("部分目标写入失败，其他已通过目标 " + ("、".join(completed) or "无") + "\n  " + "\n  ".join(failed))
    if always_bytes(rules) > ALWAYS_BUDGET:
        print(f"警告: 常驻规则正文 {always_bytes(rules)} 字节 超过硬上限 {ALWAYS_BUDGET} 过长会稀释遵守率 check 与 doctor 会失败", file=sys.stderr)
    if not args.dry_run:
        # 只缓存本轮已验证且未变动的输入，写入后的新目标须复核一次。
        status.record(args.home, True, signature=stamp)
    return 0


def cmd_check(args):
    source = resolve_source(args.source)
    rules, issues = load(args, source)
    roots, block = plan(args, rules)
    problems = []
    for root, files in roots:
        problems.extend(audit.target_issues(root, files, block, args.home))
    warning = upstream_warning(args)
    if warning:
        problems.append(warning)
    problems += [f"{f}: {m}" for lv, f, m in issues if lv == "warn"]
    if always_bytes(rules) > ALWAYS_BUDGET:
        problems.append(f"常驻规则正文 {always_bytes(rules)} 字节 超过硬上限 {ALWAYS_BUDGET} 加一条先删一条")
    for p in problems:
        print(p)
    if args.cmd == "audit":
        for problem in audit.report(args, rules, source, problems):
            problems.append(problem)
            print("需核对", problem)
        for ids in duplicate_lines(rules).values():
            print("重复段落", " / ".join(ids))
    print("通过" if not problems else f"发现 {len(problems)} 个问题")
    return int(bool(problems))


def cmd_lint(args):
    src = resolve_source(args.source)
    if args.fix:
        print(f"已规范化 {fix_source(src)} 个文件")
    rules, issues = load_rules(src)
    for lv, f, m in issues:
        print(f"[{lv}] {f}: {m}")
    if args.dups:
        for line, ids in sorted(duplicate_lines(rules).items(), key=lambda kv: -len(kv[1])):
            print(f"[dup] {' / '.join(ids)}: {line[:60]}")
    return 1 if any(lv == "error" for lv, _, _ in issues) else 0


def cmd_list(args):
    rules, _ = load(args)
    for r in rules:
        print(f"{r.kind}\t{r.id}\t{','.join(r.globs)}")
    return 0


def cmd_import(args):
    add = args.cmd == "add"
    preview = not args.apply if add else args.dry_run
    draft = RuleDraft(args.file, rid=args.id, kind=args.kind, globs=args.globs,
                      description=args.description, when=args.when, manual=args.manual)
    plan = plan_import(resolve_source(args.source), draft, args.dir, strict=add, force=args.force)
    if not preview:
        plan.apply(args.home)
    print(("预检通过，未写入 " if preview else "已导入 ") + str(plan.dest))
    if add or preview:
        print(plan.summary)
    if preview and add:
        print("已校验正文、清单、名称、预算和各端格式。确认后加 --apply 写入规则和登记项。")
    elif not preview:
        print("下一步: rulehub sync --dry-run，核对差异再同步并运行 rulehub audit。V4 入口需复核基线。")
    return 0


def cmd_stats(args):
    rules, _ = load(args)
    for kind in ("always", "scoped", "ondemand"):
        group = sorted((r for r in rules if r.kind == kind), key=lambda r: -len(r.body.encode("utf-8")))
        print(f"== {kind} {len(group)} 条 共 {sum(len(r.body.encode('utf-8')) for r in group)} 字节")
        for r in group:
            print(f"  {len(r.body.encode('utf-8')):>6}  {r.id}")
    return 0


def log_rows(days):
    trials = trial_rules(config(strict=True))
    rows, bad = read_violations(days, trials=trials)
    if bad:
        print(f"触发日志不完整，{bad} 行无法核实。仅汇总可读记录。", file=sys.stderr)
    return rows, trials, 2 if bad else 0


def cmd_violations(args):
    records, _, status_code = log_rows(args.days)
    rows = [r for r in records if not r.get("trial")]
    if len(records) != len(rows):
        print(f"另有 {len(records)-len(rows)} 次试运行记录，未计入正式拦截。")
    if not rows:
        if not records and not status_code:
            print("还没有违规记录")
        return status_code
    try:
        rules, _ = load(args)
        auto, manual, _, _, _ = enforcers.report(rules, enforcers.load(resolve_source(args.source)))
    except Fatal:
        rules, auto, manual = [], {}, {}
    by_rule, by_hook = {}, {}
    for r in rows:
        by_rule[r["rule"]] = by_rule.get(r["rule"], 0) + 1
        by_hook[r["hook"]] = by_hook.get(r["hook"], 0) + 1
    print(f"== 最近 {args.days} 天共 {len(rows)} 次拦截或违规")
    for rule, n in sorted(by_rule.items(), key=lambda kv: -kv[1]):
        print(f"  {n:>4}  {rule}（{'有机器执行者' if rule in auto else '靠自觉'}）")
    print("== 按来源")
    for hook, n in sorted(by_hook.items(), key=lambda kv: -kv[1]):
        print(f"  {n:>4}  {hook}")
    if status_code:
        return status_code
    upgrade = [r for r in by_rule if r in manual]
    if upgrade:
        print("== 靠自觉却被闸门或复核抓到的规则（优先升级为机器检查）: " + "、".join(upgrade))
    quiet = [r.id for r in rules if r.id not in by_rule and r.id in auto]
    if quiet:
        print("== 有机器执行者但这段时间从未触发（若长期如此，结合使用频率考虑精简）: " + "、".join(quiet))
    return 0


def review_task(args, current):
    rec = task.review(current, args.stage, allow_external=args.allow_external, local=args.local_verdict,
                      note=args.note, advance_now=args.advance)
    print(f"{args.stage} 评审: {rec['verdict']}（{rec['model']}）")
    for f in rec["findings"]:
        print(f"- [{f.get('rule', '')}] {f['evidence']}")
    if rec["verdict"] == "unavailable":
        print(f"复核员没有给出有效结果，{rec.get('error') or '无输出'}。请改用本地独立复核或核查评审配置。")
    if args.advance and rec["verdict"] == "pass":
        print(f"已推进到 {args.stage}")
    if rec["verdict"] == "skipped":
        print("未执行复核，阶段保持不变。请独立复核后记录本地结论及依据。")
    return 0 if rec["verdict"] == "pass" else 1


def cmd_task(args):
    proj = task.project_root(os.path.abspath(args.project))
    if args.action != "status" and not proj:
        raise Fatal(f"{os.path.abspath(args.project)} 不在 Maven 或 Gradle 工程里")
    if args.brief and args.action != "new":
        raise Fatal("--brief 仅用于建立小型任务")
    if args.advance and args.action != "review":
        raise Fatal("--advance 仅用于复核后推进")
    if args.action == "new":
        if not args.name or not args.level:
            raise Fatal("task new 需要 --name 和 --level（小 或 标准）以及 --reason")
        path = task.new_task(proj, args.name, args.level, args.reason, brief=args.brief)
        if args.brief:
            print(f"已建小型任务 {path}，实现后用 green 登记相关测试，再独立复核 final")
            return 0
        print(f"已建任务 {path}\n产物模板已生成在该目录（固态，不进项目仓库）。下一步: 写 prd.md，然后 rulehub task review prd")
        return 0
    session_id = args.session_id
    if session_id is None:
        session_id = os.getenv("RULEHUB_SESSION_ID") or os.getenv("CODEX_THREAD_ID") or os.getenv("CLAUDE_CODE_SESSION_ID")
    if args.action == "skip":
        path = task.skip_task(proj, args.reason, session_id)
        print(f"仅本会话临时跳过流水线，最长一小时，用 rulehub task end-skip 提前结束。记录 {path}")
        return 0
    if args.action == "end-skip":
        print(f"已结束当前会话的跳过授权 {task.end_skip(proj, session_id)}")
        return 0
    current = task.active_task(proj, session_id) if proj and task.root_available() else None
    if args.action == "status":
        print("\n".join(task.status_lines(current)) if current else "没有进行中的任务")
        return 0
    if not current:
        raise Fatal("没有进行中的任务，先 rulehub task new")
    if task.load_state(current)["level"] == "跳过":
        raise Fatal("当前会话临时跳过流水线，没有阶段可推进，可直接创建普通任务")
    if args.action in ("reopen", "escalate"):
        nxt = task.reopen(current, args.stage, args.action == "escalate", args.reason)
        print("已保留文档，下一阶段 " + nxt)
        return 0
    if args.action in ("review", "advance") and not args.stage:
        raise Fatal(f"task {args.action} 需要阶段名: prd、api、tests、impl、final")
    if args.action == "review":
        return review_task(args, current)
    if args.action == "advance":
        state = task.advance(current, args.stage)
        print(f"已推进到 {args.stage}" + ("，任务完成" if state["done"] else f"，下一阶段 {task.next_stage(state)}"))
        return 0
    if not args.cmd:
        raise Fatal(f"task {args.action} 需要 --cmd \"<测试命令>\"")
    result = task.record_run(current, args.action, args.cmd, proj)
    if args.action == "green":
        scope = "" if result["full"] else "定向"
        print(f"已记录{scope}绿（退出码 {result['exit']}），通过 {result['totals']['passed']} 项")
    else:
        print(f"已记录红（退出码 {result['exit']}）")
    print(result["tail"][-600:])
    return 0


def cmd_history(args):
    names = history.list_snapshots(args.home)
    print("\n".join(names) if names else "还没有快照")
    return 0


def cmd_restore(args):
    if not args.yes:
        raise Fatal("回滚会替换分册及快照内受管清单和说明。确认请加 --yes")
    try:
        count, safety = history.restore(resolve_source(args.source), args.home, args.snapshot)
    except KeyError:
        raise Fatal(f"没有快照 {args.snapshot} 用 history 查看")
    print(f"已恢复 {count} 个文件。" + (f"原状态已保存到 {safety}。" if safety else "未创建新快照。"))
    print("运行 rulehub sync 同步到客户端")
    return 0


def cmd_doctor(args):
    from . import doctor
    out = doctor.run(args)
    for level, text in out:
        print(f"[{level}] {text}")
    return 1 if any(level == "fail" for level, _ in out) else 0


def cmd_launchd(args):
    launcher = os.path.realpath(sys.argv[0])
    watch = resolve_source(args.source)
    if args.action == "print":
        print(launchd.render(launcher, launchd.watch_dirs(watch)))
    elif args.action == "install":
        print(f"已安装 {launchd.install(args.home, launcher, watch)}\n每 10 分钟及规则源目录变化时自动同步 卸载用 launchd uninstall")
    else:
        print(f"已卸载 {launchd.uninstall(args.home)}")
    return 0


def cmd_enforcement(args):
    src = resolve_source(args.source)
    rules, _ = load(args)
    auto, manual, missing, gaps, stale = enforcers.report(rules, enforcers.load(src))
    print(f"== 机器执行 {len(auto)} 条（登记项，非运行证明）")
    for rid, e in auto.items():
        print(f"  {rid}: " + "；".join(e["hooks"]) + (f"（其余靠自觉: {e['manual']}）" if e.get("manual") else ""))
    print(f"== 靠自觉 {len(manual)} 条（已登记原因）")
    for rid, why in manual.items():
        print(f"  {rid}: {why}")
    print(f"== 未登记 {len(missing)} 条" + ("（先判断能否机检 再登记到 enforcers.json）" if missing else ""))
    for rid in missing:
        print(f"  {rid}")
    if gaps:
        print(f"== 已知缺口 {len(gaps)} 条（能机检但还没做）")
        for rid, why in gaps.items():
            print(f"  {rid}: {why}")
    for rid in stale:
        print(f"[warn] enforcers.json 里的 {rid} 已没有对应规则")
    return 1 if args.strict and (missing or stale) else 0


def cmd_experiment(args):
    if args.action == "compare":
        if not args.rule:
            raise experiment.ExperimentError("需要本地配对评测 JSON 路径")
        with open(args.rule, encoding="utf-8") as f:
            ok, report = experiment.comparison_report(review_run.parse_evidence(f.read()))
        print(report)
        return 0 if ok else 1
    if args.action == "report":
        rows, trials, status_code = log_rows(args.days)
        stats = experiment.report(rows, trials)
        if not stats and not status_code:
            print("还没有记录，也没有规则在试运行")
        if stats:
            print(f"== 最近 {args.days} 天，正式与试运行分开统计")
            for (state, rule), count in sorted(stats.items()):
                print(f"  {state}  {rule}  触发 {count}")
        return status_code
    elif not args.rule:
        raise experiment.ExperimentError("需要指定规则 id")
    elif args.action == "start":
        experiment.start(args.rule, {r.id for r in load(args)[0]})
        print(f"{args.rule} 开始试运行，相关检查只记日志，{TRIAL_TTL // 60} 分钟后自动恢复")
    else:
        experiment.stop(args.rule)
        print(f"{args.rule} 已结束试运行，恢复正常检查")
    return 0


def cmd_export(args):
    count = export.export(resolve_source(args.source), os.path.expanduser(args.out), args.extra)
    print(f"已导出 {count} 个文件到 {args.out}（项目名已通用化，已扫描凭证）")
    return 0


def cmd_package(args):
    rules, _ = load(args)
    src = resolve_source(args.source)
    out = os.path.abspath(os.path.expanduser(args.out))
    files = package.build_files(rules, reviewers())
    if args.check:
        problems = package.check(out, files)
        for problem in problems:
            print(problem)
        print("通过" if not problems else f"发现 {len(problems)} 个问题")
        return 1 if problems else 0
    report = package.generate(src, out, files, args.dry_run)
    print(f"{'将生成' if args.dry_run else '已生成'} {report['written']} 个文件，{report['unchanged']} 个未变: {out}")
    return 0


def register_checks(sub):
    reader = sub.add_parser("quality", help="只读检查函数长度、结构与复用线索")
    reader.add_argument("files", nargs="+")
    reader.add_argument("--changed", action="store_true", help="仅检查所列文件相对 Git HEAD 改动的函数，新文件全检")
    reader.add_argument("--reuse-root", metavar="DIR", help="只读对照同一 Git 工程目录的 Java 或 Python 实现")
    reader.add_argument("--checkstyle-report", metavar="XML", help="读取本次 Java 检查报告，仅提示")
    reader.add_argument("--review-length", action="store_true", help=argparse.SUPPRESS)
    reader.set_defaults(fn=quality.command)
    local = sub.add_parser("privacy", help="本地扫描标准输入或 Git 暂存新增行，不显示原文")
    inputs = local.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--stdin", action="store_true")
    inputs.add_argument("--staged", metavar="REPO")
    local.set_defaults(fn=privacy.command)
    gate = sub.add_parser("preflight", help="只读检查暂存版本的保密与代码质量")
    gate.add_argument("--staged", required=True, metavar="REPO")
    gate.set_defaults(fn=preflight.command)
    git_check = sub.add_parser("git-check", help="只读核对指定个人 GitHub 仓库和分支，联网读取远端")
    git_check.add_argument("--repo", default=".")
    git_check.add_argument("--personal", required=True, metavar="OWNER/REPO")
    git_check.add_argument("--branch", required=True)
    git_check.add_argument("--commit", required=True)
    git_check.add_argument("--published", action="store_true")
    git_check.set_defaults(fn=release.command)
    for command in (reader, gate, git_check):
        command.add_argument("--max-function-lines", type=int, metavar="N",
                             help="按项目明确规定的正整数上限拦截。默认超过 60 行只提示")
    s = sub.add_parser("sync")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--force", action="store_true")
    s.add_argument("--quiet", action="store_true")
    s.add_argument("--hook", action="store_true", help="失败时以 systemMessage 形式提示 退出码恒为 0")
    s.set_defaults(fn=cmd_sync)
    audit_cmd = sub.add_parser("audit", help="只读检查生成物、V4 入口、执行方式和已知缺口")
    audit_cmd.add_argument("--plugin", action="append", choices=("codex","claude"),
                           help="核对指定客户端已安装的同步程序，可重复")
    audit_cmd.set_defaults(fn=cmd_check)
    sub.add_parser("check").set_defaults(fn=cmd_check)
    lt = sub.add_parser("lint")
    lt.add_argument("--dups", action="store_true")
    lt.add_argument("--fix", action="store_true")
    lt.set_defaults(fn=cmd_lint)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    sub.add_parser("stats").set_defaults(fn=cmd_stats)
    sub.add_parser("history").set_defaults(fn=cmd_history)
    vi = sub.add_parser("violations")
    vi.add_argument("--days", type=int, default=30)
    vi.set_defaults(fn=cmd_violations)
    rs = sub.add_parser("restore")
    rs.add_argument("snapshot")
    rs.add_argument("--yes", action="store_true")
    rs.set_defaults(fn=cmd_restore)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)


def register_workflows(sub):
    tk = sub.add_parser("task")
    tk.add_argument("action", choices=["new", "skip", "end-skip", "status", "review", "advance", "red", "green", "escalate", "reopen"])
    tk.add_argument("stage", nargs="?")
    tk.add_argument("--project", default=".")
    tk.add_argument("--session-id", help="仅当前会话跳过，默认读取 RULEHUB_SESSION_ID、CODEX_THREAD_ID 或 CLAUDE_CODE_SESSION_ID")
    tk.add_argument("--brief", action="store_true", help="仅小型低风险任务，使用单次本地终审")
    tk.add_argument("--advance", action="store_true", help="本次评审明确通过后复验并推进")
    tk.add_argument("--name")
    tk.add_argument("--level")
    tk.add_argument("--reason", default="")
    tk.add_argument("--cmd")
    mode = tk.add_mutually_exclusive_group()
    mode.add_argument("--allow-external", action="store_true", help="仅在用户明确同意本阶段发送脱敏材料时使用")
    mode.add_argument("--local-verdict", choices=("pass", "fail"), help="记录本地独立评审结论，需附 --note")
    tk.add_argument("--note", default="")
    tk.set_defaults(fn=cmd_task)
    en = sub.add_parser("enforcement")
    en.add_argument("--strict", action="store_true")
    en.set_defaults(fn=cmd_enforcement)
    ex = sub.add_parser("experiment")
    ex.add_argument("action", choices=["start", "stop", "report", "compare"])
    ex.add_argument("rule", nargs="?")
    ex.add_argument("--days", type=int, default=30)
    ex.set_defaults(fn=cmd_experiment)
    xp = sub.add_parser("export")
    xp.add_argument("out")
    xp.add_argument("--extra", action="append", default=[], help="规则源之外要一起导出的文件 可重复")
    xp.set_defaults(fn=cmd_export)
    pk = sub.add_parser("package")
    pk.add_argument("out", help="安装包输出目录 必须在规则源目录之外")
    mode = pk.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只检查目标并报告预计文件数")
    mode.add_argument("--check", action="store_true", help="只比较安装包与当前规则源 不写入")
    pk.set_defaults(fn=cmd_package)
    ld = sub.add_parser("launchd")
    ld.add_argument("action", choices=["print", "install", "uninstall"])
    ld.set_defaults(fn=cmd_launchd)
    for name in ("add", "import"):
        im = sub.add_parser(name, help="新增规则并登记；add 默认预览，import 兼容旧命令")
        im.add_argument("file")
        im.add_argument("--kind", choices=["always", "scoped", "ondemand"])
        im.add_argument("--globs")
        im.add_argument("--id")
        im.add_argument("--description")
        im.add_argument("--when")
        im.add_argument("--manual", help="人工复核依据，不会自动创建或启用 Hook")
        im.add_argument("--dir", default="06-导入")
        if name == "add":
            im.set_defaults(force=False)
            mode = im.add_mutually_exclusive_group()
            mode.add_argument("--apply", action="store_true")
            mode.add_argument("--dry-run", action="store_true")
        else:
            im.add_argument("--force", action="store_true")
            im.add_argument("--dry-run", action="store_true")
        im.set_defaults(fn=cmd_import)


def main(argv=None):
    p = argparse.ArgumentParser(prog="rulehub")
    p.add_argument("--version", action="version", version="rulehub " + __version__)
    p.add_argument("--source")
    p.add_argument("--home", default="~")
    p.add_argument("--target", action="append", choices=["claude", "codex", "cursor"])
    p.add_argument("--project")
    p.add_argument("--cursor-user-rules", action="store_true", help="已粘贴个人规则时仅同步项目专项分册")
    sub = p.add_subparsers(dest="cmd", required=True)
    register_checks(sub)
    register_workflows(sub)
    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except (Fatal, managed.Conflict, OSError, ValueError, T.GuardError, ImportFailed, task.TaskError, experiment.ExperimentError, export.ExportError, package.PackageError) as e:
        if args.cmd == "sync" and not args.dry_run:
            status.record(args.home, False, str(e).splitlines()[0])
        if getattr(args, "hook", False):
            print(json.dumps({"systemMessage": f"规则同步异常，请按目标核对: {e}"}, ensure_ascii=False))
            return 0
        print(f"错误: {e}", file=sys.stderr)
        return 2
