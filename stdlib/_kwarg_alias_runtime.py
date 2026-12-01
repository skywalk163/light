# -*- coding: utf-8 -*-
"""T-0586 · 光明内置函数的「中文关键字参数别名」运行时。

背景（lighthive/docs/光明语言问题记录.md LH-34）
------------------------------------------------
同一批内置函数里，形参名有纯英文、纯中文、中英混杂三种。agent 写调用时
无法形成稳定规则：``读取文件(path=…)`` / ``写入文件(content=…)`` 会撞
``TypeError: got an unexpected keyword argument``，而 ``权限=`` 又能通。
错误只在跑到那一行才炸，且不带任何「该用什么名字」的提示。

本模块做三件事（都只做薄转发，**不改既有函数签名**）：

1. ``KEYWORD_ALIASES``：函数名 → {别名 → 规范中文形参名} 的单一注册表。
   规范中文形参名自身也登记（映射到自己），保证 ``归一关键字`` 幂等。
2. ``归一关键字()``：把别名折叠成规范形参名；未知别名抛
   ``关键字别名错误``（``TypeError`` 子类），消息带 **D201** 提示与可用候选
   ——把过去「无提示的 TypeError」换成「带候选的 TypeError」，不新增错误码。
3. ``薄转发()``：包住原实现，只做关键字归一。``打开文件()`` 是 Python 侧同名
   薄包装；``.light`` 源码直呼 ``打开文件`` 仍被代码生成器发射成 Python
   ``open``，要等 ``src/code_generator.py`` 改动才能端到端覆盖（见
   ``SOURCE_CALLABLE`` 与 ``未覆盖说明``）。

纪律
----
* 不新增 D1xx/D2xx 码值；未知别名复用既有 **D201（别名类）** 的语义，
  只在文案里点名并给 candidates。
* 不把 warning 升级成 error：这里抛的 TypeError 本来就是会炸的路径。
* 注册表只收「有明确依据」的别名（英文形参名 / 常见中文同义词），
  查不到就原样透传，保持改动前行为。
"""

from __future__ import annotations

import functools
from typing import Any, Dict, List, Mapping, Tuple

__all__ = [
    'KEYWORD_ALIASES',
    'SOURCE_CALLABLE',
    '未覆盖说明',
    '关键字别名错误',
    '归一关键字',
    '薄转发',
    '打开文件',
    '源码直呼可用的函数名',
    '可用关键字',
    '候选文案',
]


