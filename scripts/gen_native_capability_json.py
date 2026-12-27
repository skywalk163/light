#!/usr/bin/env python3
"""重新生成 `docs/原生腿能力清单.json`（原生腿能力清单的机读版）。

四张表（语句节点 / 表达式节点 / 内置函数 / 运行时符号）全部从源码里抽，
每条带**稳定锚点**证据。清单由 `tests/unit/test_native_leg_capability.py`
双向咬合：代码加了 JSON 没登记会红（防腐烂），JSON 写了代码没有的也会红（防吹牛）。

所以改了 codegen 的分派链 / 内置表 / `declare` 之后，跑一次本脚本即可：

    python scripts/gen_native_capability_json.py

R141-B（2026-10-12）：evidence 从「硬编码行号」改为**稳定锚点**。
旧格式 `src/llvm/codegen_typed.py:1234` 把行号当判据，codegen 每加一行、
462 条 evidence 行号全体漂移，忘记重生成就整片假红——实测（头部插 50 行）
`test_内置函数证据行号可定位` 462 条全红，而能力分文未变。现在：

  - builtin_functions：`evidence = src/llvm/codegen_typed.py:_gen_typed_builtin`
    （方法名锚点），行号降级为附加信息 `evidence_line`；
  - runtime_symbols：`evidence_declare = src/llvm/codegen_typed.py`（文件锚点，
    declare 散落在多个方法里，精确指针是条目名本身）、
    `evidence_define = src/llvm/runtime_typed.c:<符号名>`（定义锚点），
    行号降级为 `evidence_declare_line` / `evidence_define_line`。

`*_line` 字段是生成时的行号快照，**仅供人看、不参与任何判据**（测试按锚点校验，
`--check` 也比对剥掉行号后的语义内容）。

新增 `--check` 模式（B2 保底、B3 接 CI）：用当前源码重算一遍，与已落盘产物
比对**语义内容**（行号快照除外），不一致就列出漂移项并非 0 退出——
「改了 codegen 忘记重生成」在 CI 里自动红：

    python scripts/gen_native_capability_json.py --check

（第七轮 B7 交付。原名 `_taskB7_gen_json.py`——`_taskB7_` 是按规程收尾要删掉的
临时前缀，而这脚本是长期要留的工具，所以合并期改成了正式名字。）
"""
import argparse
import copy
import datetime
import json
import re
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _snapshot_meta() -> tuple:
    """T-0792：快照日期与 commit 不许再手写死，每次重生成按当天/HEAD 更新。"""
    date = datetime.date.today().isoformat()
    try:
        commit = subprocess.check_output(
            ['git', '-C', BASE, 'rev-parse', '--short=12', 'HEAD'],
            text=True, encoding='utf-8').strip()
    except Exception:  # noqa: BLE001 - 无 git 环境退回 unknown
        commit = 'unknown'
    return date, commit
CG = os.path.join(BASE, 'src', 'llvm', 'codegen_typed.py')
RT = os.path.join(BASE, 'src', 'llvm', 'runtime_typed.c')
OUT = os.path.join(BASE, 'docs', '原生腿能力清单.json')

CG_REL = 'src/llvm/codegen_typed.py'
RT_REL = 'src/llvm/runtime_typed.c'

# 内置名证据的方法锚点：_gen_typed_builtin 方法体即内置表的唯一注册处。
BUILTIN_METHOD = '_gen_typed_builtin'

# L-217 值所有权原语的溯源注记（人工补充的能力说明）。生成器是清单的唯一来源，
# 人工注记也必须由生成器产出——否则每次重生成都会把它们抹掉，--check 会把
# 「落盘多出该键」算成漂移（T-0243：不许为了变绿把 note 信息删掉）。
RUNTIME_NOTES = {
    'dv_copy_own': 'L-217 E1：具名槽赋值（从别槽复制）',
    'dv_mark': 'L-217 乙：语句入口记临时表长度',
    'dv_move': 'L-217 E1：具名槽赋值（私有副本）',
    'dv_own': 'L-217 乙：临时值提升为 OWNED',
    'dv_reset': 'L-217 乙：语句出口整链回收 ARENA 临时值',
    'dv_ret_finalize': 'L-217 E5：返回值收口为调用方私有 OWNED',
    'dv_slot_release': 'L-217 V2：具名槽出口释放私有 OWNED',
    'dv_slots_zero': 'L-217：临时槽位池整池零初始化',
    'dv_str_immortal': 'L-217 丙：字面量零分配（直接指向 IMMORTAL 常量池）',
    'dv_str_tmp': 'L-217 乙：表达式临时串分配（挂语句级临时表）',
    'dv_take': 'L-217 E1：形参槽写入（不释放旧值）',
    'dv_take_copy': 'L-217 E1：形参槽写入（复制来源）',
    'dv_temp_release': 'L-217：单临时槽清扫',
    'dv_temp_release_at': 'L-217：按池下标清扫临时槽（支配安全）',
    'dv_temp_slots_release': 'L-217：区间批量清扫',
}

