# -*- coding: utf-8 -*-
"""T-1341 门禁：原生腿对象字段赋值/拷贝语义（别名共享）+ 字典字段写透。

被测缺陷（T-1320 原生真实模型对话实测，T-1341 定位与修复）：
  原生腿把类实例字段按“值拷贝（自描述编码序列化）”存取：
  - `设 挂 为 容器.表` 后再 `挂[...] = ...` / `挂.追加(...)`，写入落在副本上，容器字段看不到；
  - `容器.列表.追加(x)` / `容器.表[k] = v` 原地修改丢失；
  - `设 容器.表 为 源表` 后改 源表，容器读回看不到；
  - 自赋值 `对象.字段 = 对象.字段` 丢失；
  - 对象字段互持（`持.子 为 会`）后对原对象追加事件，读回侧丢事件（**代理保存会话丢事件**根因）；
  - 函数参数传字段 / 函数返回字段 / 容器内嵌对象 同样按值拷贝丢失共享；
  - `字典设置(对象.字典字段, k, v)` 把 REF 句柄当“非字典”新建临时字典，写入丢在原字典外。
  另：Apple clang 14（LLVM 14 / opaque pointers）下 `转字符串(...)` 的 IR 分支
  （`load i32 type` + `icmp eq 4/7` + `or`）被优化器误折成恒走 true，导致
  `转字符串(方法返回字符串)` 在 -O1/-O2 被 JSON 序列化多包一层引号（-O0 正常）；
  已把分派收口进运行时 `dv_tostring_auto`。

修复（src/llvm/runtime_typed.c + src/llvm/codegen_typed.py）：
  - 新增可变值共享单元表（cell）：对象字段里的 list/dict/obj 值以 `R<id>:` 句柄写入
    字段串，读回时返回指向同一 cell 的 REF；`设 b 为 a`、传参、返回、容器内嵌对象、
    字段互持都共享同一 cell（实例构造末尾 codegen 发 `dv_cell_wrap` 登记）。
  - 补 REF 解引用：`dv_get_class_name`/`dv_is_object`/`dv_get_type_name`/`dv_call_method`
    /`dv_call_super_method`/`dv_call_interface_method`/`dv_typed_value_end`；
    `dv_dict_set`/`dv_dict_remove` 增 REF 写透（改真实字典并保持 result 回指 REF）。
  - 字段查找从“子串命中”改为按字段边界精确匹配 `dv_obj_find_field_value`
    （否则 `表` 会命中 `列表`）。
  - `转字符串` 容器/标量分派由 IR 分支改为运行时 `dv_tostring_auto(out, val)`。
  - 语义边界：标量（数字/布尔/字符串）仍按值；闭包捕获仍是值拷贝（deep copy env，
    见下 P9，既有设计不改，已在 docs/原生腿能力边界.md 写明）；cell 不回收。

判实方式：真编译 + 真运行（原生腿）+ Python 腿对拍；缺 clang 按仓内约定 skip。

反证（不写入自动化，需改 src/）：
  1) 把 runtime_typed.c 里的 cell 机制整体退回 HEAD 版本（或让 dv_class_set_member
     回到 dv_serialize_typed 路径）后重跑本文件 → A 组 P1/P2/P3/P4/P5/P6/P7/P8/P10、
     V_*、W 与 B 组 A_SAVED_EVENTS/A_CUR_EVENTS/B_* 立即转红（原生腿输出 1/0/空/丢事件）。
  2) 去掉 `dv_dict_set` 的 REF 写透 → B 组 A_SAVED_EVENTS 变 `空`、`B_S1_EVENTS=空`（红）。
  3) 还原 `转字符串` IR 分支 → 在 Apple clang 14 -O2 下 P4/P8 等 `转字符串` 断言带引号（红）。
"""
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from _native_helpers import 仓库根, skip_without_clang  # type: ignore[import]

_SRC = os.path.join(仓库根, 'src')
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

子进程口径 = dict(capture_output=True, text=True, encoding='utf-8', errors='replace')