# =============================================================================
# 注册表：函数名 → {别名 → 规范中文形参名}
# =============================================================================
# 写法约定：
#   * 键 = 光明源码里能写出来的函数名（与 builtin_map / HTTP.py 顶层函数同名）；
#   * 值 = 别名 → 规范形参名。**规范形参名必须映射到自己**，否则归一不幂等。
#   * 英文别名只收「Python 侧真实形参名」或「该领域公认缩写」，不猜。
KEYWORD_ALIASES: Dict[str, Dict[str, str]] = {
    # ---- 文件 I/O ----
    '读取文件': {
        '路径': '路径', 'path': '路径', 'file': '路径', 'filename': '路径',
        '文件路径': '路径', '文件名': '路径',
        '编码': '编码', 'encoding': '编码', 'encode': '编码',
    },
    '写入文件': {
        '路径': '路径', 'path': '路径', 'file': '路径', 'filename': '路径',
        '文件路径': '路径', '文件名': '路径',
        '内容': '内容', 'content': '内容', 'data': '内容', 'text': '内容', '文本': '内容',
        '编码': '编码', 'encoding': '编码', 'encode': '编码',
    },
    '追加文件': {
        '路径': '路径', 'path': '路径', 'file': '路径', 'filename': '路径',
        '文件路径': '路径', '文件名': '路径',
        '内容': '内容', 'content': '内容', 'data': '内容', 'text': '内容', '文本': '内容',
        '编码': '编码', 'encoding': '编码', 'encode': '编码',
    },
    '原子写入': {
        '路径': '路径', 'path': '路径', 'file': '路径', 'filename': '路径',
        '文件路径': '路径', '文件名': '路径',
        '内容': '内容', 'content': '内容', 'data': '内容', 'text': '内容', '文本': '内容',
        '编码': '编码', 'encoding': '编码', 'encode': '编码',
        '权限': '权限', 'permissions': '权限', 'permission': '权限',
        'perm': '权限', 'mode': '权限',
    },
    '删除文件': {
        '路径': '路径', 'path': '路径', 'file': '路径', 'filename': '路径',
    },
    '文件存在': {
        '路径': '路径', 'path': '路径', 'file': '路径', 'filename': '路径',
    },
    '创建目录': {
        '路径': '路径', 'path': '路径', 'dir': '路径', 'directory': '路径',
    },
    '列出目录': {
        '路径': '路径', 'path': '路径', 'dir': '路径', 'directory': '路径',
    },
    '文件大小': {
        '路径': '路径', 'path': '路径', 'file': '路径', 'filename': '路径',
    },
    # ---- 字符串 ----
    '分割字符串': {
        '文本': '文本', 'text': '文本', '字符串': '文本', 'string': '文本',
        '分隔符': '分隔符', 'sep': '分隔符', 'separator': '分隔符', '分隔': '分隔符',
    },
    '连接字符串': {
        '片段': '片段', 'parts': '片段', 'pieces': '片段', '列表': '片段',
        '分隔符': '分隔符', 'sep': '分隔符', 'separator': '分隔符', '分隔': '分隔符',
    },
    '替换字符串': {
        '文本': '文本', 'text': '文本', '字符串': '文本', 'string': '文本',
        '旧串': '旧串', 'old': '旧串', '旧文本': '旧串',
        '新串': '新串', 'new': '新串', '新文本': '新串',
    },
    # ---- 系统 ----
    '执行命令': {
        '命令': '命令', 'command': '命令', 'cmd': '命令',
    },
    '环境变量': {
        '名称': '名称', 'name': '名称', '键': '名称', '变量名': '名称',
        '默认值': '默认值', 'default': '默认值', 'fallback': '默认值',
    },
    # ---- JSON ----
    '解析JSON': {
        '文本': '文本', 'text': '文本', '字符串': '文本', 'string': '文本',
        's': '文本',
    },
    '序列化JSON': {
        '值': '值', 'value': '值', '数据': '值', 'data': '值', 'obj': '值',
        '缩进': '缩进', 'indent': '缩进',
    },
    # ---- 容器 / 高阶 ----
    '排序列表': {
        '序列': '序列', 'seq': '序列', 'sequence': '序列',
        '列表': '序列', 'list': '序列', 'iterable': '序列',
        '反向': '反向', 'reverse': '反向',
        '键': '键', 'key': '键',
    },
    # ---- 时间 ----
    '格式化时间': {
        '时间对象': '时间对象', '时间': '时间对象', 'time': '时间对象',
        'timestamp': '时间对象',
        '格式': '格式', 'fmt': '格式', 'format': '格式',
    },
    # ---- 文件句柄（Python 侧薄包装；.light 源码直呼尚未覆盖）----
    '打开文件': {
        '路径': '路径', 'path': '路径', 'file': '路径', 'filename': '路径',
        '模式': '模式', 'mode': '模式',
        '编码': '编码', 'encoding': '编码',
    },
    # ---- HTTP（stdlib/HTTP.py，经 `从 HTTP 导入 …` 使用）----
    'HTTP获取': {
        'url': 'url', '网址': 'url', '地址': 'url', 'URL': 'url',
        '超时': '超时', '超时秒': '超时', 'timeout': '超时',
        '请求头': '请求头', '头': '请求头', 'headers': '请求头',
    },
    'HTTP获取JSON': {
        'url': 'url', '网址': 'url', '地址': 'url', 'URL': 'url',
        '超时': '超时', '超时秒': '超时', 'timeout': '超时',
        '请求头': '请求头', '头': '请求头', 'headers': '请求头',
    },
    'HTTP发送': {
        'url': 'url', '网址': 'url', '地址': 'url', 'URL': 'url',
        '方法': '方法', 'method': '方法',
        '数据': '数据', 'body': '数据', '正文': '数据', 'payload': '数据',
        '编码': '编码', 'encoding': '编码',
        '超时': '超时', '超时秒': '超时', 'timeout': '超时',
        '请求头': '请求头', '头': '请求头', 'headers': '请求头',
        'JSON模式': 'JSON模式', 'json': 'JSON模式',
    },
    'HTTP发送JSON': {
        'url': 'url', '网址': 'url', '地址': 'url', 'URL': 'url',
        '方法': '方法', 'method': '方法',
        '数据': '数据', 'body': '数据', '正文': '数据', 'payload': '数据',
        '编码': '编码', 'encoding': '编码',
        '超时': '超时', '超时秒': '超时', 'timeout': '超时',
        '请求头': '请求头', '头': '请求头', 'headers': '请求头',
    },
    'HTTPPost': {
        'url': 'url', '网址': 'url', '地址': 'url', 'URL': 'url',
        '数据': '数据', 'body': '数据', '正文': '数据', 'payload': '数据',
        '超时': '超时', '超时秒': '超时', 'timeout': '超时',
    },
    'HTTPPut': {
        'url': 'url', '网址': 'url', '地址': 'url', 'URL': 'url',
        '数据': '数据', 'body': '数据', '正文': '数据', 'payload': '数据',
        '超时': '超时', '超时秒': '超时', 'timeout': '超时',
    },
    'HTTPDelete': {
        'url': 'url', '网址': 'url', '地址': 'url', 'URL': 'url',
        '超时': '超时', '超时秒': '超时', 'timeout': '超时',
    },
    'HTTP下载文件': {
        'url': 'url', '网址': 'url', '地址': 'url', 'URL': 'url',
        '保存路径': '保存路径', '目标路径': '保存路径', 'save_path': '保存路径',
        '超时': '超时', '超时秒': '超时', 'timeout': '超时',
    },
    'HTTP检查状态码': {
        '状态码': '状态码', 'code': '状态码', 'status': '状态码',
    },
}


