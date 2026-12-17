"""让 Python 的 import 机制能直接加载纯光明（.light）模块。

背景
----
光明标准库的绝大多数模块是「.light 清单 + 同名 .py 实现」的组合：
`.light` 只声明导出名，真正的实现在 `.py` 里。这类模块靠 CPython
自带的导入机制就能工作。

但光明也允许**纯光明模块**——只有 `.light`、没有 `.py`（例如
`stdlib/列表工具.light`）。代码生成器为 `从《列表工具》导入《求和》`
生成的是普通的 `from 列表工具 import 求和`，而 CPython 只认
`.py/.pyc`，于是运行期直接报 `ModuleNotFoundError`——模块等于不存在。

这个钩子补上这一环：在 `sys.meta_path` 上挂一个查找器，遇到找不到的
模块名时去搜索路径里找 `<名字>.light`，就地编译成 Python 再执行。

设计要点
--------
1. **`.py` 优先**：若同名 `.py` 存在，直接放行给标准机制。
   `.light` 在那种情况下只是清单，不是实现。
2. **只处理顶层模块名**：带点的子模块交给标准机制。
3. **失败即让路**：任何异常都返回 None，绝不让钩子本身拖垮 import。
4. **幂等**：重复 install 不会叠加多个查找器。

用法
----
    import _light_import_hook
    _light_import_hook.install([stdlib_dir, script_dir])
"""
from __future__ import annotations

import importlib.abc
import importlib.util
import os
import sys

__all__ = ['install', 'uninstall', 'LightFinder', 'LightLoader']

# 本模块（_light_import_hook.py）物理上就住在 <安装根>/stdlib 里，
# 因此它的所在目录就是**权威的 stdlib 目录**，与 install() 传入的搜索路径顺序
# 无关。L-018 把 install 顺序改成「用户目录优先」后，search_paths[0] 不再保证
# 指向 stdlib（产物写进临时目录时它就是那个临时目录），任何按位置推断 stdlib
# 的代码都会指错地方——详见 _ensure_compiler_importable 的注释。
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))

# 编译结果缓存：绝对路径 -> 生成的 Python 源码
_CODE_CACHE: dict[str, str] = {}

# 正在编译中的路径，防止循环导入导致无限递归
_COMPILING: set[str] = set()

# 编译嵌套深度：_compile_light 运行期间 > 0。编译期编译器 import 的任何标准库模块
# 都必须走真 CPython，不能让钩子去编译同名 .light 影子——否则
# light_parser_v3 → parser_core → lexer → dataclasses → inspect 这条编译链会触发
# 编译 inspect.light，而 inspect.light 又 import 编译器，形成循环导入
# （gitea run 161 e2e 的 my_first.light 报 `partially initialized module` 循环导入）。
# 用计数而非布尔：编译 A 时运行期又编译 B 会形成嵌套，计数能正确还原外层深度。
_COMPILE_DEPTH: int = 0

# 权威 Python 标准库模块名集合（3.10+ 提供）。钩子不得拦截这些名字的「直接 import」，
# 否则编译期 import 标准库会触发编译同名 .light 影子（如 inspect.light）。
# 别名形式（_light_re 等）不受此限——那是代码生成器刻意生成的纯光明别名，
# 必须继续加载对应的 .light 实现。
_STDLIB_MODULES = frozenset(getattr(sys, 'stdlib_module_names', ()))


def _ensure_compiler_importable(stdlib_dir: str) -> None:
    """确保光明编译器（src/）在 sys.path 上。

    在 `light run` 场景下 cli 已经加过了；独立运行生成的 .py 时没有，需要这里补。

    为什么不能只信 `stdlib_dir`：
    它来自 LightFinder.search_paths[0]，而 install() 的搜索路径顺序被 L-018
    改成「用户目录优先」——`[_light_file_dir, _light_stdlib, os.getcwd()]`。
    `_light_file_dir` 是**产物所在目录**，e2e 把产物写进临时目录，于是
    search_paths[0] 变成那个临时目录；再取它的父目录去找 `src/`，父目录是
    系统 Temp，根本没有 src/，`light_parser_v3` 因此导入失败。
    表现是：任何用到「纯光明 stdlib 模块」（如 内置核心转换）的产物，运行期
    一 import 就崩（run 116 的 28 条新增打红）。

    修法：以**本模块自身位置**为权威锚点再兜一层。_light_import_hook.py 就住在
    `<安装根>/stdlib/` 里，它的父目录必然是安装根，`src/` 一定在那儿。这样
    stdlib 的定位彻底与 install() 的搜索顺序解耦，L-018 的用户目录优先得以保留，
    同时纯光明 stdlib 模块照旧能在运行期被编译加载。
    """
    try:
        from light_parser_v3 import LightParser  # noqa: F401
        return
    except ImportError:
        pass

    roots: list[str] = []
    if stdlib_dir:
        roots.append(os.path.dirname(os.path.abspath(stdlib_dir)))
    # 权威兜底：本文件 = <安装根>/stdlib/_light_import_hook.py
    roots.append(os.path.dirname(_THIS_DIR))  # <安装根>
    roots.append(_THIS_DIR)                   # 极端布局：src/ 与 stdlib 同级

    for project_dir in roots:
        if not project_dir or not os.path.isdir(project_dir):
            continue
        for sub in ('src', 'antlrparser'):
            cand = os.path.join(project_dir, sub)
            if os.path.isdir(cand) and cand not in sys.path:
                sys.path.insert(0, cand)