# T-1329：Python 腿/地板有、原生腿暂不支持的内建名偏离清单（逐条显式登记，禁止通配符/整类豁免）。
# 口径：name = Python 腿/地板内建名（四权威来源并集，见 tools/内置名清单.py::floor_builtin_names）；
#       reason = 原生腿暂不支持的现状归因；fallback = 原生腿上的替代写法（无等价如实写）。
# 门禁 tests/unit/test_native_builtin_manifest_gate.py：
#   * Python 腿/地板内建 ⊆ 原生实际分派面 ∪ 偏离清单（新增未同步且未登记 → 红）；
#   * 偏离条目若已被原生实际分派面支持 → 红（防陈旧豁免）；* 通配符/空字段/重复名 → 红。
BUILTIN_DEVIATIONS = [
    {'name': 'FFI禁用调试', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': 'FFI获取日志', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': 'FFI调试', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': 'FFI错误', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': 'JSON.序列化', 'reason': 'unified 腿 builtin_map 的带点属性式 key；原生腿按函数名分派，不认 `JSON.序列化` 形态', 'fallback': '序列化JSON(...)'},
    {'name': 'JSON.解析', 'reason': 'unified 腿 builtin_map 的带点属性式 key；原生腿按函数名分派，不认 `JSON.解析` 形态', 'fallback': '解析JSON(...)'},
    {'name': 'json.序列化', 'reason': 'unified 腿 builtin_map 的带点属性式 key；原生腿按函数名分派，不认 `json.序列化` 形态', 'fallback': '序列化JSON(...)'},
    {'name': 'json.解析', 'reason': 'unified 腿 builtin_map 的带点属性式 key；原生腿按函数名分派，不认 `json.解析` 形态', 'fallback': '解析JSON(...)'},
    {'name': 'unwrap', 'reason': 'Python 腿映射 _light_unwrap；原生腿未注册', 'fallback': '判空后用 字典取值 / 下标访问 取值'},
    {'name': '串', 'reason': 'BUILTIN_TYPES 类型名兼 Python 腿别名（映射 转字符串）；原生腿未注册', 'fallback': '转字符串(...) 或类型名 字符串'},
    {'name': '任意', 'reason': 'BUILTIN_TYPES 类型名（Python 腿映射 any）；原生腿无 any 内建，`任意` 仅类型注解', 'fallback': '类型注解可省或写 任意；运行时无对应值'},
    {'name': '众数', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '用循环对列表手写统计'},
    {'name': '位域获取', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '位域设置', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '余', 'reason': 'unified 腿映射 slice(1, None)；原生腿未注册该别名', 'fallback': '切片 x[1:]（原生 IndexAccess 已支持切片）'},
    {'name': '全部', 'reason': 'Python 腿映射 all；原生腿未注册', 'fallback': '用 遍历 + 如果 手写判断'},
    {'name': '典', 'reason': 'BUILTIN_TYPES 类型名；原生腿未注册该别名', 'fallback': '字典'},
    {'name': '写入', 'reason': 'Python 腿别名（映射 写入文件）；原生腿只注册 写入文件', 'fallback': '写入文件(...)'},
    {'name': '分割扩展名', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '无原生等价；用 文件名/查找子串 + 截取 手写'},
    {'name': '分割路径', 'reason': 'stdlib/builtins 地板函数；原生腿只有 目录名/文件名 两个路径拆分内建', 'fallback': '目录名(路径) / 文件名(路径)'},
    {'name': '分配内存', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '切分', 'reason': 'Python 腿 lambda（无 sep 时 list(x)，否则 x.split(sep)）；原生腿未注册', 'fallback': '无分隔符用列表推导 `[c 遍历 串]`；有分隔符用 分割字符串(...)'},
    {'name': '列出文件', 'reason': 'Python 腿映射 列出文件；原生腿只注册 列出目录', 'fallback': '列出目录(...)'},
    {'name': '列表反转', 'reason': 'stdlib/builtins 地板函数；原生腿只注册 反转（同为列表反转）', 'fallback': '反转(列表)'},
    {'name': '创建临时目录', 'reason': 'Python 腿映射 _light_builtin.创建临时目录；原生腿未注册', 'fallback': '创建目录(路径)（路径用 当前目录 + 随机数/时间戳 拼）'},
    {'name': '创建函数指针', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '创建回调', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '创建数组', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '创建枚举', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '创建类型别名', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '创建结构体值', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '创建联合体', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '到字符串', 'reason': 'Python 腿别名（映射 转字符串）；原生腿未注册该别名', 'fallback': '转字符串(...)'},
    {'name': '到数字', 'reason': 'Python 腿别名（映射 转浮点）；原生腿未注册该别名', 'fallback': '转浮点(...) 或 转整数(...)'},
    {'name': '刷新输出', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '无原生等价（原生输出为行缓冲/即时）'},
    {'name': '印', 'reason': 'Python 腿别名（映射 print）；原生腿只注册 打印/输出/print 等', 'fallback': '打印(...) 或 print(...)'},
    {'name': '去空白', 'reason': 'stdlib/builtins 地板函数（去除空白 的别名）；原生腿未注册该别名', 'fallback': '去除空白(...) 或 strip(...)'},
    {'name': '去重', 'reason': 'Python 腿 lambda（set/dict.fromkeys）；原生腿未注册', 'fallback': '遍历 + 列表包含 手写去重'},
    {'name': '去除右侧空白', 'reason': 'stdlib/builtins 地板函数；原生腿只注册 rstrip', 'fallback': 'rstrip(...)'},
    {'name': '去除左侧空白', 'reason': 'stdlib/builtins 地板函数；原生腿只注册 lstrip', 'fallback': 'lstrip(...)'},
    {'name': '反余弦', 'reason': 'Python 腿映射 math.acos；原生腿数学族只注册 sin/cos/sqrt/abs/pow/floor/ceil/mod/log/exp/round/min/max', 'fallback': '无原生等价（可留 Python 腿）'},
    {'name': '反序列化', 'reason': 'Python 腿映射 解析JSON；原生腿未注册该别名', 'fallback': '解析JSON(...)'},
    {'name': '反正切', 'reason': 'Python 腿映射 math.atan；原生腿数学族未注册', 'fallback': '无原生等价（可留 Python 腿）'},
    {'name': '反正切2', 'reason': 'Python 腿映射 math.atan2；原生腿数学族未注册', 'fallback': '无原生等价（可留 Python 腿）'},
    {'name': '反正弦', 'reason': 'Python 腿映射 math.asin；原生腿数学族未注册', 'fallback': '无原生等价（可留 Python 腿）'},
    {'name': '取地址', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '变长参数调用', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '圆周率', 'reason': 'stdlib/builtins 地板常量；原生腿未注册该常量内建', 'fallback': '直接写字面量 3.141592653589793'},
    {'name': '子串', 'reason': 'Python 腿别名（映射 截取）；原生腿未注册该别名', 'fallback': '截取(...) 或 字符串截取(...)'},
    {'name': '字典值列表', 'reason': 'stdlib/builtins 地板函数；原生腿只注册 字典键列表/字典获取', 'fallback': '遍历 字典键列表 + 字典获取 手写'},
    {'name': '字典取值', 'reason': 'stdlib/builtins 地板函数；原生腿只注册 字典获取/字典取值 的对应名 字典获取', 'fallback': '字典获取(字典, 键)'},
    {'name': '字典项列表', 'reason': 'stdlib/builtins 地板函数；原生腿只注册 字典键列表/字典获取', 'fallback': '遍历 字典键列表 + 字典获取 组对 手写'},
    {'name': '字段偏移', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '字符串全数字', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '逐字符用 是数字(...) 判断手写'},
    {'name': '字符串分割', 'reason': 'Python 腿别名（映射 分割字符串）；原生腿未注册该别名', 'fallback': '分割字符串(...) 或 str_split(...)'},
    {'name': '字符串反转', 'reason': 'stdlib/builtins 地板函数；原生腿未注册（原生 反转 只用于列表）', 'fallback': '用循环逐字拼接手写'},
    {'name': '字符串对齐右', 'reason': 'stdlib/builtins 地板函数；原生腿只注册 rjust/右对齐 等英文与短名', 'fallback': 'rjust(串, 宽度[, 填充])'},
    {'name': '字符串对齐居中', 'reason': 'stdlib/builtins 地板函数；原生腿只注册 center', 'fallback': 'center(串, 宽度[, 填充])'},
    {'name': '字符串对齐左', 'reason': 'stdlib/builtins 地板函数；原生腿只注册 ljust/左对齐', 'fallback': 'ljust(串, 宽度[, 填充])'},
    {'name': '字符串替换', 'reason': 'Python 腿别名（映射 替换字符串）；原生腿未注册该别名', 'fallback': '替换字符串(...) 或 替换(...)'},
    {'name': '字符串计数', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '用 查找子串 + 循环 手写统计'},
    {'name': '字节转结构体', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '字节长度', 'reason': 'stdlib/builtins 地板函数；原生腿未注册（长度 仅字符串/列表）', 'fallback': '无原生等价；解码后用 长度(...)'},
    {'name': '定义宏', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '小数', 'reason': 'BUILTIN_TYPES 类型名；原生腿未注册该别名', 'fallback': '浮点数 或 转浮点(...)'},
    {'name': '布尔', 'reason': 'BUILTIN_TYPES 类型名（Python 腿映射 bool）；原生腿未注册该别名', 'fallback': '转布尔(...) 或 bool(...)'},
    {'name': '常量时间比较', 'reason': 'stdlib/builtins 地板函数（密码学常量时间比较）；原生腿未注册', 'fallback': '无原生等价（用 == 普通比较，不保证常量时间）'},
    {'name': '平均数', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '用 求和(...) / 长度(...) 手写'},
    {'name': '平方', 'reason': 'Python 腿 lambda x: x*x；原生腿未注册该别名', 'fallback': 'x * x 或 pow(x, 2)'},
    {'name': '并发等待', 'reason': 'Python 腿映射 asyncio.gather；原生腿协程调度用 创建任务/异步睡眠/等待线程，无 asyncio.gather 等价', 'fallback': '用 创建任务(...) + 循环等待 done() 手写'},
    {'name': '序列化', 'reason': 'Python 腿映射 序列化JSON；原生腿未注册该别名', 'fallback': '序列化JSON(...)'},
    {'name': '弧度转角度', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '用 乘 180/圆周率 手写换算'},
    {'name': '归约', 'reason': 'Python 腿映射 functools.reduce；原生腿未注册（见 docs/原生腿能力边界.md）', 'fallback': '用循环手写累加'},
    {'name': '打包', 'reason': 'Python 腿映射 zip；原生腿未注册', 'fallback': '用索引循环手写并排取值'},
    {'name': '打印输出', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '打印(...)（标准输出）'},
    {'name': '打印错误', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '无原生等价（原生无 stderr 专用内建）'},
    {'name': '扩展名', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '无原生等价；用 查找子串(".") + 截取 手写'},
    {'name': '折叠', 'reason': 'Python 腿映射 functools.reduce；原生腿未注册', 'fallback': '用循环手写累加'},
    {'name': '拼接', 'reason': 'Python 腿 lambda join；原生腿未注册该别名', 'fallback': '连接字符串(元素列表, 分隔符) 或 str_join(...)'},
    {'name': '指针偏移', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '数', 'reason': 'BUILTIN_TYPES 类型名（统一数值）；原生腿只注册 整数/浮点数 两个具体类型名', 'fallback': '整数 / 浮点数 或 转整数/转浮点'},
    {'name': '整', 'reason': 'Python 腿别名（映射 转整数）；原生腿未注册该别名', 'fallback': '转整数(...) 或类型名 整数'},
    {'name': '断言', 'reason': 'Python 腿映射 _light_assert；原生腿未注册可调用内建，但有语句层 断言 语句（AssertStmt）', 'fallback': '用语句 `断言 条件。`（语句层已支持）'},
    {'name': '映射', 'reason': 'Python 腿映射 map；原生腿未注册', 'fallback': '用 遍历 + 列表追加 手写'},
    {'name': '是数字符', 'reason': 'Python 腿别名（映射 是数字）；原生腿未注册该别名', 'fallback': '是数字(...)'},
    {'name': '显示', 'reason': 'Python 腿别名（映射 print）；原生腿未注册该别名', 'fallback': '打印(...)'},
    {'name': '显示宽度', 'reason': 'Python 腿映射 _light_builtin.显示宽度；原生腿未注册', 'fallback': '无原生等价'},
    {'name': '替换字符串次数', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '无原生等价；用 查找子串/截取 手写'},
    {'name': '最大公约数', 'reason': 'Python 腿映射 math.gcd；原生腿数学族未注册', 'fallback': '用 取模 + 循环 手写'},
    {'name': '末', 'reason': 'Python 腿 lambda x: x[-1]；原生腿未注册该别名', 'fallback': '索引访问 x[-1]'},
    {'name': '枚举', 'reason': 'Python 腿映射 enumerate；原生腿未注册', 'fallback': '用 计数 变量 + 遍历 手写'},
    {'name': '查找库', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '样本方差', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '用循环对列表手写'},
    {'name': '样本标准差', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '用循环对列表手写'},
    {'name': '次方', 'reason': 'Python 腿映射 pow；原生腿只注册 pow/幂，未注册 次方 别名', 'fallback': 'pow(x, y) 或 幂(x, y)'},
    {'name': '正切', 'reason': '原生腿未注册 正切（只注册了 正弦/余弦 与 sin/cos）', 'fallback': '无原生等价（可留 Python 腿）'},
    {'name': '求最大', 'reason': 'Python 腿映射 max；原生腿只注册 max，未注册 求最大 别名', 'fallback': 'max(...)'},
    {'name': '求最小', 'reason': 'Python 腿映射 min；原生腿只注册 min，未注册 求最小 别名', 'fallback': 'min(...)'},
    {'name': '注册回调', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '注销回调', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '洗牌', 'reason': 'Python 腿 lambda random.sample；原生腿未注册', 'fallback': '用 随机整数 + 列表元素交换 手写'},
    {'name': '浮数', 'reason': 'BUILTIN_TYPES 类型名；原生腿未注册该别名', 'fallback': '浮点数 或 转浮点(...)'},
    {'name': '皆空', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '遍历列表逐个 是空(...) 手写'},
    {'name': '移动文件系统', 'reason': 'Python 腿映射 _light_builtin.移动文件系统；原生腿未注册', 'fallback': '重命名文件(...)（同文件系统移动）或 复制文件+删除文件'},
    {'name': '空', 'reason': 'BUILTIN_TYPES 类型名/值字面量；原生腿 `空` 字面量由语法直接支持，未注册为可调用内建', 'fallback': '字面量 `空`；判空用 是空(...)/is_null(...)'},
    {'name': '立方', 'reason': 'Python 腿 lambda x: x*x*x；原生腿未注册该别名', 'fallback': 'x * x * x 或 pow(x, 3)'},
    {'name': '筛选', 'reason': 'Python 腿映射 filter；原生腿未注册', 'fallback': '用 遍历 + 如果 + 列表追加 手写'},
    {'name': '系统错误码', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '累积和', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '用循环 + 列表追加 手写'},
    {'name': '结构体大小', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '结构体转字节', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '自然常数', 'reason': 'stdlib/builtins 地板常量；原生腿未注册该常量内建', 'fallback': '直接写字面量 2.718281828459045'},
    {'name': '获取回调', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '获取宏', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '获取平台', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '角度转弧度', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '用 乘 圆周率/180 手写换算'},
    {'name': '解包', 'reason': 'Python 腿映射 _light_unwrap；原生腿未注册', 'fallback': '用 字典取值 / 下标访问 取字段'},
    {'name': '解引用', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '解析库路径', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '设指针值', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '设系统错误码', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '设置数组', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '试转整数', 'reason': 'stdlib/builtins 地板函数（解析失败返回缺省）；原生腿未注册', 'fallback': '用 尝试/捕获 包 转整数(...) 手写'},
    {'name': '试转浮点', 'reason': 'stdlib/builtins 地板函数（解析失败返回缺省）；原生腿未注册', 'fallback': '用 尝试/捕获 包 转浮点(...) 手写'},
    {'name': '转成字符串', 'reason': 'Python 腿别名（映射 转字符串）；原生腿未注册该别名', 'fallback': '转字符串(...)'},
    {'name': '转换字符串', 'reason': 'Python 腿别名（映射 转字符串）；原生腿未注册该别名', 'fallback': '转字符串(...)'},
    {'name': '转数字', 'reason': 'Python 腿别名（映射 转浮点）；原生腿未注册该别名', 'fallback': '转浮点(...) 或 转整数(...)'},
    {'name': '转标题', 'reason': 'stdlib/builtins 地板函数；原生腿未注册', 'fallback': '无原生等价；可用 转大写 手写或留 Python 腿'},
    {'name': '释放内存', 'reason': 'FFI/ctypes 专属（Python 腿映射到 _light_ffi.*）；原生腿直接生成 LLVM IR 并静态链接 runtime_typed.c，不提供动态 FFI 层', 'fallback': '无原生等价（FFI 仅 Python 腿）'},
    {'name': '阶乘', 'reason': 'Python 腿映射 math.factorial / 地板函数；原生腿未注册', 'fallback': '用循环手写'},
    {'name': '限时', 'reason': 'Python 腿映射 asyncio.wait_for；原生腿协程调度无该内建', 'fallback': '无原生等价（可留 Python 腿）'},
    {'name': '随机', 'reason': 'Python 腿 lambda random.random()；原生腿随机族只有 随机数/随机整数/随机位/随机字节/设置随机种子', 'fallback': '随机数()'},
    {'name': '随机UUID', 'reason': 'stdlib/builtins 地板函数；原生腿未注册（只有 UUID3/UUID5 生成）', 'fallback': '无原生等价；可用 随机字节 拼 UUID 或留 Python 腿'},
    {'name': '随机浮点', 'reason': 'stdlib/builtins 地板函数；原生腿随机族未注册该别名', 'fallback': '随机数()（原生随机数即浮点）'},
    {'name': '随机选择', 'reason': 'stdlib/builtins 地板函数；原生腿随机族未注册', 'fallback': '用 随机整数(0, 长度-1) + 索引 手写'},
    {'name': '集', 'reason': 'BUILTIN_TYPES 类型名；原生腿无一等集合类型', 'fallback': '用 列表/字典 替代'},
    {'name': '集合', 'reason': 'BUILTIN_TYPES 类型名（Python 腿映射 set）；原生腿无一等集合类型', 'fallback': '用 列表 + 列表包含 手写去重/成员判断'},
    {'name': '首', 'reason': 'Python 腿 lambda x: x[0]；原生腿未注册该别名', 'fallback': '索引访问 x[0]'},
    {'name': '首个完成', 'reason': 'Python 腿映射 asyncio.wait；原生腿协程调度无该内建', 'fallback': '用 创建任务(...) + 轮询 done() 手写'},
]


