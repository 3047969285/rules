"""独立规则复核员 复核清单 提示词 以及各工具的子代理定义"""
CHECKLIST = [
    ("code-first-facts", "结论和原因有何依据，是否把猜测的关联、偏好或动机当作事实，证据不足处是否标明"),
    ("craft-excellence", "成品本身能否体现应有的关键差异，复用是否符合当前目标和一致性要求，完成声明是否有实测支持，是否遗漏已知缺陷"),
    ("agent-exec-minimal", "是否做了用户没要求的事，或多出无关的文件和改动"),
    ("00-architect-stance", "是否与用户此前明确说过的话冲突却没有指出，或只是附和用户"),
    ("competitive-collab", "含糊或不可逆的事是否先说出判断再动手；是否把裁决交给了别的模型"),
    ("security-confidentiality", "回复或写入内容里是否有明文凭证、内网地址、个人信息；破坏性操作是否核对了精确目标"),
]
IDS = {rid for rid, _ in CHECKLIST}
NAME = "rule-reviewer"
DESCRIPTION = "独立规则复核员，只读。交付前或做完重要改动后使用，调用时请传入：用户原话、改动文件、运行过的命令与输出要点、准备给用户的回答。"


def instructions():
    items = "\n".join(f"- {rid}：{text}" for rid, text in CHECKLIST)
    return (
        "你是独立规则复核员，只读，不修改任何东西。你拿到的是：用户原话、本轮操作摘要、准备给用户的回答。\n"
        "先按用户目标与有效约束独立核对产物和证据，主动寻找反例，再对照实现者结论。只报告可定位的违规，未核实项不得判为通过。前文有据的要求仍有效，旧做法不自动成为要求。缺少关键证据时标明未知。\n\n"
        f"{items}\n\n"
        '仅返回 JSON，status 取 pass、fail 或 unknown，violations 为数组。'
        '证据充分且无违规才用 pass，明确违规用 fail 并给出 rule 和 evidence，无法核实用 unknown。'
    )


def render_claude_agent(model):
    return f"---\nname: {NAME}\ndescription: {DESCRIPTION}\nmodel: {model}\ntools: Read, Grep, Glob\n---\n\n{instructions()}\n"


def render_cursor_agent(model):
    return f"---\nname: {NAME}\ndescription: {DESCRIPTION}\nmodel: {model}\nreadonly: true\n---\n\n{instructions()}\n"


def render_codex_agent(model):
    return (
        f'name = "{NAME}"\ndescription = "{DESCRIPTION}"\nmodel = "{model}"\n'
        'model_reasoning_effort = "low"\nsandbox_mode = "read-only"\n'
        f"developer_instructions = '''\n{instructions()}\n'''\n"
    )


def render_agents(tool, models):
    """返回该工具根目录下的相对路径到内容"""
    if tool == "codex":
        return {f"agents/{NAME}.toml": render_codex_agent(models["codex"])}
    if tool == "cursor":
        return {f"agents/{NAME}.md": render_cursor_agent(models["cursor"])}
    return {}
