"""Codex UserPromptSubmit. Hints only. No shell, network, prompt storage or authorization."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys

# Match domain plus intent. A file suffix or a mention of another person is not an instruction.
JAVA = re.compile(r'(?<![a-z])java(?![a-z])|\.java(?![a-z0-9_])|(?<![a-z])(?:spring(?:[ -]?boot)?|mybatis|maven)(?![a-z])|pom\.xml|mapper\s*xml|[a-z0-9_]+mapper\.(?:xml|java)(?![a-z])', re.I)
READ = re.compile(r'不可以改|只(?:看|读|查|审|分析|解释|评审|讨论|给方案|提建议|说原因)|(?:不(?:要|用|能)?|别|禁止|暂缓|无需|先不)(?:直接|实际|帮我|再|做任何)?(?:动|改|写|修|做|实现|提交|执行|落地|开发|优化|重构|新增|添加|调整|替换|删除|迁移|更新|接入|拆分|补|增加)|(?:不要|别|禁止)(?:再)?(?:把|将)|先(?:评审|审查|分析)|read[ -]?only|(?:do not|don.t|without|no)\s+(?:any\s+)?(?:chang|edit|modif|writ|implement|fix|add|refactor|remov|updat|delet|replac)|\breview\b', re.I)
CHANGE = re.compile(r'修复|修一下|改成|修改|改造|新增|开发|实现|加个|增加|写个|写一个|重构|优化|改一下|更新|补齐|补充|\b(?:fix|implement|refactor|add|update)\b', re.I)
QUESTION = re.compile(r'怎么|为什么|如何|是否|能否|需不需要|什么是|区别|原理|\b(?:how|why|should|explain)\b', re.I)
RISK = re.compile(r'接口|事务|并发|幂等|跨模块|数据库|外部对接|表结构|(?<![a-z])api(?![a-z])|transaction', re.I)
SQL = re.compile(r'(?<![a-z0-9_])sql(?![a-z0-9_]|(?:\s*的)?\s*(?:日志|注释))', re.I)
MAPPING = re.compile(r'mapper|mybatis', re.I)
QUERY = re.compile(r'查询|联表|过滤条件|空值条件|增删改查|批量(?:更新|写入|删除|插入)|(?<![a-z])(?:select|insert|delete|join)(?![a-z])', re.I)
LOOK = r'(?:看看|瞅瞅|[看瞅]一[下眼]|看一看)'
RULE_ACTION = rf'(?:{LOOK}|优化|调整|修改|维护|更新|评审|检查|重构|修复|完善|分析|评估|审查|核对|排查|梳理|精简|去重|审计)'
RULE_TOPIC = r'(?:规则体系|规则架构|rule[-_ ]?hub|AGENTS(?:\.override)?\.md|Codex\s*规则)'
RULE = re.compile(rf'{RULE_ACTION}.{{0,20}}{RULE_TOPIC}|{RULE_TOPIC}.{{0,20}}{RULE_ACTION}', re.I)
AUDIT = re.compile(r'(?:审计|核验|核对|检查).{0,15}(?:来源|证据|引用|模板)', re.I)


# Pasted examples and quotations are evidence, not user intent.
QUOTED = re.compile(r'(?ms)^[ \t]*>[^\n]*|~~~.*?(?:~~~|\Z)|```.*?(?:```|\Z)|“[^”]*”|「[^」]*」|"(?![\w./\\-]+\.(?i:java|xml|mdc|md)")[^"\n]*"|『[^』]*』')
PLAN = re.compile(r'只.{0,4}(?:建议|思路|方案|评估|审阅|诊断|原因)|(?:先|暂时)?(?:不要|不用|别|无需|禁止|不允许).{0,6}(?:更改|变更|操作|动手|落盘|编辑|改动|改|写)|仅供|能不能|可不可以|可以.{1,30}吗|可行吗|建议吗|有必要|该不该|要不要|评估|评审|讲解|分析一下|解释|举例|翻译|\b(?:evaluate|describe|assess|plan only|can we)\b', re.I)
INTENT = re.compile(r'(?<!不)(?:可以|允许|同意|请|接着|继续|直接|现在|再|然后)(?:帮我)?改(?!吗)|只改|改好|帮我(?:改|修)|(?:把|将).{1,40}(?:改为|换成|改掉)|补上|添加|删除|迁移|接入|修好|去掉|拆分|调整|替换|\b(?:migrate|remove|rename|replace|delete)\b', re.I)
HIGH = re.compile(r'跨服务|锁竞争|唯一索引|加锁|死锁|隔离级别|索引变更|建表|改表|异步|多线程|线程池|乐观锁|分布式锁|\b(?:schema|concurrency|database|deadlock)\b', re.I)


# Only separate a complete, narrow prohibition. Ambiguous or combined limits stay intact.
LIMIT = re.compile(
    r"(?:不要|别|不允许|禁止|不)(?:(?:提交|推送|发布|上线)(?:到?\s*(?:GitHub|Git|远端|仓库))?|"
    r"(?:修改|改|动|写)\s*(?:数据库|表结构|文档|前端|配置文件|sql|功能|原有功能|其他(?:地方)?))"
    r"(?=\s*(?:[，,。；;！!]|$))|(?:接口|数据库|前端|配置|sql)(?:和(?:接口|数据库|前端|配置|sql))?\s*不(?:动|改)", re.I)
# Match only the lead-in so that the subject and any read-only limits remain visible.
SEQUENCE = re.compile(rf'(?:先(?:帮我)?(?:分析(?:一下)?|{LOOK}|定位)|(?<!只)帮我(?:{LOOK}|分析一下|分析|定位))(?=[^，,。？！!?；;\n]{{0,50}}[，,\s]*(?:再|然后)(?:帮我)?(?:修改|修复|实现|开发|重构|优化))')
INQUIRY = re.compile(rf'(?<!再)(?<!然后){LOOK}|只帮我看|(?:仅|只)(?:出|做|给|提供)(?:设计|分析|评估|建议|方案)|风险有哪些|有问题吗|影响哪些|有没有(?:问题|影响|风险|隐患)|会不会(?:有)?影响|有(?:什么|哪些)影响|有影响吗')


# Only remove rejected suggestions from routing hints. Keep the original message for the model.
DISOWNED = re.compile(
    r"(?:谁(?:让|叫)你|(?:没(?:有)?|不是|并非)(?:让|叫|要)你|我(?:让|叫)你(?=[^，,。!?！？\n]{1,50}吗)"
    r"|(?:暂停|取消|停止)(?:这次|本次|刚才的|之前的|重构|修改|开发|制作|生成|改动|"
    r"\s*(?i:java|spring|mybatis)(?![a-zA-Z]))"
    r"|(?:别|不要|不用|无需)(?:再)?(?:给我|帮我|让我)?(?:整理|生成|写|改写|优化|设计)(?:成|一[个份段])?(?:提示词|prompt))"
    r"[^，,。；;!?！？\n]*?(?=而是|只(?:要|改|需|修)|[，,。；;!?！？\n]|$)", re.I)


def routing_text(prompt):
    """Keep qualifiers, including read-only limits. Never use a truncated request."""
    if not isinstance(prompt, str) or len(prompt) > 8192:
        return ""
    # 只保留引号里单独的文件名，不把整句示例当作指令。
    plain = QUOTED.sub(lambda m: m[0][1:-1] if re.fullmatch(
        r"""[\w./\\-]+\.(?:java|xml|mdc|md)""", m[0][1:-1], re.I) else " ", prompt)
    plain = re.sub(r"(?:不要|别|不必|不需要)(?:修改|改|动|维护|优化)(?:我的)?(?:个人)?规则体系", " ", plain)
    return DISOWNED.sub(" ", plain).strip()


STORY = r"(?:剧情|情节|主线|支线|剧本|故事|对白|对话|台词|旁白|叙事|过场|开场|结局|人设|人物弧光)"
GAME = re.compile(r"(?:做|创作|制作|设计|重做|续做|开发|评审|试玩|优化|改进|继续).{0,8}游戏|"
                  rf"游戏.{{0,14}}(?:不好玩|手感|玩法|画面|关卡|美术|体验|提示词|太丑|操作|战斗|立绘|角色|{STORY}|"
                  r"大改|推倒重来|重做|改动.{0,4}(?:小|少)|变化不大)|"
                  rf"(?:关卡|主线任务|支线任务).{{0,8}}{STORY}|二段跳.{{0,10}}(?:翅膀|手感|动作|特效|高度)|"
                  r"(?:关卡|玩法|游戏).{0,8}(?:没意思|不好玩|太重复)|(?:改|设计|制作|重做).{0,5}关卡")
GAME_WRITING = re.compile(
    rf"(?:改|重写|重做|润色|写|设计|评审|调整|推翻|重构).{{0,10}}(?:{STORY}|第.{{1,4}}[章节幕])|"
    rf"{STORY}.{{0,14}}(?:改|重写|重做|没意思|写得|不好|假|尬|烂|垃圾|太平|很平|平淡|无聊|看不下去|不自然|没变化)|"
    r"^(?:继续[，, ]*)?(?:改一下[，, ]*)?(?:太平了|没什么变化|改动太小了?|推倒重来|整个重做)[啊昂吧！!。 ]*$")
TECHNICAL = re.compile(r"(?:只|仅|单纯|修复|排查|修).{0,12}(?:崩溃|打包|编译|报错|接口|闪退|安装|启动失败)|"
                       r"(?:讨论|评价|分析).{0,6}(?:别人|他人)的游戏|(?:别|不(?:要|用)?)(?:再)?(?:改|做|设计|调整)游戏")
GAME_ART = re.compile(r"(?:女主|男主|主角|角色|立绘).{0,32}(?:高清|重绘|重画|重新绘制|画风|造型|穿搭|搭配|换人)|"
                      r"(?:重绘|重画|高清).{0,12}(?:主角|角色|立绘)|^(?:我的)?(?:女主角|男主角|主角|立绘)$")
# 参考图约束外观。只提示专项核对，不把复刻任务当成开放创作。
REFERENCE = re.compile(r"原图|参考图|三视图|图片|实拍|照片|效果图|[正侧背]视图|张图|[这那]个图|图[里中]|图生|"
                       r"(?:按|照|看|这|那|根据|发的|给的|画的|附|对比|对照)(?:照|着)?(?:我的|这个|那个)?图")
SHAPE = re.compile(r"建模|建个模|三维|(?<![a-z0-9])3d(?![a-z0-9])|(?:可旋转|立体)(?:的)?模型|"
                   r"(?<![a-z])(?:blender|glb|gltf|fbx|blend)(?![a-z])", re.I)
MODEL_EXCLUDE = re.compile(r"数据库|数据(?:模型|分析|挖掘)|(?:数学|统计|领域|业务|数据|算法)建模|"
                           r"机器学习|分类模型|大语言模型|大模型|训练|推理模型|报错|崩溃|"
                           r"(?:别|不要|不用|取消|停止|暂停|无需)[^，,。！？\n]{0,10}(?:建模|做模型)|"
                           r"(?:只是|仅为|仅是)(?:例子|示例)|(?:导入|导出|加载).{0,8}(?:异常|失败)")
ASSET_TOOL = re.compile(r"(?<![a-z])(?:blender|cadquery|freecad|zbrush|houdini|c4d|maya)(?![a-z])", re.I)
ASSET_TASK = re.compile(r"制作|建模|建个模|生成|建一|做|重建|建个|搭建|搭个|搭一|重拓扑|雕刻|精修|优化|设计|评审|审查|批量")
ASSET_KIND = re.compile(r"资产|模型|道具|零件|场景|雕塑|网格|低模|高模|角色|手办|建筑|硬表面|材质|三维建模|(?<![a-z])(?:glb|fbx|gltf)(?![a-z])|3d\s*建模", re.I)
ASSET_OTHER = re.compile(r"资产管理|加载器|下载|接口|插件|教程|安装|柱状图|图表|打印机|数据分析|版本号|建模软件|有何区别|是什么意思|"
                         r"(?:做|制作)(?:个|一段)?(?:视频|封面|海报)|"
                         r"(?:暂停|取消|别|不要|不用|无需)(?:再)?(?:给我)?(?:做|制作|生成|搭建|建模)")
ASSET_HINT = ("三维资产查 game-reference-modeling，缺少时按 rs-game-design 或 game-design.mdc。"
              "遵守指定工具、交付格式和只读限制。按用途选工具，复用重复部件，在目标视角核验。")
MODEL_HINT = ASSET_HINT + "按原图还原，保留指定特征。受托制作时同机位看成品，主要差距仍能修就继续。"
# A fragment like "日期也改了" can report an unwanted change or extend a request.
ELLIPSIS = re.compile(r"[^，。！？!?\n]{1,14}(?:也|都)(?:给我|给|被)?(?:改|换|删|变|动|去掉|取消|拿掉|没了)"
                      r"(?:掉了?|了|啦|啊|呀|呢|吧)?[啊昂吧呀呢。！？!? ]*")
CONTEXT_HINT = ("按前文分清纠错和追加。指出误改就恢复原限制，补充要求就合并。"
                "逐个对象采用最新明确值，其他未取消的任务一起落实。指向不明先停相关操作。")
FOLLOW_UP = re.compile(r"(?:继续|接着做|往下做|继续做)[啊昂吧呀呢！!。 ]*")


def game_project(cwd):
    """短句只在游戏工程补提示。向上查找在最近的项目边界停止，不保存对话。"""
    if not isinstance(cwd, str) or not cwd:
        return False
    try:
        start = Path(cwd).resolve()
        for base in (start, *start.parents):
            if ((base/"project.godot").is_file() or (base/"ProjectSettings/ProjectVersion.txt").is_file()
                    or any(path.is_file() for path in base.glob("*.uproject"))):
                return True
            manifest = base/"pubspec.yaml"
            if manifest.is_file():
                if manifest.is_symlink() or manifest.stat().st_size > 131072:
                    return False
                deps = False
                for line in manifest.read_text(encoding="utf-8-sig").splitlines():
                    if not line.strip() or line.lstrip().startswith("#"):
                        continue
                    if not line[0].isspace():
                        deps = bool(re.fullmatch(r"dependencies:\s*(?:#.*)?", line))
                        indent = None
                    elif deps:
                        depth = len(line) - len(line.lstrip())
                        if indent is None:
                            indent = depth
                        if depth == indent and re.match(r"\s+flame\s*:", line):
                            return True
                return False
            if (base/".git").exists():
                break
    except (OSError, UnicodeError, ValueError, RuntimeError):
        return False
    return False


def modeling_hint(text):
    """附件不会随提示文本传入。单说建模时只提醒结合会话判断，不能假设已给图。"""
    if MODEL_EXCLUDE.search(text) or TECHNICAL.search(text):
        return ""
    if re.fullmatch(r"(?:请|继续)?(?:帮我|给我)?\s*(?:做(?:一下|个)?)?\s*建个?模[吧啊昂。！! ]*", text):
        return "先结合附件和前文判断，若是" + ASSET_HINT + "有参考图时按原图还原。"
    tool = ASSET_TOOL.search(text)
    shape = tool or SHAPE.search(text)
    if REFERENCE.search(text) and not re.search(r"(?:无|没有|没给|不按|不用|无需)(?:提供)?(?:参考|原)?图", text):
        if shape or ("模型" in text and re.search(r"还原|生成|对[照比]|比对|差[距异]|不像|不一样|像不像|调整|[改修做]", text)):
            return MODEL_HINT
    if ASSET_OTHER.search(text):
        return ""
    if shape and re.search(r"轮廓|比例|外观|造型|不像|穿模|面部|五官|头身比|贴合|精修|校准", text):
        return ASSET_HINT
    if shape and ASSET_TASK.search(text) and (
            tool or ASSET_KIND.search(text) or re.search(r"建模.{0,5}(?:做|制作)", text)):
        return ASSET_HINT
    return ""


def game_request(text, cwd=None):
    clauses = re.split(r"[，,。；;\n]", text)
    if any(GAME.search(part) and not TECHNICAL.search(part) for part in clauses):
        return True
    if TECHNICAL.search(text) or re.search(r"小说|影视|电影|电视剧|漫画|(?:统计|翻译).{0,8}(?:剧情|字数)", text):
        return False
    contextual = FOLLOW_UP.fullmatch(text) or GAME_ART.search(text) or GAME_WRITING.search(text)
    return bool(contextual and game_project(cwd))


def route(prompt, cwd=None):
    return hint_for(routing_text(prompt), cwd)


def rule_request(text):
    """订单、计费和游戏中的规则属于当前项目，维护意图必须指向个人规则系统。"""
    text = re.sub(r"(?:别|不要|不用|不需要|无需)(?:把|将)?[^，,。\n]{0,15}?(?:做成|写成|加到|写进|加入)(?:我的)?(?:通用|个人)?规则(?:体系)?", " ", text)
    if re.search(r"规则索引|规则维护|\.mdc\b|rule-manifest|force-all|"
                 r"(?:做成|写成|加到|写进|加入|纳入)(?:我的)?(?:通用规则|个人规则|规则体系|规则文件)", text, re.I):
        return True
    topic = re.sub(r"(?:订单|业务|游戏|计费|积分|审批|优惠|风控|校验|结算)(?:中的?|里的?|的)?规则(?:架构|体系)", " ", text)
    if RULE.search(topic):
        return True
    if re.search(r"游戏|玩法|掉落|订单|业务|优惠|计费|结算|积分|审批|校验|风控", text):
        return False
    return bool(re.search(r"(?:添加|加|新增|修改|合并|删除|废弃|更新|移除|补充).{0,12}"
                          r"(?:个人规则|通用规则|规则分册|一条规则|规则文件|新规则)|"
                          r"(?:修改|添加|更新|合并|新增)(?:一下|我的)?规则$", text))


def hint_for(text, cwd=None):
    if rule_request(text):
        return '规则维护：先查 rs-00-rule-index 和 rs-rule-maintenance，区分规则源、生成物和实际加载结果，遵守原请求的只读限制。'
    if AUDIT.search(text):
        return '证据核对：按 rs-reasoning-integrity 区分原始材料与推断。'
    if ELLIPSIS.fullmatch(text) or text.rstrip("。！! ") in ("其余继续", "其他照旧", "其他的继续"):
        return CONTEXT_HINT
    if not JAVA.search(text):
        model = modeling_hint(text)
        if model:
            return model
        if game_request(text, cwd):
            return '游戏创作或评审读 rs-game-design。开放式创作默认大改，明确只改一处就限定在该处。保留指定内容与只读限制。'
        return ''
    # Domain recognition alone is never authorization. Keep constraints in the original prompt.
    text, limits = LIMIT.subn(" ",text)
    text = SEQUENCE.sub("",text)
    if PLAN.search(text) or INQUIRY.search(text) or re.search(r"不改代码|解释一下|只想知道",text):
        return 'Java 分析：按用户限定范围评估。'
    mutation = (CHANGE.search(text) or INTENT.search(text)) and not (READ.search(text) or QUESTION.search(text))
    if not mutation:
        if READ.search(text) or re.search(r'排查|审查|评审|报错|定位|失败|错误|review', text, re.I):
            return 'Java 分析：核对调用链，遵守只读限制。'
        return ''
    parts = ['Java 变更：按 rs-java-12-pipeline 判级。']
    if limits:
        parts.append('仅在授权范围内修改，保留明确限制。')
    mapping, sql = MAPPING.search(text), SQL.search(text)
    if RISK.search(text) or HIGH.search(text) or sql or (mapping and QUERY.search(text)):
        parts.append('标准流程核查兼容、异常和回滚。')
    if mapping or sql or re.search(r'数据库|表结构', text):
        parts.append('映射查 03-mapper-xml，核对绑定与条件。')
    if re.search(r'配置|\.ya?ml\b', text, re.I):
        parts.append('落配置前查 10-config-boundary。')
    if re.search(r'日志|凭证|鉴权|权限|异常', text):
        parts.append('查 06-error-log-security，核对权限及脱敏。')
    return ''.join(parts)


def drift(home):
    try:
        path = home/'AGENTS.override.md'
        if not path.is_file() or path.is_symlink():
            return 'Codex 分层入口缺失或为链接，请检查规则状态。'
        override = path.read_bytes()
        line, _, body = override.partition(b'\n')
        match = re.fullmatch(rb'<!-- codex-profile-v4 ([0-9a-f]{64}) ([0-9a-f]{64}) -->', line)
        if not match:
            return 'Codex 分层入口已替换，请检查规则状态。'
        if hashlib.sha256(body).hexdigest().encode() != match[1]:
            return 'Codex 覆盖规则已被手动更改，请先检查差异。'
        if hashlib.sha256((home/'AGENTS.md').read_bytes()).hexdigest().encode() != match[2]:
            return 'Codex 原始规则已更新。先核对 AGENTS.md 的变更，避免遗漏新增约束。'
    except OSError:
        return '无法验证 Codex 原始规则，请检查规则状态。'
    return ''


def main():
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict) or data.get('hook_event_name') != 'UserPromptSubmit':
            return
        prompt = data.get('prompt')
        if not isinstance(prompt, str):
            return
        home = Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex').expanduser()
        msg = drift(home) or route(prompt, data.get("cwd"))
        if msg:
            print(json.dumps({'hookSpecificOutput': {'hookEventName':'UserPromptSubmit',
                                                      'additionalContext':msg}}, ensure_ascii=False))
    except (ValueError, OSError, RecursionError):
        return


if __name__ == '__main__':
    main()