def extract_native_dispatch_names(cg_src: str) -> set:
    """原生腿内建派发表（与 JSON builtin_functions 表同口径）：
    `_gen_typed_builtin` 方法体里 `if name in (...)` 元组注册名 + TLS 中英文别名元组。
    """
    start, end = get_method_range(cg_src, BUILTIN_METHOD)
    if not start:
        return set()
    method_src = '\n'.join(cg_src.split('\n')[start - 1:end - 1])
    names = set()
    for m in re.finditer(r"if name in \(([^)]*)\)", method_src):
        names.update(re.findall(r"'([^']+)'", m.group(1)))
    for m in re.finditer(r"\('([^']+)',\s*'([^']+)'\):\s*'([^']+)'", method_src):
        names.add(m.group(1))
        names.add(m.group(2))
    return names


def extract_native_supported_names(cg_src: str) -> set:
    """原生腿实际分派面 = 派发表 ∪ 额外形态（`name == '...'` 单名比较、
    带前缀条件的 `name in (...)`，如 `if not args and name in (...)`）。
    偏离清单「陈旧豁免」判据以该集合为准。"""
    start, end = get_method_range(cg_src, BUILTIN_METHOD)
    if not start:
        return set()
    method_src = '\n'.join(cg_src.split('\n')[start - 1:end - 1])
    names = set(extract_native_dispatch_names(cg_src))
    for m in re.finditer(r"\bname\s+in\s*\(([^)]+)\)", method_src):
        names.update(re.findall(r"'([^']+)'", m.group(1)))
    for m in re.finditer(r"\bname\s*==\s*'([^']+)'", method_src):
        names.add(m.group(1))
    return names


