"""
光明（Light）编程语言 - Python代码生成器

将光明AST转换为Python代码
"""

import os, sys
sys.path.insert(0, os.path.dirname(__file__))

from typing import List, Optional, Dict
from light_parser_v3 import *
from keywords import VERB_ARITY
# v7 单 20：L4 引 C/Go 块导出名提取，与词法预扫描共用同一份正则（见 lexer.py）
from lexer import extract_embed_export_names
from ai_pyisms import check_l4_ast
import ast_nodes as ast_nodes_module


# 需要导入新的AST节点类型
from light_parser_v3 import ImportStmt, ExportStmt, IndexAccess, SliceExpr, SetComprehension, TupleLiteral, BreakStmt, ContinueStmt, PassStmt, ClassInstantiation, MemberAccess, TryStmt, ThrowStmt, Parameter, ParameterList, StringInterpolation, ListComprehension, LambdaExpression, MatchStmt, MatchCase, MatchPattern, DictComprehension, DestructuringAssignment, WithStmt, DecoratorDefinition, DictLiteral, InterfaceDefinition, MethodSignature, IndexedAssignment, RangeExpr, FFILoadLibrary, FFIFunctionDecl, FFIStructDef, FFICallbackDef, FFICreateArray, FFISetArrayElement, FFIAllocMemory, FFIFreeMemory, FFISetPointerValue, FFISetErrno, FFITryCatch, FFIEnumDef, FFIUnionDef, FFICreateCallback, FFIVarArgsDecl, FFIStructByValue, FFILibraryPath, FFITypedefDef, FFIBitfieldDef, FFIFuncPtrDef, FFIDebugConfig, FFIPreprocessorDef, FFIPointerType, FFIArrayType, FFIAddressOf, FFIDereference, FFIPointerOffset, FFIGetLastError, FFIGetErrno
from ast_nodes_v3 import Assignment, TypeCheckToggleStmt, AwaitExpr, KeywordArg, IndexedCompoundAssignment, PassStmt, AssignmentExpression, SetLiteral, EmbedBlock, FunctionCallExpr, CatchClause, YieldStmt, AsyncScope, RunAsyncStmt, ScopeDeclStmt, DecoratedFunction, DecoratorInfo, AssertStmt, ParallelBlockStmt, WithCloseStmt
from ast_nodes import ExpressionStatement, SegmentName, DeferStatement


# =============================================================================
# 代码生成错误
# =============================================================================

class CodeGenError(Exception):
    """代码生成错误"""
    def __init__(self, message: str, node_type: str = None):
        self.message = message
        self.node_type = node_type
        msg = f"代码生成错误: {message}"
        if node_type:
            msg += f" (节点类型: {node_type})"
        super().__init__(msg)


# C3-7：异步文件原语 = 「只有词法名、没有实现」。lexer 复合词表保留这三个名字
# 是为了不被关键字 `异步` 切成两截（切开会静默错编，见 src/lexer.py:245-254），
# 但 codegen 侧没有映射（真实现只在 stdlib/lightpub/异步运行时.py，依赖 aiofiles，
# 而 stdlib/ 是别的任务的地盘）。旧行为：编译成功 → 运行期 NameError。C3-7 选
# 方案 B：在 codegen 提前到**编译期**报错并指路。
_ASYNC_FILE_NAMES = frozenset({'异步读取文件', '异步写入文件', '异步追加文件'})

# 需要在 Python 腿用 `_light_<名>` 别名导入的纯光明 stdlib 模块：这些 .light
# 是 Python 腿的**真实现**，必须优先于 CPython 同名标准库（sys.modules 缓存
# 会先命中 CPython re，钩子根本轮不到）。**不要**把 sys/time/inspect/Base64 等
# 加进来：它们的 .light 只是原生腿最小面（文件头自注「Python 腿导入真模块」），
# 别名会迫使 Python 腿加载原生腿存根——例如 `import _light_sys` 会让
# sys.stderr.write 这类真模块能力整段消失（事件总线.light 依赖它）。
_PYTHON_LEG_PURE_LIGHT_ALIAS = frozenset({'re'})


# =============================================================================
# Python代码生成器
# =============================================================================

class PythonCodeGenerator:
    """光明到Python代码生成器"""

    # L-070：光明程序入口名集合，与原生腿对齐（src/llvm/codegen_typed.py:6328
    # 的 main_names）。`函数 主()` / `段落 主：` 此前只发 `def 主():` 定义、
    # 不发调用，主文件产物末尾需补 `if __name__ == '__main__': 主()`。
    ENTRY_FUNCTION_NAMES = ('主程序', '主入口', 'main', '主')

    def __init__(self, stdlib_dir: Optional[str] = None, enable_l4: Optional[bool] = None):
        # T-1869（3F）：L4 外语嵌入块显式开关（None 时读环境变量 LIGHT_ENABLE_L4，默认关闭）
        self._enable_l4 = enable_l4
        self.indent_level = 0
        self.indent_str = "    "  # 4空格缩进
        self.output_lines: List[str] = []
        self._indent_cache: Dict[int, str] = {}
        # 编译期注入的 stdlib 绝对路径（由编译器在安装目录里解析得到）。
        # 这是修复「编译产物找不到 _light_import_hook / 标准库」的根因：
        # 产物运行环境通常与 Light 安装目录不相邻，仅靠相对探测会落空，
        # 于是 import _light_import_hook 被静默吞掉、from 中文模块/标准库 全部
        # ModuleNotFoundError。注入绝对路径后，产物自带可靠锚点。
        self._stdlib_dir = stdlib_dir
        
        # 追踪导入的符号
        self._imported_symbols: set = set()
        # L-019：`新建 X(...)` 的合法操作数集合（本模块定义的类 + 显式导入的符号）。
        # 只用于判定「新建 的操作数是不是类名」，从而在被同名局部变量遮蔽时改走全局
        # 查找；**不做任何无条件改写**，以免误伤 `设 工厂 为 甲` + `新建 工厂()`
        # 这种「用持有类的变量实例化」的合法写法。
        self._instantiable_names: set = set()
        # L-019：正在生成的赋值语句的目标名。右侧表达式是在「目标尚未绑定」的语义下
        # 生成的（_bind_local 在其后才调用），但发射出的 Python 里目标名一旦在函数体
        # 中被赋值，Python 就视其为整个函数的局部变量、不看书写先后。故需在生成右侧
        # 期间临时登记目标名，才能判定 `设 X 为 新建 X()` 是否会被 Python 遮蔽。
        self._pending_assign_targets: set = set()

        # R72-A（L-172）块级作用域：`令 X 为 V` 在 如果/遍历/当/尝试 块内声明
        # 块级变量，离开块即不可见。Python 无原生块级作用域，用「变量名 mangling」
        # 模拟（R70 任务C 方案决策文档 §4.1）：
        #   - _block_scope_stack：当前函数内的块栈，每层 {原名: mangled 名}；
        #     进入块体 push、离开 pop（见各 _generate_*_stmt 的块体生成处）。
        #   - _outer_block_scopes：闭包（嵌套段落）生成时携带进来的外层函数块映射
        #     （只读），让嵌套段落能读到/写穿（L-006 nonlocal）外层块级变量。
        #   - _block_var_counter：mangled 名唯一编号（全文件递增，跨函数不复用），
        #     mangled 形如 `_令3_块内`。
        self._block_scope_stack: list = []
        self._outer_block_scopes: list = []
        self._block_var_counter: int = 0
        
        # 是否需要导入 ABC/abstractmethod
        self._needs_abc = False
        self._needs_dataclass = False  # R73-C 数据类/记录类型
        self._needs_enum = False  # R76-B（G-14）一等枚举需要 import enum

        # 是否需要导入 asyncio
        self._needs_asyncio = False

        # R113-R2（LP-D-012 第二缺口）：模块顶层定义的 async 段落名集合。
        # 模块顶层裸调用 async 段落会得到 never-awaited 协程（rc=0、无输出、
        # RuntimeWarning），这里在 ParagraphCall 语句发射时据此包 asyncio.run。
        self.async_paragraphs: set = set()

        # R167-T4（L-239 同族形态①）：本模块顶层**同步**段落名集合，与
        # `async_paragraphs` 同时由 `_prescan_async_paragraphs` 预扫描填充。
        # 用处：`等待 X()` 中 X 若是同步段落，PY 腿不得发 `await X()`
        # （`X()` 求值为 None ⇒ `TypeError: object NoneType can't be used in
        # 'await' expression`），而原生腿容忍非协程句柄、rc=0 正常跑完。
        self.sync_paragraphs: set = set()

        # R99 路 B（LP-D-012）：并行块需要 concurrent.futures
        self._needs_concurrent = False

        # A2-4：本文件出现过的泛型参数名（有序、去重）。泛型早就解析进了 AST
        # （parser_stmt.py:4059 类 / :4449 段落 / :5973 类型别名 → generic_params），
        # 类型层也消费了（type_inferencer.py:329），但发射侧此前全文 grep
        # `generic_params|TypeVar|Generic` 零命中——`类 栈[T]:` 被编成 `class 栈:`，
        # 泛型信息在产物里彻底消失。这里收集，generate() 末尾统一补
        # `from typing import Generic, TypeVar` 与 `T = TypeVar('T')`。
        self._generic_params: List[str] = []

        
        # 运行时类型检查开关（默认关闭，零开销）
        self._runtime_type_check = False
        
        # 多语句匿名函数计数器（生成 _light_lambda_N 命名函数）
        self._lambda_counter: int = 0
        
        # B5：推迟语句计数器（生成 _light_defer_N 命名函数）
        self._defer_counter: int = 0
        
        # B5：异步遍历泛化——是否需要 _light_async_iter 辅助函数
        self._needs_async_iter: bool = False
        
        # 中文数字映射
        self.chinese_numbers = {
            '零': 0, '一': 1, '二': 2, '三': 3, '四': 4,
            '五': 5, '六': 6, '七': 7, '八': 8, '九': 9,
            '十': 10, '百': 100, '千': 1000, '万': 10000
        }
        
        # 类属性追踪（用于方法内自动添加 self. 前缀）
        self._class_attr_names: set = set()
        # R60 任务1：类名 → 属性名集合 注册表（按生成顺序登记），供子类沿
        # 继承链并入基类属性名（`己X` 读取位展开需要基类声明的属性）。
        self._class_attr_registry: dict = {}
        # 类方法名追踪（用于方法内自动添加 self. 前缀调用其他方法）
        self._class_method_names: set = set()
        self._in_class_method: bool = False
        # 用户自定义函数名追踪（避免内置函数映射覆盖用户定义）
        self._user_defined_functions: set = set()
        # 当前方法参数名追踪（避免将参数名误判为类属性）
        self._current_method_params: set = set()
        # 局部变量名追踪（作用域敏感）：一旦某名字被「设/段落参数/循环变量/
        # with-as/解包/异常绑定」等形式绑定为局部变量，它就遮蔽同名的内置函数
        # 映射（映射→map、读取→input、范围→range 等），此后不再做内置式改写。
        # 进出段落/类方法时用 _push_scope/_pop_scope 保存与恢复，防止局部名泄漏
        # 到模块级或污染兄弟段落。存的是「光明源码里的原始名字」（与 expr.name、
        # _user_defined_functions 的键一致），不是 sanitize 之后的 Python 名。
        self._local_variables: set = set()
        
        # L-006：闭包内修改外层函数局部标量的 nonlocal 检测。
        # _function_locals_stack：栈，每层对应一个外层函数「自己绑定」的局部名
        #   （不含继承来的名字）；栈顶是当前正在生成的函数。
        # _pending_nonlocal：当前函数体内检测到「赋值给外层函数局部名」的名字，
        #   函数体生成完毕后统一发射 nonlocal 声明。
        # _binding_params：绑定段落/方法参数期间置真，参数遮蔽不触发 nonlocal。
        self._function_locals_stack: list = []
        self._pending_nonlocal: set = set()
        self._binding_params: bool = False
        # 当前函数（段落/方法/匿名）的形参名集合。参数遮蔽内置映射时必须压过
        # _user_defined_functions——段落名本身就在该集合里（见 _shadows_builtin）。
        self._current_params: set = set()
        
        # 是否在函数/段落内部（控制 return 生成）
        self._in_function: bool = False
        # 是否在「异步 段落」内部（控制 等待 / 异步 作用域 的上下文校验，
        # 用于给出中文编译错误而非裸 Python SyntaxError）
        self._in_async_function: bool = False
        
        # 是否在循环内部（控制 break/continue 生成）
        self._in_loop: bool = False
        
        # 方法名映射（中文到英文）
        self.method_name_map = {
            '追加': 'append',
            '添加': 'append',
            '插入': 'insert',
            '删除': 'remove',
            '弹出': 'pop',
            # L-077：列表补 .移除(值)（按值删）与 .弹栈()（栈语义，弹末尾）
            '移除': 'remove',
            '弹栈': 'pop',
            '清空': 'clear',
            '反转': 'reverse',
            '包含': '__contains__',
            '排序': 'sort',
            '获取': 'get',
            '设置': '__setitem__',
            # R152-D1：Python 特殊方法（dunder）名映射第二批。
            # 动机：`stdlib/集合工具.light` 的 默认字典 / 命名元组 需要「缺失键读拦截」
            # 与「动态字段属性访问 / 实例可调用」三类对象模型能力；三者都能**纯 .light 表达**，
            # 唯一的缺口是光明方法名到 Python 特殊方法名的映射缺失（定义侧同表派生，见
            # _method_def_name_map），故只补表项、不动 codegen 其它路径。
            #   · 缺失 -> __missing__ ：dict 子类缺键读时 dict.__getitem__ 回调它
            #     （Python 官方 defaultdict 就是这么实现的），比拦截 __getitem__ 更省更稳。
            #   · 取属性 -> __getattr__：普通属性查找失败后的兜底钩子，可按字符串键
            #     返回动态字段值（命名元组字段名运行期才可知，光明类字段是静态声明的）。
            #   · 调用   -> __call__   ：让类实例本身可调用（`点(3,4)` 生成新命名元组实例）。
            # 冲突复核（2026-10-15，快照口径：全仓 *.light，排除 .git/_*_scratch/_archive
            # 等）：当次结论为 `.调用(`/`.缺失(`/`.取属性(` 调用 0 处；`段落 调用`/`缺失`/
            # `取属性` 三类定义也为 0 处；同名不同词的 调用函数/调用AI/调用处理器 属不同键，
            # 不受影响，故本批映射当时零既有语义迁移。**这是当日快照，现状已漂移**：
            # R152 收口（2026-10-16，af3783192）次日在 `stdlib/集合工具.light` 落地 3 处定义——
            #   第 33 行 `段落 缺失(键):`、第 191 行 `段落 取属性(名):`、
            #   第 209 行 `段落 调用(*值们):`。
            # 这 3 处正是本表三键的**使用者/受益者**（按设计生效，不是意外命中）；调用侧
            # 仍为 0 处，故无既有语义迁移，但定义侧已非 0 处，不要再用旧结论做判据。
            # 最关键的坑：类内 `段落 调用` 编译成 `__call__` 后，实例上**不存在**名为
            # `调用` 的属性，`实例.调用` 取属性会 AttributeError；要当回调传就传**实例本身**
            # （T-0431 结论）。
            # 重新核实（在 light 仓根跑；Windows 用 rg / Select-String 等价替换 grep）：
            #   定义：grep -rn '段落 \(调用\|缺失\|取属性\)(' --include='*.light' .
            #   调用：grep -rn '\.\(调用\|缺失\|取属性\)(' --include='*.light' .
            #   两者都排除 .git / node_modules / __pycache__ / _*_scratch / _archive。
            '缺失': '__missing__',
            '取属性': '__getattr__',
            '调用': '__call__',
            # 字符串方法
            '转大写': 'upper',
            '转小写': 'lower',
            '替换': 'replace',
            '截取': 'slice',
            '开头': 'startswith',
            '结尾': 'endswith',
            '去除空白': 'strip',
            '分割': 'split',
            '连接': 'join',
            '查找': 'find',
            '计数': 'count',
            # R72-E · L-159/L-175：str.encode / bytes.decode 中文别名。
            # Python 侧本就是内建方法（str.encode('utf-8')、bytes.decode('utf-8')），
            # 但光明用户按中英文混排写「原文.编码("utf-8")」/「字节.解码("utf-8")」
            # 时，映射缺失会发出 `原文.编码("utf-8")`，运行期
            # AttributeError: 'str' object has no attribute '编码'。
            # 中文方法名与 Python 内建方法名严格不冲突（str/bytes 均无「编码」「解码」属性），
            # 故直接进 method_name_map 即可，无需运行期 helper。
            '编码': 'encode',
            '解码': 'decode',
        }

        # 方法定义名映射：与方法调用映射(method_name_map)保持一致，使
        # 用户自定义类的方法“定义名”与“调用名”在生成的 Python 中一致。
        # 调用侧 method_name_map 会把 弹出->pop、插入->insert 等翻译成中文
        # 调用(obj.pop())，但定义侧原先保留中文(def 弹出)，导致
        # 'X' object has no attribute 'pop'。此处把定义名也翻译过去即可对齐。
        # 排除 长度/取长度/包含：它们的调用被特判为 len(obj) / (item in obj)，
        # 与方法签名不匹配，翻译成 __len__/__contains__ 会破坏参数，故保留中文。
        self._method_def_name_map = {
            k: v for k, v in self.method_name_map.items()
            if k not in ('长度', '取长度', '包含')
        }

        # 模块名映射（中文到Python模块）
        # 注意：有独立 stdlib 实现（含中文函数名）的模块不要映射到 Python 标准库
        self.module_name_map = {
            # Day1（2026-10-01）：`正则` 是 `正则表达式` 的短名别名。
            # 判据：`light-merge/tests/test_module_system.py:256-297` 的
            # `从《正则》导入《搜索》` 系用例因此长期 skip（运行时
            # `No module named '正则'`），而 stdlib 下只有 `正则表达式.light/.py`。
            # 只补这一个短名，不动任何既有模块的解析顺序；全仓已确认无代码依赖
            # 名为 `正则` 的独立模块，故不会抢名。
            '正则': '正则表达式',
        }
        
        # 异常名映射（中文→Python）
        self.exception_name_map = {
            '迭代停止': 'StopIteration',
            '值错误': 'ValueError',
            '类型错误': 'TypeError',
            '索引错误': 'IndexError',
            '键错误': 'KeyError',
            '属性错误': 'AttributeError',
            '导入错误': 'ImportError',
            '零除错误': 'ZeroDivisionError',
            '文件错误': 'FileNotFoundError',
            '运行时错误': 'RuntimeError',
            '溢出错误': 'OverflowError',
            '递归错误': 'RecursionError',
            '内存错误': 'MemoryError',
            '系统错误': 'SystemError',
            '断言错误': 'AssertionError',
            '停止迭代': 'StopIteration',
            '错误': 'Exception',
            '异常': 'Exception',
        }
        
        # 运算符映射
        self.operator_map = {
            '+': '+',
            '-': '-',
            '*': '*',
            '/': '/',
            '>': '>',
            '<': '<',
            '==': '==',
            '!=': '!=',
            '>=': '>=',
            '<=': '<=',
            '加': '+',
            '减': '-',
            '乘': '*',
            '除': '/',
            '除以': '/',
            '整除': '//',  # 整数除法（对应Python的//）
            '模': '%',
            '幂': '**',
            '%': '%',
            '^': '**',
            '大于': '>',
            '小于': '<',
            '等于': '==',
            '不等于': '!=',
            '大于等于': '>=',
            '小于等于': '<=',
            '不小于': '>=',   # P2-3：比较运算符短形式
            '不大于': '<=',   # P2-3：比较运算符短形式
            '且': 'and',
            '与': 'and',
            '或': 'or',
            '非': 'not',
            # 位运算（中文中缀）
            '位与': '&',
            '位或': '|',
            '位异或': '^',
            '左移': '<<',
            '右移': '>>',
            '位非': '~',
        }
        
        # 内置函数映射
        self.builtin_map = {
            # 基础函数
            '印': 'print',
            '打印': '_light_output',
            '显示': 'print',
            '输出': '_light_output',

            # === A9 收口：L-036/037/044/045 ===
            # 四条散落登记统一收拢到本小节。纯登记形态整理：映射 VALUE 与语义零变更。
            #
            # A9 · L-045 写 → _light_builtin.写入输出 （write，不换行；范式 C）
            #   v7 单 31-F：`写`=write，与 `印`=print 同属 L0 冻结表
            #   docs/language/l0-core.md:91-96「## 输出（2字）」，src/ 从未落地。
            #   旧行为是**静默错编**：`写(甲)` 原样发射 `写(甲)` → 运行期 NameError。
            #
            #   走「范式 C」而不是进关键字表（范式 B），是用户裁决的路线，理由三条
            #   （详见工单 31-F）：
            #   (1) `写` 全仓代码侧词内 797 处（大写 99 / 小写 80 / 转小写 27 …），
            #       进 `ALL_KEYWORDS` + compound-safe 表会把 `大写`/`小写` 从中间切开；
            #   (2) `积木库/blocks_v5/网络/HTTP方法判断.light` 把 `写` 当**数据值**用
            #       （`POST, 写, 其他` 的分支枚举），进关键字表会把那种写法改坏，而
            #       builtin_map 只在**调用点**生效，天然兼容；
            #   (3) 先例就在上面三行：`印`→print 也是靠这张表落地的，词法层零改动。
            #
            #   映射到 `写入输出` 而不是 print：`写` 的语义是 write（不换行），
            #   stdlib/builtins.py:337 的 `写入输出` 正是 `sys.stdout.write` + flush。
            '写': '_light_builtin.写入输出',
            #
            # A9 · L-037 断言 → _light_assert （断言语句/调用）
            #   语句起始的 `断言 <条件>，<消息>` 由 parser 走 AssertStmt（parser_stmt）；
            #   括号写法 `断言(条件, 消息)` 被拆回 条件 + 消息，防止元组恒真 no-op。
            #   helper 由 codegen 在 :1094 现场生成 `def _light_assert(_cond, _msg='')`，
            #   替代原先被降级为元组的 no-op（曾导致全量测试静默假绿）。
            '断言': '_light_assert',
            #
            # A9 · L-044 文本 → str （类型转换，与 字符串/整数 同表；范式 C）
            #   `文本(变量/索引)` 以变量/索引为实参时曾漏出裸 `文本`
            #   （运行期 name '文本' is not defined），字面量实参与变量实参走了
            #   不同表现。这里与 `字符串`/`整数` 同表，统一生成 str() 内置调用。
            #   `文本` 若被 `设 文本 为 …` 绑定为局部变量，_shadows_builtin 会压过此映射。
            '文本': 'str',
            #
            # A9 · L-036 取可选 → _light_builtin.取可选 （安全访问可选字段，缺省默认 空）
            #   纯数据登记，不改编译逻辑。原注释指真身在 stdlib/内置核心字典.light:47，
            #   但**该实现当前未落地**：全仓 stdlib 无 `取可选` 定义/暴露，调用即
            #   AttributeError（tests/test_codegen.py 的空壳护栏同揪出）。本收口不改
            #   stdlib；补真身或撤映射交由 P0-A 泳道统一裁决。
            '取可选': '_light_builtin.取可选',

            # ---- A2-3 异步并发原语 ----
            # 为什么放在 builtin_map 而不是继续往 src/lexer.py 的标识符白名单里加名字：
            # 白名单只保证「这几个汉字不被切开」，codegen 不认就原样发射成一个裸标识符，
            # 用户写了就是运行期 NameError。第二轮总纲 §5 把这种「词法白名单式假实现」
            # 列为明令禁止的形态——加名字必须同时加映射。
            #
            # 这几条落在这里而不是 `_light_builtin.*`：它们就是 asyncio 的语义本身，
            # 没有需要包一层的地方；`import asyncio` 由 :2453 那处按需触发，与
            # `异步 运行`（RunAsyncStmt，:1101）共用同一个 _needs_asyncio 开关。
            #
            # `并发等待` 需要把列表实参摊平成 *args，`首个完成` 需要补
            # return_when kwarg，两处都在 :2495 附近。
            '异步睡眠': 'asyncio.sleep',
            '睡眠异步': 'asyncio.sleep',
            '限时': 'asyncio.wait_for',
            '创建任务': 'asyncio.create_task',
            '并发等待': 'asyncio.gather',
            '首个完成': 'asyncio.wait',

            # 这里**故意没有** `异步读取文件`/`异步写入文件`/`异步追加文件`。
            # 曾经加过 `'异步读取文件': '_light_builtin.异步读取文件'` 这样三条，
            # 但 `stdlib/builtins.py` 里没有这三个函数（真实现只在
            # `stdlib/lightpub/异步运行时.py`，那份第一行是裸 `import aiofiles`），
            # 而 `stdlib/` 是本轮明令不许碰的地盘。映射指向不存在的目标只是把
            # NameError 换成 AttributeError，属于「只有壳」的形态，所以撤掉。
            # 名字仍留在 `src/lexer.py` 的复合词表里——那是为了不被关键字 `异步`
            # 切成两截（切开会静默错编，详见该处注释），当前行为是**响亮报错**。
            # 补零依赖实现见 `docs/known_issues.md` 的移交条目。



            '读取': 'lambda *a: input(*a).rstrip("\\r\\n")',
            '输入': 'lambda *a: input(*a).rstrip("\\r\\n")',
            '长': 'len',
            '长度': 'len',
            # 码点（字符 <-> 码位），原生腿在 src/llvm/runtime_typed.c 用 dv_ord/dv_chr 实现
            '码位': 'ord',
            '字符自码位': 'chr',
            # T-1813：增量 UTF-8 解码器（src 后端映射到 codecs 增量解码器）
            'UTF8增量解码器': '_LightUTF8Decoder',
            # 大写十六进制（无 0x 前缀），与 dv_hex 一致
            '十六进制': 'lambda n: format(n, "X")',
            '首': 'lambda x: x[0]',
            '末': 'lambda x: x[-1]',
            # 可空类型解包（等价于 值!）
            'unwrap': '_light_unwrap',
            '解包': '_light_unwrap',
            
            # 数学函数（P1-1：补全反向映射）
            '求和': 'sum',
            '求最大': 'max',
            '求最小': 'min',
            '最大值': 'max',
            '最小值': 'min',
            '绝对值': 'abs',
            '四舍五入': 'round',
            '次方': 'pow',
            '范围': 'range',
            '全部': 'all',
            '任意': 'any',
            '整数': 'int',
            '浮点数': 'float',
            '字符串': 'str',
            '列表': 'list',
            '字典': 'dict',
            '集合': 'set',
            '布尔': 'bool',
            '类型': 'type',
            # T-0790：补转译腿缺的「类型名」——原生腿 dv_get_type_name 返回
            # Python 类型名（str/int/...），这里同口径对齐，避免用户从原生腿
            # 迁到转译腿时踩「名称错误」。
            '类型名': 'lambda x: type(x).__name__',
            # T-0790：`取类型` 是历史别名。转译腿补上正确语义；原生腿的分支
            # 因词法层把 `取类型` 切成 `取`+`类型` 而不可达（运行输出 `取 int`），
            # 语义分歧登记在 docs/内置名×腿矩阵.json（issue T-0790，带到期日）。
            '取类型': 'lambda x: type(x).__name__',
            '去重': 'lambda x: list(set(x))',
            # 数学函数补充（LLVM后端已有，Python后端补齐）
            '平方根': 'math.sqrt',
            '对数': 'math.log',
            # T7A 对齐 LLVM 路由（src/llvm/codegen_typed.py:2380-2394）：stdlib 数学.light
            # 以 `_light_builtin.自然对数/常用对数/对数2(x)` 调用（数学.light:105/110/115），
            # 之前 map 里只有「对数」，这三个名字查不到就原样发射属性访问，运行期
            # AttributeError: module 'light_builtins' has no attribute '自然对数'。
            '自然对数': 'math.log',
            '常用对数': 'math.log10',
            '对数2': 'math.log2',
            '指数': 'math.exp',
            '正弦': 'math.sin',
            '余弦': 'math.cos',
            '正切': 'math.tan',
            '反正弦': 'math.asin',
            '反余弦': 'math.acos',
            '反正切': 'math.atan',
            '反正切2': 'math.atan2',
            '阶乘': 'math.factorial',
            '向上取整': 'math.ceil',
            '向下取整': 'math.floor',
            '最大公约数': 'math.gcd',
            '幂': 'pow',
            '平方': "lambda x: x*x",
            '立方': "lambda x: x*x*x",
            # 数学运算符的函数式别名：对齐 LLVM 路径 dv_div / dv_mod（floor 整除 / 取模）。
            # 解释器原先仅把「整除」作 // 中缀、且完全无「取模」中缀/函数式，
            # 导致 stdlib 以 整除(a,b) / 取模(a,b) 函数式调用时 NameError（原生腿复刻实证）。
            '整除': 'lambda a, b: a // b',
            '取模': 'lambda a, b: a % b',
            # 字符串 运算符/方法 的函数式别名：对齐 LLVM 路径 大写/小写/重复/转文本 派发。
            # 解释器原先只对「转大写/转小写」作函数式、缺「大写/小写」，且完全无
            # 函数式「重复/转文本」，导致 stdlib 以 大写(x)/重复(x,n)/转文本(x) 调用时
            # NameError（非 LLVM 路径复刻实证，同源 R13C）。
            '大写': '_light_builtin.转大写',
            '小写': '_light_builtin.转小写',
            '重复': 'lambda s, n: s * n',
            '转文本': 'str',
            # 随机数：对齐 LLVM 路径 random() 派发。解释器原先只注册 随机/随机整数/
            # 随机浮点/随机选择，缺 0 参的 随机数()（stdlib 以 随机数() 取 [0,1) 双精度），
            # 导致 生成随机字符串 等以 随机数() 调用时 NameError（非 LLVM 路径复刻实证）。
            '随机数': 'random.random',
            # 字符串方法名当函数调用的别名：对齐 LLVM 路径 分割/查找 派发。
            # 解释器原先只把 分割/查找 放字符串方法表（.分割()/.查找()），
            # stdlib 以 分割(x,sep)/查找(x,sub) 函数式调用时 NameError（非 LLVM 路径复刻实证）。
            '分割': 'lambda s, sep: s.split(sep)',
            '查找': 'lambda s, sub: s.find(sub)',
            # 随机函数
            '随机': 'lambda *a: __import__("random").random()',
            '随机整数': 'random.randint',
            '随机浮点': 'random.uniform',
            '随机选择': 'random.choice',
            '洗牌': 'lambda seq: __import__("random").sample(list(seq), len(list(seq))) if hasattr(seq, "__len__") else seq',
            # 字符串操作函数
            '拼接': "lambda *a: (a[-1] if len(a) > 1 else '').join(str(x) for x in a[0])",
            '切分': "lambda x, sep=None: list(x) if sep is None else x.split(sep)",
            
            # 文件I/O
            '读取文件': '_light_builtin.读取文件',
            '_读文件': '_light_builtin._读文件',
            '写入文件': '_light_builtin.写入文件',
            # LH-28：原子写入（临时文件 + fsync + os.replace），避免读到半个文件
            '原子写入': '_light_builtin.原子写入',
            '追加文件': '_light_builtin.追加文件',
            '文件存在': '_light_builtin.文件存在',
            '是文件': '_light_builtin.是文件',
            '目录存在': '_light_builtin.目录存在',
            '路径存在': '_light_builtin.路径存在',
            '创建目录': '_light_builtin.创建目录',
            '删除文件': '_light_builtin.删除文件',
            '删除目录': '_light_builtin.删除目录',
            '列出目录': '_light_builtin.列出目录',
            '列出文件': '_light_builtin.列出文件',
            '文件大小': '_light_builtin.文件大小',
            '复制文件': '_light_builtin.复制文件',
            '重命名': '_light_builtin.重命名',
            '复制目录': '_light_builtin.复制目录',
            '删目录树': '_light_builtin.删目录树',
            '创建临时目录': '_light_builtin.创建临时目录',
            '查找目录列表': '_light_builtin.查找目录列表',
            '读二进制文件': '_light_builtin.读二进制文件',
            '写入二进制文件': '_light_builtin.写入二进制文件',
            
            # 路径操作
            '绝对路径': '_light_builtin.绝对路径',
            '连接路径': '_light_builtin.连接路径',
            '目录名': '_light_builtin.目录名',
            '文件名': '_light_builtin.文件名',
            '扩展名': '_light_builtin.扩展名',
            
            # 系统函数
            '环境变量': '_light_builtin.环境变量',
            # R71-E（L-160/L-174）：主目录/随机UUID 零导入内置，
            # 真身 stdlib/内置核心系统.light（纯光明，builtins.py 已转发）。
            '主目录': '_light_builtin.主目录',
            '随机UUID': '_light_builtin.随机UUID',
            '设置环境变量': '_light_builtin.设置环境变量',
            '参数列表': '_light_builtin.参数列表',
            '用户参数': '_light_builtin.用户参数',
            '退出程序': '_light_builtin.退出程序',
            '当前目录': '_light_builtin.当前目录',
            '切换目录': '_light_builtin.切换目录',
            '执行命令': '_light_builtin.执行命令',
            '移动文件系统': '_light_builtin.移动文件系统',

            # 系统原语（第九轮 S2 · 外发任务_内置与直调S2）
            # 对应 任务书/缺失内置清单.json 的全部 20 条；每一条都在 stdlib/builtins.py
            # 顶层有同名纯 Python 转发函数（tests/test_codegen.py::Test内置映射与实现咬合
            # 绑定一条都不能指空）。
            # 常量（只读..不跟随符号链接）以「零参函数」落地，调用点必须显式带括号写
            # `只写()`：裸写 `只写` 走的是标识符通路，原样发射成 Python 裸名 → NameError
            # （已实测；见 stdlib/路径护栏.light:414-427），return int 与 `加上` 位运算兼容。
            '真实路径': '_light_builtin.真实路径',
            '文件状态': '_light_builtin.文件状态',
            # R149-A：文件系统平台原语第一批。builtin_map 只在**调用点**生效，
            # 必须在这里登记裸名，否则前端把 `磁盘用量(...)` 当未定义变量报
            # 「变量必须先定义后使用」（已实测）。原生腿同名内置见
            # src/llvm/codegen_typed.py，两腿共用同一套中文名。
            '是否可执行': '_light_builtin.是否可执行',
            '设置权限': '_light_builtin.设置权限',
            '创建符号链接': '_light_builtin.创建符号链接',
            '读取符号链接': '_light_builtin.读取符号链接',
            '磁盘用量': '_light_builtin.磁盘用量',
            '文件锁定': '_light_builtin.文件锁定',
            '文件解锁': '_light_builtin.文件解锁',
            '设置文件所有者': '_light_builtin.设置文件所有者',
            # R151-D1：线程原语 + 目录监控（对齐 stdlib/文件系统.py 参考语义）
            '文件监控线程': '_light_builtin.文件监控线程',
            '等待线程': '_light_builtin.等待线程',
            '停止线程': '_light_builtin.停止线程',
            '目录监控': '_light_builtin.目录监控',
            '停止目录监控': '_light_builtin.停止目录监控',
            '停止所有监控': '_light_builtin.停止所有监控',
            # R151-D2：归档/解压（store 模式 zip + 未压缩 tar，对齐 stdlib/文件系统.py）
            '归档': '_light_builtin.归档',
            '解压': '_light_builtin.解压',
            # R151-D3：统计族（对齐 stdlib/数学.py 中位数/方差/均值等高阶函数）
            '求和': '_light_builtin.求和',
            '均值': '_light_builtin.均值',
            '方差': '_light_builtin.方差',
            '标准差': '_light_builtin.标准差',
            '最小值': '_light_builtin.最小值',
            '最大值': '_light_builtin.最大值',
            '中位数': '_light_builtin.中位数',
            # R151-D3：XML 解析/生成（最小子集，对齐 JSON转XML 等函数）
            'XML解析': '_light_builtin.XML解析',
            'XML生成': '_light_builtin.XML生成',
            # R151-D3：高精度 Decimal（字符串级算术，对齐 stdlib/数学.py Decimal 族）
            '十进制加': '_light_builtin.十进制加',
            '十进制减': '_light_builtin.十进制减',
            '十进制乘': '_light_builtin.十进制乘',
            '十进制除': '_light_builtin.十进制除',
            '十进制比较': '_light_builtin.十进制比较',
            '句柄状态': '_light_builtin.句柄状态',
            '低级打开': '_light_builtin.低级打开',
            '低级读': '_light_builtin.低级读',
            '低级写': '_light_builtin.低级写',
            '低级关闭': '_light_builtin.低级关闭',
            '随机字节': '_light_builtin.随机字节',
            '原子替换': '_light_builtin.原子替换',
            '环境枚举': '_light_builtin.环境枚举',
            '单调时钟': '_light_builtin.单调时钟',
            '常量时间比较': '_light_builtin.常量时间比较',
            # 8 个打开标志常量
            '只读': '_light_builtin.只读',
            '只写': '_light_builtin.只写',
            '新建': '_light_builtin.新建',
            '截断': '_light_builtin.截断',
            '追加': '_light_builtin.追加',
            '独占': '_light_builtin.独占',
            '二进制': '_light_builtin.二进制',
            '不跟随符号链接': '_light_builtin.不跟随符号链接',

            # 标准输入输出
            '读取行': '_light_builtin.读取行',
            '读取N字节': '_light_builtin.读取N字节',
            '写入输出': '_light_builtin.写入输出',
            '打印输出': '_light_builtin.打印输出',
            '刷新输出': '_light_builtin.刷新输出',
            '写入错误': '_light_builtin.写入错误',
            '打印错误': '_light_builtin.打印错误',

            # JSON 处理
            # L-008：注册别名，使 序列化/反序列化 作为 JSON 内置直接可用，
            # 不必先 `从 JSON 导入 序列化JSON`（缺陷账 L-008 期望能力：
            # 避免同名不同函数「序列化 vs 序列化JSON」）。
            '序列化': '_light_builtin.序列化JSON',
            '反序列化': '_light_builtin.解析JSON',
            '解析JSON': '_light_builtin.解析JSON',
            '序列化JSON': '_light_builtin.序列化JSON',
            '美化JSON': '_light_builtin.美化JSON',

            # T5B：编码 / 哈希 runtime 内建（非 LLVM 路径）。
            # stdlib 的 Base64.light / 哈希.light 按函数名调用 `_b64_encode` 等别名；
            # LLVM 原生腿同名映射在 src/llvm/codegen_typed.py:2482+（C 层 dv_*），
            # 本后端把它们接到 stdlib/builtins.py（经 _t5b_runtime 的 Python 实现），
            # 字节口径与 dv_* 一致。缺这些映射时解释器执行产物报
            # `name '_md5' is not defined`（冒烟 Base64/哈希 块红，CI-A）。
            '_b64_encode': '_light_builtin._b64_encode',
            '_b64_decode': '_light_builtin._b64_decode',
            '_md5': '_light_builtin._md5',
            '_sha1': '_light_builtin._sha1',
            '_sha256': '_light_builtin._sha256',
            '_sha512': '_light_builtin._sha512',
            '_hmac_sha256': '_light_builtin._hmac_sha256',

            # 函数式编程
            '筛选': 'filter',
            '映射': 'map',
            '归约': 'functools.reduce',
            '折叠': 'functools.reduce',
            '排序': 'sorted',
            # T-0197 · LH-11：`反转` 原映射 Python reversed（返回迭代器，是列表为假），
            # 改走 _light_builtin.反转，返回反转后的新列表；字符串仍返回字符串。
            '反转': '_light_builtin.反转',
            '枚举': 'enumerate',
            '打包': 'zip',

            # 文件操作
            '打开文件': 'open',

            # 字符串工具
            '转整数': '_light_builtin.转整数',
            '转浮点': '_light_builtin.转浮点',
            # T-0197 · LH-07：试探型转换——转不了返回默认，不抛异常。
            '试转整数': '_light_builtin.试转整数',
            '试转浮点': '_light_builtin.试转浮点',
            # T-0197 · LH-14：UTF-8 真实字节数（Content-Length 口径）。
            '字节长度': '_light_builtin.字节长度',
            # T-0197 · LH-07：原在 __all__ 却进不了源码的假登记，补可达。
            '字符串全数字': '_light_builtin.字符串全数字',
            '转串': '_light_builtin.转字符串',
            # v7 单 19：短类型名兼作转换函数。规范把 串()/整()/列() 当一组三兄弟
            # 明文承诺（docs/L2_文言体语法规范_v4.0.md:287 一行内两种身份并用：
            # 设 文字: 串 = 串(123)；同段 :286 整(...)、:288 列(...)），而实现里
            # 只有 列 落地了（:363 '列': '_light_builtin.列'），串 与 整 从缺。
            # 与长名同族（走 stdlib）而不是映射到 str/int，是为了跟已落地的 列 一致。
            # 类型注解一侧不受影响：注解走 _map_type / _TYPE_NAME_MAP 两个
            # 字符串映射，从不读 builtin_map。
            '串': '_light_builtin.转字符串',
            '整': '_light_builtin.转整数',
            '转字符串': '_light_builtin.转字符串',
            '到字符串': '_light_builtin.转字符串',
            '转换字符串': '_light_builtin.转字符串',
            # v7 新单 B：`转成字符串` 是本族第 6 个拼法。
            # 取证：全仓 grep 只在 examples/L2_wenyan/学生模块.light:34,49 与
            # examples/L1_vs_L2_README.md 出现，**实现里从未定义过**，所以
            # examples/L2_wenyan/主程序.light 跑到 字符串化() 就 NameError。
            # 判为「别名从缺」而非「例子写错」：本族已收 转串/串/转字符串/到字符串/
            # 转换字符串 五个同义拼法（:326,:334,:336-338），可见设计上就是宽松收词；
            # 而例子是被测输入不许改（硬规则 2）。补别名零新机制、零新语义。
            '转成字符串': '_light_builtin.转字符串',
            '到数字': '_light_builtin.转浮点',
            '转数字': '_light_builtin.转浮点',
            '字符串长度': '_light_builtin.字符串长度',
            '是字节': '_light_builtin.是字节',
            '显示宽度': '_light_builtin.显示宽度',
            '字符串获取': '_light_builtin.字符串获取',
            '字符串包含': '_light_builtin.字符串包含',
            # C9BI：这三条曾是**空壳映射** —— `stdlib/builtins.py` 里从来没有
            # `包含` / `字符串替换` / `字符串分割` 这三个函数，映射只是把
            # NameError 换成 AttributeError（实测三条都是
            # `AttributeError: module 'light_builtins' has no attribute '包含'`）。
            # 处置口径与 :271-279 那次撤销**不同**——那批（异步读写文件）全仓零调用者
            # 且真实现在明令不许碰的地盘上，所以撤掉；这三个名字的真实现就在
            # `stdlib/builtins.py` 里现成躺着（字符串包含 :512 / 替换字符串 :492 /
            # 分割字符串 :482），且 `包含` 有真调用者
            # （积木库/blocks_v4/集合/集合包含.light:5 的 `包含(输入, 元素)`），
            # 于是按「别名从缺算缺陷」改成指向真实现，零新机制零新语义。
            #
            # ⚠️ `包含` 的实参顺序取「容器在前」：
            #   · 真调用者 `包含(输入, 元素)` 里 输入 是集合、元素 是被找的东西；
            #   · 成员形式 `容器.包含(元素)`（:2956）发射 `(元素 in 容器)`，函数式
            #     等价物正是 包含(容器, 元素)；
            #   · 同族 `字符串包含(text, sub)`、`列表包含(lst, item)` 也都容器在前。
            # 早先降级兜底里写的 `包含 = lambda sub, s`（子在前）与以上三条全相反，
            # 属于孤例错序，已随本次改动一并删掉（那三行现已无人发射）。
            '包含': '_light_builtin.字符串包含',
            '字符串替换': '_light_builtin.替换字符串',
            '字符串分割': '_light_builtin.分割字符串',
            '分割字符串': '_light_builtin.分割字符串',
            '连接字符串': '_light_builtin.连接字符串',
            '替换字符串': '_light_builtin.替换字符串',
            # R123-A1：原生腿认短名 替换(全局调用) 与 右去除(rstrip)；method_name_map
            # 只管成员调用 obj.替换()，全局裸写 替换(...) 原走裸名 → 哈希.light
            # Base64URL编码 NameError。映射到已有 替换字符串；右去除 走 _t5b_runtime。
            '替换': '_light_builtin.替换字符串',
            '右去除': '_light_builtin.右去除',
            '去除空白': '_light_builtin.去除空白',
            # T-0197 · LH-11：`去空白` 补成真实别名（= 去除空白）。与 R129-A 不同，
            # 现在调用点有 `_user_defined_functions` 守卫（:4324）——模块内自定义
            # `段落 去空白`（如 stdlib/分布式/节点网络.light）会压住本映射，不再被劫持。
            '去空白': '_light_builtin.去除空白',
            # R129-A（M1）：AI 友好别名层（安全子集）。AI 写光明代码时第一反应
            # 常写 写入("f", s) / 解析(s) / 去空白(s)，与权威名 写入文件/解析JSON/
            # 去除首尾空白 不同轨。**实测后仅 写入 可安全落地**，回退 解析/去空白：
            #   ① 写入 词法为单个 IDENTIFIER，仓库内无第二个模块级同名段落
            #      （stdlib/文件系统.light:126 是本层薄包装；路径护栏.light:261
            #      是类方法不参与全局裸名）。映射走 builtins 写入文件。
            #   ② 解析 回退：stdlib/JSON核心.light:407 已有 段落 解析(文本)，
            #      stdlib/JSON.light、节点网络.light:408 等既依赖 `从 JSON核心 导入 解析`
            #      → 显式导入的裸名会与 builtin_map 撞车，**破坏既有 JSON 语义**。
            #   ③ 去空白 回退：stdlib/中文文本处理.light:54 与
            #      stdlib/分布式/节点网络.light:410 已自定义 段落 去空白(文本)。
            #      builtin_map 是「无条件重定向」——实测 节点网络.light L403/L404
            #      的 去空白(...) 被改成 _light_builtin.去除空白，绕过模块内
            #      L410 段落定义（产物 L748/L750 vs L761）。**违反「只增不改」红线**。
            # 未映射项（任务书列了但经实测**不可安全落地**，已登记 known_issues）：
            #   · `读取` → 已被冻结为 input（仓库 26 处教学代码 `读取("请输入姓名：")`
            #     依赖此语义），改映射会破坏既有代码，**违反「只增不改」红线**；
            #   · `存在` → 词法被切成 `存 in`（`在` 是关键字），裸名根本无法使用；
            #   · `CSV读取` → 词法被切成 `CSV` + `读取`（`读取` 是关键字）；
            #   · `序列化` → 与 `解析` 同源，JSON核心.light:26 已有段落定义。
            # ⚠️ 潜在风险（已登记 known_issues）：builtin_map 是无条件重定向。
            #   目前 `写入` 安全是因为仓库内唯一模块级 `段落 写入(` 在
            #   stdlib/文件系统.light:126（即本别名层的薄包装本体），其内部
            #   `写入(` 仅出现在注释文本中。**若未来某模块新增 `段落 写入(`
            #   并在定义前裸调 `写入(...)`，会被本映射劫持**，须同步回退。
            '写入': '_light_builtin.写入文件',
            # R129-A 回退项（2026-10-09 二次审计）：
            #   '解析': '_light_builtin.解析JSON'  已删除
            #   '去空白': '_light_builtin.去除空白'  已删除
            # R61 任务3：`去除空格` 是 stdlib/字符串处理.py 的公开函数（实现即
            # s.strip()，与 去除空白 同语义）。原生腿 codegen_typed 早把它与
            # 去除空白/trim/strip 收在同一族（src/llvm/codegen_typed.py:2655），
            # 但 Python 腿 builtin_map 只登记了 去除空白，于是「零导入」纯光明
            # 模块里的裸调用 去除空格 在产物中仍是裸名 → 运行期 NameError
            # （中文数字转换/颜色/格式化/参数解析 共 4 个 .light 中招）。
            # 补同族映射对齐两腿，零新机制零新语义。
            '去除空格': '_light_builtin.去除空白',
            '转大写': '_light_builtin.转大写',
            '转小写': '_light_builtin.转小写',
            '截取': '_light_builtin.截取',
            '子串': '_light_builtin.截取',
            '字符串截取': '_light_builtin.截取',
            '开头': '_light_builtin.开头',
            '结尾': '_light_builtin.结尾',
            '查找子串': '_light_builtin.查找子串',
            '最后索引': '_light_builtin.最后索引',
            '替换字符串次数': '_light_builtin.替换字符串次数',
            '截取到末尾': '_light_builtin.截取到末尾',
            '字符串计数': '_light_builtin.字符串计数',
            '字符串重复': '_light_builtin.字符串重复',
            '字符串反转': '_light_builtin.字符串反转',
            '转标题': '_light_builtin.转标题',
            '去除左侧空白': '_light_builtin.去除左侧空白',
            '去除右侧空白': '_light_builtin.去除右侧空白',
            '字符串对齐居中': '_light_builtin.字符串对齐居中',
            '字符串对齐左': '_light_builtin.字符串对齐左',
            '字符串对齐右': '_light_builtin.字符串对齐右',
            
            # 列表工具
            '列': '_light_builtin.列',
            '列表长度': '_light_builtin.列表长度',
            '列表获取': '_light_builtin.列表获取',
            '列表追加': '_light_builtin.列表追加',
            '列表弹出': '_light_builtin.列表弹出',
            '列表插入': '_light_builtin.列表插入',
            '列表排序': '_light_builtin.列表排序',
            '排序列表': '_light_builtin.排序列表',
            '列表反转': '_light_builtin.列表反转',
            '列表包含': '_light_builtin.列表包含',
            '列表创建': '_light_builtin.列表创建',
            # 新建列表/新建字典：容器创建别名（与 native/LLVM 腿 codegen_typed 的
            # 新建列表/新建字典/列表创建 别名表同口径）。真身 builtins.列表创建/字典创建，
            # 之前漏此二条导致中文内置名原样透传成裸调用，运行期 NameError。
            '新建列表': '_light_builtin.列表创建',
            '副本': '_light_builtin.副本',
            '浅拷贝': '_light_builtin.浅拷贝',
            '深拷贝': '_light_builtin.深拷贝',
            '冻结': '_light_builtin.冻结',
            
            # 字典工具
            '字典': '_light_builtin.字典创建',
            '字典创建': '_light_builtin.字典创建',
            '新建字典': '_light_builtin.字典创建',
            '字典设置': '_light_builtin.字典设置',
            '字典删除': '_light_builtin.字典删除',
            '字典键列表': '_light_builtin.字典键列表',
            '字典值列表': '_light_builtin.字典值列表',
            '字典项列表': '_light_builtin.字典项列表',
            '字典包含键': '_light_builtin.字典包含键',
            '字典获取': '_light_builtin.字典获取',
            # T-0197 · LH-03：宽口径取值——缺键或值为空(null)都返回默认。
            '字典取值': '_light_builtin.字典取值',
            
            # 类型检查
            '是整数': '_light_builtin.是整数',
            '是浮点': '_light_builtin.是浮点',
            '是负零': '_light_builtin.是负零',
            '是字符串': '_light_builtin.是字符串',
            '是列表': '_light_builtin.是列表',
            '是字典': '_light_builtin.是字典',
            '是空': '_light_builtin.是空',
            # T-0197 · LH-02：宽口径空判定（null/""/空列表/空字典）。`是空` 语义不动。
            '皆空': '_light_builtin.皆空',
            '是布尔': '_light_builtin.是布尔',
            '是函数': '_light_builtin.是函数',
            # R142-C · L-074 补齐：字符级判型 是字母/是空白 走 str.isalpha/str.isspace
            # （对齐 stdlib/内置核心判型.light:55/67 与 unified 腿 builtin_map 同口径，
            # 原生腿 _gen_typed_builtin 已在 R127-C 支持）。此前转译腿用这两名报
            # 「未定义的段落」。'是数字符' 已在下方映射（str.isdigit，单字符守卫）。
            '是字母': '_light_builtin.是字母',
            '是空白': '_light_builtin.是空白',
            # T-0197 · LH-08（P0 命名层不兼容变更，推翻 LP-D-016）：
            # 用户侧关键字 `是数字` 改回宽松谓词 `_light_builtin.是数字`
            # （int/float 排 bool，或单个数字字符 str.isdigit）；判「值是否为数值类型」
            # 专用 `是数值`；`是数字符` 是 `是数字` 的等价别名。
            # 迁移口径见 CHANGELOG（原「是数字=是数值」守卫需改用 是数值）。
            '是数字': '_light_builtin.是数字',
            '是数字符': '_light_builtin.是数字',
            '是数值': '_light_builtin.是数值',
            
            # 日期时间
            '时间戳': '_light_builtin.时间戳',
            '格式化时间': '_light_builtin.格式化时间',
            # R123-A1 跨腿内建名一致性：原生腿 codegen_typed 分派认这些中文短名，
            # 转译腿原零映射 → 节点网络.light 写 时间格式化(...) 时裸名 NameError。
            # 时间格式化 对齐已有 格式化时间（strftime）；睡眠秒 对齐 time.sleep。
            '时间格式化': '_light_builtin.格式化时间',
            '睡眠秒': '_light_builtin.睡眠秒',

            # 随机数
            '随机整数': '_light_builtin.随机整数',
            '随机浮点': '_light_builtin.随机浮点',
            '随机选择': '_light_builtin.随机选择',
            # R123-A1：原生腿认 随机位(getrandbits)/播种随机种子(seed)，随机.light 真裸调。
            '随机位': '_light_builtin.随机位',
            '播种随机种子': '_light_builtin.播种随机种子',

            # C FFI 指针/数组/错误处理
            '取地址': '_light_ffi.取地址',
            '解引用': '_light_ffi.解引用',
            '指针偏移': '_light_ffi.指针偏移',
            'FFI错误': '_light_ffi.获取FFI错误',
            '系统错误码': '_light_ffi.获取系统错误码',
            '设系统错误码': '_light_ffi.设系统错误码',
            '创建数组': '_light_ffi.创建数组',
            '设置数组': '_light_ffi.设置数组',
            '分配内存': '_light_ffi.分配内存',
            '释放内存': '_light_ffi.释放内存',
            '设指针值': '_light_ffi.设指针值',
            # C FFI 第三阶段
            '创建回调': '_light_ffi.创建回调函数',
            '创建结构体值': '_light_ffi.创建结构体值',
            '创建枚举': '_light_ffi.创建枚举',
            '创建联合体': '_light_ffi.创建联合体',
            '解析库路径': '_light_ffi.解析库路径',
            '变长参数调用': '_light_ffi.变长参数调用',
            '获取平台': '_light_ffi.获取平台',
            '查找库': '_light_ffi.查找库',
            '结构体大小': '_light_ffi.结构体大小',
            '字段偏移': '_light_ffi.字段偏移',
            '结构体转字节': '_light_ffi.结构体转字节',
            '字节转结构体': '_light_ffi.字节转结构体',
            # C FFI 第四阶段
            '注册回调': '_light_ffi.注册回调',
            '注销回调': '_light_ffi.注销回调',
            '获取回调': '_light_ffi.获取回调',
            'FFI调试': '_light_ffi.启用调试',
            'FFI禁用调试': '_light_ffi.禁用调试',
            'FFI获取日志': '_light_ffi.获取日志',
            '位域设置': '_light_ffi.位域设置',
            '位域获取': '_light_ffi.位域获取',
            '创建函数指针': '_light_ffi.创建函数指针',
            '创建类型别名': '_light_ffi.创建类型别名',
            '定义宏': '_light_ffi.定义宏',
            '获取宏': '_light_ffi.获取宏',
        }
    
    def _prescan_async_paragraphs(self, module) -> None:
        """预扫描：收齐本模块**顶层**段落名，按同步/异步分表，供「等待 X()」判型用。

        R167-T4：`async_paragraphs` 原先只在 `_generate_paragraph` 发射到该段落
        时才登记，于是「被调段落写在调用点之后」时判型拿不到名字，`等待 同步干活()`
        与 `等待 异步干活()` 落进同一条 `await X()` 分支——前者的 PY 腿产物是
        `await 同步干活()` ⇒ `await None` ⇒ `TypeError: object NoneType can't be
        used in 'await' expression`，而原生腿 rc=0 正常跑完（0.88 双腿实测）。
        判型结果不该依赖声明顺序，所以在发射前统一收一遍。

        只收**顶层**段落：类体里的方法不是可被 `等待 X()` 直接调用的段落名，
        与 `_find_entry_paragraph` 的口径一致（不认类体内方法）。

        同步段落名另存 `sync_paragraphs`：判「等待 X()」时两者都在这里查，
        不依赖 `_user_defined_functions`（那是发射期才逐步累积的）。
        """
        for stmt in getattr(module, 'statements', None) or []:
            if not isinstance(stmt, Paragraph):
                continue
            if '异步' in (getattr(stmt, 'modifiers', None) or []):
                self.async_paragraphs.add(stmt.name)
            else:
                self.sync_paragraphs.add(stmt.name)

    def _resolve_await_callable_kind(self, expr):
        """判「等待 X()」被等待的是哪一类可调用对象。

        返回值：
          · 'sync_paragraph' —— 可解析为本模块同步段落（判型有牙）；
          · 'other'          —— 其余全部（异步段落 / 函数值 / 表达式 / 导入名）。
        'other' 一律维持原样发 `await`，不扩大改动面：只有能**确证**是同步段落时
        才动手，判不出来就当异步（与原生腿对「非协程句柄」的容忍顺序无关）。
        """
        if not isinstance(expr, ParagraphCall):
            return 'other'
        名 = getattr(expr, 'name', None)
        if 名 is None:
            return 'other'
        if 名 in self.async_paragraphs:
            return 'other'
        if 名 in self.sync_paragraphs:
            return 'sync_paragraph'
        # stdlib / 导入进来的同名段落不在本模块段落表里，判不出来，不动。
        return 'other'

    def _register_imported_names(self, module) -> None:
        """把 import 显式引入的名字登记为「用户已定义」。

        为什么必须做：内置函数映射（builtin_map）是无条件替换的，
        `范围(0,3)` 会被直接翻译成 `range(0,3)`。于是
        `从《列表工具》导入《范围》` 之后再调用 `范围`，拿到的仍是
        Python 的 range —— 用户导入的东西被静默忽略了。

        （C9BI 订正：这段原先举的例子是「`包含` 映射到并不存在的
        `_light_builtin.包含`，运行期 AttributeError」。那个空壳映射已在
        C9BI 处置掉，`包含` 现在指向真实存在的 `_light_builtin.字符串包含`，
        所以该例子不再成立；本函数要解决的仍是「显式导入被内置映射盖住」。）


        显式导入是用户最强的意图表达，必须压过内置映射。否则
        「用光明写光明标准库」只要撞上内置名就永远调不通。

        这里做整棵树的遍历（含类体、函数体里的局部导入），
        并在生成任何代码之前完成，所以不受书写顺序影响。
        """
        # AST 节点用 __slots__，各类块语句的子语句字段名不统一，逐个尝试
        CHILD_ATTRS = (
            'statements', 'body', 'then_body', 'else_body', 'orelse',
            'try_body', 'catch_body', 'finally_body', 'catch_clauses',
            'methods', 'members', 'cases', 'stages',
        )

        seen = set()

        def walk(node):
            if node is None:
                return
            if isinstance(node, (list, tuple)):
                for item in node:
                    walk(item)
                return
            if id(node) in seen:
                return
            seen.add(id(node))

            if isinstance(node, ImportStmt):
                for sym in (getattr(node, 'symbols', None) or ()):
                    if isinstance(sym, str) and sym:
                        self._user_defined_functions.add(sym)
                        # L-019：导入名同样是「新建」的合法操作数
                        # （如 `从 子智能体 导入 子智能体` 后 `新建 子智能体(...)`）
                        self._instantiable_names.add(self._sanitize_name(sym))
                alias = getattr(node, 'alias', None)
                if isinstance(alias, str) and alias:
                    self._user_defined_functions.add(alias)
                    self._instantiable_names.add(self._sanitize_name(alias))

            # L-019：本模块定义的类名，同样是「新建」的合法操作数
            if isinstance(node, ClassDefinition):
                cname = getattr(node, 'name', None)
                if isinstance(cname, str) and cname:
                    self._instantiable_names.add(self._sanitize_name(cname))

            # v7 单 20：L4 引 C/Go 块导出的函数名与显式 import 同级 —— 都是
            # 「用户显式声明了这个名字」，必须压过 builtin_map。否则 J2 的
            # `引 Go:` 里 //export 求和，光明侧 求和(...) 仍被顶成 sum(...)。
            # 必须放在这个预扫描里而不是 _generate_embed_block 里懒登记：
            # CodeGenerator 是单遍生成，块写在调用点之后时懒登记来不及。
            if isinstance(node, EmbedBlock):
                self._user_defined_functions |= extract_embed_export_names(
                    getattr(node, 'language', '') or '',
                    getattr(node, 'code', '') or '')

            for attr in CHILD_ATTRS:
                child = getattr(node, attr, None)
                if isinstance(child, (list, tuple)):
                    walk(child)

        try:
            walk(getattr(module, 'statements', None))
        except Exception:
            # 预扫描失败不应阻断编译，最坏退化成旧行为
            pass
    
    # ------------------------------------------------------------------
    # 局部变量作用域跟踪（单 03：内置名劫持局部变量）
    #
    # 为什么不复用 _user_defined_functions：那个集合是「整个模块全局、只增不减」
    # 的（import 符号 + 段落名），语义上是"这个名字是用户的函数"。局部变量必须
    # 是作用域敏感的——`段落 甲` 里的 `设 映射 为 …` 不能让 `段落 乙` 里真正想调
    # 内置 `映射(f, 列)` 的地方跟着失效。所以另开一个可保存/恢复的集合。
    # ------------------------------------------------------------------
    def _bind_local(self, *names, declare: bool = False) -> None:
        """把名字登记为「当前作用域的局部变量」。

        接受 str / Parameter 节点 / 可迭代（列表、元组），非法值静默跳过——
        代码生成器不应因为一个绑定形式没见过就整体崩掉。

        declare=True 表示「声明式绑定」（`设` 声明，含解构）：在嵌套函数里建立
        局部遮蔽（L-078）而非改写外层，即不触发 L-006 自动 nonlocal。裸赋值
        （default False）保留写穿语义。
        """
        for n in names:
            if n is None:
                continue
            if isinstance(n, (list, tuple, set)):
                self._bind_local(*n, declare=declare)
                continue
            if not isinstance(n, str):
                # Parameter / Identifier 之类节点：取 .name
                n = getattr(n, 'name', None)
                if not isinstance(n, str):
                    continue
            n = n.strip()
            if not n:
                continue
            # `己.当前` 这类是属性而非局部变量，不登记（否则会误遮蔽同名内置）
            if '.' in n:
                continue
            self._note_function_binding(n, declare=declare)
            self._local_variables.add(n)

    def _note_function_binding(self, name: str, declare: bool = False) -> None:
        """登记一个名字在当前函数作用域的绑定，并做 L-006 nonlocal 检测。

        - 当前不处于任何函数（_function_locals_stack 为空）→ 模块级绑定，跳过。
        - 处于参数绑定阶段（_binding_params）或声明式绑定（declare=True，`设` 声明
          含解构）→ 只记入当前函数帧（供更深层闭包引用），不触发 nonlocal
          （参数遮蔽是合法的；`设` 是建立局部遮蔽（L-078），不是改写外层）。
        - 否则（裸赋值/复合赋值）：该名字若已被「外层函数帧」绑定，说明当前函数
          在**改写**外层函数的局部标量 → 记入 _pending_nonlocal，函数体生成完毕后
          发射 `nonlocal 名`。
        """
        if not self._function_locals_stack:
            return
        if self._binding_params or declare:
            self._function_locals_stack[-1].add(name)
            return
        for frame in self._function_locals_stack[:-1]:
            if name in frame:
                self._pending_nonlocal.add(name)
                break
        self._function_locals_stack[-1].add(name)

    def _push_local_scope(self) -> set:
        """进入段落/方法：继承外层可见的局部名，返回快照供 _pop_local_scope 恢复。

        继承（而非清空）是刻意的：Python 里嵌套函数能读到外层/模块级变量，
        所以外层的 `设 映射 为 …` 在内层依然遮蔽内置 `映射`。
        """
        saved = self._local_variables
        self._local_variables = set(saved)
        return saved

    def _pop_local_scope(self, saved: set) -> None:
        """离开段落/方法：丢弃本作用域新增的绑定，恢复外层视图。"""
        self._local_variables = saved

    # ------------------------------------------------------------------
    # R72-A（L-172）块级作用域：`令 X 为 V`
    #
    # 解析（读/写）一律从内层块向外层块、再到闭包携带的外层函数块映射查找，
    # 命中即发射 mangled 名；未命中走原名（既有语义零变化——`令` 的全语料
    # 实际使用量为 0，见 R70 任务C 方案决策文档 §2 方案B 现状调查）。
    # ------------------------------------------------------------------
    def _push_block_scope(self) -> None:
        """进入 如果/遍历/当/尝试 块体：新开一层块作用域。"""
        self._block_scope_stack.append({})

    def _pop_block_scope(self) -> None:
        """离开块体：丢弃本层块作用域（块内 `令` 声明的映射随之失效）。"""
        if self._block_scope_stack:
            self._block_scope_stack.pop()

    def _resolve_block_scope_name(self, raw_name):
        """按块级作用域查找原名 → mangled 名；未命中返回 None。

        查找顺序：当前函数的块栈（内层→外层）→ 闭包携带的外层函数块映射
        （内层→外层）。raw_name 先过 _sanitize_name（与读写两侧口径一致）。
        """
        if not isinstance(raw_name, str) or '.' in raw_name:
            return None
        if not self._block_scope_stack and not self._outer_block_scopes:
            return None
        name = self._sanitize_name(raw_name)
        for scope in reversed(self._block_scope_stack):
            if name in scope:
                return scope[name]
        for scope in reversed(self._outer_block_scopes):
            if name in scope:
                return scope[name]
        return None

    def _declare_block_var(self, raw_name):
        """`令 X 为 V`：在当前块层登记 X 的 mangled 名并返回之。

        当前无活跃块（函数顶层/模块层写 `令`）→ 返回 None，调用方回退到
        既有的函数级/模块级声明路径（`令` 与 `设` 同义，向后兼容）。
        """
        if not isinstance(raw_name, str) or not self._block_scope_stack:
            return None
        name = self._sanitize_name(raw_name)
        self._block_var_counter += 1
        mangled = f"_令{self._block_var_counter}_{name}"
        self._block_scope_stack[-1][name] = mangled
        # mangled 名按声明式绑定登记进函数帧：既让它参与内置名遮蔽判定，
        # 也让更深层嵌套段落的 L-006 nonlocal 检测能在外层函数帧里找到它。
        self._bind_local(mangled, declare=True)
        return mangled

    def _enter_function_block_boundary(self):
        """进入嵌套段落/方法/匿名函数体：切断块栈，并把外层活跃块映射携带为
        只读外层作用域（闭包捕获块级变量的通道）。返回快照供退出时恢复。"""
        saved = (self._block_scope_stack, self._outer_block_scopes)
        self._outer_block_scopes = self._outer_block_scopes + list(self._block_scope_stack)
        self._block_scope_stack = []
        return saved

    def _exit_function_block_boundary(self, saved) -> None:
        """离开嵌套段落/方法/匿名函数体：恢复块栈与外层映射。"""
        self._block_scope_stack, self._outer_block_scopes = saved

    def _shadows_builtin(self, name) -> bool:
        """该名字是否已被局部变量绑定、从而遮蔽了内置函数映射。

        用户显式定义的函数（_user_defined_functions）走原有护栏，不在此处判定。

        ⚠️ 判定旁支（R151-A 发现，尚未完全拉直）：
        指数/最小值/最大值 同样「参数名 ∈ 段落名 ∩ builtin_map」却不中招，
        而 标准差/排序/求和 中招。差异应出在同一判定的旁支；
        本补丁对两类都安全（产物零差异已证）。
        """
        return (isinstance(name, str)
                and name in self._local_variables
                and (name not in self._user_defined_functions
                     or name in self._current_params))

    # L-045：输出类内置目标（写 族）。parser 对 写/印/显示 的实参解析只吃首个
    # 操作数，`写 "a" + 标签` 会被拆成 BinaryOp(写("a") + 标签)；`打印` 已被 parser
    # 特判（实参吃整条拼接表达式），不在本表里也不会误合并。
    _OUTPUT_TARGETS = frozenset({
        '_light_builtin.写入输出',
        '_light_builtin.写入错误',
        '_light_builtin.打印错误',
        'print',
    })

    # L-055：write 族要求值必须是 str（写入输出/写入错误），print 族接受任意类型。
    # str() 包裹只对 write 族做，print 族保持原样（避免对 print 多余转换）。
    _WRITE_NEEDS_STR = frozenset({
        '_light_builtin.写入输出',
        '_light_builtin.写入错误',
    })

    def _try_merge_output_concat(self, expr):
        """L-045/L-055：检测「输出类内置调用」形态并合并为整体写出。

        L-045 形态①（BinaryOp 拼接尾巴）：parser 把 `写 "x=" + 标签` 拆成
        BinaryOp(ParagraphCall(写, ["x="]), +, 标签)，直接生成是
        `写入输出("x=") + 标签`（写返回 None → TypeError: NoneType + str）。
        这里把二叉链最左叶的输出调用视为「写语句头」，合并成
        `输出目标(<首实参 op 尾巴…>)`，即整条拼接表达式求值后一次写出。

        L-055 形态②（裸函数调用实参）：`写 f(x)` 被 parser 拆成
        FunctionCallExpr(callee=ParagraphCall(写, [f]), args=[x])——`写` 实参解析
        只吃首个操作数 f，尾随 `(x)` 变成对写结果的外层链式调用。直接生成是
        `写入输出(f)(x)`：f 被当值传给 write、x 变成对 write 结果的调用，实参被丢。
        这里合并成 `输出目标(str(f(x)))`——正确传递函数调用结果，并自动对非字符串
        返回值做 str() 转换（写入输出 只接受字符串）。

        L-055 形态③（写族裸调用 + 非字符串实参）：`写 n`（n 为 int）直接生成
        `写入输出(n)` → write() argument must be str, not int。对非字符串字面量实参
        自动包 str()，让非字符串值先转字符串再写出；字符串字面量保持原样。

        返回合并后的代码文本；不是该形态（或输出名被局部变量遮蔽/与用户函数重名）
        返回 None，调用方走常规生成。
        """
        # 形态③：写族 ParagraphCall 裸调用（`写 n` / `写 表达式`）。
        # 仅单实参做类型转换；多实参（write 本就不接受）交给常规生成暴露错误。
        if isinstance(expr, ParagraphCall):
            name = expr.name
            if not isinstance(name, str) or len(expr.args) != 1:
                return None
            if self._shadows_builtin(name) or name in self._user_defined_functions:
                return None
            target = self.builtin_map.get(name)
            if target not in self._OUTPUT_TARGETS:
                return None
            arg = expr.args[0]
            arg_str = self._generate_expr(arg)
            if isinstance(arg, StringLiteral) or target not in self._WRITE_NEEDS_STR:
                return f"{target}({arg_str})"
            return f"{target}(str({arg_str}))"

        # 形态②：FunctionCallExpr(callee=写族ParagraphCall)（`写 f(x)`）。
        if isinstance(expr, FunctionCallExpr):
            callee = expr.callee
            if not isinstance(callee, ParagraphCall):
                return None
            cname = callee.name
            if not isinstance(cname, str) or not callee.args:
                return None
            if self._shadows_builtin(cname) or cname in self._user_defined_functions:
                return None
            target = self.builtin_map.get(cname)
            if target not in self._OUTPUT_TARGETS:
                return None
            inner = self._generate_expr(callee.args[0])
            # L-055 补：`写 转字符串(3)` 的 f 是裸 Identifier（_resolve_identifier_name
            # 不查 builtin_map，返回原名），内置名裸引用会运行期 NameError；
            # 对内置名补 _light_builtin. 前缀，用户函数/局部变量保持原样。
            _fnode = callee.args[0]
            if (isinstance(_fnode, Identifier) and not self._shadows_builtin(_fnode.name)
                    and _fnode.name in self.builtin_map
                    and _fnode.name not in self._user_defined_functions):
                inner = self.builtin_map[_fnode.name]
            tail = []
            for a in expr.args:
                tail.append(self._gen_call_arg(a, inner))
            _call_txt = f"{inner}({', '.join(tail)})"
            if target in self._WRITE_NEEDS_STR:
                _call_txt = f"str({_call_txt})"
            return f"{target}({_call_txt})"

        # 形态①：BinaryOp 拼接尾巴（既有 L-045）。
        node = expr
        while isinstance(node, BinaryOp):
            node = node.left
        if not isinstance(node, ParagraphCall):
            return None
        name = node.name
        if not isinstance(name, str) or not node.args:
            return None
        if self._shadows_builtin(name) or name in self._user_defined_functions:
            return None
        target = self.builtin_map.get(name)
        if target not in self._OUTPUT_TARGETS:
            return None
        if node is expr:
            return None
        merged = self._gen_write_merged(expr, node)
        if target in self._WRITE_NEEDS_STR:
            return f"{target}(str({merged}))"
        return f"{target}({merged})"
    def _gen_write_merged(self, expr, write_call):
        """把 expr 中的 write_call（二叉链最左叶）替换为其首个实参后生成表达式。

        只识别 BinaryOp 结构（write_call 必为最左叶），其余节点交给 _generate_expr；
        运算符与 `包含` 占位符的发射与 _generate_expr 的 BinaryOp 分支同口径。

        R225（T-0445）：与 _generate_binary_chain 同口径改迭代折叠，不再逐层递归。
        老写法对 `写 "a" + b + "c" + …` 的 N 项链是 N 层递归，N≳1000 直接
        RecursionError（光明显示为「栈溢出」）——lightharness 的假红来源之一。
        """
        if expr is write_call:
            return self._generate_expr(write_call.args[0])
        if not isinstance(expr, BinaryOp):
            return self._generate_expr(expr)
        if not getattr(self, '_iterative_binary_chain', True):
            return self._gen_write_merged_recursive(expr, write_call)
        head, spine = self._left_spine(expr)
        head_text = (self._generate_expr(write_call.args[0])
                     if head is write_call else self._generate_expr(head))
        return self._fold_binary_spine(head_text, spine)

    def _gen_write_merged_recursive(self, expr, write_call):
        """旧实现（逐层递归），仅作 R225 反证基线保留，不得成为生产路径。"""
        if expr is write_call:
            return self._generate_expr(write_call.args[0])
        if isinstance(expr, BinaryOp):
            left = self._gen_write_merged_recursive(expr.left, write_call)
            right = self._gen_write_merged_recursive(expr.right, write_call)
            return self._emit_binary_op(expr.operator, left, right)
        return self._generate_expr(expr)

    # ------------------------------------------------------------------
    # R225（T-0445）：二元运算链的迭代生成
    # ------------------------------------------------------------------
    #
    # 现象：lightharness 在 Windows 上「同一份代码、同一台机器」偶发红——一个
    # 用例报「内存错误」、另一个报「栈溢出」，隔天复跑又全绿。归因见
    # tests/test_R225_win_memory.py 与 .hive/summary.md：**栈溢出是可复现的光明缺陷**，
    # 触发条件与机器无关（任何平台都能复现），只是 Windows 侧偶发先撞上。
    #
    # 根因（确定性，与宿主无关）：`_generate_expr` 对 BinaryOp 按 **AST 形状逐层递归**。
    # parser 把 `1 + 2 + 3` 解析成左结合链 BinaryOp(BinaryOp(1, 2), 3)，于是
    #   · N 项链 → N 层 Python 帧（每层 1~2 帧）→ N≳1000 撞 `sys.getrecursionlimit()`
    #     （默认 1000）→ RecursionError；
    #   · 就算不撞递归上限，旧实现每层还要再套一层括号 `((a + b) + c)`，
    #     N≳220 就撞 CPython 解析器的嵌套上限 `too many nested parentheses`（SyntaxError）
    #     —— 本机实测：n=200 过、n=220 红，且是**任何平台都红**。
    # 所以「抬高递归上限」不是修复：它修不了嵌套括号，只会把「栈溢出」换成
    # 「打穿宿主 C 栈的硬崩溃」（Windows 线程栈更小，更早崩）。
    #
    # 修法：把左撇链拆成「首操作数 + [(运算符, 右子树)…]」，只对右子树递归（右子树
    # 是叶子或小题，深度与链长无关），链本身用循环 + 优先级折叠成一维文本：
    #   `a + b + c`     → `a + b + c`        （同优先级左结合，括号可省）
    #   `a + b * c`     → `a + (b * c)`      （右子树自带括号，语义不变）
    #   `(a < b) < c`   → 比较链保留括号      （Python 链式比较语义不同，必须隔离）
    # 语义与旧实现逐字对齐：右子树仍由同一个 _generate_expr 生成，只去掉
    # 「同优先级左结合」的多余括号，结合顺序不变。

    _R225_ATOM_PREC = 100
    # Python 中缀运算符优先级（数值越大结合越紧）。键是**发射后的 Python 运算符**，
    # 因为 `位异或` 会映射成 '^'、`^` 会映射成 '**'，必须按发射文本判优先级。
    _PY_BINOP_PREC = {
        'or': 1, 'and': 2, 'not': 3,
        '==': 4, '!=': 4, '<': 4, '>': 4, '<=': 4, '>=': 4,
        'in': 4, 'not in': 4, 'is': 4, 'is not': 4,
        '|': 5, '^': 6, '&': 7, '<<': 8, '>>': 8,
        '+': 9, '-': 9, '*': 10, '/': 10, '//': 10, '%': 10, '**': 12,
    }
    _PY_COMPARISON_OPS = frozenset({
        '==', '!=', '<', '>', '<=', '>=', 'in', 'not in', 'is', 'is not',
    })
    # 反证开关：False 时退回旧递归实现。仅供 tests/test_R225_win_memory.py 的
    # 「反向证明」用例置 False —— 生产路径恒为 True，不读环境变量。
    _iterative_binary_chain = True

    def _emit_binary_op(self, op: str, left: str, right: str) -> str:
        """发射单个中缀节点（旧实现与迭代实现共用的运算符规则）。

        v7 单 08：`包含` 的内部占位符（产生点 src/parser_core.py:270）。
        `operator_map.get(op, op)` 的兜底语义是「查不到就原样透传」，于是
        `@@contains@@` 会直接漏进产物：
          如果 文件名 包含 关键词  ->  if (文件名 @@contains@@ 关键词):  SyntaxError。
        unified 后端 code_generator_unified.py:1247-1248 有这段处理，本文件此前漏了。
        注意方向：`包含` 是唯一一个**操作数需要交换**的比较运算符，
        `A 包含 B` 语义是「A 含有 B」-> Python `B in A`；
        绝不能只往 operator_map 加 '@@contains@@': 'in'，那会发射 `A in B`，
        语法过得去而语义反了（静默错答案比响亮 SyntaxError 更坏）。
        括号必须留：`in` 是比较运算符，裸发射会与外层比较串成链式比较
        （`x in y == False` -> `(x in y) and (y == False)`，恒假）。
        `除以`/`除` 统一 Python 真除语义；`整除//` 保留 Python floor 语义。
        """
        if op == '@@contains@@':
            return f"({right} in {left})"
        if op in ('/', '除以', '除'):
            return f"_light_trunc_div({left}, {right})"
        py_op = self.operator_map.get(op, op)
        return f"({left} {py_op} {right})"

    def _left_spine(self, expr):
        """拆左结合二叉链，返回 (最左操作数, [BinaryOp…]（已翻转为自底向上顺序）)。"""
        spine = []
        node = expr
        while isinstance(node, BinaryOp):
            spine.append(node)
            node = node.left
        spine.reverse()
        return node, spine

    def _fold_binary_spine(self, head_text: str, spine) -> str:
        """把左撇链折叠成一维文本（迭代，栈深度恒为 1）。

        T-0529：左操作数是**低优先级复合表达式**时必须把「累积文本」整体括起来，
        而不是只把整节点括起来。旧写法 `f"({text} {py_op} {right})"` 只给整节点
        加括号，`(甲 或 乙) == 假` 就发射成 `(甲 or 乙 == False)` —— Python 按自己的
        优先级重解析成 `甲 or (乙 == False)`，条件静默反了（同形态还有
        `(A 或 B) * 2`、`(A 且 B) 包含 x`）。递归基线
        （_generate_binary_chain_recursive）没这个问题：它的左操作数已经由
        _generate_expr 带好了括号，只有迭代折叠这条新路径漏了。
        """
        text = head_text
        prec = self._R225_ATOM_PREC
        for node in spine:
            right = self._generate_expr(node.right)
            op = node.operator
            if op in ('/', '除以', '除'):
                # _light_trunc_div(...) 是调用而不是中缀：实参以逗号分隔，
                # 左操作数不必再加括号；整体按原子处理，链式除法因此仍是逐层
                # 调用嵌套（N 层除法链属已知边界，见 summary）。
                text = self._emit_binary_op(op, text, right)
                prec = self._R225_ATOM_PREC
                continue
            if op == '@@contains@@':
                py_op = 'in'
            else:
                py_op = self.operator_map.get(op, op)
            op_prec = self._PY_BINOP_PREC.get(py_op, self._R225_ATOM_PREC)
            # 左操作数结合更松（优先级更低）时必须加括号；
            # 同优先级仅在「比较运算符（Python 链式比较语义不同）」与右结合 '**' 时加。
            need_parens = (prec < op_prec) or (
                prec == op_prec and (py_op in self._PY_COMPARISON_OPS or py_op == '**'))
            # 括号加在**左操作数**外面：`(a or b) == c` 不能发射成 `(a or b == c)`。
            # 左文本本身已被一对括号完整包裹（上一步发射的复合节点）时不再套一层，
            # 否则深链会白白加深 CPython 括号嵌套（R225 正是为避免这个上限才改迭代）。
            if need_parens and not self._is_fully_parenthesized(text):
                left_text = f"({text})"
            else:
                left_text = text
            if op == '@@contains@@':
                text = self._emit_binary_op(op, left_text, right)
            elif need_parens:
                text = f"({left_text} {py_op} {right})"
            else:
                text = f"{left_text} {py_op} {right}"
            prec = op_prec
        # 整条链整体仍保留一层外层括号：与旧实现「BinaryOp 产物必带括号」的
        # 发射形态对齐（既有用例按文本断言 `(1 + 2)` / `key=(甲 + 乙)`），
        # 语义不变，只是不再按层叠括号（层叠会撞 CPython 的嵌套上限）。
        return f"({text})"

    def _generate_binary_chain(self, expr) -> str:
        if not getattr(self, '_iterative_binary_chain', True):
            return self._generate_binary_chain_recursive(expr)
        head, spine = self._left_spine(expr)
        return self._fold_binary_spine(self._generate_expr(head), spine)

    def _generate_binary_chain_recursive(self, expr) -> str:
        """旧实现（逐层递归），仅作 R225 反证基线保留，不得成为生产路径。"""
        left = self._generate_expr(expr.left)
        right = self._generate_expr(expr.right)
        return self._emit_binary_op(expr.operator, left, right)

    def generate(self, module: Module, is_main: bool = False) -> str:
        """生成Python代码

        is_main：本模块是否为「主文件」（`light run` / `light compile` 的入口文件）。

        L-070：只有主文件才在产物末尾追加 `if __name__ == '__main__': 主()`。
        依赖模块（被 `_resolve_local_imports` 内联进主代码、或作为库被 import）
        绝不追加——它们与主代码共享同一个 `__main__` 命名空间，一旦追加就会
        import 即执行副作用。默认 False 保证既有调用点（测试 / bootstrap / 基准）
        行为逐字不变。
        """
        # T-1869（3F）：默认关闭 L4；入口先做整棵 AST 门禁（带语言/行号/开启方式），
        # 显式开启（CLI --enable-l4 / LIGHT_ENABLE_L4=1 / enable_l4=True）后行为与基线一致。
        check_l4_ast(
            module,
            file_label=str(getattr(module, "name", None) or "<source>"),
            enable_l4=self._enable_l4,
        )
        self.output_lines = []
        self.indent_level = 0  # 重置缩进级别，防止跨条目状态污染
        self._user_defined_functions = set()  # 重置用户自定义函数追踪
        self._local_variables = set()  # 重置局部变量追踪
        self._instantiable_names = set()  # 重置可实例化名集合（L-019）
        self._pending_assign_targets = set()  # 重置赋值目标名集合（L-019）
        self._ffi_user_types = {}  # 重置 FFI 用户自定义类型注册表
        self._entry_call = None  # L-070：重置入口调用（防止跨 generate 调用污染）
        # R167-T4：段落判型表按次重置，防止跨 generate 调用污染
        self.async_paragraphs = set()
        self.sync_paragraphs = set()
        self.compile_warnings = []  # L-172：重置编译期告警（入口静默阻断告警等）
        
        # 预扫描：显式 import 进来的名字优先级高于内置函数映射
        self._register_imported_names(module)
        # 预扫描（R167-T4）：先收齐本模块的异步段落名，再开始发射。
        self._prescan_async_paragraphs(module)
        
        # 添加文件头
        self._add_line("# 由光明编译器生成")
        self._add_line("# 源文件: 光明代码")
        self._add_line("")
        # 「除以」/「除」统一 Python 真除语义（已知裁决：§15.1 选 B 截断已被 T7A+路4
        # 「除法精度对齐 Python 语义」取代）：int/int 也走真除，与原生腿 fdiv 一致。
        # 「整除//」保留 Python floor 语义，不经过本函数——它不经此映射而是直接生成 `//`。
        self._add_line("def _light_trunc_div(a, b):")
        self._add_line("    return a / b")
        self._add_line("")
        # T-0791：`输出`/`打印` 统一走光明字面（真/假/空），容器内布尔按原生腿
        # dv_to_string 的 depth 口径用 true/false，字符串在容器内带引号。
        self._add_line("def _light_out_fmt(v, _d=0):")
        self._add_line("    if v is True:")
        self._add_line("        return '真' if _d == 0 else 'true'")
        self._add_line("    if v is False:")
        self._add_line("        return '假' if _d == 0 else 'false'")
        self._add_line("    if v is None:")
        self._add_line("        return '空'")
        self._add_line("    if isinstance(v, list):")
        self._add_line("        return '[' + ', '.join(_light_out_fmt(x, 1) for x in v) + ']'")
        self._add_line("    if isinstance(v, dict):")
        self._add_line("        return '{' + ', '.join(_light_out_fmt(k, 1) + ': ' + _light_out_fmt(x, 1) for k, x in v.items()) + '}'")
        self._add_line("    if isinstance(v, str):")
        self._add_line("        return v if _d == 0 else repr(v)")
        self._add_line("    return str(v)")
        self._add_line("")
        self._add_line("def _light_output(*a, **k):")
        self._add_line("    print(*[_light_out_fmt(x) for x in a], **k)")
        self._add_line("")
        # T-1813：UTF8增量解码器 —— src 后端映射到标准库 codecs 的增量 UTF-8 解码器
        # （errors="replace" 与原生腿 U+FFFD 口径一致），对外接口与原生腿同名：
        #   增量解码(块, 是否最终) -> str；取残尾长度() -> int；有替换() -> bool。
        self._add_line("class _LightUTF8Decoder:")
        self._add_line("    def __init__(self):")
        self._add_line("        import codecs as _codecs")
        self._add_line("        self._dec = _codecs.getincrementaldecoder('utf-8')('replace')")
        self._add_line("        self._replaced = False")
        self._add_line("    def 增量解码(self, chunk, final=False):")
        self._add_line("        text = self._dec.decode(chunk, bool(final))")
        self._add_line("        if '\ufffd' in text:")
        self._add_line("            self._replaced = True")
        self._add_line("        return text")
        self._add_line("    def 取残尾长度(self):")
        self._add_line("        st = self._dec.getstate()")
        self._add_line("        pend = st[0] if st else b''")
        self._add_line("        if isinstance(pend, str):")
        self._add_line("            return len(pend.encode('utf-8'))")
        self._add_line("        return len(pend)")
        self._add_line("    def 有替换(self):")
        self._add_line("        return self._replaced")
        self._add_line("")
        
        # 添加标准库导入
        self._add_line("import sys")
        self._add_line("import os")
        self._add_line("import ctypes")
        self._add_line("from typing import Any, Callable, Optional")
        self._add_line("import math")
        self._add_line("import random")
        # L-257（T-0209）：builtin_map 把 `归约`/`折叠` 发射成 `functools.reduce`，
        # 但此处序言漏了 import functools——一调就 `NameError: name 'functools' is
        # not defined`。与 unified 后端（code_generator_unified.py:518 无条件
        # `import functools`）同口径，这里无条件补上。
        self._add_line("import functools")
        # 钉死 stdout/stderr 编码为 UTF-8（errors='replace' 防止 strict 收紧级联，
        # 见 known_issues §14.1）。Windows 下转译后端默认按 ANSI 代码页(cp936)
        # 吐字节，与非 ASCII 输出冲突——reconfigure 后与原生腿一致吐 UTF-8。
        self._add_line("try:")
        self._add_line("    sys.stdout.reconfigure(encoding='utf-8', errors='replace')")
        self._add_line("    sys.stderr.reconfigure(encoding='utf-8', errors='replace')")
        self._add_line("except (AttributeError, ValueError):")
        self._add_line("    pass")
        self._add_line("")
        self._add_line("try:")
        self._add_line("    import importlib.util")
        self._add_line("except ImportError:")
        self._add_line("    importlib = None")
        self._add_line("")
        self._add_line("# 解析 stdlib 路径（编译期注入优先，缺省回退到相对探测）")
        self._add_line("try:")
        self._add_line("    _light_file_dir = os.path.dirname(os.path.abspath(__file__))")
        self._add_line("except NameError:")
        self._add_line("    _light_file_dir = None")
        if self._stdlib_dir:
            self._add_line(f"_light_stdlib = {self._stdlib_dir!r}")
        else:
            self._add_line("_light_stdlib = None")
        self._add_line("if not _light_stdlib or not os.path.isdir(_light_stdlib):")
        self._add_line("    _light_stdlib = None")
        self._add_line("    for _try_path in [")
        self._add_line("        os.path.join(_light_file_dir, 'stdlib') if _light_file_dir else None,")
        self._add_line("        os.path.join(_light_file_dir, '..', 'stdlib') if _light_file_dir else None,")
        self._add_line("        os.path.join(os.getcwd(), 'stdlib'),")
        self._add_line("        os.path.normpath(os.path.join(_light_file_dir, '..', '..', 'stdlib')) if _light_file_dir else None,")
        self._add_line("    ]:")
        self._add_line("        if _try_path and os.path.isdir(_try_path):")
        self._add_line("            _light_stdlib = _try_path")
        self._add_line("            break")
        self._add_line("")
        self._add_line("if _light_stdlib and _light_stdlib not in sys.path:")
        self._add_line("    sys.path.insert(0, _light_stdlib)")
        self._add_line("if _light_stdlib:")
        self._add_line("    _light_parent = os.path.dirname(_light_stdlib)")
        self._add_line("    if _light_parent not in sys.path:")
        self._add_line("        sys.path.insert(0, _light_parent)")
        self._add_line("")
        self._add_line("# 让 import 机制认识纯光明模块（只有 .light、没有 .py 的那种）")
        self._add_line("try:")
        self._add_line("    import _light_import_hook as _light_hook")
        self._add_line("    _light_hook.install([_light_file_dir, _light_stdlib, os.getcwd()])")
        self._add_line("except Exception:")
        self._add_line("    pass")
        self._add_line("")
        # FFI 模块：尽量导入；失败时降级为占位对象，避免非 FFI 程序因 stdlib 路径问题整体崩溃。
        # 对应 E2E 失败项 F01：编译产物不可移植，临时目录无 stdlib 时 import 直接抛错。
        # _light_ffi_available 为「FFI 可用」特征位，下游/测试可据此判断 FFI 能力是否具备。
        self._add_line("# FFI 模块：尽量导入；失败则降级为占位对象（见 _light_ffi_available 特征位），避免非 FFI 程序因 stdlib 路径缺失而整体崩溃")
        self._add_line("try:")
        self._add_line("    import stdlib.FFI as _light_ffi")
        self._add_line("    _light_ffi_available = True")
        self._add_line("except Exception:")
        self._add_line("    _light_ffi_available = False")
        self._add_line("    class _LightFFIUnavailable:")
        self._add_line("        def __getattr__(self, _name):")
        self._add_line("            raise RuntimeError('FFI 不可用：未能导入 stdlib.FFI（请确认 stdlib 路径已加入 sys.path）')")
        self._add_line("    _light_ffi = _LightFFIUnavailable()")
        self._add_line("")
        self._add_line("if importlib:")
        self._add_line("    try:")
        self._add_line("        _light_builtin_path = os.path.join(_light_stdlib, 'builtins.py')")
        self._add_line("        if os.path.isfile(_light_builtin_path):")
        self._add_line("            spec = importlib.util.spec_from_file_location('light_builtins', _light_builtin_path)")
        self._add_line("            _light_builtin = importlib.util.module_from_spec(spec)")
        self._add_line("            spec.loader.exec_module(_light_builtin)")
        self._add_line("        else:")
        self._add_line("            raise ImportError()")
        self._add_line("    except:")
        self._add_line("        import types")
        self._add_line("        _light_builtin = types.ModuleType('_light_builtin')")
        self._add_line("        _light_builtin.读取文件 = lambda path: open(path, 'r', encoding='utf-8').read() if __import__('os').path.isfile(path) else ''")
        self._add_line("        _light_builtin._读文件 = lambda path: open(path, 'r', encoding='utf-8').read() if __import__('os').path.isfile(path) else ''")
        self._add_line("        _light_builtin.写入文件 = lambda path, content: open(path, 'w', encoding='utf-8').write(content) or None")
        self._add_line("        _light_builtin.删除文件 = lambda path: __import__('os').remove(path) if __import__('os').path.isfile(path) else None")
        self._add_line("        _light_builtin.删除目录 = lambda path: __import__('os').rmdir(path)")
        self._add_line("        _light_builtin.文件存在 = lambda path: __import__('os').path.isfile(path)")
        self._add_line("        _light_builtin.目录存在 = lambda path: __import__('os').path.isdir(path)")
        self._add_line("        _light_builtin.打印 = print")
        self._add_line("        _light_builtin.读取行 = lambda: sys.stdin.readline().rstrip('\\r\\n')")
        self._add_line("        _light_builtin.读取N字节 = lambda n: sys.stdin.read(n)")
        self._add_line("        _light_builtin.写入输出 = lambda t: (sys.stdout.write(t), sys.stdout.flush()) and None")
        self._add_line("        _light_builtin.打印输出 = lambda t: print(t, flush=True)")
        self._add_line("        _light_builtin.刷新输出 = lambda: sys.stdout.flush()")
        self._add_line("        _light_builtin.写入错误 = lambda t: (sys.stderr.write(t), sys.stderr.flush()) and None")
        self._add_line("        _light_builtin.打印错误 = lambda t: print(t, file=sys.stderr, flush=True)")
        self._add_line("        _light_builtin.解析JSON = lambda t: __import__('json').loads(t)")
        self._add_line("        _light_builtin.序列化JSON = lambda v, i=None: (__import__('json').dumps(v, ensure_ascii=False, indent=i) if i is not None else __import__('json').dumps(v, ensure_ascii=False))")
        self._add_line("        _light_builtin.美化JSON = lambda v: __import__('json').dumps(v, ensure_ascii=False, indent=2)")
        self._add_line("        _light_builtin.转字符串 = lambda v: ('真' if v is True else '假' if v is False else '空' if v is None else (__import__('json').dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)))")
        self._add_line("        _light_builtin.转整数 = int")
        self._add_line("        _light_builtin.转浮点 = float")
        self._add_line("        _light_builtin.切片下标检查 = lambda v: v")
        self._add_line("        _light_builtin.切片下标检查 = lambda v: v")
        self._add_line("        _light_builtin.chr = chr")
        self._add_line("        _light_builtin.bin = bin")
        self._add_line("        _light_builtin.hex = hex")
        self._add_line("        _light_builtin.oct = oct")
        self._add_line("        _light_builtin.列表创建 = list")
        self._add_line("        _light_builtin.列表长度 = len")
        self._add_line("        _light_builtin.列 = lambda *args: list(args)")
        self._add_line("        _light_builtin.列表追加 = lambda lst, item: lst.append(item)")
        self._add_line("        _light_builtin.列表获取 = lambda lst, i: lst[i]")
        self._add_line("        _light_builtin.列表弹出 = lambda lst, i=-1: lst.pop(i)")
        self._add_line("        _light_builtin.列表移除宽容 = lambda lst, v: (lst.remove(v) if v in lst else None, lst)[1]")
        self._add_line("        _light_builtin.列表插入 = lambda lst, i, v: lst.insert(i, v)")
        self._add_line("        _light_builtin.列表包含 = lambda lst, item: item in lst")
        # C9BI：这里原先还有 包含 / 字符串替换 / 字符串分割 三条兜底 lambda。
        # 它们已经无人发射（builtin_map 的这三个 key 现在指向
        # 字符串包含 / 替换字符串 / 分割字符串，都在下面几行），留着是负资产：
        # 其中 `包含 = lambda sub, s` 的实参顺序与全仓「容器在前」的约定相反，
        # 谁照它补内置就会把语义写反，所以一并删掉。
        self._add_line("        _light_builtin.字符串包含 = lambda s, sub: sub in s")
        self._add_line("        _light_builtin.字符串反转 = lambda s: s[::-1]")
        self._add_line("        _light_builtin.字符串长度 = len")
        self._add_line("        _light_builtin.显示宽度 = lambda text: sum(2 if __import__('unicodedata').east_asian_width(ch) in ('W', 'F') else 1 for ch in str(text))")
        self._add_line("        _light_builtin.字符串获取 = lambda s, i: s[i]")
        self._add_line("        _light_builtin.截取 = lambda s, start, end: s[start:end]")
        self._add_line("        _light_builtin.转大写 = lambda s: s.upper()")
        self._add_line("        _light_builtin.转小写 = lambda s: s.lower()")
        self._add_line("        _light_builtin.结尾 = lambda s, suffix: s.endswith(suffix)")
        self._add_line("        _light_builtin.开头 = lambda s, prefix: s.startswith(prefix)")
        self._add_line("        _light_builtin.去除空白 = lambda s: s.strip()")
        self._add_line("        _light_builtin.分割字符串 = lambda s, sep=None: s.split(sep)")
        self._add_line("        _light_builtin.连接字符串 = lambda parts, sep='': sep.join(parts)")
        self._add_line("        _light_builtin.替换字符串 = lambda s, old, new: s.replace(old, new)")
        self._add_line("        _light_builtin.字典创建 = dict")
        self._add_line("        _light_builtin.字典设置 = lambda d, k, v: d.update({k: v})")
        self._add_line("        _light_builtin.字典获取 = lambda d, k, default=None: d.get(k, default)")
        self._add_line("        _light_builtin.字典键列表 = lambda d: list(d.keys())")
        self._add_line("        _light_builtin.字典包含键 = lambda d, k: k in d")
        self._add_line("        _light_builtin.时间戳 = lambda: __import__('time').time()")
        self._add_line("        _light_builtin.格式化时间 = lambda t, f='%Y-%m-%d %H:%M:%S': __import__('datetime').datetime.fromtimestamp(t).strftime(f) if isinstance(t, (int, float)) else __import__('datetime').datetime.strptime(t, '%Y-%m-%d %H:%M:%S').strftime(f)")
        self._add_line("else:")
        self._add_line("    import types")
        self._add_line("    _light_builtin = types.ModuleType('_light_builtin')")
        self._add_line("    _light_builtin.打印 = print")
        self._add_line("    _light_builtin.读取行 = lambda: sys.stdin.readline().rstrip('\\r\\n')")
        self._add_line("    _light_builtin.读取N字节 = lambda n: sys.stdin.read(n)")
        self._add_line("    _light_builtin.写入输出 = lambda t: (sys.stdout.write(t), sys.stdout.flush()) and None")
        self._add_line("    _light_builtin.打印输出 = lambda t: print(t, flush=True)")
        self._add_line("    _light_builtin.刷新输出 = lambda: sys.stdout.flush()")
        self._add_line("    _light_builtin.写入错误 = lambda t: (sys.stderr.write(t), sys.stderr.flush()) and None")
        self._add_line("    _light_builtin.打印错误 = lambda t: print(t, file=sys.stderr, flush=True)")
        self._add_line("    _light_builtin.解析JSON = lambda t: __import__('json').loads(t)")
        self._add_line("    _light_builtin.序列化JSON = lambda v, i=None: (__import__('json').dumps(v, ensure_ascii=False, indent=i) if i is not None else __import__('json').dumps(v, ensure_ascii=False))")
        self._add_line("    _light_builtin.美化JSON = lambda v: __import__('json').dumps(v, ensure_ascii=False, indent=2)")
        self._add_line("    _light_builtin.转字符串 = lambda v: ('真' if v is True else '假' if v is False else '空' if v is None else (__import__('json').dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)))")
        self._add_line("    _light_builtin.转整数 = int")
        self._add_line("    _light_builtin.转浮点 = float")
        self._add_line("    _light_builtin.切片下标检查 = lambda v: v")
        self._add_line("    _light_builtin.chr = chr")
        self._add_line("    _light_builtin.bin = bin")
        self._add_line("    _light_builtin.hex = hex")
        self._add_line("    _light_builtin.oct = oct")
        self._add_line("    _light_builtin.列表创建 = list")
        self._add_line("    _light_builtin.列表长度 = len")
        self._add_line("    _light_builtin.列 = lambda *args: list(args)")
        self._add_line("    _light_builtin.列表追加 = lambda lst, item: lst.append(item)")
        self._add_line("    _light_builtin.列表获取 = lambda lst, i: lst[i]")
        self._add_line("    _light_builtin.列表弹出 = lambda lst, i=-1: lst.pop(i)")
        self._add_line("    _light_builtin.列表移除宽容 = lambda lst, v: (lst.remove(v) if v in lst else None, lst)[1]")
        self._add_line("    _light_builtin.列表插入 = lambda lst, i, v: lst.insert(i, v)")
        self._add_line("    _light_builtin.列表包含 = lambda lst, item: item in lst")
        # C9BI：同上——包含 / 字符串替换 / 字符串分割 三条兜底已无人发射，删掉；
        # 其中 `包含 = lambda sub, s` 的实参顺序是全仓孤例错序。
        self._add_line("    _light_builtin.字符串包含 = lambda s, sub: sub in s")
        self._add_line("    _light_builtin.字符串反转 = lambda s: s[::-1]")
        self._add_line("    _light_builtin.字符串长度 = len")
        self._add_line("    _light_builtin.字符串获取 = lambda s, i: s[i]")
        self._add_line("    _light_builtin.截取 = lambda s, start, end: s[start:end]")
        self._add_line("    _light_builtin.转大写 = lambda s: s.upper()")
        self._add_line("    _light_builtin.转小写 = lambda s: s.lower()")
        self._add_line("    _light_builtin.结尾 = lambda s, suffix: s.endswith(suffix)")
        self._add_line("    _light_builtin.开头 = lambda s, prefix: s.startswith(prefix)")
        self._add_line("    _light_builtin.去除空白 = lambda s: s.strip()")
        self._add_line("    _light_builtin.分割字符串 = lambda s, sep=None: s.split(sep)")
        self._add_line("    _light_builtin.连接字符串 = lambda parts, sep='': sep.join(parts)")
        self._add_line("    _light_builtin.替换字符串 = lambda s, old, new: s.replace(old, new)")
        self._add_line("    _light_builtin.字典创建 = dict")
        self._add_line("    _light_builtin.字典设置 = lambda d, k, v: d.update({k: v})")
        self._add_line("    _light_builtin.字典获取 = lambda d, k, default=None: d.get(k, default)")
        self._add_line("    _light_builtin.字典键列表 = lambda d: list(d.keys())")
        self._add_line("    _light_builtin.字典包含键 = lambda d, k: k in d")
        self._add_line("    _light_builtin.副本 = lambda o: (dict(o) if isinstance(o, dict) else list(o) if isinstance(o, list) else o)")
        self._add_line("    _light_builtin.浅拷贝 = lambda o: (dict(o) if isinstance(o, dict) else list(o) if isinstance(o, list) else o)")
        self._add_line("    _light_builtin.深拷贝 = lambda o: __import__('copy').deepcopy(o)")
        self._add_line("    _light_builtin.冻结 = lambda o: __import__('copy').deepcopy(o)")
        self._add_line("    _light_builtin.时间戳 = lambda: __import__('time').time()")
        self._add_line("    _light_builtin.格式化时间 = lambda t, f='%Y-%m-%d %H:%M:%S': __import__('datetime').datetime.fromtimestamp(t).strftime(f) if isinstance(t, (int, float)) else __import__('datetime').datetime.strptime(t, '%Y-%m-%d %H:%M:%S').strftime(f)")
        self._add_line("")

        self._add_line("# stdlib 物理缺失时的兜底：补齐常用 builtin + 注册 文件系统 模块")
        self._add_line("for _light_n, _light_f in [")
        self._add_line("    ('列表排序', lambda lst, 反向=False: lst.sort(reverse=反向)),")
        self._add_line("    ('排序列表', lambda lst, 反向=False, 键=None: sorted(lst, reverse=反向, key=键)),")
        self._add_line("    ('列表反转', lambda lst: lst.reverse()),")
        self._add_line("    ('列表清空', lambda lst: lst.clear()),")
        self._add_line("    ('列表移除', lambda lst, item: lst.remove(item)),")
        self._add_line("    ('列表长度', len),")
        self._add_line("    ('追加文件', lambda path, content, encoding='utf-8': open(path, 'a', encoding=encoding).write(content) or None),")
        self._add_line("    ('删除文件', lambda path: __import__('os').remove(path) if __import__('os').path.isfile(path) else None),")
        self._add_line("    ('复制文件', lambda src, dst: __import__('shutil').copy2(src, dst)),")
        self._add_line("    ('移动文件', lambda src, dst: __import__('shutil').move(src, dst)),")
        self._add_line("    ('创建目录', lambda path: __import__('os').makedirs(path, exist_ok=True)),")
        self._add_line("    ('删除目录', lambda path: __import__('shutil').rmtree(path)),")
        self._add_line("    ('路径连接', lambda *parts: __import__('os').path.join(*parts)),")
        self._add_line("    ('当前工作目录', lambda: __import__('os').getcwd()),")
        self._add_line("    # 类型检查 fallback（stdlib 缺失时兜底）")
        self._add_line("    ('是整数', lambda v: isinstance(v, int) and not isinstance(v, bool)),")
        self._add_line("    ('是浮点', lambda v: isinstance(v, float)),")
        self._add_line("    ('是字符串', lambda v: isinstance(v, str)),")
        self._add_line("    ('是列表', lambda v: isinstance(v, list)),")
        self._add_line("    ('是字典', lambda v: isinstance(v, dict)),")
        self._add_line("    ('是空', lambda v: v is None or (isinstance(v, str) and len(v) == 0)),"),  # R153：null 或 空串
        self._add_line("    ('是布尔', lambda v: isinstance(v, bool)),")
        self._add_line("    ('是函数', lambda v: callable(v)),")
        self._add_line("    ('是数值', lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)),")
        self._add_line("    ('是负零', lambda v: isinstance(v, float) and v == 0.0 and __import__('math').copysign(1.0, v) < 0.0),")
        self._add_line("    ('是数字', lambda v: (isinstance(v, (int, float)) and not isinstance(v, bool)) or (isinstance(v, str) and len(v) == 1 and v.isdigit())),")  # T-0197 · LH-08：数字值或单数字字符
        self._add_line("    ('皆空', lambda v: v is None or (isinstance(v, str) and len(v) == 0) or (isinstance(v, (list, dict)) and len(v) == 0)),"),  # T-0197 · LH-02
        self._add_line("    ('字典取值', lambda d, k, default=None: (d.get(k, default) if d.get(k, None) is not None else default)),"),  # T-0197 · LH-03
        self._add_line("    ('试转整数', lambda s, default=None: (int(str(s).strip()) if str(s).strip().lstrip('-').isdigit() else default)),"),  # T-0197 · LH-07
        self._add_line("    ('试转浮点', lambda s, default=None: (float(str(s).strip()) if (str(s).strip().lstrip('-').replace('.', '', 1).isdigit()) else default)),"),  # T-0197 · LH-07
        self._add_line("    ('字节长度', lambda s, enc='utf-8': len(str(s).encode(enc))),"),  # T-0197 · LH-14
        self._add_line("    ('反转', lambda s: s[::-1] if isinstance(s, str) else list(reversed(s))),"),  # T-0197 · LH-11
        self._add_line("    ('是字母', lambda v: isinstance(v, str) and v.isalpha()),")  # R142-C · L-074：str.isalpha 整串语义
        self._add_line("    ('是空白', lambda v: isinstance(v, str) and v.isspace()),")  # R142-C · L-074：str.isspace 整串语义
        self._add_line("    ('是字节', lambda v: isinstance(v, bytes)),")  # R114-S3：与 是字符串（str）对称
        self._add_line("]:")
        self._add_line("    if not hasattr(_light_builtin, _light_n):")
        self._add_line("        setattr(_light_builtin, _light_n, _light_f)")
        self._add_line("if (not _light_stdlib) or (not os.path.isdir(_light_stdlib or '')):")
        self._add_line("    try:")
        self._add_line("        import types as _light_types")
        self._add_line("        _light_fs = _light_types.ModuleType('文件系统')")
        self._add_line("        for _light_fn in ('读取文件', '写入文件', '原子写入', '追加文件', '文件存在', '删除文件', '复制文件', '移动文件', '创建目录', '删除目录', '目录存在', '路径连接', '当前工作目录', '读取行'):")
        self._add_line("            if hasattr(_light_builtin, _light_fn):")
        self._add_line("                setattr(_light_fs, _light_fn, getattr(_light_builtin, _light_fn))")
        self._add_line("        sys.modules.setdefault('文件系统', _light_fs)")
        self._add_line("    except Exception:")
        self._add_line("        pass")

        # 可空类型解包辅助函数：_light_unwrap(x) = assert x is not None; return x
        self._add_line("# 可空类型解包辅助函数")
        self._add_line("def _light_unwrap(_x):")
        self._add_line("    assert _x is not None, \"尝试解包空值\"")
        self._add_line("    return _x")
        self._add_line("")
        self._add_line("# 断言辅助函数")
        self._add_line("def _light_assert(_cond, _msg=''):")
        self._add_line("    if not _cond:")
        self._add_line("        raise AssertionError(_msg)")
        self._add_line("")
        # 连接辅助函数：中文里「列表.连接(分隔符)」和「分隔符.连接(列表)」都通顺，
        # 但 join 只接受后者。原先无条件发射 obj.join(arg)，前者一律
        # AttributeError: 'list' object has no attribute 'join'
        # （LLM 兜底生成的「词序反转」块正是栽在这里）。按运行期类型分派即可两种都成立。
        self._add_line("# 连接辅助函数（列表.连接(分隔符) 与 分隔符.连接(列表) 均可）")
        self._add_line("def _light_join(_o, _s=''):")
        self._add_line("    if isinstance(_o, str):")
        self._add_line("        return _o.join(_s)")
        self._add_line("    return _s.join([_x if isinstance(_x, str) else str(_x) for _x in _o])")
        self._add_line("")
        # L-071：安全获取辅助函数。字典.获取(k, d) 走 dict.get；
        # 列表.获取(i, d) 走索引 + IndexError 回落。统一不抛异常。
        self._add_line("# 安全获取辅助函数（字典.获取(键, 默认) 与 列表.获取(索引, 默认) 均不抛异常）")
        self._add_line("def _light_get(_o, _k, _d=None):")
        self._add_line("    try:")
        self._add_line("        return _o.get(_k, _d)")
        self._add_line("    except AttributeError:")
        self._add_line("        try:")
        self._add_line("            return _o[_k]")
        self._add_line("        except (IndexError, KeyError):")
        self._add_line("            return _d")
        self._add_line("")
        # L-096：字典属性访问辅助函数。dict 原生不支持 .键，属性访问统一走本
        # helper：dict → 键访问（缺键返回 空，与 字典获取 缺省一致）；
        # 其它对象（类实例/模块）→ 原生 getattr，行为不变。
        self._add_line("# 属性访问辅助函数（字典.键 等价 字典.获取(键)，类实例走原生属性）")
        self._add_line("def _light_attr_get(_o, _k):")
        self._add_line("    if isinstance(_o, dict):")
        self._add_line("        return _o.get(_k)")
        self._add_line("    return getattr(_o, _k)")
        self._add_line("")
        self._add_line("# 属性赋值辅助函数（字典.键 为 值 等价 字典设置；类实例走原生 setattr）")
        self._add_line("def _light_attr_set(_o, _k, _v):")
        self._add_line("    if isinstance(_o, dict):")
        self._add_line("        _o[_k] = _v")
        self._add_line("    else:")
        self._add_line("        setattr(_o, _k, _v)")
        self._add_line("    return _v")
        self._add_line("")
        # L-255 / L-260：下标/切片赋值辅助函数，与读侧 _light_attr_get 对称。
        # `X.列[下标] 为 值` 的容器 hop（X.列）走读侧同一把 _light_attr_get
        # （dict → 键访问、类实例 → 原生属性），末跳在容器上做原生下标/切片赋值
        # ——dict / list / 类实例三种容器行为一致。原先写侧发裸 `X.列[0] = 值`，
        # dict 上 AttributeError: 'dict' object has no attribute '列'，与
        # 「读得通」的直觉相反。
        self._add_line("# 下标赋值辅助函数（容器访问与读侧 _light_attr_get 对称，dict/list/类实例一致）")
        self._add_line("def _light_index_set(_o, _k, _i, _v):")
        self._add_line("    _c = _light_attr_get(_o, _k)")
        self._add_line("    _c[_i] = _v")
        self._add_line("    return _v")
        self._add_line("")
        self._add_line("# 切片赋值辅助函数（等长切片赋值长度不变，与读侧切片语义对称）")
        self._add_line("def _light_slice_set(_o, _k, _s, _e, _t, _v):")
        self._add_line("    _c = _light_attr_get(_o, _k)")
        self._add_line("    if _t is None:")
        self._add_line("        _c[_s:_e] = _v")
        self._add_line("    else:")
        self._add_line("        _c[_s:_e:_t] = _v")
        self._add_line("    return _v")
        self._add_line("")
        # R72-E · L-175：bytes 分帧 helper。光明 parser 拒绝 `bytes_obj.split(...)`
        # 成员调用（bytes 字面量后的 `.方法` 会被 parser 误判为句号/结束符），
        # 纯光明 stdlib/字节缓冲.light 的 `按字节切` 段落无法直接调 bytes.split。
        # helper 内嵌 Python 运行期 `bytes.split`，零依赖。
        self._add_line("# R72-E · L-175：bytes 分帧辅助函数（供 stdlib/字节缓冲.light 使用）")
        self._add_line("def _light_bytes_split(_b, _sep):")
        self._add_line("    if not isinstance(_b, bytes) or not isinstance(_sep, bytes) or not _sep:")
        self._add_line("        return [_b]")
        self._add_line("    return _b.split(_sep)")
        self._add_line("")

        # 生成语句
        for stmt in module.statements:
            self._generate_statement(stmt)

        # ── L-070：入口函数自动调用（判定） ──
        # 必须放在下面 _needs_asyncio 的 import 插入块**之前**：异步入口要发
        # `asyncio.run(主())`，需先置位 _needs_asyncio，否则产物里 asyncio 未导入
        # → 运行期 NameError。
        if is_main:
            entry = self._find_entry_paragraph(module)
            if entry is not None:
                arity = self._paragraph_arity(entry)
                if arity > 0:
                    # ── L-172（静默阻断，最危险的一类）──
                    # 入口段落带形参 → 无法确定实参，L-070 不自动调用。此前的实现
                    # 是**静默跳过**：产物照常生成、模块级代码照常执行、进程 rc=0、
                    # 不报错、入口内容一个字都不打印。使用者只看到「程序没输出」，
                    # 得不到任何线索。这里改为编译期告警（写 stderr，不改变产物），
                    # 让「入口没被调用」这件事在编译期就可见。
                    self.compile_warnings.append(
                        f'警告[L-172]：入口段落「{entry.name}」声明了 {arity} 个形参，'
                        f'本后端（src）不自动调用带形参的入口——请显式写 `{entry.name}(...)` 调用，'
                        f'否则本程序将静默不执行入口（rc=0、无报错、无输出）。'
                        f'注：原生腿（llvm）对带形参入口会按 argc/argv 传参自动调用，'
                        f'两腿在此存在语义分叉（详见 _task1_R53_L172诊断.md §4）。'
                    )
                elif not self._module_invokes_entry(module, entry):
                    self._entry_call = (self._sanitize_name(entry.name),
                                        '异步' in (entry.modifiers or []))
                    if self._entry_call[1]:
                        self._needs_asyncio = True

        # 如果第一行没有 from abc import ABC, abstractmethod，在前面插入
        # 查找第一个非空且非注释行的位置，在后面插入
        if self._needs_abc:
            abc_import = "from abc import ABC, abstractmethod"
            # 插入在文件头之后，第一个语句之前
            # 找到最后一个空行或注释后的位置
            insert_pos = 0
            for i, line in enumerate(self.output_lines):
                if line.startswith("#") or line == "":
                    insert_pos = i + 1
                else:
                    break
            self.output_lines.insert(insert_pos, "")
            self.output_lines.insert(insert_pos, abc_import)

        if self._needs_dataclass:
            dc_imports = ["import dataclasses", "import typing"]
            insert_pos = 0
            for j, line in enumerate(self.output_lines):
                if line.startswith("#") or line == "":
                    insert_pos = j + 1
                else:
                    break
            self.output_lines.insert(insert_pos, "")
            for imp in reversed(dc_imports):
                self.output_lines.insert(insert_pos, imp)
        if self._needs_enum:
            # R76-B（G-14）：一等枚举需要 enum.Enum / enum.auto
            insert_pos = 0
            for j, line in enumerate(self.output_lines):
                if line.startswith("#") or line == "":
                    insert_pos = j + 1
                else:
                    break
            self.output_lines.insert(insert_pos, "")
            self.output_lines.insert(insert_pos, "import enum")
        if self._needs_asyncio:
            asyncio_import = "import asyncio"
            # 插入在文件头之后，第一个语句之前
            insert_pos = 0
            for i, line in enumerate(self.output_lines):
                if line.startswith("#") or line == "":
                    insert_pos = i + 1
                else:
                    break
            self.output_lines.insert(insert_pos, "")
            self.output_lines.insert(insert_pos, asyncio_import)

        # R99 路 B：并行块需要 concurrent.futures（与上面 asyncio 同款按需插入）
        if getattr(self, '_needs_concurrent', False):
            insert_pos = 0
            for i, line in enumerate(self.output_lines):
                if line.startswith("#") or line == "":
                    insert_pos = i + 1
                else:
                    break
            self.output_lines.insert(insert_pos, "")
            self.output_lines.insert(insert_pos, "import concurrent.futures")

        # A2-4：泛型参数的 TypeVar 定义。沿用上面两块的「按需插入文件头」机制。
        # 必须插在最前面：`class 栈(Generic[T])` 与 `表对 = list[T]` 都是**执行期**
        # 求值 T，定义晚一行产物就 NameError。
        if self._generic_params:
            insert_pos = 0
            for i, line in enumerate(self.output_lines):
                if line.startswith("#") or line == "":
                    insert_pos = i + 1
                else:
                    break
            block = ["from typing import Generic, TypeVar"]
            block += [f"{p} = TypeVar('{p}')" for p in self._generic_params]
            block.append("")
            for line in reversed(block):
                self.output_lines.insert(insert_pos, line)

        # B5：异步遍历泛化——按需插入 _light_async_iter 辅助函数。
        # 该函数运行时探测 __aiter__：异步生成器走原路 async for，
        # 普通 list/range 等同步可迭代对象回退为逐个 yield。
        if self._needs_async_iter:
            insert_pos = 0
            for i, line in enumerate(self.output_lines):
                if line.startswith("#") or line == "":
                    insert_pos = i + 1
                else:
                    break
            block = [
                "async def _light_async_iter(_iterable):",
                "    if hasattr(_iterable, '__aiter__'):",
                "        async for _item in _iterable:",
                "            yield _item",
                "    else:",
                "        for _item in _iterable:",
                "            yield _item",
                "",
            ]
            for line in reversed(block):
                self.output_lines.insert(insert_pos, line)

        # ── L-070：入口函数自动调用（发射） ──
        # 光明约定 `函数 主()` / `段落 主：` 为程序入口，等价 Python 的
        # `if __name__ == '__main__': main()`。门控在 __main__ 上，依赖模块
        # （is_main=False，_entry_call 保持 None）不会走到这里。
        if self._entry_call:
            entry_name, entry_async = self._entry_call
            self._add_line("")
            self._add_line("# L-070：光明入口约定——主文件自动调用入口函数")
            self._add_line("if __name__ == '__main__':")
            self.indent_level += 1
            if entry_async:
                self._add_line(f"asyncio.run({entry_name}())")
            else:
                self._add_line(f"{entry_name}()")
            self.indent_level -= 1

        return self._build_output()

    # ── L-070：入口函数判定辅助 ──────────────────────────────────────────
    def _find_entry_paragraph(self, module) -> Optional[Paragraph]:
        """找出模块顶层定义的入口段落（`函数 主()` / `段落 主：`）。

        取**第一个**定义的（多入口时与原生腿一致，不挑不选）。只认顶层段落：
        类体内的方法哪怕叫 `主` 也不是程序入口。
        """
        for stmt in getattr(module, 'statements', None) or []:
            if isinstance(stmt, Paragraph) and stmt.name in self.ENTRY_FUNCTION_NAMES:
                return stmt
        return None

    def _paragraph_arity(self, stmt: Paragraph) -> int:
        """入口段落的形参个数：段落头参数 + 段体内的 `接收` / 参数声明。

        有参入口无法确定实参，L-070 不自动调用（返回 >0 即跳过）。
        """
        count = len(stmt.params or [])
        for s in (stmt.body or []):
            if isinstance(s, Parameter):
                count += 1
            elif isinstance(s, ParameterList):
                count += len(getattr(s, 'params', None) or [])
        return count

    @staticmethod
    def _iter_child_nodes(node):
        """遍历 AST 节点的子字段值（跨 MRO 收集 __slots__；无 __slots__ 退 __dict__）"""
        seen = {'line', 'col', '_ast_type_id'}
        for cls in type(node).__mro__:
            for slot in getattr(cls, '__slots__', ()) or ():
                if slot in seen:
                    continue
                seen.add(slot)
                try:
                    yield getattr(node, slot)
                except AttributeError:
                    continue
        d = getattr(node, '__dict__', None)
        if d:
            for v in list(d.values()):
                yield v

    def _node_calls_name(self, node, name: str, depth: int = 0,
                         calls_only: bool = True) -> bool:
        """递归判断节点树里是否存在对 name 的**调用**（ParagraphCall）。

        calls_only=True（默认，L-172 起）：只认**调用**，不认裸引用。
        理由见 `_module_invokes_entry`。
        calls_only=False：调用或裸引用（Identifier）都算——保留旧口径，
        供需要「提及即算」的场景使用。

        RunAsyncStmt 的 call 字段也在遍历范围内，故 `异步 运行 主()` 天然被识别为
        「已显式启动入口」，无需单独分支。
        """
        if node is None or depth > 12:
            return False
        if isinstance(node, (str, int, float, bool, bytes)):
            return False
        if isinstance(node, ParagraphCall) and getattr(node, 'name', None) == name:
            return True
        if not calls_only:
            if isinstance(node, Identifier) and getattr(node, 'name', None) == name:
                return True
        if isinstance(node, (list, tuple)):
            return any(self._node_calls_name(x, name, depth + 1, calls_only) for x in node)
        if not (hasattr(node, '__slots__') or hasattr(node, '__dict__')):
            return False
        for child in self._iter_child_nodes(node):
            if self._node_calls_name(child, name, depth + 1, calls_only):
                return True
        return False

    def _module_invokes_entry(self, module, entry: Paragraph) -> bool:
        """模块级代码是否已**调用**入口（决定是否还需自动补 `if __name__: 主()`）。

        只看**顶层语句**，且不进入段落体 / 类体——函数体里的 `主()` 是递归调用，
        不代表模块启动时执行过入口。

        ── L-172（静默阻断，已修）──
        本函数此前把「对入口名的**裸引用**」也算作「已启动入口」：只要模块级出现
        `设 回调 为 主`（把入口当值取引用、登记回调、塞进字典……），入口自动调用
        就被整块抑制，产物变成「模块级照跑、`主()` 永不执行、rc=0、无输出、无报错」。
        语义上，取引用 ≠ 启动入口，故这里只认真正的**调用**（ParagraphCall，
        含 `异步 运行 主()` 的 call 字段）——与「已显式启动」的字面含义一致。
        """
        name = entry.name
        for stmt in getattr(module, 'statements', None) or []:
            if stmt is entry or isinstance(stmt, (Paragraph, ClassDefinition)):
                continue
            if self._node_calls_name(stmt, name, calls_only=True):
                return True
        return False

    def _build_output(self) -> str:
        """构建最终输出字符串"""
        return '\n'.join(self.output_lines)
    
    def _get_indent(self, level: int) -> str:
        """获取指定层级的缩进字符串（带缓存）"""
        if level not in self._indent_cache:
            self._indent_cache[level] = self.indent_str * level
        return self._indent_cache[level]
    
    def _add_line(self, line: str):
        """添加一行代码"""
        if line:
            self.output_lines.append(self._get_indent(self.indent_level) + line)
        else:
            self.output_lines.append('')
    
    def _generate_statement(self, stmt: ASTNode):
        """生成语句"""
        # L-061：为每个光明语句嵌入源行号映射注释（# LIGHT_SRC:<行号>），
        # 供 enhanced_errors/error_formatter 把运行时 traceback 的 .py 行号
        # 还原为光明源码行号，避免行号错位。
        _src_line = getattr(stmt, 'line', None)
        if isinstance(_src_line, int) and _src_line > 0:
            self._add_line(f"# LIGHT_SRC:{_src_line}")
        if isinstance(stmt, VarDecl):
            self._generate_var_decl(stmt)
        elif isinstance(stmt, IfStmt):
            self._generate_if_stmt(stmt)
        elif isinstance(stmt, ForeachStmt):
            self._generate_foreach_stmt(stmt)
        elif isinstance(stmt, WhileStmt):
            self._generate_while_stmt(stmt)
        elif isinstance(stmt, Paragraph):
            self._generate_paragraph(stmt)
        elif isinstance(stmt, ReturnStmt):
            self._generate_return_stmt(stmt)
        elif isinstance(stmt, ImportStmt):
            self._generate_import_stmt(stmt)
        elif isinstance(stmt, ast_nodes_module.ImportStatement):
            # 支持 ast_nodes.py 的 ImportStatement
            self._generate_import_statement(stmt)
        elif isinstance(stmt, ExportStmt):
            # 导出语句在Python中不需要生成代码
            # Python通过 __all__ 或直接定义来实现导出
            self._generate_export_stmt(stmt)
        elif isinstance(stmt, BreakStmt):
            if self._in_loop:
                self._add_line("break")
            else:
                self._add_line("pass")
        elif isinstance(stmt, ContinueStmt):
            if self._in_loop:
                self._add_line("continue")
            else:
                self._add_line("pass")
        elif isinstance(stmt, PassStmt):
            self._add_line("pass")
        elif isinstance(stmt, TypeCheckToggleStmt):
            # 类型检查开关
            self._runtime_type_check = stmt.enable
            action = "开启" if stmt.enable else "关闭"
            if stmt.enable:
                # 生成运行时类型检查辅助函数（仅一次）
                if not hasattr(self, '_type_check_helper_added'):
                    self._add_line("# 运行时类型检查已开启")
                    self._add_line("def _light_check_type(value, expected_type, var_name=''):")
                    self.indent_level += 1
                    self._add_line("actual_type = type(value).__name__")
                    self._add_line("type_map = {'int': '整数', 'float': '小数', 'str': '文本', 'bool': '布尔', 'list': '列表', 'dict': '字典', 'set': '集合', 'type(None)': '空'}")
                    self._add_line("actual_cn = type_map.get(actual_type, actual_type)")
                    self._add_line("if expected_type and actual_cn != expected_type and expected_type != '任意':")
                    self.indent_level += 1
                    self._add_line("raise TypeError(f'类型错误: 变量 {var_name} 期望类型 {expected_type}, 实际类型 {actual_cn}')")
                    self.indent_level -= 1
                    self._add_line("return value")
                    self.indent_level -= 1
                    self._type_check_helper_added = True
                else:
                    self._add_line(f"# {action}类型检查")
            else:
                self._add_line(f"# {action}类型检查")
        elif isinstance(stmt, TryStmt):
            self._generate_try_stmt(stmt)
        elif isinstance(stmt, ThrowStmt):
            self._generate_throw_stmt(stmt)
        elif isinstance(stmt, DeferStatement):
            self._generate_defer_stmt(stmt)
        elif isinstance(stmt, AssertStmt):
            self._generate_assert_stmt(stmt)
        elif isinstance(stmt, ParagraphCall):
            # 动词调用作为独立语句
            expr_code = self._generate_expr(stmt)
            # R113-R2：模块顶层裸调用 async 段落 → 包 asyncio.run。
            # 函数体内的 async 调用由 `等待 X()` 或 RunAsyncStmt 处理，不走这里。
            if (not self._in_function
                    and getattr(stmt, 'name', None) in self.async_paragraphs):
                self._needs_asyncio = True
                expr_code = f"asyncio.run({expr_code})"
            self._add_line(expr_code)
        elif isinstance(stmt, Identifier):
            # 标识符作为独立语句：生成为段落调用（带括号）
            # R72-A：块级作用域名先解析（块内 `令 回调 为 …` 单独成语句 → 回调()）
            name = self._resolve_block_scope_name(stmt.name) or self._sanitize_name(stmt.name)
            self._add_line(f"{name}()")
        elif isinstance(stmt, BinaryOp):
            # 二元运算作为独立语句
            expr_code = self._generate_expr(stmt)
            self._add_line(expr_code)
        elif isinstance(stmt, Pipeline):
            # 管道操作/因果链作为独立语句
            if stmt.connector == 'comma' and len(stmt.stages) == 2:
                # 因果链语法：条件,动作 → if 条件: 动作
                cond_code = self._generate_expr(stmt.stages[0])
                action_code = self._generate_expr(stmt.stages[1])
                self._add_line(f"if {cond_code}:")
                self.indent_level += 1
                self._add_line(action_code)
                self.indent_level -= 1
            else:
                expr_code = self._generate_expr(stmt)
                self._add_line(expr_code)
        elif isinstance(stmt, SelfAssignment):
            # self赋值语句
            self._generate_self_assignment(stmt)
        elif isinstance(stmt, CompoundAssignment):
            # 复合赋值语句：甲 加上 1 → 甲 += 1
            self._generate_compound_assignment(stmt)
        elif isinstance(stmt, IndexedCompoundAssignment):
            # 索引复合赋值：甲[丁] 加上 1 → 甲[丁] += 1
            self._generate_indexed_compound_assignment(stmt)
        elif isinstance(stmt, Assignment):
            # 普通赋值语句：甲 = 值
            # L-096（E批次）：属性赋值目标（己.标识 为 值 / 对象.键 为 值）走
            # _light_attr_set——dict 目标等价 字典设置（键不存在则新增），
            # 类实例目标走原生 setattr。绝不能把 _light_attr_get(...) 放在
            # 赋值左侧（Python: cannot assign to function call）。
            if isinstance(stmt.target, MemberAccess) and not stmt.target.is_method_call:
                _obj_code = self._generate_expr(stmt.target.obj)
                _value_code = self._generate_expr(stmt.value)
                self._add_line(
                    f"_light_attr_set({_obj_code}, {stmt.target.member!r}, {_value_code})"
                )
                return
            # L-255 / L-260：容器下标/切片写（X.Y[i] 为 v / X.Y[i:j] 为 v）走
            # 与读侧 _light_attr_get 对称的 helper 落写，dict/list/类实例一致。
            if self._try_emit_container_index_write(stmt.target, stmt.value):
                return
            target = self._generate_expr(stmt.target)
            # L-019：右侧表达式是在「目标尚未绑定」的语义下生成的（_bind_local 在下面
            # 才调用），这个设计本身是对的——`设 甲 为 甲 + 1` 的右侧本就该解析到外层的
            # 甲。但发射出的 Python 里，目标名一旦在函数体中被赋值，Python 就把它当作
            # 整个函数的局部变量、不看书写先后。于是 `设 甲 为 新建 甲()` 生成 `甲 = 甲()`，
            # 右侧被解析成那个还没赋值的局部变量 → UnboundLocalError。
            # 故在生成右侧期间，把目标名临时登记为「即将绑定的局部名」，
            # 供 ClassInstantiation 判定是否要绕开。模块层（_in_function=False）
            # 本来就不会有这个遮蔽问题，不登记，行为不变。
            _pending = None
            if self._in_function:
                _pending = getattr(stmt.target, 'name', None)
                if isinstance(_pending, str) and _pending and '.' not in _pending:
                    _pending = self._sanitize_name(_pending)
                    self._pending_assign_targets.add(_pending)
                else:
                    _pending = None
            try:
                value = self._generate_expr(stmt.value)
            finally:
                if _pending:
                    self._pending_assign_targets.discard(_pending)
            # 绑定形式⑤：普通赋值。target 为简单名字时才算局部绑定；
            # `甲[丁] = …`、`己.X = …` 由各自的分支处理，_bind_local 会跳过带点的名字。
            # R72-A（L-172）：目标命中块级作用域时按 mangled 名登记——
            # 嵌套段落里裸赋值写外层块级变量（`块内 为 5`）依赖 L-006 在
            # 外层函数帧里找到 mangled 名才发 nonlocal；登记原名会静默漏写。
            _bare_target = getattr(stmt.target, 'name', None)
            _bare_mangled = (
                self._resolve_block_scope_name(_bare_target)
                if isinstance(_bare_target, str) and '.' not in _bare_target
                else None
            )
            if _bare_mangled is not None:
                self._bind_local(_bare_mangled)
            else:
                self._bind_local(stmt.target)
            self._add_line(f"{target} = {value}")
        elif isinstance(stmt, IndexedAssignment):
            # 索引赋值语句：甲[丁] = 值
            self._generate_indexed_assignment(stmt)
        elif isinstance(stmt, ClassDefinition):
            # 类定义
            self._generate_class_definition(stmt)
        elif isinstance(stmt, ast_nodes_module.TypeAlias):
            # A2-4：类型别名。以前没有这条分支，落到链尾 CodeGenError。
            self._generate_type_alias(stmt)
        elif isinstance(stmt, MemberAccess):
            # 成员访问作为独立语句
            expr_code = self._generate_expr(stmt)
            self._add_line(expr_code)
        elif isinstance(stmt, MatchStmt):
            # 模式匹配语句
            self._generate_match_stmt(stmt)
        elif isinstance(stmt, DestructuringAssignment):
            # 解构赋值：a, b = value
            # 绑定形式⑤：解包目标全部登记为局部变量。
            # L-078：`设` 声明的解构（declare=True）在嵌套函数里建立局部遮蔽，
            # 不触发 L-006 自动 nonlocal。
            # R72 任务B（G-05）：新增裸解构赋值 `甲, 乙 为 …`（declare=False），
            # 与裸单目标赋值 `甲 为 值`（VarDecl）同口径 —— 保留写穿语义。
            declare = getattr(stmt, 'declare', True)
            self._bind_local(*stmt.variables, declare=declare)
            vars_str = self._render_destructure_targets(stmt)
            value = self._generate_expr(stmt.value)
            # 多目标共享注解（新单 G）：Python 不允许 `a, b: T = f()`，
            # 所以先给每个目标发一条纯注解行（`a: T` / `b: T`），再发解包语句。
            # 纯注解行不产生赋值、不覆盖后面解包出来的值，只登记类型。
            ann = getattr(stmt, 'type_annotation', None)
            if ann:
                mapped = self._map_type(ann)
                for v in stmt.variables:
                    self._add_line(f"{self._sanitize_name(v)}: {mapped}")
            self._add_line(f"{vars_str} = {value}")

        elif isinstance(stmt, WithStmt):
            # 上下文管理器
            self._generate_with_stmt(stmt)
        elif isinstance(stmt, WithCloseStmt):
            # R129-D（M3）：`与 表达式 为 变量: 块` 资源管理语法糖
            self._generate_with_close_stmt(stmt)
        elif isinstance(stmt, DecoratorDefinition):
            # 装饰器定义
            self._generate_decorator_definition(stmt)
        elif isinstance(stmt, DecoratedFunction):
            # 装饰器链（多个装饰器 + 函数）
            self._generate_decorated_function(stmt)
        elif isinstance(stmt, InterfaceDefinition):
            # 接口定义
            self._generate_interface_definition(stmt)
        elif isinstance(stmt, Parameter):
            # 参数声明（段落体内部）
            # 顶层参数声明是解析FFI时产生的多余语句，跳过
            pass
        elif isinstance(stmt, ParameterList):
            # 参数列表声明（段落体内部）
            # 顶层参数列表声明是解析FFI时产生的多余语句，跳过
            pass
        elif isinstance(stmt, FFILoadLibrary):
            self._generate_ffi_load_library(stmt)
        elif isinstance(stmt, FFIFunctionDecl):
            self._generate_ffi_function_decl(stmt)
        elif isinstance(stmt, FFIStructDef):
            self._generate_ffi_struct_def(stmt)
        elif isinstance(stmt, FFICallbackDef):
            self._generate_ffi_callback_def(stmt)
        elif isinstance(stmt, FFICreateArray):
            self._generate_ffi_create_array(stmt)
        elif isinstance(stmt, FFISetArrayElement):
            self._generate_ffi_set_array_element(stmt)
        elif isinstance(stmt, FFIAllocMemory):
            self._generate_ffi_alloc_memory(stmt)
        elif isinstance(stmt, FFIFreeMemory):
            self._generate_ffi_free_memory(stmt)
        elif isinstance(stmt, FFISetPointerValue):
            self._generate_ffi_set_pointer_value(stmt)
        elif isinstance(stmt, FFISetErrno):
            self._generate_ffi_set_errno(stmt)
        elif isinstance(stmt, FFITryCatch):
            self._generate_ffi_try_catch(stmt)
        elif isinstance(stmt, FFIEnumDef):
            self._generate_ffi_enum_def(stmt)
        elif isinstance(stmt, FFIUnionDef):
            self._generate_ffi_union_def(stmt)
        elif isinstance(stmt, FFIVarArgsDecl):
            self._generate_ffi_varargs_decl(stmt)
        elif isinstance(stmt, FFICreateCallback):
            self._generate_ffi_create_callback(stmt)
        elif isinstance(stmt, FFIStructByValue):
            self._generate_ffi_struct_by_value(stmt)
        elif isinstance(stmt, FFILibraryPath):
            self._generate_ffi_library_path(stmt)
        elif isinstance(stmt, FFITypedefDef):
            self._generate_ffi_typedef_def(stmt)
        elif isinstance(stmt, FFIBitfieldDef):
            self._generate_ffi_bitfield_def(stmt)
        elif isinstance(stmt, FFIFuncPtrDef):
            self._generate_ffi_funcptr_def(stmt)
        elif isinstance(stmt, FFIDebugConfig):
            self._generate_ffi_debug_config(stmt)
        elif isinstance(stmt, FFIPreprocessorDef):
            self._generate_ffi_preprocessor_def(stmt)
        elif isinstance(stmt, AwaitExpr):
            # 等待语句 → await expression
            # R167-T4（L-239 同族形态①）：被等待的是**本模块同步段落**时，
            # PY 腿发 `await 同步X()` 等于 `await None` ⇒ `TypeError: object
            # NoneType can't be used in 'await' expression`；原生腿
            # （`dv_coro_run_to_completion` 遇非协程句柄）容忍并正常跑完，rc=0
            # （0.88 双腿实测：native (0, '同步干活跑了 | 主结束') vs py (1, ...)）。
            # 与 R166 同风格：只对**确证是同步段落**的名字去掉 await，其余
            # （异步段落 / 函数值 / 表达式 / 导入名）一律维持原样。
            self._require_async_context('等待')
            if self._resolve_await_callable_kind(stmt.expression) == 'sync_paragraph':
                self._add_line(self._generate_expr(stmt.expression))
            else:
                inner = self._generate_expr(stmt.expression)
                self._add_line(f"await {inner}")
        elif isinstance(stmt, RunAsyncStmt):
            # A1 异步启动入口：异步 运行 主()。 → asyncio.run(主())
            # R166-T3（L-239）补判型：被调段落**明确是同步段落**时，`call` 求值为
            # None，`asyncio.run(None)` 抛 `ValueError: a coroutine was expected,
            # got None`；而原生腿（`dv_coro_run_to_completion` 收到非协程句柄）直接
            # 把段落跑完、rc=0 ⇒ **腿不对称**（0.88 实测：native `(0, '同步跑')`
            # vs py `(1, '同步跑', 'a coroutine was expected, got None')`）。
            # 这里与同文件模块级 ParagraphCall 分支（`name in self.async_paragraphs`）
            # 同口径：
            #   · 名字可解析且**在** async_paragraphs ⇒ 维持 asyncio.run；
            #   · 名字可解析且**不在** ⇒ 直接同步调用（与原生腿对齐）；
            #   · 名字不可解析（函数值 / 动态调用）⇒ 维持 asyncio.run，不扩大改动面。
            call = self._generate_expr(stmt.call)
            被调名 = getattr(stmt.call, 'name', None)
            if 被调名 is None or 被调名 in self.async_paragraphs:
                self._needs_asyncio = True
                self._add_line(f"asyncio.run({call})")
            else:
                self._add_line(call)

        elif isinstance(stmt, ScopeDeclStmt):
            # A5 作用域声明：全局 计数。 → global 计数；外层 值。 → nonlocal 值
            if not self._in_function:
                word = '全局' if stmt.kind == 'global' else '外层'
                raise CodeGenError(
                    f"「{word}」只能写在段落（函数）体内："
                    f"模块级的变量本来就在最外层作用域，无需声明。",
                    'ScopeDeclStmt')
            # R72-A（L-172）：`外层 X` 指向的若是外层函数的块级变量，
            # nonlocal 必须发 mangled 名（嵌套段落生成时块映射已携带为
            # _outer_block_scopes，在此命中即还原）。
            decl_names = [
                self._resolve_block_scope_name(n) or self._sanitize_name(n)
                for n in stmt.names
            ]
            self._add_line(f"{stmt.kind} {', '.join(decl_names)}")


        elif isinstance(stmt, YieldStmt):
            # 生成语句 → yield expression；`生成 全部 X。` → yield from X（A2）
            if stmt.value:
                value = self._generate_expr(stmt.value)
                keyword = "yield from" if getattr(stmt, 'is_from', False) else "yield"
                self._add_line(f"{keyword} {value}")
            else:
                self._add_line("yield")

        elif isinstance(stmt, AsyncScope):
            # 异步作用域（结构化并发）
            self._generate_async_scope(stmt)
        elif isinstance(stmt, ParallelBlockStmt):
            # R99 路 B：并行块（线程池结构化并发）
            self._generate_parallel_block(stmt)
        elif type(stmt).__name__ == 'CForStmt':
            # C风格for循环
            self._generate_c_for_stmt(stmt)
        elif type(stmt).__name__ == 'Block':
            # 花括号代码块
            self._push_block_scope()
            for s in stmt.statements:
                self._generate_statement(s)
            self._pop_block_scope()
        elif isinstance(stmt, ExpressionStatement):
            # 表达式语句包装（如 "打印 xxx。" 解析为 ExpressionStatement）
            expr_str = self._generate_expr(stmt.expression)
            self._add_line(expr_str)
        elif isinstance(stmt, (IndexAccess, MemberAccess, ParagraphCall, FunctionCallExpr)):
            # 表达式语句（如 obj[key].append(v) 或 obj.method()）
            # L-014：FunctionCallExpr 作语句——`表["甲"](1)` 是 callee=IndexAccess 的
            # 链式调用，表达式层（_generate_expr:2959）已能正确生成 `表["甲"](1)`，
            # 此处只需把该节点纳入语句级表达式语句分支，避免落入「未知语句类型」。
            expr_str = self._generate_expr(stmt)
            self._add_line(expr_str)
        elif isinstance(stmt, EmbedBlock):
            self._generate_embed_block(stmt)
        elif isinstance(stmt, StringLiteral):
            # 裸字符串语句（docstring）生成：配合 lexer/parser 的三引号 docstring 修复
            # （lexer.py _tokenize_string、parser_stmt.py _parse_statement），
            # 这里输出 Python 字符串表达式语句——
            # Python 会把函数/类/模块体首行的字符串视为 docstring，
            # 其余位置的裸字符串为无操作表达式（与 Python 语义一致）。
            # 修复前该节点没有语句级分支，会抛 CodeGenError「未知语句类型」。
            self._add_line(self._generate_expr(stmt))
        else:
            raise CodeGenError(f"未知语句类型", type(stmt).__name__)
    
    def _generate_var_decl(self, stmt: VarDecl):
        """生成变量声明"""
        # R72-A（L-172）块级作用域两条支线：
        # ① `令 X 为 V`（block_scoped=True）且当前有活跃块 → 在当前块层声明
        #    mangled 变量，块外不可见；
        # ② `设 X 为 V`（或无活跃块的 `令`）写入一个**已可见**的块级变量
        #    （同函数块内，或闭包携带的外层块）→ 目标重定向为 mangled 名，
        #    嵌套段落里则由 L-006 依既有路径自动 nonlocal（写穿，与探针语义一致）。
        # 两条支线都不命中 → 走下方既有路径，行为零变化。
        _block_mangled = None
        if getattr(stmt, 'block_scoped', False):
            _block_mangled = self._declare_block_var(stmt.name)
        else:
            _block_mangled = self._resolve_block_scope_name(stmt.name)
        if _block_mangled is not None:
            self._generate_block_scoped_assignment(stmt, _block_mangled)
            return

        name = self._sanitize_name(stmt.name)

        # 写入侧的「这是类属性吗」判据必须与读取侧（_resolve_identifier_name:3483）
        # **逐条一致**：那边写了 `raw_name not in self._current_method_params`，
        # 这边原先没写，于是同一个名字读是局部、写是 self. —— 方法参数与类属性同名时
        # `设 参数名 为 …` 被发成 `self.参数名 = …`，参数本身没被改。
        #
        # 实测代价（第六轮 2026-08-23 真发网踩到）：stdlib/大模型客户端.light:57-60
        #   如果 密钥 == "":
        #     设 密钥 为 os.getenv("DEEPSEEK_API_KEY", "")
        #   己.密钥 为 密钥
        # 编成 `self.密钥 = os.getenv(...)` 紧跟 `self.密钥 = 密钥`（空串），
        # 于是「key 留空则从环境变量取」这条文档承诺**从来没生效过**，
        # 真发网拿 401 Authentication Fails。编译期无警告，属静默错编。
        是类属性 = (self._in_class_method
                     and stmt.name in self._class_attr_names
                     and stmt.name not in self._current_method_params)

        # L-019：`设 X 为 新建 X()` 的右侧遮蔽。
        # 「value 先生成、后登记」这个顺序是刻意的（见下方绑定形式①）：右侧应按
        # 「目标尚未绑定」的语义解析，生成器这一侧确实做到了。
        # 但发射出的 Python 不看书写先后——目标名一旦在函数体里被赋值，它就是
        # 这个函数的局部变量，于是 `甲 = 甲()` 的右侧被解析成还没赋值的自己 →
        # UnboundLocalError；而同样的写法写在模块层却是好的（模块层没有局部变量概念）。
        # 故在生成 value 期间把目标名标为「即将绑定的局部名」，ClassInstantiation
        # 据此改用全局查找，把生成器的语义如实落到产物里。
        # 类属性（self.X）与方法参数不是局部绑定，不登记，避免误伤。
        _pending = None
        if self._in_function and not 是类属性:
            _pending = name
            self._pending_assign_targets.add(_pending)
        try:
            value = self._generate_expr(stmt.value)
        finally:
            if _pending:
                self._pending_assign_targets.discard(_pending)

        # 绑定形式①：`设 X 为 …`。必须在 value 生成之后登记，否则
        # `设 映射 为 映射(f, 列)`（用内置结果初始化同名变量）的右侧会被自己遮蔽。
        # 类属性赋值（己.X / 类属性名）不是局部变量，不登记。
        # L-078：`设` 是声明（declare=True）→ 在嵌套函数里建立局部遮蔽，
        # 不触发 L-006 自动 nonlocal（裸赋值才写穿外层）。
        if not 是类属性:
            self._bind_local(stmt.name)
        
        # 处理 己.xxx / 自.xxx 形式的属性赋值（两个 self 引用名一视同仁，
        # 见 _SELF_NAMES；只补 己 会让 `自.x 为 …` 发射出裸 `自.x` → NameError）
        name = self._map_self_prefix(name)

        
        type_annotation = ''
        if stmt.type_annotation:
            python_type = self._map_type(stmt.type_annotation)
            type_annotation = f': {python_type}'
        
        # 类方法中，如果变量是类属性，使用 self. 前缀
        if 是类属性:
            self._add_line(f"self.{name}{type_annotation} = {value}")
        else:
            self._add_line(f"{name}{type_annotation} = {value}")
        
        # 运行时类型检查（仅在开启时生成）
        if self._runtime_type_check and stmt.type_annotation:
            light_type = stmt.type_annotation
            if 是类属性:
                self._add_line(f"_light_check_type(self.{name}, '{light_type}', '{stmt.name}')")
            else:
                self._add_line(f"_light_check_type({name}, '{light_type}', '{stmt.name}')")

    def _generate_block_scoped_assignment(self, stmt: VarDecl, mangled: str):
        """R72-A：把 `令/设 X 为 V` 发射为对块级 mangled 变量的赋值。

        与既有路径的关键差异：
        - mangled 名不会撞类属性（块级变量内层优先），无需 是类属性 判定；
        - L-019 pending 目标登记 mangled 名（`令 对象 为 新建 对象()` 的右侧
          遮蔽判定按发射名走）；
        - 绑定沿用既有 `_bind_local` 语义：新声明（令）已在 _declare_block_var
          登记；此处对「写入已可见块变量」再登记一次，保持 L-006 写穿口径与
          既有 `设`/裸赋值完全一致（探针实证：嵌套段落写外层名 → 自动 nonlocal）。
        """
        _pending = None
        if self._in_function:
            _pending = mangled
            self._pending_assign_targets.add(_pending)
        try:
            value = self._generate_expr(stmt.value)
        finally:
            if _pending:
                self._pending_assign_targets.discard(_pending)

        if not getattr(stmt, 'block_scoped', False):
            # 写入已可见块变量（设/裸赋值路径）：与既有 VarDecl 同口径登记，
            # 让嵌套段落的写穿（nonlocal）检测正常工作。
            self._bind_local(mangled)

        type_annotation = ''
        if stmt.type_annotation:
            python_type = self._map_type(stmt.type_annotation)
            type_annotation = f': {python_type}'
        self._add_line(f"{mangled}{type_annotation} = {value}")

        if self._runtime_type_check and stmt.type_annotation:
            self._add_line(f"_light_check_type({mangled}, '{stmt.type_annotation}', '{stmt.name}')")


    # 光明类型名 -> Python 注解类型名。注意：这与 :1853 的 _TYPE_NAME_MAP（服务
    # match 模式的 isinstance 检查，'任意'->object）**故意不同**——注解走 typing 语义，
    # '任意'->Any。这里是「注解映射」的唯一权威表，不要再在方法内起局部小表（单 24：
    # 曾因局部表缺 '字符串'/'浮点' 等，未命中的中文类型名原样泄漏进 Python 注解，
    # 在 Python<3.14 上求值即 NameError；本机 3.14 PEP649 延迟求值把它掩盖了）。
    _LIGHT_TYPE_MAP = {
        '整数': 'int', '整数型': 'int', '整型': 'int',
        '小数': 'float', '浮数': 'float', '浮点': 'float', '浮点数': 'float', '数': 'float',
        '文本': 'str', '串': 'str', '字符串': 'str',
        '布尔': 'bool', '布尔值': 'bool',
        '段': 'Callable', '函数型': 'Callable',
        '列表': 'list', '列': 'list', '数组': 'list',
        '字典': 'dict', '典': 'dict', '词典': 'dict', '映射': 'dict',
        '集合': 'set', '集': 'set',
        '任意': 'Any', '任意类型': 'Any',
        '空': 'None', '空值': 'None',
    }

    @staticmethod
    def _split_top_level(s: str, sep: str):
        """按 sep 切分，但只在方括号/尖括号深度为 0 处切——避免把
        `字典<字符串, 整数|字符串>` 里的逗号/竖线误切开。"""
        parts, buf, depth = [], '', 0
        for ch in s:
            if ch in '<[':
                depth += 1
            elif ch in '>]':
                depth = max(0, depth - 1)
            if ch == sep and depth == 0:
                parts.append(buf)
                buf = ''
            else:
                buf += ch
        parts.append(buf)
        return [p.strip() for p in parts]

    def _map_type(self, light_type: str) -> str:
        """将光明类型名映射为Python类型名（支持泛型、联合类型、可空前缀）"""
        stripped = (light_type or '').strip()
        if not stripped:
            return stripped
        # L-178：括号包裹类型 `(整数|浮点)` / `(整数)` —— 先剥最外层括号再递归映射。
        # 必须在「联合类型」判断之前：否则 `(整数|浮点)` 会被顶层 `|` 切成
        # `(整数` 与 `浮点)` 两半，各自映射出非法 Python 类型串。
        if stripped.startswith('(') and stripped.endswith(')') \
                and self._is_fully_parenthesized(stripped):
            inner = stripped[1:-1].strip()
            if inner:
                return self._map_type(inner)
        # 联合类型：整数|字符串 -> int | str（只切顶层 | ）
        if '|' in stripped:
            parts = self._split_top_level(stripped, '|')
            if len(parts) > 1:
                return ' | '.join(self._map_type(p) for p in parts)
        # 裸可空/可选前缀（无括号）：可空字符串 -> Optional[str]
        for pre in ('可空', '可选'):
            if stripped.startswith(pre) and len(stripped) > len(pre) \
                    and stripped[len(pre)] not in '<[':
                return f"Optional[{self._map_type(stripped[len(pre):])}]"
        # 泛型形式：列表<整数> / 字典<字符串, 小数> / 可选<整数> / 列表[整数]
        if stripped.endswith('>') or stripped.endswith(']'):
            open_char = '<' if stripped.endswith('>') else '['
            bracket = stripped.find(open_char)
            if bracket > 0:
                base = stripped[:bracket].strip()
                args_str = stripped[bracket + 1:-1].strip()
                # 括号感知切分，嵌套泛型不会被逗号劈坏
                args = self._split_top_level(args_str, ',') if args_str else []
                if base in ('列表', '列', '数组', 'List'):
                    # 嵌套泛型递归映射：列表<列表<整数>> → list[list[int]]
                    return f"list[{self._map_type(args[0])}]" if args else 'list'
                if base in ('字典', '典', '词典', '映射', 'Map', 'Dict'):
                    return 'dict'
                if base in ('集合', '集', 'Set'):
                    return 'set'
                if base in ('元组', 'Tuple'):
                    return 'tuple'
                if base in ('可选', '可空', 'Optional'):
                    inner = self._map_type(args[0]) if args else 'Any'
                    return f"Optional[{inner}]"
                # 未知泛型基名：退化为基名本身
                return self._LIGHT_TYPE_MAP.get(base, base)
        # L-178：括号包裹类型 `(整数|浮点)` / `(整数)` —— 剥掉最外层括号后递归映射。
        # 仅当整串被一对括号完整包裹时才剥（配对检查），避免误伤
        # `列表<(整数|浮点)>` 这类由上面泛型分支处理过的形态。
        if stripped.startswith('(') and stripped.endswith(')'):
            inner = stripped[1:-1].strip()
            if inner and self._is_fully_parenthesized(stripped):
                return self._map_type(inner)
        return self._LIGHT_TYPE_MAP.get(stripped, stripped)

    @staticmethod
    def _is_fully_parenthesized(s: str) -> bool:
        """判断 `s` 是否被最外层一对括号完整包裹（括号配对检查，含 <>/[] 嵌套）。

        `(整数|浮点)` → True；`(整数)|(浮点)` → False（首括号在 `|` 前就闭合）；
        `(列表<整数>)` → True。

        T-0537（括号整除/取模丢运算的残余根因）：此前只检查「某个括号对恰在
        末位闭合」，没要求**最外层那一对从串首就开始**。于是形如
        `a + (b + c)` 的表达式——结尾确实是 `)`，但那对括号只包住右操作数，
        整个表达式并没有被包裹——会被误判为「已完整加括号」。T-0529 让
        `_fold_binary_spine` 在左操作数优先级更低时跳过重复加括号，正是依赖
        本函数这个判断；误判的直接后果：

            ((a + (b + c)) // a)   →   ((a + (b + c) // a))   ✗

        Python 按自身优先级重读成 `a + ((b+c)//a)`，`//` 被静默挪到内层，
        结果从 1 变成 7（同形还有 `%` / `*`）。修法：先要求整串以 `(` 开头
        且以 `)` 结尾，再做原有的配对扫描——这是「最外层一对包裹整串」的
        必要条件，补上它只去掉误判，不影响任何原本确实被包裹的输入。
        L-178 的类型注解调用点传入的串都已 strip 且以 `(` 起始，行为不变。
        """
        if not s or s[0] != '(' or s[-1] != ')':
            return False
        depth = 0
        for i, ch in enumerate(s):
            if ch in '([<':
                depth += 1
            elif ch in ')]>':
                depth -= 1
                if depth == 0:
                    # 最外层括号恰在末位闭合 → 整串被包裹
                    return i == len(s) - 1
            if depth < 0:
                return False
        return False
    
    def _generate_if_stmt(self, stmt: IfStmt):
        """生成条件语句"""
        condition = self._generate_expr(stmt.condition)
        self._add_line(f"if {condition}:")
        
        self.indent_level += 1
        self._push_block_scope()
        if stmt.then_body:
            for s in stmt.then_body:
                self._generate_statement(s)
        else:
            self._add_line("pass")
        self._pop_block_scope()
        self.indent_level -= 1
        
        if stmt.else_body:
            # 处理否则如果链（else_body 是 IfStmt）
            if isinstance(stmt.else_body, IfStmt):
                self._generate_elif(stmt.else_body)
            elif isinstance(stmt.else_body, list):
                self._add_line("else:")
                self.indent_level += 1
                self._push_block_scope()
                for s in stmt.else_body:
                    self._generate_statement(s)
                self._pop_block_scope()
                self.indent_level -= 1
    
    def _generate_elif(self, stmt: IfStmt):
        """生成否则如果（elif）分支"""
        condition = self._generate_expr(stmt.condition)
        self._add_line(f"elif {condition}:")
        
        self.indent_level += 1
        self._push_block_scope()
        if stmt.then_body:
            for s in stmt.then_body:
                self._generate_statement(s)
        else:
            self._add_line("pass")
        self._pop_block_scope()
        self.indent_level -= 1
        
        if stmt.else_body:
            # 进一步嵌套的否则如果链
            if isinstance(stmt.else_body, IfStmt):
                self._generate_elif(stmt.else_body)
            elif isinstance(stmt.else_body, list):
                self._add_line("else:")
                self.indent_level += 1
                self._push_block_scope()
                for s in stmt.else_body:
                    self._generate_statement(s)
                self._pop_block_scope()
                self.indent_level -= 1
    
    def _generate_foreach_stmt(self, stmt: ForeachStmt):
        """生成遍历循环"""
        var_name = self._sanitize_name(stmt.variable)
        iterable = self._generate_expr(stmt.iterable)
        
        # 绑定形式③：循环变量。在 iterable 生成之后登记（可迭代对象里若真的调了
        # 同名内置，不该被循环变量遮蔽）。循环变量在 Python 里循环结束后仍然在作用
        # 域内，所以不做出循环即失效的处理。
        self._bind_local(stmt.variable)
        
        is_async = getattr(stmt, 'is_async', False)
        if is_async:
            # B5：异步遍历泛化——用 _light_async_iter 包装可迭代对象。
            # 该辅助函数运行时探测 __aiter__：异步生成器走原路 async for，
            # 普通 list/range 等同步可迭代对象回退为逐个 yield。
            # 不包装直接发 `async for` 会在普通 list 上抛
            # TypeError: 'async for' requires an object with __aiter__ method
            self._needs_async_iter = True
            self._needs_asyncio = True
            self._add_line(f"async for {var_name} in _light_async_iter({iterable}):")
        else:
            self._add_line(f"for {var_name} in {iterable}:")
        
        old_in_loop = self._in_loop
        self._in_loop = True
        self.indent_level += 1
        self._push_block_scope()
        if stmt.body:
            for s in stmt.body:
                self._generate_statement(s)
        else:
            self._add_line("pass")
        self._pop_block_scope()
        self.indent_level -= 1
        self._in_loop = old_in_loop
    
    def _generate_while_stmt(self, stmt: WhileStmt):
        """生成当循环"""
        condition = self._generate_expr(stmt.condition)
        
        self._add_line(f"while {condition}:")
        
        old_in_loop = self._in_loop
        self._in_loop = True
        self.indent_level += 1
        self._push_block_scope()
        if stmt.body:
            for s in stmt.body:
                self._generate_statement(s)
        else:
            self._add_line("pass")
        self._pop_block_scope()
        self.indent_level -= 1
        self._in_loop = old_in_loop
    
    def _generate_c_for_stmt(self, stmt):
        """生成C风格for循环：init; while(cond){ body; incr; }"""
        # 生成初始化语句
        if stmt.init:
            self._generate_statement(stmt.init)
        # 生成while循环
        condition = self._generate_expr(stmt.condition) if stmt.condition else 'True'
        self._add_line(f"while {condition}:")
        old_in_loop = self._in_loop
        self._in_loop = True
        self.indent_level += 1
        self._push_block_scope()
        if stmt.body:
            for s in stmt.body:
                self._generate_statement(s)
        else:
            self._add_line("pass")
        # 生成增量语句
        if stmt.increment:
            self._generate_statement(stmt.increment)
        self._pop_block_scope()
        self.indent_level -= 1
        self._in_loop = old_in_loop
        self._add_line("")

    def _generate_paragraph(self, stmt: Paragraph):
        """生成段落定义"""
        name = self._sanitize_name(stmt.name)

        # A2-4：段落级泛型（`段落 首个[T] 接收 表：`）。Python 3.12 以前 def 头上
        # 没有泛型参数位（`def f[T](...)` 是 3.12 语法，产物要能在更老的解释器上跑），
        # 所以这里只登记 TypeVar，让形参/返回值注解里的 T 有定义可指。
        # 不登记的后果不是「少个语法糖」：`段落 首个[T] 接收 表: 列表[T]` 会发射出
        # 引用未定义名 T 的注解，产物一导入就 NameError。
        self._register_generic_params(getattr(stmt, 'generic_params', None))

        
        # 从段落体中提取参数声明
        params = []
        raw_param_names = []  # 绑定形式②用：参数的「源码原名」（未 sanitize）
        body_without_params = []
        for s in (stmt.body or []):
            if isinstance(s, Parameter):
                params.append({'name': self._sanitize_name(s.name), 'type': s.type_annotation})
                raw_param_names.append(s.name)
            elif isinstance(s, ParameterList):
                for param_name in s.params:
                    params.append({'name': self._sanitize_name(param_name), 'type': None})
                    raw_param_names.append(param_name)
            else:
                body_without_params.append(s)
        
        # 如果段落头有参数定义，也加入
        for param in (stmt.params or []):
            param_name = self._sanitize_name(param['name'])
            param_type = param.get('type')
            raw_param_names.append(param['name'])
            existing = next((p for p in params if p['name'] == param_name), None)
            if existing:
                if param_type:
                    existing['type'] = param_type
                if param.get('default') is not None:
                    existing['default'] = param['default']
            else:
                params.append({'name': param_name, 'type': param_type,
                               'default': param.get('default')})
        
        # 生成带类型注解的参数列表（A4：`接收 端口 等于 443` → `端口=443`）
        # L-070：DictLiteral/ListLiteral 默认值用方案B（每次调用重新求值），
        # 避免 Python 可变默认参数共享陷阱。签名写 None，
        # 函数体首行插入 `if name is None: name = {}` 重建字面量。
        mutable_defaults = []  # [(param_name, default_expr_str), ...]
        params_parts = []
        for p in params:
            if p['type']:
                python_type = self._map_type(p['type'])
                part = f"{p['name']}: {python_type}"
            else:
                part = p['name']
            default = p.get('default')
            if default is not None:
                # 带注解时 PEP 8 要求 `名: 类型 = 值`，无注解时是 `名=值`
                sep = ' = ' if p['type'] else '='
                if isinstance(default, (DictLiteral, ListLiteral)):
                    # 方案B：签名用 None，函数体首行重建
                    part = f"{part}{sep}None"
                    mutable_defaults.append((p['name'], self._generate_expr(default)))
                else:
                    part = f"{part}{sep}{self._generate_expr(default)}"
            params_parts.append(part)

        
        params_str = ', '.join(params_parts) if params_parts else ''
        
        # 生成返回类型注解
        return_type_annotation = ''
        if stmt.return_type:
            python_return_type = self._map_type(stmt.return_type)
            return_type_annotation = f" -> {python_return_type}"
        
        # 函数定义
        is_async_para = '异步' in (stmt.modifiers or [])
        def_prefix = "async def" if is_async_para else "def"
        if is_async_para:
            self.async_paragraphs.add(stmt.name)
        else:
            # R167-T4：同步段落也登记（预扫描通常已填，这里覆盖「发射期才发现」的路径）
            self.sync_paragraphs.add(stmt.name)
        self._add_line(f"{def_prefix} {name}({params_str}){return_type_annotation}:")
        # L-006：nonlocal 声明要插在 def 行之后、任何语句之前，先记住插入位。
        def_line_index = len(self.output_lines) - 1
        
        # 记录用户自定义函数名，避免内置函数映射覆盖
        self._user_defined_functions.add(stmt.name)
        
        old_in_function = self._in_function
        old_in_async_function = self._in_async_function
        # 进入段落作用域：继承外层可见的局部名，再登记本段落的参数
        # （绑定形式②：段落参数）。段落体里 `设 …` 新增的绑定在退出时丢弃，
        # 不会泄漏到模块级、也不会污染兄弟段落。
        saved_locals = self._push_local_scope()
        # L-006：推入本函数帧；参数绑定阶段不触发 nonlocal（参数遮蔽合法）
        self._function_locals_stack.append(set())
        # R72-A：函数边界——切断块栈，外层活跃块映射携带为只读外层作用域
        saved_block_scopes = self._enter_function_block_boundary()
        saved_pending = self._pending_nonlocal
        self._pending_nonlocal = set()
        saved_params = self._current_params
        self._current_params = set(raw_param_names)
        self._binding_params = True
        try:
            self._bind_local(*raw_param_names)
        finally:
            self._binding_params = False
        self._in_function = True
        self._in_async_function = ('异步' in (stmt.modifiers or []))
        self.indent_level += 1

        # L-070 方案B：可变默认参数在函数体首行重建（每次调用新建，不共享）
        for _dname, _dexpr in mutable_defaults:
            self._add_line(f"if {_dname} is None:")
            self.indent_level += 1
            self._add_line(f"{_dname} = {_dexpr}")
            self.indent_level -= 1

        # B5：推迟语句（defer）—— 如果段落体含 DeferStatement，
        # 包一层 try/finally，finally 里反序执行所有注册的 defer 函数。
        has_defer = any(isinstance(s, DeferStatement) for s in body_without_params)
        if has_defer:
            self._add_line("_light_defers = []")
            self._add_line("try:")
            self.indent_level += 1

        if body_without_params:
            for s in body_without_params:
                self._generate_statement(s)
        else:
            self._add_line("pass")

        if has_defer:
            self.indent_level -= 1  # exit try body
            self._add_line("finally:")
            self.indent_level += 1  # enter finally body
            self._add_line("for _d in reversed(_light_defers):")
            self.indent_level += 1  # enter for body
            self._add_line("_d()")
            self.indent_level -= 1  # exit for body
            self.indent_level -= 1  # exit finally body

        self.indent_level -= 1
        # L-006：本函数体内改写的外层函数局部名 → 发射 nonlocal 声明
        if self._pending_nonlocal:
            nonlocal_line = "nonlocal " + ", ".join(sorted(self._pending_nonlocal))
            self.output_lines.insert(
                def_line_index + 1,
                self._get_indent(self.indent_level + 1) + nonlocal_line,
            )
        self._pending_nonlocal = saved_pending
        self._function_locals_stack.pop()
        self._exit_function_block_boundary(saved_block_scopes)
        self._in_function = old_in_function
        self._in_async_function = old_in_async_function
        self._current_params = saved_params
        self._pop_local_scope(saved_locals)
        
        self._add_line("")
    
    def _generate_return_stmt(self, stmt: ReturnStmt):
        """生成返回语句

        模块级 return 在 Python 中非法，仅在函数/段落内部生成 return。
        否则将返回值作为裸表达式输出（用于 REPL 或模块级执行）。
        """
        if self._in_function:
            if stmt.value:
                value = self._generate_expr(stmt.value)
                self._add_line(f"return {value}")
            else:
                self._add_line("return")
        else:
            # 模块级：将返回值作为表达式输出，不生成 return
            if stmt.value:
                value = self._generate_expr(stmt.value)
                self._add_line(f"print({value})")
            else:
                self._add_line("pass")
    
    def _generate_catch_clause(self, catch_type, catch_var, catch_body):
        """生成单个except块"""
        # L-016：`捕获 全部` → except BaseException（可接住 asyncio.CancelledError）。
        # 三种写法等价：
        #   `捕获:`            —— 裸捕获，catch_type/catch_var 均 None；
        #   `捕获 全部:`        —— parser 把「全部」当变量名放进 catch_var（全 非大写）；
        #   `捕获 全部 为 变量:` —— parser 把「全部」当类型名放进 catch_type，变量单独绑定。
        # 裸 `捕获:` 映射 BaseException——与 Python 裸 `except:` 语义一致，
        # 也即 test_L016 的验收语义（接住 CancelledError，接住==真）。
        is_all = (catch_type == '全部') or (catch_type is None and (catch_var is None or catch_var == '全部'))
        # 绑定形式⑥：异常绑定 `捕获 X 为 变量`。变量在 except 体内是局部名，
        # 必须遮蔽同名内置（否则 `捕获 值错误 为 映射` 后引用 映射 会变成 map()）。
        # `捕获 全部:` 的「全部」是类型标记而非变量名，不登记局部名。
        if not (is_all and catch_type is None):
            self._bind_local(catch_var)
        if is_all:
            if catch_type == '全部' and catch_var:
                self._add_line(f"except BaseException as {self._sanitize_name(catch_var)}:")
            else:
                self._add_line("except BaseException:")
        elif catch_type == '外部错误':
            # FFI 外部错误处理
            if catch_var:
                self._add_line(f"except (ctypes.ArgumentError, OSError, RuntimeError) as {self._sanitize_name(catch_var)}:")
            else:
                self._add_line("except (ctypes.ArgumentError, OSError, RuntimeError):")
        elif catch_type and catch_var:
            # 捕获指定类型 + 变量：except 值错误 as 错误:
            # 支持多类型捕获：(Type1, Type2) 格式
            ct = self._resolve_exception_type(catch_type)
            if ',' in ct:
                ct = f"({ct})"
            self._add_line(f"except {ct} as {self._sanitize_name(catch_var)}:")
        elif catch_type:
            # 捕获指定类型无变量：except 值错误:
            ct = self._resolve_exception_type(catch_type)
            if ',' in ct:
                ct = f"({ct})"
            self._add_line(f"except {ct}:")
        elif catch_var:
            # 无类型有变量（向后兼容）：except Exception as 错误:
            self._add_line(f"except Exception as {self._sanitize_name(catch_var)}:")
        else:
            # 无类型无变量：except Exception:
            self._add_line("except Exception:")
        
        self.indent_level += 1
        self._push_block_scope()
        if catch_body:
            for s in catch_body:
                self._generate_statement(s)
        else:
            self._add_line("pass")
        self._pop_block_scope()
        self.indent_level -= 1

    def _resolve_exception_type(self, type_name: str) -> str:
        """将光明异常类型名解析为Python异常类型名"""
        # 检查是否在异常名映射中
        if type_name in self.exception_name_map:
            return self.exception_name_map[type_name]
        # 检查是否已经是Python内置异常名
        import builtins
        if hasattr(builtins, type_name):
            return type_name
        return type_name

    def _generate_try_stmt(self, stmt: TryStmt):
        """生成异常捕获语句"""
        # try块
        self._add_line("try:")
        self.indent_level += 1
        self._push_block_scope()
        if stmt.try_body:
            for s in stmt.try_body:
                self._generate_statement(s)
        else:
            self._add_line("pass")
        self._pop_block_scope()
        self.indent_level -= 1
        
        # 优先使用 catch_clauses 列表（支持多捕获块）
        if stmt.catch_clauses:
            for clause in stmt.catch_clauses:
                if isinstance(clause, CatchClause):
                    self._generate_catch_clause(clause.catch_type, clause.catch_var, clause.catch_body)
                elif isinstance(clause, tuple) and len(clause) == 3:
                    ct, cv, cb = clause
                    self._generate_catch_clause(ct, cv, cb)
        elif stmt.catch_body:
            # 向后兼容：使用旧的单捕获块字段
            self._generate_catch_clause(stmt.catch_type, stmt.catch_var, stmt.catch_body)
        else:
            # 有尝试块但没有捕获块（无 `捕`）。
            # LH-10（光明P0）：不能无条件生成 `except Exception: pass`——那会把
            # 异常静默吞掉（假绿制造机：程序不崩但结果错了，报错还指向别处）。
            # 正确语义：无 `捕` 时异常应向外传播，由外层 `捕` 接收。
            # 当存在 `最终`（且无 `否则`）时，不输出任何 except，生成纯
            # try/finally（Python 的 finally 不拦截异常，天然向外传播）；
            # 其余组合（无 `最终`——try 需 except 才合法；或存在 `否则`——else
            # 子句语法上依赖 except）保留占位 `except Exception: pass`，以维持
            # 既有行为与合法生成代码。
            if not (stmt.finally_body and not stmt.else_body):
                self._add_line("except Exception:")
                self.indent_level += 1
                self._add_line("pass")
                self.indent_level -= 1
        
        # finally块
        if stmt.finally_body:
            self._add_line("finally:")
            self.indent_level += 1
            self._push_block_scope()
            for s in stmt.finally_body:
                self._generate_statement(s)
            self._pop_block_scope()
            self.indent_level -= 1
        
        # else块（try块没有异常时执行）
        if stmt.else_body:
            self._add_line("else:")
            self.indent_level += 1
            self._push_block_scope()
            for s in stmt.else_body:
                self._generate_statement(s)
            self._pop_block_scope()
            self.indent_level -= 1
    
    def _generate_throw_stmt(self, stmt: ThrowStmt):
        """生成抛出异常语句"""
        if stmt.value is None:
            # 裸抛出：重新抛出当前异常
            self._add_line("raise")
            return
        # 检查是否抛出已知中文异常名（如 迭代停止 → StopIteration）
        if isinstance(stmt.value, Identifier) and stmt.value.name in self.exception_name_map:
            py_exc_name = self.exception_name_map[stmt.value.name]
            from_part = ""
            if stmt.from_expr:
                from_val = self._generate_expr(stmt.from_expr)
                from_part = f" from {from_val}"
            self._add_line(f"raise {py_exc_name}(){from_part}")
            return
        # 检查是否抛出带参数的中文异常名（如 运行时错误("消息")）
        if isinstance(stmt.value, ParagraphCall) and stmt.value.name in self.exception_name_map:
            py_exc_name = self.exception_name_map[stmt.value.name]
            args = []
            for arg in stmt.value.args:
                args.append(self._generate_expr(arg))
            args_str = ', '.join(args)
            from_part = ""
            if stmt.from_expr:
                from_val = self._generate_expr(stmt.from_expr)
                from_part = f" from {from_val}"
            self._add_line(f"raise {py_exc_name}({args_str}){from_part}")
            return
        # 检查是否 `抛出 新建 异常("消息")` —— 新建 解析成 ClassInstantiation，
        # 走通用尾巴会发出 `_light_exc = 异常("消息")`，而 异常 这个中文名在产物里
        # 根本没有绑定，运行到此处必 NameError（且是运行期才炸，编译期全绿）。
        if isinstance(stmt.value, ClassInstantiation) and stmt.value.class_name in self.exception_name_map:
            py_exc_name = self.exception_name_map[stmt.value.class_name]
            args = []
            for arg in stmt.value.args:
                args.append(self._generate_expr(arg))
            args_str = ', '.join(args)
            from_part = ""
            if stmt.from_expr:
                from_val = self._generate_expr(stmt.from_expr)
                from_part = f" from {from_val}"
            self._add_line(f"raise {py_exc_name}({args_str}){from_part}")
            return
        value = self._generate_expr(stmt.value)
        # 确保抛出的是合法异常对象（Python 3 不允许 raise 字符串）
        from_part = ""
        if stmt.from_expr:
            from_val = self._generate_expr(stmt.from_expr)
            from_part = f" from {from_val}"
        self._add_line(f"_light_exc = {value}")
        self._add_line(f"raise _light_exc if isinstance(_light_exc, BaseException) else Exception(_light_exc){from_part}")

    def _generate_defer_stmt(self, stmt: DeferStatement):
        """生成推迟语句（B5：defer）

        语义：推迟体在作用域退出时执行（FILO 栈序）。
        实现：把推迟体注册到当前作用域的 _light_defers 列表，
        在段落作用域退出时由 try/finally 反序执行。
        """
        defer_id = self._defer_counter
        self._defer_counter += 1
        func_name = f"_light_defer_{defer_id}"

        # 先生成 defer 体函数定义
        self._add_line(f"def {func_name}():")
        self.indent_level += 1
        if stmt.body:
            for s in stmt.body:
                self._generate_statement(s)
        else:
            self._add_line("pass")
        self.indent_level -= 1

        # 注册到延迟执行列表
        self._add_line(f"_light_defers.append({func_name})")

    
    def _generate_assert_stmt(self, stmt: AssertStmt):
        """生成断言语句
        
        语法：断言 <条件>，<可选消息>。
        生成：assert <条件>, <消息>
        L-037：`断言(条件, 标签)` 括号写法被 parser 解析成
        AssertStmt(condition=TupleLiteral(条件, 标签), message=None)——若直接发射
        会得到 `assert (条件, 标签)`（非空元组恒真，断言静默 no-op，测试判据全废）。
        这里把「两元素元组条件」拆回 条件 + 消息，逗号置于括号外（标准 assert 语法）。
        """
        cond = stmt.condition
        msg = stmt.message
        if (msg is None and isinstance(cond, TupleLiteral)
                and cond.elements and len(cond.elements) == 2):
            msg = cond.elements[1]
            cond = cond.elements[0]
        cond_code = self._generate_expr(cond)
        if msg is not None:
            msg_code = self._generate_expr(msg)
            self._add_line(f"assert {cond_code}, {msg_code}")
        else:
            self._add_line(f"assert {cond_code}")
    
    def _generate_self_assignment(self, stmt):
        """生成self赋值语句"""
        attr_name = self._sanitize_name(stmt.attr_name)
        value = self._generate_expr(stmt.value)
        self._add_line(f"self.{attr_name} = {value}")
    
    def _generate_compound_assignment(self, stmt):
        """生成复合赋值语句：甲 加上 1 → 甲 += 1"""
        # R72-A（L-172）：目标命中块级作用域 → 写 mangled 名
        # （`令 计数 为 0` 后 `计数 加为 1` 必须落在块级变量上）。
        target = self._resolve_block_scope_name(stmt.target) or self._sanitize_name(stmt.target)
        # 运算符映射
        py_ops = {
            '加': '+=',
            '减': '-=',
            '乘': '*=',
            '除': '/=',
            '除以': '/=',
            '整除': '//=',  # 整数除法复合赋值
            '模': '%=',
            '幂': '**=',
            # G-08 位运算复合赋值（R73-A）：位与/位或/位异或/左移/右移
            '位与': '&=',
            '位或': '|=',
            '位异或': '^=',
            '左移': '<<=',
            '右移': '>>=',
        }
        # 「除/除以」复合赋值：统一 Python 真除语义（与原生腿 fdiv 一致）。
        # 注意：「整除//=」保留 Python floor 语义不走这里。
        if stmt.operator in ('除', '除以', '/', '/='):
            value = self._generate_expr(stmt.value)
            self._add_line(f"{target} = _light_trunc_div({target}, {value})")
            return
        py_op = py_ops.get(stmt.operator, '+=')
        value = self._generate_expr(stmt.value)
        self._add_line(f"{target} {py_op} {value}")

    def _generate_indexed_compound_assignment(self, stmt):
        """生成索引复合赋值语句：甲[丁] 加上 1 → 甲[丁] += 1"""
        # R72-A（L-172）：下标容器名命中块级作用域 → 写 mangled 名
        target = self._resolve_block_scope_name(stmt.target) or self._sanitize_name(stmt.target)
        index = self._generate_expr(stmt.index)
        py_ops = {
            '加': '+=',
            '减': '-=',
            '乘': '*=',
            '除': '/=',
            '除以': '/=',
            '整除': '//=',  # 整数除法复合赋值
            '模': '%=',
            '幂': '**=',
            # G-08 位运算复合赋值（R73-A）：位与/位或/位异或/左移/右移
            '位与': '&=',
            '位或': '|=',
            '位异或': '^=',
            '左移': '<<=',
            '右移': '>>=',
        }
        # 同 _generate_compound_assignment：除法复合赋值走 Python 真除语义。注意：「整除//=」保留 Python floor 不走这里。
        if stmt.operator in ('除', '除以', '/', '/='):
            value = self._generate_expr(stmt.value)
            self._add_line(f"{target}[{index}] = _light_trunc_div({target}[{index}], {value})")
            return
        py_op = py_ops.get(stmt.operator, '+=')
        value = self._generate_expr(stmt.value)
        self._add_line(f"{target}[{index}] {py_op} {value}")

    def _try_emit_container_index_write(self, target, value) -> bool:
        """L-255 / L-260：容器 hop 为属性的下标/切片写，走与读侧对称的 helper 落写。

        `X.Y[下标] 为 值` → `_light_index_set(X, 'Y', 下标, 值)`
        `X.Y[起:止:步] 为 值` → `_light_slice_set(X, 'Y', 起, 止, 步, 值)`

        容器（X.Y）与读侧同一把 `_light_attr_get`（dict → 键访问、
        类实例 → 原生属性），末跳在容器上做原生下标/切片赋值——
        dict / list / 类实例三种容器行为一致。绝不能再发裸 `X.Y[0] = 值`
        （dict 上 AttributeError: 'dict' object has no attribute 'Y'）。
        切片界与读侧 L-080 同一把 `切片下标检查`（非整数给出明确中文错误）。
        命中并发射返回 True；非该形状返回 False，调用方走原路径（产物不变）。
        """
        if not (isinstance(target, IndexAccess) and isinstance(target.obj, MemberAccess)
                and not target.obj.is_method_call):
            return False
        obj_code = self._generate_expr(target.obj.obj)
        member_repr = repr(target.obj.member)
        value_code = self._generate_expr(value)
        if isinstance(target.index, SliceExpr):
            s = target.index
            parts = []
            for bound in (s.start, s.stop, s.step):
                if bound is None:
                    parts.append('None')
                else:
                    # 切片下标必须是整数（与读侧 L-080 同一把检查）
                    parts.append('_light_builtin.切片下标检查(%s)'
                                 % self._generate_expr(bound))
            self._add_line(
                f"_light_slice_set({obj_code}, {member_repr}, "
                f"{parts[0]}, {parts[1]}, {parts[2]}, {value_code})"
            )
        else:
            index_code = self._generate_expr(target.index)
            self._add_line(
                f"_light_index_set({obj_code}, {member_repr}, {index_code}, {value_code})"
            )
        return True

    def _generate_indexed_assignment(self, stmt):
        """生成索引赋值语句：甲[丁] = 值 或 甲[i][j] = 值 或 甲[i:j] = 值"""
        # L-255 / L-260：容器 hop 为属性（X.Y[...]）时走与读侧对称的 helper 落写
        # （_light_index_set / _light_slice_set）；裸名/键下标（甲[丁]、包["键"]）
        # 走原有原生形态，产物逐字不变。
        if self._try_emit_container_index_write(stmt.target, stmt.value):
            return
        if isinstance(stmt.target, ASTNode):
            target = self._generate_expr(stmt.target)
        else:
            # R72-A（L-172）：下标容器名命中块级作用域 → 写 mangled 名
            target = self._resolve_block_scope_name(stmt.target) or self._sanitize_name(stmt.target)
        value = self._generate_expr(stmt.value)
        # 多重索引时 index=None，target 已经是 IndexAccess 节点
        if stmt.index is not None:
            index = self._generate_expr(stmt.index)
            self._add_line(f"{target}[{index}] = {value}")
        else:
            self._add_line(f"{target} = {value}")

    def _register_generic_params(self, params) -> List[str]:
        """A2-4：登记泛型参数名，返回 sanitize 后的有序去重列表。

        登记的作用是让 generate() 在文件头补出 `T = TypeVar('T')`。三处调用点：
        类定义（`类 栈[T]：`）、段落定义（`段落 首个[T] 接收 表：`）、
        类型别名（`类型 表对[T] = 列表。`）。参数名在光明里是中文/单字母标识符，
        `_sanitize_name` 只挡「数字开头」，其它原样保留。
        """
        if not params:
            return []
        names = []
        for p in params:
            if not isinstance(p, str) or not p.strip():
                continue
            name = self._sanitize_name(p.strip())
            if name not in names:
                names.append(name)
            if name not in self._generic_params:
                self._generic_params.append(name)
        return names

    def _generate_type_alias(self, stmt):
        """A2-4：生成类型别名。

        改动前这个节点在 `_generate_statement` 里没有分支，直接落到链尾
        `raise CodeGenError("未知语句类型")`——`类型 数表 = 列表。` 一行就让整个
        文件编不出来（实测 run/compile 都是 rc=1）。它不是静默错编，是硬失败，
        但同样意味着「解析得了、发射不出」。

        发射形态：
        - 无泛型参数：`数表 = list`
        - 有泛型参数：`表对 = list[T]`（TypeVar 由 generate() 补在头部）

        泛型别名下标写在目标类型上而不是丢掉：丢掉就成了静默降级
        （`表对[整数]` 与 `表对` 编出同一个东西）。目标类型不可下标时
        Python 在导入期就 TypeError，属于「炸得响」而非静默错。
        """
        name = self._sanitize_name(stmt.name)
        target = self._map_type(stmt.target_type) or 'object'
        generic = self._register_generic_params(getattr(stmt, 'generic_params', None))
        if generic:
            self._add_line(f"{name} = {target}[{', '.join(generic)}]")
        else:
            self._add_line(f"{name} = {target}")

    def _generate_class_definition(self, stmt):
        """生成类定义"""
        from ast_nodes_v3 import EnumDefinition, RecordDefinition
        is_record = isinstance(stmt, RecordDefinition)
        is_enum = isinstance(stmt, EnumDefinition)
        if is_record:
            self._needs_dataclass = True
        if is_enum:
            self._needs_enum = True
        class_name = self._sanitize_name(stmt.name)

        # LH-30：属性与方法同名会静默覆盖，编译期点出来（只告警，不改产物）
        try:
            self._warn_method_attr_collision(stmt)
        except Exception:
            pass

        # 检查是否有抽象方法
        has_abstract = False
        if hasattr(stmt, 'methods') and stmt.methods:
            for method in stmt.methods:
                if getattr(method, 'is_abstract', False):
                    has_abstract = True
                    break

        # 类定义行（包含父类和实现的接口）
        all_bases = list(stmt.base_classes) + list(getattr(stmt, 'interfaces', []) or [])
        if is_enum:
            # R76-B（G-14）：一等枚举固定以 enum.Enum 为基类。语法层不接受用户写
            # 基类，这里直接覆盖，避免未定义形态（`枚举 X 继承 Y`）被静默放行。
            all_bases = ['enum.Enum']
        if has_abstract:
            self._needs_abc = True
            if 'ABC' not in all_bases:
                all_bases.insert(0, 'ABC')
        # A2-4：泛型参数发射。`类 栈[T]：` 以前编成 `class 栈:`——parser 存了
        # generic_params（parser_stmt.py:4393），发射侧一个字都不看，泛型在产物里
        # 静默消失。这里补 `Generic[T]` 基类；TypeVar 定义由 generate() 统一补在头部。
        # 位置放在 all_bases 末尾：Python 要求 Generic 在 MRO 里可以在任意位置，但
        # 放最后能保证用户写的父类顺序不被改（继承语义不变）。
        generic_bases = self._register_generic_params(getattr(stmt, 'generic_params', None))
        if generic_bases:
            all_bases.append(f"Generic[{', '.join(generic_bases)}]")
        if is_record:
            self._add_line("@dataclasses.dataclass(unsafe_hash=True)")
        if all_bases:
            # Generic[...] 已经是完整表达式，不能再过 _sanitize_name（它只处理裸名）
            # R57 任务1b：类继承基类名走 _resolve_exception_type，把光明异常名
            # （如 错误→Exception）映射成 Python 异常。此前只 _sanitize_name，
            # `类 X 继承 错误:` 编译成 `class X(错误):`，纯光明 stdlib 经
            # _light_import_hook 编译加载时运行期 NameError（phase9 16 条）。
            bases = ', '.join(
                b if (b.startswith('Generic[') or b == 'enum.Enum')
                else self._resolve_exception_type(self._sanitize_name(b))
                for b in all_bases)
            self._add_line(f"class {class_name}({bases}):")
        else:
            self._add_line(f"class {class_name}:")

        self.indent_level += 1

        # R76-B（G-14）：一等枚举成员。`enum.auto()` 按声明序自动编号（1,2,3…），
        # 于是 Python 原生 Enum 的四件套在产物里天然成立：
        #   构造 `颜色(1)` 按值反查 / 取值 `颜色.红` / 相等（同一性）/ 哈希。
        # 成员发射后立即收尾——枚举没有属性/方法槽，不必走后面的类体逻辑。
        if is_enum:
            for _member in (stmt.members or []):
                self._add_line(f"{self._sanitize_name(_member)} = enum.auto()")
            self.indent_level -= 1
            return

        # A2-5 嵌套类：`类 外：` 体内的 `类 内：` 发射成 Python 的嵌套类。
        #
        # 放在类体最前面（静态字段与方法之前）有两个理由：
        # ① 类体是**顺序执行**的，静态字段若引用内层类（`设 默认 为 内()。`）
        #    就要求内层已经绑定；
        # ② 递归调用会覆写 self._class_attr_names / _class_method_names 这两个
        #    「当前类」状态，而外层这两组名字在下面才收集——顺序放对就不用存档还原。
        nested_classes = list(getattr(stmt, 'nested_classes', None) or [])
        for nested in nested_classes:
            self._generate_class_definition(nested)
            self._add_line("")


        static_attrs = []
        instance_attrs = []
        if hasattr(stmt, 'attributes') and stmt.attributes:
            for attr in stmt.attributes:
                if getattr(attr, 'is_static', False):
                    static_attrs.append(attr)
                else:
                    instance_attrs.append(attr)

        # 收集类属性名（用于方法内自动添加 self. 前缀）
        self._class_attr_names = set()
        for attr in instance_attrs:
            self._class_attr_names.add(self._sanitize_name(attr.name))
        for attr in static_attrs:
            self._class_attr_names.add(self._sanitize_name(attr.name))
        # R60 任务1：沿继承链并入基类属性名。`己X` 读取位展开（_resolve_identifier_name）
        # 判据是「剩余部分 ∈ _class_attr_names」——子类方法里引用**基类声明**的属性
        # （examples/class_complete.light：狗/猫 的方法读 `己名称`，名称 声明在 动物）
        # 此前不展开 → 运行期 NameError。基类按生成顺序登记于 _class_attr_registry，
        # 前向引用的基类（尚未生成）自然查不到，与修复前行为一致（不更差）。
        for _base in (list(getattr(stmt, 'base_classes', None) or [])
                      + list(getattr(stmt, 'superclasses', None) or [])):
            _base_name = _base if isinstance(_base, str) else getattr(_base, 'name', None)
            if not _base_name or _base_name == getattr(stmt, 'name', None):
                continue
            self._class_attr_names.update(
                self._class_attr_registry.get(self._sanitize_name(_base_name), set()))
        # 登记（含继承链并入后的全集，供再派生类使用）
        if getattr(stmt, 'name', None):
            self._class_attr_registry[self._sanitize_name(stmt.name)] = set(self._class_attr_names)

        # 收集类方法名
        self._class_method_names = set()
        if hasattr(stmt, 'methods') and stmt.methods:
            for method in stmt.methods:
                method_name = method.name if hasattr(method, 'name') else ''
                self._class_method_names.add(method_name)

        # 检查是否有用户定义的构造函数
        has_constructor = False
        ctor_method = None
        if hasattr(stmt, 'methods') and stmt.methods:
            for method in stmt.methods:
                method_name = method.name if hasattr(method, 'name') else ''
                is_ctor = getattr(method, 'is_constructor', False) or method_name in self._CTOR_NAMES
                if is_ctor or method_name == '__init__':
                    has_constructor = True
                    ctor_method = method
                    break

        # 生成类级字段（类体内的 `设 名[: 类型] [= 值]`，见
        # src/parser_stmt.py:3526-3558 —— 它给 AttributeDeclaration 带上了
        # type_annotation，is_static=True）。
        #
        # 三形态必须分开发射，混一起就是单 B 那两处缺陷：
        #   ① `设 总数: 数 = 0`  -> `总数: float = 0`
        #      注解**不能丢**。丢了以后类型检查/IDE/文档全瞎，且与模块级
        #      `设 总数: 数 = 0`（走 _generate_var_decl:1120-1123，一直正确发
        #      `总数: float = 0`）行为分叉——同一条语法两个产物。
        #   ② `设 姓名: 串`（无初值）-> `姓名: str`（**纯注解**）
        #      规范依据 docs/L2_文言体语法规范_v4.0.md:599-600 / :622-623。
        #      绝不能补 `= None`：那会真的创建一个类属性，语义从「声明字段类型」
        #      变成「所有实例共享一个默认值」。对可变类型是经典坑（一个实例
        #      改了字典，全类都变），对 examples/L2_wenyan/学生模块.light:24
        #      的 `设 成绩: 典` + 构造里 `自之成绩 = {}` 则是「类属性 None +
        #      实例属性 dict」两套并存的语义混乱。纯注解不产生类属性，实例
        #      属性行为完全由 __init__ 决定，问题自然消失。
        #   ③ 既无注解又无初值 -> 保持 `名 = None`
        #      没有注解可发，又不能什么都不发（字段声明会整个消失），
        #      沿用旧行为不动，避免无谓回归。
        #
        # 类型映射走 _map_type（不是 _sanitize_type_name）：与 VarDecl 同一条
        # 通路，泛型 `列表<整数>` / `可选<整数>` 才能一致地映成 list[int] /
        # Optional[int]。两处用不同映射表迟早再分叉一次。
        for attr in static_attrs:
            attr_name = self._sanitize_name(attr.name)
            light_type = getattr(attr, 'type_annotation', None)
            annotation = f": {self._map_type(light_type)}" if light_type else ''
            if attr.default_value:
                default = self._generate_expr(attr.default_value)
                self._add_line(f"{attr_name}{annotation} = {default}")
            elif annotation:
                self._add_line(f"{attr_name}{annotation}")
            else:
                self._add_line(f"{attr_name} = None")

        # R73-C 记录类型字段生成：发射为带 typing.Any 注解的类属性
        if is_record and hasattr(stmt, 'fields') and stmt.fields:
            from ast_nodes_v3 import Identifier as _RecIdent
            for field_name, default_value in stmt.fields:
                fn = self._sanitize_name(field_name)
                if default_value is not None:
                    if isinstance(default_value, _RecIdent) and default_value.name in ('空', '无'):
                        dv = 'None'
                    elif isinstance(default_value, _RecIdent) and default_value.name == '真':
                        dv = 'True'
                    elif isinstance(default_value, _RecIdent) and default_value.name == '假':
                        dv = 'False'
                    else:
                        dv = self._generate_expr(default_value)
                    self._add_line(f"{fn}: typing.Any = {dv}")
                else:
                    self._add_line(f"{fn}: typing.Any = None")
            # 记录类型由 dataclass 自动生成 __init__，跳过手动生成
            has_constructor = True

        # 如果没有用户构造函数但有实例属性，自动生成 __init__
        if instance_attrs and not has_constructor:
            self._add_line("def __init__(self):")
            self.indent_level += 1
            for attr in instance_attrs:
                attr_name = self._sanitize_name(attr.name)
                # A6：`属性 次数：整数 为 0。` 的类型标注落成注解式赋值，
                # 不然声明出来的类型在产物里彻底消失。
                type_ann = getattr(attr, 'type_annotation', None)
                annotation = f": {self._map_type(type_ann)}" if type_ann else ''
                if attr.default_value:
                    default = self._generate_expr(attr.default_value)
                    self._add_line(f"self.{attr_name}{annotation} = {default}")
                else:
                    self._add_line(f"self.{attr_name}{annotation} = None")
            self.indent_level -= 1

        # 生成方法
        if hasattr(stmt, 'methods') and stmt.methods:
            for method in stmt.methods:
                method_name = method.name if hasattr(method, 'name') else ''
                is_ctor = getattr(method, 'is_constructor', False) or method_name in self._CTOR_NAMES
                if is_ctor and instance_attrs:
                    self._generate_method(method, instance_attrs)
                else:
                    self._generate_method(method)

        # 如果类体为空，添加 pass
        if (not static_attrs and not instance_attrs and not nested_classes
                and not (hasattr(stmt, 'methods') and stmt.methods)):
            self._add_line("pass")

        # 清理类属性追踪
        self._class_attr_names = set()
        self._class_method_names = set()

        self.indent_level -= 1
        self._add_line("")
    
    def _generate_interface_definition(self, stmt: InterfaceDefinition):
        """生成接口定义"""
        self._needs_abc = True
        class_name = self._sanitize_name(stmt.name)
        
        # 基类
        bases = ['ABC']
        for sup in stmt.super_interfaces:
            bases.append(self._sanitize_name(sup))
        bases_str = ', '.join(bases)
        
        self._add_line(f"class {class_name}({bases_str}):")
        self.indent_level += 1



        # 生成抽象方法
        for method in stmt.methods:
            self._generate_abstract_method(method)
        
        # 如果没有方法，添加 pass
        if not stmt.methods:
            self._add_line("pass")
        
        self.indent_level -= 1
        self._add_line("")
    
    def _generate_abstract_method(self, method: MethodSignature):
        """生成协议方法。

        无方法体 → 抽象方法（@abstractmethod + pass）；
        有方法体 → 默认实现（普通方法，实现类可直接继承或覆写）。
        """
        method_name = self._sanitize_name(method.name)

        # 参数列表
        # 与 _generate_method 同一口径：self 已在上一行无条件注入，源码里**显式
        # 写出**的 自/己 形参必须吃掉。接口签名恰恰是最常写 `自` 的地方——
        # docs/L2_文言体语法规范_v4.0.md:590-591 的示范签名就是 `段 打印(自) -> 空`，
        # 不过滤会发射 `def 打印(self, 自)`：实现类按零参调用即 TypeError，
        # 按一参调用又和 `己/自 → self` 的方法体写法对不上。
        params = ['self']
        for param in method.parameters:
            if self._is_self_param(param.name):
                continue
            params.append(self._sanitize_name(param.name))
        params_str = ', '.join(params)

        has_body = bool(getattr(method, 'body', None))
        if not has_body:
            self._needs_abc = True
            self._add_line("@abstractmethod")

        if method.return_type:
            # 必须走 _map_type 做光明→Python 类型映射，
            # 直接用 _sanitize_name 会把「整数」原样写进注解导致 NameError。
            ret_type = self._map_type(method.return_type)
            self._add_line(f"def {method_name}({params_str}) -> {ret_type}:")
        else:
            self._add_line(f"def {method_name}({params_str}):")

        self.indent_level += 1
        if has_body:
            emitted = len(self.output_lines)
            # 必须置位 _in_function，否则方法体里的「返回」会被当成模块级语句
            # 降级成 print(...)，默认实现将永远返回 None。
            prev_in_function = self._in_function
            self._in_function = True
            try:
                for stmt in method.body:
                    self._generate_statement(stmt)
            finally:
                self._in_function = prev_in_function
            # 方法体可能全是注释等不产出代码的节点，兜底补 pass
            if len(self.output_lines) == emitted:
                self._add_line("pass")
        else:
            self._add_line("pass")
        self.indent_level -= 1
    
    def _generate_match_stmt(self, stmt: MatchStmt):
        """生成模式匹配语句
        
        转换为 Python 3.10+ 的 match/case 语句，
        如果不支持则降级为 if/elif/else 链
        """
        subject = self._generate_expr(stmt.subject)
        self._add_line(f"match {subject}:")
        
        self.indent_level += 1
        for case in stmt.cases:
            self._generate_match_case(case)
        self.indent_level -= 1
        self._add_line("")
    
    def _generate_match_case(self, case: MatchCase):
        """生成匹配分支"""
        pattern = self._generate_match_pattern(case.pattern)
        
        guard_str = ""
        if case.guard:
            guard_str = f" if {self._generate_expr(case.guard)}"
        
        self._add_line(f"case {pattern}{guard_str}:")
        
        self.indent_level += 1
        if case.body:
            for stmt in case.body:
                self._generate_statement(stmt)
        else:
            self._add_line("pass")
        self.indent_level -= 1
    
    _TYPE_NAME_MAP = {
        '整数': 'int', '整数型': 'int', '整型': 'int',
        '小数': 'float', '浮数': 'float', '浮点数': 'float', '浮点': 'float',
        '文本': 'str', '串': 'str', '字符串': 'str',
        '列表': 'list', '列': 'list', '数组': 'list',
        '字典': 'dict', '典': 'dict', '词典': 'dict', '映射': 'dict',
        '集合': 'set', '集': 'set',
        '布尔': 'bool', '布尔值': 'bool',
        '空': 'None', '空值': 'None',
        '任意': 'object', '任意类型': 'object',
    }

    def _sanitize_type_name(self, name: str) -> str:
        """将光明类型名转换为Python类型名"""
        return self._TYPE_NAME_MAP.get(name, self._sanitize_name(name))

    # v7 单 27：match 类模式里的「泛称类型」——Python 侧没有单一对应类，须发 or-pattern。
    # 只映成 int 会让 `例 数：` 漏掉浮点。不放进 _TYPE_NAME_MAP 是因为那张表是 str→str，
    # 还被 isinstance 一路复用，塞联合会污染其它消费方。
    _MATCH_UNION_TYPE_MAP = {
        '数': ('int', 'float'),
        '数字': ('int', 'float'),
    }

    def _generate_match_pattern(self, pattern: MatchPattern) -> str:
        """生成匹配模式"""
        if pattern.kind == 'wildcard':
            return '_'
        elif pattern.kind == 'number':
            return str(pattern.value)
        elif pattern.kind == 'string':
            escaped = pattern.value.replace('\\', '\\\\').replace('"', '\\"')
            return f'"{escaped}"'
        elif pattern.kind == 'bool':
            return 'True' if pattern.value else 'False'
        elif pattern.kind == 'null':
            return 'None'
        elif pattern.kind == 'variable':
            return self._sanitize_name(pattern.binding)
        elif pattern.kind == 'list':
            elements = [self._generate_match_pattern(e) for e in pattern.elements]
            return f"[{', '.join(elements)}]"
        elif pattern.kind == 'tuple':
            inner = [self._generate_match_pattern(e) for e in pattern.elements]
            if not inner:
                return "()"
            if len(inner) == 1:
                # 单元素：带尾逗号 `(甲,)` 匹配单元素元组；否则 `(甲)` 等价分组捕获
                suffix = "," if getattr(pattern, 'trailing_comma', False) else ""
                return f"({inner[0]}{suffix})"
            return f"({', '.join(inner)})"
        elif pattern.kind == 'dict':
            items = [f"{k}: {self._generate_match_pattern(v)}"
                     for k, v in zip(pattern.keys, pattern.elements)]
            return "{" + ", ".join(items) + "}"
        elif pattern.kind == 'rest':
            # `*余`：余项模式（case [首, *余]）
            return f"*{self._generate_match_pattern(pattern.elements[0])}"
        elif pattern.kind == 'type_check':
            union = self._MATCH_UNION_TYPE_MAP.get(pattern.type_name)
            if union:
                cls_pat = ' | '.join(f"{t}()" for t in union)
            else:
                cls_pat = f"{self._sanitize_type_name(pattern.type_name)}()"
            # v7 单 27：无绑定的裸类型模式（`例 整数：`）不能发 `int() as `——
            # `as` 后必须有名字，否则产物是非法 Python。
            if not pattern.binding:
                return cls_pat
            return f"{cls_pat} as {self._sanitize_name(pattern.binding)}"
        return '_'

    def _generate_with_stmt(self, stmt: WithStmt):
        """生成上下文管理语句"""
        prefix = "async " if getattr(stmt, 'is_async', False) else ""
        
        # 检查是否有多个上下文管理器
        items = getattr(stmt, 'items', None)
        if items and len(items) > 1:
            # 多个上下文管理器
            parts = []
            for expr, var in items:
                expr_str = self._generate_expr(expr)
                # 文件操作替换
                expr_str = expr_str.replace('_light_builtin.读取文件', 'open').replace('读取文件', 'open')
                expr_str = expr_str.replace('_light_builtin.写入文件', 'open').replace('写入文件', 'open')
                if var:
                    var_name = self._sanitize_name(var)
                    # 绑定形式④：`使用 … 为 变量`（多上下文管理器形式）
                    self._bind_local(var)
                    parts.append(f"{expr_str} as {var_name}")
                else:
                    parts.append(expr_str)
            context_str = ', '.join(parts)
            self._add_line(f"{prefix}with {context_str}:")
        else:
            context_expr = self._generate_expr(stmt.context_expr)
            # 在 with 语句中，读取文件(...) 应替换为 open(...)
            context_expr = context_expr.replace('_light_builtin.读取文件', 'open').replace('读取文件', 'open')
            # 写入文件(...) 也应替换为 open(..., 'w')
            context_expr = context_expr.replace('_light_builtin.写入文件', 'open').replace('写入文件', 'open')
            if stmt.variable:
                var_name = self._sanitize_name(stmt.variable)
                # 绑定形式④：`使用 … 为 变量`（单上下文管理器形式）
                self._bind_local(stmt.variable)
                self._add_line(f"{prefix}with {context_expr} as {var_name}:")
            else:
                self._add_line(f"{prefix}with {context_expr}:")
        self.indent_level += 1
        if stmt.body:
            for s in stmt.body:
                self._generate_statement(s)
        else:
            self._add_line("pass")
        self.indent_level -= 1

    def _generate_with_close_stmt(self, stmt: WithCloseStmt):
        """R129-D（M3）：生成 `与 表达式 为 变量: 块` 资源管理语法糖。

        desugar 成：设 变量 为 表达式; 尝试: 块 最终: 变量.关闭()。

        与 `使用`（Python 上下文管理器 __enter__/__exit__ 协议）不同，「与」走
        鸭子类型：要求被管理对象拥有 `关闭()` 方法（或 Python 内置的 close()）。
        finally 里优先调用 `关闭()`，若对象没有 `关闭()`（如内置文件对象只有
        close()）则回退到 close()——两种资源都能正确释放，且不改动既有的
        method_name_map（不影响 stdlib 里已定义 `段落 关闭()` 的中文类）。

        多个资源（`与 a 为 x, b 为 y:`）按"获取在外、释放在内"嵌套：
            x = a()
            try:
                y = b()
                try:
                    块
                finally:
                    y.关闭()/y.close()
            finally:
                x.关闭()/x.close()
        """
        items = stmt.items or []
        if not items:
            # 退化情形：直接平铺块体（理论上解析器已要求至少一个 为 绑定）
            self.indent_level += 1
            if stmt.body:
                for s in stmt.body:
                    self._generate_statement(s)
            else:
                self._add_line("pass")
            self.indent_level -= 1
            return
        self._gen_with_close_layer(items, stmt.body or [])

    def _gen_with_close_layer(self, items, body):
        """递归生成单层「设 变量 为 表达式; try: 内层 finally: 关闭()」。"""
        expr, var = items[0]
        var_name = self._sanitize_name(var)
        expr_str = self._generate_expr(expr)
        self._bind_local(var)

        # 资源获取（在 try 之外：获取失败则不进入 finally，避免对未获取资源调用 关闭）
        self._add_line(f"{var_name} = {expr_str}")
        self._add_line("try:")
        self.indent_level += 1
        if len(items) > 1:
            self._gen_with_close_layer(items[1:], body)
        else:
            if body:
                for s in body:
                    self._generate_statement(s)
            else:
                self._add_line("pass")
        self.indent_level -= 1

        # finally：释放资源（鸭子类型 关闭() 协议）
        self._add_line("finally:")
        self.indent_level += 1
        close_attr = f"_{var_name}__close"
        self._add_line(f"{close_attr} = getattr({var_name}, '关闭', None)")
        self._add_line(f"if {close_attr} is not None:")
        self.indent_level += 1
        self._add_line(f"{close_attr}()")
        self.indent_level -= 1
        self._add_line("else:")
        self.indent_level += 1
        self._add_line(f"{var_name}.close()")
        self.indent_level -= 1
        self.indent_level -= 1

    def _require_async_context(self, feature: str) -> None:
        """A1：只能写在 异步 段落 内部。

        修复前「等待 / 异步 作用域」出现在错误上下文会生成裸 `await`，
        在同步 段落 里是 Python `SyntaxError: 'await' outside async function`，
        在模块层是 `SyntaxError: 'await' outside function`——都报产物的错，
        用户看不懂自己该改哪里。改成编译期报错并分别指路：
          - 在同步 段落 中：提示把该 段落 改成「异步 段落」
          - 在模块层：提示用启动语句 `异步 运行 主()。`
        """
        if self._in_async_function:
            return
        if self._in_function:
            raise CodeGenError(
                f"「{feature}」只能写在 异步 段落 里面；"
                f"当前位于同步 段落，请把该 段落 改成「异步 段落」后再使用「{feature}」。",
                'RunAsyncStmt')
        raise CodeGenError(
            f"「{feature}」只能写在 异步 段落 里面；"
            f"要在顶层跑异步代码请用启动语句 `异步 运行 主()。`",
            'RunAsyncStmt')

    def _generate_async_scope(self, stmt: AsyncScope):
        """生成异步作用域（结构化并发，使用 asyncio.gather 实现）"""
        self._require_async_context('异步 作用域')
        if not stmt.tasks:

            self._add_line("pass")
            return
        
        # 生成任务表达式
        task_exprs = []
        for task in stmt.tasks:
            expr = self._generate_expr(task)
            task_exprs.append(expr)
        
        task_str = ', '.join(task_exprs)
        
        # 需要导入 asyncio
        self._needs_asyncio = True
        
        if stmt.result_vars:
            # 绑定形式⑤：异步作用域的结果变量也是解包目标
            self._bind_local(*stmt.result_vars)
            vars_str = ', '.join(self._sanitize_name(v) for v in stmt.result_vars)
            self._add_line(f"{vars_str} = await asyncio.gather({task_str})")
        else:
            self._add_line(f"await asyncio.gather({task_str})")

    def _generate_parallel_block(self, stmt: ParallelBlockStmt):
        """生成并行块（R99 路 B，LP-D-012：线程池结构化并发）

        并行:
          任务A 为 长任务A(参数)
          任务B 为 长任务B(参数)

        →
        with concurrent.futures.ThreadPoolExecutor() as _light_pool_N:
            _light_fut_N_0 = _light_pool_N.submit(lambda: 长任务A(参数))
            _light_fut_N_1 = _light_pool_N.submit(lambda: 长任务B(参数))
            任务A = _light_fut_N_0.result()
            任务B = _light_fut_N_1.result()

        语义要点：
        - 提交全部任务之后才取结果，任务真正并行；
        - 任一任务抛错，第一个到达的 `.result()` re-raise；`with` 退出时
          shutdown(wait=True) 等其余任务收尾，不泄漏线程；
        - 空块编译为 pass；
        - 线程安全不保证（光明是同步语义，共享状态由用户自己加锁）。
        """
        bindings = list(getattr(stmt, 'bindings', []) or [])
        if not bindings:
            self._add_line("pass")
            return

        self._needs_concurrent = True
        self._parallel_counter = getattr(self, '_parallel_counter', 0) + 1
        pool = f"_light_pool_{self._parallel_counter}"

        self._add_line(f"with concurrent.futures.ThreadPoolExecutor() as {pool}:")
        self.indent_level += 1
        futures = []
        for idx, (name, expr_node) in enumerate(bindings):
            expr_code = self._generate_expr(expr_node)
            fut = f"_light_fut_{self._parallel_counter}_{idx}"
            self._add_line(f"{fut} = {pool}.submit(lambda: {expr_code})")
            futures.append((name, fut))
        for name, fut in futures:
            self._bind_local(name)
            self._add_line(f"{self._sanitize_name(name)} = {fut}.result()")
        self.indent_level -= 1

    def _generate_decorator_definition(self, stmt: DecoratorDefinition):
        """生成装饰器定义"""
        decorator_name = stmt.decorator_name
        
        # 内置装饰器映射
        builtin_decorators = {
            '静态方法': '@staticmethod',
            '类方法': '@classmethod',
            '特性': '@property',
            '抽象': '@abstractmethod',
        }
        
        if decorator_name in builtin_decorators:
            self._add_line(builtin_decorators[decorator_name])
            # 抽象装饰器需要导入 ABC
            if decorator_name == '抽象':
                self._needs_abc = True
        else:
            # 自定义装饰器（支持带参数：@decorator(args)）
            # 使用 getattr 兼容旧 AST（ast_nodes.DecoratorDefinition 无 args 字段）
            sanitized = self._sanitize_name(decorator_name)
            decorator_args = getattr(stmt, 'args', None)
            if decorator_args:
                args_parts = []
                for a in decorator_args:
                    if isinstance(a, KeywordArg):
                        args_parts.append(f"{a.name}={self._generate_expr(a.value)}")
                    else:
                        args_parts.append(self._generate_expr(a))
                args_str = ', '.join(args_parts)
                self._add_line(f"@{sanitized}({args_str})")
            else:
                self._add_line(f"@{sanitized}")
        
        if isinstance(stmt.paragraph, Paragraph):
            self._generate_paragraph(stmt.paragraph)
        else:
            raise CodeGenError("装饰器后必须是段落定义", type(stmt.paragraph).__name__)

    def _generate_decorated_function(self, stmt: DecoratedFunction):
        """生成装饰器链（多个装饰器 + 函数定义）"""
        # 按顺序为每个装饰器生成 @ 行
        for decorator_info in stmt.decorators:
            decorator_name = decorator_info.name
            sanitized = self._sanitize_name(decorator_name)
            decorator_args = decorator_info.args
            if decorator_args:
                args_parts = []
                for a in decorator_args:
                    if isinstance(a, KeywordArg):
                        args_parts.append(f"{a.name}={self._generate_expr(a.value)}")
                    else:
                        args_parts.append(self._generate_expr(a))
                args_str = ', '.join(args_parts)
                self._add_line(f"@{sanitized}({args_str})")
            else:
                self._add_line(f"@{sanitized}")
        
        # 生成被装饰的函数
        if isinstance(stmt.function, Paragraph):
            self._generate_paragraph(stmt.function)
        else:
            raise CodeGenError("装饰器链后必须是段落定义", type(stmt.function).__name__)

    def _generate_method(self, method, class_attributes=None):
        """生成方法定义"""
        method_name = method.name

        # 构造函数特殊处理
        is_ctor = getattr(method, 'is_constructor', False) or method_name in self._CTOR_NAMES
        if is_ctor:
            method_name = '__init__'


        # 迭代器协议方法名映射
        if method_name == '__迭代__':
            method_name = '__iter__'
        elif method_name == '__下一项__':
            method_name = '__next__'
        # 上下文管理器协议方法名映射
        elif method_name == '__进入__':
            method_name = '__enter__'
        elif method_name == '__退出__':
            method_name = '__exit__'

        # 方法定义名翻译：与调用侧 method_name_map 对齐（见 _method_def_name_map）
        # 必须在协议名/构造名映射之后、私有前缀之前执行。映射表中不含魔术方法
        # 名，故 __init__/__iter__ 等会原样返回，无需额外判断。
        method_name = self._method_def_name_map.get(method_name, method_name)

        # 静态方法不需要 self 参数
        is_static = getattr(method, 'is_static', False)
        is_classmethod = getattr(method, 'is_classmethod', False)
        is_abstract = getattr(method, 'is_abstract', False)
        if is_static or is_abstract:
            # 抽象方法可以有 self 也可以没有，但测试用例中的抽象方法通常无参数
            params = [] if is_static else ['self']
        else:
            params = ['self']

        # 访问修饰符：私有方法加 _ 前缀
        access = getattr(method, 'access_modifier', 'public')
        if access == 'private':
            method_name = f"_{method_name}"

        # 收集参数名（用于排除 self. 前缀）
        self._current_method_params = set()
        # 是否已注入 self —— 只有注入过才吞掉源码里显式写出的 自/己 形参。
        # 静态方法 params 是空的（上方 `[] if is_static`），此时若也吞掉就会
        # 静默少一个形参 → 调用侧 TypeError，比多一个名字更难查。
        swallow_self = 'self' in params
        # 兼容 MethodDefinition(.parameters) 和 Paragraph(.params)
        method_params = getattr(method, 'parameters', None)
        if method_params is None:
            method_params = getattr(method, 'params', None)
        # L-070 方案B：可变默认参数在方法体首行重建（与 _generate_paragraph 同口径）
        mutable_defaults = []  # [(param_name, default_expr_str), ...]
        if method_params:
            for param in method_params:
                # Paragraph 的 params 是 List[Dict[str,str]]，MethodDefinition 的是 List[Parameter]
                if isinstance(param, dict):
                    raw_param = param.get('name', '')
                    # 显式写出的 自/己 形参：方法定义已无条件注入 self（上方
                    # params=['self']），这里必须吃掉，否则发射
                    # `def __init__(self, self, ...)` → SyntaxError。
                    # 同时把原名登记进 _current_method_params，让方法体里的
                    # 自/己 走 _resolve_identifier_name 归一成 self。
                    if swallow_self and self._is_self_param(raw_param):
                        self._current_method_params.add(raw_param)
                        continue
                    param_name = self._sanitize_name(raw_param)
                    self._current_method_params.add(raw_param)
                    # C3-5：形参类型注解必须真发射。改动前 `段落 压入 接收 值: T：`
                    # 产出 `def 压入(self, 值):`，注解被静默丢掉——泛型类的
                    # `T = TypeVar('T')` 变成孤立的无用声明，get_type_hints 解析不出
                    # 形参类型。与 _generate_paragraph(:1481-1493) 同口径：有注解发
                    # 注解，有默认值按 PEP8 用 `名: 类型 = 值`。
                    param_type = param.get('type')
                    if param_type:
                        param_name = f"{param_name}: {self._map_type(param_type)}"
                    default = param.get('default')
                    if default is not None:
                        sep = ' = ' if param_type else '='
                        if isinstance(default, (DictLiteral, ListLiteral)):
                            params.append(f"{param_name}{sep}None")
                            mutable_defaults.append((self._sanitize_name(raw_param), self._generate_expr(default)))
                        elif isinstance(default, ASTNode):
                            params.append(f"{param_name}{sep}{self._generate_expr(default)}")
                        else:
                            params.append(f"{param_name}{sep}{default}")
                    else:
                        params.append(param_name)
                else:
                    if swallow_self and self._is_self_param(param.name):
                        self._current_method_params.add(param.name)
                        continue
                    param_name = self._sanitize_name(param.name)
                    self._current_method_params.add(param.name)
                    param_type = getattr(param, 'type_annotation', None)
                    if param_type:
                        ann_name = f"{param_name}: {self._map_type(param_type)}"
                    else:
                        ann_name = param_name
                    if getattr(param, 'default_value', None):
                        default_expr = self._generate_expr(param.default_value)
                        sep = ' = ' if param_type else '='
                        if isinstance(param.default_value, (DictLiteral, ListLiteral)):
                            params.append(f"{ann_name}{sep}None")
                            mutable_defaults.append((param_name, default_expr))
                        else:
                            params.append(f"{ann_name}{sep}{default_expr}")
                    else:
                        params.append(ann_name)


        # C3-5：方法返回类型注解（`返回 类型` / `-> 类型`）。改动前从不发射——
        # 泛型段落/方法返回 `T` 时产物注解缺失，TypeVar 照样成了无用声明。
        return_type_annotation = ''
        if getattr(method, 'return_type', None):
            python_return_type = self._map_type(method.return_type)
            return_type_annotation = f" -> {python_return_type}"

        params_str = ', '.join(params)

        # 方法定义（必须包含括号）
        if is_abstract:
            self._needs_abc = True
            self._add_line("@abstractmethod")
        if is_static:
            self._add_line(f"@staticmethod")
        if is_classmethod:
            self._add_line(f"@classmethod")
        if getattr(method, 'is_property', False):
            self._add_line("@property")

        # A9：异步方法——类体内 `异步 段落 名字():` 经 _parse_async_paragraph
        # 产出 Paragraph（modifiers 含 '异步'），MethodDefinition 无 modifiers 槽
        # 但 getattr 默认 [] 不影响。_generate_paragraph 同口径（:1583）。
        is_async = '异步' in (getattr(method, 'modifiers', []) or [])
        def_prefix = "async def" if is_async else "def"
        self._add_line(f"{def_prefix} {method_name}({params_str}){return_type_annotation}:")
        # L-006：nonlocal 声明要插在 def 行之后、任何语句之前，先记住插入位。
        def_line_index = len(self.output_lines) - 1

        old_in_function = self._in_function
        old_in_async_function = self._in_async_function
        old_in_class = self._in_class_method
        # 进入类方法作用域（绑定形式②：方法参数）。_current_method_params 收的是
        # 「排除 self. 前缀」用的同一批原名，直接复用，避免两处各扫一遍参数表。
        saved_locals = self._push_local_scope()
        # L-006：推入本函数帧；参数绑定阶段不触发 nonlocal（参数遮蔽合法）
        self._function_locals_stack.append(set())
        # R72-A：函数边界——切断块栈，外层活跃块映射携带为只读外层作用域
        saved_block_scopes = self._enter_function_block_boundary()
        saved_pending = self._pending_nonlocal
        self._pending_nonlocal = set()
        saved_params = self._current_params
        self._current_params = set(self._current_method_params)
        self._binding_params = True
        try:
            self._bind_local(*self._current_method_params)
        finally:
            self._binding_params = False
        self._in_function = True
        self._in_async_function = is_async
        self._in_class_method = not is_static
        self.indent_level += 1

        # L-070 方案B：可变默认参数在方法体首行重建（与 _generate_paragraph 同口径）
        for _dname, _dexpr in mutable_defaults:
            self._add_line(f"if {_dname} is None:")
            self.indent_level += 1
            self._add_line(f"{_dname} = {_dexpr}")
            self.indent_level -= 1

        # 如果是构造函数且有类属性，为未在构造函数体中初始化的属性生成默认值
        attr_init_lines = []
        if method_name == '__init__' and class_attributes:
            # 收集已在构造函数中初始化的属性名
            initialized_attrs = set()
            if hasattr(method, 'body') and method.body:
                for stmt in method.body:
                    if isinstance(stmt, tuple):
                        if stmt[0] == 'var':
                            initialized_attrs.add(self._sanitize_name(stmt[1]))
                    elif isinstance(stmt, VarDecl):
                        initialized_attrs.add(self._sanitize_name(stmt.name))
                    elif hasattr(stmt, 'target'):
                        # Assignment 或 SelfAssignment 节点
                        target = stmt.target
                        if isinstance(target, str):
                            initialized_attrs.add(self._sanitize_name(target))
                        elif hasattr(target, 'name'):
                            initialized_attrs.add(self._sanitize_name(target.name))
            # 只为有默认值且未在构造函数中初始化的属性生成初始化语句
            for attr in class_attributes:
                attr_name = self._sanitize_name(attr.name)
                if attr_name not in initialized_attrs and attr.default_value:
                    default = self._generate_expr(attr.default_value)
                    attr_init_lines.append(f"self.{attr_name} = {default}")

        # 先输出属性初始化语句，再生成方法体
        if attr_init_lines:
            for line in attr_init_lines:
                self._add_line(line)

        # 生成方法体
        if hasattr(method, 'body') and method.body:
            for stmt in method.body:
                if isinstance(stmt, tuple):
                    # 简化的语句表示
                    if stmt[0] == 'return':
                        value = self._generate_expr(stmt[1]) if stmt[1] else 'None'
                        self._add_line(f"return {value}")
                    elif stmt[0] == 'var':
                        var_name = self._sanitize_name(stmt[1])
                        var_value = self._generate_expr(stmt[2])
                        self._add_line(f"{var_name} = {var_value}")
                else:
                    # AST节点
                    self._generate_statement(stmt)
        else:
            self._add_line("pass")
        
        self.indent_level -= 1
        # L-006：本方法体内改写的外层函数局部名 → 发射 nonlocal 声明
        if self._pending_nonlocal:
            nonlocal_line = "nonlocal " + ", ".join(sorted(self._pending_nonlocal))
            self.output_lines.insert(
                def_line_index + 1,
                self._get_indent(self.indent_level + 1) + nonlocal_line,
            )
        self._pending_nonlocal = saved_pending
        self._function_locals_stack.pop()
        self._exit_function_block_boundary(saved_block_scopes)
        self._add_line("")
        
        # 重置上下文
        self._in_function = old_in_function
        self._in_async_function = old_in_async_function
        self._in_class_method = old_in_class
        self._current_params = saved_params
        self._current_method_params = set()
        # 离开类方法作用域：方法内的局部绑定不泄漏到类体/模块级
        self._pop_local_scope(saved_locals)
    
    def _generate_expr(self, expr: ASTNode) -> str:
        """生成表达式"""
        if expr is None:
            return 'None'
        
        if isinstance(expr, str):
            # 字符串字面量
            return f'"{expr}"'
        
        if isinstance(expr, (int, float)):
            # 数字字面量
            return str(expr)
        
        # 解包表达式：值! 或 unwrap(值)
        # 翻译成 (lambda _x: (_light_assert_not_none(_x), _x)[1])(inner_expr)
        if type(expr).__name__ == 'UnwrapExpression':
            inner = self._generate_expr(expr.value)
            return f"(_light_unwrap({inner}))"
        
        if isinstance(expr, NumberLiteral):
            # 检查是否是中文数字
            if expr.value in self.chinese_numbers:
                return str(self.chinese_numbers[expr.value])
            # L-085：指数浮点字面量（如 1e400）经词法层 float() 归一后可能得到
            # ±inf；str(inf)=='inf' 发射出去是未定义名（NameError: name 'inf'）。
            # 必须发 float('inf')/float('-inf')/float('nan')，与 Python 原生
            # `1e400` 字面量语义（求值为 inf）一致。
            if isinstance(expr.value, float):
                if expr.value != expr.value:
                    return "float('nan')"
                if expr.value == float('inf'):
                    return "float('inf')"
                if expr.value == float('-inf'):
                    return "float('-inf')"
            return str(expr.value)
        
        elif isinstance(expr, StringLiteral):
            # 字节串（v7 新单 H）：必须发 b'...' 而不是 '...'——bytes 与 str 在
            # Python 里是不同类型，发成 str 喂给只吃 bytes 的接口就是运行期才炸。
            #
            # 用 repr(bytes) 生成而不是手工拼 b"...": 一是转义规则由 CPython 自己
            # 保证，二是非 ASCII 字符必须转成 \xNN（`b"中文"` 是 SyntaxError），
            # 手工拼很容易漏掉这一条。
            if getattr(expr, 'is_bytes', False):
                return repr(expr.value.encode('utf-8'))
            # 转义引号和不可见字符
            value = expr.value
            # 先处理反斜杠（必须是第一步）
            value = value.replace('\\', '\\\\')
            # 再处理不可见字符
            value = value.replace('\r', '\\r').replace('\n', '\\n').replace('\t', '\\t').replace('"', '\\"').replace('\0', '\\0').replace('\x00', '\\0')
            return f'"{value}"'

        
        elif isinstance(expr, Identifier):
            # 中文数字整体匹配优先（在任何名字改写之前，避免被后缀规则误切）
            #
            # LP-D-003 收口：词法层已把「被『设』/参数/段落声明过的中文数字」
            # 重分类为 IDENTIFIER（user_definitions 预扫描），所以走到这里的
            # 中文数字名 Identifier 一定是**用户声明的变量**，必须按名字发射，
            # 不能再映射回数字字面量（旧行为会把 `六["级别"]` 静默编成
            # `6["级别"]` → 运行期 'int' object is not subscriptable，且只在
            # legacy src 后端发生，unified 后端无此映射，双后端行为分叉）。
            # 仅当该名不在任何已声明/已绑定名集合里时才保留旧的数字映射
            # （防御性兜底：理论上到不了，留着不改变既有非声明路径产物）。
            if (expr.name in self.chinese_numbers
                    and expr.name not in self._local_variables
                    and expr.name not in self._user_defined_functions
                    and not any(expr.name in _frame
                                for _frame in self._function_locals_stack)):
                return str(self.chinese_numbers[expr.name])

            # 复合标识符的成员后缀改写。
            # lexer 对纯汉字序列**不切** `的`（设计，见 docs/L1_白话体语法规范_v4.0.md:589），
            # 所以 `成绩的项` 到这里是单个 IDENTIFIER，只能在 codegen 做后缀重写。
            # 白名单（长度/键/值）见 docs/L1_白话体语法规范_v4.0.md:591 与
            # docs/guide/常见问题.md:232；`的项` → .items() 的二元组语义见
            # docs/知识库/最佳实践.md:90（项[0]/项[1]）与 docs/L2_..._v4.0.md:372（`配置.项()`）。
            #
            # 改写必须在 `己 → self` 解析**之后**才算完：对象部分要走同一条
            # 名字解析路径，否则类方法里的 `己之成绩的项` 会漏出裸 `己`。
            # 所以这里把「拆后缀」与「解析对象名」分成两步，两者共用
            # _resolve_identifier_name()，不再各写一份 self 前缀逻辑。
            split = self._split_member_suffix(expr.name)
            if split is not None:
                obj_raw, tmpl = split
                return tmpl.format(o=self._resolve_identifier_name(obj_raw))

            return self._resolve_identifier_name(expr.name)

        
        # 检查 ast_nodes 模块中的 Identifier（兼容两种定义）
        elif (hasattr(expr, 'name') and hasattr(expr, 'line')
                and type(expr).__name__ == 'Identifier'):
            # 可能是来自 ast_nodes 的 Identifier
            name_val = expr.name
            if isinstance(name_val, str):
                return self._sanitize_name(name_val)
            elif hasattr(name_val, 'name'):
                # SegmentName 嵌套：name 字段本身可能是 SegmentName 对象
                # 尝试递归提取字符串
                inner = name_val
                while hasattr(inner, 'name') and not isinstance(inner.name, str):
                    inner = inner.name
                if hasattr(inner, 'name'):
                    return self._sanitize_name(inner.name)
                return self._sanitize_name(str(inner))
            return self._sanitize_name(str(name_val))
        
        elif isinstance(expr, SegmentName):
            # SegmentName 段落名
            name_val = expr.name
            if isinstance(name_val, str):
                return self._sanitize_name(name_val)
            # 递归提取
            while hasattr(name_val, 'name') and not isinstance(name_val.name, str):
                name_val = name_val.name
            if hasattr(name_val, 'name'):
                return self._sanitize_name(name_val.name)
            return self._sanitize_name(str(name_val))
        
        elif isinstance(expr, BinaryOp):
            # L-045：`写 "a" + 标签` 被 parser 拆成 BinaryOp(写("a") + 标签)，
            # 左叶为输出类内置调用时合并为 输出(整条表达式)。
            _merged = self._try_merge_output_concat(expr)
            if _merged is not None:
                return _merged
            # R225（T-0445）：二元运算链改**迭代**生成，不再按左撇子树逐层递归。
            # 运算符规则与括号口径集中在 _emit_binary_op / _fold_binary_spine，
            # 两处共用，避免与 _gen_write_merged 各写一份（原实现就是这样重复的）。
            return self._generate_binary_chain(expr)

        
        elif isinstance(expr, UnaryOp):
            operand = self._generate_expr(expr.operand)
            op = self.operator_map.get(expr.operator, expr.operator)
            # 符号运算符不留空格：(-5) 而非 (- 5)
            # 关键字运算符（not, ~等）需要留空格：(not x) 而非 (notx)
            if op in ('not', '~', 'not '):
                return f"({op} {operand})"
            return f"({op}{operand})"
        
        elif isinstance(expr, ParagraphCall):
            # L-055：写族裸调用 写 n / 写 表达式 —— 非字符串实参自动 str()
            # （见 _try_merge_output_concat 形态③）。
            _merged = self._try_merge_output_concat(expr)
            if _merged is not None:
                return _merged
            name = self._sanitize_name(expr.name)

            # R72-A（L-172）：调用目标命中块级作用域 → 发射 mangled 名。
            # 块内变量可能是函数值（`令 回调 为 段落: …` 再 `回调()`），也可能是
            # 遮蔽内置名的普通值。命中后视同「已被局部变量遮蔽」：跳过内置映射
            # 与数据在前实参换序，裸引用（零参且源码无括号）发射变量名本身。
            _block_call_mangled = self._resolve_block_scope_name(expr.name)
            if _block_call_mangled is not None:
                name = _block_call_mangled
                args = [self._generate_expr(a) for a in expr.args]
                args_str = ', '.join(args)
                if not expr.args and not expr.带括号:
                    return name
                if name.startswith('lambda '):
                    return f"({name})({args_str})"
                return f"{name}({args_str})"

            # C3-7：异步文件原语编译期报错。名字在 lexer 复合词表里（防被 `异步`
            # 关键字切两截），但 codegen 无映射——旧行为编译成功、运行期 NameError。
            # 提前到编译期，文案指到同步替代，避免用户跑起来才炸。
            if (isinstance(expr.name, str) and expr.name in _ASYNC_FILE_NAMES
                    and not self._shadows_builtin(expr.name)
                    and expr.name not in self._user_defined_functions):
                raise CodeGenError(
                    f"异步文件原语「{expr.name}」暂无实现。"
                    f"请改用同步「读取文件 / 写入文件 / 追加文件」，"
                    f"或等待 stdlib 提供异步文件 IO。",
                    'ParagraphCall')

            # 己.方法() / 自.方法() → self.方法()（粘连写法 己方法() 被 parser
            # 折叠成 '己.方法'）。两个 self 引用名共用 _map_self_prefix，与本文件
            # Identifier 分支 / VarDecl 分支的映射保持同一口径。
            if self._in_class_method and isinstance(expr.name, str):
                name = self._map_self_prefix(expr.name)

            
            # 单 03·路径1：局部变量遮蔽内置名。
            # parser 对「内置/动词名」做了特判——即便是裸引用（如 `映射['a']` 里的
            # `映射`）也会解析成零参 ParagraphCall。若该名字已被绑定为局部变量，它
            # 就不再是内置函数，绝不能翻译成 map()/input()：
            #   - 零参（裸引用）：发射变量名本身，让外层 IndexAccess 等拿到 `映射`
            #     而非 `map()`；
            #   - 带参（把局部变量当可调用对象调用）：发射 `变量名(args)`。
            shadowed = self._shadows_builtin(expr.name)
            
            # 检查是否是内置函数（但不覆盖用户自定义的函数 / 已被局部变量遮蔽的名字）
            if (not shadowed) and expr.name in self.builtin_map and expr.name not in self._user_defined_functions:
                py_name = self.builtin_map[expr.name]
                # A2-3：映射到 asyncio.* 的原语需要产物头部有 `import asyncio`。
                # 与 RunAsyncStmt（:1101）共用同一个开关，所以只写 `等待 异步睡眠(1)。`
                # 而没写 `异步 运行 …` 的文件也能拿到 import。
                if py_name.startswith('asyncio.'):
                    self._needs_asyncio = True
            else:

                py_name = name
                # 类方法中，如果调用的是同类其他方法，添加 self. 前缀
                if self._in_class_method and expr.name in self._class_method_names:
                    py_name = f"self.{name}"
            
            # R143-B · L-199：`追加` 的双重身份——函数式 2 参 = 列表追加，
            # 0 参 = 文件打开标志（stdlib/builtins.py:1391 的 `def 追加(): os.O_APPEND`）。
            # 原生腿 codegen_typed.py:2606-2613 早已按 arity 派发（2 参走 dv_list_append、
            # 0 参返回 0），Python 腿 builtin_map 的单一映射 `'_light_builtin.追加'`
            # 把 20+ 个 stdlib .light 的 `追加(结果, x)` 全截胡成 0 参文件标志 →
            # `TypeError: 追加() takes 0 positional arguments but 2 were given`。
            # 修法：与原生腿同口径的 arity 派发。仅在**裸函数式调用**（ParagraphCall）
            # 生效；`表.追加(x)` 方法形态走 method_name_map 的 '追加'→'append'，不受影响。
            # 0 参 `追加()` 仍发 `_light_builtin.追加`（文件标志），路径护栏.light:420 依赖它。
            if (not shadowed and expr.name == '追加'
                    and expr.name not in self._user_defined_functions
                    and len(expr.args) >= 2):
                py_name = '_light_builtin.列表追加'
            
            # 参数（支持关键字参数）
            # A3：`映射`/`筛选` 是「数据在前、函数在后」的中文语序，Python 侧却是
            # (函数, 可迭代对象)。在这里换序，见 _reorder_data_first_args。
            call_args = self._reorder_data_first_args(expr.name, py_name, shadowed, expr.args)
            # T-0277 · 探针 A：`归约(数据, 求和, 初值)` 里的「求和」是 keywords.py
            # 登记过的动词名，parser 把这种零参裸引用解析成 ParagraphCall；换序后
            # 它落在函数位，若照常发射就成了 `求和()` —— 立刻调用且缺两个必填参数，
            # 运行期报「missing 2 required positional arguments」。函数位要的是
            # **可调用对象**而不是调用结果，故单独走函数引用发射。
            # 只作用于 map / filter / functools.reduce 的换序函数位（第 0 位），
            # 其它调用的实参口径一字不动；带括号的真调用 `求和()` 也不算引用。
            _fn_ref_idx = 0 if (
                py_name in ('map', 'filter', 'functools.reduce')
                and len(call_args) >= 2) else -1
            args = []
            for _arg_i, arg in enumerate(call_args):
                if _arg_i == _fn_ref_idx and self._is_bare_paragraph_ref(arg):
                    args.append(self._gen_paragraph_ref(arg))
                else:
                    args.append(self._gen_call_arg(arg, py_name))
            # A2-3：`并发等待(任务表)` 的 Python 对应是 gather(*任务表)——语义是
            # 「把这一串协程一起等」，而不是「等一个列表」。不摊平就会把 list 当成
            # 单个 awaitable 传进去，运行期报 TypeError，属静默错编的近亲。
            if (py_name == 'asyncio.gather' and len(args) == 1
                    and not any(isinstance(a, KeywordArg) for a in call_args)):
                args = [f"*{args[0]}"]
            # A2-3：`首个完成(任务表)` 是竞速，asyncio 里对应
            # wait(..., return_when=FIRST_COMPLETED)。`wait` 的默认值是「全部完成」，
            # 少这个 kwarg 就是语义反过来还不报错——同属静默错编，所以在这里补齐。
            if (py_name == 'asyncio.wait' and len(args) == 1
                    and not any(isinstance(a, KeywordArg) for a in call_args)):
                args = [args[0], 'return_when=asyncio.FIRST_COMPLETED']
            args_str = ', '.join(args)
            
            # 被局部变量遮蔽且为裸引用（零参、源码里没写括号）：发射裸变量名。
            #
            # 零参调用 `目标()` 与裸引用 `目标` 的 name/args 完全相同，光凭 args
            # 判空会把 `等待 目标()`、`设 结果 为 目标()` 一起吞掉括号，编出
            # `await 目标` / `结果 = 目标`——协程对象没被调用就去 await，或者把函数
            # 对象当结果存起来，编译期不报错，属静默错编。第六轮给 ParagraphCall
            # 加了 `带括号`（见 src/ast_nodes_v3.py），真括号路径置 True，这里据此放行。
            if shadowed and not expr.args and not expr.带括号:


                return py_name
            
            # 如果函数名是lambda表达式，需要加括号包裹，避免lambda body被误认为函数调用参数
            # 例如：随机(0, 10) → (lambda *a: __import__("random").random())(0, 10)
            if py_name.startswith('lambda '):
                return f"({py_name})({args_str})"
            
            # L-258（T-0209）：`映射`/`筛选`/`枚举` 与 T-0197 · LH-11 修好的
            # `反转`/`范围` 同口径——光明侧一律按**列表**语义使用（`长()`、下标、
            # `转字符串` 出可读内容），而 Python 的 map/filter/enumerate 返回惰性
            # 迭代器：`转字符串(映射(...))` 打 `<map object at 0x…>`、
            # `长(枚举(...))` 直接 `TypeError: object of type 'enumerate' has no len()`。
            # （注意与 builtin_map 里 `映射`→`map`/`筛选`→`filter` 的原生映射并存：
            #  这里只在外层包一层 list()，语序换序仍由 _reorder_data_first_args 负责。）
            # 只在「能正面判定是数据-函数两参形态」或 `枚举`（1~2 参）时包：
            # 管道式单参 `数据 -> 映射(函数)` 由 Pipeline 分支另行拼装，不在此处包。
            _wrap_kwargs = not any(isinstance(a, KeywordArg) for a in call_args)
            _is_list_target = (
                (py_name in ('map', 'filter') and len(call_args) == 2)
                or (py_name == 'enumerate' and 1 <= len(call_args) <= 2)
            )
            if (not shadowed) and _wrap_kwargs and _is_list_target:
                return f"list({py_name}({args_str}))"

            return f"{py_name}({args_str})"
        
        elif isinstance(expr, FunctionCallExpr):
            # L-055：写 f(x) 裸函数调用实参 —— 合并为 输出(str(f(x)))（形态②）。
            _merged = self._try_merge_output_concat(expr)
            if _merged is not None:
                return _merged
            # 链式函数调用：expr()  → callee(args)
            callee = self._generate_expr(expr.callee)
            args = []
            for arg in expr.args:
                args.append(self._gen_call_arg(arg))
            args_str = ', '.join(args)
            return f"{callee}({args_str})"
        
        elif isinstance(expr, Pipeline):
            # 管道操作：从左到右依次调用
            # 例如：数据 -> 过滤 -> 排序
            # 转换为：排序(过滤(数据))
            
            if len(expr.stages) == 1:
                return self._generate_expr(expr.stages[0])
            
            # 反向调用
            result = self._generate_expr(expr.stages[-1])
            for stage in reversed(expr.stages[:-1]):
                stage_expr = self._generate_expr(stage)
                result = f"{stage_expr}({result})"
            
            return result
        
        elif isinstance(expr, IndexAccess):
            # 索引访问：obj[index] 或 obj[start:stop:step]（切片）
            obj = self._generate_expr(expr.obj)
            if isinstance(expr.index, SliceExpr):
                start = self._generate_expr(expr.index.start) if expr.index.start else ''
                stop = self._generate_expr(expr.index.stop) if expr.index.stop else ''
                step = self._generate_expr(expr.index.step) if expr.index.step else ''
                # L-080：切片下标必须是整数；float 等先经运行时检查给出明确中文错误
                if start:
                    start = '_light_builtin.切片下标检查(%s)' % start
                if stop:
                    stop = '_light_builtin.切片下标检查(%s)' % stop
                if step:
                    step = '_light_builtin.切片下标检查(%s)' % step
                if step:
                    return f"{obj}[{start}:{stop}:{step}]"
                else:
                    return f"{obj}[{start}:{stop}]"
            else:
                index = self._generate_expr(expr.index)
                return f"{obj}[{index}]"
        
        elif isinstance(expr, ClassInstantiation):
            # 类实例化：类名(参数...)
            class_name = self._sanitize_name(expr.class_name)
            args = [self._generate_expr(arg) for arg in expr.args]
            args_str = ', '.join(args)

            # L-019：`设 X 为 新建 X()` 写在段落（函数体）里会生成 `X = X()`，
            # Python 因 X 在本作用域被赋值而判其为局部变量，右侧遂成「先引用后赋值」
            # → UnboundLocalError。同样的写法写在模块层却完全正常（模块层没有局部
            # 变量概念，X 查全局拿到类再重绑定）——同一段源码仅因嵌套深度不同行为
            # 相反，这是语言自洽性缺陷，不是「忠实 Python」能解释的。
            #
            # `新建` 的操作数按语义是类名，不是变量。故在下面两个条件**同时**成立时
            # 显式走全局查找，保住用户直觉：
            #   ① 该名字确实是类/导入名（_instantiable_names）
            #   ② 它恰好又被当前作用域的 `设` 绑成了局部变量（_local_variables）
            #
            # 缺一不可：`新建 工厂()`（先 `设 工厂 为 甲`，用持有类的变量实例化）
            # 的「工厂」不在 _instantiable_names 里，必须原样发射，否则会去
            # globals() 里找一个不存在的名字而当场炸掉该合法用法。
            if (class_name in self._instantiable_names
                    and (class_name in self._local_variables
                         or class_name in self._pending_assign_targets)):
                return f"globals()[{class_name!r}]({args_str})"
            return f"{class_name}({args_str})"
        
        elif isinstance(expr, MemberAccess):
            # 成员访问：obj.member 或 obj.method(args...)
            obj = self._generate_expr(expr.obj)
            member = self._sanitize_name(expr.member)
            
            # 检查方法名是否需要映射转换
            mapped_member = self.method_name_map.get(expr.member, member)
            # L-077：`.移除(值)` 宽容口径——值不存在时保持原列表（与原生腿
            # dv_list_remove 的 index<0 clone 原表一致），不抛 ValueError。
            if (expr.is_method_call and expr.member == '移除'
                    and len(expr.args) == 1):
                _rm_val = self._generate_expr(expr.args[0])
                # 宽容口径（与原生腿 dv_list_remove 一致）：值不存在时保持原列表，
                # 不抛 ValueError。内联 lambda 保证 obj/val 各求值一次，且不依赖
                # _light_builtin 兜底 helper（它只存在于 codegen 缺 stdlib 的分支，
                # 真实 stdlib/builtins.py 并未提供该属性 → 否则运行期 AttributeError）。
                return (f"(lambda _l, _v: _l.remove(_v) if _v in _l else None)"
                        f"({obj}, {_rm_val})")
            
            # 检查导入的模块成员访问映射
            # 如 JSON.序列化 → _light_builtin.序列化JSON, JSON.解析 → _light_builtin.解析JSON
            module_member_map = {
                'JSON.序列化': '_light_builtin.序列化JSON',
                'JSON.解析': '_light_builtin.解析JSON',
                'JSON.美化': '_light_builtin.美化JSON',
            }
            full_access = f"{obj}.{member}"
            if full_access in module_member_map:
                mapped = module_member_map[full_access]
                if expr.is_method_call:
                    args = []
                    for arg in expr.args:
                        args.append(self._gen_call_arg(arg, mapped))
                    args_str = ', '.join(args)
                    return f"{mapped}({args_str})"
                else:
                    return mapped
            
            if expr.is_method_call:
                # `的X` 后缀被 lexer 从成员名尾部切出、又被无括号成员调用解析
                # 吞成"唯一实参"的修复（见 _match_orphan_suffix_call 的详述）。
                # 必须在生成实参、走方法调用逻辑**之前**拦截，否则会发射
                # `self.成绩(的项)` 这种能编译、运行期才炸的静默错译。
                orphan = self._match_orphan_suffix_call(expr)
                if orphan is not None:
                    return orphan

                # 方法调用（支持关键字参数）
                #
                # R74 任务B（B-1）：具名实参名翻译要知道「Python 被调名」，这里先按
                # 与下方发射分支**同一判据**算出来（内置命名空间 `_light_builtin`
                # 上的成员直接调 builtin_target，其余一律 `obj.mapped_member(...)`），
                # 再交给 _gen_call_arg。下方 :4178 的内置命名空间发射分支复用
                # 同一个 `_mc_builtin_target`，两处判据不会漂移。
                _mc_builtin_target = self.builtin_map.get(expr.member)
                _mc_py_callee = (
                    _mc_builtin_target
                    if (_mc_builtin_target and expr.member not in self.method_name_map
                        and obj == '_light_builtin')
                    else mapped_member
                )
                args = []
                for arg in expr.args:
                    args.append(self._gen_call_arg(arg, _mc_py_callee))
                args_str = ', '.join(args)

                # 特殊处理：父.构造(...) -> super().__init__(...)
                if obj == "super()" and expr.member in self._CTOR_NAMES:
                    return f"super().__init__({args_str})"
                # 成员调用侧的构造名映射：`人之构造(...)` -> `人.__init__(...)`。
                # 与方法**定义**侧共用同一张 _CTOR_NAMES（见 _generate_method:
                # is_ctor 判定），避免定义把 构造 译成 __init__ 而调用仍发 .构造
                # 导致运行期 AttributeError（examples/L2_wenyan/学生模块.light:27）。
                # 只作用于成员调用；名字恰好叫「构造」的普通函数是 ParagraphCall，
                # 不经过本分支，不受影响。
                if expr.member in self._CTOR_NAMES:
                    return f"{obj}.__init__({args_str})"
                # 特殊处理：长度方法 -> len(obj)。
                # 只接管**无实参**的调用：`列表.长度()` 才是「求这个对象的长度」。
                # 带实参时 obj 是命名空间、长度 是它的一元函数
                # （`字符串处理.长度(文本)`，examples/L0_core/10_导_模块导入.light:20），
                # 原先无条件改写会把实参整个丢掉、并对模块本身求 len ——
                # 编译期无声通过，运行期报 object of type 'module' has no len()。
                if expr.member == '长度' and not expr.args:
                    return f"len({obj})"

                # 特殊处理：包含方法 -> item in obj
                # 必须加括号：`in` 在 Python 里是比较运算符，会与外层比较串成链式比较。
                # 例如 `文本.包含("z") 等于 假` 若发射成 `"z" in 文本 == False`，
                # Python 解释为 `("z" in 文本) and (文本 == False)`，恒为假 —— 
                # 分支永不进入、程序静默无输出（rc=0），坏块因此逃过护栏。
                elif expr.member == '包含':
                    return f"({args_str} in {obj})"
                # 特殊处理：连接 -> 运行期分派（见 _light_join）。只接管「带 1 个实参」
                # 的调用，`连接对象.连接()` 这类用户自定义无参方法保持原样透传。
                elif expr.member == '连接' and len(expr.args) == 1:
                    return f"_light_join({obj}, {args_str})"

                # L-071：安全获取 -> 运行期分派（见 _light_get）。
                # 字典.获取(k, d) 走 dict.get；列表.获取(i, d) 走索引 + IndexError 回落。
                # 只接管「带 1-2 个实参」的调用，避免吞掉用户自定义无参方法。
                elif expr.member == '获取' and 1 <= len(expr.args) <= 2:
                    return f"_light_get({obj}, {args_str})"

                # 特殊处理：cb_前缀的回调函数调用
                # obj.cb_xxx(args) → cb_xxx(args)
                # 回调参数在光明语言中通过 obj.回调名(args) 语法调用
                if expr.member.startswith('cb_'):
                    return f"{mapped_member}({args_str})"

                # P5 核心改造：内置函数式优先 —— 单 03 已收窄，见下方边界说明。
                #
                # 原实现：只要 member 在 builtin_map 且不在 method_name_map，就把
                # `obj.成员(args)` 改写成 `内置(obj, args)`。这条改写是**静默错译的
                # 源头**：`计数.读取()` → `input(计数)`（跑到 stdin 上去了）、
                # `f.读取()` → `input(f)`（把文件对象当提示串）。用户写 `obj.成员`
                # 时表达的是「向这个对象要一个方法」，不是「把这个对象喂给内置函数」。
                #
                # 收窄后的边界：**只有 obj 本身就是内置命名空间时才做函数式改写**。
                # 目前唯一的内置命名空间是 `_light_builtin`（见 test_turing.light 的
                # `_light_builtin.字典设置(...)`：方法名已在命名空间上，直接调用即可，
                # 且不能把命名空间自己注入成第一个实参）。其余一切 `obj.成员(...)`
                # 统一按方法调用发射。
                #
                # 为什么这不会伤到「正常映射」——它们根本走不到这里：
                #   · 追加→append、插入→insert、弹出→pop、排序→sort、反转→reverse、
                #     替换→replace、分割→split… 都在 method_name_map 里，被本行的
                #     `expr.member not in self.method_name_map` 条件挡在外面，走
                #     下面的 `obj.{mapped_member}(...)`；
                #   · 长度→len(obj) 在 :2223 单独特判并直接 return；
                #   · 包含→(x in obj) 在 :2230 单独特判并直接 return；
                #   · 连接→_light_join 在 :2234 单独特判并直接 return；
                #   · 函数式的 长度([1,2])/范围(0,3) 是 ParagraphCall，不经过
                #     MemberAccess 分支，内置映射照旧生效。
                if (_mc_builtin_target and expr.member not in self.method_name_map
                        and obj == '_light_builtin'):
                    # obj 已是内置命名空间：方法名可直接调用，不能再把
                    # _light_builtin 注入为第一个参数（会多出一个实参，TypeError）。
                    return f"{_mc_builtin_target}({args_str})"

                return f"{obj}.{mapped_member}({args_str})"
            else:
                # 属性访问
                # 特殊处理：长度属性 -> len(obj)（即使不是方法调用）
                if expr.member == '长度':
                    return f"len({obj})"
                # 复合成员名的后缀改写：`X.成绩的项` -> `X.成绩.items()`。
                # 与 Identifier 分支共用 _split_member_suffix，两处不各写一份表。
                # 只在属性访问侧做：`的项/的键/的值/的长度` 结尾的名字不会是方法名。
                split = self._split_member_suffix(expr.member)
                if split is not None:
                    inner_raw, tmpl = split
                    return tmpl.format(o=f"{obj}.{self._sanitize_name(inner_raw)}")
                # L-096（E批次）：属性访问统一走字典安全 helper。
                # dict 对象 `.键` 等价 `.获取(键)`（缺键返回 空）；
                # 类实例/模块对象回落原生 getattr（旺财.名字 行为不变）。
                return f"_light_attr_get({obj}, {expr.member!r})"

        
        elif isinstance(expr, ListLiteral):
            # 列表字面量（R72 任务D：元素可为 KeywordArg('*', …) 星号展开）
            elements = [self._gen_call_arg(e) for e in expr.elements]
            return f"[{', '.join(elements)}]"
        
        elif isinstance(expr, TupleLiteral):
            # 元组字面量
            elements = [self._generate_expr(e) for e in expr.elements]
            if len(elements) == 1:
                return f"({elements[0]},)"
            return f"({', '.join(elements)})"
        
        elif isinstance(expr, SetLiteral):
            # 集合字面量
            if not expr.elements:
                return "set()"
            elements = [self._generate_expr(e) for e in expr.elements]
            return f"{{{', '.join(elements)}}}"
        
        elif isinstance(expr, StringInterpolation):
            # 字符串插值 -> f-string
            parts = []
            expr_parts = []  # 表达式部分（花括号内代码），用于选择外层引号
            for part in expr.parts:
                if isinstance(part, str):
                    # 转义特殊字符（反斜杠、换行、回车、制表符）。
                    # LP-D-001：字面量段里的 { } 必须在 f-string 里翻倍为 {{ }}，
                    # 否则会被 Python f-string 当成插值表达式（与 unified 后端同口径，
                    # 见 code_generator_unified.py 的 .replace('{','{{')）。
                    escaped = part.replace('\\', '\\\\').replace('{', '{{').replace('}', '}}')
                    escaped = escaped.replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t')
                    parts.append(escaped)
                elif isinstance(part, tuple):
                    # 带格式说明符的表达式：(expr_node, format_spec)
                    expr_code = self._generate_expr(part[0])
                    parts.append('{' + expr_code + ':' + part[1] + '}')
                    expr_parts.append(expr_code)
                elif isinstance(part, ASTNode):
                    # 生成表达式代码并放入花括号
                    expr_code = self._generate_expr(part)
                    parts.append('{' + expr_code + '}')
                    expr_parts.append(expr_code)

            # 选择外层引号并只在【字面量部分】转义，避免破坏花括号内表达式。
            #
            # Bug 根因：原实现先拼接整个 f-string，再用 fstr.replace('"', '\\"')
            # 全局转义双引号。若花括号内表达式含字符串（如 {处理数据("hello")}），
            # 表达式里的 " 会被转成 \" —— 在 f-string 花括号内属于无效语法
            # （"unexpected character after line continuation character"）。
            #
            # 修复方案：
            # 1) 表达式部分由 _generate_expr 生成（字符串统一用双引号），
            #    因此只要表达式含 "，外层引号就必须选单引号 '（花括号内出现 " 合法）；
            # 2) 外层引号只出现在字面量部分，若字面量含同种引号则仅在该处转义
            #    （花括号外的 \' 或 \" 是合法转义）。
            if any('"' in p for p in expr_parts):
                outer = "'"
            elif any("'" in p for p in parts if isinstance(p, str)):
                outer = '"'
            else:
                outer = '"'
            # 仅转义字面量部分中的外层引号
            out = []
            for p in parts:
                if isinstance(p, str) and outer in p:
                    out.append(p.replace(outer, '\\' + outer))
                else:
                    out.append(p)
            return f"f{outer}{''.join(out)}{outer}"
        
        elif isinstance(expr, ListComprehension):
            # 列表推导 -> [expr for var in iterable if condition ...]
            expression = self._generate_expr(expr.expression)
            if expr.generators and len(expr.generators) > 1:
                # 多重generator
                parts = []
                for var, it, cond in expr.generators:
                    var_name = self._sanitize_name(var)
                    it_str = self._generate_expr(it)
                    part = f"for {var_name} in {it_str}"
                    if cond:
                        cond_str = self._generate_expr(cond)
                        part += f" if {cond_str}"
                    parts.append(part)
                return f"[{expression} {' '.join(parts)}]"
            else:
                variable = self._sanitize_name(expr.variable)
                iterable = self._generate_expr(expr.iterable)
                result = f"[{expression} for {variable} in {iterable}"
                if expr.condition:
                    condition = self._generate_expr(expr.condition)
                    result += f" if {condition}"
                result += "]"
                return result
        
        elif isinstance(expr, SetComprehension):
            # 集合推导 -> {expr for var in iterable if condition ...}
            expression = self._generate_expr(expr.expression)
            if expr.generators and len(expr.generators) > 1:
                # 多重generator
                parts = []
                for var, it, cond in expr.generators:
                    var_name = self._sanitize_name(var)
                    it_str = self._generate_expr(it)
                    part = f"for {var_name} in {it_str}"
                    if cond:
                        cond_str = self._generate_expr(cond)
                        part += f" if {cond_str}"
                    parts.append(part)
                return f"{{{expression} {' '.join(parts)}}}"
            else:
                variable = self._sanitize_name(expr.variable)
                iterable = self._generate_expr(expr.iterable)
                result = f"{{{expression} for {variable} in {iterable}"
                if expr.condition:
                    condition = self._generate_expr(expr.condition)
                    result += f" if {condition}"
                result += "}"
                return result
        
        elif isinstance(expr, LambdaExpression):
            # 匿名函数 -> lambda params: body
            # 多语句体 -> 生成命名函数 _light_lambda_N 并返回函数名
            # R70-A（L-173）：块体走与命名段落一致的作用域处理——
            #   _push_local_scope（体内 `设` 不泄漏到外层函数）+ L-006 函数帧
            #   （裸赋值改写外层标量 → 自动 nonlocal），修复此前裸赋值要么
            #   UnboundLocalError、要么把 nonlocal 误记到外层函数 pending 的问题。
            if getattr(expr, 'body_statements', None):
                self._lambda_counter += 1
                func_name = f"_light_lambda_{self._lambda_counter}"
                params = ', '.join(self._sanitize_name(p) for p in expr.params)
                self._add_line(f"def {func_name}({params}):")
                # L-006：nonlocal 声明要插在 def 行之后、任何语句之前，先记住插入位。
                def_line_index = len(self.output_lines) - 1
                saved_locals = self._push_local_scope()
                # L-006：推入本匿名函数帧；参数绑定阶段不触发 nonlocal（参数遮蔽合法）
                self._function_locals_stack.append(set())
                # R72-A：函数边界——切断块栈，外层活跃块映射携带为只读外层作用域
                saved_block_scopes = self._enter_function_block_boundary()
                saved_pending = self._pending_nonlocal
                self._pending_nonlocal = set()
                saved_params = self._current_params
                self._current_params = {str(p).lstrip('*') for p in expr.params}
                self._binding_params = True
                try:
                    self._bind_local(*(str(p).lstrip('*') for p in expr.params))
                finally:
                    self._binding_params = False
                _saved_in_func = self._in_function
                self._in_function = True
                self.indent_level += 1
                for stmt in expr.body_statements:
                    self._generate_statement(stmt)
                # 如果没有显式 return，补一个
                has_return = any(
                    type(s).__name__ in ('ReturnStmt', 'ReturnStatement')
                    for s in expr.body_statements
                )
                if not has_return:
                    body_str = self._generate_expr(expr.body) if expr.body else "None"
                    self._add_line(f"return {body_str}")
                self.indent_level -= 1
                # L-006：本函数体内改写的外层函数局部名 → 发射 nonlocal 声明
                if self._pending_nonlocal:
                    nonlocal_line = "nonlocal " + ", ".join(sorted(self._pending_nonlocal))
                    self.output_lines.insert(
                        def_line_index + 1,
                        self._get_indent(self.indent_level + 1) + nonlocal_line,
                    )
                self._pending_nonlocal = saved_pending
                self._function_locals_stack.pop()
                self._exit_function_block_boundary(saved_block_scopes)
                self._in_function = _saved_in_func
                self._current_params = saved_params
                self._pop_local_scope(saved_locals)
                return func_name
            # 单表达式体 -> lambda
            params = ', '.join(self._sanitize_name(p) for p in expr.params)
            body = self._generate_expr(expr.body)
            return f"lambda {params}: {body}"
        
        elif isinstance(expr, DictComprehension):
            # 字典推导 -> {key: value for var in iterable if condition ...}
            key = self._generate_expr(expr.key_expr)
            val = self._generate_expr(expr.value_expr)
            if expr.generators and len(expr.generators) > 1:
                # 多重generator
                parts = []
                for var, it, cond in expr.generators:
                    var_name = self._sanitize_name(var)
                    it_str = self._generate_expr(it)
                    part = f"for {var_name} in {it_str}"
                    if cond:
                        cond_str = self._generate_expr(cond)
                        part += f" if {cond_str}"
                    parts.append(part)
                return f"{{{key}: {val} {' '.join(parts)}}}"
            else:
                var_name = self._sanitize_name(expr.variable)
                iterable = self._generate_expr(expr.iterable)
                result = f"{{{key}: {val} for {var_name} in {iterable}"
                if expr.condition:
                    condition = self._generate_expr(expr.condition)
                    result += f" if {condition}"
                result += "}"
                return result

        elif isinstance(expr, DictLiteral):
            # 字典字面量 -> {key: val, key2: val2, ...} 或 {**d1, key: val}
            items = []
            for k, v in expr.entries:
                if k is None:
                    # **展开
                    items.append(f"**{self._generate_expr(v)}")
                else:
                    # L-063：裸标识符键一律转字符串键（JS 风格）。光明规范字典键带
                    # 引号；裸键此前被当变量表达式生成 → 中文裸键 NameError 或
                    # 同名变量键 unhashable TypeError（如 `{失败规则: 失败规则}`）。
                    # 一律转成字符串字面量修复这两种情况。需要「变量作键」时用
                    # 括号 `{(变量): 值}` / 计算表达式 / 字典推导式 / ** 展开——
                    # 那些键节点不是裸 Identifier，不受影响。
                    # R75-B 修复：括号包裹的键（_is_paren_dict_key）不作字符串键，
                    # 让 {(变量): 值} 真正可用变量作键（L-063 承诺此前未兑现）。
                    if type(k).__name__ == 'Identifier' and not getattr(k, '_is_paren_dict_key', False):
                        items.append(f"'{k.name}': {self._generate_expr(v)}")
                    else:
                        items.append(f"{self._generate_expr(k)}: {self._generate_expr(v)}")
            return f"{{{', '.join(items)}}}"

        elif isinstance(expr, ConditionalExpression):
            # 三元条件表达式 -> 值1 if 条件 else 值2
            condition = self._generate_expr(expr.condition)
            then_expr = self._generate_expr(expr.then_expr)
            if expr.else_expr:
                else_expr = self._generate_expr(expr.else_expr)
                return f"({then_expr} if {condition} else {else_expr})"
            else:
                return f"({then_expr} if {condition} else None)"

        elif isinstance(expr, AssignmentExpression):
            # 赋值表达式（海象运算符） -> (name := value)
            name = self._sanitize_name(expr.name)
            value = self._generate_expr(expr.value)
            return f"({name} := {value})"

        elif isinstance(expr, RangeExpr):
            # 范围表达式 -> range(start, end+1) 或 range(start, end+1, step)
            # 处理递减范围：当 start>end 时，自动将步长取反
            start = self._generate_expr(expr.start)
            end = self._generate_expr(expr.end)
            if expr.step:
                step = self._generate_expr(expr.step)
                # 运行时判断方向：start<=end 时正常步长，否则步长取反
                return f"range({start}, ({end}) + (1 if ({start}) <= ({end}) else -1), ({step}) if ({start}) <= ({end}) else -({step}))"
            else:
                return f"range({start}, ({end}) + 1)"

        elif isinstance(expr, AwaitExpr):
            # 等待表达式 → await expression
            # R167-T4：与语句侧 `AwaitExpr` 分支同一判型口径（见语句侧注释）。
            self._require_async_context('等待')
            if self._resolve_await_callable_kind(expr.expression) == 'sync_paragraph':
                return self._generate_expr(expr.expression)
            inner = self._generate_expr(expr.expression)
            return f"await {inner}"
        
        # FFI 表达式节点
        elif isinstance(expr, FFIPointerType):
            return self._generate_ffi_pointer_type(expr)
        elif isinstance(expr, FFIArrayType):
            return self._generate_ffi_array_type(expr)
        elif isinstance(expr, FFIAddressOf):
            return self._generate_ffi_address_of(expr)
        elif isinstance(expr, FFIDereference):
            return self._generate_ffi_dereference(expr)
        elif isinstance(expr, FFIPointerOffset):
            return self._generate_ffi_pointer_offset(expr)
        elif isinstance(expr, FFIGetLastError):
            return self._generate_ffi_get_last_error(expr)
        elif isinstance(expr, FFIGetErrno):
            return self._generate_ffi_get_errno(expr)
        
        else:
            raise CodeGenError(f"不支持的表达式类型", type(expr).__name__)
    
    # ---- 构造方法名（定义侧 / 调用侧共用唯一判据）----------------------
    # 定义侧：_generate_method 的 is_ctor 判定
    # 调用侧：MemberAccess 方法调用分支
    # 两侧必须读同一个元组，否则「定义译成 __init__、调用仍发 .构造」会再次分叉
    # （examples/L2_wenyan/学生模块.light:27 就是这么炸的）。
    # `构` 是 L0 v4.0 单字写法（examples/L0_core/06_类_面向对象.light），与
    # `构造` 同义：定义侧 `构 接收 …` 已在 parser_stmt 归一成 __init__，调用侧
    # `父.构(…)` 也必须映射成 super().__init__(…)，否则发出 super().构(…) 运行期
    # AttributeError。三处（super 调用 / obj 调用 / 定义判定）共读本元组。
    _CTOR_NAMES = ('构造', '初始化', '构')

    # ---- self 引用名 -----------------------------------------------------
    # `己` 与 `自` 在 src/parser_expr.py:27 已同为 self 引用登记，codegen 必须
    # 一视同仁：表达式位置、方法形参位置、实参位置三处都要归一成 self，
    # 否则同一个方法里会出现「形参叫 自、方法体里叫 self」两套名字 → NameError。
    _SELF_NAMES = ('己', '自', 'self')

    def _is_self_param(self, param_name) -> bool:
        """形参名是否是 self 引用（己/自/self）。

        方法定义已经无条件注入了 self（见 _generate_method 的 params=['self']），
        所以源码里**显式写出**的 自/己/self 形参必须被吃掉，否则会发射
        `def __init__(self, self, ...)` —— SyntaxError（duplicate argument）。

        R60 任务2 附加项：补 `self`。类体里按 Python 习惯写 `函数 get(self):`
        时，源码 `self` 与自动注入的 `self` 重复 → `def get(self, self)` 静默
        SyntaxError（test_period_in_class_body 只查子串没抓到）。`self` 仅在本
        分支（swallow_self 为真，即方法上下文）生效——模块级 `函数` 不会注入
        self，swallow_self 恒假，不会误吞。
        """
        return isinstance(param_name, str) and param_name in self._SELF_NAMES

    # ---- 复合标识符的成员后缀改写（`的X`）------------------------------

    #
    # lexer 对纯汉字序列不切 `的`（设计；docs/L1_白话体语法规范_v4.0.md:589），
    # 于是 `成绩的项` 抵达 codegen 时是**单个** IDENTIFIER。规范给的落地方式是
    # 「代码生成阶段按白名单把已知属性名拆出来」——白名单条文见
    # docs/L1_白话体语法规范_v4.0.md:591 与 docs/guide/常见问题.md:232
    # （列举 长度 / 首 / 尾 / 键 / 值）。
    #
    # 本表只收「有规范条文或实例依据」的四条：
    #   的长度 -> len(X)        原有行为，docs 明列，全仓 27 处在用
    #   的项   -> X.items()     docs/知识库/最佳实践.md:90 用 `的项` + 项[0]/项[1]（二元组）；
    #                           docs/L2_文言体语法规范_v4.0.md:372/482 的方法形式 `配置.项()`
    #                           搭配 `之为 键, 值`，同为 (k,v) 语义；
    #                           examples/L2_wenyan/学生模块.light:39 `自之成绩的项` + 项[1]
    #   的键   -> X.keys()      docs 白名单明列「键」
    #   的值   -> X.values()    docs 白名单明列「值」
    #
    # **不要**继续往这张表里加没有依据的词。全仓 37255 个 .light 扫描结果显示，
    # 内置函数的**中文具名实参名** → Python 形参名（v7 新单 B）
    #
    # 背景：`排序(学生列表, 依据 = 段(x) 返 -x之取平均分())`
    # （examples/L2_wenyan/主程序.light:58）里 `依据` 是中文写的形参名。
    # `排序` 经 builtin_map 映射成 `sorted` 之后，实参名若原样透传就发射
    # `sorted(xs, 依据=...)` → 运行期 `TypeError: sorted() got an unexpected
    # keyword argument '依据'`。语法过得去、跑起来才炸。
    #
    # 判据严格按「(Python 被调名, 中文实参名)」配对，不做单边的按名替换——
    # 否则任何用户函数只要形参恰好叫 `依据` 就会被改名，那是新的静默错译。
    # 表里只收有实例依据的条目；查不到就原样透传（保持改动前行为，且运行期
    # 会立刻抛 TypeError，不会静默跑出错结果）。
    _BUILTIN_KWARG_NAME_MAP = {
        ('sorted', '依据'): 'key',
        # 逆序 / 倒序 都收：单测 test_multiple_keyword_args 写的是 `倒序`，
        # 漏收就会静默发射 `sorted(xs, 倒序=True)` → 运行期 TypeError。
        ('sorted', '逆序'): 'reverse',
        ('sorted', '倒序'): 'reverse',
    }

    def _kwarg_name(self, py_callee: str, raw_name: str) -> str:
        """把中文具名实参名翻译成内置函数的 Python 形参名；查不到则原样返回。"""
        return self._BUILTIN_KWARG_NAME_MAP.get((py_callee, raw_name), raw_name)

    # ---- A3：数据在前的高阶动词换序 -------------------------------------
    #
    # 规范权威 docs/光明-完整规范文档.md:2553-2554 明列：
    #   源码 `筛选列表条件` 等价 `filter(条件, 列表)`
    #   源码 `映射列表函数` 等价 `map(函数, 列表)`
    # 即光明侧一律「数据在前、函数在后」（谓宾结构：映射「这批数据」用「这个函数」），
    # Python 侧则是 (函数, 可迭代对象)。此前 codegen 按源序直落，
    # `映射([1,2], 接收 数：…)` 发射成 `map([1,2], lambda …)`，
    # 运行期 `TypeError: 'function' object is not iterable`——语法过得去、跑起来才炸。
    #
    # 只对「恰好两个位置实参」换序：
    #   · 单实参是管道式 `数据 -> 映射(函数)`，换序无意义（Pipeline 分支另行拼装）；
    #   · 含具名实参时位置语义已由名字表达，不再动顺序。
    # L-257（T-0209）：`归约`/`折叠` 同为「数据在前、函数在后」的
    # 高阶内置（规范 2554 明列 `映射列表函数` 等价 `map(函数, 列表)`，
    # `归约` 同族），且 3 参形态 `归约(数据, 函数, 初值)` 的初值保持末位。
    _DATA_FIRST_BUILTINS = {'映射': 'map', '筛选': 'filter',
                            '归约': 'functools.reduce', '折叠': 'functools.reduce'}

    def _reorder_data_first_args(self, verb, py_name, shadowed, args):
        """把「数据在前」的光明语序换成 Python 的 (函数, 可迭代对象)。

        第一实参若是 lambda 字面量，说明写的是旧的「函数在前」语序：
        换序后会发射 `map(lambda …, 数据)`，又是一次静默错编。直接编译期报错。

        主线验收补的护栏：只在能**正面判定**语序时才换序——第一实参是数据形态
        （字面量／推导式／范围／带参调用／下标…），或第二实参是函数形态
        （lambda 字面量／已登记的段落名与导入符号）。两侧都判不定就不换序，
        保持源码语序并发编译期告警。

        为什么必须有这条：积木库 blocks_v4/blocks_v5 的 函数映射.light 写的是
        `返回 映射(甲, 输入)`（旧 Python 语序，甲 是函数形参）。无条件换序编成
        `map(输入, 甲)`——参数颠倒，而 map 惰性求值不会立刻抛错，属于本项目
        明令禁止的静默错编，且 ci_eval 的「可运行率」判据完全盖不住它。
        """
        if shadowed or not isinstance(verb, str):
            return args
        if self._DATA_FIRST_BUILTINS.get(verb) != py_name:
            return args
        if any(isinstance(a, KeywordArg) for a in args):
            return args
        # L-257（T-0209）：2 参（映射/筛选/归约/折叠）换序；
        # 3 参仅 `归约`/`折叠`（数据, 函数, 初值），初值保持末位。
        if py_name == 'functools.reduce':
            if len(args) not in (2, 3):
                return args
        elif len(args) != 2:
            return args
        if isinstance(args[0], LambdaExpression):
            raise CodeGenError(
                f"「{verb}」的参数顺序是「数据在前、函数在后」："
                f"请写成 {verb}(数据, 接收 项：…) 而不是 {verb}(接收 项：…, 数据)",
                'ParagraphCall')
        if self._looks_data_arg(args[0]) or self._looks_callable_arg(args[1]):
            return [args[1], args[0]] + list(args[2:])
        self._warn_ambiguous_arg_order(verb)
        return args

    # 数据形态：一眼能看出是「被遍历的东西」而不是函数
    _DATA_SHAPE_NODES = (ListLiteral, TupleLiteral, SetLiteral, DictLiteral,
                         StringLiteral, NumberLiteral, StringInterpolation,
                         ListComprehension, SetComprehension, DictComprehension,
                         RangeExpr, IndexAccess, SliceExpr, BinaryOp)

    def _looks_data_arg(self, arg) -> bool:
        """实参能否**正面判定**为数据形态。判不定一律 False（不猜）。"""
        if isinstance(arg, self._DATA_SHAPE_NODES):
            return True
        # 带实参的调用，其返回值按数据看：映射(范围(1,10), 加倍)
        if isinstance(arg, (ParagraphCall, FunctionCallExpr)):
            return bool(getattr(arg, 'args', None))
        return False

    def _looks_callable_arg(self, arg) -> bool:
        """实参能否**正面判定**为函数形态：lambda 字面量，或已登记的用户函数名。

        `_user_defined_functions` 是单遍生成边走边登记的，所以「先用后定义」的
        段落名判不出来——那种写法落到判不定分支（不换序 + 告警）。宁可少换一次，
        也不静默换错。
        """
        if isinstance(arg, LambdaExpression):
            return True
        if isinstance(arg, ParagraphCall) and getattr(arg, 'args', None):
            return False
        name = getattr(arg, 'name', None)
        return isinstance(name, str) and name in self._user_defined_functions

    # ── LH-30：属性与方法同名（静默覆盖）的诊断 ────────────────────────────── #
    @staticmethod
    def _iter_ast_nodes(node):
        """深度遍历 AST 子树（只认有 __slots__ 的节点 / 节点列表）。"""
        stack = [node]
        while stack:
            cur = stack.pop()
            yield cur
            for slot in getattr(type(cur), '__slots__', ()) or ():
                val = getattr(cur, slot, None)
                if isinstance(val, list):
                    stack.extend(x for x in val if hasattr(type(x), '__slots__'))
                elif hasattr(type(val), '__slots__'):
                    stack.append(val)

    @staticmethod
    def _self_attr_of(node):
        """从 `设 己.X 为 …` / `己.X 为 …` 这类节点里取出 X；不是的话返回 None。"""
        name = None
        if isinstance(node, VarDecl):
            name = node.name
        elif isinstance(node, Assignment):
            target = getattr(node, 'target', None)
            name = getattr(target, 'name', None)
            if name is None and isinstance(target, MemberAccess):
                base = getattr(getattr(target, 'obj', None), 'name', None)
                if base in ('己', '自', 'self'):
                    return target.member
                return None
        if not isinstance(name, str):
            return None
        for prefix in ('己.', '自.', 'self.'):
            if name.startswith(prefix) and len(name) > len(prefix) and '.' not in name[len(prefix):]:
                return name[len(prefix):]
        return None

    def _warn_method_attr_collision(self, class_stmt) -> None:
        """类里「方法名」与「己.<同名> 数据属性」撞车 → 编译期告警。

        LH-30（lighthive 第三轮踩到，P0 级静默）：光明的属性和方法共用一个命名
        空间，`设 己.状态 为 字典` 会顶掉 `段落 状态:`，此后 `己.状态()` 抛
        `'dict' object is not callable` —— 编译期一点提示都没有，错误信息也
        完全不提「名字冲突」，实际排查时先怀疑了线程、又怀疑了 JSON。

        这里在编译期把这种写法点出来（告警而非报错：既有代码可能真的这么写，
        直接判错会波及无关仓；但新写代码应当立刻看到）。
        """
        methods = getattr(class_stmt, 'methods', None) or []
        method_names = {getattr(m, 'name', None) for m in methods} - {None}
        if not method_names:
            return

        hits = {}
        for method in methods:
            body = getattr(method, 'statements', None) or getattr(method, 'body', None) or []
            for stmt in body:
                for node in self._iter_ast_nodes(stmt):
                    attr = self._self_attr_of(node)
                    if attr and attr in method_names:
                        hits.setdefault(attr, getattr(method, 'name', '?'))

        for attr, setter in hits.items():
            sys.stderr.write(
                f"[光明·告警] 类 {getattr(class_stmt, 'name', '?')}：方法「{attr}」与数据属性"
                f"「己.{attr}」同名（{setter} 里给己.{attr} 赋了值）。\n"
                f"            光明的属性与方法共用一个命名空间，赋值会**顶掉方法**，"
                f"之后 `己.{attr}()` 会抛 'dict'/'int' object is not callable，"
                f"编译期不再有其它提示。\n"
                f"            请给其中一个改名（如数据属性叫 己.{attr}值）。\n")

    def _warn_ambiguous_arg_order(self, verb: str) -> None:
        """语序判不定时告警。同一动词只报一次，避免刷屏。"""
        seen = getattr(self, '_arg_order_warned', None)
        if seen is None:
            seen = set()
            self._arg_order_warned = seen
        if verb in seen:
            return
        seen.add(verb)
        sys.stderr.write(
            f"[光明·告警] 「{verb}」的两个实参都判不定语序（都是裸名字），"
            f"已按源码语序原样发射、未做「数据在前」换序。"
            f"若本意是数据在前，请把函数实参写成 lambda 或已声明的段落名以消歧。\n")



    # 高频 `的X` 后缀绝大多数是**用户自己的标识符**而非成员访问：
    #   的量 17（物质的量）、的额 16（标的额）、的幂 8（数学十的幂）、
    #   的大小 6（集合差集的大小）、的第几天 6（年中的第几天）、的物变化 6（标的物变化）、
    #   的个数 3（比当前小的个数）……
    # 把它们纳入改写会把正常变量/函数名直接编坏。
    _MEMBER_SUFFIX_MAP = (
        ('的长度', 'len({o})'),
        ('的项', '{o}.items()'),
        ('的键', '{o}.keys()'),
        ('的值', '{o}.values()'),
    )

    def _is_known_binding(self, name: str) -> bool:
        """名字是否已经是一个「用户自己声明过的名字」。

        用于 `的X` 后缀改写的否决判据：如果整个 `X的Y` 本身就是用户声明的
        变量/字段/形参/函数名，那它是一个普通标识符，绝不能再拆成成员访问。

        为什么必须有这条：`设 目的项 = 5` 后 `打印 目的项` 在加这条之前实测发射
        `目的项 = 5` + `print(目.items())`（.scratch/probe_out.txt:C8）——赋值侧
        按整名发、读取侧按后缀拆，两侧对不上。`目` 通常未定义所以是 NameError，
        但只要恰好存在一个叫 `目` 的名字，就变成「能编译、语义全错」的静默错译。
        全仓 37255 个 .light 实测没有 `目的项/目的` 这类名字（.scratch/de_scan.txt
        C 节），所以这条判据在本仓不改变任何现有产物，纯属护栏。
        """
        if not isinstance(name, str) or not name:
            return False
        return (name in self._local_variables
                or name in self._class_attr_names
                or name in self._current_method_params
                or name in self._user_defined_functions)

    def _split_member_suffix(self, name: str):
        """拆复合标识符的成员后缀。

        命中返回 (对象部分原名, 输出模板)，模板用 `{o}` 占位对象代码；
        不命中返回 None。要求对象部分非空——`的项` 这种整体就是后缀的名字
        不改写（否则会发射出 `.items()` 这种半截表达式）。
        """
        if not isinstance(name, str):
            return None
        # 整名就是用户声明过的名字 -> 普通标识符，不拆（见 _is_known_binding）
        if self._is_known_binding(name):
            return None
        for suffix, tmpl in self._MEMBER_SUFFIX_MAP:
            if name.endswith(suffix) and len(name) > len(suffix):
                obj = name[:-len(suffix)]
                # 对象部分不能以 `.` 收尾（如 `己.的项`），那不是成员访问
                if obj and not obj.endswith('.'):
                    return obj, tmpl
        return None

    def _match_orphan_suffix_call(self, expr):
        """成员访问被 lexer 切碎后错吞成"方法调用"的 `的X` 后缀修复。

        背景（实测取证，见 .scratch/report_annot_member.md）：lexer 对纯汉字
        序列本不切 `的`，但当尾巴前的名字（如 `成绩`）已作为类字段登记进符号表
        时，`成绩的项` 会被切成 IDENTIFIER(成绩) + IDENTIFIER(的项) 两个 token
        （实测 .scratch/lex_prog.txt:S1 与 S2 对照）。于是 `自之成绩的项` 被
        parser_expr.py:2606-2625 的无括号成员调用分支解析成
        MemberAccess(obj=自, member=成绩, is_method_call=True, args=[Id(的项)])
        ——`的项` 被当成了唯一实参。直接发射就是 `self.成绩(的项)`：
        Python 能编译，运行期才炸（AttributeError / 把 dict 当函数调）。

        这里不另起一套后缀表，而是复用 Identifier / 属性访问两条路径共用的
        _MEMBER_SUFFIX_MAP：只要唯一实参**整体**是某个已知后缀 token
        （的项/的长度/的键/的值），就判定这是 `obj.member的X` 的成员后缀访问，
        按同一套模板把 `obj.member` 折进去。命中返回产物字符串，否则 None。

        安全性：全仓 37255 个 .light 扫描（.scratch/de_scan.txt）确认，
        `的项/的长度/的键/的值` 从不作为独立标识符出现（一旦独立就会被切开），
        故「唯一实参恰好整体等于后缀」只可能来自这条切分假象，不会误伤真实实参。
        """
        args = getattr(expr, 'args', None) or []
        if len(args) != 1:
            return None
        arg = args[0]
        arg_name = getattr(arg, 'name', None)
        if not isinstance(arg_name, str):
            return None
        for suffix, tmpl in self._MEMBER_SUFFIX_MAP:
            if arg_name == suffix:
                obj = self._generate_expr(expr.obj)
                member = self._sanitize_name(expr.member)
                return tmpl.format(o=f"{obj}.{member}")
        return None


    def _map_self_prefix(self, name: str) -> str:
        """把 `己.X` / `自.X`（以及裸 `己`/`自`）里的 self 引用名换成 `self`。

        不做类属性 self. 注入，只管「已经带点的 self 引用前缀」这一件事，
        供 VarDecl 赋值目标与 ParagraphCall 粘连方法名两处共用——它们拿到的
        已经是折叠好的带点名字，不能再走 _resolve_identifier_name 的类属性分支
        （否则 `己.x` 会被当成类属性名再套一层 self.）。
        """
        if not isinstance(name, str):
            return name
        # L-053：己/自 仅在类方法内是 self 引用；类外（模块级/普通函数）是普通标识符。
        # 写入侧 VarDecl（_generate_var_decl:1630）曾无条件映射，导致 `设 己 为 42`
        # 被编成 `self = 42`，而读取侧（_resolve_identifier_name）保留 `己` → 运行期
        # NameError。加 _in_class_method 门禁后两端口径一致；3162/3949 调用点本就带
        # 门禁，不受影响。
        if not self._in_class_method:
            return name
        for sref in self._SELF_NAMES:
            if name == sref:
                return 'self'
            if name.startswith(sref + '.'):
                return 'self.' + name[len(sref) + 1:]
        return name

    def _resolve_identifier_name(self, raw_name: str) -> str:
        """把光明标识符原名解析成 Python 名（含类方法内的 self 归一）。

        与 Identifier 分支共用：后缀改写拆出的「对象部分」也必须走这里，
        否则 `己之成绩的项` 会漏出裸 `己`（NameError）。
        """
        # R72-A（L-172）：块级作用域读取位——`令` 声明的块内变量在内层优先，
        # 命中块栈（或闭包携带的外层块映射）即发射 mangled 名。放在 self 归一/
        # 类属性判定之前：块级变量是当前作用域最内层绑定，必须赢过它们。
        _block_mangled = self._resolve_block_scope_name(raw_name)
        if _block_mangled is not None:
            return _block_mangled
        name = self._sanitize_name(raw_name)
        # 己/自 → self（仅在类方法中），己.attr / 自.attr → self.attr
        if self._in_class_method:
            mapped = self._map_self_prefix(name)
            if mapped != name:
                return mapped
            # R59 任务1：粘连 self 前缀 `己X`/`自X` 的**读取位**展开。
            # 词法层把 `己姓名` 整词成单个 IDENTIFIER（`己`/`自` 是高频构词字，不升
            # 保留字），写入位 `己姓名 为 …` 由 SelfAssignment 通路正确落成
            # `self.姓名 = …`；读取位（实参/返回/表达式）此前无任何一层展开 →
            # 运行期 `name '己姓名' is not defined`。
            # 仅当「去掉前缀后的剩余部分 ∈ 本类属性名集合」才展开，避免把无关标识符
            # （恰好以 己/自 起头）误改成成员访问。
            for _sref in self._SELF_NAMES:
                if name.startswith(_sref) and len(name) > len(_sref):
                    _rest = name[len(_sref):]
                    if _rest in self._class_attr_names:
                        return f"self.{_rest}"

        # 类方法中，如果引用的是类属性且不是参数名，添加 self. 前缀
        if (self._in_class_method and raw_name in self._class_attr_names
                and raw_name not in self._current_method_params):
            return f"self.{name}"
        return name

    @staticmethod
    def _is_bare_paragraph_ref(arg) -> bool:
        """零参且源码无括号的 ParagraphCall —— 中文动词名被当作值引用。

        `映射([1,2,3], 加倍)` 里的「加倍」是普通 Identifier，发射裸名即可；但
        「求和」「长度」这类 keywords.py 里登记过的动词名，parser 一律做成零参
        ParagraphCall（见 :4434 的注释）。带括号的真调用 `求和()` 不能算引用，
        否则 `归约(数据, 求和(), 初值)` 会被静默改写语义。
        """
        return (isinstance(arg, ParagraphCall)
                and not getattr(arg, 'args', None)
                and not getattr(arg, '带括号', False))

    def _gen_paragraph_ref(self, arg) -> str:
        """把零参裸 ParagraphCall 发射成 Python 可调用对象名（不追加括号）。

        名字解析与 :4390 的 ParagraphCall 分支同源：块级作用域 mangle、类内
        self 前缀、局部变量遮蔽、内置映射、用户段落名。只用于「函数作值」的位置。
        用户自定义段落与内置同名时（`段落 求和(a,b)` 覆盖内置「求和」），
        `_user_defined_functions` 已登记该名，返回裸段落名而非内置别名。
        """
        name = self._sanitize_name(arg.name)
        mangled = self._resolve_block_scope_name(arg.name)
        if mangled is not None:
            return f"({mangled})" if mangled.startswith('lambda ') else mangled
        if self._in_class_method and isinstance(arg.name, str):
            name = self._map_self_prefix(arg.name)
        shadowed = self._shadows_builtin(arg.name)
        if (not shadowed and arg.name in self.builtin_map
                and arg.name not in self._user_defined_functions):
            return self.builtin_map[arg.name]
        if self._in_class_method and arg.name in self._class_method_names:
            return f"self.{name}"
        return name

    def _gen_call_arg(self, arg, py_callee: str = None) -> str:
        """生成单个调用实参片段（位置实参 / 具名实参 / 星号解包）。

        `py_callee` 是**本调用翻译后的 Python 被调名**（如 `排序` → `sorted`），
        只用于查 `_BUILTIN_KWARG_NAME_MAP` 把中文具名实参名翻成 Python 形参名。
        缺省 `None` 表示该处拿不到被调名（用户函数调用、星号解包等），
        此时具名实参名原样透传——与改动前行为一致。

        —— R74 任务B（B-1 具名实参名翻译永远不生效）——

        旧实现在具名实参分支写死 `self._kwarg_name('', arg.name)`：第一个实参传
        空串，而查询表的键是 `(Python 被调名, 中文实参名)` 二元组，空串**永远
        命中不了**，于是 `排序(学生列表, 依据 = 键函数)` 一律发射
        `sorted(学生列表, 依据=键函数)`——语法过得去，运行期
        `TypeError: sorted() got an unexpected keyword argument '依据'`。
        修法：由调用点把翻译后的被调名传进来，本方法不再自己猜。

        —— R72 任务D（G-07 星号解包）——

        parser 的 `_try_parse_unpack_arg` 用 `KeywordArg('*', expr)` /
        `KeywordArg('**', expr)` 承载解包实参（复用 KeywordArg 的 name/value 结构，
        name 只是 '*' 或 '**' 的标记）。这里识别该标记后发成 Python 的
        `*expr` / `**expr`。

        与既有具名实参的边界是**结构性**的：`名 = 值` 的 name 由 IDENTIFIER/KEYWORD
        token 拼接而来，永不含 `*`；而本方法只在 name ∈ {'*', '**'} 时按解包处理。
        故不含 `*` 的旧输入产物逐字节不变。

        集中在一处生成，避免五条实参遍历各自再写一遍（同 `_translate_args` 的
        单点化思路，见 code_generator_unified.py）。
        """
        if isinstance(arg, KeywordArg) and arg.name in ('*', '**'):
            return f"{arg.name}{self._generate_expr(arg.value)}"
        if isinstance(arg, KeywordArg):
            return f"{self._kwarg_name(py_callee or '', arg.name)}={self._generate_expr(arg.value)}"
        return self._generate_expr(arg)

    def _sanitize_name(self, name: str) -> str:
        """清理名称（转换为合法Python标识符）"""
        # 中文变量名在Python3中是合法的
        # 但为了更好的兼容性，可以选择转拼音或保留中文
        
        # 如果名称以ASCII数字开头，加前缀"_"
        if name and '0' <= name[0] <= '9':
            return f"_{name}"
        
        # 简单方案：保留中文
        return name
    
    def _render_destructure_targets(self, stmt) -> str:
        """渲染解构赋值的目标串（R72 任务B，G-05）。

        - `stmt.targets` 为 None（或空）→ 旧路径：叶名以 ', ' 连接。
          既有 `设 甲, 乙 为 …` / `设 (甲, 乙) 为 …` 的产物逐字节不变。
        - 否则按结构化目标表还原字面形态：`*余`（星号 rest）、`(a, b)` / `[a, b]`
          （嵌套分组），每个**叶子名**单独过 _sanitize_name。
        - 单元素 rest 目标补尾逗号：Python 里 `*余 = x` 是 SyntaxError，
          `*余, = x` 才合法（`(*余) = x` 同样非法，故分组内也照此处理）。
        """
        targets = getattr(stmt, 'targets', None)
        if not targets:
            return ', '.join(self._sanitize_name(v) for v in stmt.variables)
        rendered = ', '.join(self._render_destructure_target(t) for t in targets)
        if len(targets) == 1 and rendered.startswith('*'):
            rendered += ','
        return rendered

    def _render_destructure_target(self, target) -> str:
        """递归渲染单个解构目标（str 名 / '*名' / ('('|'[', [子目标…])）。"""
        if isinstance(target, tuple) and len(target) == 2:
            open_ch, sub = target
            close_ch = ')' if open_ch == '(' else ']'
            inner = ', '.join(self._render_destructure_target(s) for s in sub)
            if len(sub) == 1 and isinstance(sub[0], str) and sub[0].startswith('*'):
                inner += ','
            return f"{open_ch}{inner}{close_ch}"
        if isinstance(target, str):
            if target.startswith('*'):
                return '*' + self._sanitize_name(target[1:])
            return self._sanitize_name(target)
        return str(target)

    def _generate_import_stmt(self, stmt: ImportStmt):
        """生成导入语句
        
        支持三种语言前缀：
        - None: 光明标准库（中文模块名映射到 stdlib 路径）
        - 'python': Python 第三方库（直接 import 原名）
        - 'c': C 语言库（通过 ctypes/FFI 加载）
        """
        module_name = stmt.module_name
        
        # Python 第三方库导入：直接 import 原名
        if getattr(stmt, 'language', None) == 'python':
            if stmt.symbols:
                symbols_str = ', '.join(stmt.symbols)
                if stmt.alias:
                    self._add_line(f"from {module_name} import {symbols_str} as {stmt.alias}")
                    self._imported_symbols.add(stmt.alias)
                else:
                    self._add_line(f"from {module_name} import {symbols_str}")
                    for symbol in stmt.symbols:
                        self._imported_symbols.add(symbol)
            else:
                if stmt.alias:
                    self._add_line(f"import {module_name} as {stmt.alias}")
                    self._imported_symbols.add(stmt.alias)
                else:
                    self._add_line(f"import {module_name}")
                    self._imported_symbols.add(module_name)
            # 处理多模块导入
            if hasattr(stmt, 'extra_modules') and stmt.extra_modules:
                for extra_mod, extra_alias in stmt.extra_modules:
                    if extra_alias:
                        self._add_line(f"import {extra_mod} as {extra_alias}")
                        self._imported_symbols.add(extra_alias)
                    else:
                        self._add_line(f"import {extra_mod}")
                        self._imported_symbols.add(extra_mod)
            return
        
        # C 语言库导入：通过 ctypes 加载共享库
        if getattr(stmt, 'language', None) == 'c':
            if stmt.symbols:
                # from 模块导入符号 → 声明 ctypes 函数
                symbols_str = ', '.join(stmt.symbols)
                self._add_line(f"# 导入 C 库 {module_name} 的符号: {symbols_str}")
                # 尝试通过 ctypes 加载
                self._add_line(f"try:")
                self._add_line(f"    _c_lib_{module_name} = ctypes.CDLL('{module_name}')")
                self._add_line(f"except:")
                self._add_line(f"    _c_lib_{module_name} = None")
                for symbol in stmt.symbols:
                    if stmt.alias:
                        self._add_line(f"{stmt.alias}_{symbol} = getattr(_c_lib_{module_name}, '{symbol}', None) if _c_lib_{module_name} else None")
                        self._imported_symbols.add(f"{stmt.alias}_{symbol}")
                    else:
                        self._add_line(f"_c_{module_name}_{symbol} = getattr(_c_lib_{module_name}, '{symbol}', None) if _c_lib_{module_name} else None")
                        self._imported_symbols.add(symbol)
            else:
                self._add_line(f"# 导入 C 库: {module_name}")
                self._add_line(f"try:")
                self._add_line(f"    _c_lib_{module_name} = ctypes.CDLL('{module_name}')")
                self._add_line(f"except:")
                self._add_line(f"    _c_lib_{module_name} = None")
                if stmt.alias:
                    self._add_line(f"{stmt.alias} = _c_lib_{module_name}")
                    self._imported_symbols.add(stmt.alias)
                else:
                    self._imported_symbols.add(module_name)
            return
        
        # 光明标准库导入：使用模块名映射转换中文模块名
        # 1. 先查 lightpub 加载器（支持 "标准文件系统" / "文件系统" 等导入名）
        mapped_module = self._resolve_lightpub_import(module_name)
        # 2. 如果 lightpub 没有命中，回退到内置模块名映射
        if mapped_module is None:
            mapped_module = self.module_name_map.get(module_name, module_name)
        # 3. 纯光明 stdlib 模块：Python 侧用 _light_<名> 别名导入，规避与 CPython
        #    同名标准库模块（re/sys/time/inspect…）的 sys.modules 缓存冲突
        #    （`from re import re_编译` 在 CPython re 已缓存时直接 ImportError）。
        #    只对「Python 腿真实现」的纯光明模块生效（_PYTHON_LEG_PURE_LIGHT_ALIAS）：
        #    sys/time/inspect 等原生腿最小面不在其列，Python 腿必须命中真模块。
        #    lightpub 桥接路径（stdlib.lightpub.X）不走别名，保持既有路由。
        if mapped_module and not mapped_module.startswith('stdlib.lightpub.') \
                and module_name in _PYTHON_LEG_PURE_LIGHT_ALIAS \
                and self._stdlib_light_is_pure(module_name) \
                and stmt.symbols:
            mapped_module = '_light_' + module_name

        if stmt.symbols:
            # 从...导入：from 数学 import 平方根, 幂
            symbols_str = ', '.join(stmt.symbols)
            if stmt.alias:
                if mapped_module:
                    self._add_line(f"from {mapped_module} import {symbols_str} as {stmt.alias}")
                else:
                    self._add_line(f"import {symbols_str} as {stmt.alias}")
                self._imported_symbols.add(stmt.alias)
            else:
                if mapped_module:
                    self._add_line(f"from {mapped_module} import {symbols_str}")
                else:
                    self._add_line(f"import {symbols_str}")
                # 追踪导入的符号
                for symbol in stmt.symbols:
                    self._imported_symbols.add(symbol)
        else:
            # 导入整个模块：import 数学
            if stmt.alias:
                self._add_line(f"import {mapped_module} as {stmt.alias}")
                self._imported_symbols.add(stmt.alias)
            elif mapped_module and mapped_module.startswith('stdlib.lightpub.'):
                # 2026-08-21：桥接模块路径是带点的（stdlib.lightpub.X），
                # 裸 `import stdlib.lightpub.X` 只把 `stdlib` 绑进命名空间，
                # 后续 `X.某函数()` 必然 NameError——`导入 HTTP客户端` 一直是
                # 「导入不报错、一用就崩」。补一个 as 别名，绑定回光明里的模块名。
                # 判据刻意收窄到 lightpub 前缀：泛化成「含点就加别名」会把
                # `导入 os.path` 编成 `import os.path as os.path`（语法错误）。
                local_name = module_name[2:] if module_name.startswith('标准') else module_name
                self._add_line(f"import {mapped_module} as {local_name}")
                self._imported_symbols.add(local_name)
            else:
                self._add_line(f"import {mapped_module}")
                self._imported_symbols.add(module_name)
        
        # 处理多模块导入（extra_modules）
        if hasattr(stmt, 'extra_modules') and stmt.extra_modules:
            for extra_mod, extra_alias in stmt.extra_modules:
                mapped_extra = self.module_name_map.get(extra_mod, extra_mod)
                # 额外模块只有 import 形式（导入 X, Y 中的 Y），不走纯光明别名：
                # `导入 re` 必须命中 CPython re（代码用 re.compile），别名化会生成
                # `import _light_re` 导致 re 未定义。纯光明别名仅对 `从 re 导入 X`
                # （from import，有 symbols）生效，见上方主模块逻辑。
                if extra_alias:
                    self._add_line(f"import {mapped_extra} as {extra_alias}")
                    self._imported_symbols.add(extra_alias)
                else:
                    self._add_line(f"import {mapped_extra}")
                    self._imported_symbols.add(extra_mod)
    
    def _generate_import_statement(self, stmt):
        """生成 ast_nodes.py 的 ImportStatement"""
        module_name = stmt.module
        
        # 使用模块名映射转换中文模块名
        mapped_module = self.module_name_map.get(module_name, module_name)
        
        if stmt.names:
            # from module import names
            names_str = ', '.join(stmt.names)
            if mapped_module:
                self._add_line(f"from {mapped_module} import {names_str}")
            else:
                self._add_line(f"import {names_str}")
            for name in stmt.names:
                self._imported_symbols.add(name)
        else:
            # import module
            self._add_line(f"import {mapped_module}")
            self._imported_symbols.add(module_name)
    
    def _stdlib_light_is_pure(self, module_name: str) -> bool:
        """判断光明模块名对应的 stdlib/<名>.light 是否为「纯光明实现」。

        纯光明模块在 Python 侧用 `_light_<名>` 别名导入，避免与 CPython
        同名标准库模块（re/sys/time/inspect…）在 sys.modules 里的缓存抢名：
        `from re import re_编译` 在 CPython re 已缓存时直接命中缓存而
        ImportError，sys.meta_path 上的导入钩子根本轮不到。
        """
        try:
            bases = []
            if self._stdlib_dir:
                bases.append(self._stdlib_dir)
            bases.append(os.path.join(os.path.dirname(os.path.dirname(__file__)), 'stdlib'))
            for base in bases:
                if not base or not os.path.isdir(base):
                    continue
                light_file = os.path.join(base, module_name + '.light')
                if not os.path.isfile(light_file):
                    continue
                try:
                    with open(light_file, 'r', encoding='utf-8') as fh:
                        head = fh.readline() + fh.readline()
                    return '纯光明实现' in head
                except OSError:
                    return False
        except Exception:
            pass
        return False

    def _resolve_lightpub_import(self, module_name: str):
        """
        通过 lightpub 加载器解析导入名，返回 Python 模块名。
        
        解析顺序：
        1. lightpub P0 包 → get_stdlib_bridge() 返回 Python 模块名
        2. lightpub P1/P2 包 → 返回 "stdlib.lightpub.<包名>"（桥接模块路径）
        3. 未命中 → 返回 None（回退到 module_name_map）

        2026-08-21：P2 原本没有任何分支，直接掉到函数末尾 return None，于是
        `导入 YAML` 被恒等映射成 `import YAML`，去 stdlib/ 根目录找 YAML.py——
        那里没有，`stdlib/lightpub/YAML.py` 才有，但没人生成这个前缀。
        109 个包里 102 个是 P2，等于绝大多数 lightpub 包从来就导不进来。
        这里给 P2 补上路由。

        但**根目录优先**：同一个中文名下可能同时存在
        `stdlib/字符串处理.py`（功能完整，有 大写/长度）和
        `stdlib/lightpub/字符串处理.py`（桥接版，API 更窄）。补路由的第一版
        无条件改道 lightpub，把 examples/L0_core/10_导_模块导入.light 跑红了
        （`module 'stdlib.lightpub.字符串处理' has no attribute '大写'`）——
        等于给每个「名字在根目录也存在」的 P2 包偷偷换了实现。
        受影响的是 XML / 哈希 / 字符串处理 / 数据结构 / 线程 这 5 个。

        所以要探测文件是否存在。这里确实是 codegen 阶段摸文件系统，
        但摸的是 `stdlib/`——它随编译器一起发布，不是用户机器上的变量，
        不构成「同一份源码在不同机器编出不同 Python」。而不探测的代价是
        静默换实现，比这点不确定性严重得多。
        """
        try:
            import sys
            import os
            # 确保 stdlib 目录在 path 中。R100 路 B：这里必须 append 而非 insert(0)——
            # 本函数在**编译期**被每个 import 语句触发，insert(0) 会把编译器自带
            # stdlib 抢到宿主 sys.path 最前，运行期 `from Base64 import …` 等顶层
            # stdlib 导入全部命中编译器仓的模块（而非宿主自带的同名模块，如
            # lightharness/stdlib/Base64.py 的 L-027 修复版），宿主 stdlib 被静默
            # 遮蔽。lightpub 解析只需要本目录可导入（`from lightpub import …`），
            # 不需要优先级，故 append。
            stdlib_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'stdlib')
            if stdlib_dir not in sys.path:
                sys.path.append(stdlib_dir)
            from lightpub import resolve_import, get_stdlib_bridge
            
            pkg_info = resolve_import(module_name)
            if pkg_info is None:
                return None
            
            priority = pkg_info.get('priority', 'P2')
            
            # P0: 已有 stdlib 实现，桥接到 Python 模块
            if priority == 'P0':
                # 去掉"标准"前缀后查找桥接
                real_name = module_name[2:] if module_name.startswith('标准') else module_name
                bridge = get_stdlib_bridge(real_name)
                if bridge:
                    return bridge
                # 没有桥接映射时，用真实包名作为 Python 模块名
                return real_name
            
            # P1 / P2: 桥接模块放在 stdlib/lightpub/ 下。但根目录同名模块优先——
            # 见上面 docstring 里 字符串处理 的踩坑。
            if priority in ('P1', 'P2'):
                # 去掉"标准"前缀后得到真实包名
                real_name = module_name[2:] if module_name.startswith('标准') else module_name
                if self._stdlib_root_has(real_name):
                    return real_name
                return 'stdlib.lightpub.' + real_name
        except Exception:
            pass
        return None

    @staticmethod
    def _stdlib_root_has(name: str) -> bool:
        """stdlib/ 根目录是否已有同名模块（.py 或 .light）。"""
        import os
        stdlib_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'stdlib')
        return (os.path.isfile(os.path.join(stdlib_dir, name + '.py'))
                or os.path.isfile(os.path.join(stdlib_dir, name + '.light')))

    
    def _is_chinese(self, text: str) -> bool:
        """判断字符串是否包含中文"""
        for char in text:
            if '\u4e00' <= char <= '\u9fff':
                return True
        return False
    
    def _generate_export_stmt(self, stmt: ExportStmt):
        """生成导出语句"""
        if stmt.symbols == ['*']:
            # 导出全部：生成 __all__ 包含所有函数
            # 注意：这需要在编译器中收集所有函数名
            # 简化处理：生成注释
            self._add_line("# 导出全部")
        else:
            # 导出指定符号：生成 __all__ 列表
            symbols_str = ', '.join(f"'{s}'" for s in stmt.symbols)
            self._add_line(f"__all__ = [{symbols_str}]")

    # =========================================================================
    # C FFI 代码生成方法
    # =========================================================================

    # FFI 基本类型映射：光明类型 → ctypes 类型表达式
    _ffi_type_map = {
        '整数': 'ctypes.c_int',
        '小数': 'ctypes.c_double',
        '浮数': 'ctypes.c_double',
        '文本': 'ctypes.c_char_p',
        '串': 'ctypes.c_char_p',
        '布尔': 'ctypes.c_bool',
        '空': 'ctypes.c_void_p',
        '数': 'ctypes.c_double',
        '无': 'None',
    }

    # 用户自定义 FFI 类型名 → 生成的 Python 类型表达式
    # 在 _generate_ffi_struct_def / _union_def / _funcptr_def / _typedef_def 中注册
    _ffi_user_types: Dict[str, str] = {}

    def _get_ffi_type(self, type_name: str) -> str:
        """解析 FFI 类型名 → ctypes 类型表达式。
        优先查找基本类型映射，再查找用户自定义类型。
        """
        if type_name in self._ffi_type_map:
            return self._ffi_type_map[type_name]
        if type_name in self._ffi_user_types:
            return self._ffi_user_types[type_name]
        # 未知类型：回退到 void*
        return 'ctypes.c_void_p'

    def _generate_ffi_load_library(self, stmt: FFILoadLibrary):
        """生成加载动态库代码"""
        path = stmt.library_path
        alias = self._sanitize_name(stmt.alias)
        self._add_line(f"# 加载动态库: {path}")
        self._add_line(f"{alias} = ctypes.CDLL({repr(path)})")

    def _generate_ffi_function_decl(self, stmt: FFIFunctionDecl):
        """生成外部函数声明"""
        name = self._sanitize_name(stmt.name)
        library_alias = self._sanitize_name(stmt.library_alias)
        c_name = stmt.c_name or stmt.name

        # 确定参数类型和返回类型
        arg_types = []
        for p in stmt.params:
            light_type = p.get('type', '整数')
            ctype = self._get_ffi_type(light_type)
            arg_types.append(ctype)

        restype = 'None'
        if stmt.return_type:
            restype = self._get_ffi_type(stmt.return_type)

        # 生成 ctypes 函数绑定
        self._add_line(f"# 外部函数声明: {c_name}({', '.join(p['name'] for p in stmt.params)})")
        if library_alias:
            self._add_line(f"_{name}_ffi = {library_alias}.{c_name}")
            if arg_types:
                arg_types_str = ', '.join(arg_types)
                self._add_line(f"_{name}_ffi.argtypes = [{arg_types_str}]")
            self._add_line(f"_{name}_ffi.restype = {restype}")

        # 生成包装函数，处理类型转换
        params_str = ', '.join(self._sanitize_name(p['name']) for p in stmt.params)
        param_names = [self._sanitize_name(p['name']) for p in stmt.params]

        self._add_line(f"def {name}({params_str}):")
        self.indent_level += 1
        # 类型转换：文本类型需要 encode
        for i, p in enumerate(stmt.params):
            pname = self._sanitize_name(p['name'])
            ptype = p.get('type', '')
            if ptype in ('文本', '串'):
                self._add_line(f"{pname}_c = {pname}.encode('utf-8') if isinstance({pname}, str) else {pname}")
        # 调用 FFI 函数
        args_pass = []
        for i, p in enumerate(stmt.params):
            pname = self._sanitize_name(p['name'])
            ptype = p.get('type', '')
            if ptype in ('文本', '串'):
                args_pass.append(f"{pname}_c")
            else:
                args_pass.append(pname)
        args_str = ', '.join(args_pass)
        self._add_line(f"_result = _{name}_ffi({args_str})")
        # 返回类型转换：c_char_p 需要 decode
        if stmt.return_type in ('文本', '串'):
            self._add_line(f"return _result.decode('utf-8') if _result else ''")
        else:
            self._add_line("return _result")
        self.indent_level -= 1
        self._add_line("")

    def _generate_ffi_struct_def(self, stmt: FFIStructDef):
        """生成外部结构体定义"""
        name = self._sanitize_name(stmt.name)
        fields_code = []
        for f in stmt.fields:
            fname = self._sanitize_name(f['name'])
            ftype = self._get_ffi_type(f['type'])
            fields_code.append(f"('{fname}', {ftype})")
        fields_str = ', '.join(fields_code)
        self._add_line(f"# 外部结构体: {name}")
        self._add_line(f"class {name}(ctypes.Structure):")
        self.indent_level += 1
        self._add_line(f"_fields_ = [{fields_str}]")
        self.indent_level -= 1
        self._add_line("")
        # 注册到用户自定义类型表，供后续使用（如作为函数参数/返回类型、嵌套结构体字段）
        self._ffi_user_types[stmt.name] = name
        # 也注册到运行时类型注册表，供 获取类型() 在运行时查找
        self._add_line(f"_light_ffi.注册类型('{stmt.name}', {name})")

    def _generate_ffi_callback_def(self, stmt: FFICallbackDef):
        """生成外部回调类型定义"""
        name = self._sanitize_name(stmt.name)
        arg_types = []
        for p in stmt.params:
            light_type = p.get('type', '整数')
            ctype = self._get_ffi_type(light_type)
            arg_types.append(ctype)
        restype = 'None'
        if stmt.return_type:
            restype = self._get_ffi_type(stmt.return_type)
        arg_types_str = ', '.join(arg_types)
        self._add_line(f"# 外部回调类型: {name}")
        self._add_line(f"{name} = ctypes.CFUNCTYPE({restype}, {arg_types_str})")
        self._add_line("")
        # 注册回调类型，供函数声明等使用
        self._ffi_user_types[stmt.name] = name
        self._add_line(f"_light_ffi.注册类型('{stmt.name}', {name})")

    def _generate_ffi_create_array(self, stmt: FFICreateArray):
        """生成创建数组代码"""
        base_type = stmt.base_type
        ctype = self._get_ffi_type(base_type)
        size = self._generate_expr(stmt.size)
        name = self._sanitize_name(stmt.base_type)
        self._add_line(f"# 创建数组: {base_type}[{size}]")
        self._add_line(f"_ffi_arr_{name} = ({ctype} * {size})()")
        self._add_line("")

    def _generate_ffi_set_array_element(self, stmt: FFISetArrayElement):
        """生成设置数组元素代码"""
        arr = self._sanitize_name(stmt.array)
        idx = self._generate_expr(stmt.index)
        val = self._generate_expr(stmt.value)
        self._add_line(f"{arr}[{idx}] = {val}")

    def _generate_ffi_alloc_memory(self, stmt: FFIAllocMemory):
        """生成分配内存代码"""
        size = self._generate_expr(stmt.size)
        self._add_line(f"# 分配内存: {size} 字节")
        self._add_line(f"_ffi_mem = ctypes.create_string_buffer({size})")

    def _generate_ffi_free_memory(self, stmt: FFIFreeMemory):
        """生成释放内存代码"""
        ptr = self._sanitize_name(stmt.pointer)
        self._add_line(f"# 释放内存: {ptr}")
        self._add_line(f"del {ptr}")

    def _generate_ffi_set_pointer_value(self, stmt: FFISetPointerValue):
        """生成设指针值代码"""
        ptr = self._sanitize_name(stmt.pointer)
        val = self._generate_expr(stmt.value)
        self._add_line(f"{ptr}[0] = {val}")

    def _generate_ffi_set_errno(self, stmt: FFISetErrno):
        """生成设系统错误码代码"""
        val = self._generate_expr(stmt.value)
        self._add_line(f"ctypes.set_errno({val})")

    def _generate_ffi_try_catch(self, stmt: FFITryCatch):
        """生成FFI错误捕获代码"""
        self._add_line("try:")
        self.indent_level += 1
        for s in stmt.try_body:
            self._generate_statement(s)
        self.indent_level -= 1
        if stmt.catch_body:
            self._add_line(f"except (ctypes.ArgumentError, OSError, RuntimeError) as {stmt.error_var}:")
            self.indent_level += 1
            for s in stmt.catch_body:
                self._generate_statement(s)
            self.indent_level -= 1

    def _generate_ffi_enum_def(self, stmt: FFIEnumDef):
        """生成C枚举定义代码"""
        name = self._sanitize_name(stmt.name)
        self._add_line(f"# C枚举: {name}")
        self._add_line(f"class {name}:")
        self.indent_level += 1
        for member_name, member_val in stmt.values.items():
            self._add_line(f"{self._sanitize_name(member_name)} = {member_val}")
        self.indent_level -= 1
        self._add_line("")

    def _generate_ffi_union_def(self, stmt: FFIUnionDef):
        """生成C联合体定义代码"""
        name = self._sanitize_name(stmt.name)
        fields_code = []
        for f in stmt.fields:
            fname = self._sanitize_name(f['name'])
            ftype = self._get_ffi_type(f['type'])
            fields_code.append(f"('{fname}', {ftype})")
        fields_str = ', '.join(fields_code)
        self._add_line(f"# C联合体: {name}")
        self._add_line(f"class {name}(ctypes.Union):")
        self.indent_level += 1
        self._add_line(f"_fields_ = [{fields_str}]")
        self.indent_level -= 1
        self._add_line("")
        # 注册联合体类型
        self._ffi_user_types[stmt.name] = name
        self._add_line(f"_light_ffi.注册类型('{stmt.name}', {name})")

    def _generate_ffi_varargs_decl(self, stmt: FFIVarArgsDecl):
        """生成变长参数函数声明代码"""
        name = self._sanitize_name(stmt.name)
        library_alias = self._sanitize_name(stmt.library_alias)
        c_name = stmt.c_name or stmt.name
        
        arg_types = []
        for p in stmt.params:
            light_type = p.get('type', '整数')
            ctype = self._get_ffi_type(light_type)
            arg_types.append(ctype)
        
        restype = 'None'
        if stmt.return_type:
            restype = self._get_ffi_type(stmt.return_type)
        
        self._add_line(f"# 变长参数函数声明: {c_name}")
        self._add_line(f"_{name}_ffi = {library_alias}.{c_name}")
        if arg_types:
            arg_types_str = ', '.join(arg_types)
            self._add_line(f"_{name}_ffi.argtypes = [{arg_types_str}]")
        self._add_line(f"_{name}_ffi.restype = {restype}")
        
        fixed_params = ', '.join(self._sanitize_name(p['name']) for p in stmt.params)
        self._add_line(f"def {name}({fixed_params}, *args):")
        self.indent_level += 1
        self._add_line(f"return _{name}_ffi({fixed_params}, *args)")
        self.indent_level -= 1
        self._add_line("")

    def _generate_ffi_create_callback(self, stmt: FFICreateCallback):
        """生成创建回调函数代码"""
        cb_type = self._sanitize_name(stmt.callback_type)
        light_func = self._sanitize_name(stmt.light_function)
        self._add_line(f"# 创建回调: {light_func} -> {cb_type}")
        self._add_line(f"_cb_{light_func} = {cb_type}({light_func})")
        self._add_line("")

    def _generate_ffi_struct_by_value(self, stmt: FFIStructByValue):
        """生成结构体按值传递代码"""
        struct_type = self._sanitize_name(stmt.struct_type)
        self._add_line(f"# 结构体按值传递: {struct_type}")
        self._add_line(f"_struct_val = {struct_type}()")
        for fname, fval in stmt.fields.items():
            sfname = self._sanitize_name(fname)
            val_code = self._generate_expr(fval)
            self._add_line(f"_struct_val.{sfname} = {val_code}")
        self._add_line("")

    def _generate_ffi_library_path(self, stmt: FFILibraryPath):
        """生成跨平台库路径解析代码"""
        name = self._sanitize_name(stmt.name)
        self._add_line(f"# 跨平台库路径: {name}")
        self._add_line(f"_platform = sys.platform")
        if stmt.platform_map:
            self._add_line(f"_lib_map_{name} = {{")
            for plat, path in stmt.platform_map.items():
                self._add_line(f"    '{plat}': '{path}',")
            self._add_line("}")
            self._add_line(f"_{name}_libpath = _lib_map_{name}.get(_platform, '')")
        else:
            self._add_line(f"_{name}_libpath = ''")
        self._add_line("")

    def _generate_ffi_typedef_def(self, stmt: FFITypedefDef):
        """生成C类型别名代码"""
        name = self._sanitize_name(stmt.name)
        base_type = self._get_ffi_type(stmt.base_type)
        self._add_line(f"# C类型别名: {name} -> {base_type}")
        self._add_line(f"{name} = {base_type}")
        self._add_line("")
        # 注册类型别名
        self._ffi_user_types[stmt.name] = name
        self._add_line(f"_light_ffi.注册类型('{stmt.name}', {name})")

    def _generate_ffi_bitfield_def(self, stmt: FFIBitfieldDef):
        """生成C位域定义代码"""
        name = self._sanitize_name(stmt.name)
        base_type = self._get_ffi_type(stmt.base_type)
        fields_code = []
        for f in stmt.fields:
            fname = self._sanitize_name(f['name'])
            bits = f['bits']
            fields_code.append(f"('{fname}', {base_type}, {bits})")
        fields_str = ', '.join(fields_code)
        self._add_line(f"# C位域: {name}")
        self._add_line(f"class {name}(ctypes.Structure):")
        self.indent_level += 1
        self._add_line(f"_fields_ = [{fields_str}]")
        self.indent_level -= 1
        self._add_line("")

    def _generate_ffi_funcptr_def(self, stmt: FFIFuncPtrDef):
        """生成C函数指针类型代码"""
        name = self._sanitize_name(stmt.name)
        arg_types = []
        for p in stmt.params:
            light_type = p.get('type', '整数')
            ctype = self._get_ffi_type(light_type)
            arg_types.append(ctype)
        restype = 'None'
        if stmt.return_type:
            restype = self._get_ffi_type(stmt.return_type)
        arg_types_str = ', '.join(arg_types) if arg_types else ''
        self._add_line(f"# C函数指针类型: {name}")
        self._add_line(f"{name} = ctypes.CFUNCTYPE({restype}, {arg_types_str})")
        self._add_line("")
        # 注册函数指针类型
        self._ffi_user_types[stmt.name] = name
        self._add_line(f"_light_ffi.注册类型('{stmt.name}', {name})")

    def _generate_ffi_debug_config(self, stmt: FFIDebugConfig):
        """生成FFI调试配置代码"""
        self._add_line("# FFI调试配置")
        self._add_line(f"_light_ffi.set_debug(")
        self.indent_level += 1
        self._add_line(f"enabled={stmt.enabled},")
        self._add_line(f"log_calls={stmt.log_calls},")
        self._add_line(f"log_types={stmt.log_types},")
        self._add_line(f"trace_memory={stmt.trace_memory},")
        self.indent_level -= 1
        self._add_line(")")
        self._add_line("")

    def _generate_ffi_preprocessor_def(self, stmt: FFIPreprocessorDef):
        """生成C预处理器宏代码"""
        name = self._sanitize_name(stmt.name)
        self._add_line(f"# C预处理器宏: {name} = {stmt.value}")
        self._add_line(f"_light_ffi.定义宏('{name}', {repr(stmt.value)})")
        self._add_line("")

    # =========================================================================
    # C FFI 表达式级代码生成（第二阶段：指针/数组/错误处理）
    # =========================================================================

    def _generate_ffi_pointer_type(self, expr: FFIPointerType) -> str:
        """生成指针类型表达式：指针[整数] → ctypes.POINTER(ctypes.c_int)"""
        base_type = self._get_ffi_type(expr.base_type)
        return f"ctypes.POINTER({base_type})"

    def _generate_ffi_array_type(self, expr: FFIArrayType) -> str:
        """生成数组类型表达式：数组[整数, 5] → (ctypes.c_int * 5)"""
        base_type = self._get_ffi_type(expr.base_type)
        if expr.size is not None:
            size = self._generate_expr(expr.size) if isinstance(expr.size, ASTNode) else str(expr.size)
            return f"({base_type} * {size})"
        return f"({base_type} * 0)"

    def _generate_ffi_address_of(self, expr: FFIAddressOf) -> str:
        """生成取地址表达式：取地址(变量) → ctypes.pointer(变量)"""
        target = self._generate_expr(expr.target)
        return f"ctypes.pointer({target})"

    def _generate_ffi_dereference(self, expr: FFIDereference) -> str:
        """生成解引用表达式：解引用(指针) → 指针[0]"""
        pointer = self._generate_expr(expr.pointer)
        return f"{pointer}[0]"

    def _generate_ffi_pointer_offset(self, expr: FFIPointerOffset) -> str:
        """生成指针偏移表达式：指针偏移(指针, 偏移量) → ctypes.cast(指针, ctypes.POINTER(ctypes.c_byte))[偏移量]"""
        pointer = self._generate_expr(expr.pointer)
        offset = self._generate_expr(expr.offset)
        return f"ctypes.cast({pointer}, ctypes.POINTER(ctypes.c_byte))[{offset}]"

    def _generate_ffi_get_last_error(self, expr: FFIGetLastError) -> str:
        """生成获取FFI错误表达式：获取FFI错误() → _light_ffi.获取FFI错误()"""
        return "_light_ffi.获取FFI错误()"

    def _generate_ffi_get_errno(self, expr: FFIGetErrno) -> str:
        """生成获取系统错误码表达式：获取系统错误码() → ctypes.get_errno()"""
        return "ctypes.get_errno()"

    def _generate_embed_block(self, stmt: EmbedBlock):
        """生成嵌入块代码（v4.0 分层架构 L3/L4 统一入口）

        支持的嵌入类型（自左向右按首词路由）：
        - L4: 引 Python / Py            → 作用域隔离沙箱（E4），只暴露公共函数
        - L3: 引 SQL [库标签]           → 原生参数化 sqlite3（E1），防注入
        - L3: 引 模式/正则/Regex 名     → 命名捕获组成员访问类（E2）
        - L3: 引 公式/数学/Math 名      → sympy 表达式封装（E3）
        -     引 C                      → ctypes 编译（保留原实现）
        -     其他                      → 注释保留（保留原实现）
        """
        import textwrap
        import re as _light_re

        # 拆分首词（真正的语言/领域类型）和剩余标签（库名/正则名/公式名）
        lang_raw = stmt.language.strip() or "Python"
        lang_tokens = lang_raw.split()
        lang_main = lang_tokens[0].lower() if lang_tokens else "python"
        lang_label = "_".join(lang_tokens[1:]) if len(lang_tokens) > 1 else ""
        code = textwrap.dedent(stmt.code).strip()

        # -------- L4: Python / Py 作用域隔离沙箱（E4）--------
        if lang_main in ('python', 'py'):
            self._add_line(f"# --- L4: 引 Python{(' ' + lang_label) if lang_label else ''}（作用域隔离沙箱）---")
            self._add_line("import types as _light_types_mod")
            # 简化：使用 _LIGHT_L4_NS 稳定命名空间，避免递增 id 不稳定
            self._add_line("_LIGHT_L4_NS = _light_types_mod.ModuleType('light_l4')")
            self._add_line("_LIGHT_L4_SRC = '''\n" + code + "\n'''")
            self._add_line("exec(compile(_LIGHT_L4_SRC, '<l4_python>', 'exec'), _LIGHT_L4_NS.__dict__)")
            # 只导出公共标识符：以 l3_ / l4_ 开头 或 不以 _ 开头的 callable / 基本数据
            self._add_line("for _LIGHT_L4_NAME, _LIGHT_L4_OBJ in list(_LIGHT_L4_NS.__dict__.items()):")
            self._add_line("    if _LIGHT_L4_NAME.startswith('__'):")
            self._add_line("        continue")
            self._add_line("    # 规则：l3_* / l4_* 强制导出；其他不以 _ 开头的函数/类/普通数据也导出")
            self._add_line("    _ok = _LIGHT_L4_NAME.startswith('l3_') or _LIGHT_L4_NAME.startswith('l4_')")
            self._add_line("    if (not _ok) and not _LIGHT_L4_NAME.startswith('_'):")
            self._add_line("        import builtins as _light_bi")
            self._add_line("        _ok = callable(_LIGHT_L4_OBJ) or isinstance(_LIGHT_L4_OBJ, (_light_bi.int,_light_bi.float,_light_bi.str,_light_bi.list,_light_bi.dict,_light_bi.tuple,_light_bi.bool,_light_bi.type(None)))")
            self._add_line("    if _ok:")
            self._add_line("        globals()[_LIGHT_L4_NAME] = _LIGHT_L4_OBJ")
            self._add_line("del _LIGHT_L4_SRC, _LIGHT_L4_NAME, _LIGHT_L4_OBJ, _ok")
            self._add_line(f"# --- 结束 L4 引 Python{(' ' + lang_label) if lang_label else ''} ---")
            return

        # -------- L3: SQL 原生参数化封装（E1）--------
        if lang_main == 'sql':
            db_var = lang_label or "default"
            self._add_line(f"# --- L3: 引 SQL {lang_label}（原生参数化 sqlite3，防注入）---")
            self._add_line("import sqlite3 as _light_sqlite3")
            self._add_line(f"if '_LIGHT_SQL_CONNS' not in globals(): _LIGHT_SQL_CONNS = {{}}")
            self._add_line(f"if '{db_var}' not in _LIGHT_SQL_CONNS:")
            # v7 单 26：带标签的 SQL 块过去 connect('{label}.db')，会在 CWD（e2e 两腿均
            # cwd=REPO_ROOT）落一个持久磁盘文件（如 成绩.db），跨进程存活，导致第二次运行时
            # 非幂等的 CREATE TABLE 报 "table already exists"。标签本意只是区分同一程序内的
            # 多个连接，并非跨运行持久化——故一律用进程内内存库，按标签分键即可。
            self._add_line(f"    _LIGHT_SQL_CONNS['{db_var}'] = _light_sqlite3.connect(':memory:')")
            self._add_line(f"    _LIGHT_SQL_CONNS['{db_var}'].row_factory = _light_sqlite3.Row")
            # 遍历 code（多行按 ; 分语句，允许 -- 注释）
            statements = [s.strip() for s in code.split(';') if s.strip()]
            for idx, raw_sql in enumerate(statements):
                # 跳过纯注释
                if all(line.lstrip().startswith('--') for line in raw_sql.split('\n') if line.strip()):
                    continue
                sql_one_line = " ".join(line.strip() for line in raw_sql.split('\n') if line.strip() and not line.lstrip().startswith('--'))
                # v7 单 26：动词必须从「剥掉 -- 注释行之后」的 SQL 取。
                # 旧写法 raw_sql.lstrip().split()[0] 只吃掉空白，遇到「-- 注释\nSELECT ...」
                # 会把动词判成 '--' 落到 DDL 分支，于是本该生成的 l3_sql_{标签}_q{n}
                # 变成了 _e{n}（E1 报 name 'l3_sql_成绩_q4' is not defined 即此）。
                verb = sql_one_line.split(None, 1)[0].upper() if sql_one_line else ''
                sql_py_repr = repr(sql_one_line)
                if verb in ('SELECT', 'PRAGMA', 'WITH', 'EXPLAIN', 'SHOW'):
                    # 返回 list[dict] 的查询函数
                    fn_name = f"l3_sql_{db_var or 'default'}_q{idx}" if statements else f"l3_sql_query_{db_var}"
                    self._add_line(f"def {fn_name}(params=()):")
                    self._add_line(f"    _c = _LIGHT_SQL_CONNS['{db_var}'].cursor()")
                    self._add_line(f"    _c.execute({sql_py_repr}, tuple(params))")
                    self._add_line(f"    return [dict(_r) for _r in _c.fetchall()]")
                else:
                    # 返回影响行数的 DDL/DML 函数
                    fn_name = f"l3_sql_{db_var or 'default'}_e{idx}" if statements else f"l3_sql_exec_{db_var}"
                    self._add_line(f"def {fn_name}(params=()):")
                    self._add_line(f"    _c = _LIGHT_SQL_CONNS['{db_var}'].cursor()")
                    self._add_line(f"    _c.execute({sql_py_repr}, tuple(params))")
                    self._add_line(f"    _LIGHT_SQL_CONNS['{db_var}'].commit()")
                    self._add_line(f"    return _c.rowcount")
            self._add_line(f"# --- 结束 L3 引 SQL {lang_label}（共 {len(statements)} 条语句）---")
            return

        # -------- L3: 模式 / 正则 / Regex 命名捕获组类（E2）--------
        if lang_main in ('模式', '正则', 'regex', 'regexp', 'matcher'):
            pattern_name = lang_label or "Matcher"
            safe_name = _light_re.sub(r'\W|^(?=\d)', '_', pattern_name) if pattern_name else "Matcher"
            # 允许引块里写多行：第一行是正则，后续是注释/别名
            lines = [ln for ln in code.split('\n') if ln.strip() and not ln.lstrip().startswith('#')]
            regex_src = lines[0] if lines else r""
            # 提取命名捕获组名
            named = _light_re.findall(r'\(\?P<([^>]+)>', regex_src)
            group_fields = ",".join(named) if named else ""
            self._add_line(f"# --- L3: 引 模式 {pattern_name}（正则命名捕获组 → 成员访问类）---")
            self._add_line("import re as _light_l3_re")
            self._add_line(f"_LIGHT_L3_RE_{safe_name.upper()} = _light_l3_re.compile({regex_src!r})")
            self._add_line(f"class L3Pattern_{safe_name}:")
            self._add_line(f"    __slots__ = ('_m','hit',{','.join(repr(n) for n in named) if named else '()'})")
            self._add_line(f"    def __init__(self, m):")
            self._add_line(f"        self._m = m; self.hit = m is not None")
            for n in named:
                self._add_line(f"        self.{n} = m.group('{n}') if self.hit else None")
            self._add_line(f"    def __bool__(self): return self.hit")
            self._add_line(f"    def __repr__(self):")
            self._add_line(f"        if not self.hit: return '{safe_name}<未命中>'")
            if named:
                parts = "+','+".join(['f"' + n + '={self.' + n + '}"' for n in named])
                self._add_line(f"        return '{safe_name}<' + {parts} + '>'")
            else:
                self._add_line(f"        return '{safe_name}<命中>'")
            self._add_line(f"    @classmethod")
            self._add_line(f"    def 匹配(cls, text): return cls(_LIGHT_L3_RE_{safe_name.upper()}.fullmatch(text))")
            self._add_line(f"    @classmethod")
            self._add_line(f"    def 搜索(cls, text): return cls(_LIGHT_L3_RE_{safe_name.upper()}.search(text))")
            self._add_line(f"    @classmethod")
            self._add_line(f"    def 查找全部(cls, text):")
            self._add_line(f"        ms = _LIGHT_L3_RE_{safe_name.upper()}.finditer(text)")
            self._add_line(f"        return [cls(m) for m in ms]")
            # 导出一个别名：中文模式名
            self._add_line(f"{pattern_name if pattern_name and pattern_name.isidentifier() else safe_name} = L3Pattern_{safe_name}")
            self._add_line(f"# --- 结束 L3 引 模式 {pattern_name}（命名组: {named or '∅'}）---")
            return

        # -------- L3: 公式 / 数学 / Math  sympy 封装（E3）--------
        if lang_main in ('公式', '数学', 'math', 'formula'):
            expr_name = lang_label or "Expr"
            safe_name = _light_re.sub(r'\W|^(?=\d)', '_', expr_name) if expr_name else "Expr"
            self._add_line(f"# --- L3: 引 公式 {expr_name}（sympy 封装）---")
            self._add_line("try:")
            self._add_line("    import sympy as _light_l3_sym")
            self._add_line("except Exception as _LIGHT_L3_SYM_ERR:")
            self._add_line("    _light_l3_sym = None")
            # 解析公式行：支持 解...= / d/dx... / ∫(... →...) / 直接化简 / 矩阵乘法
            for idx, raw_line in enumerate(code.split('\n')):
                line = raw_line.strip()
                if not line or line.startswith('#'):
                    continue
                # 去掉末尾句号/感叹号
                line_clean = line.rstrip('。！!？?；;')
                # 形式 1: 解 2x^2+5x-3=0
                m_solve = _light_re.match(r'^解\s+(.+?)\s*=\s*(.+?)\s*$', line_clean)
                if m_solve:
                    lhs, rhs = m_solve.group(1), m_solve.group(2)
                    fn_name = f"l3_math_solve_{safe_name}_{idx}"
                    self._add_line(f"def {fn_name}(**kw):")
                    self._add_line("    if not _light_l3_sym: raise RuntimeError(f'sympy未装: {_LIGHT_L3_SYM_ERR}')")
                    self._add_line(f"    from sympy import Eq, solve, symbols, sympify")
                    self._add_line(f"    _all_sym = list(set(sympify({lhs!r}).free_symbols) | set(sympify({rhs!r}).free_symbols))")
                    self._add_line(f"    for _s in _all_sym: globals().setdefault(str(_s), _s)")
                    self._add_line(f"    _sol = solve(Eq(sympify({lhs!r}), sympify({rhs!r})), dict=True)")
                    self._add_line(f"    return _sol")
                    continue
                # 形式 2: d/dx (...)
                m_diff = _light_re.match(r'^d\s*/\s*d([a-zA-Z])\s*\((.+)\)$', line_clean)
                if m_diff:
                    vn, ex = m_diff.group(1), m_diff.group(2)
                    fn_name = f"l3_math_diff_{safe_name}_{vn}_{idx}"
                    self._add_line(f"def {fn_name}():")
                    self._add_line("    if not _light_l3_sym: raise RuntimeError(f'sympy未装: {_LIGHT_L3_SYM_ERR}')")
                    self._add_line(f"    from sympy import diff, sympify, symbols")
                    self._add_line(f"    v = symbols({vn!r})")
                    self._add_line(f"    return str(diff(sympify({ex!r}), v))")
                    continue
                # 形式 3: 积分 ∫(a→b) f dx  或  积分 f 从 a 到 b
                m_int = _light_re.match(r'^[∫积分]\s*(\()?\s*(.+?)\s*→\s*(.+?)\s*\)?\s*(.+)\s*d([a-zA-Z])$', line_clean)
                m_int2 = _light_re.match(r'^积分\s+(.+?)\s+从\s+(.+?)\s+到\s+(.+?)$', line_clean)
                if m_int or m_int2:
                    if m_int:
                        a, b, f, vn = m_int.group(2), m_int.group(3), m_int.group(4), m_int.group(5)
                    else:
                        f, a, b = m_int2.group(1), m_int2.group(2), m_int2.group(3)
                        vn = 'x'
                    fn_name = f"l3_math_int_{safe_name}_{vn}_{idx}"
                    self._add_line(f"def {fn_name}():")
                    self._add_line("    if not _light_l3_sym: raise RuntimeError(f'sympy未装: {_LIGHT_L3_SYM_ERR}')")
                    self._add_line(f"    from sympy import integrate, sympify, symbols")
                    self._add_line(f"    v = symbols({vn!r}); f = sympify({f.strip()!r})")
                    self._add_line(f"    r = integrate(f, (v, sympify({a!r}), sympify({b!r})))")
                    self._add_line(f"    try: return float(r.evalf())")
                    self._add_line(f"    except: return str(r)")
                    continue
                # 形式 4: 矩阵乘法 A * B
                m_mat = _light_re.match(r'^矩阵乘\s+(\[\[.*\]\])\s*\*\s*(\[\[.*\]\])$', line_clean)
                if m_mat:
                    fn_name = f"l3_math_mat_{safe_name}_{idx}"
                    self._add_line(f"def {fn_name}():")
                    self._add_line("    if not _light_l3_sym: raise RuntimeError(f'sympy未装: {_LIGHT_L3_SYM_ERR}')")
                    self._add_line(f"    from sympy import Matrix")
                    self._add_line(f"    R = Matrix({m_mat.group(1)}) * Matrix({m_mat.group(2)})")
                    self._add_line(f"    return [list(row) for row in R.tolist()]")
                    continue
                # 默认：表达式化简
                fn_name = f"l3_math_simp_{safe_name}_{idx}"
                self._add_line(f"def {fn_name}():")
                self._add_line("    if not _light_l3_sym: raise RuntimeError(f'sympy未装: {_LIGHT_L3_SYM_ERR}')")
                self._add_line(f"    from sympy import simplify, sympify")
                self._add_line(f"    return str(simplify(sympify({line_clean!r})))")
            self._add_line(f"# --- 结束 L3 引 公式 {expr_name} ---")
            return

        # -------- L4: C 嵌入（gcc/clang 编译 + ctypes 动态加载）--------
        if lang_main in ('c',):
            self._add_line(f"# --- L4: 引 C（gcc/clang 编译 + ctypes 动态加载）---")
            self._add_line("import ctypes as _light_ctypes")
            self._add_line("import tempfile as _light_tmp")
            self._add_line("import os as _light_os")
            self._add_line("import subprocess as _light_sp")
            self._add_line("import sys as _light_sys")
            self._add_line("import re as _light_l4_re")
            self._add_line("_LIGHT_C_CODE = '''")
            for line in code.split('\n'):
                self._add_line(line)
            self._add_line("'''")
            # 平台检测：.so vs .dll
            self._add_line("_LIGHT_C_EXT = '.dll' if _light_sys.platform == 'win32' else '.so'")
            # 签名提取必须在编译**之前**：Windows/MSVC ABI 下 DLL 默认不导出任何符号，
            # 回退命令要按符号逐个拼 -Wl,/EXPORT:<名>，所以「有哪些函数」是编译命令的输入，
            # 不能像旧实现那样等编译完再抓。提取结果同时喂给后面的 restype/argtypes 绑定循环。
            self._add_line("_LIGHT_C_SIGS = _light_l4_re.findall(r'([A-Za-z_][\\w ]*?[\\w*])\\s+(\\w+)\\s*\\(([^)]*)\\)\\s*\\{', _LIGHT_C_CODE)")
            self._add_line("_LIGHT_C_EXPORTS = [_s[1] for _s in _LIGHT_C_SIGS]")
            # 编译器检测：gcc > cc > clang
            self._add_line("_LIGHT_C_CC = None")
            self._add_line("for _LIGHT_C_CAND in ['gcc', 'cc', 'clang']:")
            self._add_line("    try:")
            self._add_line("        _light_sp.run([_LIGHT_C_CAND, '--version'], capture_output=True, check=True)")
            self._add_line("        _LIGHT_C_CC = _LIGHT_C_CAND; break")
            self._add_line("    except Exception: pass")
            # 写临时 C 文件
            self._add_line("_LIGHT_C_SRC = _light_tmp.NamedTemporaryFile(suffix='.c', delete=False, mode='w', encoding='utf-8')")
            self._add_line("_LIGHT_C_SRC.write('#include <stdlib.h>\\n#include <string.h>\\n#include <math.h>\\n')")
            self._add_line("_LIGHT_C_SRC.write(_LIGHT_C_CODE)")
            self._add_line("_LIGHT_C_SRC.close()")
            self._add_line("_LIGHT_C_LIB = _LIGHT_C_SRC.name.replace('.c', _LIGHT_C_EXT)")
            # 编译：GNU 风格优先，失败后回退到 Windows/link.exe 风格。
            # 为什么是「先试 GNU、失败再回退」而不是「按 sys.platform 直接分叉」：
            #   (1) mingw/cygwin 的 gcc 跑在 win32 上时 -fPIC 只是告警、且默认导出全部符号，
            #       GNU 那条命令本来就能成——按平台硬分叉会把这类工具链一并踢到回退路上；
            #   (2) 反过来，clang 在 Windows 上以 msvc 为默认 target，-fPIC 是硬错误
            #       （unsupported option），-lm 也会让 lld-link 去找不存在的 m.lib，所以必须有回退；
            #   (3) 先 GNU 后回退能让 Linux/macOS 的行为与旧实现逐字节一致，零回归面。
            # 回退命令去掉 -fPIC / -lm（Windows 上前者非法、后者的 libm 已并入 CRT），
            # 并按符号逐个加 -Wl,/EXPORT:<名> —— clang 驱动 link.exe/lld-link 时这样即可
            # 把符号导出到 DLL，不必额外生成 .def 文件。
            self._add_line("_LIGHT_C_DLL = None")
            self._add_line("if _LIGHT_C_CC:")
            self._add_line("    _LIGHT_C_CMD_GNU = [_LIGHT_C_CC, '-shared', '-fPIC', '-O2', '-o', _LIGHT_C_LIB, _LIGHT_C_SRC.name, '-lm']")
            self._add_line("    _LIGHT_C_CMD_WIN = [_LIGHT_C_CC, '-shared', '-O2', '-o', _LIGHT_C_LIB] + ['-Wl,/EXPORT:' + _s for _s in _LIGHT_C_EXPORTS] + [_LIGHT_C_SRC.name]")
            self._add_line("    def _light_c_try(_cmd):")
            self._add_line("        try:")
            self._add_line("            _r = _light_sp.run(_cmd, capture_output=True, text=True, encoding='utf-8', errors='replace')")
            self._add_line("            return _r.returncode, (_r.stderr or '') + (_r.stdout or '')")
            self._add_line("        except Exception as _e:")
            self._add_line("            return -1, '%s: %s' % (type(_e).__name__, _e)")
            self._add_line("    _LIGHT_C_RC1, _LIGHT_C_ERR1 = _light_c_try(_LIGHT_C_CMD_GNU)")
            self._add_line("    if _LIGHT_C_RC1 == 0:")
            self._add_line("        _LIGHT_C_DLL = _light_ctypes.CDLL(_LIGHT_C_LIB)")
            self._add_line("    else:")
            # 两条都失败才报错，且把两次的命令行与 stderr 原样带出（不许吞掉）。
            self._add_line("        _LIGHT_C_RC2, _LIGHT_C_ERR2 = _light_c_try(_LIGHT_C_CMD_WIN)")
            self._add_line("        if _LIGHT_C_RC2 != 0:")
            self._add_line("            raise RuntimeError('引 C 编译失败：两种命令均未成功\\n[1] GNU 风格 (rc=%s): %s\\n%s\\n[2] Windows/link.exe 风格 (rc=%s): %s\\n%s' % (_LIGHT_C_RC1, ' '.join(_LIGHT_C_CMD_GNU), _LIGHT_C_ERR1.strip(), _LIGHT_C_RC2, ' '.join(_LIGHT_C_CMD_WIN), _LIGHT_C_ERR2.strip()))")
            self._add_line("        _LIGHT_C_DLL = _light_ctypes.CDLL(_LIGHT_C_LIB)")
            # 自动解析 C 函数签名（返回类型 + 形参类型），据此设 restype / argtypes。
            # v7 单 25：旧实现只抓函数名、把每个函数 restype 硬编码成 c_double 且从不设 argtypes。
            # 后果：(1) 返回 int 的函数（如 阶乘）被按 double 读 xmm0，结果全错；(2) 缺 argtypes 时
            # ctypes 按默认 c_int 传参，标量被当指针 → 解引用非法地址 → 在有 C 工具链的平台
            # （FreeBSD/Linux）上 SIGSEGV。设 argtypes 后，参数不匹配的调用改抛 ctypes.ArgumentError
            # （可诊断、不崩进程）。注：形参解析走简单启发式，够 L4 教学示例用；复杂声明退化为 c_int/void*。
            self._add_line("_LIGHT_C_CTYPE = {'int': _light_ctypes.c_int, 'long': _light_ctypes.c_long, 'short': _light_ctypes.c_short, 'char': _light_ctypes.c_char, 'float': _light_ctypes.c_float, 'double': _light_ctypes.c_double, 'void': None}")
            self._add_line("def _light_c_type(_decl):")
            self._add_line("    _decl = _decl.replace('const', '').strip()")
            self._add_line("    if not _decl or _decl == 'void':")
            self._add_line("        return None")
            self._add_line("    _ptr = ('*' in _decl)")
            self._add_line("    _toks = _decl.replace('*', ' ').split()")
            self._add_line("    _base = _toks[0] if _toks else 'void'")
            self._add_line("    if _ptr:")
            self._add_line("        if _base == 'char':")
            self._add_line("            return _light_ctypes.c_char_p")
            self._add_line("        _bt = _LIGHT_C_CTYPE.get(_base)")
            self._add_line("        return _light_ctypes.POINTER(_bt) if _bt is not None else _light_ctypes.c_void_p")
            self._add_line("    return _LIGHT_C_CTYPE.get(_base, _light_ctypes.c_int)")
            # _LIGHT_C_SIGS 已在编译之前提取（见上），这里直接消费。
            self._add_line("for _LIGHT_C_RET, _LIGHT_C_FN, _LIGHT_C_PARAMS in _LIGHT_C_SIGS:")
            self._add_line("    if _LIGHT_C_DLL:")
            self._add_line("        try:")
            self._add_line("            _LIGHT_C_FN_OBJ = getattr(_LIGHT_C_DLL, _LIGHT_C_FN)")
            self._add_line("            _LIGHT_C_FN_OBJ.restype = _light_c_type(_LIGHT_C_RET)")
            self._add_line("            _LIGHT_C_AT = [_light_c_type(_p) for _p in _LIGHT_C_PARAMS.split(',') if _p.strip() and _p.strip() != 'void']")
            self._add_line("            if _LIGHT_C_AT:")
            self._add_line("                _LIGHT_C_FN_OBJ.argtypes = _LIGHT_C_AT")
            self._add_line("            globals()[_LIGHT_C_FN] = _LIGHT_C_FN_OBJ")
            self._add_line("        except Exception:")
            self._add_line("            globals()[_LIGHT_C_FN] = lambda *a, _fn=_LIGHT_C_FN: f'[C:{_fn} 未加载]'")
            self._add_line("    else:")
            self._add_line("        globals()[_LIGHT_C_FN] = lambda *a, _fn=_LIGHT_C_FN: f'[C:{_fn} 编译器未找到]'")
            # v7 单 20：不要 del 循环变量 _LIGHT_C_FN —— 块内提不出任何函数声明时
            # （如只有 #define 的 C 块）它从未被绑定，del 会 NameError 打断整个产物。
            self._add_line("del _LIGHT_C_CODE, _LIGHT_C_SIGS, _LIGHT_C_EXPORTS")
            self._add_line(f"# --- 结束 L4 引 C ---")
            return

        # -------- L4: Go 嵌入（go build -buildmode=c-shared）--------
        if lang_main in ('go', 'golang'):
            self._add_line(f"# --- L4: 引 Go（go build -buildmode=c-shared + ctypes 加载）---")
            self._add_line("import ctypes as _light_ctypes")
            self._add_line("import tempfile as _light_tmp")
            self._add_line("import os as _light_os")
            self._add_line("import subprocess as _light_sp")
            self._add_line("import sys as _light_sys")
            self._add_line("import re as _light_l4_re")
            self._add_line("_LIGHT_GO_CODE = '''")
            for line in code.split('\n'):
                self._add_line(line)
            self._add_line("'''")
            # v7 单 20：导出名提取提到 go 探测之外（对齐 C 路径 :3443 的无条件提取）。
            # 原实现把 findall 放在 build 成功的 try 里，无 go 时连"要绑哪些名字"都不知道。
            self._add_line("_LIGHT_GO_EXPORTS = _light_l4_re.findall(r'//export\\s+(\\w+)', _LIGHT_GO_CODE)")
            # 检测 Go 编译器
            self._add_line("_LIGHT_GO_OK = False")
            self._add_line("try:")
            self._add_line("    _light_sp.run(['go', 'version'], capture_output=True, check=True)")
            self._add_line("    _LIGHT_GO_OK = True")
            self._add_line("except Exception: pass")
            # 写 Go 源文件
            self._add_line("if _LIGHT_GO_OK:")
            self._add_line("    _LIGHT_GO_EXT = '.dll' if _light_sys.platform == 'win32' else '.so'")
            self._add_line("    _LIGHT_GO_DIR = _light_tmp.mkdtemp(prefix='light_go_')")
            self._add_line("    _LIGHT_GO_SRC = _light_os.path.join(_LIGHT_GO_DIR, 'main.go')")
            # 包装 Go 代码为 c-shared 导出库
            self._add_line("    _LIGHT_GO_WRAPPED = 'package main\\n\\nimport \"C\"\\n\\n' + _LIGHT_GO_CODE")
            self._add_line("    with open(_LIGHT_GO_SRC, 'w', encoding='utf-8') as _f: _f.write(_LIGHT_GO_WRAPPED)")
            # 初始化 go.mod
            self._add_line("    _light_sp.run(['go', 'mod', 'init', 'light_l4_go'], cwd=_LIGHT_GO_DIR, capture_output=True)")
            # 编译为 c-shared 库
            self._add_line("    _LIGHT_GO_LIB = _light_os.path.join(_LIGHT_GO_DIR, 'light_go' + _LIGHT_GO_EXT)")
            self._add_line("    try:")
            self._add_line("        _light_sp.run(['go', 'build', '-buildmode=c-shared', '-o', _LIGHT_GO_LIB, _LIGHT_GO_SRC], cwd=_LIGHT_GO_DIR, check=True)")
            self._add_line("        _LIGHT_GO_DLL = _light_ctypes.CDLL(_LIGHT_GO_LIB)")
            self._add_line("        for _LIGHT_GO_FN in _LIGHT_GO_EXPORTS:")
            self._add_line("            try:")
            self._add_line("                _LIGHT_GO_FN_OBJ = getattr(_LIGHT_GO_DLL, _LIGHT_GO_FN)")
            self._add_line("                _LIGHT_GO_FN_OBJ.restype = _light_ctypes.c_double")
            self._add_line("                globals()[_LIGHT_GO_FN] = _LIGHT_GO_FN_OBJ")
            self._add_line("            except Exception:")
            self._add_line("                globals()[_LIGHT_GO_FN] = lambda *a, _fn=_LIGHT_GO_FN: f'[Go:{_fn} 未加载]'")
            self._add_line("    except Exception as _LIGHT_GO_ERR:")
            self._add_line("        print(f'[L4 Go] 编译失败: {_LIGHT_GO_ERR}')")
            self._add_line("else:")
            self._add_line("    print('[L4 Go] Go 编译器未安装, 跳过')")
            # v7 单 20：无论 go 是否安装、build 是否成功，导出名都必须绑上占位，
            # 与 C 路径的三分支全覆盖（:3450/:3452/:3454）对齐。原实现只在
            # build 成功的 try 块里绑定，无 go 时 `斐波那契(10)` 直接 NameError。
            # `not in globals()` 保证 build 成功时不覆盖上面绑好的真实函数对象。
            self._add_line("for _LIGHT_GO_FN in _LIGHT_GO_EXPORTS:")
            self._add_line("    if _LIGHT_GO_FN not in globals():")
            self._add_line("        globals()[_LIGHT_GO_FN] = lambda *a, _fn=_LIGHT_GO_FN: f'[Go:{_fn} 编译器未找到]'")
            # 不要 del 循环变量 _LIGHT_GO_FN：导出名为空时它从未被绑定，del 会 NameError
            self._add_line("del _LIGHT_GO_CODE, _LIGHT_GO_EXPORTS")
            self._add_line(f"# --- 结束 L4 引 Go ---")
            return

        # -------- L4: MoonBit 嵌入（moon build --target wasm）--------
        if lang_main in ('moonbit', 'mbt', 'moon'):
            self._add_line(f"# --- L4: 引 MoonBit（moon build --target wasm + wasmtime 执行）---")
            self._add_line("import tempfile as _light_tmp")
            self._add_line("import os as _light_os")
            self._add_line("import subprocess as _light_sp")
            self._add_line("import sys as _light_sys")
            self._add_line("import json as _light_json")
            self._add_line("_LIGHT_MBT_CODE = '''")
            for line in code.split('\n'):
                self._add_line(line)
            self._add_line("'''")
            # 检测 MoonBit 工具链
            self._add_line("_LIGHT_MBT_OK = False")
            self._add_line("try:")
            self._add_line("    _light_sp.run(['moon', 'version'], capture_output=True, check=True)")
            self._add_line("    _LIGHT_MBT_OK = True")
            self._add_line("except Exception: pass")
            # 创建 MoonBit 项目并编译
            self._add_line("if _LIGHT_MBT_OK:")
            self._add_line("    _LIGHT_MBT_DIR = _light_tmp.mkdtemp(prefix='light_mbt_')")
            self._add_line("    _LIGHT_MBT_SRC = _light_os.path.join(_LIGHT_MBT_DIR, 'main.mbt')")
            self._add_line("    with open(_LIGHT_MBT_SRC, 'w', encoding='utf-8') as _f: _f.write(_LIGHT_MBT_CODE)")
            # 生成 moon.pkg.json
            self._add_line("    _LIGHT_MBT_PKG = _light_os.path.join(_LIGHT_MBT_DIR, 'moon.pkg.json')")
            self._add_line("    with open(_LIGHT_MBT_PKG, 'w') as _f: _light_json.dump({}, _f)")
            # 编译为 wasm
            self._add_line("    try:")
            self._add_line("        _light_sp.run(['moon', 'build', '--target', 'wasm'], cwd=_LIGHT_MBT_DIR, check=True, capture_output=True)")
            # 尝试用 wasmtime 执行
            self._add_line("        _LIGHT_MBT_WASM = _light_os.path.join(_LIGHT_MBT_DIR, 'target', 'wasm', 'release', 'build', 'main.wasm')")
            self._add_line("        if not _light_os.path.exists(_LIGHT_MBT_WASM):")
            # 尝试其他路径
            self._add_line("            _LIGHT_MBT_WASM = _light_os.path.join(_LIGHT_MBT_DIR, 'target', 'wasm', 'debug', 'build', 'main.wasm')")
            self._add_line("        if _light_os.path.exists(_LIGHT_MBT_WASM):")
            self._add_line("            try:")
            self._add_line("                _LIGHT_MBT_OUT = _light_sp.run(['wasmtime', _LIGHT_MBT_WASM], capture_output=True, text=True, timeout=30)")
            self._add_line("                print(f'[MoonBit wasm] {_LIGHT_MBT_OUT.stdout.strip()}')")
            self._add_line("                if _LIGHT_MBT_OUT.stderr: print(f'[MoonBit wasm stderr] {_LIGHT_MBT_OUT.stderr.strip()}')")
            self._add_line("            except Exception as _LIGHT_MBT_WASM_ERR:")
            self._add_line("                print(f'[MoonBit] wasm 编译成功但 wasmtime 执行失败: {_LIGHT_MBT_WASM_ERR}')")
            self._add_line("                print(f'[MoonBit] wasm 文件位于: {_LIGHT_MBT_WASM}')")
            self._add_line("        else:")
            self._add_line("            print(f'[MoonBit] 编译完成但未找到 wasm 文件')")
            self._add_line("    except Exception as _LIGHT_MBT_ERR:")
            self._add_line("        print(f'[L4 MoonBit] 编译失败: {_LIGHT_MBT_ERR}')")
            self._add_line("else:")
            self._add_line("    print('[L4 MoonBit] MoonBit 工具链未安装, 跳过')")
            self._add_line("del _LIGHT_MBT_CODE")
            self._add_line(f"# --- 结束 L4 引 MoonBit ---")
            return

        # -------- 不支持的语言：注释保留 --------
        self._add_line(f"# --- 嵌入 {lang_raw}（暂不支持直接执行）---")
        for line in code.split('\n'):
            self._add_line(f"# {line}")
        self._add_line(f"# --- 结束嵌入 ---")

    # --- 辅助：生成递增 id（嵌入沙箱变量、SQL 函数名去重）---
    def _fresh_id(self):
        if not hasattr(self, '_light_embed_id_counter'):
            self._light_embed_id_counter = 0
        self._light_embed_id_counter += 1
        self._prev_fresh_id = self._light_embed_id_counter
        return self._light_embed_id_counter


# =============================================================================
# 测试
# =============================================================================

if __name__ == '__main__':
    from light_parser_v3 import LightParser
    
    print("=" * 60)
    print("光明Python代码生成器测试")
    print("=" * 60)
    
    # 测试代码
    test_cases = [
        # 变量声明
        ('变量声明', '定义甲等于三。'),
        
        # 运算
        ('运算', '定义丙等于三加五。'),
        
        # 条件语句
        ('条件', '如果甲大于十那么打印甲。'),
        
        # 段落定义
        ('段落', '《计算》段(甲, 乙)：返回甲加乙。'),
        
        # 管道操作
        ('管道', '数据 -> 过滤 -> 排序。'),
    ]
    
    parser = LightParser()
    generator = PythonCodeGenerator()
    
    for name, code in test_cases:
        print(f"\n--- 测试: {name} ---")
        print(f"光明代码: {code}")
        
        try:
            # 解析
            module = parser.parse(code)
            
            # 生成Python代码
            python_code = generator.generate(module)
            
            print(f"\nPython代码:")
            print(python_code)
        except Exception as e:
            print(f"错误: {e}")
            import traceback
            traceback.print_exc()
    
    print("\n" + "=" * 60)
    print("测试完成")
    print("=" * 60)
