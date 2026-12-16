"""只把显式文件的文本交给独立解析器，禁止隐式加载项目依赖或配置。"""
import json
import os
from pathlib import Path
import shutil
import subprocess

EXTENSIONS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")


def parser_path():
    configured = os.environ.get("RULEHUB_TYPESCRIPT")
    if configured:
        path = Path(configured)
        if not path.is_absolute():
            raise ValueError("RULEHUB_TYPESCRIPT 需指向受信任的 TypeScript 编译器绝对路径")
        return path
    return Path.home()/".local/share/rulehub/frontend/node_modules/typescript/lib/typescript.js"


def parse(sources):
    if not sources:
        return {}
    node = shutil.which("node")
    compiler = parser_path()
    if not node or not compiler.is_file():
        raise ValueError("前端文件未检查。需 Node 和独立的 TypeScript 解析器，安装方式见 docs/API.md")
    script = Path(__file__).with_suffix(".cjs")
    data = [[path.suffix, text] for path, text in sources.items()]
    try:
        process = subprocess.run([node, str(script), str(compiler)], input=json.dumps(data),
                                 text=True, capture_output=True, cwd=script.parent, timeout=30,
                                 env={k: v for k, v in os.environ.items()
                                      if k in ("PATH", "SystemRoot", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")})
        results = json.loads(process.stdout) if not process.returncode else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        results = None
    if not isinstance(results, list) or len(results) != len(sources):
        raise ValueError("前端解析器失败，未核对前端文件")
    for path, result in zip(sources, results):
        if "error" in result:
            raise ValueError(f"{path.name} 第 {result['error']} 行语法异常，未验证")
    return dict(zip(sources, results))