_WILDCARD_CHARS = ('*', '?', '＊', '？', '/')


def validate_builtin_deviations(entries, native_supported) -> list:
    """T-1329 偏离清单静态校验：字段齐全非空、无通配符/整类豁免、无重名、无陈旧豁免。"""
    errs = []
    seen = set()
    if not isinstance(entries, list) or not entries:
        return ['builtin_deviations.entries 必须是非空列表']
    for i, e in enumerate(entries):
        if not isinstance(e, dict):
            errs.append(f'entries[{i}]: 不是对象')
            continue
        name = e.get('name')
        if not isinstance(name, str) or not name.strip():
            errs.append(f'entries[{i}]: name 为空')
            continue
        if any(ch in name for ch in _WILDCARD_CHARS) or 're:' in name or name.lower() in ('all', 'any', 'todo'):
            errs.append(f'{name}: 偏离清单禁止通配符/整类豁免')
        for fld in ('reason', 'fallback'):
            v = e.get(fld)
            if not isinstance(v, str) or not v.strip():
                errs.append(f'{name}: {fld} 为空')
        if name in seen:
            errs.append(f'{name}: 重复条目')
        seen.add(name)
        if name in native_supported:
            errs.append(f'{name}: 已被原生腿支持，属于陈旧豁免（应删条目或从偏离清单移除）')
    return errs

def get_method_range(src, name):
    lines = src.split('\n')
    start = None
    for i, line in enumerate(lines):
        if f'def {name}(' in line:
            start = i
            break
    if start is None:
        return None, None
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].startswith('    def ') and not lines[i].startswith('        '):
            end = i
            break
    return start + 1, end + 1