#: 该函数在 **.light 源码直呼** 时是否也能用别名。
#:   True  = 已在 stdlib/builtins.py 或 stdlib/HTTP.py 接好薄转发；
#:   False = 只有 Python 侧 ``打开文件()`` 可用——``.light`` 里写 ``打开文件``
#:           会被 ``src/code_generator.py`` 的 builtin_map 发射成 Python ``open``，
#:           要覆盖必须改代码生成器（不在 T-0586 允许路径内）。
SOURCE_CALLABLE: Dict[str, bool] = {
    名称: True for 名称 in KEYWORD_ALIASES
}
SOURCE_CALLABLE['打开文件'] = False


#: 完成标准要求的「未覆盖清单（长期尾巴）」：这里逐条写明为什么没覆盖。
未覆盖说明: Dict[str, str] = {
    '打开文件': (
        '.light 源码直呼 `打开文件` 被 src/code_generator.py 的 builtin_map '
        '硬映射成 Python `open`，别名归一发生在运行期之前，stdlib 层接不到；'
        '仅 Python 侧 `stdlib._kwarg_alias_runtime.打开文件()` 可用。'
        '长期解：让代码生成器把 `打开文件` 发射成 `_light_builtin.打开文件`。'
    ),
    '请求': (
        '光明没有名为 `请求` 的全局内置/标准库函数（只有 stdlib/HTTP.py 的 '
        'HTTP获取 / HTTP发送 / HTTPPost / HTTPPut / HTTPDelete 家族，已全部覆盖）。'
        '长期解：若真要提供 `请求` 这个统一入口，应新开卡在 stdlib/HTTP.py 落地。'
    ),
}


# =============================================================================
# 归一
# =============================================================================

