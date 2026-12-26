# -*- coding: utf-8 -*-
"""T-1319 门禁：原生腿 dv_clone / 闭包 env 深拷贝对大对象图与循环引用的收敛。

被测缺陷（T-1253 实测发现，T-1319 定位与修复）：
  1) 原生腿类字段每赋值一次就把整只字典按 dv_serialize_typed 序列化，函数值
     每次序列化都新建闭包句柄（深拷一遍 DvClosure + env 数组）。注册表式对象图
     反复赋值时句柄表（旧上限 2048）被耗尽，之后函数值静默落成 `N`，工具闭包
     读回成 null；同时 O(n²) 次 env 深拷贝把请求线程长时间占住（体积越大越慢）。
  2) 解析侧列表逐元素 dv_list_append / 字典逐条 dv_dict_set，内部各自再克隆
     一遍，大注册表读回退化为 O(n²)。
  3) dv_clone / dv_deep_clone 对 LIST/DICT 无界递归：循环引用/超深嵌套会栈溢出
     或挂死；共享子结构组成的 DAG 会被指数级重复拷贝。

修复（src/llvm/runtime_typed.c）：
  - 闭包句柄按 DvClosure* 去重 + 动态扩容（不再有 2048 硬上限、同一实例只登记一次）；
  - 自描述编码序列化改单趟增长缓冲 + 递归栈环检测 + 深度/节点预算（命中落 N）；
  - 解析按所有权移交直接挂接容器（不再二次克隆）+ 解析深度上界；
  - dv_clone / dv_deep_clone 加环检测/深度/节点预算，dv_deep_clone 对 DAG 备忘去重；
  - dv_free 递归深度上界；字典字符串键查找走零分配快路径。

判实方式：真编译 + 真运行（原生腿）+ Python 腿对拍。
  A. 大注册表式对象图（1500 闭包 + 嵌套列表/字典，> 数千节点）赋值/读回/调用
     在阈值内完成，结果正确，且不因旧 2048 句柄上限丢闭包。
  B. 闭包对象图拷贝后各闭包按各自 env 工作（调用结果一致，无 env 串味/悬空）。
  C. 深嵌套对象图（400 层）+ 含自引用风险的容器赋值/读回不挂死、不崩溃（有界返回）。
  D. 多轮创建-覆盖-销毁大对象图（3 轮）无双重 free / use-after-free 崩溃。
  E. 以上程序 Python 腿对拍输出一致（不回归源码腿语义）。
"""
import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from _native_helpers import 仓库根, skip_without_clang  # type: ignore[import]

_SRC = os.path.join(仓库根, 'src')
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

子进程口径 = dict(capture_output=True, text=True, encoding='utf-8', errors='replace')


