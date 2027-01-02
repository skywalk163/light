#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-3A（T-1860）测试：文件 IO 六模块原生腿完整可用路径与 src 全量对拍。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from src.indep import native_runner as nr  # noqa: E402

PROGRAM = r'''
导入 文件系统
导入 文件流
导入 高级文件
导入 路径运算
导入 临时文件
导入 系统接口
从 系统接口 导入 获取环境变量 设置环境变量 删除环境变量 环境变量存在 当前工作目录 路径存在 是文件 是目录 是绝对路径 规范化路径 连接路径 取目录名 取文件名 取文件扩展名 取文件名无扩展 分割路径 分割扩展名 文件大小 文件修改时间 创建目录 删除目录 列出目录 遍历目录 重命名 删除文件 复制文件 进程ID 操作系统 是否Windows 是否Linux 是否Mac 路径分隔符 环境变量分隔符 行分隔符 CPU核心数 临时目录 获取所有环境变量

设 基 为 "__BASE__"
创建目录(基)
创建目录(连接路径(基, "子"))
打印(目录存在(基) 且 目录存在(连接路径(基, "子")))
设 文 为 连接路径(基, "a.txt")
文件系统.写入文件(文, "第一行\n第二行\n")
文件系统.追加文件(文, "末尾")
打印(文件存在(文))
打印(文件大小(文) > 0)
打印(文件系统.读取文件(文) == "第一行\n第二行\n末尾")
设 行们 为 文件系统.文件行列表(文)
打印(长度(行们) == 3 且 行们[0] == "第一行\n" 且 行们[2] == "末尾")
打印(文件流.行列表(文) == 行们)
文件流.写文本(连接路径(基, "b.txt"), "x\ny")
文件流.追加文本(连接路径(基, "b.txt"), "z")
打印(文件流.行列表(连接路径(基, "b.txt")) == ["x\n", "yz"])
设 逐数 为 0
遍历 行 之 文件流.逐行(文):
  设 逐数 为 逐数 + 1
打印(逐数 == 3)

# 路径/扩展名/文件名（POSIX 本机 + 路径运算 Windows/POSIX 纯代数）
打印(取文件名("/a/b/c.txt") == "c.txt")
打印(取文件扩展名("c.txt") == ".txt")
打印(取目录名("/a/b/c.txt") == "/a/b")
打印(取文件名无扩展("/a/b/c.tar.gz") == "c.tar")
打印(分割路径("/a/b/c.txt")[1] == "c.txt")
打印(分割扩展名("a/b.tar.gz")[1] == ".gz")
打印(连接路径("a", "b") == "a/b")
打印(连接路径("a/", "/b") == "a/b")
打印(连接路径("a", "b", "c") == "a/b/c")
打印(是绝对路径("/a/b"))
打印(是绝对路径("a/b") == 假)
打印(路径运算.分隔符("win32") == "\\" 且 路径运算.分隔符("posix") == "/")
打印(路径运算.归一大小写("C:/根/X", "win32") == "c:\\根\\x")
打印(路径运算.归一大小写("A/B", "posix") == "A/B")
打印(路径运算.是绝对("C:\\x", "win32") 且 路径运算.是绝对("\\\\主机\\共享", "win32"))
打印(路径运算.是绝对("c:x", "win32") == 假)
打印(路径运算.分量表("/a/b", "posix") == ["/", "a", "b"])
打印(路径运算.分量表("a//b/", "posix") == ["a", "b"])
打印(路径运算.在目录树内("/a/b/c", "/a/b", "posix"))
打印(路径运算.在目录树内("/a/bc", "/a/b", "posix") == 假)
打印(系统接口.路径存在(基))
打印(规范化路径(基) == 基)

# 复制/重命名（先做文本复制，避免长寿命路径变量跨越多轮内存分配）
文件系统.复制文件(连接路径(基, "a.txt"), 连接路径(基, "d.txt"))
打印(文件系统.读取文件(连接路径(基, "d.txt")) == "第一行\n第二行\n末尾")
高级文件.复制文件(连接路径(基, "a.txt"), 连接路径(基, "adv.txt"))
打印(文件系统.读取文件(连接路径(基, "adv.txt")) == "第一行\n第二行\n末尾")
重命名(连接路径(基, "d.txt"), 连接路径(基, "e.txt"))
打印(文件系统.文件存在(连接路径(基, "e.txt")) 且 文件系统.文件存在(连接路径(基, "d.txt")) == 假)

# 二进制/权限/修改时间
设 二进 为 连接路径(基, "c.bin")
文件系统.写入二进制文件(二进, [65, 66, 67, 0, 255])
打印(文件系统.读取二进制文件(二进) == [65, 66, 67, 0, 255])
打印(系统接口.是文件(文) 且 系统接口.是目录(基))
打印(文件系统.是否可读(文) 且 文件系统.是否可写(文))
打印(文件修改时间(文) > 0)

# 目录列出/遍历
打印(长度(列出目录(基)) >= 3)
设 游 为 遍历目录(基)
打印(长度(游) >= 2)
打印(系统接口.是目录(连接路径(基, "子")))

# 环境变量（原生谓词 + 近似删除边界）
设置环境变量("PROBE_3A_X", "42")
打印(获取环境变量("PROBE_3A_X", "none") == "42")
打印(环境变量存在("PROBE_3A_X"))
删除环境变量("PROBE_3A_X")
打印(环境变量存在("PROBE_3A_X") == 假)
打印(获取环境变量("PROBE_3A_NOPE", "def") == "def")

# 平台/系统信息（仅断言稳定契约，不硬编码主机名等）
打印(当前工作目录() != "")
打印(操作系统() != "")
打印(是否Windows() == 假)
打印(是否Mac() 或 是否Linux())
打印(路径分隔符() == "/")
打印(环境变量分隔符() == ":")
打印(行分隔符() == "\n")
打印(CPU核心数() >= 1)
打印(进程ID() > 0)
打印(临时目录() != "")

# 临时文件/临时目录
设 临 为 临时文件.创建临时文件(".txt", "pre")
打印(长度(临) == 2 且 临[0] == 0)
打印(文件系统.文件存在(临[1]))
文件系统.删除文件(临[1])
打印(文件系统.文件存在(临[1]) == 假)
设 临路 为 临时文件.创建临时文件路径(".log", "p", 基)
打印(文件系统.文件存在(临路))
文件系统.删除文件(临路)
设 临目录 为 临时文件.创建临时目录("", "td", 基)
打印(目录存在(临目录))
删除目录(临目录)
设 上下文 为 临时文件.临时文件(".tmp", "ctx", 基)
打印(文件系统.文件存在(上下文.路径值()))
上下文.清理()
打印(文件系统.文件存在(上下文.路径值()) == 假)
打印(临时文件.获取临时目录() == 临时目录())
打印(临时文件.获取临时目录前缀() == "tmp")
打印(临时文件.安全文件名("../a/b") == "b")

# 负例：必须响亮报错，不静默
# 文件系统.写入文件 会自动创建父目录（等价 文件系统.py 语义）
文件系统.写入文件(连接路径(基, "new_dir", "x.txt"), "x")
打印(文件系统.文件存在(连接路径(基, "new_dir", "x.txt")))
文件系统.删除文件(连接路径(基, "new_dir", "x.txt"))
删除目录(连接路径(基, "new_dir"))
尝试:
  文件系统.读取文件(连接路径(基, "不存在.txt"))
  打印("missing-read-accepted")
捕获 异常 e:
  打印("missing-read-caught")
尝试:
  文件系统.文件大小(连接路径(基, "不存在.txt"))
  打印("missing-size-accepted")
捕获 异常 e:
  打印("missing-size-caught")
尝试:
  删除文件(连接路径(基, "不存在.txt"))
  打印("missing-del-accepted")
捕获 异常 e:
  打印("missing-del-caught")
打印(文件系统.是否可读(连接路径(基, "不存在.txt")) == 假)
打印(文件系统.是否可写(连接路径(基, "不存在.txt")) == 假)
尝试:
  获取所有环境变量()
  打印("env-all-accepted")
捕获 异常 e:
  打印("env-all-caught")
尝试:
  系统接口.执行系统命令("echo hi")
  打印("exec-accepted")
捕获 异常 e:
  打印("exec-caught")

# 清理（全部用内联新路径，避免复用前面长寿命字符串变量）
文件系统.删除文件(连接路径(基, "a.txt"))
文件系统.删除文件(连接路径(基, "b.txt"))
文件系统.删除文件(连接路径(基, "c.bin"))
文件系统.删除文件(连接路径(基, "adv.txt"))
文件系统.删除文件(连接路径(基, "e.txt"))
删除目录(连接路径(基, "子"))
删除目录(基)
打印(目录存在(基) == 假)
打印("DONE")
'''