def build_payload():
    """从源码抽取四张表，组装能力清单 dict（不落盘）。"""
    with open(CG, encoding='utf-8') as f:
        cg_lines = f.readlines()
    cg_src = ''.join(cg_lines)

    with open(RT, encoding='utf-8') as f:
        rt_lines = f.readlines()

    # 1. Statement nodes
    # L-217（R161-B）之后 _gen_statement 只剩 try/finally 壳，真正的 isinstance
    # 分派链在 _gen_statement_inner。锚到壳上会抽成 0 条语句（--check 仍然自洽，
    # 但 test_native_leg_capability 与 JSON 静默分叉）。优先锚内层。
    stmt_method = ('_gen_statement_inner' if 'def _gen_statement_inner(' in cg_src
                   else '_gen_statement')
    stmt_start, stmt_end = get_method_range(cg_src, stmt_method)
    stmt_body_lines = cg_lines[stmt_start-1:stmt_end-1] if stmt_start else []
    stmt_types = set()
    for line in stmt_body_lines:
        for m in re.finditer(r'isinstance\(stmt, ast\.([A-Za-z_]\w*)', line):
            stmt_types.add(m.group(1))

    # 2. Expression nodes
    expr_start, expr_end = get_method_range(cg_src, '_gen_expression')
    expr_body_lines = cg_lines[expr_start-1:expr_end-1] if expr_start else []
    expr_types = set()
    for line in expr_body_lines:
        for m in re.finditer(r'isinstance\(expr, ast\.([A-Za-z_]\w*)', line):
            expr_types.add(m.group(1))

    # 3. Builtin functions with absolute line numbers
    builtin_start, builtin_end = get_method_range(cg_src, BUILTIN_METHOD)
    builtin_lines = cg_lines[builtin_start-1:builtin_end-1] if builtin_start else []
    builtins = {}

    # `if name in (...)` 名单可能跨多行（如异常类名单），逐行正则整行都配不上整条，
    # 会静默漏掉那一整批内置名（R10-11b 实测：重生成把 22 个异常内置名弄丢）。
    # 改成整段扫描；证据行号记**名字真正所在的那一行**——能力测试要求那一行文本里
    # 含该名字，记 `if name in (` 的起始行会让同批后续行的名字行号校验失败。
    if builtin_start:
        方法基址 = sum(len(l) for l in cg_lines[:builtin_start - 1])
        方法文本 = ''.join(builtin_lines)
        for m in re.finditer(r"if name in \(([^)]*)\)", 方法文本):
            names = re.findall(r"'([^']+)'", m.group(1))
            for n in names:
                if n in builtins:
                    continue
                i = m.group(1).find(f"'{n}'")
                abs_off = 方法基址 + m.start(1) + i
                builtins[n] = cg_src.count('\n', 0, abs_off) + 1

    for i, line in enumerate(builtin_lines):
        m2 = re.search(r"\('([^']+)',\s*'([^']+)'\):\s*'([^']+)'", line)
        if m2:
            cn, en, cfunc = m2.groups()
            for n in [cn, en]:
                if n not in builtins:
                    builtins[n] = builtin_start + i

    # 4. Runtime symbols
    runtime_symbols = {}
    for i, line in enumerate(cg_lines):
        m = re.search(r"'declare\s+\S+\s+@(\w+)\s*\(", line)
        if m:
            sym = m.group(1)
            if sym not in runtime_symbols:
                runtime_symbols[sym] = {'cg_line': i + 1}

    for sym in list(runtime_symbols.keys()):
        if sym in ('setjmp', '_setjmp', '__intrinsic_setjmpex', 'isspace', 'isalpha', 'toupper', 'tolower', 'strlen', 'strcmp', 'malloc', 'free', 'memcpy'):
            runtime_symbols[sym]['rt_line'] = 'C-library'
            continue
        pattern = re.compile(rf'^(?:[\w\s\*]+)\s+{re.escape(sym)}\s*\(')
        for i, line in enumerate(rt_lines):
            if pattern.match(line.rstrip()):
                runtime_symbols[sym]['rt_line'] = i + 1
                break

    # --- Categorization ---

    def categorize_builtin(name):
        socket_kw = {'socket', 'socket_create', 'socket_connect', 'socket_send', 'socket_recv',
                     'socket_close', 'socket_last_error', 'socket_last_error_code',
                     '创建socket', '连接socket', '发送socket', '接收socket', '关闭socket',
                     'socket错误', 'socket错误码'}
        poller_kw = {'poller_create', 'poller_destroy', 'poller_register', 'poller_wait',
                     'poller_last_error', 'poller_backend', 'poller_count',
                     '创建poller', '销毁poller', '注册poller', 'poller错误', 'poller后端', 'poller计数'}
        eventloop_kw = {'run_event_loop', '运行事件循环', 'sleep', '睡眠', 'await_io'}
        tls_kw = {'tls_wrap', 'tls_handshake', 'tls_want_event', 'tls_is_ready', 'tls_flush',
                  'tls_send', 'tls_send_n', 'tls_recv', 'tls_recv_status', 'tls_free',
                  'tls_set_verify', 'tls_add_trusted_cert', 'tls_last_error',
                  '包装tls', '握手tls', '等待事件tls', '就绪tls', '冲刷tls', '发送tls',
                  '发送tls长度', '接收tls', '接收状态tls', '释放tls', '校验tls',
                  '信任证书tls', '错误tls'}
        io_kw = {'输出', '打印', 'input', '输入'}
        file_kw = {'file_exists', 'path_exists', 'read_file', 'load_file', '_读文件',
                   'write_file', 'save_file', 'append_file', 'write_append',
                   'file_size', 'delete_file', 'remove_file', 'list_dir', 'dir_list',
                   'mkdir', 'rmdir', 'rename_file', 'copy_file', 'is_file', 'is_dir',
                   '文件存在', '读取文件', '写入文件', '追加文件', '文件大小', '删除文件', '列出目录'}
        math_kw = {'sin', 'cos', 'sqrt', 'abs', 'pow', 'floor', 'ceil', 'mod',
                   'tan', 'asin', 'acos', 'atan', 'atan2', 'log', 'log2', 'log10',
                   'exp', 'round', 'trunc', 'sign', 'hypot', 'degrees', 'radians',
                   'min', 'max', 'gcd', 'lcm',
                   '正弦', '余弦', '平方根', '绝对值', '幂', '向下取整', '向上取整', '取模'}
        string_kw = {'substr', 'substring', 'find', 'str_find', 'upper', 'to_upper',
                     'lower', 'to_lower', 'trim', 'strip', 'replace', 'str_replace',
                     'split', 'str_split', 'join', 'str_join', 'implode',
                     'str_repeat', 'str_contains', 'str_starts_with', 'str_ends_with',
                     'str_count', 'str_rjust', 'str_ljust', 'str_center', 'str_reverse',
                     '截取', '查找', '大写', '小写', '去除空格', '替换', '分割', '连接字符串'}
        list_kw = {'new_list', 'list', 'append', 'contains', 'insert', 'remove',
                   'set', 'list_set', 'index_of', 'list_index', 'list_contains',
                   'reverse', 'list_reverse', 'sort', 'list_sort',
                   '新建', '新建列表', '列表创建', '列', '列表', '创建列表', '列表追加',
                   '包含', '列表包含', '插入', '删除', '设置', '索引查找',
                   '反转', '排序', '列表获取', '字符串获取', '获取', '索引'}
        dict_kw = {'dict', '字典', '新建字典', '创建字典', '字典创建', '字典设置',
                   '字典添加', '字典获取', '字典包含键', '字典有键', '字典键', '字典键列表'}
        type_kw = {'int', 'to_int', 'float', 'to_float', 'to_bool', 'bool',
                   'to_string', 'isinstance', 'instance_of', 'type', 'typeof',
                   'type_name', '整数', '转整数', '浮点数', '转浮点', '转布尔',
                   '转文本', '转字符串', '转串', '是实例', '是否实例', '是类实例',
                   '取类型', '获取类型', '类型名'}
        sys_kw = {'timestamp', 'getenv', 'get_env', 'setenv', 'set_env',
                  'getcwd', 'cwd', 'chdir', 'cd', 'system', 'exec',
                  'exit', 'argv', 'args',
                  '时间戳', '时间', '环境变量', '设置环境变量', '当前目录',
                  '切换目录', '执行命令', '退出程序', '退出', '参数列表'}
        null_kw = {'is_null', 'null?', 'null_coalesce', '??', 'safe_get', '?.',
                   '是空', '空合并', '安全获取'}

        if name in socket_kw: return 'Socket'
        if name in poller_kw: return 'Poller'
        if name in eventloop_kw: return 'EventLoop'
        if name in tls_kw: return 'TLS'
        if name in io_kw: return 'IO'
        if name in file_kw: return 'File'
        if name in math_kw: return 'Math'
        if name in string_kw: return 'String'
        if name in list_kw: return 'List'
        if name in dict_kw: return 'Dict'
        if name in type_kw: return 'Type'
        if name in sys_kw: return 'System'
        if name in null_kw: return 'NullSafety'
        return 'Other'

    def find_runtime_symbol(name):
        m = {
            '输出': 'dv_println', '打印': 'dv_println', '输入': 'dv_input',
            '时间戳': 'dv_timestamp', '时间': 'dv_timestamp',
            '创建socket': 'dv_socket_create', 'socket_create': 'dv_socket_create',
            '连接socket': 'dv_socket_connect', 'socket_connect': 'dv_socket_connect',
            '发送socket': 'dv_socket_send', 'socket_send': 'dv_socket_send',
            '接收socket': 'dv_socket_recv', 'socket_recv': 'dv_socket_recv',
            '关闭socket': 'dv_socket_close', 'socket_close': 'dv_socket_close',
            'socket错误': 'dv_socket_last_error', 'socket_last_error': 'dv_socket_last_error',
            'socket错误码': 'dv_socket_last_error_code', 'socket_last_error_code': 'dv_socket_last_error_code',
            '创建poller': 'dv_poller_create', 'poller_create': 'dv_poller_create',
            '销毁poller': 'dv_poller_destroy', 'poller_destroy': 'dv_poller_destroy',
            '注册poller': 'dv_poller_register', 'poller_register': 'dv_poller_register',
            'poller_wait': 'dv_poller_wait',
            'poller错误': 'dv_poller_last_error', 'poller_last_error': 'dv_poller_last_error',
            'poller后端': 'dv_poller_backend', 'poller_backend': 'dv_poller_backend',
            'poller计数': 'dv_poller_count', 'poller_count': 'dv_poller_count',
            '运行事件循环': 'dv_scheduler_run_event_loop', 'run_event_loop': 'dv_scheduler_run_event_loop',
            '睡眠': 'dv_coro_sleep', 'sleep': 'dv_coro_sleep',
            'await_io': 'dv_coro_await_io',
            '包装tls': 'dv_tls_wrap', 'tls_wrap': 'dv_tls_wrap',
            '握手tls': 'dv_tls_handshake', 'tls_handshake': 'dv_tls_handshake',
            '等待事件tls': 'dv_tls_want_event', 'tls_want_event': 'dv_tls_want_event',
            '就绪tls': 'dv_tls_is_ready', 'tls_is_ready': 'dv_tls_is_ready',
            '冲刷tls': 'dv_tls_flush_public', 'tls_flush': 'dv_tls_flush_public',
            '发送tls': 'dv_tls_send', 'tls_send': 'dv_tls_send',
            '发送tls长度': 'dv_tls_send_n', 'tls_send_n': 'dv_tls_send_n',
            '接收tls': 'dv_tls_recv', 'tls_recv': 'dv_tls_recv',
            '接收状态tls': 'dv_tls_recv_status', 'tls_recv_status': 'dv_tls_recv_status',
            '释放tls': 'dv_tls_free', 'tls_free': 'dv_tls_free',
            '校验tls': 'dv_tls_set_verify', 'tls_set_verify': 'dv_tls_set_verify',
            '信任证书tls': 'dv_tls_add_trusted_cert_file', 'tls_add_trusted_cert': 'dv_tls_add_trusted_cert_file',
            '错误tls': 'dv_tls_last_error', 'tls_last_error': 'dv_tls_last_error',
        }
        return m.get(name)

    # --- Build JSON ---

    _snap_date, _snap_commit = _snapshot_meta()
    result = {
        "schema_version": "1.1",
        "snapshot_date": _snap_date,
        "baseline_commit": _snap_commit,
        "description": "光明语言原生腿（LLVM typed backend）能力清单 -- 机读数据，由 B7 维护，E7 门禁消费",
        "evidence_note": ("R141-B：evidence 为稳定锚点（文件:方法名 / 文件:符号名），"
                          "行号只存在于 *_line 附加信息字段，是生成时快照，"
                          "不参与判据——测试按锚点校验，--check 比对剥掉行号后的语义内容"),
        "tables": {}
    }

    # Table 1: Statement nodes
    stmt_desc = {
        'VariableDeclaration': '设 X 为 值。',
        'Assignment': 'X 为 值。（含属性/成员赋值）',
        'SelfAssignment': '己.x 为 ...',
        'CompoundAssignment': '+= 等复合赋值',
        'IfStatement': '如果 ...',
        'ForeachStatement': '遍历 ... 于 ...',
        'WhileStatement': '当 ...',
        'ReturnStatement': '返回 ...',
        'BreakStatement': '循环跳转 break',
        'ContinueStatement': '循环跳转 continue',
        'PrintStatement': '打印 ...',
        'TryStatement': '异常 try/catch',
        'ThrowStatement': '抛出 throw',
        'ExpressionStatement': '表达式语句',
        'ImportStatement': '当 no-op 处理',
        'AsyncScope': '异步 作用域',
        'YieldStatement': '生成 X（生成器段状态机，R10-11b 新增）',
        'ScopeDeclaration': '全局 X。（作用域声明，挂模块级全局槽；R114-S1 新增）',
        'MatchStatement': '匹配 X：情况 …：（仅字面量模式 + 情况 _ 通配；R115-A 新增）',
        'DestructuringAssignment': '设 [甲, 乙] 为 … / 设 甲, 乙 为 …（按位置解包，长度不符抛错；R115-A 新增）',
        'AssertStmt': '断言 <条件>。/ 断言 <条件>, <消息>。（条件真 no-op，假抛 AssertionError；R116-A 新增）',
        'WithStatement': '使用 X 为 Y：（__enter__ 绑定 → 体 → __exit__，异常亦走 __exit__ 后重抛；R116-A 新增）',
        'RunAsyncStmt': '异步 运行 X()（顶层启动异步段：求值 X() 得协程句柄 → dv_coro_run_to_completion 阻塞跑完；R119-A 新增）',
        'SegmentDefinition': '嵌套段落定义（定义本身 no-op，段名在值位/调用位经 _lookup_nested_seg 解析，闭包捕获外层自由变量；R130-A 新增）',
    }
    result["tables"]["statement_nodes"] = {
        "description": "原生腿 _gen_statement 分派链支持的语句节点",
        "evidence_method": "_gen_statement",
        "evidence_file": "src/llvm/codegen_typed.py",
        "count": len(stmt_types),
        "entries": [
            {
                "name": t,
                "supported": True,
                "evidence": "src/llvm/codegen_typed.py (isinstance in _gen_statement)",
                "description": stmt_desc.get(t, "")
            }
            for t in sorted(stmt_types)
        ]
    }

    # Table 2: Expression nodes
    expr_desc = {
        'NumberLiteral': '数字字面量',
        'StringLiteral': '字符串字面量',
        'BooleanLiteral': '布尔字面量',
        'NullLiteral': '空值字面量',
        'Identifier': '变量引用',
        'BinaryOp': '二元运算',
        'UnaryOp': '一元运算',
        'FunctionCall': '函数调用',
        'ParagraphCall': '段落调用',
        'IndexAccess': 'X[k] 索引访问（A9-S2 起含切片 X[a:b]，拦截 FunctionCall(\'slice\')）',
        'ListLiteral': '[1, 2] 列表字面量',
        'DictLiteral': '{键: 值} 字典字面量 (C3-2 新增)',
        'StringInterpolation': 'f"..." 字符串插值 (C3-2 新增)',
        'ConditionalExpression': '条件表达式',
        'PropertyAccess': '成员访问',
        'ClassInstantiation': '类实例化',
        'NewExpression': 'new 表达式',
        'AwaitExpression': '等待 ...',
        'ExpressionStatement': '表达式语句（适配层揭穿）',
        'ListComprehension': '[表达式 遍历 变量 之 列表 若 条件] 列表推导 (A9-S2 新增)',
    }
    result["tables"]["expression_nodes"] = {
        "description": "原生腿 _gen_expression 分派链支持的表达式节点",
        "evidence_method": "_gen_expression",
        "evidence_file": "src/llvm/codegen_typed.py",
        "count": len(expr_types),
        "entries": [
            {
                "name": t,
                "supported": True,
                "evidence": "src/llvm/codegen_typed.py (isinstance in _gen_expression)",
                "description": expr_desc.get(t, "")
            }
            for t in sorted(expr_types)
        ]
    }

    # Table 3: Builtin functions
    # R141-B：锚点 = 方法名（稳定，不随行号漂移）；行号降级为 evidence_line 附加信息。
    builtin_entries = []
    for name in sorted(builtins.keys()):
        line = builtins[name]
        cat = categorize_builtin(name)
        rt_sym = find_runtime_symbol(name)
        entry = {
            "name": name,
            "evidence": f"{CG_REL}:{BUILTIN_METHOD}",
            "evidence_line": line,
            "category": cat,
        }
        if rt_sym:
            entry["runtime_symbol"] = rt_sym
        builtin_entries.append(entry)

    result["tables"]["builtin_functions"] = {
        "description": "原生腿 _gen_typed_builtin 分派链注册的内置函数名（含中英文别名）",
        "evidence_method": BUILTIN_METHOD,
        "evidence_file": "src/llvm/codegen_typed.py",
        "count": len(builtin_entries),
        "entries": builtin_entries
    }

    # Table 4: Runtime export symbols
    # R141-B：evidence_declare 用文件锚点（declare 散落在 _declare_typed_runtime
    # 与少数 C 库声明处，精确指针是条目名本身）；evidence_define 用「文件:符号名」
    # 定义锚点。行号降级为 *_line 附加信息。
    rt_entries = []
    for sym in sorted(runtime_symbols.keys()):
        info = runtime_symbols[sym]
        if sym in ('dv_copy_own', 'dv_take_copy'):
            # L-217 值所有权原语：名字含 'copy' 但属「值拷贝」语义，不是文件操作，
            # 归 Other（对齐落盘口径）。'copy' 关键字只为真正的 file 系符号保留，
            # 不能因此把 dv_obj_deepcopy_self / dv_shallow_copy 误伤（它们仍是 File）。
            cat = 'Other'
        elif 'socket' in sym: cat = 'Socket'
        elif 'poller' in sym: cat = 'Poller'
        elif 'coro' in sym or 'scheduler' in sym or 'future' in sym: cat = 'Coroutine'
        elif 'tls' in sym: cat = 'TLS'
        elif 'try' in sym or 'throw' in sym or 'exception' in sym: cat = 'Exception'
        elif 'class' in sym or 'method' in sym or 'interface' in sym: cat = 'Class'
        elif 'list' in sym: cat = 'List'
        elif 'dict' in sym: cat = 'Dict'
        elif 'str' in sym or 'concat' in sym: cat = 'String'
        elif any(x in sym for x in ['sin','cos','tan','sqrt','abs','pow','floor','ceil','mod','log','exp','round','trunc','sign','hypot','degree','radian','min','max','gcd','lcm','asin','acos','atan']): cat = 'Math'
        elif any(x in sym for x in ['print','input']): cat = 'IO'
        elif any(x in sym for x in ['file','read','write','append','delete','list_dir','mkdir','rmdir','rename','copy','is_file','is_dir']): cat = 'File'
        elif any(x in sym for x in ['int','float','str','bool','null','to_']): cat = 'Type'
        elif any(x in sym for x in ['getenv','setenv','getcwd','chdir','system','exit','init_args','get_args','platform_sleep']): cat = 'System'
        elif any(x in sym for x in ['stack','format_time','timestamp']): cat = 'System'
        elif any(x in sym for x in ['md5','sha','base64']): cat = 'Hash'
        elif 'setjmp' in sym: cat = 'Platform'
        else: cat = 'Other'

        rt_line_val = info.get('rt_line', '?')
        if rt_line_val == 'C-library':
            ev_define = "C library (not in runtime_typed.c)"
        else:
            ev_define = f"{RT_REL}:{sym}"

        entry = {
            "name": sym,
            "evidence_declare": CG_REL,
            "evidence_declare_line": info['cg_line'],
            "evidence_define": ev_define,
            "category": cat,
        }
        if isinstance(rt_line_val, int):
            entry["evidence_define_line"] = rt_line_val
        if sym in RUNTIME_NOTES:
            entry["note"] = RUNTIME_NOTES[sym]
        rt_entries.append(entry)

    result["tables"]["runtime_symbols"] = {
        "description": "原生腿外部符号声明（_declare_typed_runtime）与 runtime_typed.c 定义",
        "evidence_method": "_declare_typed_runtime",
        "evidence_file": "src/llvm/codegen_typed.py",
        "count": len(rt_entries),
        "entries": rt_entries
    }

    # Platform notes
    result["platform_notes"] = {
        "TLS": {
            "windows": "Windows Schannel 后端，真实现（runtime_typed.c:5111-5745）",
            "posix": "显式降级：dv_tls_* 返回 DV_TLS_ERROR (-1) 并设置 g_tls_error 错误文本（runtime_typed.c:5747-5778），dv_tls_backend() 返回 none",
            "posix_ruling": "B7 首日裁决取显式降级 -- POSIX 不支持 TLS，返回明确错误而非静默失败。改选引 OpenSSL/mbedTLS 必须先拿用户裁决（依赖红线）"
        },
        "Poller": {
            "windows": "WSAPoll（runtime_typed.c:4550-4552）",
            "posix": "poll（runtime_typed.c:4553-4555）",
            "fallback": "select（DV_POLLER_FORCE_SELECT 编译期宏，runtime_typed.c:4547-4549）"
        },
        "Socket": {
            "windows": "Winsock2（WSAStartup, runtime_typed.c:4372-4389）",
            "posix": "BSD socket（同一段代码 #ifdef 分支）"
        },
        "Coroutine": {
            "max_coroutines": 4096,
            "evidence": "DV_MAX_COROUTINES 4096 (runtime_typed.c:4047)",
            "implementation": "单线程 Duff device，codegen 发 IR（入口 switch codegen_typed.py:3459-3475，挂起点 :3634-3651）",
            "threads": "无 pthread（单线程）"
        }
    }

    # T-1329：偏离清单（Python 腿/地板有、原生腿暂不支持的内建名逐条登记）
    result["builtin_deviations"] = {
        "description": "Python 腿/地板可用、原生腿暂不支持的内建名偏离清单（逐条 name/reason/fallback；禁止通配符/整类豁免）",
        "scope": "Python 腿/地板 = src/code_generator.py::builtin_map ∪ src/code_generator_unified.py::builtin_map ∪ stdlib/builtins.py::__all__ ∪ src/keywords.py::BUILTIN_TYPES（与 tools/内置名清单.py::floor_builtin_names 同口径）",
        "gate": "tests/unit/test_native_builtin_manifest_gate.py",
        "count": len(BUILTIN_DEVIATIONS),
        "entries": [dict(e) for e in BUILTIN_DEVIATIONS],
    }

    return result


