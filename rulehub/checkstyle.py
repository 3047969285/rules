"""读项目已有的本地报告，不运行项目插件或解释报告中的消息。"""
from pathlib import Path
import re
import xml.etree.ElementTree as ET


def load_report(report):
    if report.is_symlink() or not report.is_file() or report.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("需要不超过 16 MiB 的常规 Checkstyle XML 报告")
    raw = report.read_text(encoding="utf-8-sig")
    if re.search(r"<!DOCTYPE|<!ENTITY", raw, re.I) or "\0" in raw:
        raise ValueError("仅接受无实体声明的 Checkstyle XML")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise ValueError("Checkstyle 报告格式错误") from None
    if root.tag != "checkstyle":
        raise ValueError("不是 Checkstyle 报告")
    return root


def findings(report, files):
    if report is None:
        return {}
    paths = {path.resolve(): path for path in files if path.suffix == ".java"}
    if not paths:
        raise ValueError("Checkstyle 报告需配合显式 Java 文件")
    report = Path(report)
    root = load_report(report)
    result = {}
    for entry in root.findall("file"):
        name = Path(entry.get("name", ""))
        if not name.is_absolute() or (path := paths.get(name.resolve())) is None:
            continue
        if path.stat().st_mtime_ns > report.stat().st_mtime_ns:
            raise ValueError(f"{path.name} 已变更，请重新生成 Checkstyle 报告")
        notes = result.setdefault(path, [])
        last_line = files[path].count("\n") + 1
        for item in entry.findall("error"):
            number = item.get("line", "")
            rule = item.get("source", "").rsplit(".", 1)[-1]
            if not number.isdecimal() or not 0 < int(number) <= last_line:
                raise ValueError("Checkstyle 行号无效，请核对构建结果")
            if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9]*Check", rule):
                rule = "项目检查项"
            notes.append((int(number), f"Checkstyle {rule}，请按工程规范核对。"))
    if len(result) != len(paths):
        raise ValueError("Checkstyle 报告未覆盖所有指定 Java 文件，需匹配绝对路径")
    return result