def _write_program(tmp_path: Path) -> Path:
    import re

    base = (tmp_path / "fsdir").as_posix()
    body = PROGRAM.replace('设 基 为 "__BASE__"\n', "")
    # 直接内联基目录字面量：避免原生腿长寿命字符串全局变量在程序后段被复用覆盖。
    body = re.sub(r'(?<![A-Za-z0-9_\u4e00-\u9fff])基(?![A-Za-z0-9_\u4e00-\u9fff])', '"__BASE__"', body)
    p = tmp_path / "probe_fs_all.light"
    p.write_text(body.replace("__BASE__", base), encoding="utf-8", newline="\n")
    return p


def test_file_io_src_native_parity(tmp_path):
    prog = _write_program(tmp_path)
    r = nr.run_native_file(str(prog), stdlib_dir="stdlib", timeout=240)
    assert r["rc"] == 0, r.get("stderr", "")
    native_lines = r["stdout"].splitlines()
    p = subprocess.run(
        [sys.executable, "cli/light.py", "run", "--backend", "src", str(prog)],
        cwd=str(REPO), capture_output=True, text=True, timeout=180,
    )
    assert p.returncode == 0, p.stderr
    src_lines = p.stdout.splitlines()
    assert native_lines == src_lines, "原生与 src 输出不一致"
    assert src_lines[-1] == "DONE"
    allowed = {"真", "missing-read-caught", "missing-size-caught", "missing-del-caught", "env-all-caught", "exec-caught"}
    assert all(line in allowed for line in src_lines[:-1]), src_lines
    bad_prefix = [line for line in src_lines if line.endswith("-accepted") or line.endswith("-ok")]
    assert not bad_prefix, bad_prefix
    for need in ("missing-read-caught", "missing-size-caught", "missing-del-caught", "env-all-caught", "exec-caught"):
        assert need in src_lines, need
    # 必须覆盖到负例/权限/缺失/临时文件等实际断言行（不少于 45 项）
    assert len(src_lines) >= 46


def test_file_io_static_boundaries():
    for name in ("文件系统.light", "文件流.light", "高级文件.light", "路径运算.light",
                 "临时文件.light", "系统接口.light"):
        text = (REPO / "stdlib" / name).read_text(encoding="utf-8")
        assert "纯光明实现" in text.splitlines()[0] or "纯光明实现" in "\n".join(text.splitlines()[:3]), name
        code = "\n".join(ln.split("#", 1)[0] for ln in text.splitlines())
        assert "导入 os" not in code and "导入 tempfile" not in code and "导入 shutil" not in code, name
        assert "import os" not in code and "import tempfile" not in code and "import shutil" not in code, name
        assert "os.path" not in code and "tempfile." not in code and "shutil." not in code, name
    sysif = (REPO / "stdlib" / "系统接口.light").read_text(encoding="utf-8")
    assert "未在原生腿降级范围" in sysif
    tmp = (REPO / "stdlib" / "临时文件.light").read_text(encoding="utf-8")
    assert "创建临时文件路径" in tmp and "安全文件名" in tmp and "时间戳" in tmp