# --- --check：产物新鲜度（B2/B3） ───────────────────────────

# 附加信息行号字段：生成时快照，不参与判据，比对前剥掉。
_LINE_SNAPSHOT_FIELDS = {
    'builtin_functions': ('evidence_line',),
    'runtime_symbols': ('evidence_declare_line', 'evidence_define_line'),
}


def _strip_line_snapshot(payload):
    """深拷贝并剥掉各表条目里的行号快照字段，只留语义内容。"""
    p = copy.deepcopy(payload)
    # 元数据（生成日期/commit）与行号快照同口径：仅供人看、不参与判据。
    # 生成发生在提交前、产物随新提交落盘，baseline_commit 必然滞后 HEAD 1 提交；
    # 若把它当判据，任何新提交都会误红（实测：提交后必报 2 处语义漂移）。
    p.pop('snapshot_date', None)
    p.pop('baseline_commit', None)
    for table, fields in _LINE_SNAPSHOT_FIELDS.items():
        for e in p.get('tables', {}).get(table, {}).get('entries', []):
            for fld in fields:
                e.pop(fld, None)
    return p


def _条目键(e):
    """列表条目按 name 配对（没有 name 的按下标），漂移报告可读。"""
    return e['name'] if isinstance(e, dict) and 'name' in e else None