class 关键字别名错误(TypeError):
    """未知/冲突的关键字别名。

    继承 ``TypeError``：调用方即使不认这个类型，也仍得到与过去同级的
    「类型错误」；消息里额外带 D201 提示与候选，方便 agent 一次改对。
    """

    def __init__(self, 函数名: str, 别名: str, 候选: str, 原因: str = ''):
        self.函数名 = 函数名
        self.别名 = 别名
        self.候选 = 候选
        self.原因 = 原因
        head = f"关键字别名 D201：「{函数名}」"
        if 原因:
            head += 原因
        else:
            head += f"不认识关键字参数『{别名}』"
        super().__init__(head + '。\n' + 候选)


def 可用关键字(函数名: str) -> Dict[str, List[str]]:
    """返回 {规范形参名: [可用于它的别名…]}（按规范名首次出现顺序）。"""
    table = KEYWORD_ALIASES.get(函数名) or {}
    grouped: Dict[str, List[str]] = {}
    for 别名, 规范 in table.items():
        bucket = grouped.setdefault(规范, [])
        if 别名 != 规范 and 别名 not in bucket:
            bucket.append(别名)
    return grouped


def 候选文案(函数名: str) -> str:
    """生成「可用关键字」提示行（给未知别名错误用）。"""
    grouped = 可用关键字(函数名)
    if not grouped:
        return ''
    parts: List[str] = []
    for 规范, 别名们 in grouped.items():
        if 别名们:
            parts.append(f"{规范}（别名 {' / '.join(sorted(别名们))}）")
        else:
            parts.append(规范)
    return '可用关键字：' + '、'.join(parts) + '。'


def 归一关键字(函数名: str, 关键字实参: Mapping[str, Any]) -> Dict[str, Any]:
    """把别名折叠成规范中文形参名。

    * 函数不在注册表 → 原样返回（保持改动前行为）；
    * 未知别名 / 同一规范名被两个别名重复赋值 → 抛 ``关键字别名错误``。
    """
    table = KEYWORD_ALIASES.get(函数名)
    if not table:
        return dict(关键字实参)

    结果: Dict[str, Any] = {}
    来源: Dict[str, str] = {}
    for 别名, 值 in 关键字实参.items():
        规范 = table.get(别名)
        if 规范 is None:
            候选 = 候选文案(函数名)
            raise 关键字别名错误(函数名, 别名, 候选)
        if 规范 in 结果:
            候选 = 候选文案(函数名)
            raise 关键字别名错误(
                函数名, 别名, 候选,
                原因=(f"同时收到『{来源[规范]}』与『{别名}』两个关键字，"
                      f"它们都指向同一个形参『{规范}』"),
            )
        结果[规范] = 值
        来源[规范] = 别名
    return 结果


def 薄转发(实现, 函数名: str):
    """生成只做关键字归一的薄包装（不改原签名的语义）。"""
    if not callable(实现):
        return 实现

    @functools.wraps(实现)
    def 包装(*实参, **关键字实参):
        if not 关键字实参:
            return 实现(*实参)
        return 实现(*实参, **归一关键字(函数名, 关键字实参))

    return 包装


# =============================================================================
# Python 侧 `打开文件` 薄包装
# =============================================================================
def 打开文件(*实参, **关键字实参):
    """带中文别名的 `open` 薄包装（Python 调用方可用；见 SOURCE_CALLABLE 说明）。"""
    import builtins as _py_builtins

    归一 = 归一关键字('打开文件', 关键字实参)
    # 注册表用光明口径的规范名（与 读取文件/写入文件 对齐），而 Python `open`
    # 的形参叫 file/mode/encoding，这里做最后一步改名。
    _python形参 = {'路径': 'file', '模式': 'mode', '编码': 'encoding'}
    归一 = {_python形参.get(k, k): v for k, v in 归一.items()}
    return _py_builtins.open(*实参, **归一)


def 源码直呼可用的函数名() -> Tuple[str, ...]:
    """返回在 .light 源码直呼场景也接了薄转发的函数名（供 builtins 接线）。"""
    return tuple(n for n, ok in SOURCE_CALLABLE.items() if ok)
