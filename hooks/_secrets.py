"""凭证识别 密钥守卫与复核打包共用"""
import ipaddress
import re

ALLOW = "rulehub:allow-secret"
HARD = [
    ("私钥", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("AWS 访问密钥", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub 令牌", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{50,}\b")),
    ("Slack 令牌", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("Anthropic 或 OpenAI 密钥", re.compile(r"\bsk-(?:ant-)?(?=[A-Za-z_-]*\d)[A-Za-z0-9_-]{32,}")),
    ("Google API 密钥", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
]
URI = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@'\"]+:([^\s:@/'\"]{3,})@([^\s/'\"]+)")
JDBC = re.compile(r"jdbc:[^\s'\"]*[?&;]password=([^&;\s'\"]{3,})")
ASSIGN = re.compile(r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?key|token)\b['\"]?\s*[=:]\s*['\"]([^'\"\s]{8,})['\"]")
PLACEHOLDER = re.compile(r"(?i)\{|<[^>]*>|your|example|changeme|placeholder|x{4,}|\*{3,}|process\.env|getenv|environ")
CONFIG_FILE = re.compile(r"(?:^|/)application[\w.-]*\.(?:ya?ml|properties)$")
LOCAL_HOST = re.compile(r"^(?:localhost|127\.|0\.0\.0\.0|\[::1\])")


def scan(text, config_file=False):
    """返回 (必须拒绝的, 需要询问的) 每项形如 行号: 类型 配置文件 application 只查固定格式令牌 口令按 java-10 本就该放这里"""
    hard, soft = [], []
    for i, line in enumerate(text.splitlines(), 1):
        if ALLOW in line:
            continue
        for kind, rx in HARD:
            m = rx.search(line)
            if m:
                hard.append(f"{i}: {kind}")
        if config_file:
            continue
        for m in URI.finditer(line):
            if not PLACEHOLDER.search(m.group(1)) and not LOCAL_HOST.match(m.group(2)):
                soft.append(f"{i}: 带密码的连接串")
        for rx, kind in ((JDBC, "JDBC 密码参数"), (ASSIGN, "疑似明文口令")):
            for m in rx.finditer(line):
                if not PLACEHOLDER.search(m.group(1)):
                    soft.append(f"{i}: {kind}")
    return hard, soft


PRIVATE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
FIELD = re.compile(r"""(?i)(?<![\w])(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?key|token|authorization|cookie)\b["']?\s*[:=]\s*(?:"[^"\n]*"|'[^'\n]*'|[^,;\n]+)""")
PERSONAL = re.compile(r"(?i)\b(?:[\w.+-]+@[\w.-]+\.[a-z]{2,}|1[3-9]\d{9}|\d{17}[\dx])\b"
                      r"|(?:/(?:Users|home)/|[A-Za-z]:[\\/]Users[\\/])[^/\\\s|]+")
ADDRESS = re.compile(PERSONAL.pattern + r"|\b(?:\d{1,3}\.){3}\d{1,3}\b")
CONNECTION = re.compile(r"(?i)\b(?:jdbc:)?[a-z][a-z0-9+.-]*://[^\s'\"<>]+|\bbearer\s+[\w.+/=-]+")
INTRANET = re.compile(r"(?<![\w.])(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\."
                      r"(?:\d{1,3}\.){1,2}\d{1,3}(?![\w.])")
SHELL = re.compile(r"""(?ix)(?:--(?:password|passwd|token|api-key|access-key|secret)(?:=|\s+)
                     |(?<![\w-])(?:password|passwd|token|api_key|secret)=|\bbearer\s+)
                     (?:"([^"\n]+)"|'([^'\n]+)'|([^\s"';&|]+))""")


def redact(text):
    """复核材料发送前按整段清洗，避免仅遮挡私钥标题或被截断的凭证。"""
    for rx in (PRIVATE, CONNECTION, SHELL, FIELD, ADDRESS, *(pattern for _, pattern in HARD)):
        text = rx.sub("[已脱敏]", text)
    return text


def private_kinds(line):
    """发布前复核范围独立于写入时的例外，不回显任何片段。"""
    hard, soft = scan(line.replace(ALLOW, ""))
    kinds = {hit.split(": ", 1)[1] for hit in hard + soft}
    if PERSONAL.search(line):
        kinds.add("疑似个人信息或用户目录")
    for match in INTRANET.finditer(line):
        try:
            value = ipaddress.IPv4Address(match[0])
        except ipaddress.AddressValueError:
            continue
        if value.is_private:
            kinds.add("内网地址")
    for match in SHELL.finditer(line):
        value = next(group for group in match.groups() if group)
        if not value.startswith(("$", "%", "<")) and not PLACEHOLDER.search(value) and len(value.strip()) >= 3:
            kinds.add("疑似命令行明文凭证")
    return sorted(kinds)