def _diff(old, new, path='', out=None, limit=200):
    """递归比对两份 JSON 数据，返回漂移描述列表（截断到 limit 条）。"""
    if out is None:
        out = []
    if len(out) >= limit:
        return out
    where = path or '<root>'
    if type(old) is not type(new):
        out.append(f'{where}: 落盘 {old!r} → 现算 {new!r}')
        return out
    if isinstance(old, dict):
        for k in sorted(set(old) | set(new)):
            if k not in old:
                out.append(f'{where}.{k}: 落盘缺该键（现算 {new[k]!r}）')
            elif k not in new:
                out.append(f'{where}.{k}: 落盘多出该键（{old[k]!r}）')
            else:
                _diff(old[k], new[k], f'{where}.{k}', out, limit)
    elif isinstance(old, list):
        # 条目按 name 配对：同名比内容；名字集合变了逐条报。
        old_map = {_条目键(e): e for e in old if _条目键(e) is not None}
        new_map = {_条目键(e): e for e in new if _条目键(e) is not None}
        if old_map and new_map and len(old_map) == len(old) and len(new_map) == len(new):
            for k in sorted(set(old_map) | set(new_map)):
                if k not in old_map:
                    out.append(f'{where}[{k}]: 落盘缺该条目')
                elif k not in new_map:
                    out.append(f'{where}[{k}]: 落盘多出该条目（现算已无）')
                else:
                    _diff(old_map[k], new_map[k], f'{where}[{k}]', out, limit)
        else:
            if len(old) != len(new):
                out.append(f'{where}: 条目数 落盘 {len(old)} → 现算 {len(new)}')
            for i, (a, b) in enumerate(zip(old, new)):
                _diff(a, b, f'{where}[{i}]', out, limit)
    elif old != new:
        out.append(f'{where}: 落盘 {old!r} → 现算 {new!r}')
    return out


