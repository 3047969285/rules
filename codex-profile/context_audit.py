"""本地首轮抽样。只输出聚合量，不外发、不存明文，不把片段之和当作账单。"""
import argparse
import json
import os
from pathlib import Path
import re
import statistics

from codex_router import verified_entry, native_instructions


def sections(text):
    def inside(tag):
        return "\n".join(re.findall(f"<{tag}>(.*?)</{tag}>", text, re.S))
    skills = inside("skills_instructions").splitlines()
    rules = [line for line in skills if line.startswith("- rs-")]
    memory = re.search(r"(?m)^## User Profile\b(.*?)(?:</app-context>|<skills_instructions>|\Z)", text, re.S)
    return dict(rules="\n".join(rules), other_skills="\n".join(line for line in skills if line not in rules),
                tools=inside("tools"), memory=memory[0].split("<skills_instructions>")[0] if memory else "")


def first(stream, entry):
    native, context, extra = None, [], []
    for pos in range(128):
        line = stream.readline(2**20)
        if not line.endswith(b"\n") or stream.tell() > 8 * 2**20:
            break
        row = json.loads(line)
        kind, item = row["type"], row["payload"]
        if not pos and kind != "session_meta":
            break
        if kind == "session_meta":
            if (item.get("originator") != "Codex Desktop" or item.get("parent_thread_id")
                    or item.get("forked_from_id") or isinstance(item.get("source"), dict)):
                break
        if kind == "event_msg" and item.get("type") == "task_complete":
            break
        if kind == "token_usage_record":
            usage = item.get("usage", {})
            if native and isinstance(usage.get("input_tokens"), int):
                return native, "\n".join(extra), sections("\n".join(context)), usage
            break
        if kind != "response_item" or item.get("type") != "message":
            continue
        content = item.get("content", [])
        if item.get("role") == "user":
            part = native_instructions(content)
            if part and "\n"+entry+"\n" in "\n"+part:
                if native:
                    break
                native = row
        elif item.get("role") == "developer":
            for block in content:
                text = block.get("text", "")
                if "用户全局偏好 codex-profile-v4 " in text:
                    extra.append(text)
                else:
                    context.append(text)


def samples(home, scan, limit):
    verified_entry(home)
    entry = (home/"AGENTS.override.md").read_text().strip()
    paths = [*(home/"sessions").glob("????/??/??/rollout-*.jsonl"),
             *(home/"archived_sessions").glob("rollout-*.jsonl")]
    for path in sorted(paths, key=lambda p:p.name, reverse=True)[:scan]:
        try:
            if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(home.resolve()):
                continue
            with path.open("rb") as stream:
                result = first(stream, entry)
            if result:
                yield result
                limit -= 1
                if not limit:
                    break
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            continue


def report(home, limit):
    _, body = verified_entry(home)
    data = []
    for _, extra, parts, usage in samples(home, 300, limit):
        sizes = {k+"_bytes":len(v.encode()) for k,v in parts.items()}
        data.append(dict(input_tokens=usage["input_tokens"], duplicate=body in extra,
                         hook_bytes=len(extra.encode()), **sizes))
    if not data:
        return dict(samples=0)
    medians = {k:statistics.median(row[k] for row in data) for k in data[0] if k != "duplicate"}
    return dict(samples=len(data), duplicates=sum(row["duplicate"] for row in data), median=medians)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=10, choices=range(1, 51))
    args = parser.parse_args()
    print(json.dumps(report(Path(os.getenv("CODEX_HOME") or Path.home()/".codex"), args.limit)))