def _compile_light(light_path: str, stdlib_dir: str) -> str:
    """把 .light 文件编译成 Python 源码（带缓存）。"""
    global _COMPILE_DEPTH
    key = os.path.abspath(light_path)
    cached = _CODE_CACHE.get(key)
    if cached is not None:
        return cached

    _COMPILE_DEPTH += 1
    try:
        _ensure_compiler_importable(stdlib_dir)
        from light_parser_v3 import LightParser
        from code_generator import PythonCodeGenerator

        with open(light_path, 'r', encoding='utf-8') as fh:
            source = fh.read()

        module_ast = LightParser().parse(source)
        generated = PythonCodeGenerator().generate(module_ast)
        _CODE_CACHE[key] = generated
        return generated
    finally:
        _COMPILE_DEPTH -= 1


def _is_pure_light(light_file: str) -> bool:
    """判断一个 .light 文件是否显式声明为「纯光明实现」。

    约定：文件首行（注释行）包含魔数「纯光明实现」即视为纯光明模块，
    钩子将优先加载它并无视同名 .py 的存在。该机制用于「自举率」：
    让真正由光明写成的实现不再被同名 .py 兜底遮蔽。
    """
    try:
        with open(light_file, 'r', encoding='utf-8') as fh:
            head = fh.readline() + fh.readline()
            return '纯光明实现' in head
    except Exception:
        return False


def _alias_fallback_dirs() -> list:
    """`_light_<名>` 别名的编译器侧 stdlib 兜底目录（不写死仓目录名）。

    与 lightharness/stdlib/_light_import_hook.py 同步：当 install() 的 search_paths
    未包含本编译器 stdlib 时（例如宿主钩子/自定义 search_paths），按实际加载的
    编译器模块位置与 LIGHT_MERGE 环境变量兜底定位 `<编译器仓>/stdlib`，只用于
    `_light_<名>` 别名，不写回 LightFinder.search_paths。
    """
    dirs: list = []

    def _add(path: str) -> None:
        if not path:
            return
        ap = os.path.abspath(path)
        if os.path.isdir(ap) and ap not in dirs:
            dirs.append(ap)

    env_root = os.environ.get('LIGHT_MERGE')
    if env_root:
        _add(os.path.join(env_root, 'stdlib'))

    for mod_name in ('code_generator', 'light_parser_v3', 'cli.light'):
        mod = sys.modules.get(mod_name)
        mod_file = getattr(mod, '__file__', None) if mod is not None else None
        if not mod_file:
            continue
        try:
            mod_dir = os.path.dirname(os.path.abspath(mod_file))
        except Exception:
            continue
        parent = os.path.dirname(mod_dir)
        _add(os.path.join(parent, 'stdlib'))
        _add(os.path.join(mod_dir, 'stdlib'))
    _add(_THIS_DIR)
    return dirs


def _exists_exact(base: str, name: str) -> bool:
    """判断 base 目录下是否存在**名字大小写完全相同**的文件。

    不能只用 `os.path.isfile`：Windows / macOS 的文件系统大小写不敏感，
    `stdlib/json.light` 会命中 `stdlib/JSON.light`。一旦 JSON.light 声明了
    「纯光明实现」，钩子就会把 Python 标准库的 `import json` 也劫持成光明门面，
    于是任何第三方库里的 `from json import loads`（pandas 就有）当场 ImportError。
    模块名必须逐字符相等，钩子才许应答。
    """
    if not os.path.isfile(os.path.join(base, name)):
        return False
    try:
        return name in os.listdir(base)
    except OSError:
        return False