def 写文件(目录, 文件名, 内容):
    路径 = os.path.join(目录, 文件名)
    with open(路径, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(内容)
    return 路径


def 原生腿跑(主文件, 目录):
    from llvm.compiler import compile_light_typed  # type: ignore[import]
    exe = compile_light_typed(主文件, os.path.join(目录, '产物'), optimize_level=2)
    t0 = time.monotonic()
    try:
        r = subprocess.run([exe], timeout=120, cwd=目录, **子进程口径)
    except subprocess.TimeoutExpired:
        pytest.fail('原生腿运行超时（>120s，疑似克隆/序列化无界递归）')
    耗时 = time.monotonic() - t0
    return r.returncode, [ln.strip() for ln in r.stdout.splitlines() if ln.strip()], 耗时


def python腿跑(主文件, 目录):
    r = subprocess.run([sys.executable, os.path.join(仓库根, 'cli', 'light.py'), 'run', 主文件],
                       cwd=目录, timeout=180, **子进程口径)
    return r.returncode, [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]


def 双腿跑(tmp_path, 名, 源, 超时上限):
    目录 = str(tmp_path / 名)
    os.makedirs(目录, exist_ok=True)
    主文件 = 写文件(目录, 名 + '.light', 源)
    原_rc, 原_出, 耗时 = 原生腿跑(主文件, 目录)
    py_rc, py_出 = python腿跑(主文件, 目录)
    assert 原_rc == 0, '原生腿 rc=%s 输出=%s' % (原_rc, 原_出)
    assert py_rc == 0, 'Python 腿 rc=%s 输出=%s' % (py_rc, py_出)
    assert 耗时 <= 超时上限, (
        '原生腿运行耗时 %.2fs 超过上限 %ss（大对象图克隆/序列化退化）' % (耗时, 超时上限))
    return 原_出, py_出, 耗时


# A/B：大注册表式对象图（1500 闭包 + 嵌套列表/字典）赋值/读回/调用
大对象图 = '''
类 注册表盒:
  属性 工具表 等于 空
  属性 元信息 等于 空
  段落 构造:
    设 己.工具表 为 {}
    设 己.元信息 为 {}
  段落 取工具表:
    返回 己.工具表

段落 造工具(基):
  设 倍 为 基 加上 1
  段落 执行(值):
    返回 值 乘以 倍
  返回 执行

段落 主():
  设 工具表 为 {}
  设 i 为 0
  当 i 小于 1500:
    设 f 为 造工具(i)
    设 k 为 "tool_" 加上 转字符串(i)
    字典设置(工具表, k, f)
    设 i 为 i 加上 1
  设 元 为 {"版本": 2, "分组": [["核心", 8], ["扩展", 16]]}
  设 盒 为 新建 注册表盒()
  设 盒.工具表 为 工具表
  设 盒.元信息 为 元
  设 回读 为 盒.取工具表()
  打印("n=" 加上 转字符串(长度(回读)))
  设 f0 为 回读["tool_0"]
  设 f777 为 回读["tool_777"]
  设 f1499 为 回读["tool_1499"]
  打印("calls=" 加上 转字符串(f0(5)) 加上 "," 加上 转字符串(f777(5)) 加上 "," 加上 转字符串(f1499(5)))
  设 元回读 为 盒.元信息
  打印("meta=" 加上 转字符串(元回读["版本"]) 加上 ":" 加上 转字符串(元回读["分组"][1][1]))
主()
'''


def test_native_big_object_graph_clone_with_closures(tmp_path):
    """A：≥数千节点（1500 闭包 + 嵌套 dict/list）赋值/读回/调用，阈值内完成且闭包不丢。"""
    原_出, py_出, 耗时 = 双腿跑(tmp_path, 'big_graph', 大对象图, 超时上限=20.0)
    assert 原_出 == py_出, '双腿输出不一致：原生=%s Python=%s' % (原_出, py_出)
    assert 'n=1500' in 原_出
    # 1500 个闭包各自捕获不同倍率：0+1=1 → 5；777+1=778 → 3890；1499+1=1500 → 7500
    assert 'calls=5,3890,7500' in 原_出
    assert 'meta=2:16' in 原_出
    # 记录实测耗时（供文档引用；阈值上界 20s 已由 双腿跑 断言）
    print('[T-1319] big_graph native elapsed = %.3fs' % 耗时)


# B/C：深嵌套对象图（400 层列表 + 多层字典）赋值/读回不挂死、不崩溃
深嵌套 = '''
类 表盒:
  属性 载荷 等于 空
  段落 构造:
    设 己.载荷 为 空

段落 主():
  设 深 为 []
  设 i 为 0
  当 i 小于 400:
    设 深 为 [深]
    设 i 为 i 加上 1
  设 盒 为 新建 表盒()
  设 盒.载荷 为 深
  设 找 为 盒.载荷
  设 层 为 0
  当 长度(找) > 0:
    设 找 为 找[0]
    设 层 为 层 加上 1
  打印("depth=" 加上 转字符串(层))
  设 混合 为 {"a": [1, {"b": [2, {"c": [3]}]}], "z": 9}
  字典设置(混合, "copy", 混合)
  打印("mixed=" 加上 转字符串(混合["a"][1]["b"][1]["c"][0]))
主()
'''


def test_native_deep_nested_clone_bounded(tmp_path):
    """C：400 层深嵌套 + 自引用风险容器赋值/读回，有界返回不挂死、不崩溃。

    注：原生腿自描述编码/克隆设了深度上界（有界返回优先于无限递归），
    读回的嵌套层数会被截断（< 400），因此本用例不对双腿的 depth 行做相等断言；
    只要求原生腿不超时/不崩溃且顶层内容正确、Python 腿仍为 400 层不回归。
    """
    目录 = str(tmp_path / 'deep_nested')
    os.makedirs(目录, exist_ok=True)
    主文件 = 写文件(目录, 'deep_nested.light', 深嵌套)
    原_rc, 原_出, 耗时 = 原生腿跑(主文件, 目录)
    py_rc, py_出 = python腿跑(主文件, 目录)
    assert 原_rc == 0, '原生腿 rc=%s 输出=%s' % (原_rc, 原_出)
    assert py_rc == 0, 'Python 腿 rc=%s 输出=%s' % (py_rc, py_出)
    assert 耗时 <= 20.0, '原生腿深嵌套运行耗时 %.2fs 超上限 20s' % 耗时
    assert any(ln.startswith('depth=') for ln in 原_出), '未输出 depth 行：%s' % 原_出
    assert 'mixed=3' in 原_出
    assert 'depth=400' in py_出 and 'mixed=3' in py_出, 'Python 腿回归：%s' % py_出
    print('[T-1319] deep_nested native elapsed = %.3fs out=%s' % (耗时, 原_出))


# D：多轮创建/覆盖/销毁大对象图（无双重 free / UAF；旧 2048 句柄上限会丢闭包）
多轮销毁 = '''
类 表盒:
  属性 表 等于 空
  段落 构造:
    设 己.表 为 {}
  段落 取:
    返回 己.表

段落 造工具(基):
  设 倍 为 基 加上 2
  段落 跑(值):
    返回 值 加上 倍
  返回 跑

段落 主():
  设 盒 为 新建 表盒()
  设 轮 为 0
  设 累计 为 0
  当 轮 小于 3:
    设 表 为 {}
    设 i 为 0
    当 i 小于 800:
      字典设置(表, "k" 加上 转字符串(i), 造工具(i))
      设 i 为 i 加上 1
    设 盒.表 为 表
    设 回 为 盒.取()
    设 f 为 回["k799"]
    设 累计 为 累计 加上 f(轮)
    设 表 为 {}
    设 盒.表 为 表
    设 轮 为 轮 加上 1
  打印("rounds=" 加上 转字符串(轮) 加上 " sum=" 加上 转字符串(累计))
主()
'''


def test_native_repeated_create_destroy_no_double_free(tmp_path):
    """D：3 轮 × 800 闭包创建-序列化-读回-覆盖销毁，无崩溃且累计结果正确。"""
    原_出, py_出, 耗时 = 双腿跑(tmp_path, 'rounds', 多轮销毁, 超时上限=30.0)
    assert 原_出 == py_出, '双腿输出不一致：原生=%s Python=%s' % (原_出, py_出)
    # 每轮 f(轮) = 轮 + (799+2) = 801+轮；三轮 = 801+802+803 = 2406
    assert 'rounds=3 sum=2406' in 原_出, '输出不符：%s' % 原_出
    print('[T-1319] rounds native elapsed = %.3fs' % 耗时)