def 写文件(目录, 文件名, 内容):
    """无 BOM 写 .light（BOM 会被词法层当字符卡住）"""
    路径 = os.path.join(目录, 文件名)
    with open(路径, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(内容)
    return 路径


def 原生腿跑(主文件, 目录, opt=2):
    from llvm.compiler import compile_light_typed  # type: ignore[import]
    exe = compile_light_typed(主文件, os.path.join(目录, '产物'), optimize_level=opt)
    结果 = subprocess.run([exe], timeout=120, cwd=目录, **子进程口径)
    return 结果.returncode, [行.strip() for 行 in 结果.stdout.splitlines() if 行.strip()]


def python腿跑(主文件, 目录):
    结果 = subprocess.run(
        [sys.executable, os.path.join(仓库根, 'cli', 'light.py'), 'run', 主文件],
        cwd=仓库根, timeout=180, **子进程口径)
    return 结果.returncode, [行.strip() for 行 in 结果.stdout.splitlines() if 行.strip()]


# ─────────────────────────────────────────────────────────────────────
# A：字段别名 / 原地修改 / 自赋值 / 参数 / 返回 / 容器内嵌对象 / 对象变量别名 / 环
# ─────────────────────────────────────────────────────────────────────
语义全表 = '''
类 会话:
  属性 事件表 等于 空
  属性 标记 等于 0
  段落 构造(标):
    设 己.事件表 为 []
    设 己.标记 为 标
  段落 记(项):
    己.事件表.追加(项)
  段落 数():
    返回 长度(己.事件表)
  段落 标():
    返回 己.标记

类 箱:
  属性 列表 等于 空
  属性 表 等于 空
  属性 子 等于 空
  段落 构造():
    设 己.列表 为 [1]
    设 己.表 为 ["a": 1]
    设 己.子 为 空

段落 加一(列表参数):
  列表参数.追加(9)

段落 造闭包(外):
  段落 内层():
    外.追加(2)
    返回 长度(外)
  返回 内层

段落 看列表(箱体):
  返回 箱体.列表

段落 主():
  设 甲 为 新建 箱()
  设 挂 为 甲.列表
  挂.追加(2)
  输出("P1=" 加上 转字符串(长度(甲.列表)))
  设 挂表 为 甲.表
  挂表["b"] 为 2
  输出("P2=" 加上 转字符串(字典获取(甲.表, "b", 0)))
  甲.表["c"] 为 3
  输出("P3=" 加上 转字符串(字典获取(甲.表, "c", 0)))
  甲.列表.追加(4)
  输出("P3B=" 加上 转字符串(长度(甲.列表)))
  设 源表 为 ["x": 1]
  甲.表 为 源表
  源表["y"] 为 9
  输出("P4=" 加上 转字符串(字典获取(甲.表, "y", 0)))
  甲.列表 为 甲.列表
  甲.列表.追加(5)
  输出("P5=" 加上 转字符串(长度(甲.列表)))
  设 会 为 新建 会话(1)
  设 持 为 新建 箱()
  持.子 为 会
  会.记(1)
  输出("P6A=" 加上 转字符串(持.子.数()))
  持.子.记(2)
  输出("P6B=" 加上 转字符串(会.数()))
  设 局部 为 [1]
  加一(局部)
  输出("P7A=" 加上 转字符串(长度(局部)))
  设 甲2 为 新建 箱()
  加一(甲2.列表)
  输出("P7B=" 加上 转字符串(长度(甲2.列表)))
  设 甲3 为 新建 箱()
  设 拿 为 看列表(甲3)
  拿.追加(7)
  输出("P8=" 加上 转字符串(长度(甲3.列表)))
  设 外 为 [1]
  设 闭 为 造闭包(外)
  闭()
  输出("P9=" 加上 转字符串(长度(外)))
  设 会话表 为 [会]
  会话表[0].记(3)
  输出("P10=" 加上 转字符串(会.数()))
  设 b 为 会
  b.记(4)
  b.标记 为 9
  输出("V_EVENTS=" 加上 转字符串(会.数()))
  输出("V_TAG=" 加上 转字符串(会.标()))
  设 环箱 为 新建 箱()
  环箱.子 为 环箱
  设 回环 为 环箱.子
  输出("CYCLE=" 加上 转字符串(长度(回环.列表)))
  设 墙 为 新建 箱()
  设 墙挂 为 墙.列表
  墙挂.追加(8)
  输出("W=" 加上 转字符串(长度(墙.列表)))
主()
'''


def test_object_field_alias_semantics_both_legs(tmp_path):
    """A：字段别名写入双方可见 + 传参/返回/容器内嵌对象/对象变量别名/环，双腿对拍。

    期望值（Python 腿语义；原生腿除 P9 外必须逐行相等）：
      P1=2 字段列表别名原地追加；
      P2=2 字段字典别名原地写键；
      P3=3 / P3B=3 直接成员原地修改；
      P4=9 源容器写入字段后改源仍可见；
      P5=4 自赋值不丢、原地追加生效（[1]→追加2→追加4 长度 3，自赋值后再追加 5 长度 4）；
      P6A=1 / P6B=2 对象字段互持共享同一对象；
      P7A=2 / P7B=2 函数参数传列表/传字段共享；
      P8=2 函数返回字段共享；
      P10=3 容器内嵌对象共享；
      V_EVENTS=4 / V_TAG=9 对象变量别名 `设 b 为 会` 双向可见；
      CYCLE 行存在且不挂死（自引用字段，仅验有界返回，不断言具体值）；
      W=2 另一实例同路径不串扰。
    P9（闭包捕获）是已知边界：捕获仍是值拷贝（R130 明确断言 deep copy env），
    原生 1 / Python 2，本用例显式断言该差异并在文档记录，不当作等同项。
    """
    目录 = str(tmp_path / '语义全表')
    os.makedirs(目录, exist_ok=True)
    主文件 = 写文件(目录, 'alias_full.light', 语义全表)
    原_rc, 原_出 = 原生腿跑(主文件, 目录)
    py_rc, py_出 = python腿跑(主文件, 目录)
    assert 原_rc == 0, '原生腿 rc=%s 输出=%s' % (原_rc, 原_出)
    assert py_rc == 0, 'Python 腿 rc=%s 输出=%s' % (py_rc, py_出)

    期望 = [
        'P1=2', 'P2=2', 'P3=3', 'P3B=3', 'P4=9', 'P5=4',
        'P6A=1', 'P6B=2', 'P7A=2', 'P7B=2', 'P8=2',
        'P9=2', 'P10=3', 'V_EVENTS=4', 'V_TAG=9', 'CYCLE=1', 'W=2',
    ]
    assert py_出 == 期望, 'Python 腿回归：%s' % py_出

    # 原生腿：除 P9 外逐行与期望一致（顺序同步）
    原生期望 = []
    for 行 in 期望:
        if 行 == 'P9=2':
            # 已知边界：闭包捕获按值拷贝（deep copy env）
            原生期望.append('P9=1')
        elif 行.startswith('CYCLE='):
            # 环场景只要求有界返回：原生腿输出可能是任意非负层数/列表长度，这里断言行存在且不崩
            原生期望.append(None)
        else:
            原生期望.append(行)
    assert len(原_出) == len(期望), '原生腿输出行数不符：%s' % 原_出
    for got, want in zip(原_出, 原生期望):
        if want is None:
            assert got.startswith('CYCLE='), got
        else:
            assert got == want, '原生腿输出不符：got=%r want=%r (全量=%s)' % (got, want, 原_出)
    # 显式钉住 P9 差异（边界记录，非等同项）
    assert 'P9=1' in 原_出 and 'P9=2' in py_出


# ─────────────────────────────────────────────────────────────────────
# B：代理保存会话模式（会话注册表 = 对象字段里的字典 + 直接对象字段）
# ─────────────────────────────────────────────────────────────────────
代理保存会话 = '''
类 会话:
  属性 会话id 等于 ""
  属性 事件 等于 空
  段落 构造(标):
    设 己.会话id 为 标
    设 己.事件 为 []
  段落 追加事件(文本):
    己.事件.追加(文本)
  段落 事件数():
    返回 长度(己.事件)
  段落 取id():
    返回 己.会话id

类 代理:
  属性 会话表 等于 空
  属性 当前会话 等于 空
  段落 构造():
    设 己.会话表 为 {}
    设 己.当前会话 为 空
  段落 保存会话(会话对象):
    字典设置(己.会话表, 会话对象.取id(), 会话对象)
    设 己.当前会话 为 会话对象
  段落 取会话(标):
    返回 字典获取(己.会话表, 标, 空)
  段落 当前事件数():
    返回 己.当前会话.事件数()

段落 主():
  设 代 为 新建 代理()
  设 原始会话 为 新建 会话("s1")
  代.保存会话(原始会话)
  原始会话.追加事件("e1")
  原始会话.追加事件("e2")
  设 读回 为 代.取会话("s1")
  输出("A_SAVED_EVENTS=" 加上 转字符串(读回.事件数()))
  输出("A_CUR_EVENTS=" 加上 转字符串(代.当前事件数()))
  设 原始会话2 为 新建 会话("s2")
  代.保存会话(原始会话2)
  原始会话2.追加事件("x")
  设 读回2 为 代.取会话("s2")
  设 读回1 为 代.取会话("s1")
  输出("B_EVENTS=" 加上 转字符串(读回2.事件数()))
  输出("B_S1_EVENTS=" 加上 转字符串(读回1.事件数()))
  字典删除(代.会话表, "s2")
  输出("C_LEN=" 加上 转字符串(长度(代.会话表)))
  设 读回1b 为 代.取会话("s1")
  输出("C_S1=" 加上 转字符串(读回1b.事件数()))
主()
'''


def test_proxy_save_session_events_not_lost(tmp_path):
    """B：复现代理模式——保存会话后对原对象追加事件，代理/注册表读回可见且多会话不串号。

    期望：A_SAVED_EVENTS=2、A_CUR_EVENTS=2（原生旧行为：0 或 空，丢事件）、
          B_EVENTS=1、B_S1_EVENTS=2（多会话互不串号）、
          C_LEN=1、C_S1=2（字典删除写透到字段字典，剩 s1 且事件仍为 2）。
    """
    目录 = str(tmp_path / '代理保存会话')
    os.makedirs(目录, exist_ok=True)
    主文件 = 写文件(目录, 'proxy_save.light', 代理保存会话)
    原_rc, 原_出 = 原生腿跑(主文件, 目录)
    py_rc, py_出 = python腿跑(主文件, 目录)
    assert 原_rc == 0, '原生腿 rc=%s 输出=%s' % (原_rc, 原_出)
    assert py_rc == 0, 'Python 腿 rc=%s 输出=%s' % (py_rc, py_出)
    期望 = ['A_SAVED_EVENTS=2', 'A_CUR_EVENTS=2', 'B_EVENTS=1', 'B_S1_EVENTS=2',
            'C_LEN=1', 'C_S1=2']
    assert py_出 == 期望, 'Python 腿回归：%s' % py_出
    assert 原_出 == 期望, '原生腿输出不符：%s' % 原_出


# ─────────────────────────────────────────────────────────────────────
# C：转字符串(方法返回字符串) 在 -O2 不走 JSON 分支（Apple clang 14 误优化回归）
# ─────────────────────────────────────────────────────────────────────
转字符串方法返回 = '''
类 人:
  属性 名称 等于 "你好"
  段落 构造():
    设 己.名称 为 "你好"
  段落 取名称():
    返回 己.名称

段落 主():
  设 对 为 新建 人()
  输出("名称=" 加上 转字符串(对.取名称()))
主()
'''


def test_tostring_of_method_return_at_O2(tmp_path):
    """C：-O2 下 `转字符串(方法返回的字符串)` 输出应为 `名称=你好`，不能被 JSON 序列化包引号。

    修复前（Apple clang 14, LLVM 14）实测 -O2 输出 `名称="你好"`、-O0 正常；
    修复后（分派收口进 dv_tostring_auto）两档均 `名称=你好`。
    """
    目录 = str(tmp_path / '转字符串方法返回')
    os.makedirs(目录, exist_ok=True)
    主文件 = 写文件(目录, 'tostr_o2.light', 转字符串方法返回)
    for opt in (0, 2):
        子目录 = 目录 + ('_o%d' % opt)
        os.makedirs(子目录, exist_ok=True)
        rc, 原_出 = 原生腿跑(主文件, 子目录, opt)
        assert rc == 0, '原生腿 -O%d rc=%s 输出=%s' % (opt, rc, 原_出)
        assert 原_出 == ['名称=你好'], '-O%d 原生腿输出不符：%s' % (opt, 原_出)
    py_rc, py_出 = python腿跑(主文件, 目录)
    assert py_rc == 0 and py_出 == ['名称=你好'], 'Python 腿：%s' % py_出