class LightLoader(importlib.abc.Loader):

    """把 .light 编译后执行到模块命名空间里。"""

    def __init__(self, fullname: str, light_path: str, stdlib_dir: str):
        self.fullname = fullname
        self.light_path = light_path
        self.stdlib_dir = stdlib_dir

    def create_module(self, spec):  # noqa: D102 - 用默认模块对象
        return None

    def exec_module(self, module) -> None:  # noqa: D102
        key = os.path.abspath(self.light_path)
        if key in _COMPILING:
            raise ImportError(
                f'光明模块循环导入: {self.fullname} ({self.light_path})'
            )
        _COMPILING.add(key)
        try:
            code = _compile_light(self.light_path, self.stdlib_dir)
            module.__file__ = self.light_path
            module.__light_source__ = self.light_path
            exec(compile(code, self.light_path, 'exec'), module.__dict__)
        finally:
            _COMPILING.discard(key)


class LightFinder(importlib.abc.MetaPathFinder):
    """在给定目录里查找 <模块名>.light。"""

    def __init__(self, search_paths):
        self.search_paths: list[str] = []
        self.extend(search_paths)

    def extend(self, search_paths) -> None:
        for p in search_paths or ():
            if not p:
                continue
            ap = os.path.abspath(p)
            if os.path.isdir(ap) and ap not in self.search_paths:
                self.search_paths.append(ap)

    @property
    def _stdlib_dir(self) -> str:
        return self.search_paths[0] if self.search_paths else os.getcwd()

    def find_spec(self, fullname, path=None, target=None):  # noqa: D102
        # 纯光明别名：代码生成器对 stdlib 纯光明模块生成 `_light_<名>` 别名导入
        # （规避 CPython 同名标准库在 sys.modules 里的缓存抢名），这里把前缀
        # 剥掉，回落到真实的 <名>.light。模块仍以别名身份注册到 sys.modules。
        realname = fullname
        if fullname.startswith('_light_'):
            realname = fullname[len('_light_'):]
            if not realname:
                return None
        # ---- 子模块支持（R147-B，治 L-207）----
        # 旧逻辑：`if '.' in fullname: return None`，带子模块名一律让路给 PathFinder。
        # 这导致 stdlib/__init__.py 的 `from .XXX import *` 相对 star-import 永远走
        # .py 影子，无视同名 .light 的「纯光明实现」魔数（L-207）。
        # 新逻辑：对子模块名，从父包的 __path__（即 path 参数）里查找 .light；
        # 只有当 .light 含魔数时才接管，否则让路给 PathFinder 加载 .py。
        is_submodule = '.' in realname
        if is_submodule:
            if not path:
                return None
            mod_name = realname.rsplit('.', 1)[-1]
            search_dirs = list(path)
        else:
            mod_name = realname
            search_dirs = self.search_paths
        # ---- 标准库保护（修复 gitea run 161 e2e 循环导入）----
        # 直接 import 一个与 Python 标准库同名的顶层模块时，绝不让钩子去编译同名
        # .light 影子。否则编译期 import 标准库（light_parser_v3 → parser_core →
        # lexer → dataclasses → inspect）会触发编译 inspect.light，而 inspect.light
        # 又 import 编译器 → 循环导入。
        #   - 编译期（_COMPILE_DEPTH>0）：任何标准库名一律放行给真 CPython，连
        #     json.light/base64.light 这种有 .py 兄弟的「纯光明实现」也只在运行期
        #     加载，编译期绝不编译同名影子。
        #   - 运行期：仅当该名字在**同一个 base** 里还有 .py 兄弟（json/base64 这类
        #     「纯光明实现 + .py 影子」）时由钩子加载；inspect/sys/time/re 这类只有
        #     影子的，放行给标准库（逐 base 判定见下面加载循环的 elif 分支）。
        # 别名形式（_light_re 等）不受此限：此时 fullname != realname，下面照常加载
        # 对应的 .light 实现（re 的纯光明实现只经由别名可达，符合 code_generator 的
        # _PYTHON_LEG_PURE_LIGHT_ALIAS 设计）。
        # 子模块（is_submodule=True）跳过此保护——Python 标准库没有 `json.xxx`
        # 这种子模块名会与我们的 .light 冲突（且 path 是父包目录，不是 sys.path）。
        #
        # R165-T2（治 R164 全量门唯一 new_red）：这里的「运行期放行」判据从
        # `any(_exists_exact(b, ...) for b in search_dirs)` 改为**下沉到加载循环逐
        # base 判定**。旧写法的口径与加载循环不一致：守卫是「任一目录有 .py 就放行」，
        # 加载却是「单目录里有没有 .py」。而 LightFinder.search_paths 只 extend 不清理
        # （install() 复用同一个 finder），长会话里一旦累积进任何含 inspect.py 的目录
        # （前序用例污染），守卫就整体失效，stdlib/inspect.light 被编译 —— 正是本守卫
        # 要防的循环导入。逐 base 判定后，判定结果只取决于「承载这个 .light 的目录」，
        # 与别的目录、与搜索路径的会话历史彻底解耦。
        if not is_submodule and fullname == realname and realname in _STDLIB_MODULES:
            if _COMPILE_DEPTH > 0:
                return None
        try:
            for base in search_dirs:
                light_file = os.path.join(base, mod_name + '.light')
                if not _exists_exact(base, mod_name + '.light'):
                    continue
                # 同名 .py 存在 => 除非 .light 显式声明「纯光明实现」，否则源文件只是
                # 清单，让标准机制加载 .py（优先原则保持不变，只是开了纯光明出口）。
                if _exists_exact(base, mod_name + '.py'):
                    if not _is_pure_light(light_file):
                        return None
                elif is_submodule:
                    # 子模块 + 无 .py：只有 .light 含魔数才接管。
                    # 否则 .light 只是空壳门面（如 L-208 注释桩），旧行为是
                    # PathFinder 找不到 .py → ImportError 被 __init__.py 吞掉；
                    # hook 不应强行加载空壳导致 from import * 炸属性。
                    if not _is_pure_light(light_file):
                        return None
                elif fullname == realname and realname in _STDLIB_MODULES:
                    # R165-T2：标准库名的**直接** import，而本 base 里没有 <名>.py
                    # 兄弟 ⇒ 这个 .light 是纯影子（stdlib/inspect.light 这类），
                    # 钩子绝不接管，跳过本 base 继续找下一个。
                    # 注意语义差别：旧守卫是「任一 base 有 .py 就整体放行」，于是
                    # 影子目录里的 .light 反而被加载；这里改成「谁有 .py 才认谁」，
                    # 影子目录再也无法借别的目录的 .py 蒙混过关。
                    # 别名（fullname != realname，如 `_light_re`）不走这条：re.light /
                    # inspect.light 这类纯影子的光明实现**只能**经别名到达
                    # （code_generator 的 _PYTHON_LEG_PURE_LIGHT_ALIAS 设计），
                    # 若一并拦下，别名腿就直接 ModuleNotFoundError。
                    continue
                loader = LightLoader(fullname, light_file, self._stdlib_dir)
                return importlib.util.spec_from_loader(fullname, loader)
        except Exception:
            # 钩子出问题绝不能影响正常 import
            return None
        # ---- 别名兜底：只对 `_light_<名>` 生效，且只在 search_paths 全落空后 ----
        # 有些宿主（如 lightharness）自带不包含编译器侧纯光明门面的自包含 stdlib，
        # 按动态解析出的编译器 stdlib 兜底，不把兜底目录并入 search_paths。
        if not is_submodule and fullname != realname:
            try:
                for base in _alias_fallback_dirs():
                    light_file = os.path.join(base, mod_name + '.light')
                    if not _exists_exact(base, mod_name + '.light'):
                        continue
                    if _exists_exact(base, mod_name + '.py') and not _is_pure_light(light_file):
                        continue
                    loader = LightLoader(fullname, light_file, self._stdlib_dir)
                    return importlib.util.spec_from_loader(fullname, loader)
            except Exception:
                return None
        return None


def _current_finder():
    for f in sys.meta_path:
        if isinstance(f, LightFinder):
            return f
    return None


def install(search_paths) -> LightFinder:
    """安装（或扩充）光明导入钩子。重复调用是安全的。"""
    finder = _current_finder()
    if finder is not None:
        finder.extend(search_paths)
        return finder
    finder = LightFinder(search_paths)
    # 必须插到标准 PathFinder 之前，才能在存在同名 .py 时也接管纯光明模块：
    # 标准机制看到 .py 就直接加载，挂在队尾的查找器根本不会被轮到。
    # 我们的 find_spec 对「无 .light 文件」或「非纯光明且同名 .py 存在」返回 None，
    # 因此会安全地让位给标准机制，不影响普通模块。
    sys.meta_path.insert(1, finder)
    return finder


def uninstall() -> None:
    """卸载钩子（主要给测试用）。"""
    finder = _current_finder()
    if finder is not None:
        sys.meta_path.remove(finder)