def check_payload(fresh):
    """--check：与落盘产物比对语义内容（行号快照除外）。返回退出码。"""
    if not os.path.exists(OUT):
        print(f'产物不存在: {OUT}（先跑一次 python scripts/gen_native_capability_json.py）')
        return 2
    with open(OUT, encoding='utf-8') as f:
        disk = json.load(f)
    drift = _diff(_strip_line_snapshot(disk), _strip_line_snapshot(fresh))
    if drift:
        print(f'能力清单与代码不一致（{len(drift)} 处语义漂移，最多列 20 条）:')
        for d in drift[:20]:
            print('  - ' + d)
        print('改了 codegen 的分派链/内置表/declare 之后，跑: '
              'python scripts/gen_native_capability_json.py')
        return 1
    # 语义一致时，行号快照是否过期只提示、不判红（行号是附加信息不是判据）。
    line_drift = _diff(disk, fresh)
    if line_drift:
        计数 = f'{len(line_drift)}+' if len(line_drift) >= 200 else str(len(line_drift))
        print(f'能力清单语义一致；另有 {计数} 处行号快照过期'
              f'（附加信息，不判红；下次重生成时自动刷新）')
    else:
        print('能力清单与代码一致（含行号快照）')
    return 0


def main():
    ap = argparse.ArgumentParser(
        description='重新生成 docs/原生腿能力清单.json；--check 只比对不写文件')
    ap.add_argument('--check', action='store_true',
                    help='只比对不写文件：用当前源码重算与落盘产物比对，'
                         '不一致列出漂移项并非 0 退出（CI 新鲜度门禁用）')
    args = ap.parse_args()

    result = build_payload()

    # T-1329：偏离清单自检（字段齐全/无通配符/无重名/无陈旧豁免）；不通过直接非 0。
    with open(CG, encoding='utf-8') as _f:
        _cg_src = _f.read()
    _errs = validate_builtin_deviations(result['builtin_deviations']['entries'],
                                        extract_native_supported_names(_cg_src))
    if _errs:
        print(f'偏离清单校验失败（{len(_errs)} 处，最多列 20 条）:')
        for _e in _errs[:20]:
            print('  - ' + _e)
        return 2
    if args.check:
        return check_payload(result)

    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"JSON written to {OUT}")
    print(f"  statement_nodes: {len(result['tables']['statement_nodes']['entries'])} entries")
    print(f"  expression_nodes: {len(result['tables']['expression_nodes']['entries'])} entries")
    print(f"  builtin_functions: {len(result['tables']['builtin_functions']['entries'])} entries")
    print(f"  runtime_symbols: {len(result['tables']['runtime_symbols']['entries'])} entries")
    print(f"  builtin_deviations: {len(result['builtin_deviations']['entries'])} entries")
    total = sum(len(result['tables'][t]['entries']) for t in
                ('statement_nodes', 'expression_nodes', 'builtin_functions', 'runtime_symbols'))
    print(f"  Total: {total} entries")
    return 0


if __name__ == '__main__':
    sys.exit(main())
