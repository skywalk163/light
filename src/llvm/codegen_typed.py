"""
LLVM 代码生成器 - 类型版 (v3)
使用 LightValue 结构体（{ i32, i64, double, ptr }），
算术运算在原生类型上直接操作，无需 atoi/itoa 转换。
"""

from typing import Optional, Tuple, List
import sys
import platform as _platform
import types
import dataclasses
import ast_nodes as ast
try:
    from .codegen import LLVMCodeGen
except ImportError:
    from codegen import LLVMCodeGen


def _detect_target_arch_internal(target_arg: str = None) -> str:
    """内部目标架构检测函数（避免循环导入）"""
    if target_arg is None:
        machine = _platform.machine().lower()
        if machine in ('aarch64', 'arm64', 'armv8l', 'armv8b'):
            return 'aarch64'
        return 'x86_64'
    target_lower = target_arg.lower().replace('-', '_').replace(' ', '_')
    if any(t in target_lower for t in ('aarch64', 'arm64', 'armv8')):
        return 'aarch64'
    if any(t in target_lower for t in ('x86_64', 'x64', 'amd64', 'x86')):
        return 'x86_64'
    return 'x86_64'


# LLVM 结构体类型：与 C 端 LightValue 布局匹配
# C 结构: { int type, int64_t i64, double f64, char* str, int boolean,
#           int list_size, int list_capacity, struct LightValue** list_data }
# 注意：为了安全起见，使用足够大的结构体（与 C sizeof(LightValue) 匹配）
LIGHTVALUE_STRUCT = '{ i32, i64, double, ptr, i32, i32, i32, ptr }'


# DWARF 调试信息标记
_DEBUG_METADATA_KINDS = {
    'DW_TAG': {
        'compile_unit': 0x11,
        'subprogram': 0x2e,
        'variable': 0x34,
        'structure_type': 0x13,
    },
    'DW_ATE': {
        'signed': 0x05,
        'unsigned': 0x07,
        'boolean': 0x02,
        'float': 0x04,
    },
    'DW_LANG': {
        'C': 0x0002,
        'C_plus_plus': 0x0004,
        'Python': 0x1007,
    },
}


class TypedLLVMCodeGen(LLVMCodeGen):
    """类型版 LLVM 代码生成器"""

    def new_register(self):
        """T-1242：未命名临时值从 %0 起连续编号（LLVM 文本 IR 规范要求首编号为 %0；
        LLVM 15+ 解析器较宽容，Apple clang 14 / LLVM 14 直接报
        `instruction expected to be numbered '%0'`）。"""
        reg = f'%{self._reg_counter}'
        self._reg_counter += 1
        return reg

    def __init__(self, target_platform: str = None, target_arch: str = None, debug: bool = False):
        super().__init__()
        # T-1279：词法上活跃的 try/with 帧栈（每项 = 进入该帧时的循环嵌套深度）。
        # 供 `返回` / `跳出` / `继续` 等控制流出口在跳出 try 块时逐层 dv_try_pop，
        # 保持运行时 __dv_try_level 与词法帧配对（防泄漏累积到 MAX_TRY_DEPTH）。
        self._try_frames = []
        self._dv_struct_slots = {}  # 栈上分配的结构体槽位
        self._classes = {}  # 类定义收集：class_name -> ClassDefinition
        # T-0956：类名 → 所属模块名（多模块编译时由 _collecting_module 记录），
        # 用于 `模块名.类名` 属性/调用解析与 `从 模块 导入 类` 判定。
        self._class_modules = {}
        self._interfaces = {}  # 接口定义收集：interface_name -> InterfaceDefinition
        self._method_result_ptr = None  # 当前方法的 result 指针（None 表示不在方法中）
        self._seg_result_ptr = None  # 当前段落函数的 result 指针（None 表示不在段落函数中）
        # T7B / T5C-02·04：段落参数写回表 [(arg_index, param_slot)]，仅普通段落设置
        self._seg_param_writeback = []
        self._current_class = None  # 当前方法所属的类名（None 表示不在方法中）
        self._current_method_type = None  # 当前方法类型：'instance' / 'class' / 'static'
        self._var_types = {}  # 变量类型追踪：var_name -> type_str (INT/FLOAT/BOOL/STRING/LIST/None)
        # R125-A2：类实例追踪 var_name -> class_name（`设 c 为 新建 X()` 时记录，
        # 函数/段入口随 _local_vars 一并清空，防跨段泄漏误判）。
        self._instance_classes = {}
        # T-0956：可调用值静态追踪——变量持有类值 / 持有“返回类值”的函数值，
        # 供动态构造后的方法分派（避免 decode 等内置同名方法截胡类方法）。
        self._var_class_values = {}
        self._var_func_return_class = {}
        self._enable_type_opt = True  # 启用类型优化
        # 模块系统支持（Level 9）
        self._imports = {}
        self._module_imports = {}   # R12C（R11A-05）：模块名 -> {导入名: (源模块, 源名)}
        self._r12c_need_lstrip = False   # R12C（R11A-08）：用到 .lstrip() 时发射 IR 辅助函数
        self._r12c_need_title = False    # R12C（R11A-08）：用到 .每个单词首字母大写() 时发射 IR 辅助函数
        self._r12c_need_split_ws = False # R12C（R11A-08）：.分割() 无参空白切分辅助  # 导入符号表：符号名 -> (模块名, 原始符号名)
        self._imported_modules = set()  # 已导入的模块名集合
        self._module_decls = []  # 待生成的外部段函数声明
        self._segment_modifiers = {}  # 段的修饰符（异步等）
        self._segment_parent = {}     # R130-A：段 reg_key -> 父段 reg_key（None=顶层）
        # T-1093：嵌套段 reg_key（纯字符串 `__nested_N__<名>`）→ 所属模块名。
        # 多模块编译时顶层段 key 是 (module, name) 元组，但嵌套段 key 是裸字符串；
        # 此前 `_seg_module_name` 对嵌套段返回 None，导致生成嵌套段时 `_current_module`
        # 丢成 None，嵌套体内直呼本模块其它顶层段会被 `_local_seg_key` 查成
        # (None, 名) 而误报「未定义的段落」（技能目录 解析技能文件 / mcp客户端
        # 造资源请求 / T-1084 根因）。收集时记录父段所属模块，生成时继承。
        self._segment_module = {}
        self._seg_lookup = {}         # R130-A：(父 reg_key 或 None, 裸名) -> reg_key 反向查表
        self._segment_local_decls = {}  # R130-A：段 reg_key -> 该段「自身」局部声明名集合（不含嵌套子段）
        self._segment_free_vars = {}  # R130-A：段 reg_key -> 自由变量有序列表（仅祖先局部，待捕获）
        self._nested_seg_counter = 0  # R130-A：嵌套段唯一编号计数器
        self._current_seg_reg_key = None  # R130-A：当前正在生成 IR 的段 reg_key
        self._current_free_vars = []  # R130-A：当前段要捕获的自由变量有序列表
        # R140-A（L-182）：当前段落/方法的**形参名集合**。`get_var`/`set_var` 用它让
        # 形参在作用域链上优先于同名模块级全局（对齐 Python：形参是局部绑定）。
        # 不放入 `_local_vars` 是因为普通局部变量与全局的既有次序（`全局 X` 声明
        # 依赖该次序）不改动——只旁路形参这一类。
        self._current_seg_param_names = set()
        self._current_module = None  # T9A: 当前生成代码所属模块名（None=单模块/主模块上下文）
        # 协程支持（Level 10）
        self._in_coroutine = False  # 当前是否在生成协程函数
        self._coro_handle_ptr = None  # 协程句柄指针（LightCoroutine*）
        self._coro_resume_point = 0  # 下一个 await 点的编号
        # R159-A（L-216 连带面）：协程版「往 entry 块插 alloca」的下标。
        # 非 None 即表示正在生成协程状态机函数；`_gen_alloca` 会把 alloca 回插到
        # entry（switch 之前）。根因：协程的 `ret void` 挂起后从 entry 的 switch
        # 直接跳进 resume 块，就地 alloca 的块**不支配** resume 块 —— 实测
        # `遍历 X 之 列表: 等待 f()` 会产 `%20 = alloca i64` 在 resume_0 里、
        # `foreach_cont` 里 load 它 → clang: Instruction does not dominate all uses
        # （生成器侧同款问题早已由 _gen_entry_insert_idx 解决，这里补协程这半边）。
        self._coro_entry_insert_idx = None
        # R160-A（L-219 子缺陷②）：类内异步方法协程的接收者帧槽位（己 的 slot 指针）。
        # 非 None 即表示「当前协程是一个类内异步方法」——完成出口经
        # `dv_coro_self_writeback` 把帧内 己 写回调用方槽位；模块级异步段为 None。
        self._coro_self_slot = None
        # R161-A（L-228）：协程帧内「临时槽位」的持久化计数与 locals 基数。
        # 协程的临时槽由 `_new_dv_slot` 发射 `dv_coro_get_local` 落到 coro->locals
        # 持久数组（下标 = _coro_temp_slot_base + i）；wrapper 的 dv_coro_create 用
        # (locals 数 + 临时槽数) 作为 num_locals，使临时槽不越界。
        self._coro_temp_slot_index = 0
        self._coro_temp_slot_base = None
        self._coro_local_count = 0
        self._coro_local_count_saved = 0
        self._coro_temp_slot_count = 0
        # R161-C（L-235）：协程内「当前生效的 catch 分发标签」。try 体内有 `等待` 时，
        # await 拿到「被等待协程以未捕获异常终结」应跳到本标签（而不是运行时 longjmp
        # ——那会跳进全局 try 栈顶，可能属于别的协程帧）。None = 当前不在 try 体内。
        self._coro_active_catch_label = None
        # ---- 生成器状态机（R10-11b 第四批B）----
        # `_gen_entry_insert_idx` 非 None 即表示「正在生成生成器状态机函数」。
        # 它同时是「往 entry 块插指令」的下标：生成器每次恢复都是重新调用，
        # 跨 `生成` 存活的一切（变量槽、临时槽、循环计数器 alloca）都必须落在
        # entry 块，否则恢复块拿不到定义 → LLVM "does not dominate all uses"。
        self._gen_entry_insert_idx = None
        self._gen_slot_index = 0        # 已用生成器槽位数
        self._gen_slot_budget = 1024    # 单生成器槽位上限（超出即报错，不静默截断）
        self._gen_yield_index = 0       # 本函数已发射的 `生成` 点数
        self._gen_resume_labels = []    # 第 k 个生成点的恢复标签
        self._gen_self_slot = None      # T-0954：实例生成器方法的 己 槽位（完成出口写回用）
        self._gen_scratch_index = 0     # T-0954：生成器内持久标量槽序号（遍历计数器等）
        # entry 回插指令的符号名序号：回插行与正文行在生成时刻交错，数字
        # 寄存器会「后造的编号小、先造的编号大」，文本序 ≠ 编号序，LLVM
        # 文本解析直接报 "expected to be numbered '%N' or greater"。所以
        # 凡是要回插 entry 的指令一律用符号名（%gslot.N / %galloc.N），
        # 不参与自动编号，正文的数字寄存器仍然单调递增。
        self._gen_entry_name_seq = 0
        # 目标平台：win32 / linux / darwin，默认根据当前系统判断
        self.target_platform = target_platform or sys.platform
        # 目标架构：x86_64 / aarch64，默认根据参数或本地架构检测
        self.target_arch = _detect_target_arch_internal(target_arch) if target_arch else 'x86_64'
        # IR 优化：SSA 值到 slot 指针的缓存，避免冗余 load/store
        self._dv_ssa_to_slot = {}  # dv_ssa_reg -> slot_ptr
        # 调试信息生成（DWARF）
        self._debug = debug
        self._debug_meta_idx = 0  # 元数据索引计数器
        self._debug_types = {}  # 缓存的调试类型
        self._current_debug_loc = None  # 当前调试位置 (line, col)
        self._debug_file_id = None  # DIFile 元数据 ID
        self._debug_cu_id = None  # DICompileUnit 元数据 ID
        self._debug_scope_id = None  # 当前调试作用域 ID
        self._debug_func_id = None  # 当前函数 DISubprogram ID
        self._debug_dv_struct_id = None  # LightValue 结构体类型 ID
        # 调试元数据行：单独收集，在 finalize 时追加到 IR 末尾
        # 因为 LLVM 要求所有 !N = !DIxxx 必须出现在文件末尾，不能在函数体中间
        self._debug_metadata_lines = []
        # 临时槽位池：使用单个数组替代多个 alloca，避免循环中动态栈分配
        self._temp_slot_pool = None  # 池数组的指针
        self._temp_slot_index = 0    # 当前可用槽位索引
        # 池大小上限（每个函数最多这么多临时槽位；真实分配量按用量回填，见
        # _begin_temp_slot_pool / _emit_temp_slot_pool）
        self._temp_slot_pool_size = 2048
        # 占位 alloca 在 self._lines 里的下标；函数体发射完毕后回填真实槽位数
        self._temp_slot_pool_line = None
        # ---- R161-B（L-217）运行时值所有权：字面量常量池 + 语句级作用域栈 ----
        # 丙：所有字符串字面量汇集到单个模块级全局 @dv_immortal_pool（**不带
        # unnamed_addr**，避免被 LLVM 合并到池外导致区间判定失效），运行时以
        # [pool, pool+size) 区间识别 IMMORTAL ⇒ 字面量求值零分配、永不释放。
        self._immortal_pool = bytearray()      # 累积字节
        self._immortal_offsets = {}            # 字符串 -> 池内偏移（按内容去重）
        # 乙：语句作用域栈。每帧 = {mark: mark 寄存器, start: 语句入口临时槽位下标}。
        # 语句出口发射：① 批量清扫本语句新建的临时槽位（释放已提升为 OWNED 的串）
        # ② dv_reset(mark) 整链回收本语句的 ARENA 临时缓冲。
        self._stmt_stack = []
        # 本函数内经 _new_dv_slot 产出的临时槽位寄存器集合（用于 set_var 判定
        # 「这是本帧刚产出的临时值 ⇒ 可 move 转移所有权」）。
        self._temp_slots_created = set()
        # 本函数内**在 entry 块分配**的具名槽位寄存器（只有它们支配函数出口，
        # 才可在 V2 epilogue 安全发射 dv_slot_release）。
        self._entry_block_slots = set()

    # ── T9A: 段名模块隔离辅助方法 ──────────────────────────────
    def _seg_reg_key(self, raw_name, module_name=None):
        """段在注册表中的 key：多模块时为 (module_name, raw_name) 元组，
        单模块（module_name=None）时为 raw_name 字符串，保持向后兼容。"""
        return (module_name, raw_name) if module_name is not None else raw_name

    def _seg_raw_name(self, reg_key):
        """从注册表 key 提取裸段名。"""
        return reg_key[1] if isinstance(reg_key, tuple) else reg_key

    def _seg_module_name(self, reg_key):
        """从注册表 key 提取模块名（单模块时返回 None）。

        T-1093：嵌套段 reg_key 是裸字符串，模块名从收集时记录的
        `_segment_module` 表继承（父段所属模块）。
        """
        if isinstance(reg_key, tuple):
            return reg_key[0]
        return getattr(self, '_segment_module', {}).get(reg_key)

    def _local_seg_key(self, raw_name):
        """在当前模块上下文中解析段的注册表 key。"""
        return self._seg_reg_key(raw_name, self._current_module)

    @property
    def is_windows(self) -> bool:
        return self.target_platform.startswith('win')

    @property
    def is_linux(self) -> bool:
        return self.target_platform.startswith('linux')

    @property
    def is_macos(self) -> bool:
        return self.target_platform == 'darwin'

    def alloca_local(self, name):
        """为局部变量分配 LightValue 栈空间（重写父类）

        注意：typed codegen 不 flush _pending_allocas（该字段仅被 append 后又
        被重置，从未发射进函数体），故走 pending 的 alloca 永远生成未定义值。
        局部变量的真正分配由 _gen_normal_segment / _gen_async_segment 在 entry
        块通过 _collect_vars_from_stmts + 批量 alloca 完成（见 3777-3780 等）。
        本方法保留父类契约：仅当变量尚未分配时才记录一个 pending 槽位编号，
        绝大多数情况下变量已被 entry 块预分配，此处守卫会跳过，不会覆盖有效
        寄存器，也不会在嵌套块内就地发射导致支配关系错误。
        """
        if name not in self._local_vars or self._local_vars[name] is None:
            reg = self.new_register()
            line = f'{reg} = alloca {LIGHTVALUE_STRUCT}'
            self._pending_allocas.append(line)
            self._local_vars[name] = reg
        return self._local_vars[name]

    # ============================================================
    # 调试信息生成（DWARF）
    # ============================================================

    def _new_debug_id(self) -> int:
        """生成新的调试元数据 ID"""
        self._debug_meta_idx += 1
        return self._debug_meta_idx

    def _get_debug_location(self, node) -> Tuple[int, int]:
        """从 AST 节点获取调试位置（行号，列号）"""
        line = getattr(node, 'lineno', 0) if node else 0
        col = getattr(node, 'col_offset', 0) if node else 0
        return (line, col)

    def _set_debug_location(self, line: int, col: int = 0):
        """设置当前调试位置"""
        self._current_debug_loc = (line, col)

    def _emit_debug_loc(self) -> str:
        """生成 !dbg 调试位置元数据引用，返回后缀字符串

        若未启用调试或未设置位置，返回空字符串；
        否则生成 !DILocation 元数据并返回 ", !dbg !N" 后缀。
        """
        if not self._debug or self._current_debug_loc is None:
            return ""
        line, col = self._current_debug_loc
        dbg_id = self._new_debug_id()
        self._emit_debug_metadata(f"!{dbg_id} = !DILocation(line: {line}, column: {col}, scope: !{self._debug_scope_id})")
        return f", !dbg !{dbg_id}"

    def _emit_debug_var(self, name: str, slot: str, line: int) -> str:
        """为局部变量生成调试信息（!DILocalVariable）

        返回 ", !dbg !N" 后缀用于附加到 store 指令。
        """
        if not self._debug:
            return ""
        var_id = self._new_debug_id()
        self._emit_debug_metadata(f'!{var_id} = !DILocalVariable(name: "{name}", arg: 0, scope: !{self._debug_scope_id}, file: !{self._debug_file_id}, line: {line})')
        return f", !dbg !{var_id}"

    def _gen_debug_types(self):
        """生成调试类型元数据（LightValue 结构体及基础类型）"""
        if not self._debug:
            return
        # LightValue 结构体类型定义
        self._debug_dv_struct_id = self._new_debug_id()
        self._debug_types['LightValue'] = self._debug_dv_struct_id
        # 内部类型 - i64
        self._debug_type_i64 = self._new_debug_id()
        self._emit_debug_metadata(f"!{self._debug_type_i64} = !DIBasicType(name: \"i64\", size: 64, align: 64, encoding: DW_ATE_unsigned)")
        # 内部类型 - i32
        self._debug_type_i32 = self._new_debug_id()
        self._emit_debug_metadata(f"!{self._debug_type_i32} = !DIBasicType(name: \"i32\", size: 32, align: 32, encoding: DW_ATE_unsigned)")
        # 内部类型 - double
        self._debug_type_double = self._new_debug_id()
        self._emit_debug_metadata(f"!{self._debug_type_double} = !DIBasicType(name: \"double\", size: 64, align: 64, encoding: DW_ATE_float)")
        # 指针类型
        self._debug_type_ptr = self._new_debug_id()
        self._emit_debug_metadata(f"!{self._debug_type_ptr} = !DIBasicType(name: \"ptr\", size: 64, align: 64)")
        # 结构体成员列表（LightValue 包含 i32, i64, double, ptr, i32, i32, i32, ptr）
        elements_id = self._new_debug_id()
        self._emit_debug_metadata(f"!{elements_id} = !{{!{self._debug_type_i32}, !{self._debug_type_i64}, !{self._debug_type_double}, !{self._debug_type_ptr}, !{self._debug_type_i32}, !{self._debug_type_i32}, !{self._debug_type_i32}, !{self._debug_type_ptr}}}")
        # DICompositeType 用于 LightValue 结构体
        self._emit_debug_metadata(f"!{self._debug_dv_struct_id} = !DICompositeType(tag: DW_TAG_structure_type, name: \"LightValue\", size: 384, align: 64, elements: !{elements_id})")

    def _gen_debug_compile_unit(self, source_file: str = ""):
        """生成调试编译单元信息（DICompileUnit + DIFile）"""
        if not self._debug:
            return
        self._debug_file_id = self._new_debug_id()
        self._debug_cu_id = self._new_debug_id()
        file_name = source_file or "input.light"
        self._emit_debug_metadata(f'!{self._debug_file_id} = !DIFile(filename: "{file_name}", directory: ".")')
        self._emit_debug_metadata(f'!{self._debug_cu_id} = distinct !DICompileUnit(language: DW_LANG_Python, file: !{self._debug_file_id}, producer: "光明编译器 v3", isOptimized: true, flags: "", runtimeVersion: 0, splitDebugInlining: false, emissionKind: FullDebug)')
        self._debug_scope_id = self._debug_cu_id

    def _gen_debug_function(self, name: str, line: int, param_names: List[str] = None):
        """生成函数调试信息（DISubprogram）

        调用后会切换当前调试作用域到该函数。
        """
        if not self._debug:
            return
        self._debug_func_id = self._new_debug_id()
        # 函数类型元数据（DISubroutineType）
        func_type_id = self._new_debug_id()
        # 返回类型列表（简化：返回 LightValue）
        ret_types_id = self._new_debug_id()
        self._emit_debug_metadata(f"!{ret_types_id} = !{{!{self._debug_dv_struct_id}}}")
        self._emit_debug_metadata(f"!{func_type_id} = !DISubroutineType(types: !{ret_types_id})")
        # 简化处理：使用 LightValue 作为所有参数和返回类型
        self._emit_debug_metadata(f'!{self._debug_func_id} = distinct !DISubprogram(name: "{name}", scope: !{self._debug_file_id}, file: !{self._debug_file_id}, line: {line}, type: !{func_type_id}, scopeLine: {line}, flags: DIFlagPrototyped, spFlags: DISPFlagDefinition, unit: !{self._debug_cu_id})')
        self._debug_scope_id = self._debug_func_id

    def _end_debug_function(self):
        """结束当前函数的调试作用域，恢复到编译单元作用域"""
        if self._debug:
            self._debug_scope_id = self._debug_cu_id

    def _emit_debug_metadata(self, line: str):
        """将调试元数据行收集到单独列表，在 finalize 时追加到 IR 末尾"""
        self._debug_metadata_lines.append(line)

    def _emit_r12c_string_helpers(self):
        """R12C（R11A-08）：一次性发射 .lstrip() / .每个单词首字母大写() 的
        IR 辅助函数。单遍状态机 + alloca 计数器（无 phi），libc isspace/
        isalpha/toupper/tolower/strlen/malloc（runtime 已链接 libc）。"""
        lv = LIGHTVALUE_STRUCT
        if self._r12c_need_lstrip:
            already = {l for l in self._lines if l.startswith('declare')}
            if 'declare i64 @strlen(ptr)' not in already:
                self.emit('declare i64 @strlen(ptr)')
            # R117-B：同一模块同时用到 lstrip 与 split_ws 时，两处都无条件发
            # `declare i32 @isspace(i32)` → clang 报 invalid redefinition。
            # 与 strlen 同口径做去重（字符串工具轻量.light 首例）。
            if 'declare i32 @isspace(i32)' not in already:
                self.emit('declare i32 @isspace(i32)')
            self.emit('define internal void @_r12c_lstrip(ptr %result, ptr %str_ptr) {')
            self.emit('entry:')
            self.emit(f'  %sv = load {lv}, ptr %str_ptr')
            self.emit(f'  %s = extractvalue {lv} %sv, 3')
            self.emit('  %isnull = icmp eq ptr %s, null')
            self.emit('  %len0 = call i64 @strlen(ptr %s)')
            self.emit('  %len = select i1 %isnull, i64 0, i64 %len0')
            self.emit('  %out = call ptr @malloc(i64 %len)')
            self.emit('  %i_ptr = alloca i64')
            self._lines.append('  %w_ptr = alloca i64')
            self._lines.append('  store i64 0, ptr %i_ptr')
            self._lines.append('  store i64 0, ptr %w_ptr')
            self._lines.append('  br label %loop')
            self._lines.append('loop:')
            self._lines.append('  %i = load i64, ptr %i_ptr')
            self._lines.append('  %cont = icmp slt i64 %i, %len')
            self._lines.append('  br i1 %cont, label %body, label %done')
            self._lines.append('body:')
            self._lines.append('  %cp = getelementptr inbounds i8, ptr %s, i64 %i')
            self._lines.append('  %c = load i8, ptr %cp')
            self._lines.append('  %c32 = zext i8 %c to i32')
            self._lines.append('  %ws = call i32 @isspace(i32 %c32)')
            self._lines.append('  %is_ws = icmp ne i32 %ws, 0')
            self._lines.append('  br i1 %is_ws, label %skip, label %keep')
            self._lines.append('skip:')
            self._lines.append('  %ni = add i64 %i, 1')
            self._lines.append('  store i64 %ni, ptr %i_ptr')
            self._lines.append('  br label %loop')
            self._lines.append('keep:')
            self._lines.append('  %w = load i64, ptr %w_ptr')
            self._lines.append('  %op = getelementptr inbounds i8, ptr %out, i64 %w')
            self._lines.append('  store i8 %c, ptr %op')
            self._lines.append('  %nw = add i64 %w, 1')
            self._lines.append('  store i64 %nw, ptr %w_ptr')
            self._lines.append('  %ni2 = add i64 %i, 1')
            self._lines.append('  store i64 %ni2, ptr %i_ptr')
            self._lines.append('  br label %loop')
            self._lines.append('done:')
            self._lines.append('  %wf = load i64, ptr %w_ptr')
            self._lines.append('  %zp = getelementptr inbounds i8, ptr %out, i64 %wf')
            self._lines.append('  store i8 0, ptr %zp')
            self._lines.append(f'  %t_p = getelementptr inbounds {lv}, ptr %result, i32 0, i32 0')
            self._lines.append('  store i32 3, ptr %t_p')
            self._lines.append(f'  %i_p = getelementptr inbounds {lv}, ptr %result, i32 0, i32 1')
            self._lines.append('  store i64 0, ptr %i_p')
            self._lines.append(f'  %f_p = getelementptr inbounds {lv}, ptr %result, i32 0, i32 2')
            self._lines.append('  store double 0.0, ptr %f_p')
            self._lines.append(f'  %s_p = getelementptr inbounds {lv}, ptr %result, i32 0, i32 3')
            self._lines.append('  store ptr %out, ptr %s_p')
            self._lines.append(f'  %b_p = getelementptr inbounds {lv}, ptr %result, i32 0, i32 4')
            self._lines.append('  store i32 0, ptr %b_p')
            self._lines.append('  ret void')
            self._lines.append('}')
        if self._r12c_need_title:
            already = {l for l in self._lines if l.startswith('declare')}
            if 'declare i64 @strlen(ptr)' not in already:
                self.emit('declare i64 @strlen(ptr)')
            self.emit('declare i32 @isalpha(i32)')
            self.emit('declare i32 @toupper(i32)')
            self.emit('declare i32 @tolower(i32)')
            self.emit('define internal void @_r12c_title(ptr %result, ptr %str_ptr) {')
            self.emit('entry:')
            self.emit(f'  %sv = load {lv}, ptr %str_ptr')
            self.emit(f'  %s = extractvalue {lv} %sv, 3')
            self.emit('  %isnull = icmp eq ptr %s, null')
            self.emit('  %len0 = call i64 @strlen(ptr %s)')
            self.emit('  %len = select i1 %isnull, i64 0, i64 %len0')
            self.emit('  %out = call ptr @malloc(i64 %len)')
            self.emit('  %i_ptr = alloca i64')
            self._lines.append('  %w_ptr = alloca i64')
            self._lines.append('  %pa_ptr = alloca i8')
            self._lines.append('  store i64 0, ptr %i_ptr')
            self._lines.append('  store i64 0, ptr %w_ptr')
            self._lines.append('  store i8 0, ptr %pa_ptr')
            self._lines.append('  br label %loop')
            self._lines.append('loop:')
            self._lines.append('  %i = load i64, ptr %i_ptr')
            self._lines.append('  %cont = icmp slt i64 %i, %len')
            self._lines.append('  br i1 %cont, label %body, label %done')
            self._lines.append('body:')
            self._lines.append('  %cp = getelementptr inbounds i8, ptr %s, i64 %i')
            self._lines.append('  %c = load i8, ptr %cp')
            self._lines.append('  %c32 = zext i8 %c to i32')
            self._lines.append('  %a = call i32 @isalpha(i32 %c32)')
            self._lines.append('  %is_a = icmp ne i32 %a, 0')
            self._lines.append('  br i1 %is_a, label %alpha, label %other')
            self._lines.append('alpha:')
            self._lines.append('  %w1 = load i64, ptr %w_ptr')
            self._lines.append('  %op1 = getelementptr inbounds i8, ptr %out, i64 %w1')
            self._lines.append('  %pa = load i8, ptr %pa_ptr')
            self._lines.append('  %first = icmp eq i8 %pa, 0')
            self._lines.append('  %up = call i32 @toupper(i32 %c32)')
            self._lines.append('  %lo = call i32 @tolower(i32 %c32)')
            self._lines.append('  %sel = select i1 %first, i32 %up, i32 %lo')
            self._lines.append('  %ob = trunc i32 %sel to i8')
            self._lines.append('  store i8 %ob, ptr %op1')
            self._lines.append('  %nw1 = add i64 %w1, 1')
            self._lines.append('  store i64 %nw1, ptr %w_ptr')
            self._lines.append('  store i8 1, ptr %pa_ptr')
            self._lines.append('  br label %next')
            self._lines.append('other:')
            self._lines.append('  %w2 = load i64, ptr %w_ptr')
            self._lines.append('  %op2 = getelementptr inbounds i8, ptr %out, i64 %w2')
            self._lines.append('  store i8 %c, ptr %op2')
            self._lines.append('  %nw2 = add i64 %w2, 1')
            self._lines.append('  store i64 %nw2, ptr %w_ptr')
            self._lines.append('  store i8 0, ptr %pa_ptr')
            self._lines.append('  br label %next')
            self._lines.append('next:')
            self._lines.append('  %ni = add i64 %i, 1')
            self._lines.append('  store i64 %ni, ptr %i_ptr')
            self._lines.append('  br label %loop')
            self._lines.append('done:')
            self._lines.append('  %wf = load i64, ptr %w_ptr')
            self._lines.append('  %zp = getelementptr inbounds i8, ptr %out, i64 %wf')
            self._lines.append('  store i8 0, ptr %zp')
            self._lines.append(f'  %t_p = getelementptr inbounds {lv}, ptr %result, i32 0, i32 0')
            self._lines.append('  store i32 3, ptr %t_p')
            self._lines.append(f'  %i_p = getelementptr inbounds {lv}, ptr %result, i32 0, i32 1')
            self._lines.append('  store i64 0, ptr %i_p')
            self._lines.append(f'  %f_p = getelementptr inbounds {lv}, ptr %result, i32 0, i32 2')
            self._lines.append('  store double 0.0, ptr %f_p')
            self._lines.append(f'  %s_p = getelementptr inbounds {lv}, ptr %result, i32 0, i32 3')
            self._lines.append('  store ptr %out, ptr %s_p')
            self._lines.append(f'  %b_p = getelementptr inbounds {lv}, ptr %result, i32 0, i32 4')
            self._lines.append('  store i32 0, ptr %b_p')
            self._lines.append('  ret void')
            self._lines.append('}')
        if self._r12c_need_split_ws:
            already = {l for l in self._lines if l.startswith('declare')}
            if 'declare i64 @strlen(ptr)' not in already:
                self.emit('declare i64 @strlen(ptr)')
            if 'declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1, i1)' not in already:
                self.emit('declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1, i1)')
            # R117-B：同上（lstrip 与 split_ws 共用 isspace 声明，去重要放在两处）
            if 'declare i32 @isspace(i32)' not in already:
                self.emit('declare i32 @isspace(i32)')
            self.emit('define internal void @_r12c_split_ws(ptr %result, ptr %str_ptr) {')
            self.emit('entry:')
            self.emit(f'  %sv = load {lv}, ptr %str_ptr')
            self.emit(f'  %s = extractvalue {lv} %sv, 3')
            self.emit('  %isnull = icmp eq ptr %s, null')
            self.emit('  %len0 = call i64 @strlen(ptr %s)')
            self.emit('  %len = select i1 %isnull, i64 0, i64 %len0')
            self.emit('  %list_slot = alloca ' + lv)
            self.emit('  %elem = alloca ' + lv)
            self.emit('  %res2 = alloca ' + lv)
            self.emit('  %i_ptr = alloca i64')
            self.emit('  %start_ptr = alloca i64')
            self.emit('  store i64 0, ptr %i_ptr')
            self.emit('  store i64 0, ptr %start_ptr')
            self.emit('  call void @dv_list_new(ptr %list_slot)')
            self.emit('  br label %loop')
            self.emit('loop:')
            self.emit('  %i = load i64, ptr %i_ptr')
            self.emit('  %cont = icmp slt i64 %i, %len')
            self.emit('  br i1 %cont, label %body, label %tail')
            self.emit('body:')
            self.emit('  %cp = getelementptr inbounds i8, ptr %s, i64 %i')
            self._lines.append('  %c = load i8, ptr %cp')
            self._lines.append('  %c32 = zext i8 %c to i32')
            self._lines.append('  %ws = call i32 @isspace(i32 %c32)')
            self._lines.append('  %is_ws = icmp ne i32 %ws, 0')
            self._lines.append('  br i1 %is_ws, label %flush_a, label %keep')
            self._lines.append('flush_a:')
            self._lines.append('  %start1 = load i64, ptr %start_ptr')
            self._lines.append('  %plen1 = sub i64 %i, %start1')
            self._lines.append('  %cap1 = add i64 %plen1, 1')
            self._lines.append('  %buf1 = call ptr @malloc(i64 %cap1)')
            self._lines.append('  %sp1 = getelementptr inbounds i8, ptr %s, i64 %start1')
            self._lines.append('  call void @llvm.memcpy.p0.p0.i64(ptr %buf1, ptr %sp1, i64 %plen1, i1 false, i1 false)')
            self._lines.append('  %zp1 = getelementptr inbounds i8, ptr %buf1, i64 %plen1')
            self._lines.append('  store i8 0, ptr %zp1')
            self._lines.append('  call void @dv_str(ptr %elem, ptr %buf1)')
            self._lines.append('  call void @free(ptr %buf1)')
            self._lines.append('  %cur1 = load ' + lv + ', ptr %list_slot')
            self._lines.append('  call void @dv_list_append(ptr %res2, ptr %list_slot, ptr %elem)')
            self._lines.append('  %res1 = load ' + lv + ', ptr %res2')
            self._lines.append('  store ' + lv + ' %res1, ptr %list_slot')
            self._lines.append('  %ni1 = add i64 %i, 1')
            self._lines.append('  store i64 %ni1, ptr %i_ptr')
            self._lines.append('  store i64 %ni1, ptr %start_ptr')
            self._lines.append('  br label %loop')
            self._lines.append('keep:')
            self._lines.append('  %ni2 = add i64 %i, 1')
            self._lines.append('  store i64 %ni2, ptr %i_ptr')
            self._lines.append('  br label %loop')
            self._lines.append('tail:')
            self._lines.append('  %start2 = load i64, ptr %start_ptr')
            self._lines.append('  %plen2 = sub i64 %len, %start2')
            self._lines.append('  %cap2 = add i64 %plen2, 1')
            self._lines.append('  %buf2 = call ptr @malloc(i64 %cap2)')
            self._lines.append('  %sp2 = getelementptr inbounds i8, ptr %s, i64 %start2')
            self._lines.append('  call void @llvm.memcpy.p0.p0.i64(ptr %buf2, ptr %sp2, i64 %plen2, i1 false, i1 false)')
            self._lines.append('  %zp2 = getelementptr inbounds i8, ptr %buf2, i64 %plen2')
            self._lines.append('  store i8 0, ptr %zp2')
            self._lines.append('  call void @dv_str(ptr %elem, ptr %buf2)')
            self._lines.append('  call void @free(ptr %buf2)')
            self._lines.append('  %cur2 = load ' + lv + ', ptr %list_slot')
            self._lines.append('  call void @dv_list_append(ptr %res2, ptr %list_slot, ptr %elem)')
            self._lines.append('  %res2v = load ' + lv + ', ptr %res2')
            self._lines.append('  store ' + lv + ' %res2v, ptr %list_slot')
            self._lines.append('  %final = load ' + lv + ', ptr %list_slot')
            self._lines.append('  store ' + lv + ' %final, ptr %result')
            self._lines.append('  ret void')
            self._lines.append('}')


    def finalize(self) -> str:
        """覆写父类方法：在生成 IR 时追加调试元数据"""
        # R12C（R11A-08）：先发射本批按需的字符串辅助函数
        self._emit_r12c_string_helpers()
        # 先把调试元数据追加到 _lines 末尾

        if self._debug and self._debug_metadata_lines:
            self._lines.append('')
            self._lines.extend(self._debug_metadata_lines)
        return super().finalize()

    # ============================================================
    # 类型控制
    # ============================================================

    def _declare_typed_runtime(self):
        """声明类型版的运行时函数（所有 LightValue 通过 ptr 传递）"""
        funcs = [
            f'declare void @dv_int(ptr, i64)',
            f'declare void @dv_float(ptr, double)',
            f'declare void @dv_str(ptr, ptr)',
            f'declare void @dv_bool(ptr, i32)',
            f'declare void @dv_null(ptr)',
            f'declare i32 @dv_is_null(ptr)',
            # R153：`是空`（null 或 空字符串）与 `is_null`/`null?`（严格 null）分家
            f'declare i32 @dv_is_empty(ptr)',
            f'declare void @dv_null_coalesce(ptr, ptr, ptr)',
            f'declare void @dv_safe_get(ptr, ptr, ptr)',
            f'declare void @dv_add(ptr, ptr, ptr)',
            f'declare void @dv_sub(ptr, ptr, ptr)',
            f'declare void @dv_mul(ptr, ptr, ptr)',
            f'declare void @dv_div(ptr, ptr, ptr)',
            f'declare i32 @dv_eq(ptr, ptr)',
            f'declare i32 @dv_lt(ptr, ptr)',
            f'declare i32 @dv_gt(ptr, ptr)',
            f'declare i32 @dv_le(ptr, ptr)',
            f'declare i32 @dv_ge(ptr, ptr)',
            f'declare void @dv_println(ptr)',
            f'declare void @dv_print(ptr)',
            f'declare void @dv_write_error(ptr)',
            f'declare void @dv_input(ptr)',
            f'declare ptr @llvm.stacksave()',
            f'declare void @llvm.stackrestore(ptr)',
            f'declare void @dv_read_n_bytes(ptr, i64)',
            f'declare void @dv_concat(ptr, ptr, ptr)',
            f'declare i64 @dv_str_len(ptr)',
            f'declare void @dv_str_get(ptr, ptr, i64)',
            f'declare void @dv_deref_value(ptr, ptr)',
            f'declare void @dv_list_new(ptr)',
            f'declare i64 @dv_list_len(ptr)',
            f'declare i64 @dv_len(ptr)',
            f'declare void @dv_ord(ptr, ptr)',
            f'declare void @dv_chr(ptr, ptr)',
            f'declare void @dv_hex(ptr, ptr)',
            f'declare void @dv_list_get(ptr, ptr, i64)',
            f'declare void @dv_list_slice(ptr, ptr, i64, i64)',
            f'declare void @dv_list_append(ptr, ptr, ptr)',
            # 元组操作（R10-11a）
            f'declare void @dv_tuple_new(ptr)',
            f'declare void @dv_tuple_append(ptr, ptr, ptr)',
            f'declare void @dv_tuple_get(ptr, ptr, i64)',
            f'declare i64 @dv_tuple_len(ptr)',
            f'declare void @dv_list_insert(ptr, ptr, i64, ptr)',
            f'declare void @dv_list_remove(ptr, ptr, i64)',
            f'declare void @dv_list_pop(ptr, ptr, i64)',
            f'declare void @dv_list_set(ptr, ptr, i64, ptr)',
            f'declare i64 @dv_list_index_of(ptr, ptr)',
            f'declare i64 @dv_list_contains(ptr, ptr)',
            # T-1113：repr(x) —— Python repr 口径（与 转字符串 区分：字符串带引号/转义）
            f'declare void @dv_repr(ptr, ptr)',
            f'declare void @dv_list_reverse(ptr, ptr)',
            f'declare void @dv_list_sort(ptr, ptr)',
            f'declare void @dv_list_clear(ptr, ptr)',
            f'declare void @dv_sin(ptr, ptr)',
            f'declare void @dv_cos(ptr, ptr)',
            f'declare void @dv_sqrt(ptr, ptr)',
            f'declare void @dv_abs(ptr, ptr)',
            f'declare void @dv_pow(ptr, ptr, ptr)',
            f'declare void @dv_floor(ptr, ptr)',
            f'declare void @dv_ceil(ptr, ptr)',
            f'declare void @dv_mod(ptr, ptr, ptr)',
            # 数学扩展（第三批）
            f'declare void @dv_tan(ptr, ptr)',
            f'declare void @dv_asin(ptr, ptr)',
            f'declare void @dv_acos(ptr, ptr)',
            f'declare void @dv_atan(ptr, ptr)',
            f'declare void @dv_atan2(ptr, ptr, ptr)',
            f'declare void @dv_log(ptr, ptr)',
            f'declare void @dv_log2(ptr, ptr)',
            f'declare double @dv_random()',
            f'declare void @dv_random_seed(i64)',
            f'declare i64 @dv_random_bits(i64)',
            # T-0957：闭区间随机整数（random.randint 语义，MT19937 拒绝采样）
            f'declare i64 @dv_random_int(i64, i64)',
            f'declare void @dv_log10(ptr, ptr)',
            f'declare void @dv_exp(ptr, ptr)',
            f'declare void @dv_round(ptr, ptr)',
            f'declare void @dv_trunc(ptr, ptr)',
            f'declare void @dv_sign(ptr, ptr)',
            f'declare void @dv_hypot(ptr, ptr, ptr)',
            f'declare void @dv_degrees(ptr, ptr)',
            f'declare void @dv_radians(ptr, ptr)',
            f'declare void @dv_min(ptr, ptr, ptr)',
            f'declare void @dv_max(ptr, ptr, ptr)',
            f'declare void @dv_gcd(ptr, ptr, ptr)',
            f'declare void @dv_lcm(ptr, ptr, ptr)',
            f'declare void @dv_substr(ptr, ptr, i64, i64)',
            f'declare i64 @dv_str_find(ptr, ptr)',
            f'declare i64 @dv_str_rfind(ptr, ptr)',
            f'declare void @dv_str_rstrip(ptr, ptr, ptr)',
            f'declare void @dv_upper(ptr, ptr)',
            f'declare void @dv_lower(ptr, ptr)',
            f'declare void @dv_trim(ptr, ptr)',
            f'declare void @dv_str_replace(ptr, ptr, ptr, ptr)',
            # 字符串扩展（第三批）
            f'declare void @dv_str_repeat(ptr, ptr, ptr)',
            f'declare i32 @dv_str_contains(ptr, ptr)',
            f'declare i32 @dv_str_starts_with(ptr, ptr)',
            f'declare i32 @dv_str_ends_with(ptr, ptr)',
            f'declare i64 @dv_str_count(ptr, ptr)',
            f'declare void @dv_str_rjust(ptr, ptr, ptr, ptr)',
            f'declare void @dv_str_ljust(ptr, ptr, ptr, ptr)',
            f'declare void @dv_str_center(ptr, ptr, ptr, ptr)',
            f'declare void @dv_str_reverse(ptr, ptr)',
            f'declare void @dv_str_split(ptr, ptr, ptr)',
            f'declare void @dv_path_join(ptr, ptr, ptr)',
            f'declare void @dv_path_dirname(ptr, ptr)',
            f'declare void @dv_path_basename(ptr, ptr)',
            f'declare void @dv_abspath(ptr, ptr)',
            f'declare void @dv_to_int(ptr, ptr)',
            f'declare void @dv_to_float(ptr, ptr)',
            f'declare void @dv_to_bool_val(ptr, ptr)',
            f'declare i32 @dv_to_bool(ptr)',
            f'declare double @dv_timestamp()',
            f'declare ptr @dv_format_time(double, ptr)',
            f'declare void @dv_sleep(double)',
            f'declare double @dv_clock()',
            f'declare i32 @dv_file_exists(ptr)',
            f'declare ptr @dv_read_file(ptr)',
            f'declare void @dv_write_file(ptr, ptr)',
            f'declare void @dv_append_file(ptr, ptr)',
            f'declare i32 @dv_atomic_write(ptr, ptr, i64)',
            f'declare void @dv_open_file(ptr, ptr, ptr, ptr)',
            f'declare void @dv_file_write(ptr, ptr, ptr)',
            f'declare void @dv_file_close(ptr, ptr)',
            f'declare void @dv_file_read(ptr, ptr)',
            # T-1035：f.readline()（读一行，EOF 返回空串；JSONL.light 行循环依赖）
            f'declare void @dv_file_readline(ptr, ptr)',
            f'declare i64 @dv_file_size(ptr)',
            f'declare i32 @dv_delete_file(ptr)',
            f'declare void @dv_list_dir(ptr, ptr)',
            f'declare void @dv_foreach_get(ptr, ptr, i64)',
            # T7D：原生 LightValue 列表 join（取代 legacy dv_str_join：其按旧解释器
            # "list:..." 序列化串解析，codegen 传原生列表指针恒返空，见 T6A-04）
            f'declare void @dv_list_join(ptr, ptr, ptr)',
            f'declare ptr @dv_getenv(ptr)',
            f'declare i32 @dv_setenv(ptr, ptr)',
            # T-1034：os.replace / os.getpid 原生原语（runtime_typed.c 同名函数）
            f'declare i32 @dv_replace_file(ptr, ptr)',
            f'declare i64 @dv_getpid()',
            f'declare ptr @dv_getcwd()',
            f'declare i32 @dv_chdir(ptr)',
            f'declare i32 @dv_system(ptr)',
            # T-1054：原生进程/管道/流句柄。全部以 LightValue* 出入，保持与
            # 既有 *_file_* 内建同一 ABI；read/write/close 方法名不变，
            # runtime 按句柄类型分派（文件 FILE* / 流 HANDLE|fd）。
            f'declare void @dv_process_spawn(ptr, ptr, ptr, ptr, ptr, ptr, ptr, ptr)',
            f'declare void @dv_process_stream(ptr, ptr, i64)',
            f'declare void @dv_process_pid(ptr, ptr)',
            f'declare void @dv_process_wait(ptr, ptr, ptr)',
            f'declare void @dv_process_poll(ptr, ptr)',
            f'declare void @dv_process_terminate(ptr, ptr)',
            f'declare void @dv_pipe_create(ptr)',
            f'declare void @dv_stream_write(ptr, ptr, ptr)',
            f'declare void @dv_stream_read(ptr, ptr, ptr)',
            f'declare void @dv_stream_readline(ptr, ptr)',
            f'declare void @dv_stream_close(ptr, ptr)',
            f'declare void @dv_stream_flush(ptr, ptr)',
            f'declare void @dv_stream_eof(ptr, ptr)',
            f'declare void @dv_exit(i32)',
            f'declare void @dv_init_args(i32, ptr)',
            f'declare void @dv_get_args(ptr)',
            f'declare void @dv_try_enter(ptr, ptr)',
            f'declare void @dv_try_end()',
            f'declare ptr @dv_try_push()',
            f'declare void @dv_try_pop()',
            f'declare void @dv_throw(ptr)',
            f'declare ptr @dv_get_exception_str()',
            f'declare void @dv_clear_exception()',
            f'declare void @dv_throw_exception(ptr)',
            f'declare void @dv_get_current_exception(ptr)',
            f'declare void @dv_set_current_exception(ptr)',
            f'declare i32 @dv_exception_match(ptr, ptr)',
            f'declare void @dv_clear_exception_obj()',
            # 类系统
            f'declare void @dv_class_new(ptr, i32)',
            f'declare void @dv_class_set_member(ptr, ptr, ptr)',
            f'declare void @dv_class_get_member(ptr, ptr, ptr)',
            f'declare i32 @dv_register_class(ptr, ptr)',
            f'declare i32 @dv_register_method(ptr, ptr, ptr)',
            f'declare i32 @dv_register_attr(ptr, ptr)',
            # 接口系统（Level 7）
            f'declare i32 @dv_register_interface(ptr)',
            f'declare i32 @dv_register_interface_method(ptr, ptr, ptr)',
            f'declare i32 @dv_register_class_implements(ptr, ptr)',
            f'declare i32 @dv_class_implements_interface(ptr, ptr)',
            f'declare ptr @dv_find_method(ptr, ptr)',
            f'declare void @dv_class_new_named(ptr, ptr)',
            f'declare void @dv_cell_wrap(ptr)',
            f'declare void @dv_get_class_name(ptr, ptr, i32)',
            f'declare void @dv_value_to_string(ptr, ptr)',
            f'declare void @dv_call_method(ptr, ptr, ptr, ptr, i32)',
            f'declare void @dv_call_super_method(ptr, ptr, ptr, ptr, ptr, i32)',
            f'declare i32 @dv_isinstance(ptr, ptr)',
            f'declare i32 @dv_isinstance_value(ptr, ptr)',
            f'declare i32 @dv_is_sub_class(ptr, ptr)',
            f'declare i32 @dv_is_sub_class_from_value(ptr, ptr)',
            f'declare i32 @dv_has_attr(ptr, ptr)',
            f'declare void @dv_get_type_name(ptr, ptr, i32)',
            f'declare i32 @strcmp(ptr, ptr)',
            f'declare i32 @dv_register_class_method(ptr, ptr, ptr)',
            f'declare i32 @dv_register_static_method(ptr, ptr, ptr)',
            f'declare void @dv_call_class_method(ptr, ptr, ptr, ptr, i32)',
            f'declare void @dv_call_static_method(ptr, ptr, ptr, ptr, i32)',
            f'declare void @dv_obj_release_slot(ptr)',
            f'declare void @dv_obj_deepcopy_self(ptr)',
            f'declare void @dv_value_disown(ptr)',
            # 接口 vtable 分发
            f'declare i32 @dv_call_interface_method(ptr, ptr, ptr, ptr, ptr, i32)',
            # 异常栈追踪
            f'declare void @dv_stack_push(ptr, ptr, i32)',
            f'declare void @dv_stack_pop()',
            f'declare void @dv_create_exception_with_cause(ptr, ptr, ptr, ptr)',
            f'declare i64 @dv_exception_to_full_string(ptr, ptr, i32)',
            # 字典操作
            f'declare void @dv_dict_new(ptr)',
            f'declare void @dv_dict_set(ptr, ptr, ptr, ptr)',
            # T7B / T5C-05 变参收集
            f'declare void @dv_collect_varargs(ptr, ptr, i64, i64)',
            f'declare void @dv_collect_kwargs(ptr, ptr, i64, i64)',
            # T7B / T5C-03 索引赋值（按运行时类型分派 list/dict）
            f'declare void @dv_index_set(ptr, ptr, ptr, ptr)',
            f'declare void @dv_dict_get(ptr, ptr, ptr)',
            # T7D：3 参 字典获取（带默认值，键缺失返回默认）
            f'declare void @dv_dict_get_def(ptr, ptr, ptr, ptr)',
            # L-203：属性访问运行时分派（dict→dv_dict_get，其余→dv_class_get_member）
            f'declare void @dv_property_get(ptr, ptr, ptr)',
            # R117-B 桶②：Python 直通名运行时支撑（src/llvm/runtime_typed.c 末尾同名函数）
            f'declare i32 @dv_is_callable(ptr)',
            # R119-A1：中文「是函数」运行时支撑（判定 LightValue 是否为函数类型）
            f'declare i32 @dv_is_function(ptr)',
            f'declare void @dv_getattr_default(ptr, ptr, ptr, ptr)',
            # T-1072：取可选(容器, 键[, 默认]) 运行时支撑（dict→按键类型严格匹配，非 dict→成员，失败回落默认）
            f'declare void @dv_take_optional(ptr, ptr, ptr, ptr)',
            # T-1082：五个原生内建补齐（对齐 stdlib/builtins.py 同名语义）
            f'declare void @dv_deep_copy(ptr, ptr)',
            f'declare void @dv_home_dir(ptr)',
            f'declare void @dv_remove_tree(ptr, ptr)',
            f'declare void @dv_handle_stat(ptr, ptr)',
            # T-1093：8 个打开标志常量（只读/只写/新建/截断/追加/独占/二进制/不跟随符号链接）
            f'declare i64 @dv_open_flag(i64)',
            # T-1102：低级文件 I/O 族（对齐 stdlib/builtins.py 低级打开/低级读/低级写/低级关闭）
            f'declare i64 @dv_low_open(ptr, i64, i64)',
            f'declare void @dv_low_read(ptr, ptr, i64)',
            f'declare void @dv_low_write(ptr, ptr, ptr)',
            f'declare void @dv_low_close(ptr, ptr)',
            f'declare void @dv_sort_list_ex(ptr, ptr, ptr, ptr)',
            f'declare void @dv_random_bytes(ptr, i64)',
            f'declare void @dv_decode_str(ptr, ptr, ptr)',
            # R122-A1：_light_bytes_split 运行时支撑（bytes 版切分，语义对齐转译腿 helper）
            f'declare void @dv_bytes_split(ptr, ptr, ptr)',
            # T-0609：bytes 一等类型（LV_TYPE_BYTES=27）原语
            f'declare void @dv_bytes_raw(ptr, ptr, i64)',
            f'declare void @dv_bytes_from_hex(ptr, ptr)',
            f'declare void @dv_bytes_encode(ptr, ptr, ptr)',
            f'declare void @dv_bytes_decode(ptr, ptr, ptr)',
            f'declare void @dv_bytes_get(ptr, ptr, i64)',
            f'declare void @dv_shallow_copy(ptr, ptr)',
            f'declare void @dv_dict_has(ptr, ptr, ptr)',
            f'declare void @dv_dict_keys(ptr, ptr)',
            f'declare void @dv_dict_remove(ptr, ptr, ptr)',
            f'declare void @dv_dict_values(ptr, ptr)',
            # R118-A：函数值一等类型运行时支撑
            f'declare void @dv_make_function_value(ptr, ptr, ptr)',
            # T-0956：一等类值（LV_TYPE_CLASS=28），可存变量/返回/调用构造
            f'declare void @dv_new_class_value(ptr, ptr)',
            f'declare void @dv_call_value(ptr, ptr, ptr, i32)',
            f'declare void @dv_throw_not_callable(ptr)',
            # 文件系统扩展
            f'declare i32 @dv_mkdir(ptr)',
            f'declare i32 @dv_rmdir(ptr)',
            f'declare i32 @dv_makedirs(ptr)',
            f'declare i32 @dv_rename_file(ptr, ptr)',
            f'declare i32 @dv_copy_file(ptr, ptr)',
            f'declare i32 @dv_copy_dir(ptr, ptr)',
            f'declare void @dv_find_dir_list(ptr, ptr, ptr, i64)',
            f'declare i32 @dv_is_file(ptr)',
            f'declare i32 @dv_is_dir(ptr)',
            # T-1113：IEEE 754 负零（-0.0）判定
            f'declare i32 @dv_is_negative_zero(ptr)',
            # R147-A：文件系统 16 段地板原语（stat/realpath/二进制/环境枚举，
            # 对齐 src 腿 builtin_map:542/543/551/511/512 + builtins.py）
            f'declare void @dv_file_stat(ptr, ptr)',
            f'declare void @dv_realpath(ptr, ptr)',
            f'declare void @dv_read_bytes(ptr, ptr)',
            f'declare i32 @dv_write_bytes(ptr, ptr)',
            f'declare void @dv_env_list(ptr)',
            # R147-A 二阶段：文件句柄随机访问（f.seek/f.tell，whence 0/1/2 对齐 Python）
            f'declare void @dv_file_seek(ptr, ptr, i64, i64)',
            f'declare void @dv_file_tell(ptr, ptr)',
            # R148-A：JSON 内部级联解耦——C 层 JSON 原语（对齐 stdlib/JSON核心.light 纯光明语义）
            f'declare void @dv_json_parse(ptr, ptr)',
            f'declare void @dv_json_serialize(ptr, ptr)',
            f'declare void @dv_json_serialize_safe(ptr, ptr)',
            f'declare void @dv_tostring_auto(ptr, ptr)',
            f'declare void @dv_json_serialize_pretty(ptr, ptr, i64)',
            # R149-A：文件系统平台原语第一批（对齐 stdlib/文件系统.py 参考语义）
            f'declare void @dv_fs_access(ptr, ptr, i64)',
            f'declare void @dv_fs_chmod(ptr, ptr, i64)',
            f'declare void @dv_fs_symlink(ptr, ptr, ptr)',
            f'declare void @dv_fs_readlink(ptr, ptr)',
            f'declare void @dv_fs_statvfs(ptr, ptr)',
            # R150-A：文件系统建议锁（对齐 stdlib/文件系统.py 文件锁定/文件解锁）
            f'declare void @dv_fs_lock(ptr, ptr, i64)',
            f'declare void @dv_fs_unlock(ptr, ptr)',
            # R151-C：设置文件所有者 dv_fs_chown（对齐 stdlib/文件系统.py:708）
            f'declare void @dv_fs_chown(ptr, ptr, i64, i64)',
            # R151-D1：线程原语 + 目录监控（对齐 stdlib/文件系统.py 参考语义）。
            # 全部 void 返回 + 首参 LightValue* result，与 runtime_typed.c 定义一致；
            # 调用统一走 _call_dv_func（它会把 LightValue 实参存进槽位再传 ptr）。
            f'declare void @dv_thread_spawn(ptr, ptr, ptr)',
            f'declare void @dv_thread_join(ptr, i64)',
            f'declare void @dv_thread_stop(ptr, i64)',
            f'declare void @dv_fs_watch_start(ptr, ptr, ptr, ptr, double)',
            f'declare void @dv_fs_watch_stop(ptr, ptr)',
            f'declare void @dv_fs_watch_stop_all(ptr)',
            # R151-D2：归档/解压（store 模式 zip + 未压缩 tar，对齐 stdlib/文件系统.py）
            f'declare void @dv_archive_create(ptr, ptr, ptr, ptr)',
            f'declare void @dv_archive_extract(ptr, ptr, ptr, ptr)',
            # R151-D3：统计族（均值/方差/标准差/中位数/求和/最小/最大，对齐 stdlib/数学.py）
            # C 真身统一 void f(LightValue* result, LightValue* list)（runtime_typed.c:8681-8820），
            # 发射走 _call_dv_func（首参 result 槽位 + 列表 ptr），声明必须与之一致。
            f'declare void @dv_stat_sum(ptr, ptr)',
            f'declare void @dv_stat_mean(ptr, ptr)',
            f'declare void @dv_stat_var(ptr, ptr)',
            f'declare void @dv_stat_std(ptr, ptr)',
            f'declare void @dv_stat_min(ptr, ptr)',
            f'declare void @dv_stat_max(ptr, ptr)',
            f'declare void @dv_stat_median(ptr, ptr)',
            # R151-D3：XML 解析/生成（最小子集，对齐 JSON转XML 等函数）
            # C 真身 void f(LightValue* result, LightValue* x)（runtime_typed.c:8843/8905）。
            f'declare void @dv_xml_parse(ptr, ptr)',
            f'declare void @dv_xml_emit(ptr, ptr)',
            # R151-D3：高精度 Decimal（字符串级算术，对齐 stdlib/数学.py Decimal 族）
            # C 真身 void f(LightValue* result, LightValue* a, LightValue* b)（runtime_typed.c:8969-9030）。
            f'declare void @dv_decimal_add(ptr, ptr, ptr)',
            f'declare void @dv_decimal_sub(ptr, ptr, ptr)',
            f'declare void @dv_decimal_mul(ptr, ptr, ptr)',
            f'declare void @dv_decimal_div(ptr, ptr, ptr)',
            f'declare void @dv_decimal_compare(ptr, ptr, ptr)',
            # R127-C · S1 三内建补齐：字符判型（ASCII 整串语义，见 runtime 注释）
            f'declare i32 @dv_str_isalpha(ptr)',
            f'declare i32 @dv_str_isspace(ptr)',
            # 哈希/编码
            f'declare ptr @dv_md5(ptr, i32)',
            f'declare ptr @dv_sha1(ptr, i32)',
            f'declare void @dv_uuid5(ptr, ptr, ptr)',
            f'declare void @dv_uuid3(ptr, ptr, ptr)',
            f'declare ptr @dv_sha256(ptr, i32)',
            # T7D：SHA512（C 层 64 位字实现，光明缺位移/按位运算符无法可靠模拟）
            f'declare ptr @dv_sha512(ptr, i32)',
            # T7D：HMAC_SHA256（对齐 哈希.py 的 pbkdf2_hmac('sha256', text, key, 1)）
            f'declare ptr @dv_pbkdf2_hmac_sha256_1(ptr, ptr)',
            f'declare ptr @dv_base64_encode(ptr, i32)',
            f'declare ptr @dv_base64_decode(ptr, ptr)',
            # 协程/异步
            f'declare ptr @dv_coro_create(ptr, ptr, i32, i32, ptr)',
            # R160-A（L-219 子缺陷②）：类内 `异步 段落` 方法 —— 绑定接收者建协程，
            # 并在协程完成出口把帧内 己 写回调用方接收者槽位。
            f'declare ptr @dv_coro_create_bound(ptr, ptr, ptr, i32, i32)',
            f'declare void @dv_coro_self_writeback(ptr, ptr)',
            f'declare i32 @dv_coro_await(ptr, ptr)',
            f'declare void @dv_scheduler_run()',
            f'declare void @dv_coro_run_to_completion(ptr)',
            f'declare ptr @dv_coro_get_result(ptr)',
            f'declare i32 @dv_coro_is_done(ptr)',
            # T-1321：创建任务 返回的协程句柄标记为任务（完成后保留句柄壳供 done() 查询）
            f'declare void @dv_coro_mark_task(ptr)',
            f'declare ptr @dv_future_create()',
            f'declare void @dv_future_complete(ptr, ptr)',
            f'declare ptr @dv_future_from_value(ptr)',
            f'declare void @dv_coro_get_await_result(ptr, ptr)',
            f'declare void @dv_coro_fail_from_value(ptr, ptr)',
            # T-0973：并发等待辅助协程创建 + 同步入口等待协程驱动
            f'declare void @dv_coro_gather_create(ptr, ptr)',
            f'declare void @dv_coro_await_sync(ptr, ptr)',
            f'declare void @dv_coro_set_result(ptr, ptr)',
            f'declare ptr @dv_coro_get_local(ptr, i32)',
            f'declare ptr @dv_coro_get_arg(ptr, i32)',
            # ---- 生成器 (R10-11b 第四批B) ----
            # 与协程分属两套状态机：协程是推送式（调度器跑到完），
            # 生成器是拉取式（挂起在 `生成` 处把值交回消费者）。
            f'declare ptr @dv_gen_create(ptr, i32)',
            f'declare void @dv_gen_free(ptr)',
            f'declare ptr @dv_gen_slot(ptr, i32)',
            f'declare i32 @dv_gen_state(ptr)',
            f'declare void @dv_gen_yield(ptr, ptr, i32)',
            f'declare void @dv_gen_finish(ptr)',
            f'declare void @dv_gen_make(ptr, ptr)',
            f'declare i32 @dv_is_generator(ptr)',
            f'declare void @dv_gen_bind_self(ptr, ptr)',
            f'declare void @dv_gen_self_writeback(ptr, ptr)',
            f'declare i32 @dv_gen_resume(ptr)',
            f'declare void @dv_gen_value(ptr, ptr)',
            f'declare ptr @dv_gen_scratch(ptr, i32, i32)',
            # 网络/Socket (Task B1)
            f'declare i32 @dv_socket_create(i32, i32)',
            f'declare i32 @dv_socket_connect(i32, ptr, i32)',
            f'declare i32 @dv_socket_bind(i32, ptr, i32)',
            f'declare i32 @dv_socket_listen(i32, i32)',
            f'declare i32 @dv_socket_accept(i32)',
            f'declare i32 @dv_socket_send(i32, ptr)',
            f'declare void @dv_socket_recv(ptr, i32, i32)',
            f'declare i32 @dv_socket_set_recv_timeout(i32, i32)',
            f'declare i32 @dv_socket_close(i32)',
            f'declare i32 @dv_socket_shutdown(i32, i32)',
            f'declare i32 @dv_socket_set_nonblocking(i32, i32)',
            f'declare ptr @dv_socket_last_error()',
            f'declare i32 @dv_socket_last_error_code()',
            f'declare ptr @dv_socket_get_peer_addr(i32)',
            f'declare i64 @dv_socket_const(ptr)',
            # T-0955：socket 对象式方法（Python socket API）与 selectors 对象式 API
            f'declare void @dv_sockobj_fileno(ptr, ptr)',
            f'declare void @dv_sockobj_settimeout(ptr, ptr, ptr)',
            f'declare void @dv_sockobj_setblocking(ptr, ptr, ptr)',
            f'declare void @dv_sockobj_setsockopt(ptr, ptr, ptr, ptr, ptr)',
            f'declare void @dv_sockobj_bind(ptr, ptr, ptr)',
            f'declare void @dv_sockobj_listen(ptr, ptr, ptr)',
            f'declare void @dv_sockobj_accept(ptr, ptr)',
            f'declare void @dv_sockobj_connect(ptr, ptr, ptr)',
            f'declare void @dv_sockobj_getsockname(ptr, ptr)',
            f'declare void @dv_sockobj_getpeername(ptr, ptr)',
            f'declare void @dv_sockobj_send(ptr, ptr, ptr)',
            f'declare void @dv_sockobj_sendall(ptr, ptr, ptr)',
            f'declare void @dv_sockobj_recv(ptr, ptr, ptr)',
            f'declare void @dv_sockobj_shutdown(ptr, ptr, ptr)',
            f'declare void @dv_sockobj_getsockopt(ptr, ptr, ptr, ptr)',
            f'declare void @dv_sockobj_gettimeout(ptr, ptr)',
            f'declare void @dv_sockobj_recvfrom(ptr, ptr, ptr)',
            f'declare void @dv_sockobj_sendto(ptr, ptr, ptr, ptr)',
            f'declare void @dv_sockobj_socketpair(ptr, ptr, ptr)',
            f'declare void @dv_selectors_register(ptr, ptr, ptr, ptr, ptr)',
            f'declare void @dv_selectors_unregister(ptr, ptr, ptr)',
            f'declare void @dv_selectors_select(ptr, ptr, ptr)',
            f'declare void @dv_selectors_get_map(ptr, ptr)',
            f'declare void @dv_selectors_close(ptr, ptr)',
            # IO 多路复用 (Task B2)
            f'declare ptr @dv_poller_create()',
            f'declare ptr @dv_poller_resolve_ptr(ptr)',
            f'declare i32 @dv_poller_register(ptr, i32, i32)',
            f'declare i32 @dv_poller_unregister(ptr, i32)',
            f'declare i32 @dv_poller_wait(ptr, i32, ptr, ptr)',
            f'declare void @dv_poller_destroy(ptr)',
            # 事件循环 (Task B3)
            f'declare void @dv_coro_await_io(ptr, i32, i32)',
            f'declare void @dv_coro_sleep(ptr, i32)',
            # T-0971：异步生成器（协程状态机 + `生成`）运行时桥
            f'declare void @dv_agen_make(ptr, ptr)',
            f'declare void @dv_agen_yield(ptr, ptr)',
            f'declare i32 @dv_agen_await_next(ptr, ptr)',
            f'declare i32 @dv_agen_take(ptr, ptr)',
            f'declare i32 @dv_agen_sync_next(ptr, ptr)',
            f'declare i32 @dv_is_async_gen(ptr)',
            # ---- 原生 TLS (Task B2-4) ----
            f'declare ptr @dv_tls_wrap(i32, ptr)',
            f'declare i32 @dv_tls_handshake(ptr)',
            f'declare i32 @dv_tls_send(ptr, ptr)',
            f'declare i32 @dv_tls_send_n(ptr, ptr, i32)',
            f'declare void @dv_tls_recv(ptr, ptr, i32)',
            f'declare i32 @dv_tls_recv_status(ptr)',
            f'declare void @dv_tls_free(ptr)',
            f'declare i32 @dv_tls_set_verify(ptr, i32)',
            f'declare i32 @dv_tls_add_trusted_cert_file(ptr)',
            f'declare i32 @dv_tls_want_event(ptr)',
            f'declare i32 @dv_tls_is_ready(ptr)',
            f'declare i32 @dv_tls_flush_public(ptr)',
            f'declare ptr @dv_tls_last_error()',
            f'declare ptr @dv_poller_last_error()',
            f'declare ptr @dv_poller_backend()',
            f'declare i32 @dv_poller_count(ptr)',
            f'declare void @dv_scheduler_run_event_loop()',
            f'declare void @dv_platform_sleep(i32)',
            # ---- R161-B（L-217）运行时值所有权 ----
            f'declare void @dv_str_immortal(ptr, ptr, ptr, ptr)',
            f'declare void @dv_str_tmp(ptr, ptr)',
            f'declare i64 @dv_mark()',
            f'declare void @dv_reset(i64)',
            f'declare void @dv_own(ptr)',
            f'declare void @dv_move(ptr, ptr)',
            f'declare void @dv_copy_own(ptr, ptr)',
            f'declare void @dv_take(ptr, ptr)',
            f'declare void @dv_take_copy(ptr, ptr)',
            f'declare void @dv_ret_finalize(ptr)',
            f'declare void @dv_slot_release(ptr)',
            f'declare void @dv_slots_zero(ptr, i32)',
            f'declare void @dv_temp_release(ptr)',
            f'declare void @dv_temp_release_at(ptr, i32)',
            f'declare void @dv_temp_slots_release(ptr, i32, i32)',
        ]
        for f in funcs:
            self._func_decls.add(f)

        # setjmp 声明：平台相关
        if self.is_windows:
            # Windows x64: UCRT 双参入口是 __intrinsic_setjmpex（jmp_buf + frameaddress）；
            # MinGW/UCRT 导入库不导出 _setjmp，__intrinsic_setjmpex 在 ucrtbase 中稳定导出
            self._func_decls.add(f'declare i32 @__intrinsic_setjmpex(ptr, ptr)')
        else:
            # Linux / macOS: 标准 setjmp 只需一个参数（jmp_buf）
            self._func_decls.add(f'declare i32 @setjmp(ptr)')

    # ============================================================
    # LightValue 堆栈操作
    # ============================================================

    def _begin_temp_slot_pool(self):
        """在当前位置放下临时槽位池的**占位** alloca，并记住它的行号。

        为什么要延迟填数：`alloca {LIGHTVALUE_STRUCT}, i32 2048` 是发射时就写死的，
        LIGHTVALUE_STRUCT 对齐后 48 字节，48 x 2048 ≈ 96KB/帧——递归稍深就爆栈
        （Windows 默认 1MB 栈只够约 10 层）。而"这个函数到底用了几个临时槽位"要等
        函数体全部发射完才知道（就是 self._temp_slot_index 的终值）。
        所以先发一行占位、把 self._lines 的下标记进 self._temp_slot_pool_line，
        函数体收尾时由 self._emit_temp_slot_pool() 用真实用量回填。

        占位行本身写成合法的 `i32 1`：万一回填没跑到（异常等），产出的仍是合法 IR
        而不是语法垃圾。

        R161-A（L-228）：**协程状态机函数里不再发射 alloca**。根因：`dv_coro_resume`
        每次都是**重新进入** `_coro_xxx` 函数，entry 块的 `alloca {LightValue}, i32 N`
        每次重新分配一段**未初始化**的栈内存。挂起后 resume_N 读到的槽全是垃圾
        （L-228：嵌套 `创建任务(工人(共享表))` + 轮询 → 0xC0000005/挂死）。修法：
        协程内临时槽也走 `coro->locals` 持久帧槽（malloc、dv_null 初始化、跨 resume
        存活），由 `_new_dv_slot` 发射 `dv_coro_get_local`，wrapper 的 `dv_coro_create`
        num_locals 同步加大。此处跳过 alloca 占位，让 `_emit_temp_slot_pool` 直返。
        """
        if self._coro_entry_insert_idx is not None:
            self._temp_slot_pool = None
            self._temp_slot_pool_line = None
            self._stmt_stack = []
            self._temp_slots_created = set()
            self._entry_block_slots = set()
            return
        # R161-B（L-217）：每个函数生成开始时复位语句作用域栈与临时槽位登记
        self._stmt_stack = []
        self._temp_slots_created = set()
        self._entry_block_slots = set()
        self._temp_slot_pool = self.new_register()
        self._temp_slot_pool_line = len(self._lines)
        self.emit(f'{self._temp_slot_pool} = alloca {LIGHTVALUE_STRUCT}, i32 1'
                  f'  ; 占位：真实槽位数由 _emit_temp_slot_pool() 回填')
        # R161-B（L-217）：紧跟一行占位 memset（整池零初始化），同样由
        # _emit_temp_slot_pool() 用真实槽位数回填。理由：临时槽在首次写入前是
        # 未初始化栈垃圾，而语句末清扫（dv_temp_release_at）会读 type/str 判定
        # 是否释放 ⇒ 必须清零成 NULL 值（否则把垃圾当字符串 free，实测崩）。
        self._temp_slot_zero_line = len(self._lines)
        self.emit(f'call void @dv_slots_zero(ptr {self._temp_slot_pool}, i32 1)'
                  f'  ; 占位：真实槽位数由 _emit_temp_slot_pool() 回填')

    def _emit_temp_slot_pool(self):
        """用本函数真实用到的槽位数回填临时槽位池的 alloca 行。

        必须在函数体（含所有 _new_dv_slot 调用）发射完毕、`}` 之前调用。
        """
        if self._temp_slot_pool_line is None or self._temp_slot_pool is None:
            self._temp_slot_zero_line = None
            return
        idx = self._temp_slot_pool_line
        self._temp_slot_pool_line = None
        if not (0 <= idx < len(self._lines)):
            return
        # 一个槽位都没用也要留 1 个：alloca 的元素个数为 0 虽然合法，但没必要
        # 让下游工具面对零长数组
        真实用量 = max(self._temp_slot_index, 1)
        self._lines[idx] = f'{self._temp_slot_pool} = alloca {LIGHTVALUE_STRUCT}, i32 {真实用量}'
        zidx = getattr(self, '_temp_slot_zero_line', None)
        self._temp_slot_zero_line = None
        if zidx is not None and 0 <= zidx < len(self._lines):
            self._lines[zidx] = (f'call void @dv_slots_zero(ptr {self._temp_slot_pool}, '
                                 f'i32 {真实用量})')

    def _new_dv_slot(self) -> str:
        # R10-11b：生成器内改走堆槽数组（跨 `生成` 存活），槽指针落在 entry 块。
        if self._gen_entry_insert_idx is not None:
            return self._gen_new_slot()

        """从临时槽位池中分配一个新的 LightValue 槽位（避免动态 alloca 导致栈溢出）"""
        # R161-A（L-228）：协程状态机函数内的临时槽改走 `coro->locals` 持久帧槽。
        # 根因：`alloca` 在每次 `dv_coro_resume` 重新进入 `_coro_xxx` 时重新分配一段
        # 未初始化栈内存，resume_N 块读到的槽内容全为垃圾 → L-228 崩溃/挂死。
        # `dv_coro_get_local(ptr %coro, i32 <idx>)` 返回 coro->locals[idx]（malloc 且
        # dv_null 初始化，跨 resume 存活），语义与 `_gen_coroutine_function` 里的
        # 变量槽一致。下标从 `_coro_temp_slot_base` 起算（= num_locals，wrapper 里
        # dv_coro_create 的 num_locals 已同步加大）。取槽指令回插 entry 块，
        # 用符号名保证支配所有 resume 块。
        if self._coro_entry_insert_idx is not None:
            idx = self._coro_temp_slot_index
            self._coro_temp_slot_index += 1
            reg = self._gen_entry_symbolic('t')
            base = self._coro_temp_slot_base if self._coro_temp_slot_base is not None else 0
            self._lines.insert(
                self._coro_entry_insert_idx,
                f'{reg} = call ptr @dv_coro_get_local(ptr %coro, i32 {base + idx})')
            self._coro_entry_insert_idx += 1
            return reg

        if self._temp_slot_pool is None:
            reg = self.new_register()
            self.emit(f'{reg} = alloca {LIGHTVALUE_STRUCT}')
            self.emit(f'store {LIGHTVALUE_STRUCT} zeroinitializer, ptr {reg}')
            self._stmt_created_slot(reg, -1)
            return reg
        
        if self._temp_slot_index >= self._temp_slot_pool_size:
            # R12C（R11C-1）：不再硬性拒绝。alloca 行由 _emit_temp_slot_pool
            # 按 _temp_slot_index 真实用量回填（占位行只是容器），大型列表
            # 字面量（如行政区划 3000+ 元素）初始化需要海量临时槽位，
            # 这里动态抬高水位即可。
            self._temp_slot_pool_size = self._temp_slot_index + 1024
        
        idx = self._temp_slot_index
        self._temp_slot_index += 1
        # R159-A（L-216 连带面）：协程里槽位**指针**本身也必须落在 entry ——
        # 挂起后从 switch 跳进 resume_N，正文块里算出的 GEP 不支配恢复后的块
        # （实测：`等待` 的两条路径汇合后 load 槽位 → clang: Instruction does not
        # dominate all uses）。槽位内容跨挂起是否有效是另一回事（调用点用完即弃），
        # 但指针必须处处可用。用符号名回插，避免与正文数字寄存器编号冲突。
        if self._coro_entry_insert_idx is not None:
            reg = self._gen_entry_symbolic('s')
            self._lines.insert(
                self._coro_entry_insert_idx,
                f'{reg} = getelementptr inbounds {LIGHTVALUE_STRUCT}, '
                f'ptr {self._temp_slot_pool}, i64 {idx}')
            self._coro_entry_insert_idx += 1
            return reg
        reg = self.new_register()
        self.emit(f'{reg} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {self._temp_slot_pool}, i64 {idx}')
        # R161-B（L-217）：登记「本帧临时槽位」，供 set_var 判定 move/copy 语义。
        self._stmt_created_slot(reg, idx)
        return reg

    # ============================================================
    # R161-B（L-217）运行时值所有权：字面量常量池 + 语句级逃逸/回收
    # ============================================================

    @property
    def _l217_active(self) -> bool:
        """本轮 L-217 机制是否对「当前正在生成的函数」生效。

        协程状态机函数**显式排除**：① 协程槽位是 `dv_coro_get_local` 持久槽
        （R161-A），语句级清扫会把它里面跨 resume 存活的值提前释放；② mark
        寄存器跨 `等待` 挂起点会重演 L-227-a 的 dominance 违规。生成器（跨
        `生成` 重新进入）同理排除。两者保持旧行为（只泄漏、不误释放）。
        """
        if self._coro_entry_insert_idx is not None:
            return False
        if self._gen_entry_insert_idx is not None:
            return False
        if getattr(self, '_in_coroutine', False):
            return False
        return self._temp_slot_pool is not None

    def gen_immortal_string(self, s: str) -> str:
        """丙：把字面量登记进模块级 IMMORTAL 常量池，返回指向池内的指针寄存器。

        与 base 的 `gen_string_constant` 的区别：那个是每个字面量一个
        `private unnamed_addr constant`（可被 LLVM 合并、且不带身份语义），
        本方法统一汇集到一个**不带 unnamed_addr** 的池全局，运行时用
        `[pool, pool+size)` 区间即可判定「这是常量区、不许 free」。
        """
        key = s if isinstance(s, str) else str(s)
        off = self._immortal_offsets.get(key)
        if off is None:
            data = key.encode('utf-8')
            off = len(self._immortal_pool)
            self._immortal_offsets[key] = off
            self._immortal_pool.extend(data)
            self._immortal_pool.append(0)
        reg = self.new_register()
        total = max(len(self._immortal_pool), 1)
        self.emit(f'{reg} = getelementptr inbounds [{total} x i8], '
                  f'ptr @dv_immortal_pool, i64 0, i64 {off}')
        return reg

    def _emit_immortal_pool(self):
        """在 IR 末尾发射 IMMORTAL 常量池 + 边界全局（恒定发射，无字面量也发）。"""
        data = bytes(self._immortal_pool) if len(self._immortal_pool) else b'\x00'
        parts = []
        for b in data:
            if b == 0x5C:
                parts.append('\\5C')
            elif b == 0x22:
                parts.append('\\22')
            elif 0x20 <= b <= 0x7E:
                parts.append(chr(b))
            else:
                parts.append(f'\\{b:02X}')
        size = len(self._immortal_pool)
        self._string_decls.append(
            f'@dv_immortal_pool = dso_local global [{len(data)} x i8] c"{"".join(parts)}"')
        self._string_decls.append(f'@dv_immortal_size = constant i64 {size}')

    def _create_immortal_str_dv(self, ptr_val: str) -> str:
        """丙：由常量区指针直接造一个 STR LightValue（零分配，不走 dv_str）。

        ｜pool 基址 + size 全局地址一并传给运行时，让它**当场登记** IMMORTAL 区间
        （见 runtime 侧 `dv_str_immortal` 注释：为兼容 C 层单测的独立链接，不引
        extern 数据符号）。
        """
        slot = self._new_dv_slot()
        self.emit(f'call void @dv_str_immortal(ptr {slot}, ptr {ptr_val}, '
                  f'ptr @dv_immortal_pool, ptr @dv_immortal_size)')
        return self._load_dv(slot)

    def _stmt_push(self):
        if not self._l217_active:
            self._stmt_stack.append(None)
            return
        mark = self.new_register()
        self.emit(f'{mark} = call i64 @dv_mark()')
        self._stmt_stack.append({'mark': mark, 'slots': [], 'esc': set()})

    def _stmt_pop(self):
        if not self._stmt_stack:
            return
        frame = self._stmt_stack.pop()
        if frame is None or not self._l217_active:
            return
        # 终止指令（返回/抛出/跳出/继续）之后不能再发射任何指令
        last = ''
        for line in reversed(self._lines):
            if line.strip():
                last = line.strip()
                break
        if last.startswith('ret ') or last.startswith('br ') or last == 'unreachable':
            return
        # 整链回收本语句生产的 ARENA 临时缓冲（设计 §6.3）。
        # 本轮**不做**逐槽位清扫：一个 OWNED 缓冲可被多个槽位/帧合法共享（形参写回、
        # 容器浅拷 C5、%result），逐槽 free 必然双 free（实测 T6A-10 输出不稳定 +
        # 0xC0000374）。已提升为 OWNED 的值由 runtime 的既有管理者负责，reset 会
        # 跳过它们（只回收 tag=ARENA）。
        self.emit(f'call void @dv_reset(i64 {frame["mark"]})')

    def _stmt_created_slot(self, reg: str, idx: int):
        self._temp_slots_created.add(reg)
        if self._stmt_stack and self._stmt_stack[-1] is not None:
            self._stmt_stack[-1]['slots'].append((reg, idx))

    def _stmt_mark_escaped(self, reg: str):
        """所有权已转移出该临时槽位 ⇒ 本语句（及所有外层语句）末清扫跳过它。"""
        for frame in self._stmt_stack:
            if frame is not None:
                frame['esc'].add(reg)

    def _slot_is_local_temp(self, slot: str) -> bool:
        """判断槽位是否是「本帧刚产出的临时槽位」（⇒ 可 move 转移所有权）。

        具名局部变量、形参（本仓段入口把形参 struct 浅拷进私有局部槽）、模块级
        全局、协程帧槽位都**不是**：它们可能被别处继续引用，只能 copy 出私有副本。
        """
        if not slot:
            return False
        if slot.startswith('@'):
            return False
        if slot in self._temp_slots_created:
            for s in self._local_vars.values():
                if s == slot:
                    return False
            for s in self._current_func_params.values():
                if s == slot:
                    return False
            return True
        return False

    def _epilogue_slots(self):
        """函数出口需要 `dv_slot_release` 的具名槽位。

        两条排除规则（都来自实测）：
        ① **形参写回槽**（`_seg_param_writeback`）：与调用方 `%args[i]` 是浅拷共享
           （既有 T7B 写回协议），出口释放会悬空调用方槽位。
        ② **非 entry 块分配的槽**：极少数路径（`全局` 声明后从 `_local_vars` 摘掉的
           槽、嵌套段自由变量槽）的 alloca 落在分支块里，其寄存器不支配函数出口 ⇒
           直接传 `ptr %N` 会得到 clang "use of undefined value '%N'"
           （实测 test_llvm_scope_decl）。只释放 entry 块分配的那些。
        """
        wb = {s for _, s in (getattr(self, '_seg_param_writeback', None) or [])}
        entry_slots = getattr(self, '_entry_block_slots', set())
        out = []
        seen = set()
        for slot in self._local_vars.values():
            if not slot or slot in wb or slot in seen:
                continue
            if slot not in entry_slots:
                continue
            seen.add(slot)
            out.append(slot)
        return out

    def _emit_param_bind(self, param_slot: str, param_val: str) -> None:
        """形参绑定：把实参浅拷值转成**本帧私有**的 OWNED 副本（`dv_take` 语义）。

        为什么不能原样 `store`（R162-B 实测确立）：实参常常就是调用方具名槽的 OWNED
        缓冲（T7B 写回协议：调用方按浅拷把槽位值放进 `%args[i]`）。若形参槽在出口被
        `dv_slot_release` 释放，释放掉的是**调用方**那块缓冲，调用方变量随即悬空：
          Linux 实测 —— test_R159_L218_ContentLength口径 A/B `rc=-11`；
          ASAN —— heap-use-after-free in strncmp ⇐ dv_len ⇐ 被调方法出口
                   `dv_slot_release`（freed by 同一栈里的另一个方法帧）。
        `dv_take` 先浅拷再复制成私有 OWNED：形参槽自此自有，出口释放只释放自己那份；
        调用方那份仍归调用方。容器/OBJ/IMMORTAL 非字符串路径 `dv_take` 不做复制，
        与旧行为一致，不产生额外拷贝。
        """
        if not self._l217_active:
            self.emit(f'store {LIGHTVALUE_STRUCT} {param_val}, ptr {param_slot}')
            return
        # ⚠️ 中转槽必须用**裸 alloca**，不能走 `_new_dv_slot()`：后者登记的临时槽会在
        # 语句末被 `dv_temp_release` 清扫，而这里放进去的恰恰是**调用方**的 OWNED 指针
        # —— 清扫会把调用方的缓冲释放掉，等于换个地方踩同一个坑。alloca 生命周期到
        # 函数返回、不参与任何释放列表；且它落在 param_valid 块里，每次调用只执行一次。
        tmp = self.new_register()
        self.emit(f'{tmp} = alloca {LIGHTVALUE_STRUCT}')
        self.emit(f'store {LIGHTVALUE_STRUCT} {param_val}, ptr {tmp}')
        self.emit(f'call void @dv_take(ptr {param_slot}, ptr {tmp})')
        self.emit(f'store {LIGHTVALUE_STRUCT} {param_val}, ptr {tmp}')
        self.emit(f'call void @dv_take(ptr {param_slot}, ptr {tmp})')

    def _emit_epilogue_release(self):
        """V2 epilogue：释放具名槽持有的**私有** OWNED 字符串（设计 §十一 步③）。

        安全前提（R161-B 实测确立）：`dv_slot_set` 一律把具名槽的值**复制**成私有
        OWNED（不再做零拷贝 move），所以「具名槽持有的 OWNED 串」恰好只有一个槽位
        持有 ⇒ 在函数出口释放是安全的，不会双 free。

        两条排除（都有实测依据）：
        ① 形参写回槽：其值会经 `dv_copy_own` 复制给 `%args[i]`，本帧私有副本仍可释放；
           但形参槽本身在入口是调用方实参的**浅拷**，若在出口释放会与调用方冲突，
           故仍排除（保守）。
        ② 非 entry 块分配的槽：其寄存器不支配函数出口，传 `ptr %N` 会得到 clang
           "use of undefined value"（实测 test_llvm_scope_decl）。
        """
        if not self._l217_active:
            return
        for slot in self._epilogue_slots():
            self.emit(f'call void @dv_slot_release(ptr {slot})')

    def _set_type(self, slot: str, type_val: int):
        """设置 LightValue 槽位的 type 字段"""
        ptr = self.new_register()
        self.emit(f'{ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {slot}, i32 0, i32 0')
        self.emit(f'store i32 {type_val}, ptr {ptr}')

    def _set_i64(self, slot: str, i64_val: str):
        """设置 LightValue 槽位的 i64 字段"""
        ptr = self.new_register()
        self.emit(f'{ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {slot}, i32 0, i32 1')
        self.emit(f'store i64 {i64_val}, ptr {ptr}')

    def _set_f64(self, slot: str, f64_val: str):
        """设置 LightValue 槽位的 f64 字段"""
        ptr = self.new_register()
        self.emit(f'{ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {slot}, i32 0, i32 2')
        self.emit(f'store double {f64_val}, ptr {ptr}')

    def _set_str(self, slot: str, str_val: str):
        """设置 LightValue 槽位的 str 字段"""
        ptr = self.new_register()
        self.emit(f'{ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {slot}, i32 0, i32 3')
        self.emit(f'store ptr {str_val}, ptr {ptr}')

    def _load_dv(self, slot: str) -> str:
        """加载整个 LightValue 作为 SSA 值"""
        reg = self.new_register()
        self.emit(f'{reg} = load {LIGHTVALUE_STRUCT}, ptr {slot}')
        # R161-A（L-227-a）：**仅协程上下文**登记「SSA → 来源槽」映射，使后续
        # _store_dv(reg) 直接复用该持久槽，不再 emit `store {reg}, ptr <新槽>`。
        # 根因：跨 await 时 `store %N, ptr %gsX` 若 %N 定义在 resume_0 块、使用在
        # resume_1 之后的块，SSA 定义块不支配使用块 → clang: "Instruction does not
        # dominate all uses"（实证 two_a.light：`%5 = load %gs3` 定义在 resume_0、
        # `store %5, ptr %gs20` 在 tostr_end_13，resume_1 路径不经过 %5 定义块）。
        # 协程里来源槽是 coro->locals 持久槽（跨 resume 存活），复用安全且语义等价。
        # 普通函数限定不启用：其 _store_dv 就近 emit，无需复用，避免槽值被后续覆盖。
        if self._coro_entry_insert_idx is not None:
            self._dv_ssa_to_slot[reg] = slot
        return reg

    def _self_lvalue_slot(self) -> str:
        """返回 己/self 的 LightValue 槽位指针（lvalue），绝不复制。

        字段写回（己.X 为 … / self.X 为 …）必须就地修改「接收者」自身的
        LightValue，而不是一份副本：原生对象的可变状态（obj->str 序列化缓冲）
        以指针形式内嵌在 LightValue 中，dv_class_set_member 会 free+realloc 该
        缓冲。若先 _store_dv(get_var('己')) 复制出一份共享同缓冲的 LightValue，
        对副本的 set_member 会释放掉原 self 参数仍指向的缓冲，造成
        use-after-free（P0-2 SSE 原生崩溃根因）。故此helper直接返回 己/self
        的真实槽位指针（参数槽或局部 alloca 槽），确保修改落在接收者本体上。
        """
        p = self._current_func_params.get('己') or self._current_func_params.get('self')
        if p is not None:
            return p
        slot = self._local_vars.get('己')
        if slot is not None:
            return slot
        # 兜底：尝试普通变量查找（参数情形 get_var 已返回槽位指针）
        return self.get_var('己')

    def _store_dv(self, dv_reg: str) -> str:
        """将 LightValue SSA 寄存器存入槽位，返回槽位指针

        R161-B（L-217）：复用来源槽（`_dv_ssa_to_slot`）时，该槽位的所有权**没有**
        复制——两个槽位指向同一缓冲。语句末清扫会遍历本语句新建的所有临时槽位，
        若它们都持有同一个 OWNED 指针就会**双 free**（实测：跨模块填充程序输出
        出现重复字符段）。故复用路径把「源槽」登记为已逃逸，让清扫跳过它，只由
        实际持有者（具名槽 / 返回值 / 另一个临时槽）负责释放。
        """
        if dv_reg in self._dv_ssa_to_slot:
            src = self._dv_ssa_to_slot[dv_reg]
            self._stmt_mark_escaped(src)
            return src
        slot = self._new_dv_slot()
        self.emit(f'store {LIGHTVALUE_STRUCT} {dv_reg}, ptr {slot}')
        self._dv_ssa_to_slot[dv_reg] = slot
        return slot

    def _deref_value(self, ssa: str) -> str:
        """解引用 REF（type=8，指向容器内元素）实参为真实 LightValue。

        原生腿字典/列表索引取值返回的是 REF（见 _gen_function_value_call /
        _gen_typed_index_access 处的 dv_deref 注释）。把这种 REF 直接喂给读取标量
        字段（int/double/str）的内置（整数/格式化时间/取模/文件存在…）会误读 REF
        结构体的垃圾字段 → 整数(REF)=0、格式化时间(REF)=1970 等。R147-A 复现：
        文件属性 权限="0" / 文件修改时间字符串="1970-01-01"。

        dv_deref_value 对非 REF 实参幂等（*result = *v；字符串额外 strdup），故对
        所有「只读」内置统一解引用安全且必要。会就地改写接收者（args[0] 需是原
        变量槽位以便写回）的内置（追加/插入/弹栈/设键/排序…）不可解引用——其
        实参常态非 REF，保持原样。
        """
        slot = self._new_dv_slot()
        self.emit(f'call void @dv_null(ptr {slot})')
        self.emit(f'call void @dv_deref_value(ptr {slot}, ptr {self._store_dv(ssa)})')
        return self._load_dv(slot)

    def _create_int_dv(self, i64_str: str) -> str:
        """创建整数 LightValue 并返回 SSA 值"""
        slot = self._new_dv_slot()
        self.emit(f'call void @dv_int(ptr {slot}, i64 {i64_str})')
        return self._load_dv(slot)

    def _create_str_dv(self, ptr_val: str) -> str:
        """创建字符串 LightValue 并返回 SSA 值。

        R161-B（L-217，P2/P4 同族）：改走 `dv_str_tmp`（临时表分配）。本入口产出的
        字符串都是**表达式求值当场产出**的临时值；要长期存活时会在逃逸点被提升为
        OWNED（具名槽 dv_slot_set / 返回值 dv_ret_finalize / 容器 dv_clone）。
        字面量走 `_create_immortal_str_dv`（零分配），不经过这里。
        """
        slot = self._new_dv_slot()
        self.emit(f'call void @dv_str_tmp(ptr {slot}, ptr {ptr_val})')
        return self._load_dv(slot)

    def _create_null_dv(self) -> str:
        """创建 null LightValue 并返回 SSA 值"""
        slot = self._new_dv_slot()
        self.emit(f'call void @dv_null(ptr {slot})')
        return self._load_dv(slot)

    def _create_bool_dv(self, i1_val: str) -> str:
        """根据 i1 条件创建布尔 LightValue"""
        slot = self._new_dv_slot()
        ext = self.new_register()
        self.emit(f'{ext} = zext i1 {i1_val} to i32')
        self.emit(f'call void @dv_bool(ptr {slot}, i32 {ext})')
        return self._load_dv(slot)

    def _call_dv_func(self, func_name: str, *args: str) -> str:
        """调用通过 ptr 输出 LightValue 的运行时函数"""
        result_slot = self._new_dv_slot()
        # P0-2 内存安全修复：result_slot 来自复用型临时槽位池（_new_dv_slot 不零初始化），
        # 若直接传给会 dv_deref(result) 的运行时函数（如 dv_list_append），残留垃圾可能
        # 被误判为 type=8 REF 并跟随到坏指针 → ASan access-violation 0x3。新分配的槽位
        # 本就不可能是合法 REF，先零初始化为 NULL 才是正确默认值，不影响任何输出语义。
        self.emit(f'call void @dv_null(ptr {result_slot})')
        call_args = [f'ptr {result_slot}']
        for a in args:
            if ' ' in a:
                # 已有类型注释（如 'double %dbl', 'i64 %idx'），直接传递
                call_args.append(a)
            else:
                # LightValue SSA 寄存器 → 存入槽位后传 ptr
                # 优化：如果 SSA 值刚从 slot 加载，直接用原 slot
                slot = self._store_dv(a)
                call_args.append(f'ptr {slot}')
        self.emit(f'call void @{func_name}({", ".join(call_args)})')
        return self._load_dv(result_slot)

    # ============================================================
    # 类型推断与优化（Level 8）
    # ============================================================

    def _get_var_type(self, name: str) -> Optional[str]:
        """获取变量的已知类型（INT/FLOAT/BOOL/STRING/LIST/None）"""
        return self._var_types.get(name)

    def _set_var_type(self, name: str, type_: Optional[str]):
        """设置变量的类型"""
        self._var_types[name] = type_

    def _infer_expr_type(self, expr) -> Optional[str]:
        """推断表达式的类型（基于 AST 节点）"""
        if isinstance(expr, ast.NumberLiteral):
            val = str(expr.value)
            if '.' in val or 'e' in val.lower():
                return 'FLOAT'
            return 'INT'
        elif isinstance(expr, ast.StringLiteral):
            # T-0609：字节串字面量不是 STR（LV_TYPE_BYTES），不得按字符串快路径取值。
            return None if getattr(expr, 'is_bytes', False) else 'STRING'
        elif isinstance(expr, ast.BooleanLiteral):
            return 'BOOL'
        elif isinstance(expr, ast.NullLiteral):
            return None
        elif isinstance(expr, ast.ListLiteral):
            return 'LIST'
        elif isinstance(expr, ast.Identifier):
            if expr.name in ('True', 'False'):
                return 'BOOL'
            if expr.name == 'None':
                return None
            return self._get_var_type(expr.name)
        elif isinstance(expr, ast.BinaryOp):
            left_type = self._infer_expr_type(expr.left)
            right_type = self._infer_expr_type(expr.right)
            op = expr.operator
            if op in ('+', '-', '*', '/', '%', '**', '加', '减', '乘', '除', '模', '幂'):
                # T5C 修复：任一侧静态类型未知（builtin 返回值、函数参数）时
                # 不得推断 FLOAT，否则快路径会误取浮点 DV 的 i64 字段（恒 0）。
                if (left_type in ('FLOAT', 'INT') and right_type in ('FLOAT', 'INT')):
                    if left_type == 'FLOAT' or right_type == 'FLOAT':
                        return 'FLOAT'
                    if op in ('/', '除'):
                        return 'FLOAT'
                    return 'INT'
                return None
            if op in ('==', '等于', '!=', '不等于', '<', '小于', '>', '大于',
                     '<=', '小于等于', '>=', '大于等于'):
                return 'BOOL'
            if op in ('and', 'or', '且', '与', '或'):
                return 'BOOL'
            return None
        return None

    def _extract_i64(self, dv_reg: str) -> str:
        """从 LightValue 中提取 i64 值"""
        reg = self.new_register()
        self.emit(f'{reg} = extractvalue {LIGHTVALUE_STRUCT} {dv_reg}, 1')
        return reg

    def _extract_f64(self, dv_reg: str) -> str:
        """从 LightValue 中提取 double 值"""
        reg = self.new_register()
        self.emit(f'{reg} = extractvalue {LIGHTVALUE_STRUCT} {dv_reg}, 2')
        return reg

    def _extract_bool(self, dv_reg: str) -> str:
        """从 LightValue 中提取 bool 值（返回 i1）"""
        i32_reg = self.new_register()
        self.emit(f'{i32_reg} = extractvalue {LIGHTVALUE_STRUCT} {dv_reg}, 4')
        i1_reg = self.new_register()
        self.emit(f'{i1_reg} = trunc i32 {i32_reg} to i1')
        return i1_reg

    def _create_int_dv_fast(self, i64_reg: str) -> str:
        """快速创建 INT 类型 LightValue（直接构造结构体）"""
        slot = self._new_dv_slot()
        type_ptr = self.new_register()
        self.emit(f'{type_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {slot}, i32 0, i32 0')
        self.emit(f'store i32 1, ptr {type_ptr}')
        i64_ptr = self.new_register()
        self.emit(f'{i64_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {slot}, i32 0, i32 1')
        self.emit(f'store i64 {i64_reg}, ptr {i64_ptr}')
        return self._load_dv(slot)

    def _create_float_dv_fast(self, f64_reg: str) -> str:
        """快速创建 FLOAT 类型 LightValue（直接构造结构体）"""
        slot = self._new_dv_slot()
        type_ptr = self.new_register()
        self.emit(f'{type_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {slot}, i32 0, i32 0')
        self.emit(f'store i32 2, ptr {type_ptr}')
        f64_ptr = self.new_register()
        self.emit(f'{f64_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {slot}, i32 0, i32 2')
        self.emit(f'store double {f64_reg}, ptr {f64_ptr}')
        return self._load_dv(slot)

    # ============================================================
    # 覆盖父类的表达式/语句生成
    # ============================================================

    def generate(self, module: ast.Module) -> str:
        self.declare_runtime()
        self._declare_typed_runtime()

        # 初始化调试信息（DWARF）
        if self._debug:
            self._gen_debug_compile_unit()
            self._gen_debug_types()

        # Level 9: 处理导入语句
        self._process_imports(module)

        for stmt in module.statements:
            if isinstance(stmt, ast.ImportStatement):
                continue
            self._collect_statement(stmt)
        if hasattr(module, 'classes'):
            for cls_def in module.classes:
                self._collect_class(cls_def)
        # 收集接口定义（Level 7）
        if hasattr(module, 'interfaces'):
            for iface_def in module.interfaces:
                self._collect_interface(iface_def)
        for seg in module.segments:
            self._collect_segment(seg)

        # R130-A：所有段（含嵌套）收集完毕后，计算各嵌套段的自由变量
        # （需在父链 / 自身局部声明齐备后）。
        self._compute_all_free_vars()

        # 生成导入的外部段函数声明
        self._emit_module_decls()

        self._gen_global_init()
        for cls_name, cls_def in self._classes.items():
            self._gen_typed_class_methods(cls_name, cls_def)
        for reg_key in self._segment_order:
            seg_name = self._seg_raw_name(reg_key)
            mod_name = self._seg_module_name(reg_key)
            params = self._segments[reg_key]
            body = self._segment_bodies.get(reg_key, [])
            modifiers = self._segment_modifiers.get(reg_key, [])
            self._gen_typed_segment(seg_name, params, body, modifiers, mod_name, reg_key)

        # Level 9: 为导出的段函数生成模块前缀别名
        self._gen_exported_aliases(module)

        self._gen_typed_main()
        ir = self.finalize()
        self._verify_ir(ir)
        return ir

    def _verify_ir(self, ir):
        """在 finalize 后验证生成的 IR 结构正确性"""
        errors = self._verify_module_ir(self._lines)
        if errors:
            error_msg = '\n'.join(f"  - {e}" for e in errors)
            raise RuntimeError(f"LLVM IR 验证失败，发现 {len(errors)} 个问题:\n{error_msg}")

    def _resolve_import_chain(self, module_name, orig_name, _seen=None):
        """R12C（R11A-05）：沿「导入→再导出」链解析段的最终定义模块。

        「导入即再导出」（B: 从 A 导入 f + 导出 f）的段定义注册在 A 名下，
        调用方按 B 的名义查找会落空。此函数跟随 B 的导入映射直到找到
        真正定义；找不到返回 None。_seen 防循环。
        """
        seen = _seen if _seen is not None else set()
        key = (module_name, orig_name)
        if key in seen:
            return None
        seen.add(key)
        if self._seg_reg_key(orig_name, module_name) in self._segments:
            return module_name, orig_name
        mod_imp = self._module_imports.get(module_name) or {}
        if orig_name in mod_imp:
            nxt_mod, nxt_name = mod_imp[orig_name]
            return self._resolve_import_chain(nxt_mod, nxt_name, seen)
        return None

    def _process_imports(self, module: ast.Module):
        """处理模块导入语句，记录导入的符号"""
        imports = getattr(module, 'imports', None) or []
        mod_name = getattr(module, 'name', None)
        for imp in imports:
            if isinstance(imp, ast.ImportStatement):
                module_name = imp.module
                self._imported_modules.add(module_name)
                if imp.names:
                    for name in imp.names:
                        self._imports[name] = (module_name, name)
                        # R12C（R11A-05）：按模块记录导入映射，供再导出链解析
                        if mod_name:
                            self._module_imports.setdefault(mod_name, {})[name] = (
                                module_name, name)
                        # 生成外部段函数声明
                        safe_name = self._safe_func_name(f'{module_name}_{name}')
                        if safe_name not in self._module_decls:
                            self._module_decls.append(safe_name)

    def _emit_module_decls(self):
        """生成导入的外部段函数声明"""
        for decl_name in self._module_decls:
            self.emit(f'declare void @_seg_{decl_name}(ptr, ptr, i32, ptr)')

    def _gen_exported_aliases(self, module: ast.Module):
        """为当前模块导出的段函数生成带模块前缀的别名"""
        module_name = getattr(module, 'name', None)
        if not module_name:
            return
        exports = getattr(module, 'exports', None) or []
        exported_names = set()
        for exp in exports:
            if isinstance(exp, ast.ExportStatement):
                # 优先使用 names 列表
                if exp.names:
                    exported_names.update(exp.names)
                elif exp.name:
                    exported_names.add(exp.name)
        # 如果没有显式导出，导出所有段函数
        if not exported_names:
            for reg_key in self._segment_order:
                # T9A：只导出本模块的段（reg_key 的模块名匹配当前模块）
                if self._seg_module_name(reg_key) == module_name:
                    exported_names.add(self._seg_raw_name(reg_key))
        for seg_name in exported_names:
            reg_key = self._seg_reg_key(seg_name, module_name)
            if reg_key in self._segments:
                # T9A：定义端 safe name 按模块隔离
                safe = self._safe_func_name(seg_name, module_name)
                alias_name = self._safe_func_name(f'{module_name}_{seg_name}')
                if alias_name != safe:
                    self.emit(f'@_seg_{alias_name} = alias void (ptr, ptr, i32, ptr), void (ptr, ptr, i32, ptr)* @_seg_{safe}')

    def _is_imported_symbol(self, name: str) -> bool:
        """检查符号是否来自导入的模块"""
        return name in self._imports

    # ============================================================
    # 重写表达式生成：使用 LightValue
    # ============================================================

    def _gen_expression(self, expr) -> Tuple[str, str]:
        """生成表达式，返回 (LightValue_SSA, 'dv')"""
        if expr is None:
            return self._create_int_dv('0'), 'dv'

        # C3-1：适配层把未知节点包成 ExpressionStatement(Identifier("<unknown:XXX>"))，
        # 不管它出现在语句位还是表达式位。语句位由 _gen_statement 拆，这里拆表达式位——
        # 先剥掉 ExpressionStatement 外壳，让下面的 Identifier 前缀检查接得住。
        if isinstance(expr, ast.ExpressionStatement):
            return self._gen_expression(expr.expression)

        if isinstance(expr, ast.NumberLiteral):
            val = expr.value
            if isinstance(val, int) or (isinstance(val, str) and val.isdigit()):
                return self._create_int_dv(str(val)), 'dv'
            return self._call_dv_func('dv_float', f'double {val}'), 'dv'

        if isinstance(expr, ast.StringLiteral):
            # R161-B（L-217 步①丙）：字面量零分配共享——直接指向模块级 IMMORTAL
            # 常量池（不再 dv_str→dv_strdup→malloc）。字符串值不可变（设计 §2.5
            # 事实 A：全仓无原地写 str 的路径），共享绝对安全。
            s_reg = self.gen_immortal_string(expr.value)
            # T-0609：b"..." 字节串字面量 → LV_TYPE_BYTES(27)。常量池里放的就是
            # UTF-8 原始字节，按编译期长度直接搬进 bytes 值（不经过 STR）。
            if getattr(expr, 'is_bytes', False):
                _nb = len(str(expr.value).encode('utf-8'))
                bs_slot = self._new_dv_slot()
                self.emit(f'call void @dv_bytes_raw(ptr {bs_slot}, ptr {s_reg}, i64 {_nb})')
                return self._load_dv(bs_slot), 'dv'
            return self._create_immortal_str_dv(s_reg), 'dv'

        if isinstance(expr, ast.BooleanLiteral):
            val_i1 = '1' if expr.value else '0'
            return self._create_bool_dv(val_i1), 'dv'

        if isinstance(expr, ast.NullLiteral):
            return self._call_dv_func('dv_null'), 'dv'

        if isinstance(expr, ast.Identifier):
            # C3-1：适配层也会把未知表达式节点包成 Identifier("<unknown:XXX>")。
            # 必须先拆开报原 v3 类型名，否则会报成「未定义变量 <unknown:DictLiteral>」，
            # 把线索藏起来。
            if isinstance(expr.name, str) and expr.name.startswith(self._ADAPTER_UNKNOWN_PREFIX):
                inner = expr.name[len(self._ADAPTER_UNKNOWN_PREFIX):].rstrip('>')
                self._reject_unsupported_expr(inner, expr)
            return self._gen_typed_identifier(expr)

        if isinstance(expr, ast.BinaryOp):
            return self._gen_typed_binary_op(expr)

        if isinstance(expr, ast.UnaryOp):
            return self._gen_typed_unary_op(expr)

        if isinstance(expr, ast.FunctionCall):
            return self._gen_typed_function_call(expr)

        if hasattr(ast, 'ParagraphCall') and isinstance(expr, ast.ParagraphCall):
            # R117-B：与 _gen_typed_function_call 同口径处理关键字参数——
            # 此前这里对每个实参无差别 _gen_expression，KeywordArg 直接落到
            # 表达式链尾炸「暂不支持表达式 KeywordArg」，于是
            # `open(路径, "r", encoding="utf-8")`（JSONL.light）永远编不过。
            _pc_args = []
            _pc_kw = {}
            _pc_plain = []
            for _a in expr.args:
                if hasattr(ast, 'KeywordArg') and isinstance(_a, ast.KeywordArg):
                    _pc_kw[_a.name] = self._gen_expression(_a.value)[0]
                else:
                    _pc_args.append(self._gen_expression(_a)[0])
                    _pc_plain.append(_a)
            if _pc_kw:
                # 位置参数已按关键字重排，无法与实参 AST 一一对齐 → 放弃写回
                _pc_args = self._merge_kwargs(expr.name, _pc_args, _pc_kw)
                _pc_plain = None
            args = _pc_args
            builtin = self._gen_typed_builtin(expr.name, args)
            if builtin is not None:
                return builtin
            if self._local_seg_key(expr.name) in self._segments:
                # 名字已定义，却走不到正常返回——说明是类型推断问题，不是名字问题。
                try:
                    return self._gen_typed_segment_call(expr.name, args, _pc_plain)
                except NotImplementedError:
                    raise
                except Exception as e:
                    raise NotImplementedError(
                        f"段落「{expr.name}」的调用类型推断失败"
                        f"（源码行 {self._stmt_source_line(expr)}）：{e}。"
                        f"名字已定义，问题在类型上。{self._FALLBACK_HINT}"
                    ) from e
            # T9A 防御性补全：导入段查找（与 FunctionCall 路径对齐：本地段→导入段→builtin）
            if expr.name in self._imports:
                _imp_mod, _imp_orig = self._imports[expr.name]
                if (self._seg_reg_key(_imp_orig, _imp_mod) in self._segments
                        or self._resolve_import_chain(_imp_mod, _imp_orig)):
                    return self._gen_imported_segment_call(expr.name, args, expr.args)
            # C3-1：拼错名字的段落调用，报错并列出已定义候选。
            self._reject_unknown_call(expr.name, expr)

        if isinstance(expr, ast.IndexAccess):
            return self._gen_typed_index_access(expr)

        if isinstance(expr, ast.ListLiteral):
            return self._gen_typed_list_literal(expr)

        if isinstance(expr, ast.TupleLiteral):
            return self._gen_typed_tuple_literal(expr)

        if isinstance(expr, ast.DictLiteral):
            return self._gen_typed_dict_literal(expr)

        if isinstance(expr, ast.StringInterpolation):
            return self._gen_typed_string_interpolation(expr)

        if isinstance(expr, ast.ConditionalExpression):
            return self._gen_typed_conditional(expr)

        if isinstance(expr, ast.PropertyAccess):
            return self._gen_typed_property_access(expr)

        if hasattr(ast, 'ClassInstantiation') and isinstance(expr, ast.ClassInstantiation):
            return self._gen_typed_class_instantiation(expr)

        if hasattr(ast, 'NewExpression') and isinstance(expr, ast.NewExpression):
            return self._gen_typed_class_instantiation(expr)
        
        # 异步：等待表达式
        if hasattr(ast, 'AwaitExpression') and isinstance(expr, ast.AwaitExpression):
            return self._gen_await_expression(expr)

        # A9-S2：列表推导 [表达式 遍历 变量 之 列表 若 条件]
        if isinstance(expr, ast.ListComprehension):
            return self._gen_typed_list_comprehension(expr)

        # C3-1：表达式层链尾兜底。以前这里把一切未支持表达式静默编成整数 0——
        # 字典字面量 / Lambda / 推导式 / 切片 / UnwrapExpression / Pipeline 全是
        # 「编译成功、产物行为错误」。现在与语句层同一口径：响亮报错。
        self._reject_unsupported_expr(type(expr).__name__, expr)

    def _gen_typed_identifier(self, expr: ast.Identifier) -> Tuple[str, str]:
        name = expr.name
        var = self.get_var(name)
        if var is not None:
            return var, 'dv'

        # R118-A：函数值一等类型——段名出现在值位（如 订阅("x", 某段) 的实参、
        # 设 处理器 为 某段 的 RHS、列表过滤(表, 谓词) 的 谓词）时，产生 LV_TYPE_FUNCTION
        # 函数值（持有 @_seg_<safe> 入口指针），而不是字符串。真正的调用分派由
        # _gen_typed_function_call / _gen_function_value_call 完成。
        if self._lookup_nested_seg(name) is not None:
            return self._gen_segment_function_value(name), 'dv'
        # R161-A（L-227-b）：`name in self._imports` 不再自动当作段名。
        # 根因：从模块导入的**异常类**（如 协程 的 `协程超时异常`）也落在 `_imports`，
        # 修前直接走 _gen_segment_function_value → 分配 f# 编号 + `bitcast @_seg_f#`，
        # 但类从不生成段实体 → clang: "use of undefined value '@_seg_f#'"
        # （实证 c2_lib_probe.light，多导出模块必现）。修法：解析导入链，仅当最终
        # 定义确实在 `_segments` 注册表里才是段；否则走下方字符串常量分支（类名作
        # 字符串，与 dv_get_type_name 的返回值可 `==` 比较，`类型(e) == 协程超时异常`
        # 语义正确）。与 `_gen_typed_function_call` 的导入段判定同口径。
        if name in self._imports:
            _imp_mod, _imp_orig = self._imports[name]
            if (self._seg_reg_key(_imp_orig, _imp_mod) in self._segments
                    or self._resolve_import_chain(_imp_mod, _imp_orig) is not None):
                return self._gen_segment_function_value(name), 'dv'
            # T-0956：从模块导入的类 → 可调用类值（不是字符串占位）
            if self._class_in_module(_imp_orig, _imp_mod):
                return self._gen_class_value(_imp_orig), 'dv'

        # T-0956：本模块/多模块联合编译收集到的类名出现在值位 → 一等类值（可调用）。
        # 必须放在函数值段名判定之后（段名优先，类与段通常不同名）；局部变量/形参
        # 已在方法开头 get_var 优先遮蔽。
        if name in self._classes:
            return self._gen_class_value(name), 'dv'

        # 解析器将 真/假/空 转为 Identifier('True'/'False'/'None')，需映射回布尔/空值
        if name == 'True':
            return self._create_bool_dv('1'), 'dv'
        if name == 'False':
            return self._create_bool_dv('0'), 'dv'
        if name == 'None':
            return self._call_dv_func('dv_null'), 'dv'

        # 方法内部：裸 self / 己 标识符 = 当前对象。
        # 解析器会把源码里的「己」转成 Identifier('self')，而方法内 self 槽位键是「己」，
        # 不做这层映射会一路落到「当作字符串常量」，dv_class_get_member/set_member 拿到
        # 一个字符串对象，属性读写直接崩。
        if self._method_result_ptr is not None:
            self_dv = self.get_var('己')
            if self_dv is not None and (name == 'self' or name == '己'):
                return self_dv, 'dv'

        # 方法内部：以"self."开头的标识符视为 self 的属性访问
        if self._method_result_ptr is not None and name.startswith('self.') and len(name) > 5:
            attr_name = name[5:]
            self_dv = self.get_var('己')
            if self_dv is not None:
                obj_slot = self._self_lvalue_slot()
                member_reg = self.gen_string_constant(attr_name)
                result_slot = self._new_dv_slot()
                self.emit(f'call void @dv_class_get_member(ptr {result_slot}, ptr {obj_slot}, ptr {member_reg})')
                return self._load_dv(result_slot), 'dv'
        
        # 方法内部：以"己"开头的标识符视为 self 的属性访问
        if self._method_result_ptr is not None and name.startswith('己') and len(name) > 1:
            attr_name = name[1:]
            self_dv = self.get_var('己')
            if self_dv is not None:
                obj_slot = self._self_lvalue_slot()
                member_reg = self.gen_string_constant(attr_name)
                result_slot = self._new_dv_slot()
                self.emit(f'call void @dv_class_get_member(ptr {result_slot}, ptr {obj_slot}, ptr {member_reg})')
                return self._load_dv(result_slot), 'dv'
        
        # 内置函数名当作字符串
        str_reg = self.gen_string_constant(name)
        return self._create_str_dv(str_reg), 'dv'

    # ------------------------------------------------------------------
    # R118-A：函数值一等类型
    # ------------------------------------------------------------------
    def _lookup_nested_seg(self, name: str):
        """R130-A：在当前段上下文里查找名为 name 的（嵌套）段 reg_key。

        嵌套段 reg_key 形如 `__nested_N__<raw>`（见 _collect_segment），顶层段
        走 _local_seg_key。通过 _seg_lookup[(父reg_key, 裸名)] 逐级向上解析：
        先查当前段的子段，再逐层向祖先段查，命中即返回。找不到返回 None。
        """
        cur = self._current_seg_reg_key
        while cur is not None:
            key = self._seg_lookup.get((cur, name))
            if key is not None:
                return key
            cur = self._segment_parent.get(cur)
        tk = self._local_seg_key(name)
        return tk if tk in self._segments else None

    def _emit_closure_env_pack(self, free_vars) -> str:
        """R130-A（修订版 2.2.2）：把自由变量打包成堆分配的 env 数组。

        env 布局：LightValue 数组，元素 0 = 长度 N（i64），元素 1..N = 自由变量值。
        **malloc 堆分配（不用 alloca）**——逃逸闭包在外层段落返回后仍要读取
        捕获值，栈数组会悬垂（见任务书 2.4 逃逸验收判据）。

        所有权：返回的指针交给 dv_make_function_value 封进 DvClosure，随函数值
        生命周期由 runtime 管理（dv_free 释放 env / dv_clone 深拷贝 env）。
        free_vars 为空时返回 'null'（与普通段函数向后兼容）。
        """
        n = len(free_vars)
        if n == 0:
            return 'null'
        # sizeof(LightValue)：用 LLVM GEP 惯用法取结构体大小，避免硬编码字节数。
        # 必须拆成两条指令（不能写成 constantexpr `ptrtoint ptr getelementptr`）——
        # 否则 clang -x ir 解析报 expected '(' in constantexpr。
        size_gep = self.new_register()
        self.emit(f'{size_gep} = getelementptr inbounds {LIGHTVALUE_STRUCT}, '
                  f'ptr null, i64 1')
        size_reg = self.new_register()
        self.emit(f'{size_reg} = ptrtoint ptr {size_gep} to i64')
        count_reg = self.new_register()
        self.emit(f'{count_reg} = add i64 {n}, 1')
        bytes_reg = self.new_register()
        self.emit(f'{bytes_reg} = mul i64 {size_reg}, {count_reg}')
        env_ptr = self.new_register()
        self.emit(f'{env_ptr} = call ptr @malloc(i64 {bytes_reg})')
        # 元素 0：长度 N（LightValue 整型）
        len_slot = self._new_dv_slot()
        self.emit(f'call void @dv_int(ptr {len_slot}, i64 {n})')
        len_val = self.new_register()
        self.emit(f'{len_val} = load {LIGHTVALUE_STRUCT}, ptr {len_slot}')
        e0 = self.new_register()
        self.emit(f'{e0} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {env_ptr}, i64 0')
        self.emit(f'store {LIGHTVALUE_STRUCT} {len_val}, ptr {e0}')
        # 元素 1..N：自由变量当前值（值捕获：读取时复制，不做引用捕获）
        for i, fv in enumerate(free_vars):
            slot = self._local_vars.get(fv)
            if slot is None:
                continue
            val = self.new_register()
            self.emit(f'{val} = load {LIGHTVALUE_STRUCT}, ptr {slot}')
            ep = self.new_register()
            self.emit(f'{ep} = getelementptr inbounds {LIGHTVALUE_STRUCT}, '
                      f'ptr {env_ptr}, i64 {i + 1}')
            self.emit(f'store {LIGHTVALUE_STRUCT} {val}, ptr {ep}')
        return env_ptr

    def _class_in_module(self, class_name: str, module_name: str) -> bool:
        """T-0956：类 class_name 是否属于 module_name（或归属未知的单模块场景）。"""
        if class_name not in self._classes:
            return False
        mod = self._class_modules.get(class_name)
        return mod is None or module_name is None or mod == module_name

    def _ident_bound_as_value(self, name: str) -> bool:
        """T-1341：名字在当前作用域是否已绑定为值（局部/形参/全局）。

        与 `_gen_typed_identifier` 的遮蔽优先级保持一致：`get_var` 命中局部/形参/全局
        时标识符是值而非类；`X.方法()` 分派须同口径，不能把同名变量当类名静态调用。
        """
        return (name in getattr(self, '_current_func_params', {})
                or name in getattr(self, '_current_seg_param_names', set())
                or name in getattr(self, '_local_vars', {})
                or name in getattr(self, '_globals', {}))

    def _gen_class_value(self, class_name: str) -> str:
        """T-0956：把类名封成一等类值（LV_TYPE_CLASS=28，str 指向驻留类名）。

        与 R118-A 的函数值（LV_TYPE_FUNCTION）并列：类值可存变量/形参/容器、
        作为返回值跨段传递；调用时由 `_gen_function_value_call` 分派到
        `dv_call_value`，运行时见 type==28 执行类构造（dv_class_new_named +
        探测构造方法调用）。类值 vs 类名字符串比较由 dv_eq 兼容，
        保持既有 `类型(e) == 某类` 语义不变。
        """
        name_reg = self.gen_string_constant(class_name)
        result_slot = self._new_dv_slot()
        self.emit(f'call void @dv_null(ptr {result_slot})')
        self.emit(f'call void @dv_new_class_value(ptr {result_slot}, ptr {name_reg})')
        return self._load_dv(result_slot)

    def _gen_qualified_segment_function_value(self, module_name: str, raw_name: str) -> str:
        """T-0956：模块名.段落名 的属性读取（非零参段）→ LV_TYPE_FUNCTION 函数值。"""
        resolved = self._resolve_import_chain(module_name, raw_name)
        if resolved is not None:
            _mod, _raw = resolved
        else:
            _mod, _raw = module_name, raw_name
        safe = self._safe_func_name(_raw, _mod)
        result_slot = self._new_dv_slot()
        self.emit(f'call void @dv_null(ptr {result_slot})')
        segptr = self.new_register()
        self.emit(f'{segptr} = bitcast void (ptr, ptr, i32, ptr)* @_seg_{safe} to ptr')
        self.emit(f'call void @dv_make_function_value(ptr {result_slot}, ptr {segptr}, ptr null)')
        return self._load_dv(result_slot)

    def _gen_segment_function_value(self, name: str) -> str:
        """把段名封成 LV_TYPE_FUNCTION 函数值：bitcast @_seg_<safe> 入口指针 →
        dv_make_function_value。被 _gen_typed_identifier（值位）与 设 X 为 段 的 RHS 调用。

        R130-A：若 name 解析到的是**嵌套段**（有自由变量），则把自由变量按序
        打包成堆分配的 env 数组并作为第 3 参传入；普通段/导入段 env 传 null。
        """
        if name in self._imports:
            _imp_mod, _imp_orig = self._imports[name]
            resolved = self._resolve_import_chain(_imp_mod, _imp_orig)
            if resolved:
                _imp_mod, _imp_orig = resolved
            safe = self._safe_func_name(_imp_orig, _imp_mod)
            free_vars = []
        else:
            reg_key = self._lookup_nested_seg(name)
            local_key = self._local_seg_key(name)
            if reg_key is not None and reg_key != local_key:
                # 嵌套段：用 reg_key 注册的 safe 名 + 该段的自由变量
                safe = self._safe_func_name(reg_key)
                free_vars = self._segment_free_vars.get(reg_key, [])
            else:
                safe = self._safe_func_name(name, self._current_module)
                free_vars = []
        result_slot = self._new_dv_slot()
        # 与 _seg_* 调用同口径：先 dv_null 零初始化（避免 O0 读未初始化槽）
        self.emit(f'call void @dv_null(ptr {result_slot})')
        segptr = self.new_register()
        self.emit(f'{segptr} = bitcast void (ptr, ptr, i32, ptr)* @_seg_{safe} to ptr')
        env_ptr = self._emit_closure_env_pack(free_vars)
        self.emit(f'call void @dv_make_function_value(ptr {result_slot}, ptr {segptr}, ptr {env_ptr})')
        return self._load_dv(result_slot)

    def _gen_function_value_call(self, callee_value_ssa: str, args: List[str],
                                arg_asts, expr) -> Tuple[str, str]:
        """调用一个持有 LV_TYPE_FUNCTION 的 dv（变量/计算型调用目标）。

        运行期查类型：==25 → dv_call_value 跳入口分派；否则 → dv_throw_not_callable
        抛 NotImplementedError（文案含类型名，不许静默降级）。反例由此暴露。
        注意：字典/列表索引取值返回的是 REF（type=8，指向内部值），必须先 dv_deref_value
        解引用才能看到真正的函数值类型——否则 `表[1]()` 会误判成 REF 而非 function。
        """
        fv_slot = self._store_dv(callee_value_ssa)
        # 解引用 REF（dict/list 索引返回 REF，非 REF 则原样返回）
        deref_slot = self._new_dv_slot()
        self.emit(f'call void @dv_deref_value(ptr {deref_slot}, ptr {fv_slot})')
        type_reg = self.new_register()
        self.emit(f'{type_reg} = load i32, ptr {deref_slot}')
        is_fn = self.new_register()
        self.emit(f'{is_fn} = icmp eq i32 {type_reg}, 25')   # LV_TYPE_FUNCTION
        is_cls = self.new_register()
        self.emit(f'{is_cls} = icmp eq i32 {type_reg}, 28')  # T-0956 LV_TYPE_CLASS
        is_callable = self.new_register()
        self.emit(f'{is_callable} = or i1 {is_fn}, {is_cls}')
        fn_lab = self.new_label('fncall_fn')
        err_lab = self.new_label('fncall_err')
        end_lab = self.new_label('fncall_end')
        result_slot = self._new_dv_slot()
        self.emit(f'call void @dv_null(ptr {result_slot})')
        self.emit(f'br i1 {is_callable}, label %{fn_lab}, label %{err_lab}')
        self.emit(f'{fn_lab}:')
        num_args = len(args)
        if num_args == 0:
            self.emit(f'call void @dv_call_value(ptr {result_slot}, ptr {deref_slot}, ptr null, i32 0)')
        else:
            stack_save = self.new_register()
            self.emit(f'{stack_save} = call ptr @llvm.stacksave()')
            args_arr = self.new_register()
            self.emit(f'{args_arr} = alloca {LIGHTVALUE_STRUCT}, i32 {num_args}')
            for i, arg_dv in enumerate(args):
                elem_ptr = self.new_register()
                self.emit(f'{elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {args_arr}, i64 {i}')
                self.emit(f'store {LIGHTVALUE_STRUCT} {arg_dv}, ptr {elem_ptr}')
            self.emit(f'call void @dv_call_value(ptr {result_slot}, ptr {deref_slot}, ptr {args_arr}, i32 {num_args})')
            self.emit(f'call void @llvm.stackrestore(ptr {stack_save})')
        self.emit(f'br label %{end_lab}')
        self.emit(f'{err_lab}:')
        # 反例：非函数值被当函数调用 → 响亮抛 NotImplementedError（文案含类型名）
        self.emit(f'call void @dv_throw_not_callable(ptr {deref_slot})')
        self.emit(f'br label %{end_lab}')
        self.emit(f'{end_lab}:')
        result = self.new_register()
        self.emit(f'{result} = load {LIGHTVALUE_STRUCT}, ptr {result_slot}')
        return result, 'dv'

    def _gen_short_circuit_logic(self, expr: ast.BinaryOp, op: str) -> Tuple[str, str]:
        """R12A（R11A-07）：且/或 短路求值。

        结果用 i8 槽：默认存左值，右臂块内覆盖为右值。and → 左真才进右臂
        （结果=右真值，左假时结果=0=左）；or → 左假才进右臂（左真时结果=1=左）。
        右臂嵌套 且/或 时各自再建块，天然支持复合内联条件。
        """
        left_dv, _ = self._gen_expression(expr.left)
        left_i1 = self._gen_condition_i1(expr.left, left_dv)
        rhs_lab = self.new_label('sc_rhs')
        end_lab = self.new_label('sc_end')
        res_slot = self.new_register()
        self.emit(f'{res_slot} = alloca i8')
        lv = self.new_register()
        self.emit(f'{lv} = zext i1 {left_i1} to i8')
        self.emit(f'store i8 {lv}, ptr {res_slot}')
        if op in ('and', '且', '与'):
            self.emit(f'br i1 {left_i1}, label %{rhs_lab}, label %{end_lab}')
        else:
            self.emit(f'br i1 {left_i1}, label %{end_lab}, label %{rhs_lab}')
        self.emit(f'{rhs_lab}:')
        right_dv, _ = self._gen_expression(expr.right)
        right_i1 = self._gen_condition_i1(expr.right, right_dv)
        rv = self.new_register()
        self.emit(f'{rv} = zext i1 {right_i1} to i8')
        self.emit(f'store i8 {rv}, ptr {res_slot}')
        self.emit(f'br label %{end_lab}')
        self.emit(f'{end_lab}:')
        b8 = self.new_register()
        self.emit(f'{b8} = load i8, ptr {res_slot}')
        res_i1 = self.new_register()
        self.emit(f'{res_i1} = trunc i8 {b8} to i1')
        return self._create_bool_dv(res_i1), 'dv'

    def _gen_typed_binary_op(self, expr: ast.BinaryOp) -> Tuple[str, str]:
        op = expr.operator
        # R12A（R11A-07）：且/或 短路求值。必须在此提前分派——若先走下方
        # 双侧统一求值（left_dv/right_dv），右侧会在进入逻辑前被执行，
        # 「假 且 报错()」会求值报错()。短路专用路径：and 左假直接假、
        # or 左真直接真，右侧仅在 rhs 块内求值（Python and/or 同语义）。
        if op in ('and', 'or', '且', '与', '或'):
            return self._gen_short_circuit_logic(expr, op)
        left_dv, _ = self._gen_expression(expr.left)
        right_dv, _ = self._gen_expression(expr.right)

        left_type = self._infer_expr_type(expr.left)
        right_type = self._infer_expr_type(expr.right)

        arith_ops = {
            '+': ('add', 'fadd'), '-': ('sub', 'fsub'),
            '*': ('mul', 'fmul'), '/': ('sdiv', 'fdiv'),
            '%': ('srem', 'frem'),
            '加': ('add', 'fadd'), '减': ('sub', 'fsub'),
            '乘': ('mul', 'fmul'), '除': ('sdiv', 'fdiv'),
            '模': ('srem', 'frem'),
            # C3-1：`整除`（//）。parser 已把 `整除` 归一成 '//'，改动前它不是任何
            # 映射的键，一路静默走链尾 dv_add——`7 整除 2` 算出 9。双整数的类型
            # 优化路径用 sdiv（截断整除，与 runtime dv_div 双整数分支一致）；
            # 通用路径走 dv_div（双整数时也整除）。
            '//': ('sdiv', 'fdiv'),
        }

        if op in arith_ops:
            if self._enable_type_opt and left_type == 'INT' and right_type == 'INT':
                # T7A 修复：`/`（除）在 _infer_expr_type 中推断为 FLOAT，
                # 此处必须生成 FLOAT DV（fdiv + _create_float_dv_fast），
                # 否则 DV 类型标记为 INT 而推断为 FLOAT，后续算术走 FLOAT
                # 快路径从 INT DV 的 f64 字段读到垃圾值（恒 0 或未初始化）。
                # `//`（整除）在 _infer_expr_type 中不返回 FLOAT，仍走 sdiv + INT DV。
                if op in ('/', '除'):
                    left_f64 = self._i64_to_f64(self._extract_i64(left_dv))
                    right_f64 = self._i64_to_f64(self._extract_i64(right_dv))
                    result = self.new_register()
                    self.emit(f'{result} = fdiv double {left_f64}, {right_f64}')
                    return self._create_float_dv_fast(result), 'dv'
                left_i64 = self._extract_i64(left_dv)
                right_i64 = self._extract_i64(right_dv)
                int_op, _ = arith_ops[op]
                result = self.new_register()
                self.emit(f'{result} = {int_op} i64 {left_i64}, {right_i64}')
                return self._create_int_dv_fast(result), 'dv'
            if (self._enable_type_opt and
                    (left_type == 'FLOAT' or right_type == 'FLOAT') and
                    left_type in ('FLOAT', 'INT') and right_type in ('FLOAT', 'INT')):
                # T5C 修复：快路径仅当两侧静态类型已知（FLOAT/INT）才可直取字段；
                # 任一侧为未知类型（builtin 返回、函数参数等）时走下方通用 dv 路径，
                # 由运行时标签决定取 i64 还是 double——否则未知侧的 i64 字段被当
                # 数值（浮点 DV 的 i64 字段恒为 0），`时间戳() 乘 1.0` 得 0。
                left_f64 = self._extract_f64(left_dv) if left_type == 'FLOAT' else self._i64_to_f64(self._extract_i64(left_dv))
                right_f64 = self._extract_f64(right_dv) if right_type == 'FLOAT' else self._i64_to_f64(self._extract_i64(right_dv))
                _, float_op = arith_ops[op]
                result = self.new_register()
                self.emit(f'{result} = {float_op} double {left_f64}, {right_f64}')
                return self._create_float_dv_fast(result), 'dv'

            # String repetition: "str" * n  or  n * "str"
            if op in ('*', '乘') and left_type == 'STRING':
                return self._call_dv_func('dv_str_repeat', left_dv, right_dv), 'dv'
            if op in ('*', '乘') and right_type == 'STRING':
                return self._call_dv_func('dv_str_repeat', right_dv, left_dv), 'dv'

        cmp_ops = {
            '==': ('eq', 'oeq'), '等于': ('eq', 'oeq'),
            '!=': ('ne', 'une'), '不等于': ('ne', 'une'),
            '<': ('slt', 'olt'), '小于': ('slt', 'olt'),
            '>': ('sgt', 'ogt'), '大于': ('sgt', 'ogt'),
            '<=': ('sle', 'ole'), '小于等于': ('sle', 'ole'),
            '>=': ('sge', 'oge'), '大于等于': ('sge', 'oge'),
        }

        if op in cmp_ops:
            if self._enable_type_opt and left_type == 'INT' and right_type == 'INT':
                left_i64 = self._extract_i64(left_dv)
                right_i64 = self._extract_i64(right_dv)
                int_pred, _ = cmp_ops[op]
                cmp_reg = self.new_register()
                self.emit(f'{cmp_reg} = icmp {int_pred} i64 {left_i64}, {right_i64}')
                return self._create_bool_dv(cmp_reg), 'dv'
            if (self._enable_type_opt and
                    (left_type == 'FLOAT' or right_type == 'FLOAT') and
                    left_type in ('FLOAT', 'INT') and right_type in ('FLOAT', 'INT')):
                # T5C 修复：与算术路径同口径——未知静态类型侧回退通用 dv 比较
                left_f64 = self._extract_f64(left_dv) if left_type == 'FLOAT' else self._i64_to_f64(self._extract_i64(left_dv))
                right_f64 = self._extract_f64(right_dv) if right_type == 'FLOAT' else self._i64_to_f64(self._extract_i64(right_dv))
                _, float_pred = cmp_ops[op]
                cmp_reg = self.new_register()
                self.emit(f'{cmp_reg} = fcmp {float_pred} double {left_f64}, {right_f64}')
                return self._create_bool_dv(cmp_reg), 'dv'

        type_map = {
            '+': 'dv_add', '-': 'dv_sub', '*': 'dv_mul', '/': 'dv_div',
            '%': 'dv_mod', '**': 'dv_pow',
            '加': 'dv_add', '减': 'dv_sub', '乘': 'dv_mul', '除': 'dv_div',
            '模': 'dv_mod', '幂': 'dv_pow',
            '//': 'dv_div',  # C3-1：`整除`——通用路径 dv_div 双整数时即整除
        }
        if op in type_map:
            dv_func = type_map[op]
            # T7A 修复：`/`（除）是 true division，结果必须为 FLOAT。
            # 通用路径中两侧类型未知（函数参数等），dv_div 对双整数走整数除法
            # 返回 INT。先 dv_to_float 两侧，使 dv_div 必走 float 分支返回 FLOAT。
            # `//`（整除）仍直接调 dv_div（双整数即整除，行为正确）。
            if op in ('/', '除'):
                left_f = self._call_dv_func('dv_to_float', left_dv)
                right_f = self._call_dv_func('dv_to_float', right_dv)
                return self._call_dv_func(dv_func, left_f, right_f), 'dv'
            return self._call_dv_func(dv_func, left_dv, right_dv), 'dv'

        cmp_map = {
            '==': 'dv_eq', '等于': 'dv_eq',
            '!=': None, '不等于': None,
            '<': 'dv_lt', '小于': 'dv_lt',
            '>': 'dv_gt', '大于': 'dv_gt',
            '<=': 'dv_le', '小于等于': 'dv_le',
            '>=': 'dv_ge', '大于等于': 'dv_ge',
        }
        if op in cmp_map:
            cmp_name = cmp_map[op]
            if cmp_name is None:
                left_slot = self._store_dv(left_dv)
                right_slot = self._store_dv(right_dv)
                eq = self.new_register()
                self.emit(f'{eq} = call i32 @dv_eq(ptr {left_slot}, ptr {right_slot})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp eq i32 {eq}, 0')
                return self._create_bool_dv(cmp), 'dv'
            left_slot = self._store_dv(left_dv)
            right_slot = self._store_dv(right_dv)
            cmp_reg = self.new_register()
            self.emit(f'{cmp_reg} = call i32 @{cmp_name}(ptr {left_slot}, ptr {right_slot})')
            final = self.new_register()
            self.emit(f'{final} = icmp ne i32 {cmp_reg}, 0')
            return self._create_bool_dv(final), 'dv'

        # 成员判断：`A 在 B`（in）/ `A 不在 B`（not in）/ `A 包含 B`（包含）。
        # 转译腿口径（code_generator.py:1417-1426）：`包含` 是唯一交换操作数的
        # 比较运算符（`A 包含 B` → `B in A`）。底层 dv_list_contains 已是多态
        # 成员判断（list 查元素 / dict 查键 / str 查子串），与 Python `in` 对齐。
        if op in ('in', 'not in', '@@contains@@'):
            if op == '@@contains@@':
                container, item = left_dv, right_dv
            else:
                container, item = right_dv, left_dv
            slot_c = self._store_dv(container)
            slot_i = self._store_dv(item)
            hit = self.new_register()
            self.emit(f'{hit} = call i64 @dv_list_contains(ptr {slot_c}, ptr {slot_i})')
            cmp = self.new_register()
            if op == 'not in':
                self.emit(f'{cmp} = icmp eq i64 {hit}, 0')
            else:
                self.emit(f'{cmp} = icmp ne i64 {hit}, 0')
            return self._create_bool_dv(cmp), 'dv'

        if op == '连接':
            return self._call_dv_func('dv_concat', left_dv, right_dv), 'dv'

        # R117-B：位运算（位与/位或/位异或）。此前落到链尾兜底炸「暂不支持二元
        # 运算符」，而 stdlib/内置核心系统.light 的 随机UUID 靠 `b 位与 15`
        # / `位或 64` 组装 UUID —— 桶② 随机字节 落地后这是该模块的直接阻塞点。
        # 语义对齐 Python：按整数位运算（& / | / ^），结果仍为 INT。
        _bitop_map = {'位与': 'and', '位或': 'or', '位异或': 'xor',
                      '&': 'and', '|': 'or', '^': 'xor'}
        if op in _bitop_map:
            lhs = self.new_register()
            self.emit(f'{lhs} = extractvalue {LIGHTVALUE_STRUCT} {left_dv}, 1')
            rhs = self.new_register()
            self.emit(f'{rhs} = extractvalue {LIGHTVALUE_STRUCT} {right_dv}, 1')
            res = self.new_register()
            self.emit(f'{res} = {_bitop_map[op]} i64 {lhs}, {rhs}')
            return self._create_int_dv(res), 'dv'

        # 逻辑运算：且/与 (and), 或 (or)
        if op in ('and', 'or'):
            left_i1 = self._gen_condition_i1(expr.left, left_dv)
            right_i1 = self._gen_condition_i1(expr.right, right_dv)
            result_i1 = self.new_register()
            if op == 'and':
                self.emit(f'{result_i1} = and i1 {left_i1}, {right_i1}')
            else:
                self.emit(f'{result_i1} = or i1 {left_i1}, {right_i1}')
            return self._create_bool_dv(result_i1), 'dv'

        # C3-1：二元运算符链尾兜底。以前这里把一切不认识的运算符静默编成
        # `dv_add`——`X 管道 Y`（管道式写法本轮不做）会被编成 `X + Y`，
        # 编译成功、产物行为错误，与表达式层链尾是同一类静默降级。现在响亮报错，
        # 并给出已支持的运算符清单，把「哪个运算符能用」从猜变成查。
        raise NotImplementedError(
            f"原生后端暂不支持二元运算符「{op}」"
            f"（源码行 {self._stmt_source_line(expr)}）。"
            f"已支持：加/减/乘/除/模/幂/连接/比较/逻辑/位与/位或/位异或/成员判断(在/不在/包含)。{self._FALLBACK_HINT}"
        )

    def _i64_to_f64(self, i64_reg: str) -> str:
        """将 i64 转换为 double"""
        reg = self.new_register()
        self.emit(f'{reg} = sitofp i64 {i64_reg} to double')
        return reg

    def _gen_condition_i1(self, cond_expr, cond_dv: str) -> str:
        """根据条件表达式生成 i1 布尔值，尽可能使用类型优化"""
        cond_type = self._infer_expr_type(cond_expr) if self._enable_type_opt else None

        if cond_type == 'BOOL':
            return self._extract_bool(cond_dv)
        if cond_type == 'INT':
            i64_val = self._extract_i64(cond_dv)
            cmp_reg = self.new_register()
            self.emit(f'{cmp_reg} = icmp ne i64 {i64_val}, 0')
            return cmp_reg
        if cond_type == 'FLOAT':
            f64_val = self._extract_f64(cond_dv)
            cmp_reg = self.new_register()
            self.emit(f'{cmp_reg} = fcmp one double {f64_val}, 0.0')
            return cmp_reg

        # 兜底（类型未知 / 字符串 / 列表 / 字典 / 方法调用返回值等）：
        # 必须用运行时真值函数 dv_to_bool，不能写 dv_eq(cond, 0) != 0。
        # 原因：布尔(type 5)与整数(type 1)类型不同，dv_eq(bool假, int0) 会
        # 判为「不等」→ icmp eq 0,0 = true，导致假条件被误判为真；空字符串 /
        # 空列表同理会被误判为真。dv_to_bool 对所有类型给出正确真值。
        cond_slot = self._store_dv(cond_dv)
        truthy = self.new_register()
        self.emit(f'{truthy} = call i32 @dv_to_bool(ptr {cond_slot})')
        final = self.new_register()
        self.emit(f'{final} = icmp ne i32 {truthy}, 0')
        return final

    def _gen_typed_unary_op(self, expr: ast.UnaryOp) -> Tuple[str, str]:
        reg, _ = self._gen_expression(expr.operand)
        if expr.operator == '非':
            # R12A（R11A-01 / R11B-1）：原实现 dv_eq(operand, 整数0) 对布尔假
            # 判错——bool(type 5) 与 int(type 1) 类型不同，dv_eq 返回「不等」，
            # 「非 假」得假。同时函数调用返回值的取反也依赖类型无关真值。
            # 统一改为 dv_to_bool 取真值后取反：非 x ≡ (truthy(x) == 0)，
            # 对布尔/整数/字符串/列表/函数返回值全类型正确（与 _gen_condition_i1
            # 兜底同口径）。
            reg_slot = self._store_dv(reg)
            truthy = self.new_register()
            self.emit(f'{truthy} = call i32 @dv_to_bool(ptr {reg_slot})')
            final = self.new_register()
            self.emit(f'{final} = icmp eq i32 {truthy}, 0')
            return self._create_bool_dv(final), 'dv'
        # T6A-01（T7B）：一元负号此前被整段忽略——只处理了「非」，其余一元
        # 操作符直接返回操作数本身，于是负数字面量 `-1` 求值成 `1`
        # （模板.light 的 _找子 用 -1 当哨兵 → 判断永假 → 渲染死循环）。
        # 补 0 - operand（走既有 dv_sub，与二元减法同口径）。
        if expr.operator == '-':
            # T-1113：浮点一元负号必须保留符号位。`0 - 0.0` 在 IEEE 754 下仍是
            # +0.0（零减零），会让 `-0.0` 字面量丢掉负号、是负零 恒假；fneg 直接
            # 翻转符号位（-0.0 可被正确识别，与转译腿 Python `-x` 语义一致）。
            if self._infer_expr_type(expr.operand) == 'FLOAT':
                f = self._extract_f64(reg)
                neg = self.new_register()
                self.emit(f'{neg} = fneg double {f}')
                return self._create_float_dv_fast(neg), 'dv'
            zero_dv = self._create_int_dv('0')
            zero_slot = self._store_dv(zero_dv)
            reg_slot = self._store_dv(reg)
            out_slot = self._new_dv_slot()
            self.emit(f'call void @dv_sub(ptr {out_slot}, ptr {zero_slot}, ptr {reg_slot})')
            return self._load_dv(out_slot), 'dv'
        return reg, 'dv'

    def _class_ctor_signature(self, class_name, _seen=None):
        """T-1055：类构造形参名 -> 位置下标；找不到构造返回 None。

        原生 AST 的 constructor 常由适配器填好（名为 __init__），但老写法
        「构造/初始化/构」方法也可能承载构造；父类无构造时继续向上找。
        这里只取形参名，不依赖 default_value（默认值由构造体/运行时处理）。
        """
        if _seen is None:
            _seen = set()
        if class_name in _seen:
            return None
        _seen.add(class_name)
        cls_def = self._classes.get(class_name)
        if cls_def is None:
            return None
        ctor = getattr(cls_def, 'constructor', None)
        if ctor is None:
            for m in (getattr(cls_def, 'methods', None) or []):
                if getattr(m, 'name', None) in ('构造', '初始化', '构'):
                    ctor = m
                    break
        if ctor is None:
            for sup in (getattr(cls_def, 'superclasses', None) or []):
                sup_name = sup if isinstance(sup, str) else getattr(sup, 'name', None)
                sig = self._class_ctor_signature(sup_name, _seen)
                if sig:
                    return sig
            return None
        params = getattr(ctor, 'parameters', None) or []
        if not params:
            return None
        return {getattr(p, 'name', None): i for i, p in enumerate(params)
                if getattr(p, 'name', None) is not None}

    def _put_kwarg(self, kw_values, name, dv, where):
        """重复关键字实参：源码腿在 AST 翻译期直接报错，原生腿不许静默覆盖。"""
        if name in kw_values:
            raise NotImplementedError(
                "keyword argument repeated: %s（%s）" % (name, where))
        kw_values[name] = dv

    def _merge_kwargs(self, func_name, args, kw_values, class_name=None):
        """把关键字参数按目标函数/构造的形参名映射进位置参数列表。

        目标签名来源：内置函数用 _BUILTIN_KWARGS 表（名字 -> 位置）；光明段落
        用 _segments[name].parameters；**类构造用 _class_ctor_signature**（T-1055）。
        位置参数占位在前，关键字参数按名填入对应槽位。class_name 显式给出时
        优先按该类构造签名绑定；未知关键字响亮报错（对齐源码腿 TypeError）。
        """
        strict = False
        sig = None
        if class_name:
            sig = self._class_ctor_signature(class_name)
            strict = sig is not None
        if sig is None:
            sig = self._BUILTIN_KWARGS.get(func_name)
        if sig is None and self._local_seg_key(func_name) in self._segments:
            raw_params = self._segments[self._local_seg_key(func_name)] or []
            params = getattr(raw_params, 'parameters', None) or raw_params
            sig = {}
            for i, p in enumerate(params):
                # _segments 登记的是 (形参名, 默认值) 元组；历史代码把元组当
                # AST 参数节点 getattr(.name) 全取 None → sig 空 → 关键字
                # 实参退化成按出现顺序 append。两类形态都要吃下。
                pname = p[0] if isinstance(p, (tuple, list)) else getattr(p, 'name', None)
                if pname is not None:
                    sig[pname] = i
        if sig is None and not class_name and func_name in self._classes:
            sig = self._class_ctor_signature(func_name)
            strict = sig is not None
        if not sig:
            # 无签名信息：关键字参数顺序追加到末尾（保守，避免丢值）
            return args + [kw_values[n] for n in kw_values]
        out = list(args)
        for kw_name, kw_dv in kw_values.items():
            pos = sig.get(kw_name)
            if pos is None:
                if strict:
                    raise NotImplementedError(
                        "%s.__init__() got an unexpected keyword argument '%s'"
                        % (class_name or func_name, kw_name))
                out.append(kw_dv)
            else:
                while len(out) <= pos:
                    out.append(self._call_dv_func('dv_null'))
                out[pos] = kw_dv
        return out

    def _gen_typed_function_call(self, expr):
        # R11A-02 修复：局部变量遮蔽内建（Python 语义）。
        # 当调用名已被声明为局部变量且调用无参时，即使源码写法像函数调用（如 `转文本(删除)`
        # 中括号内的内建名被解析为无参 FunctionCall 节点），也把它当变量引用返回——
        # light 没有「函数值可调用」语义，无参调用名歧义时按变量引用处理（遮蔽内建）。
        # R161-A（L-228 连带根因）：**零参调用必须看 `带括号`**。v3 里
        # `等待 目标()`（真写括号的一等函数值调用）与 `设 x 为 目标`（裸引用）
        # name/args 全同，只靠 `带括号` 区分。AstAdapter 已透传该字段；
        # 这里若只看 `not expr.arguments` 就发裸变量名，会把手写括号的
        # `等待 协程函数()` 短路成 `等待 协程函数`（函数值本体）→
        # dv_coro_await 把 DvClosure* 当 LightCoroutine* 使用 → 堆损坏。
        # 真写括号 → 不短路，落到底部 R118-A 函数值调用分派（dv_call_value）。
        # 带实参的调用（如 `列表(对象, 时间戳)` 构造列表条目、`删除(表, 2)` list.remove）
        # 不是歧义引用，必须继续走正常派发（段函数 → builtin）；否则对象池缓存.light 里
        # `追加(列表, 列表(对象, 整数(时间戳())))` 的内层列表构造会被劫持成局部变量引用，
        # 条目永远建不出来（R12B 回归，见 _taskCIC 二分结论）。
        _nm = expr.name
        if isinstance(_nm, ast.Identifier):
            _key = _nm.name
        elif isinstance(_nm, ast.SegmentName):
            _key = _nm.name
        elif isinstance(_nm, ast.PropertyAccess):
            _key = None
        elif isinstance(_nm, str):
            _key = _nm
        else:
            _key = str(_nm)
        _zero_arg_no_paren = (not expr.arguments and not getattr(expr, '带括号', False))
        if (_key is not None and _zero_arg_no_paren
                and (_key in self._local_vars or _key in self._current_func_params)):
            _v = self.get_var(_key)
            if _v is not None:
                return _v, 'dv'
        if isinstance(expr.name, ast.Identifier):
            func_name = expr.name.name
        elif isinstance(expr.name, ast.SegmentName):
            func_name = expr.name.name
        elif isinstance(expr.name, ast.PropertyAccess):
            return self._gen_typed_method_call(expr)
        elif isinstance(expr.name, str):
            func_name = expr.name
        else:
            func_name = str(expr.name)

        # 关键字参数支持：f(名=值)。位置参数照常；KeywordArg 按目标函数
        # 参数名映射到位置（stdlib 里 打开文件(..., encoding=)、sort(reverse=) 用）。
        args = []
        kw_values = {}
        plain_arg_asts = []
        _kw_class_name = None
        if func_name in self._classes:
            _kw_class_name = func_name
        elif func_name in self._imports:
            _imp_mod, _imp_orig = self._imports[func_name]
            if self._class_in_module(_imp_orig, _imp_mod):
                _kw_class_name = _imp_orig
        for arg in expr.arguments:
            if isinstance(arg, ast.KeywordArg):
                self._put_kwarg(kw_values, arg.name,
                                self._gen_expression(arg.value)[0], func_name)
            else:
                args.append(self._gen_expression(arg)[0])
                plain_arg_asts.append(arg)
        arg_asts = plain_arg_asts
        if kw_values:
            args = self._merge_kwargs(func_name, args, kw_values,
                                      class_name=_kw_class_name)
            # 位置参数已被重排，无法与实参 AST 一一对齐 → 放弃写回（保守）
            arg_asts = None

        # 方法内部：己.方法名(...) 被 parser 拍平成 SegmentName('self.方法名')。
        # 不拦下来会一路落到「未定义的段落：self.xxx」。这里对己对象做一次
        # dv_call_method，与方法调方法（_gen_typed_method_call）同语义。
        # 注：嵌套的 己.字段.方法 不会被拍平——它走 PropertyAccess →
        # _gen_typed_method_call，再由 _persist_to_receiver 写回字段。
        if self._method_result_ptr is not None:
            self_method_name = None
            if func_name.startswith('self.') and len(func_name) > 5:
                self_method_name = func_name[5:]
            elif func_name.startswith('己') and len(func_name) > 1 and not func_name.startswith('己.'):
                self_method_name = func_name[1:]
            if self_method_name:
                self_dv = self.get_var('己')
                if self_dv is not None:
                    return self._gen_self_method_call(self_method_name, args, arg_asts)

        # 当前模块的段函数：优先于同名 builtin（转译腿 Python 语义：用户定义段
        # 覆盖内置。stdlib JSON核心 定义 `段落 连接`，若先查 builtin 会被
        # builtin `连接`(dv_concat 字符串拼接) 劫持，`连接(部分, ", ")` 错乱）。
        # R130-A：_lookup_nested_seg 兼查嵌套段（当前段或其祖先段内定义的段）。
        if self._lookup_nested_seg(func_name) is not None:
            return self._gen_typed_segment_call(func_name, args, arg_asts)

        # T9A：导入的外部段函数也优先于同名 builtin（模块隔离后导入段不再
        # 被本地检查命中，需在此处补位，否则 数学.对数 会被 builtin dv_log 劫持）。
        # 但仅当目标模块确实定义了该段时才走导入路径；若导入名实为 builtin
        # （如 随机位 被测试导入但无段定义），回退到 builtin 检查。
        if func_name in self._imports:
            _imp_mod, _imp_orig = self._imports[func_name]
            if (self._seg_reg_key(_imp_orig, _imp_mod) in self._segments
                    or self._resolve_import_chain(_imp_mod, _imp_orig)):
                return self._gen_imported_segment_call(func_name, args, arg_asts)

        # T-0956：直接调用类名（`增量解码器("utf-8")` / 导入类 `类名(...)`）→
        # 把类名封成类值再走函数值调用（运行时 type==28 执行类构造）。
        if isinstance(expr.name, (ast.Identifier, ast.SegmentName)):
            _cls_target = None
            if func_name in self._classes:
                _cls_target = func_name
            elif func_name in self._imports:
                _imp_mod, _imp_orig = self._imports[func_name]
                if self._class_in_module(_imp_orig, _imp_mod):
                    _cls_target = _imp_orig
            if _cls_target is not None:
                _callee_cls = self._gen_class_value(_cls_target)
                return self._gen_function_value_call(_callee_cls, args, arg_asts, expr)

        # T-1242：局部变量/形参/全局遮蔽同名内建（对齐转译腿 _shadows_builtin）。
        # light 源码里 `段落 解析节文本(文本, 组装上下文): 返回 文本(组装上下文)`
        # 的形参就叫 `文本`；若先走内建 `文本`(=str) 分支会把可调用形参当 str 转换。
        _is_var_callee = (func_name in self._local_vars
                          or func_name in self._current_func_params
                          or func_name in self._globals)
        # 内置函数（arg_asts：与 args 对齐的参数 AST，供类型推断快路径用；
        # kwargs 重排后为 None）
        builtin = None if _is_var_callee else self._gen_typed_builtin(func_name, args, arg_asts)
        if builtin is not None:
            # 函数式变异调用写回：`列表弹出(己.数据)` / `列表插入(己.数据, 0, x)` 这类
            # 独立语句调用 mutating builtin（返回新列表），须把新列表写回
            # 第一参数（实例字段或局部变量），否则跨调用累积丢失。
            # ⚠️ L-186（R131-C）：`排序`/`反转` **刻意不在此处**加写回。
            # 实测 Python 腿（规范源）裸函数式 `排序(表)` / `反转(表)` **不写回**
            # （结果仍 `[3,1,2]`）——原生腿若在这里写回会制造新的跨腿分叉。
            # L-186 只修**方法形态** `表.sort()` / `表.反转()`（见 4224 / 5694 名单），
            # 那才是 stdlib 真正走的路径（`stdlib/内置核心列表.light` 的 列表排序
            # 内部就是 `表.sort(reverse=反向)`）。
            if func_name in ('追加', 'append', '列表追加', '清空', 'clear', '设置', 'set',
                             '插入', 'insert', '列表插入', 'list_insert',
                             '删除', 'remove', 'list_remove',
                             '列表弹出', 'list_pop') and expr.arguments:
                self._persist_to_receiver(
                    types.SimpleNamespace(obj=expr.arguments[0]), builtin[0])
            return builtin

        # A9-S2：AstAdapter 把 v3 SliceExpr（`表[1:2]`）转成对 `slice` 的调用。
        # 切片作为索引操作已在 _gen_typed_index_access 中拦截实现。
        # 如果走到这里，说明 `slice` 被当作独立函数调用（非索引位），语义不对。
        if func_name == 'slice':
            raise NotImplementedError(
                f"slice 不能作为独立函数调用——请用索引语法 `表[起:止]`"
                f"（源码行 {self._stmt_source_line(expr)}）。"
            )

        # C3-1：拼错名字的函数/段落调用（AstAdapter 把 v3 ParagraphCall 转成
        # FunctionCall，所以「未知段落」真正落在这里）。以前静默编成整数 0，
        # 现在报错并列出本模块已定义候选。
        # 解析器歧义兜底：局部变量名与内置判型名重名时（如 stdlib 的
        # `设 是浮点 为 假` 后 `如果 是浮点 == 真`），v3 解析器把变量引用
        # 解析成无参 ParagraphCall，适配层转成 FunctionCall。此处若名字已是
        # 已收集局部变量且调用无参，降级为变量引用，与转译腿语义一致。
        # R161-A（L-228 连带根因）：**真写括号的一等函数值调用不许降级**。
        # 形参 `目标` 已注册进 _local_vars，若只看 `not args` 就降级，会把
        # `等待 目标()` 编成 `await 目标`（函数值本体）→ 跳过分派到
        # dv_call_value → dv_coro_await 把 DvClosure* 当 LightCoroutine*。
        # `带括号`（AstAdapter 已透传 v3 字段）为 True 时走下方 R118-A 分派。
        if not args and not getattr(expr, '带括号', False) and func_name in self._local_vars:
            var_ref = self.get_var(func_name)
            if var_ref is not None:
                return var_ref, 'dv'

        # R118-A：函数值一等类型——变量持有函数值后调用（处理器(event,payload) /
        # 谓词(element) / 变换(element) / 取消令牌 的 己.处理器集[标识]()）。
        # func_name 是局部变量/形参（且非段、非内建）时，按「函数值调用」运行期分派：
        # 类型==FUNCTION → dv_call_value 跳入口；否则 dv_throw_not_callable 抛错。
        # 计算型调用目标（索引/属性结果，如 己.处理器集[标识]()）走同一分派。
        # T-1102：模块级全局变量（含 `全局 X` 声明后的全局槽）同样可能持有函数值
        # （lightharness src/工具_bash.light 的 `设 会话沙箱读取器 为 空` → 赋段值 →
        # `会话沙箱读取器(会话id)`）。此前只认 _local_vars/_current_func_params，
        # 全局名被当段落名去查注册表 → 报「未定义的段落：会话沙箱读取器」。
        # T-0956：调用目标本身是计算型调用（链式 `f()()` / `codecs.getincrementaldecoder("utf-8")()`）
        # 或索引取值 → 先求值 callee（返回函数值/类值），再走可调用值分派。
        if (_is_var_callee or isinstance(expr.name, ast.IndexAccess)
                or isinstance(expr.name, ast.FunctionCall)):
            if isinstance(expr.name, (ast.IndexAccess, ast.FunctionCall)):
                callee_value, _ = self._gen_expression(expr.name)
            else:
                callee_value = self.get_var(func_name)
            return self._gen_function_value_call(callee_value, args, arg_asts, expr)

        # T-1108：类方法内**无 `己.` 前缀**调用同类兄弟段落。
        # 转译腿口径（code_generator.py:4639-4641）：类方法体内，裸名调用若命中本类
        # 方法名且没被局部变量/内建截胡，发射 `self.<名>(...)`。原生腿此前只认
        # `己.方法名`（parser 拍平成 self.名），裸名一路落到「未定义的段落」——
        # lightharness src/代理.light 的 `造工具调用帧(...)`、
        # stdlib/代理运行时.light 的 `类型是字符串(值)` 都是这一形态。
        if (self._method_result_ptr is not None
                and isinstance(expr.name, (ast.Identifier, ast.SegmentName))
                and self._current_class
                and self._class_defines_method(self._current_class, func_name)):
            self_dv = self.get_var('己')
            if self_dv is not None:
                return self._gen_self_method_call(func_name, args, arg_asts)

        self._reject_unknown_call(func_name, expr)

    def _emit_args_writeback(self, args_arr: str, arg_asts, num_args: int) -> None:
        """T7B / T5C-02·04 调用侧：段调用返回后，把 %args[i] 的值写回实参变量槽。

        被调方在出口把形参壳写回了 %args[i]（见 _emit_param_writeback）；这里再
        把它搬回调用方变量，写回链才闭合。必须在 llvm.stackrestore 之前执行——
        args_arr 是栈上 alloca，restore 之后就失效了。

        只对「实参是局部变量标识符」的位置写回：其余（字面量、索引、属性、
        临时槽）本就没有可写回的归属，Python 里也不可能观察到变化。
        """
        if not arg_asts:
            return
        for i, a in enumerate(arg_asts):
            if i >= num_args:
                break
            if not isinstance(a, ast.Identifier):
                continue
            slot = self._local_vars.get(a.name)
            if slot is None:
                continue
            elem_ptr = self.new_register()
            self.emit(f'{elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {args_arr}, i64 {i}')
            val = self.new_register()
            self.emit(f'{val} = load {LIGHTVALUE_STRUCT}, ptr {elem_ptr}')
            self.emit(f'store {LIGHTVALUE_STRUCT} {val}, ptr {slot}')

    def _gen_imported_segment_call(self, name: str, args: List[str], arg_asts=None) -> Tuple[str, str]:
        """调用从其他模块导入的段函数。

        T9A 修复：直接使用目标模块的定义 safe name（模块隔离），而非 alias 名。
        原因：未导出的段（如 随机.随机位）没有生成 alias，原 alias 路径会引用
        未定义函数。多模块联合编译时所有段定义都在同一 IR 中，可直接调用定义。
        """
        module_name, orig_name = self._imports[name]
        # R12C（R11A-05）：再导出链——B 从 A 导入 f 再导出，调用方按 B 名义
        # 查找；这里跟随链到真正定义模块，直接调用定义端 safe name。
        resolved = self._resolve_import_chain(module_name, orig_name)
        if resolved:
            module_name, orig_name = resolved
        safe = self._safe_func_name(orig_name, module_name)
        result_slot = self._new_dv_slot()
        # R10-11a 打回 A2：同 _gen_typed_segment_call，段函数返回时
        # dv_obj_release_slot(result_ptr) 会读取未初始化槽位 → O0 段错误。
        self.emit(f'call void @dv_null(ptr {result_slot})')
        num_args = len(args)
        if num_args == 0:
            args_arr_ptr = 'null'
            self.emit(f'call void @_seg_{safe}(ptr {result_slot}, ptr {args_arr_ptr}, i32 {num_args}, ptr null)')
        else:
            stack_save = self.new_register()
            self.emit(f'{stack_save} = call ptr @llvm.stacksave()')
            args_arr = self.new_register()
            self.emit(f'{args_arr} = alloca {LIGHTVALUE_STRUCT}, i32 {num_args}')
            for i, arg_dv in enumerate(args):
                elem_ptr = self.new_register()
                self.emit(f'{elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {args_arr}, i64 {i}')
                self.emit(f'store {LIGHTVALUE_STRUCT} {arg_dv}, ptr {elem_ptr}')
            self.emit(f'call void @_seg_{safe}(ptr {result_slot}, ptr {args_arr}, i32 {num_args}, ptr null)')
            # T7B / T5C-02·04：写回（跨模块调用同样适用，必须在 stackrestore 前）
            self._emit_args_writeback(args_arr, arg_asts, num_args)
            self.emit(f'call void @llvm.stackrestore(ptr {stack_save})')
        result = self.new_register()
        self.emit(f'{result} = load {LIGHTVALUE_STRUCT}, ptr {result_slot}')
        return result, 'dv'

    def _gen_open_flag_const(self, name):
        """T-1093：8 个打开标志常量 → 运行期 dv_open_flag(which) 的 INT 值。

        口径对齐转译腿 stdlib/builtins.py（os.O_RDONLY/…/O_BINARY/O_NOFOLLOW）；
        具体取值由 runtime_typed.c 按本平台 <fcntl.h> 宏返回，不在 Python 侧写死。
        注意 `_light_builtin.新建()` 必须在 `新建` 列表构造分支之前拦截，否则会
        被当成空列表构造（类型错成 LIST，`加上` 拼标志位出错）。
        """
        which = {
            '只读': 0, '只写': 1, '新建': 2, '截断': 3,
            '追加': 4, '独占': 5, '二进制': 6, '不跟随符号链接': 7,
        }.get(name)
        if which is None:
            return None
        reg = self.new_register()
        self.emit(f'{reg} = call i64 @dv_open_flag(i64 {which})')
        return self._create_int_dv(reg), 'dv'

    def _gen_typed_builtin(self, name: str, args: List[str], arg_asts=None) -> Optional[Tuple[str, str]]:
        # T-1093：打开标志常量（只读/只写/截断/追加/独占/二进制/不跟随符号链接）。
        # 仅在**零参**裸调用时按标志常量解析：`追加` 同时是列表追加内置（追加(表, 项)），
        # 不得劫持；`_light_builtin.追加()` 走属性访问分支由 `_gen_open_flag_const`
        # 直接拦截（见 `_light_builtin` 块）。裸 `新建()` 也不在此拦（保留旧列表构造映射）。
        if not args and name in ('只读', '只写', '截断', '追加', '独占', '二进制', '不跟随符号链接'):
            return self._gen_open_flag_const(name)
        # T-1813：内置 UTF8增量解码器（有状态增量 UTF-8 解码器）。
        # 运行时构造对象并惰性注册类/方法；`.增量解码(块, 是否最终)` / `.取残尾长度()` /
        # `.有替换()` 走通用 dv_call_method 分派（方法名刻意避开内置 解码/decode）。
        if name == 'UTF8增量解码器':
            # runtime dv_class_new_named 识别该类名并惰性注册类/方法（字段初始为空串/0）。
            name_reg = self.gen_string_constant(name)
            result_slot = self._new_dv_slot()
            self.emit(f'call void @dv_class_new_named(ptr {result_slot}, ptr {name_reg})')
            return self._load_dv(result_slot), 'dv'
        # 异常类名直呼构造：stdlib 写 `抛出 运行时错误("...")`（裸类名调用，
        # 非 `新建`），与 `新建 异常(提示)` 走同一类实例化语义。中文名覆盖
        # stdlib 直呼的 Python 风格名，英文名对齐已注册的内置异常类。
        # R117-B 桶②：`属性错误`（AttributeError）补进来——stdlib/字符串工具轻量.light:76
        # 直呼 `抛出 属性错误("...")`，此前落在「未定义的段落」。
        if name in ('异常', '运行时异常', '值异常', '索引异常', '类型异常', 'IO异常',
                    '内存异常', '算术异常', '运行时错误', '类型错误', '值错误', '索引错误',
                    '读取错误', '请求错误', '文件错误', '属性错误',
                    'Exception', 'RuntimeException', 'ValueError',
                    'TypeError', 'IndexError', 'IOException', 'MemoryError', 'ArithmeticError',
                    'AttributeError'):
            name_reg = self.gen_string_constant(name)
            exc_slot = self._new_dv_slot()
            self.emit(f'call void @dv_class_new_named(ptr {exc_slot}, ptr {name_reg})')
            # L-187（R131-C）：直呼构造此前**丢弃了消息实参**——`抛出 运行时错误("…")`
            # 只 new_named，异常对象的「消息」字段是空的 ⇒ 捕获后 `转字符串(e)`
            # 拿不到消息、未捕获时的 stderr 也只有类名。对齐 Python 腿语义
            # （第一个位置参数即异常消息），构造后写入「消息」字段。
            if args:
                msg_name = self.gen_string_constant("消息")
                msg_slot = self._store_dv(args[0])
                self.emit(f'call void @dv_class_set_member(ptr {exc_slot}, ptr {msg_name}, ptr {msg_slot})')
            return self._load_dv(exc_slot), 'dv'

        # ---- R117-B 桶②：Python 直通名补齐（7 个 + 桶④ 异步睡眠 同一通路）----
        # 语义口径一律对齐 stdlib/builtins.py 与 src/code_generator.py 的转译腿
        # 映射表；凡与 CPython 不一致处都在 docs/原生腿能力边界.md §5 登记。
        # ⚠️ 不许为了让就绪度数字好看而放宽拒绝：不支持的形态照旧响亮拒绝。

        # callable(值)：对齐 stdlib/builtins.py:是函数（Python callable）。
        # 原生腿没有一等函数值类型（桶③ 砍线），故只有「对象注册了 __调用__」
        # 一种形态为真；段名/类/lambda 一律假——这是事实，不是放水。
        if name in ('callable',):
            if args:
                obj_slot = self._store_dv(args[0])
                r = self.new_register()
                self.emit(f'{r} = call i32 @dv_is_callable(ptr {obj_slot})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {r}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        # 是函数(值) / is_function(值)：对齐 stdlib/builtins.py 的「是函数」语义——
        # 判定 value 是否为**函数类型**（LightValue.type == LV_TYPE_FUNCTION == 25）。
        # 与英文 `callable`（dv_is_callable，仅对注册了 `__调用__` dunder 的对象为真）
        # 不同：原生腿「是函数」只认一等函数值（段名封成的 LV_TYPE_FUNCTION 值）。
        # 反例（非函数值）返回 假，不抛异常——与转译腿 Python `callable` 同口径
        # （callable 对不可调用对象返回 False 而非抛错），也与其余判型家族（是数字/
        # 是字符串…）一致。差异已在 docs/原生腿能力边界.md §11.2 登记。
        if name in ('是函数', 'is_function'):
            if args:
                obj_slot = self._store_dv(args[0])
                r = self.new_register()
                self.emit(f'{r} = call i32 @dv_is_function(ptr {obj_slot})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {r}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        # getattr(对象, "名", 默认)：三参带默认值；取不到返回默认值而非报错。
        # 两参形态（无默认值）缺失时返回 空 —— 与 Python 抛 AttributeError 不同，
        # 已在 docs/原生腿能力边界.md §5 登记。
        if name in ('getattr',):
            # T-1126：模块属性 getattr(已导入模块, "名"[, 默认]) —— 原生腿模块只有
            # 段落没有属性值。若第一参是已导入模块、第二参是字符串字面量，则按模块
            # 门面解析：零参段直接调用返回值；有参段/类返回函数值/类值；找不到再回落
            # dv_getattr_default。用于跨腿读 sys.platform / socket 常量与工厂。
            if arg_asts is not None and len(arg_asts) >= 2:
                _ga0 = arg_asts[0]
                _ga1 = arg_asts[1]
                if (isinstance(_ga0, ast.Identifier)
                        and _ga0.name in self._imported_modules
                        and _ga0.name not in self._local_vars
                        and _ga0.name not in self._current_func_params
                        and isinstance(_ga1, ast.StringLiteral)
                        and not getattr(_ga1, 'is_bytes', False)):
                    _gmod = _ga0.name
                    _gmem = str(_ga1.value)
                    if self._class_in_module(_gmem, _gmod):
                        return self._gen_class_value(_gmem), 'dv'
                    if self._seg_reg_key(_gmem, _gmod) in self._segments:
                        _gparams = self._segments[self._seg_reg_key(_gmem, _gmod)] or []
                        if len(_gparams) == 0:
                            _gprev = self._current_module
                            self._current_module = _gmod
                            try:
                                return self._gen_typed_segment_call(_gmem, [], None)
                            finally:
                                self._current_module = _gprev
                        return self._gen_qualified_segment_function_value(_gmod, _gmem), 'dv'
            # 第 2 参是 `const char*` 成员名：必须先 extractvalue 出 str 指针再传，
            # 直接传 LightValue* 会让 C 侧把结构体头当字符串读（恒取不到成员）。
            if len(args) >= 2:
                _name_ptr = self.new_register()
                self.emit(f'{_name_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 3')
                if len(args) >= 3:
                    return self._call_dv_func('dv_getattr_default', args[0],
                                              f'ptr {_name_ptr}', args[2]), 'dv'
                return self._call_dv_func('dv_getattr_default', args[0], f'ptr {_name_ptr}',
                                          self._call_dv_func('dv_null')), 'dv'
            return self._call_dv_func('dv_null'), 'dv'

        # open(路径[, 模式][, encoding=...])：与既有 `打开文件` 同一 runtime
        # 设施（dv_open_file，返回 LV_TYPE_FILE 句柄），不新造文件句柄类型。
        # encoding 关键字经 _BUILTIN_KWARGS 映射到位置 2。
        if name in ('open',):
            if not args:
                return self._call_dv_func('dv_open_file', 'ptr null', 'ptr null', 'ptr null'), 'dv'
            path_ptr = self.new_register()
            self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 3')
            if len(args) >= 2:
                mode_ptr = self.new_register()
                self.emit(f'{mode_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 3')
            else:
                mode_ptr = self.gen_string_constant('r')
            if len(args) >= 3:
                enc_ptr = self.new_register()
                self.emit(f'{enc_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[2]}, 3')
            else:
                enc_ptr = 'null'
            return self._call_dv_func('dv_open_file', f'ptr {path_ptr}',
                                      f'ptr {mode_ptr}', f'ptr {enc_ptr}'), 'dv'

        # 字符串(值) / 字符串(字节列表, 编码)：对齐转译腿 `'字符串': 'str'`。
        # 原生腿无 bytes 类型，字节序列用整数列表表示；两参形态按 UTF-8 解码。
        if name in ('字符串',):
            if not args:
                return self._create_str_dv(self.gen_string_constant("")), 'dv'
            # R147-A：解引用 REF 实参（值 + 编码均为标量/字符串字段读取）。
            if len(args) >= 2:
                a1 = self._deref_value(args[1])
                enc_ptr = self.new_register()
                self.emit(f'{enc_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 3')
                return self._call_dv_func('dv_decode_str', self._deref_value(args[0]), f'ptr {enc_ptr}'), 'dv'
            return self._call_dv_func('dv_decode_str', self._deref_value(args[0]), 'ptr null'), 'dv'

        # T-0609：`str.encode(enc)` / `bytes.decode(enc)`（Python 直通方法名）。
        # 原生腿 str 内部即 UTF-8 字节流：encode = 原样搬成 bytes(27)，
        # decode = 原样搬回 str；编码名只接受不做码表转换（同上 dv_decode_str 口径）。
        # 非对应类型接收者 → 空（沿用此前「落 dv_call_method 恒返回空」的旧行为，
        # 不放水：不把任意值硬转成 bytes）。两参编码默认 空。
        if name in ('编码', 'encode', '解码', 'decode'):
            if not args:
                return self._call_dv_func('dv_null'), 'dv'
            _enc_arg = 'ptr null'
            if len(args) >= 2:
                _enc_ptr = self.new_register()
                self.emit(f'{_enc_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 3')
                _enc_arg = f'ptr {_enc_ptr}'
            _fn = ('dv_bytes_encode' if name in ('编码', 'encode')
                   else 'dv_bytes_decode')
            return self._call_dv_func(_fn, self._deref_value(args[0]), _enc_arg), 'dv'

        # 副本(x) / 浅拷贝(x)：对齐 stdlib/内置核心列表.light:副本（新容器、值照搬）。
        # 不复用 dv_clone —— 它的 DICT 分支共享 list_data，副本会与原字典互相污染。
        if name in ('副本', '浅拷贝'):
            if args:
                return self._call_dv_func('dv_shallow_copy', args[0]), 'dv'
            return self._call_dv_func('dv_null'), 'dv'

        # T-1102：低级文件 I/O 族（对齐 stdlib/builtins.py:1860-1877 低级打开/低级读/低级写/低级关闭）。
        # 路径护栏.light / 代理工具集.light 的读写边界段经 开句柄/读块/写块/关闭 调用这组原语；
        # 原生腿此前无映射，报「未定义的段落：低级打开」。返回形状：低级打开→整数句柄；
        # 低级读→bytes(LV_TYPE_BYTES)；低级写→实际写入字节数(int)；低级关闭→空(null)。
        # 失败（非法路径/非法句柄/非法参数）由 runtime 抛 IOException，不返回假句柄。
        if name in ('低级打开', 'low_open', 'os_open'):
            if len(args) >= 3:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                a1 = self._deref_value(args[1])
                flags_i64 = self.new_register()
                self.emit(f'{flags_i64} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 1')
                a2 = self._deref_value(args[2])
                mode_i64 = self.new_register()
                self.emit(f'{mode_i64} = extractvalue {LIGHTVALUE_STRUCT} {a2}, 1')
                fd_reg = self.new_register()
                self.emit(f'{fd_reg} = call i64 @dv_low_open(ptr {path_ptr}, i64 {flags_i64}, i64 {mode_i64})')
                return self._create_int_dv(fd_reg), 'dv'
            raise NotImplementedError("原生腿：低级打开 需要 3 个实参（路径, 标志位, 模式）")

        if name in ('低级读', 'low_read', 'os_read'):
            if len(args) >= 2:
                a1 = self._deref_value(args[1])
                cnt_i64 = self.new_register()
                self.emit(f'{cnt_i64} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 1')
                return self._call_dv_func('dv_low_read', args[0], f'i64 {cnt_i64}'), 'dv'
            raise NotImplementedError("原生腿：低级读 需要 2 个实参（句柄, 字节数）")

        if name in ('低级写', 'low_write', 'os_write'):
            if len(args) >= 2:
                return self._call_dv_func('dv_low_write', args[0], args[1]), 'dv'
            raise NotImplementedError("原生腿：低级写 需要 2 个实参（句柄, 字节）")

        if name in ('低级关闭', 'low_close', 'os_close'):
            if args:
                return self._call_dv_func('dv_low_close', args[0]), 'dv'
            raise NotImplementedError("原生腿：低级关闭 需要 1 个实参（句柄）")

        # 随机字节(n)：对齐 stdlib/builtins.py:随机字节（os.urandom）。
        # 原生腿无 bytes 类型 → 返回 n 个 0..255 整数的列表（与 内置核心系统
        # .light 随机UUID 的 `字节组[i]` 同口径）。熵源为 MT19937，非 CSPRNG，已登记。
        if name in ('随机字节', 'random_bytes'):
            if args:
                n_i64 = self.new_register()
                self.emit(f'{n_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                return self._call_dv_func('dv_random_bytes', f'i64 {n_i64}'), 'dv'
            return self._call_dv_func('dv_list_new'), 'dv'

        # R122-A1：_light_bytes_split(内容, 分隔) —— 编译器内嵌 helper（与转译腿
        # src/code_generator.py:1483 同名同语义），不是 stdlib 导出函数。
        # 由来：光明 parser 拒绝 `b'...'.split(...)` 这种「bytes 字面量后跟 .方法」
        # 的成员调用（句号被当语句结束符，R72-E · L-175），故纯光明侧的字节分帧只能
        # 走这个 helper；stdlib/字节缓冲.light 因此在此前编译报「未定义的段落」。
        # 语义（严格对齐转译腿）：非 bytes 或空分隔 → [原内容]；否则按分隔逐字节切分。
        # ⚠️ 原生腿无一等 bytes 类型，b"..." 落成 STRING，切分按原始字节进行（内嵌
        # NUL 会被 C 串尾截断，属 STRING 既有边界，已在 docs/原生腿能力边界.md 登记）。
        if name in ('_light_bytes_split',):
            if len(args) >= 2:
                return self._call_dv_func('dv_bytes_split', args[0], args[1]), 'dv'
            if args:
                return self._call_dv_func('dv_bytes_split', args[0],
                                          self._create_str_dv(self.gen_string_constant(""))), 'dv'
            return self._call_dv_func('dv_list_new'), 'dv'

        # 桶④：异步睡眠(秒) —— 转译腿映射 asyncio.sleep（让出控制权，非阻塞）。
        # 原生腿：**协程内**对齐 `睡眠` 的通路——emit 挂起 + `ret void` + resume 标签，
        # 调 `dv_coro_sleep(毫秒)` 挂到 timer 链表，由事件循环到期恢复（探针
        # `_r139_scratch/probe_async.py` A1-A4 复现：旧实现调 `dv_sleep` 真睡 N 秒，
        # 且 `等待 异步睡眠(x)` 会把 int dv 的垃圾 ptr_val 当 future 传给
        # `dv_coro_await`，协程挂到无效地址永不恢复）。**非协程内**保留 dv_sleep 真睡
        # （兼容：asyncio.sleep 在同步上下文里也是立即阻塞）。
        if name in ('异步睡眠', '睡眠异步'):
            if args:
                dbl = self.new_register()
                self.emit(f'{dbl} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 2')
                if self._in_coroutine:
                    ms_d = self.new_register()
                    self.emit(f'{ms_d} = fmul double {dbl}, 1.000000e+03')
                    ms_i32 = self.new_register()
                    self.emit(f'{ms_i32} = fptosi double {ms_d} to i32')
                    point_num = self._coro_resume_point
                    self._coro_resume_point += 1
                    resume_label = self._coro_resume_labels.get(point_num + 1)
                    rp_ptr = self.new_register()
                    self.emit(f'{rp_ptr} = getelementptr inbounds i8, ptr %coro, i32 4')
                    self.emit(f'store i32 {point_num + 1}, ptr {rp_ptr}')
                    self.emit(f'call void @dv_coro_sleep(ptr %coro, i32 {ms_i32})')
                    self.emit('ret void')
                    if resume_label:
                        self.emit(f'{resume_label}:')
                    else:
                        fallback = self.new_label(f'async_sleep_resume_{point_num}')
                        self.emit(f'{fallback}:')
                else:
                    self.emit(f'call void @dv_sleep(double {dbl})')
            return self._create_int_dv('0'), 'dv'

        # 创建任务(协程) / create_task(协程)：对齐转译腿 `创建任务` → asyncio.create_task。
        # 原生腿：`异步 段落` 调用（如 `己.心跳循环()`）已由 dv_coro_create 把协程挂入
        # 调度器并返回句柄（LightValue ptr_val = LightCoroutine*）；`创建任务` 仅把该
        # 可等待句柄透传返回，使 `等待 心跳任务` 能 await 它（dv_coro_await 取 ptr_val）。
        # 与 asyncio.create_task「调度并返 Task」语义一致（原生腿协程创建即入队）。
        # 仅在协程句柄为参数时被调用；非协程参数（如 创建任务(3)）会保留 LightValue
        # 原样返回，由下游 await 显式报错，不静默降级。
        if name in ('创建任务', 'create_task'):
            if args:
                slot = self._store_dv(args[0])
                # T-1321：标记为任务句柄（运行期保留句柄壳，支持 done()/exception()/result()）
                self.emit(f'call void @dv_coro_mark_task(ptr {slot})')
                return self._load_dv(slot), 'dv'
            return self._call_dv_func('dv_null'), 'dv'

        if name in ('写入错误', 'write_error'):
            # T-1126：对齐 Python 腿 builtins.py 写入错误(文本)：写 stderr 并 flush。
            if args:
                for _warg in args:
                    _wslot = self._store_dv(_warg)
                    self.emit(f'call void @dv_write_error(ptr {_wslot})')
            return self._create_int_dv('0'), 'dv'

        if name in ('输出', '打印'):
            # R147-A：多参打印。原实现只发 args[0]，args[1:] 被静默丢弃，与 src 腿
            # `print(*args)`（空格连接 + 换行）语义不一致——`打印("标签", 值)` 第二个
            # 及以后的参数全部空白（dp_mat2 实证：连 `打印("x", 5)` 的 5 都丢）。
            # 修法：逐参 dv_print（无换行）+ 参间 dv_print(" ") + 末参 dv_println（带
            # 换行），对齐 src 腿 `a b c\n`。dv_to_string 对 REF(type 8) 已正确解引用
            # （probe7：单参 `打印(表.st_mode)` → 33188），故多参下每参直接喂即可。
            if args:
                for i, a in enumerate(args):
                    slot = self._store_dv(a)
                    if i == len(args) - 1:
                        self.emit(f'call void @dv_println(ptr {slot})')
                    else:
                        self.emit(f'call void @dv_print(ptr {slot})')
                        sep_dv = self._create_str_dv(self.gen_string_constant(" "))
                        sep_slot = self._store_dv(sep_dv)
                        self.emit(f'call void @dv_print(ptr {sep_slot})')
            else:
                null_slot = self._new_dv_slot()
                self.emit(f'call void @dv_null(ptr {null_slot})')
                self.emit(f'call void @dv_println(ptr {null_slot})')
            return self._create_int_dv('0'), 'dv'

        # T-1115：读取行() 复用 输入() 的 stdin 读行路径（dv_input）：
        # fgets 读一行、去尾 \r\n，EOF/空行返回 ""；对齐 stdlib/builtins.py 读取行。
        # 不涉及 readline/读取一行 文件句柄方法分支（见下方 file_readline）。
        if name in ('输入', 'input', '读取行', 'read_line'):
            # T-1139：`读取行/read_line` 只有**裸调用**才是 stdin 内建；
            # 方法形态 `流.read_line()` 的 args[0] 是接收者，不能被这里截走
            # （否则会去读父进程 stdin，返回空串，管道内容永远读不到）。
            if not (name in ('读取行', 'read_line') and args):
                slot = self._new_dv_slot()
                self.emit(f'call void @dv_input(ptr {slot})')
                reg = self._load_dv(slot)
                return reg, 'dv'

        # T-1242：写入输出(文本) / write_output(text) —— 向 stdout 写文本并 flush，不加换行
        # （对齐 stdlib/builtins.py 写入输出：sys.stdout.write + flush）。
        if name in ('写入输出', 'write_output'):
            if args:
                slot = self._store_dv(args[0])
                self.emit(f'call void @dv_print(ptr {slot})')
            return self._create_int_dv('0'), 'dv'

        # T-1242：读取N字节(n) / read_n_bytes(n) —— 从 stdin 最多读 n 个字节，EOF 截断返回
        # （对齐 stdlib/builtins.py 读取N字节：sys.stdin.read(n)）。
        if name in ('读取N字节', '读取n字节', 'read_n_bytes'):
            if args:
                a0 = self._deref_value(args[0])
                n_i64 = self.new_register()
                self.emit(f'{n_i64} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 1')
                res_slot = self._new_dv_slot()
                self.emit(f'call void @dv_read_n_bytes(ptr {res_slot}, i64 {n_i64})')
                return self._load_dv(res_slot), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('时间戳', '时间', '_dv_timestamp'):
            dbl = self.new_register()
            self.emit(f'{dbl} = call double @dv_timestamp()')
            return self._call_dv_func('dv_float', f'double {dbl}'), 'dv'

        # T5C：确定性随机数（MT19937，对齐 CPython random）
        if name in ('随机数', 'random', 'dv_random'):
            dbl = self.new_register()
            self.emit(f'{dbl} = call double @dv_random()')
            return self._call_dv_func('dv_float', f'double {dbl}'), 'dv'

        # T-0957：随机整数(最小, 最大值) —— 闭区间 [最小, 最大值]，对齐 random.randint。
        # 转译腿把裸名映射到 _light_builtin.随机整数；原生腿此前无映射报「未定义的段落」。
        if name in ('随机整数', 'randint', 'random_int'):
            if len(args) >= 2:
                a0 = self._deref_value(args[0])
                a1 = self._deref_value(args[1])
                lo = self.new_register()
                hi = self.new_register()
                self.emit(f'{lo} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 1')
                self.emit(f'{hi} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 1')
                res = self.new_register()
                self.emit(f'{res} = call i64 @dv_random_int(i64 {lo}, i64 {hi})')
                return self._create_int_dv(res), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('播种随机种子', '设置随机种子', 'random_seed', 'dv_random_seed'):
            if args:
                # R147-A：解引用 REF 实参（整数字段读取）。
                a0 = self._deref_value(args[0])
                seed_i64 = self.new_register()
                self.emit(f'{seed_i64} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 1')
                self.emit(f'call void @dv_random_seed(i64 {seed_i64})')
            return self._create_int_dv('0'), 'dv'

        if name in ('随机位', 'random_bits', 'getrandbits', 'dv_random_bits'):
            if args:
                # R147-A：解引用 REF 实参（整数字段读取）。
                a0 = self._deref_value(args[0])
                k_i64 = self.new_register()
                self.emit(f'{k_i64} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 1')
                ret = self.new_register()
                self.emit(f'{ret} = call i64 @dv_random_bits(i64 {k_i64})')
                return self._create_int_dv(ret), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name == '格式化时间':
            if not args:
                return self._create_int_dv('0'), 'dv'
            # R147-A：解引用 REF 实参（双击字段读取同理，REF 直接读 double 得 0）。
            a0 = self._deref_value(args[0])
            dbl = self.new_register()
            self.emit(f'{dbl} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 2')
            fmt_reg = self.gen_string_constant("%Y-%m-%d %H:%M:%S")
            out = self.new_register()
            self.emit(f'{out} = call ptr @dv_format_time(double {dbl}, ptr {fmt_reg})')
            return self._create_str_dv(out), 'dv'

        # T6B：带格式的 strftime（dv_format_time 支持任意 strftime fmt）
        if name in ('时间格式化', 'strftime', 'format_time', '_strftime'):
            if not args:
                return self._create_str_dv(self.gen_string_constant("")), 'dv'
            # R147-A：解引用 REF 实参（时间值 + 格式串均为标量/字符串字段读取）。
            a0 = self._deref_value(args[0])
            dbl = self.new_register()
            self.emit(f'{dbl} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 2')
            if len(args) >= 2:
                a1 = self._deref_value(args[1])
                fmt_ptr = self.new_register()
                self.emit(f'{fmt_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 3')
            else:
                fmt_ptr = self.gen_string_constant("%Y-%m-%d %H:%M:%S")
            out = self.new_register()
            self.emit(f'{out} = call ptr @dv_format_time(double {dbl}, ptr {fmt_ptr})')
            return self._create_str_dv(out), 'dv'

        # T6B：秒级睡眠 dv_sleep(double)；毫秒级用既有 睡眠（事件循环区）
        if name in ('睡眠秒', 'sleep_seconds', 'dv_sleep', '_sleep_sec'):
            if args:
                dbl = self.new_register()
                self.emit(f'{dbl} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 2')
                self.emit(f'call void @dv_sleep(double {dbl})')
            return self._create_int_dv('0'), 'dv'

        # T6B：单调高分辨率时钟 dv_clock() -> float 秒（perf_counter/monotonic 语义）
        if name in ('时钟', '性能计数器', '单调时钟', 'clock', 'perf_counter', 'monotonic', '_clock'):
            dbl = self.new_register()
            self.emit(f'{dbl} = call double @dv_clock()')
            return self._call_dv_func('dv_float', f'double {dbl}'), 'dv'


        if name in ('文件存在', 'file_exists', 'path_exists'):
            if args:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                # R147-A：解引用 REF 实参（字符串字段读取）。
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                file_reg = self.new_register()
                self.emit(f'{file_reg} = call i32 @dv_file_exists(ptr {path_ptr})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {file_reg}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        if name in ('目录存在', 'dir_exists', 'is_dir'):
            if args:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                # R147-A：解引用 REF 实参（字符串字段读取）。
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                file_reg = self.new_register()
                self.emit(f'{file_reg} = call i32 @dv_is_dir(ptr {path_ptr})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {file_reg}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        # T-1108：路径存在 —— os.path.exists 语义（文件、目录、符号链接目标任一存在即真；
        # 断链/权限失败为假）。复用 dv_file_exists（access(F_OK)），与 Python 腿
        # stdlib/builtins.py:174 `os.path.exists` 一致；别名 os_path_exists
        # （path_exists 已被上方 文件存在 分支占用，不重复登记以免语义分叉）。
        if name in ('路径存在', 'os_path_exists'):
            if args:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                exists_reg = self.new_register()
                self.emit(f'{exists_reg} = call i32 @dv_file_exists(ptr {path_ptr})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {exists_reg}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        if name in ('读取文件', 'read_file', 'load_file', '_读文件'):
            if args:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                # R147-A：解引用 REF 实参（字符串字段读取）。
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                out = self.new_register()
                self.emit(f'{out} = call ptr @dv_read_file(ptr {path_ptr})')
                return self._create_str_dv(out), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('写入文件', 'write_file', 'save_file'):
            if len(args) >= 2:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                # R147-A：解引用 REF 实参（路径 + 内容均为字符串字段读取）。
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                a1 = self._deref_value(args[1])
                str_ptr = self.new_register()
                self.emit(f'{str_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 3')
                self.emit(f'call void @dv_write_file(ptr {path_ptr}, ptr {str_ptr})')
            return self._create_int_dv('0'), 'dv'

        if name in ('追加文件', 'append_file', 'write_append'):
            if len(args) >= 2:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                # R147-A：解引用 REF 实参（路径 + 内容均为字符串字段读取）。
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                a1 = self._deref_value(args[1])
                str_ptr = self.new_register()
                self.emit(f'{str_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 3')
                self.emit(f'call void @dv_append_file(ptr {path_ptr}, ptr {str_ptr})')
            return self._create_int_dv('0'), 'dv'

        # R164：原子写入（LH-28）原生实现。stdlib/文件系统.light:137 转发
        # `_light_builtin.原子写入`，此前无原生分支，整个 文件系统 模块被
        # 「未定义的模块点访问：原子写入」拒掉。语义见 runtime_typed.c
        # dv_atomic_write：同目录临时文件 → fsync → chmod → 原子改名。
        if name in ('原子写入', 'atomic_write'):
            if len(args) >= 2:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                a1 = self._deref_value(args[1])
                str_ptr = self.new_register()
                self.emit(f'{str_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 3')
                perm_i64 = '-1'
                if len(args) >= 4:
                    # 权限 = 空(type=0) 时 i64 字段无意义，必须按 type 归一为 -1，
                    # 否则 chmod(tmp, 0) 会把临时文件设成 0000。
                    a3 = self._deref_value(args[3])
                    perm_type = self.new_register()
                    self.emit(f'{perm_type} = extractvalue {LIGHTVALUE_STRUCT} {a3}, 0')
                    perm_val = self.new_register()
                    self.emit(f'{perm_val} = extractvalue {LIGHTVALUE_STRUCT} {a3}, 1')
                    is_int = self.new_register()
                    self.emit(f'{is_int} = icmp eq i32 {perm_type}, 1')
                    perm_sel = self.new_register()
                    self.emit(f'{perm_sel} = select i1 {is_int}, i64 {perm_val}, i64 -1')
                    perm_i64 = perm_sel
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_atomic_write(ptr {path_ptr}, ptr {str_ptr}, i64 {perm_i64})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('打开文件', 'open_file'):
            # 打开文件(路径, 模式[, encoding]) -> 文件句柄对象。
            # runtime 签名 dv_open_file(result, char* path, char* mode, char* encoding)；
            # encoding 参数 POSIX 下忽略（字节直写 UTF-8）。
            if len(args) >= 2:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                # R147-A：解引用 REF 实参（路径/模式/编码均为字符串字段读取）。
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                a1 = self._deref_value(args[1])
                mode_ptr = self.new_register()
                self.emit(f'{mode_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 3')
                if len(args) >= 3:
                    a2 = self._deref_value(args[2])
                    enc_ptr = self.new_register()
                    self.emit(f'{enc_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a2}, 3')
                    return self._call_dv_func('dv_open_file', f'ptr {path_ptr}', f'ptr {mode_ptr}', f'ptr {enc_ptr}'), 'dv'
                return self._call_dv_func('dv_open_file', f'ptr {path_ptr}', f'ptr {mode_ptr}', 'ptr null'), 'dv'
            return self._call_dv_func('dv_open_file', 'ptr null', 'ptr null', 'ptr null'), 'dv'

        if name in ('write', '写'):
            # 文件句柄方法：f.write(文本)
            if len(args) >= 2:
                return self._call_dv_func('dv_file_write', args[0], args[1]), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('close', '关闭'):
            # 文件句柄方法：f.close()
            if args:
                return self._call_dv_func('dv_file_close', args[0]), 'dv'
            return self._create_bool_dv('true'), 'dv'

        if name in ('read', '读取'):
            # 文件句柄方法：f.read()（从当前文件位置读到 EOF，返回字符串）
            if args:
                return self._call_dv_func('dv_file_read', args[0]), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('readline', '读取一行'):
            # T-1035：文件句柄方法 f.readline() -> 一行文本（含行尾换行，EOF 返回空串）。
            # 对齐 Python 文本模式 readline 口径；runtime dv_file_readline。
            # 此前原生腿无该映射，句柄.readline() 落 dv_call_method 返回 null
            # → 打印「空」且 `当 行 != ""` 恒真，读文件循环挂起（T-1002 JSONL 冒烟）。
            if args:
                return self._call_dv_func('dv_file_readline', args[0]), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('seek', '定位'):
            # 文件句柄方法：f.seek(偏移[, whence]) -> 移动后的绝对位置。
            # R147-A 二阶段：whence 0=开头/1=当前位置/2=末尾（Python file.seek 口径），
            # 缺省 whence=0。src 腿同语法走 Python file.seek 原生方法。
            if len(args) >= 2:
                # R147-A：偏移/基准为标量字段读取 → 解引用 REF 实参（接收者 args[0]
                # 是文件句柄，dv_file_seek 就地操作，不可解引用）。
                a1 = self._deref_value(args[1])
                off_i64 = self.new_register()
                self.emit(f'{off_i64} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 1')
                if len(args) >= 3:
                    a2 = self._deref_value(args[2])
                    wh_i64 = self.new_register()
                    self.emit(f'{wh_i64} = extractvalue {LIGHTVALUE_STRUCT} {a2}, 1')
                    return self._call_dv_func('dv_file_seek', args[0], f'i64 {off_i64}', f'i64 {wh_i64}'), 'dv'
                return self._call_dv_func('dv_file_seek', args[0], f'i64 {off_i64}', 'i64 0'), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('tell', '当前位置'):
            # 文件句柄方法：f.tell() -> 当前指针位置。
            # R147-A 二阶段：src 腿同语法走 Python file.tell 原生方法。
            if args:
                return self._call_dv_func('dv_file_tell', args[0]), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('文件大小', 'file_size'):
            if args:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                # R147-A：解引用 REF 实参（字符串字段读取）。
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                size = self.new_register()
                self.emit(f'{size} = call i64 @dv_file_size(ptr {path_ptr})')
                return self._create_int_dv(size), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('删除文件', 'delete_file', 'remove_file'):
            if args:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                # R147-A：解引用 REF 实参（字符串字段读取）。
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_delete_file(ptr {path_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('0'), 'dv'

        # T-1122：重命名(源, 目标) / 复制文件(源, 目标) —— 对齐 lightharness
        # stdlib/builtins.py:2066 重命名（os.rename）与 :2054 复制文件
        # （shutil.copy2）。runtime 已有 dv_rename_file / dv_copy_file 及 declare；
        # 返回 0 成功 / 非 0 失败（与删除文件/创建目录一致），不改动文件系统语义。
        if name in ('重命名', 'rename', 'os_rename', '重命名文件'):
            if len(args) >= 2:
                a0 = self._deref_value(args[0])
                src_ptr = self.new_register()
                self.emit(f'{src_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                a1 = self._deref_value(args[1])
                dst_ptr = self.new_register()
                self.emit(f'{dst_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 3')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_rename_file(ptr {src_ptr}, ptr {dst_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('复制文件', 'copy_file', 'copyfile'):
            if len(args) >= 2:
                a0 = self._deref_value(args[0])
                src_ptr = self.new_register()
                self.emit(f'{src_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                a1 = self._deref_value(args[1])
                dst_ptr = self.new_register()
                self.emit(f'{dst_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 3')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_copy_file(ptr {src_ptr}, ptr {dst_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        # T-1123：复制目录(源, 目标) —— 对齐 stdlib/builtins.py:2060
        # 复制目录（shutil.copytree 最小集合），递归复制目录树，返回 0/-1。
        if name in ('复制目录', 'copy_dir', 'copytree'):
            if len(args) >= 2:
                a0 = self._deref_value(args[0])
                src_ptr = self.new_register()
                self.emit(f'{src_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                a1 = self._deref_value(args[1])
                dst_ptr = self.new_register()
                self.emit(f'{dst_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 3')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_copy_dir(ptr {src_ptr}, ptr {dst_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        # T-1123：查找目录列表(路径, 样式=None, 递归=False) —— 对齐
        # stdlib/builtins.py:2135：样式缺省/空 -> 条目名列表（dv_list_dir）；
        # 样式非空 -> fnmatch 匹配文件名返回完整路径，递归=真遍历子目录只收文件。
        if name in ('查找目录列表', 'find_dir_list', 'list_dir_match'):
            a0 = args[0] if args else self._create_str_dv(self.gen_string_constant('.'))
            a0 = self._deref_value(a0)
            path_ptr = self.new_register()
            self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
            pat_arg = 'ptr null'
            if len(args) >= 2:
                pat_slot = self._store_dv(args[1])
                pat_arg = f'ptr {pat_slot}'
            rec_i64 = '0'
            if len(args) >= 3:
                rec_slot = self._store_dv(args[2])
                rec_i32 = self.new_register()
                self.emit(f'{rec_i32} = call i32 @dv_to_bool(ptr {rec_slot})')
                rec_i64_reg = self.new_register()
                self.emit(f'{rec_i64_reg} = sext i32 {rec_i32} to i64')
                rec_i64 = rec_i64_reg
            res_slot = self._new_dv_slot()
            self.emit(f'call void @dv_find_dir_list(ptr {res_slot}, ptr {path_ptr}, {pat_arg}, i64 {rec_i64})')
            return self._load_dv(res_slot), 'dv'

        if name in ('列出目录', 'list_dir', 'dir_list'):
            if args:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                # R147-A：解引用 REF 实参（字符串字段读取）。
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                return self._call_dv_func('dv_list_dir', f'ptr {path_ptr}'), 'dv'
            return self._call_dv_func('dv_list_new'), 'dv'

        if name in ('环境变量', 'getenv', 'get_env'):
            # R154-A（L-213 根治）：三态分派，向 src 腿 `os.environ.get(name, default)` 对齐。
            #   · key 存在        → 变量值（含合法的空串值）
            #   · key 缺 + 1 参   → null
            #   · key 缺 + 2 参   → 实参默认值（R154 前被静默丢弃：C 侧只收了 args[0]）
            # 判据是 dv_getenv 的 **返回指针是否为 null**，不是返回串是否为空——
            # `""` 是合法环境变量值（`export X=`），用串内容判断会把“空值变量”
            # 误判成“缺失”（见 runtime_typed.c:dv_getenv 的注记）。故显式 br 分流。
            if args:
                a0 = self._deref_value(args[0])
                name_ptr = self.new_register()
                # R147-A：解引用 REF 实参（字符串字段读取）。
                self.emit(f'{name_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                out = self.new_register()
                self.emit(f'{out} = call ptr @dv_getenv(ptr {name_ptr})')
                got = self.new_register()
                self.emit(f'{got} = icmp ne ptr {out}, null')

                hit_lab = self.new_label('env_hit')
                miss_lab = self.new_label('env_miss')
                end_lab = self.new_label('env_end')
                result_slot = self._new_dv_slot()
                self.emit(f'br i1 {got}, label %{hit_lab}, label %{miss_lab}')

                # 命中分支：变量值（空串也走这里——它与“缺失”是两种状态）。
                self.emit(f'{hit_lab}:')
                self.emit(f'call void @dv_str(ptr {result_slot}, ptr {out})')
                self.emit(f'br label %{end_lab}')

                # 缺失分支：有默认值就用默认值（R154 新补的 arity），否则 null。
                self.emit(f'{miss_lab}:')
                if len(args) >= 2:
                    self.emit(f'store {LIGHTVALUE_STRUCT} '
                              f'{self._deref_value(args[1])}, ptr {result_slot}')
                else:
                    self.emit(f'call void @dv_null(ptr {result_slot})')
                self.emit(f'br label %{end_lab}')

                self.emit(f'{end_lab}:')
                return self._load_dv(result_slot), 'dv'
            # 0 参维持 R154 前原状（空串），**不与 src 腿对齐**：src 腿此处会
            # TypeError（缺必填实参），原生腿选择“不崩”而非“同崩”，属已登记
            # 边界（A 线交付报告“新发现/边界”节）。改成 null 会让既有 0 参调用
            # 从“空串”静默变“null”，是另一处口径漂移，不在 L-213 范围内。
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('设置环境变量', 'setenv', 'set_env'):
            if len(args) >= 2:
                a0 = self._deref_value(args[0])
                name_ptr = self.new_register()
                # R147-A：解引用 REF 实参（名 + 值均为字符串字段读取）。
                self.emit(f'{name_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                a1 = self._deref_value(args[1])
                val_ptr = self.new_register()
                self.emit(f'{val_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 3')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_setenv(ptr {name_ptr}, ptr {val_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('0'), 'dv'

        # T-1034：os.replace 原生内建（stdlib/os.light 的 replace 转发这里）。
        # 语义对齐 Python os.replace：目标存在则原子覆盖；失败抛 IOException
        # （`尝试/捕获 异常 e` 可接住 —— lightharness/会话存储.light 的退避重试
        # 依赖「失败抛异常」这一条）。不复用 dv_rename_file：Windows 的 CRT
        # rename() 目标存在会失败，原子覆盖语义必须走 MoveFileExA
        # (MOVEFILE_REPLACE_EXISTING)，见 runtime_typed.c:dv_replace_file。
        if name in ('替换文件', 'replace_file', 'os_replace'):
            if len(args) >= 2:
                a0 = self._deref_value(args[0])
                src_ptr = self.new_register()
                # R147-A：解引用 REF 实参（字符串字段读取）。
                self.emit(f'{src_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                a1 = self._deref_value(args[1])
                dst_ptr = self.new_register()
                self.emit(f'{dst_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 3')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_replace_file(ptr {src_ptr}, ptr {dst_ptr})')
                failed = self.new_register()
                self.emit(f'{failed} = icmp ne i32 {ret}, 0')
                fail_lab = self.new_label('replace_fail')
                end_lab = self.new_label('replace_end')
                self.emit(f'br i1 {failed}, label %{fail_lab}, label %{end_lab}')
                self.emit(f'{fail_lab}:')
                exc_slot = self._new_dv_slot()
                class_const = self.gen_string_constant('IOException')
                msg_const = self.gen_string_constant('无法替换文件：os.replace 失败')
                self.emit(f'call void @dv_create_exception_with_cause(ptr {exc_slot}, ptr {class_const}, ptr {msg_const}, ptr null)')
                self.emit(f'call void @dv_throw_exception(ptr {exc_slot})')
                self.emit(f'br label %{end_lab}')
                self.emit(f'{end_lab}:')
            return self._create_null_dv(), 'dv'

        # T-1105：原子替换（os.replace 语义）。与 Python 腿 stdlib/builtins.py
        # 的 `原子替换(源, 目标)` 对齐：目标已存在时原子覆盖、源不存在/父目录
        # 不存在时抛异常（不静默假成功）。底层复用 dv_replace_file（Windows
        # UTF-8→UTF-16 后 MoveFileExW(..., MOVEFILE_REPLACE_EXISTING)，支持中文
        # 路径；POSIX rename），不做「先删目标再改名」的非原子两段式。
        if name in ('原子替换', 'atomic_replace'):
            if len(args) >= 2:
                a0 = self._deref_value(args[0])
                src_ptr = self.new_register()
                # R147-A：解引用 REF 实参（字符串字段读取）。
                self.emit(f'{src_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                a1 = self._deref_value(args[1])
                dst_ptr = self.new_register()
                self.emit(f'{dst_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 3')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_replace_file(ptr {src_ptr}, ptr {dst_ptr})')
                failed = self.new_register()
                self.emit(f'{failed} = icmp ne i32 {ret}, 0')
                fail_lab = self.new_label('atomic_replace_fail')
                end_lab = self.new_label('atomic_replace_end')
                self.emit(f'br i1 {failed}, label %{fail_lab}, label %{end_lab}')
                self.emit(f'{fail_lab}:')
                exc_slot = self._new_dv_slot()
                class_const = self.gen_string_constant('IOException')
                msg_const = self.gen_string_constant('无法原子替换：os.replace 失败')
                self.emit(f'call void @dv_create_exception_with_cause(ptr {exc_slot}, ptr {class_const}, ptr {msg_const}, ptr null)')
                self.emit(f'call void @dv_throw_exception(ptr {exc_slot})')
                self.emit(f'br label %{end_lab}')
                self.emit(f'{end_lab}:')
            return self._create_null_dv(), 'dv'

        # T-1034：当前进程号原生内建（stdlib/os.light 的 getpid 转发这里）。
        # 返回 i64 正整数（POSIX getpid / Windows _getpid），对齐 Python os.getpid。
        if name in ('进程号', 'getpid', 'get_pid'):
            pid = self.new_register()
            self.emit(f'{pid} = call i64 @dv_getpid()')
            return self._create_int_dv(pid), 'dv'

        if name in ('当前目录', 'getcwd', 'cwd'):
            out = self.new_register()
            self.emit(f'{out} = call ptr @dv_getcwd()')
            return self._create_str_dv(out), 'dv'

        if name in ('切换目录', 'chdir', 'cd'):
            if args:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                # R147-A：解引用 REF 实参（字符串字段读取）。
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_chdir(ptr {path_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('0'), 'dv'

        # R148-A：JSON 内部级联解耦——C 层 JSON 原语（对齐 stdlib/JSON核心.light）。
        # 此前原生腿不认识 builtins.py:452/462/468 的 解析JSON/序列化JSON/美化JSON，
        # 光明代码调用直接报「未定义的段落：解析JSON」。现注册三个内置，直接走 C 层
        # dv_json_parse / dv_json_serialize / dv_json_serialize_pretty，解开
        # builtins.py → import JSON → JSON.light → JSON核心.light 的 Python import 级联。
        # 语义：解析严格 JSON（失败抛 运行时错误）；序列化 ensure_ascii=False 保中文原样；
        # 美化JSON = 缩进 2（对齐 JSON核心.light 美化JSON 的 序列化缩进(值, 2)）。
        if name in ('解析JSON', 'json_loads', 'parse_json'):
            if args:
                return self._call_dv_func('dv_json_parse', args[0]), 'dv'
            return self._call_dv_func('dv_json_parse', 'ptr null'), 'dv'

        if name in ('序列化JSON', 'json_dumps', 'serialize_json'):
            if args:
                return self._call_dv_func('dv_json_serialize', args[0]), 'dv'
            return self._create_str_dv(self.gen_string_constant('null')), 'dv'

        if name in ('美化JSON', 'json_dumps_pretty', 'pretty_json'):
            if args:
                return self._call_dv_func('dv_json_serialize_pretty', args[0], 'i64 2'), 'dv'
            return self._create_str_dv(self.gen_string_constant('null')), 'dv'

        # R147-A：文件系统 16 段地板原语（对齐 src 腿 builtin_map + builtins.py）。
        # 文件状态：stat() → dict（键名 = os.stat_result 字段 st_size/st_mtime/…），
        # 失败返回 null（对齐 builtins.py:文件状态 的 None 语义）。.light 门面以
        # `状态.st_mtime` 属性访问（L-203：dict 属性访问走 dv_property_get）。
        if name in ('文件状态', 'file_stat', 'stat_file'):
            if args:
                return self._call_dv_func('dv_file_stat', args[0]), 'dv'
            return self._call_dv_func('dv_file_stat', 'ptr null'), 'dv'

        # R149-A：文件系统平台原语第一批。此前原生腿无对应地板原语，光明代码调用
        # 直接报「未定义的段落：X」。语义对齐 stdlib/文件系统.py：
        #   是否可执行 = os.access(path, os.X_OK)（X_OK=1）
        #   设置权限   = os.chmod(path, mode)
        #   创建符号链接 = os.symlink(target, linkpath)
        #   读取符号链接 = os.readlink(path)（非链接/失败 → null）
        #   磁盘用量   = os.statvfs(path) → dict(总数/可用/已用/剩余/使用情况)
        # Windows 边界（登记 R150）：symlink/readlink/statvfs 无等价 → false/null；
        # 是否可执行 在 Windows 退化为存在性（无执行位概念），与 CPython 一致。
        if name in ('是否可执行', 'is_executable', 'can_execute'):
            if args:
                return self._call_dv_func('dv_fs_access', self._deref_value(args[0]), 'i64 1'), 'dv'
            return self._create_bool_dv('0'), 'dv'

        if name in ('设置权限', 'chmod', 'set_permissions'):
            if len(args) >= 2:
                a1 = self._deref_value(args[1])
                mode_i64 = self.new_register()
                self.emit(f'{mode_i64} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 1')
                return self._call_dv_func('dv_fs_chmod', self._deref_value(args[0]), f'i64 {mode_i64}'), 'dv'
            return self._create_bool_dv('0'), 'dv'

        if name in ('创建符号链接', 'symlink', 'create_symlink'):
            if len(args) >= 2:
                return self._call_dv_func('dv_fs_symlink', self._deref_value(args[0]),
                                          self._deref_value(args[1])), 'dv'
            return self._create_bool_dv('0'), 'dv'

        if name in ('读取符号链接', 'readlink', 'read_symlink'):
            if args:
                return self._call_dv_func('dv_fs_readlink', self._deref_value(args[0])), 'dv'
            return self._create_str_dv(self.gen_string_constant('')), 'dv'

        if name in ('磁盘用量', 'disk_usage', 'statvfs'):
            if args:
                return self._call_dv_func('dv_fs_statvfs', self._deref_value(args[0])), 'dv'
            return self._call_dv_func('dv_fs_statvfs', 'ptr null'), 'dv'

        # R150-A：文件建议锁。文件锁定(路径, 共享) / 文件解锁(路径)。
        # 语义严格对齐 .py —— 不存在的路径会被 O_CREAT 建出来；
        # 重复锁定复用既有 fd；解锁未登记路径返回假（重复解锁为假）。
        if name in ('文件锁定', 'lock_file', 'flock'):
            if args:
                if len(args) >= 2:
                    a1 = self._deref_value(args[1])
                    share_i64 = self.new_register()
                    self.emit(f'{share_i64} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 1')
                    return self._call_dv_func('dv_fs_lock', self._deref_value(args[0]),
                                              f'i64 {share_i64}'), 'dv'
                return self._call_dv_func('dv_fs_lock', self._deref_value(args[0]), 'i64 0'), 'dv'
            return self._create_bool_dv('0'), 'dv'

        if name in ('文件解锁', 'unlock_file'):
            if args:
                return self._call_dv_func('dv_fs_unlock', self._deref_value(args[0])), 'dv'
            return self._create_bool_dv('0'), 'dv'

        # R151-C：设置文件所有者(路径, uid, gid)。对齐 stdlib/文件系统.py:708。
        # Windows 抛 NotImplementedError，POSIX 走 chown(2)；uid/gid 缺省 -1=不修改该 ID。
        if name in ('设置文件所有者', 'chown'):
            if len(args) >= 3:
                uid_v = self._deref_value(args[1])
                gid_v = self._deref_value(args[2])
                uid_i64 = self.new_register()
                gid_i64 = self.new_register()
                self.emit(f'{uid_i64} = extractvalue {LIGHTVALUE_STRUCT} {uid_v}, 1')
                self.emit(f'{gid_i64} = extractvalue {LIGHTVALUE_STRUCT} {gid_v}, 1')
                return self._call_dv_func('dv_fs_chown', self._deref_value(args[0]),
                                          f'i64 {uid_i64}', f'i64 {gid_i64}'), 'dv'
            if len(args) == 2:
                uid_v = self._deref_value(args[1])
                uid_i64 = self.new_register()
                self.emit(f'{uid_i64} = extractvalue {LIGHTVALUE_STRUCT} {uid_v}, 1')
                return self._call_dv_func('dv_fs_chown', self._deref_value(args[0]),
                                          f'i64 {uid_i64}', 'i64 -1'), 'dv'
            return self._create_bool_dv('0'), 'dv'

        # R151-D1：线程原语 + 目录监控（对齐 stdlib/文件系统.py 参考语义）。
        # 线程原语：
        #   文件监控线程(段函数值, 实参列表) → 句柄(int)；失败 -1。
        #   等待线程(句柄) → 段返回值（监控线程返回空）。
        #   停止线程(句柄) → bool（未知/已停返回假，成功置标志返回真）。
        # 目录监控：
        #   目录监控(目录路径, 回调函数, 模式='*', 轮询间隔=1.0) → 监控器 ID 字符串。
        #   停止目录监控(监控器ID) → bool。
        #   停止所有监控() → int（被停止的监控器数量）。
        if name in ('文件监控线程', 'thread_spawn', 'spawn_thread'):
            if len(args) >= 2:
                fn_v = self._deref_value(args[0])
                args_v = self._deref_value(args[1])
                # 统一走 _call_dv_func：它把 LightValue 实参存进槽位再传 ptr，
                # 返回 result 槽里的整数句柄（idx 或 -1）。手写 call ptr @f(ptr %struct)
                # 会把结构体寄存器当指针用，clang -x ir 直接判类型不符（R151-D1 实测）。
                return self._call_dv_func('dv_thread_spawn', fn_v, args_v), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('等待线程', 'thread_join', 'join_thread'):
            if args:
                h_v = self._deref_value(args[0])
                h_i64 = self._extract_i64(h_v)
                return self._call_dv_func('dv_thread_join', f'i64 {h_i64}'), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('停止线程', 'thread_stop', 'stop_thread'):
            if args:
                h_v = self._deref_value(args[0])
                h_i64 = self._extract_i64(h_v)
                return self._call_dv_func('dv_thread_stop', f'i64 {h_i64}'), 'dv'
            return self._create_bool_dv('0'), 'dv'

        if name in ('目录监控', 'watch_dir', 'fs_watch'):
            if len(args) >= 2:
                dir_v = self._deref_value(args[0])
                cb_v = self._deref_value(args[1])
                pat_v = self._deref_value(args[2]) if len(args) > 2 and args[2] else 'ptr null'
                if len(args) > 3 and args[3]:
                    int_v = self._deref_value(args[3])
                    int_reg = self._extract_f64(int_v)
                    return self._call_dv_func('dv_fs_watch_start', dir_v, cb_v, pat_v, f'double {int_reg}'), 'dv'
                return self._call_dv_func('dv_fs_watch_start', dir_v, cb_v, pat_v, 'double 1.0'), 'dv'
            return self._create_str_dv(self.gen_string_constant('')), 'dv'

        if name in ('停止目录监控', 'unwatch_dir', 'fs_unwatch'):
            if args:
                id_v = self._deref_value(args[0])
                return self._call_dv_func('dv_fs_watch_stop', id_v), 'dv'
            return self._create_bool_dv('0'), 'dv'

        if name in ('停止所有监控', 'stop_all_watches', 'fs_unwatch_all'):
            return self._call_dv_func('dv_fs_watch_stop_all'), 'dv'

        # R151-D2：归档/解压（store 模式 zip + 未压缩 tar，对齐 stdlib/文件系统.py 参考语义）。
        # 归档(源路径, 目标路径=None, 格式='zip') → 目标路径字符串（空串=失败）。
        # 解压(归档路径, 目标目录=None, 格式=None) → void。
        if name in ('归档', 'archive', 'make_archive'):
            src_v = self._deref_value(args[0]) if len(args) > 0 and args[0] else 'ptr null'
            dst_v = self._deref_value(args[1]) if len(args) > 1 and args[1] else 'ptr null'
            fmt_v = self._deref_value(args[2]) if len(args) > 2 and args[2] else 'ptr null'
            return self._call_dv_func('dv_archive_create', src_v, dst_v, fmt_v), 'dv'

        if name in ('解压', 'extract', 'unpack_archive'):
            arc_v = self._deref_value(args[0]) if len(args) > 0 and args[0] else 'ptr null'
            dst_v = self._deref_value(args[1]) if len(args) > 1 and args[1] else 'ptr null'
            fmt_v = self._deref_value(args[2]) if len(args) > 2 and args[2] else 'ptr null'
            return self._call_dv_func('dv_archive_extract', arc_v, dst_v, fmt_v), 'dv'

        # R151-D3：统计族（对齐 stdlib/数学.py 中位数/方差/均值等高阶函数）。
        # 输入为列表，输出为 double。
        if name in ('求和', 'sum', '统计求和'):
            if args:
                return self._call_dv_func('dv_stat_sum', self._deref_value(args[0])), 'dv'
            return self._create_float_dv(self.gen_string_constant('0.0')), 'dv'

        if name in ('均值', 'mean', '统计均值'):
            if args:
                return self._call_dv_func('dv_stat_mean', self._deref_value(args[0])), 'dv'
            return self._create_float_dv(self.gen_string_constant('0.0')), 'dv'

        if name in ('方差', 'var', '统计方差'):
            if args:
                return self._call_dv_func('dv_stat_var', self._deref_value(args[0])), 'dv'
            return self._create_float_dv(self.gen_string_constant('0.0')), 'dv'

        if name in ('标准差', 'std', '统计标准差'):
            if args:
                return self._call_dv_func('dv_stat_std', self._deref_value(args[0])), 'dv'
            return self._create_float_dv(self.gen_string_constant('0.0')), 'dv'

        if name in ('最小值', 'min', '统计最小'):
            if args:
                return self._call_dv_func('dv_stat_min', self._deref_value(args[0])), 'dv'
            return self._create_float_dv(self.gen_string_constant('0.0')), 'dv'

        if name in ('最大值', 'max', '统计最大'):
            if args:
                return self._call_dv_func('dv_stat_max', self._deref_value(args[0])), 'dv'
            return self._create_float_dv(self.gen_string_constant('0.0')), 'dv'

        if name in ('中位数', 'median', '统计中位数'):
            if args:
                return self._call_dv_func('dv_stat_median', self._deref_value(args[0])), 'dv'
            return self._create_float_dv(self.gen_string_constant('0.0')), 'dv'

        # R151-D3：XML 解析/生成（最小子集，对齐 JSON转XML 等函数）。
        if name in ('XML解析', 'xml_parse', 'parse_xml'):
            if args:
                return self._call_dv_func('dv_xml_parse', self._deref_value(args[0])), 'dv'
            return self._create_str_dv(self.gen_string_constant('')), 'dv'

        if name in ('XML生成', 'xml_emit', 'emit_xml'):
            if args:
                return self._call_dv_func('dv_xml_emit', self._deref_value(args[0])), 'dv'
            return self._create_str_dv(self.gen_string_constant('')), 'dv'

        # R151-D3：高精度 Decimal（字符串级算术，对齐 stdlib/数学.py Decimal 族）。
        if name in ('十进制加', 'decimal_add', '十进制加法'):
            if len(args) >= 2:
                return self._call_dv_func('dv_decimal_add',
                                          self._deref_value(args[0]),
                                          self._deref_value(args[1])), 'dv'
            return self._create_str_dv(self.gen_string_constant('0')), 'dv'

        if name in ('十进制减', 'decimal_sub', '十进制减法'):
            if len(args) >= 2:
                return self._call_dv_func('dv_decimal_sub',
                                          self._deref_value(args[0]),
                                          self._deref_value(args[1])), 'dv'
            return self._create_str_dv(self.gen_string_constant('0')), 'dv'

        if name in ('十进制乘', 'decimal_mul', '十进制乘法'):
            if len(args) >= 2:
                return self._call_dv_func('dv_decimal_mul',
                                          self._deref_value(args[0]),
                                          self._deref_value(args[1])), 'dv'
            return self._create_str_dv(self.gen_string_constant('0')), 'dv'

        if name in ('十进制除', 'decimal_div', '十进制除法'):
            if len(args) >= 2:
                return self._call_dv_func('dv_decimal_div',
                                          self._deref_value(args[0]),
                                          self._deref_value(args[1])), 'dv'
            return self._create_str_dv(self.gen_string_constant('0')), 'dv'

        if name in ('十进制比较', 'decimal_compare', '十进制比较'):
            if len(args) >= 2:
                # dv_decimal_compare 是 void f(LightValue* result, a, b)（runtime_typed.c:9017），
                # 结果经 dv_int 写进 result 槽位；必须走 _call_dv_func 把实参存槽传 ptr，
                # 手写 call 传 struct 寄存器会被 clang -x ir 拒（%21 类型不符）。
                return self._call_dv_func('dv_decimal_compare',
                                          self._deref_value(args[0]),
                                          self._deref_value(args[1])), 'dv'
            return self._create_int_dv('0'), 'dv'

        # 真实路径：os.path.realpath（解析符号链接 + 规范化；POSIX realpath，
        # 失败回退 cwd+normpath；Windows GetFullPathNameA，不解析 symlink 为已知边界）。
        if name in ('真实路径', 'realpath', 'real_path'):
            if args:
                # R147-A：解引用 REF 实参（dv_realpath 读取字符串字段）。
                return self._call_dv_func('dv_realpath', self._deref_value(args[0])), 'dv'
            return self._create_str_dv(self.gen_string_constant('')), 'dv'

        # 读二进制文件：全文 → 整数列表（bytes=int list 口径，同 dv_random_bytes；
        # 原生腿无 bytes 类型，返回形态与 src 腿 bytes 的差异为既有表示边界）。
        if name in ('读二进制文件', 'read_bytes', 'read_binary'):
            if args:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                # R147-A：解引用 REF 实参（字符串字段读取）。
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                return self._call_dv_func('dv_read_bytes', f'ptr {path_ptr}'), 'dv'
            return self._call_dv_func('dv_list_new'), 'dv'

        # 写入二进制文件：data 为整数列表（逐字节）或字符串（UTF-8 字节）；
        # 自动建父目录（对齐 builtins.py:写入二进制文件）；返回写入字节数。
        if name in ('写入二进制文件', 'write_bytes', 'write_binary'):
            if len(args) >= 2:
                a0 = self._deref_value(args[0])
                path_ptr = self.new_register()
                # R147-A：解引用 REF 实参（路径为字符串字段读取；data 经 _store_dv 透传）。
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                data_slot = self._store_dv(args[1])
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_write_bytes(ptr {path_ptr}, ptr {data_slot})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('0'), 'dv'

        # 环境枚举：[[名, 值], ...]（R131 os 族漏登收口；对齐 builtins.py:环境枚举）。
        if name in ('环境枚举', 'env_list', 'environ'):
            return self._call_dv_func('dv_env_list'), 'dv'

        if name in ('执行命令', 'system', 'exec'):
            if args:
                a0 = self._deref_value(args[0])
                cmd_ptr = self.new_register()
                # R147-A：解引用 REF 实参（字符串字段读取）。
                self.emit(f'{cmd_ptr} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 3')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_system(ptr {cmd_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('0'), 'dv'

        # ---- T-1054：原生进程 / 管道 / 流句柄 ----
        # 约定（语言层）：argv 为字符串列表；模式 1=PIPE、2=STDOUT（stderr 合流）；
        # 其它可选参数用 空/null 表示沿用 OS 默认。句柄是原生不透明值，
        # 用 进程流/流读/流写 等内建取用，绝不伪造 pid/退出码。
        def _dv_i64_reg(reg: str) -> str:
            r = self._deref_value(reg)
            out = self.new_register()
            self.emit(f'{out} = extractvalue {LIGHTVALUE_STRUCT} {r}, 1')
            return out

        if name in ('启动进程', 'process_spawn', 'spawn_process'):
            if args:
                extras = [args[i] if len(args) > i else self._create_null_dv()
                          for i in range(1, 7)]
                return self._call_dv_func('dv_process_spawn', args[0], *extras), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('进程流', 'process_stream'):
            if len(args) >= 2:
                idx = _dv_i64_reg(args[1])
                return self._call_dv_func('dv_process_stream', args[0], f'i64 {idx}'), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('进程标识', 'process_pid'):
            if args:
                return self._call_dv_func('dv_process_pid', args[0]), 'dv'
            return self._create_int_dv('-1'), 'dv'

        # 注意：不要用「进程等待」——词法器会把「等待」当异步关键字切开。
        if name in ('进程等候', 'process_wait'):
            if args:
                timeout = args[1] if len(args) > 1 else self._create_null_dv()
                return self._call_dv_func('dv_process_wait', args[0], timeout), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('进程轮询', 'process_poll'):
            if args:
                return self._call_dv_func('dv_process_poll', args[0]), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('进程终止', 'process_terminate', 'process_kill'):
            if args:
                return self._call_dv_func('dv_process_terminate', args[0]), 'dv'
            return self._create_bool_dv('false'), 'dv'

        if name in ('创建管道', 'pipe_create'):
            return self._call_dv_func('dv_pipe_create'), 'dv'

        if name in ('流写入', 'stream_write'):
            if len(args) >= 2:
                return self._call_dv_func('dv_stream_write', args[0], args[1]), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('流读取', 'stream_read'):
            if args:
                count = args[1] if len(args) > 1 else self._create_null_dv()
                return self._call_dv_func('dv_stream_read', args[0], count), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('流读一行', 'stream_readline'):
            if args:
                return self._call_dv_func('dv_stream_readline', args[0]), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('流关闭', 'stream_close'):
            if args:
                return self._call_dv_func('dv_stream_close', args[0]), 'dv'
            return self._create_bool_dv('false'), 'dv'

        if name in ('流刷新', 'stream_flush'):
            if args:
                return self._call_dv_func('dv_stream_flush', args[0]), 'dv'
            return self._create_bool_dv('false'), 'dv'

        if name in ('流已结束', 'stream_eof'):
            if args:
                return self._call_dv_func('dv_stream_eof', args[0]), 'dv'
            return self._create_bool_dv('false'), 'dv'

        if name in ('退出程序', '退出', 'exit'):
            if args:
                # R147-A：解引用 REF 实参（整数字段读取）。
                a0 = self._deref_value(args[0])
                code_i64 = self.new_register()
                self.emit(f'{code_i64} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 1')
                code_i32 = self.new_register()
                self.emit(f'{code_i32} = trunc i64 {code_i64} to i32')
                self.emit(f'call void @dv_exit(i32 {code_i32})')
            else:
                self.emit(f'call void @dv_exit(i32 0)')
            return self._create_int_dv('0'), 'dv'

        # L-262：`用户参数` 是 `参数列表()` 的显式别名（LH-05 的口径名）。
        # 原生腿此前只登记了 `参数列表`/`argv`/`args`，`用户参数()` 在原生腿是
        # 「未定义名」—— 同一条源码、换后端就 NameError。两者必须同源：
        # 都走 dv_get_args（已跳过 argv[0]），不含程序名。
        if name in ('参数列表', 'argv', 'args', '用户参数'):
            return self._call_dv_func('dv_get_args'), 'dv'

        if name in ('整数', 'int', '转整数', 'to_int'):
            if not args:
                return self._create_int_dv('0'), 'dv'
            # R147-A：先解引用 REF 实参（字典/列表索引取值返回 REF，直接读 int
            # 字段会误读垃圾 → 整数(REF)=0）。dv_deref_value 对非 REF 幂等。
            a0 = self._deref_value(args[0])
            # R12A（R11B-2）：runtime dv_to_int 对 bool（type 5）落默认分支
            # 返回 0，「整数(真)」得 0，与 Python int(True)=1 不符。参数 AST
            # 静态类型为 BOOL（真/假 字面量、比较、非 表达式等）时直接从
            # 布尔字段（field 4）零扩展成 i64。类型未知的操作数仍走
            # dv_to_int（bool→int 的运行时映射归 T7）。
            if (arg_asts and self._enable_type_opt
                    and self._infer_expr_type(arg_asts[0]) == 'BOOL'):
                b32 = self.new_register()
                self.emit(f'{b32} = extractvalue {LIGHTVALUE_STRUCT} {a0}, 4')
                wide = self.new_register()
                self.emit(f'{wide} = zext i32 {b32} to i64')
                return self._create_int_dv_fast(wide), 'dv'
            return self._call_dv_func('dv_to_int', a0), 'dv'

        if name in ('浮点数', 'float', '转浮点', 'to_float'):
            if not args:
                return self._call_dv_func('dv_float', 'double 0.0'), 'dv'
            # R147-A：解引用 REF 实参（浮点字段读取同理）。
            return self._call_dv_func('dv_to_float', self._deref_value(args[0])), 'dv'

        if name in ('长度', '长', 'len', '列表长度', '字符串长度'):
            if not args:
                return self._create_int_dv('0'), 'dv'
            slot = self._store_dv(args[0])
            i64_val = self.new_register()
            self.emit(f'{i64_val} = call i64 @dv_len(ptr {slot})')
            return self._create_int_dv(i64_val), 'dv'

        if name in ('码位', 'ord'):
            # 取字符串首字符的码点（等价 Python ord）
            if not args:
                return self._create_int_dv('0'), 'dv'
            # R147-A：解引用 REF 实参。
            return self._call_dv_func('dv_ord', self._deref_value(args[0])), 'dv'

        if name in ('字符自码位', 'chr'):
            # 码点 -> UTF-8 字符串（等价 Python chr）
            if not args:
                return self._create_str_dv(self.gen_string_constant("")), 'dv'
            # R147-A：解引用 REF 实参。
            return self._call_dv_func('dv_chr', self._deref_value(args[0])), 'dv'

        if name in ('十六进制', 'hex'):
            # 码点 -> 大写十六进制字符串，无 0x 前缀（等价 format(n,'X')）
            if not args:
                return self._create_str_dv(self.gen_string_constant("")), 'dv'
            # R147-A：解引用 REF 实参。
            return self._call_dv_func('dv_hex', self._deref_value(args[0])), 'dv'

        if name in ('新建', '新建列表', 'new_list', '列表创建'):
            return self._call_dv_func('dv_list_new'), 'dv'

        if name in ('列', 'list', '列表'):
            # C3-1：`列(1, 2, 3)` 构造带元素的列表（走漏到链尾兜底前就该支持的
            # 常规形态）。无参数时等价于空列表。
            return self._gen_typed_list_from_args(args), 'dv'

        if name in ('追加', 'append', '列表追加'):
            if len(args) >= 2:
                slot0 = self._store_dv(args[0])
                slot1 = self._store_dv(args[1])
                self.emit(f'call void @dv_list_append(ptr {slot0}, ptr {slot0}, ptr {slot1})')
                result = self._load_dv(slot0)
                return result, 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('包含', 'contains', '列表包含'):
            if len(args) >= 2:
                slot0 = self._store_dv(args[0])
                slot1 = self._store_dv(args[1])
                i64_val = self.new_register()
                self.emit(f'{i64_val} = call i64 @dv_list_contains(ptr {slot0}, ptr {slot1})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i64 {i64_val}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        if name in ('插入', 'insert', 'list_insert', '列表插入'):
            if len(args) >= 3:
                # R147-A：下标为标量字段读取 → 解引用 REF 实参（接收者 args[0] 是
                # 列表、dv_list_insert 就地插入，不可解引用；元素 args[2] 解引用
                # 以免把 REF 当真实值存入列表）。
                a1 = self._deref_value(args[1])
                idx_i64 = self.new_register()
                self.emit(f'{idx_i64} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 1')
                return self._call_dv_func('dv_list_insert', args[0], f'i64 {idx_i64}', self._deref_value(args[2])), 'dv'
            return self._call_dv_func('dv_list_new'), 'dv'

        if name in ('列表弹出', 'list_pop', '弹栈'):
            # L-077：`.弹栈()` = 栈语义弹出，**返回被弹的值**（与解释器
            # list.pop 对齐）；调用点对接收者做写回。实现：先取末尾/下标元素
            # 作为返回值，再 dv_list_remove 出移除后的新列表并写回接收者。
            # 注：方法形态 `.弹出(i)` / `.pop(i)` 由 _gen_typed_method_call 的
            # L-077 分支处理（L-190 修复点），不落到这里。
            if len(args) >= 1:
                slot0 = self._new_dv_slot()
                self.emit(f'store {LIGHTVALUE_STRUCT} {args[0]}, ptr {slot0}')
                size = self.new_register()
                self.emit(f'{size} = call i64 @dv_len(ptr {slot0})')
                last = self.new_register()
                self.emit(f'{last} = sub i64 {size}, 1')
                if len(args) >= 2:
                    idx_i64 = self.new_register()
                    self.emit(f'{idx_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                    val_slot = self._new_dv_slot()
                    self.emit(f'call void @dv_list_get(ptr {val_slot}, ptr {slot0}, i64 {idx_i64})')
                    self._call_dv_func('dv_list_remove', args[0], f'i64 {idx_i64}')
                    return self._load_dv(val_slot), 'dv'
                val_slot = self._new_dv_slot()
                self.emit(f'call void @dv_list_get(ptr {val_slot}, ptr {slot0}, i64 {last})')
                self._call_dv_func('dv_list_remove', args[0], f'i64 {last}')
                return self._load_dv(val_slot), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('删除', 'remove', 'list_remove', '移除'):
            # L-077：`.移除(值)` 按值删（删第一个匹配）——与解释器 list.remove 对齐：
            # 先 dv_list_index_of 找下标；未找到（-1）时 dv_list_remove 内部
            # `index < 0` 分支会 dv_clone 原列表原样返回，语义安全。
            if len(args) >= 2:
                slot0 = self._new_dv_slot()
                self.emit(f'store {LIGHTVALUE_STRUCT} {args[0]}, ptr {slot0}')
                slot1 = self._new_dv_slot()
                self.emit(f'store {LIGHTVALUE_STRUCT} {args[1]}, ptr {slot1}')
                idx = self.new_register()
                self.emit(f'{idx} = call i64 @dv_list_index_of(ptr {slot0}, ptr {slot1})')
                return self._call_dv_func('dv_list_remove', args[0], f'i64 {idx}'), 'dv'
            return self._call_dv_func('dv_list_new'), 'dv'

        if name in ('设置', 'set', 'list_set'):
            if len(args) >= 3:
                idx_i64 = self.new_register()
                self.emit(f'{idx_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                return self._call_dv_func('dv_list_set', args[0], f'i64 {idx_i64}', args[2]), 'dv'
            return self._call_dv_func('dv_list_new'), 'dv'

        if name in ('索引查找', 'index_of', 'list_index'):
            if len(args) >= 2:
                slot0 = self._new_dv_slot()
                self.emit(f'store {LIGHTVALUE_STRUCT} {args[0]}, ptr {slot0}')
                slot1 = self._new_dv_slot()
                self.emit(f'store {LIGHTVALUE_STRUCT} {args[1]}, ptr {slot1}')
                idx = self.new_register()
                self.emit(f'{idx} = call i64 @dv_list_index_of(ptr {slot0}, ptr {slot1})')
                return self._create_int_dv(idx), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('包含', 'contains', 'list_contains'):
            if len(args) >= 2:
                slot0 = self._new_dv_slot()
                self.emit(f'store {LIGHTVALUE_STRUCT} {args[0]}, ptr {slot0}')
                slot1 = self._new_dv_slot()
                self.emit(f'store {LIGHTVALUE_STRUCT} {args[1]}, ptr {slot1}')
                val = self.new_register()
                self.emit(f'{val} = call i64 @dv_list_contains(ptr {slot0}, ptr {slot1})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i64 {val}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        if name in ('反转', 'reverse', 'list_reverse'):
            if args:
                return self._call_dv_func('dv_list_reverse', args[0]), 'dv'
            return self._call_dv_func('dv_list_new'), 'dv'

        if name in ('排序', 'sort', 'list_sort', '列表排序'):
            if args:
                return self._call_dv_func('dv_list_sort', args[0]), 'dv'
            return self._call_dv_func('dv_list_new'), 'dv'

        if name in ('列表获取',):
            if len(args) >= 2:
                idx_i64 = self.new_register()
                self.emit(f'{idx_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                return self._call_dv_func('dv_list_get', args[0], f'i64 {idx_i64}'), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('字符串获取',):
            if len(args) >= 2:
                idx_i64 = self.new_register()
                self.emit(f'{idx_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                return self._call_dv_func('dv_str_get', args[0], f'i64 {idx_i64}'), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('获取', 'get'):
            # R12C（R11B-3）：方法形式 `表.获取(键, 默认)` 的接收者是字典
            # （type 7）时走字典路径（含默认值），否则回落字符串/列表索引
            # 路径。运行时类型分派，静态类型未知也不受影响。
            if args:
                obj_slot = self._store_dv(args[0])
                type_reg = self.new_register()
                self.emit(f'{type_reg} = load i32, ptr {obj_slot}')
                is_dict = self.new_register()
                self.emit(f'{is_dict} = icmp eq i32 {type_reg}, 7')
                dict_lab = self.new_label('get_dict')
                idx_lab = self.new_label('get_idx')
                end_lab = self.new_label('get_end')
                res_slot = self._new_dv_slot()
                self.emit(f'br i1 {is_dict}, label %{dict_lab}, label %{idx_lab}')
                self.emit(f'{dict_lab}:')
                if len(args) >= 3:
                    k_slot = self._store_dv(args[1])
                    d_slot = self._store_dv(args[2])
                    self.emit(f'call void @dv_dict_get_def(ptr {res_slot}, ptr {obj_slot}, ptr {k_slot}, ptr {d_slot})')
                elif len(args) == 2:
                    k_slot = self._store_dv(args[1])
                    self.emit(f'call void @dv_dict_get(ptr {res_slot}, ptr {obj_slot}, ptr {k_slot})')
                else:
                    self.emit(f'call void @dv_null(ptr {res_slot})')
                self.emit(f'br label %{end_lab}')
                self.emit(f'{idx_lab}:')
                if len(args) >= 2:
                    idx_i64 = self.new_register()
                    self.emit(f'{idx_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                    self.emit(f'call void @dv_str_get(ptr {res_slot}, ptr {obj_slot}, i64 {idx_i64})')
                else:
                    self.emit(f'call void @dv_null(ptr {res_slot})')
                self.emit(f'br label %{end_lab}')
                self.emit(f'{end_lab}:')
                result = self._load_dv(res_slot)
                return result, 'dv'
        if name in ('获取', 'get', '索引'):
            if len(args) >= 2:
                idx_i64 = self.new_register()
                self.emit(f'{idx_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                obj_slot = self._store_dv(args[0])
                type_reg = self.new_register()
                self.emit(f'{type_reg} = load i32, ptr {obj_slot}')
                is_str = self.new_register()
                self.emit(f'{is_str} = icmp eq i32 {type_reg}, 3')
                then_lab = self.new_label('get_str')
                else_lab = self.new_label('get_list')
                end_lab = self.new_label('get_end')
                result_slot = self._new_dv_slot()
                self.emit(f'br i1 {is_str}, label %{then_lab}, label %{else_lab}')
                self.emit(f'{then_lab}:')
                self.emit(f'call void @dv_str_get(ptr {result_slot}, ptr {obj_slot}, i64 {idx_i64})')
                self.emit(f'br label %{end_lab}')
                self.emit(f'{else_lab}:')
                self.emit(f'call void @dv_list_get(ptr {result_slot}, ptr {obj_slot}, i64 {idx_i64})')
                self.emit(f'br label %{end_lab}')
                self.emit(f'{end_lab}:')
                result = self._load_dv(result_slot)
                return result, 'dv'
            return self._create_int_dv('0'), 'dv'

        # T-1072：取可选(容器, 键[, 默认]) —— 对齐 stdlib/builtins.py:2179：
        #   dict → get(键, 默认)；其它 → getattr(容器, 键, 默认)；异常/取不到回落默认。
        # 原生腿复用运行时新增的 dv_take_optional（运行时按容器类型分派 + 键按类型
        # 严格匹配 + REF 解引用，非 dict 走实例成员查找），缺省 2 参默认值传 NULL
        # 表示 空。值本身为 假/0/空 时原样返回，不替换成默认值。
        if name in ('取可选', 'get_optional', 'take_optional'):
            if len(args) >= 2:
                if len(args) >= 3:
                    return self._call_dv_func('dv_take_optional', args[0], args[1], args[2]), 'dv'
                return self._call_dv_func('dv_take_optional', args[0], args[1], 'ptr null'), 'dv'
            return self._call_dv_func('dv_null'), 'dv'

        # T-1082：深拷贝(原) —— 对齐 stdlib/builtins.py:884（copy.deepcopy），
        # 递归复制所有嵌套 dict/list，结果与原彻底脱钩；标量按值返回。
        # 复用 runtime 的 dv_deep_clone（对 LIST/DICT/STRING/BYTES/FUNCTION 递归深拷）。
        if name in ('深拷贝', 'deep_copy', 'deepcopy', '冻结', 'freeze'):
            if args:
                return self._call_dv_func('dv_deep_copy', args[0]), 'dv'
            return self._call_dv_func('dv_null'), 'dv'

        # T-1082：主目录() —— 对齐 stdlib/内置核心系统.light:10：
        # Windows 取 USERPROFILE（空则 HOME），POSIX 取 HOME。零参。
        if name in ('主目录', 'home_dir', 'home'):
            return self._call_dv_func('dv_home_dir'), 'dv'

        # T-1082：删目录树(路径) —— 对齐 stdlib/builtins.py:2063（shutil.rmtree），
        # 递归删除目录树；不存在/权限失败抛 运行时错误（不静默忽略）。返回 null。
        if name in ('删目录树', 'remove_tree', 'rmtree'):
            if args:
                return self._call_dv_func('dv_remove_tree', args[0]), 'dv'
            return self._call_dv_func('dv_null'), 'dv'

        # T-1082：句柄状态(句柄) —— 对齐 stdlib/builtins.py:1849（os.fstat），
        # 从句柄取 dict（键集与 文件状态/dv_file_stat 一致）；失败/非法句柄返回 null。
        if name in ('句柄状态', 'handle_stat', 'fd_stat', 'fstat'):
            if args:
                return self._call_dv_func('dv_handle_stat', args[0]), 'dv'
            return self._call_dv_func('dv_null'), 'dv'

        # T-1082：排序列表(序列, 反向=False, 键=None) —— 对齐 stdlib/builtins.py:2087
        # （sorted），返回新列表不原地改；第 2 参 反向(bool)，第 3 参 键(段函数值)。
        # runtime dv_sort_list_ex(set, seq, reverse, key)，缺省 reverse=false / key=null。
        if name in ('排序列表', 'sorted_list', 'sorted'):
            if args:
                rev = args[1] if len(args) >= 2 else self._create_bool_dv('0')
                key = args[2] if len(args) >= 3 else self._call_dv_func('dv_null')
                return self._call_dv_func('dv_sort_list_ex', args[0], rev, key), 'dv'
            return self._call_dv_func('dv_list_new'), 'dv'

        # T-1113：repr(x) —— Python repr 口径（字符串带引号/转义、None、True/False、
        # 列表/字典递归）。转译腿直接发 CPython 内建 repr（code_generator 无映射）；
        # lightharness stdlib/代理运行时.light 的错误诊断文案依赖它。
        if name in ('repr', '转表示'):
            if args:
                return self._call_dv_func('dv_repr', args[0]), 'dv'
            return self._create_str_dv(self.gen_string_constant(''))

        if name in ('转文本', 'to_string', '转字符串', '转串', 'str', '文本'):
            if args:
                # L-072 两腿口径：src 腿 `内置核心转换.转字符串` 对 dict/list 走
                # `JSON核心.序列化(值, 0)`（双引号、中文不转义、紧凑），其余走 str()。
                # 原生腿此前用 dv_list_join 拼列表：字符串元素裸奔、null 出「空」、
                # 字典走 repr 口径（单引号）、容器内浮点丢 .0 —— 两腿输出不可逐字对拍。
                # 现改为：容器（list type4 / dict type7）交给运行时 dv_json_serialize_safe
                # （与 序列化JSON 同一套规则，不可 JSON 化的元素回落 dv_to_string，不抛错），
                # 其余仍走 dv_value_to_string（真/假/空/数字/字符串的既有口径）。
                # T-1341：容器/标量分派收口进运行时 dv_tostring_auto。
                # 原先 IR 里发 `load i32 type` + `icmp eq 4` + `icmp eq 7` + `or` + 分支；
                # 在 Apple clang 14（LLVM 14，opaque-pointers）下，SROA/SimplifyCFG/EarlyCSE
                # 链会把对聚合槽 load 出的 type 判定误折成 switch-on-aggregate 并恒走 true
                # 分支（-O1/-O2 下 `转字符串(方法返回字符串)` 被 JSON 序列化带上引号，-O0 正常）。
                # 分派移入 C 运行时后与 clang 版本无关。
                obj_slot = self._store_dv(args[0])
                res_slot = self._new_dv_slot()
                self.emit(f'call void @dv_tostring_auto(ptr {res_slot}, ptr {obj_slot})')
                result = self._load_dv(res_slot)
                return result, 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        # T-1129：仅单实参 `.连接(x)`（接收者+1参数=2）走字符串拼接；双实参
        # `.连接(主机, 端口)`（args=3）等须落回 dv_call_method 调真实对象方法，
        # 与 Python 腿 code_generator.py:4899 的 len(expr.args)==1 收窄口径一致。
        if name == '连接' and len(args) == 2:
            a = args[0]
            b = args[1]
            return self._call_dv_func('dv_concat', a, b), 'dv'

        if name in ('正弦', 'sin'):
            if args:
                return self._call_dv_func('dv_sin', args[0]), 'dv'

        if name in ('对数', 'log', '自然对数'):
            if args:
                return self._call_dv_func('dv_log', args[0]), 'dv'
            return self._call_dv_func('dv_float', 'double 0.0'), 'dv'

        # T7A：解除内联 Taylor workaround，补齐常用对数/对数2/指数的 builtin 路由
        if name in ('常用对数', 'log10'):
            if args:
                return self._call_dv_func('dv_log10', args[0]), 'dv'
            return self._call_dv_func('dv_float', 'double 0.0'), 'dv'

        if name in ('对数2', 'log2'):
            if args:
                return self._call_dv_func('dv_log2', args[0]), 'dv'
            return self._call_dv_func('dv_float', 'double 0.0'), 'dv'

        if name in ('指数', 'exp'):
            if args:
                return self._call_dv_func('dv_exp', args[0]), 'dv'
            return self._call_dv_func('dv_float', 'double 1.0'), 'dv'

        if name in ('余弦', 'cos'):
            if args:
                return self._call_dv_func('dv_cos', args[0]), 'dv'
            return self._call_dv_func('dv_float', 'double 0.0'), 'dv'

        if name in ('平方根', 'sqrt'):
            if args:
                return self._call_dv_func('dv_sqrt', args[0]), 'dv'
            return self._call_dv_func('dv_float', 'double 0.0'), 'dv'

        if name in ('绝对值', 'abs'):
            if args:
                return self._call_dv_func('dv_abs', args[0]), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('幂', 'pow'):
            if len(args) >= 2:
                return self._call_dv_func('dv_pow', args[0], args[1]), 'dv'
            return self._call_dv_func('dv_float', 'double 0.0'), 'dv'

        if name in ('向下取整', 'floor'):
            if args:
                return self._call_dv_func('dv_floor', args[0]), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('向上取整', 'ceil'):
            if args:
                return self._call_dv_func('dv_ceil', args[0]), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('四舍五入', 'round'):
            if args:
                # R147-A：解引用 REF 实参。
                return self._call_dv_func('dv_round', self._deref_value(args[0])), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('取模', 'mod'):
            if len(args) >= 2:
                # R147-A：解引用 REF 实参（dv_mod 读取标量字段）。
                return self._call_dv_func('dv_mod', self._deref_value(args[0]), self._deref_value(args[1])), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('整除', 'div'):
            if len(args) >= 2:
                # R147-A：解引用 REF 实参（dv_div 读取标量字段）。
                return self._call_dv_func('dv_div', self._deref_value(args[0]), self._deref_value(args[1])), 'dv'
            return self._create_int_dv('0'), 'dv'

        # T-1057：截取到末尾(文本, 起始) = 文本[起始:]（对齐 stdlib/builtins.py:740
        # / stdlib/内置核心字符串.light:49）。dv_substr(len<0) 即取到末尾，负起始
        # 按 Python 切片 n+start 归一；与 3 参「截取」分支分开，避免误吃额外实参。
        if name == '截取到末尾':
            if len(args) >= 2:
                start_i64 = self.new_register()
                self.emit(f'{start_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                return self._call_dv_func('dv_substr', args[0], f'i64 {start_i64}', f'i64 -1'), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        # T-1113：`字符串截取` 与 `截取` 同义（转译腿 builtin_map：
        # 字符串截取 -> _light_builtin.截取；lightharness src/遥测.light、重复提醒.light
        # 以裸名调用），补别名到同一分支，避免再报「未定义的段落：字符串截取」。
        if name in ('截取', '字符串截取', 'substr', 'substring'):
            if len(args) >= 3:
                # .light 官方语义：截取(文本, 起始, 结束) = 文本[起始:结束]（end 语义）；
                # dv_substr 签名是 (str, start, len) → 传 end - start，负值 clamp 为 0
                # （与字符串切片 4223-4235 的处理一致；Python s[start:end] 在 start>end 时为空串）。
                a1 = self._deref_value(args[1])
                start_i64 = self.new_register()
                self.emit(f'{start_i64} = extractvalue {LIGHTVALUE_STRUCT} {a1}, 1')
                a2 = self._deref_value(args[2])
                end_i64 = self.new_register()
                self.emit(f'{end_i64} = extractvalue {LIGHTVALUE_STRUCT} {a2}, 1')
                slice_len = self.new_register()
                self.emit(f'{slice_len} = sub i64 {end_i64}, {start_i64}')
                is_neg = self.new_register()
                self.emit(f'{is_neg} = icmp slt i64 {slice_len}, 0')
                safe_len = self.new_register()
                self.emit(f'{safe_len} = select i1 {is_neg}, i64 0, i64 {slice_len}')
                return self._call_dv_func('dv_substr', args[0], f'i64 {start_i64}', f'i64 {safe_len}'), 'dv'
            if len(args) >= 2:
                start_i64 = self.new_register()
                self.emit(f'{start_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                return self._call_dv_func('dv_substr', args[0], f'i64 {start_i64}', f'i64 -1'), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('查找', 'find', 'str_find', '查找子串'):
            if len(args) >= 2:
                slot0 = self._store_dv(args[0])
                slot1 = self._store_dv(args[1])
                i64_val = self.new_register()
                self.emit(f'{i64_val} = call i64 @dv_str_find(ptr {slot0}, ptr {slot1})')
                return self._create_int_dv(i64_val), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('rfind', '右查找', 'str_rfind', '最后索引'):
            if len(args) >= 2:
                slot0 = self._store_dv(args[0])
                slot1 = self._store_dv(args[1])
                i64_val = self.new_register()
                self.emit(f'{i64_val} = call i64 @dv_str_rfind(ptr {slot0}, ptr {slot1})')
                return self._create_int_dv(i64_val), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('大写', 'upper', 'to_upper', '转大写'):
            if args:
                return self._call_dv_func('dv_upper', args[0]), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('小写', 'lower', 'to_lower', '转小写'):
            if args:
                return self._call_dv_func('dv_lower', args[0]), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        # ── T5B：编码 / 哈希 runtime 内置注册（仅接线既有 runtime，不新增 C 函数）──
        # 公开中文名 + 内部 ASCII 别名双注册；模块段落内调别名（如 _b64_encode）
        # 以避免「段落名 == builtin 名」的同名遮蔽（段 > builtin 派发顺序）。
        if name in ('Base64编码', 'base64_encode', 'b64encode', '_b64_encode'):
            if args:
                obj_slot = self._store_dv(args[0])
                data_ptr = self.new_register()
                self.emit(f'{data_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 3')
                len_i64 = self.new_register()
                # dv_str_len 入参是 LightValue*（需先 _store_dv 取指针）；编码函数仍用 data_ptr(char*)
                self.emit(f'{len_i64} = call i64 @dv_str_len(ptr {obj_slot})')
                len_i32 = self.new_register()
                self.emit(f'{len_i32} = trunc i64 {len_i64} to i32')
                out = self.new_register()
                self.emit(f'{out} = call ptr @dv_base64_encode(ptr {data_ptr}, i32 {len_i32})')
                return self._create_str_dv(out), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('Base64解码', 'base64_decode', 'b64decode', '_b64_decode'):
            if args:
                str_ptr = self.new_register()
                self.emit(f'{str_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 3')
                outlen_ptr = self.new_register()
                self.emit(f'{outlen_ptr} = alloca i32')
                out = self.new_register()
                self.emit(f'{out} = call ptr @dv_base64_decode(ptr {str_ptr}, ptr {outlen_ptr})')
                return self._create_str_dv(out), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('MD5', 'md5', '_md5'):
            if args:
                obj_slot = self._store_dv(args[0])
                data_ptr = self.new_register()
                self.emit(f'{data_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 3')
                len_i64 = self.new_register()
                # dv_str_len 入参是 LightValue*（需先 _store_dv 取指针）；编码函数仍用 data_ptr(char*)
                self.emit(f'{len_i64} = call i64 @dv_str_len(ptr {obj_slot})')
                len_i32 = self.new_register()
                self.emit(f'{len_i32} = trunc i64 {len_i64} to i32')
                out = self.new_register()
                self.emit(f'{out} = call ptr @dv_md5(ptr {data_ptr}, i32 {len_i32})')
                return self._create_str_dv(out), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('SHA1', 'sha1', '_sha1'):
            if args:
                obj_slot = self._store_dv(args[0])
                data_ptr = self.new_register()
                self.emit(f'{data_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 3')
                len_i64 = self.new_register()
                # dv_str_len 入参是 LightValue*（需先 _store_dv 取指针）；编码函数仍用 data_ptr(char*)
                self.emit(f'{len_i64} = call i64 @dv_str_len(ptr {obj_slot})')
                len_i32 = self.new_register()
                self.emit(f'{len_i32} = trunc i64 {len_i64} to i32')
                out = self.new_register()
                self.emit(f'{out} = call ptr @dv_sha1(ptr {data_ptr}, i32 {len_i32})')
                return self._create_str_dv(out), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('SHA256', 'sha256', '_sha256'):
            if args:
                obj_slot = self._store_dv(args[0])
                data_ptr = self.new_register()
                self.emit(f'{data_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 3')
                len_i64 = self.new_register()
                # dv_str_len 入参是 LightValue*（需先 _store_dv 取指针）；编码函数仍用 data_ptr(char*)
                self.emit(f'{len_i64} = call i64 @dv_str_len(ptr {obj_slot})')
                len_i32 = self.new_register()
                self.emit(f'{len_i32} = trunc i64 {len_i64} to i32')
                out = self.new_register()
                self.emit(f'{out} = call ptr @dv_sha256(ptr {data_ptr}, i32 {len_i32})')
                return self._create_str_dv(out), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        # T7D：SHA512 —— runtime C 层实现（光明缺位移/按位运算符无法在 i64 上
        # 可靠模拟 64 位逻辑右移）。输出 128 位小写十六进制，对拍 hashlib.sha512。
        if name in ('SHA512', 'sha512', '_sha512'):
            if args:
                obj_slot = self._store_dv(args[0])
                data_ptr = self.new_register()
                self.emit(f'{data_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 3')
                len_i64 = self.new_register()
                self.emit(f'{len_i64} = call i64 @dv_str_len(ptr {obj_slot})')
                len_i32 = self.new_register()
                self.emit(f'{len_i32} = trunc i64 {len_i64} to i32')
                out = self.new_register()
                self.emit(f'{out} = call ptr @dv_sha512(ptr {data_ptr}, i32 {len_i32})')
                return self._create_str_dv(out), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        # T7D：HMAC_SHA256（密钥, 文本）—— 对齐 哈希.py 语义
        # pbkdf2_hmac('sha256', password=文本, salt=密钥, iterations=1)。
        # runtime dv_pbkdf2_hmac_sha256_1(pw=文本, salt=密钥) 以显式长度
        # 二进制安全构造 HMAC（消息尾含 NUL，strlen 版 sha256 无法对拍）。
        if name in ('HMAC_SHA256', '_hmac_sha256'):
            if len(args) >= 2:
                pw_ptr = self.new_register()
                self.emit(f'{pw_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 3')
                salt_ptr = self.new_register()
                self.emit(f'{salt_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 3')
                out = self.new_register()
                self.emit(f'{out} = call ptr @dv_pbkdf2_hmac_sha256_1(ptr {pw_ptr}, ptr {salt_ptr})')
                return self._create_str_dv(out), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'
        # R13C：UUID v3/v5 真语义——runtime C 层（16 字节命名空间 + 名称 UTF-8
        # 字节 → SHA1/MD5 → RFC 4122 版本位/变体位 → 8-4-4-4-12），与 CPython
        # uuid.uuid3/uuid5 字节级一致。
        if name in ('UUID5', 'uuid5', '生成UUID5内建'):
            if len(args) >= 2:
                ns_slot = self._store_dv(args[0])
                name_slot = self._store_dv(args[1])
                out_slot = self._new_dv_slot()
                self.emit(f'call void @dv_uuid5(ptr {out_slot}, ptr {ns_slot}, ptr {name_slot})')
                return self._load_dv(out_slot), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('UUID3', 'uuid3', '生成UUID3内建'):
            if len(args) >= 2:
                ns_slot = self._store_dv(args[0])
                name_slot = self._store_dv(args[1])
                out_slot = self._new_dv_slot()
                self.emit(f'call void @dv_uuid3(ptr {out_slot}, ptr {ns_slot}, ptr {name_slot})')
                return self._load_dv(out_slot), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'


        if name in ('四舍五入', 'round', '_round'):
            # dv_round(result, a)：a 已是整数则原样克隆，否则 f64 四舍五入取整。
            if args:
                res_slot = self._new_dv_slot()
                self.emit(f'call void @dv_null(ptr {res_slot})')
                # dv_round 两参均为 LightValue*；args[0] 是 struct 值，需先落槽取指针
                in_slot = self._store_dv(args[0])
                self.emit(f'call void @dv_round(ptr {res_slot}, ptr {in_slot})')
                res = self._load_dv(res_slot)
                return res, 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('去除空格', 'trim', 'strip', '去除空白', 'str_strip'):
            if args:
                return self._call_dv_func('dv_trim', args[0]), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('lstrip', '左去除', 'str_lstrip'):
            # R12C（R11A-08）：runtime 无 dv_str_lstrip，reverse 组合链在对象
            # 缓冲机制下结果异常（归 T7）。改为一次性发射 IR 辅助函数
            # _r12c_lstrip（单遍状态机，libc isspace）。
            self._r12c_need_lstrip = True
            if args:
                obj_slot = self._store_dv(args[0])
                res_slot = self._new_dv_slot()
                self.emit(f'call void @_r12c_lstrip(ptr {res_slot}, ptr {obj_slot})')
                return self._load_dv(res_slot), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('每个单词首字母大写', 'title', '词首大写'):
            # R12C（R11A-08）：runtime 无 title/capitalize，发射 IR 辅助函数
            # _r12c_title（单遍状态机，libc isalpha/toupper/tolower），
            # 语义对齐 Python str.title()（非字母重置、字母序列首大余小）。
            self._r12c_need_title = True
            if args:
                obj_slot = self._store_dv(args[0])
                res_slot = self._new_dv_slot()
                self.emit(f'call void @_r12c_title(ptr {res_slot}, ptr {obj_slot})')
                return self._load_dv(res_slot), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('rstrip', '右去除', 'str_rstrip'):
            if len(args) >= 2:
                return self._call_dv_func('dv_str_rstrip', args[0], args[1]), 'dv'
            if args:
                return self._call_dv_func('dv_str_rstrip', args[0],
                                          self._create_str_dv(self.gen_string_constant(" \t\n\r\v\f"))), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        # T-1118：字符串对齐方法分派——runtime 已有 dv_str_rjust/ljust/center，
        # 此前缺 builtin 分支导致 `文本.rjust(...)` 落到 dv_call_method 静默返回空。
        if name in ('rjust', '右对齐', 'str_rjust',
                    'ljust', '左对齐', 'str_ljust',
                    'center', '居中', 'str_center'):
            if len(args) >= 2:
                if name in ('rjust', '右对齐', 'str_rjust'):
                    align_fn = 'dv_str_rjust'
                elif name in ('ljust', '左对齐', 'str_ljust'):
                    align_fn = 'dv_str_ljust'
                else:
                    align_fn = 'dv_str_center'
                fill = (args[2] if len(args) >= 3 else
                        self._create_str_dv(self.gen_string_constant(" ")))
                return self._call_dv_func(align_fn, args[0], args[1], fill), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('字符串重复', '重复', 'str_repeat', 'repeat'):
            if len(args) >= 2:
                return self._call_dv_func('dv_str_repeat', args[0], args[1]), 'dv'
            return self._create_str_dv(self.gen_string_constant('')), 'dv'

        if name in ('连接路径', 'join_path', 'path_join'):
            if len(args) >= 2:
                return self._call_dv_func('dv_path_join', args[0], args[1]), 'dv'
            return self._create_str_dv(self.gen_string_constant('')), 'dv'

        if name in ('目录名', 'dirname', 'path_dirname'):
            # POSIX dirname（对齐 转译腿 _light_builtin.目录名 = os.path.dirname）
            if args:
                return self._call_dv_func('dv_path_dirname', args[0]), 'dv'
            return self._create_str_dv(self.gen_string_constant('')), 'dv'

        if name in ('文件名', 'basename', 'path_basename'):
            # POSIX basename（对齐 转译腿 _light_builtin.文件名 = os.path.basename）
            if args:
                return self._call_dv_func('dv_path_basename', args[0]), 'dv'
            return self._create_str_dv(self.gen_string_constant('')), 'dv'

        if name in ('绝对路径', 'abspath', 'abs_path'):
            # os.path.abspath（相对路径基于 cwd 拼接 + 规范化）
            if args:
                return self._call_dv_func('dv_abspath', args[0]), 'dv'
            return self._create_str_dv(self.gen_string_constant('')), 'dv'

        if name in ('创建目录', 'mkdir', 'make_dir', 'makedirs'):
            # os.makedirs(path, exist_ok=True)（逐级建父目录，已存在不算错）
            if args:
                path_ptr = self.new_register()
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 3')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_makedirs(ptr {path_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('删除目录', 'rmdir', 'remove_dir'):
            # os.rmdir（删除空目录）
            if args:
                path_ptr = self.new_register()
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 3')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_rmdir(ptr {path_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('字符串包含', 'str_contains', '包含字符串'):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                r = self.new_register()
                self.emit(f'{r} = call i32 @dv_str_contains(ptr {s0}, ptr {s1})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {r}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        if name in ('开头', '以开头', 'startswith', 'starts_with', '前缀是'):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                r = self.new_register()
                self.emit(f'{r} = call i32 @dv_str_starts_with(ptr {s0}, ptr {s1})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {r}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        if name in ('结尾', '以结尾', 'endswith', 'ends_with', '后缀是'):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                r = self.new_register()
                self.emit(f'{r} = call i32 @dv_str_ends_with(ptr {s0}, ptr {s1})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {r}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        if name in ('反向查找', 'rfind', 'str_rfind', '最后索引'):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                r = self.new_register()
                self.emit(f'{r} = call i64 @dv_str_rfind(ptr {s0}, ptr {s1})')
                return self._create_int_dv(r), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('计数', 'count', 'str_count'):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                r = self.new_register()
                self.emit(f'{r} = call i64 @dv_str_count(ptr {s0}, ptr {s1})')
                return self._create_int_dv(r), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('替换', 'replace', 'str_replace', '替换字符串'):
            if len(args) >= 3:
                return self._call_dv_func('dv_str_replace', args[0], args[1], args[2]), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('分割', 'split', 'str_split', '分割字符串'):
            if len(args) >= 2:
                return self._call_dv_func('dv_str_split', args[0], args[1]), 'dv'
            if args:
                # R12C（R11A-08）：方法形式 `s.分割()` 无参 → 按空白切分
                # （能力边界：连续空白会产生空段，与 Python str.split() 的
                # 折叠语义不同——运行时折叠归 T7）
                self._r12c_need_split_ws = True
                obj_slot = self._store_dv(args[0])
                res_slot = self._new_dv_slot()
                self.emit(f'call void @_r12c_split_ws(ptr {res_slot}, ptr {obj_slot})')
                return self._load_dv(res_slot), 'dv'
            return self._call_dv_func('dv_list_new'), 'dv'

        if name in ('连接字符串', 'join', 'str_join', 'implode'):
            # T7D：走 dv_list_join(原生 LightValue 列表, 分隔)。旧实现 extractvalue
            # …,3 取 str 字段（列表为 NULL）→ dv_str_join(legacy "list:" 解析器)
            # 恒返空串（T6A-04 根因）。1 参时分隔默认 ""。
            if args:
                if len(args) >= 2:
                    return self._call_dv_func('dv_list_join', args[0], args[1]), 'dv'
                empty_sep = self._create_str_dv(self.gen_string_constant(""))
                return self._call_dv_func('dv_list_join', args[0], empty_sep), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('转布尔', 'to_bool', 'bool'):
            if args:
                return self._call_dv_func('dv_to_bool_val', args[0]), 'dv'
            return self._create_bool_dv('false'), 'dv'

        if name in ('是实例', 'isinstance', '是否实例', '是类实例', 'instance_of'):
            if len(args) >= 2:
                obj_slot = self._store_dv(args[0])
                class_slot = self._store_dv(args[1])
                result = self.new_register()
                self.emit(f'{result} = call i32 @dv_isinstance_value(ptr {obj_slot}, ptr {class_slot})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {result}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        # issubclass(子类, 父类)：对齐 Python issubclass（stdlib/builtins.py 语义）。
        # 首参可以是对象（取类）或类名字符串，次参是类名字符串；沿 super 链判定。
        # 与 isinstance 同口径：次参经 extractvalue 取 str 指针传入。
        if name in ('issubclass', '是子类', 'is_subclass'):
            if len(args) >= 2:
                sub_slot = self._store_dv(args[0])
                class_name_ptr = self.new_register()
                self.emit(f'{class_name_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 3')
                result = self.new_register()
                self.emit(f'{result} = call i32 @dv_is_sub_class_from_value(ptr {sub_slot}, ptr {class_name_ptr})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {result}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        # hasattr(对象, "属性名")：对齐 Python hasattr。复用 R117 对象成员判定。
        if name in ('hasattr', '有属性', 'has_attr'):
            if len(args) >= 2:
                obj_slot = self._store_dv(args[0])
                field_name_ptr = self.new_register()
                self.emit(f'{field_name_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 3')
                result = self.new_register()
                self.emit(f'{result} = call i32 @dv_has_attr(ptr {obj_slot}, ptr {field_name_ptr})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {result}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        # issubclass(子类, 父类)：对齐 Python issubclass（stdlib/builtins.py 语义）。
        # 首参可以是对象（取类）或类名字符串，次参是类名字符串；沿 super 链判定。
        # 与 isinstance 同口径：次参经 extractvalue 取 str 指针传入。
        if name in ('issubclass', '是子类', 'is_subclass'):
            if len(args) >= 2:
                sub_slot = self._store_dv(args[0])
                class_name_ptr = self.new_register()
                self.emit(f'{class_name_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 3')
                result = self.new_register()
                self.emit(f'{result} = call i32 @dv_is_sub_class_from_value(ptr {sub_slot}, ptr {class_name_ptr})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {result}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        # hasattr(对象, "属性名")：对齐 Python hasattr。复用 R117 对象成员判定。
        if name in ('hasattr', '有属性', 'has_attr'):
            if len(args) >= 2:
                obj_slot = self._store_dv(args[0])
                field_name_ptr = self.new_register()
                self.emit(f'{field_name_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 3')
                result = self.new_register()
                self.emit(f'{result} = call i32 @dv_has_attr(ptr {obj_slot}, ptr {field_name_ptr})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {result}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        # T-0790：`取类型` 这条分支实际不可达——词法层把 `取类型` 切成
        # IDENTIFIER(`取`) + KEYWORD(`类型`)，原生腿运行输出 `取 int`。
        # 名字先留在注册表（docs/原生腿能力清单.json 与本方法体双向对账），
        # 真实语义分歧登记在 docs/内置名×腿矩阵.json（issue T-0790，带到期日）。
        if name in ('取类型', 'type', '获取类型', 'typeof', '类型名', 'type_name', '类型'):
            if args:
                obj_slot = self._store_dv(args[0])
                buf_size = 256
                buf_ptr = self.new_register()
                self.emit(f'{buf_ptr} = alloca [256 x i8]')
                buf_cast = self.new_register()
                self.emit(f'{buf_cast} = getelementptr inbounds [256 x i8], ptr {buf_ptr}, i32 0, i32 0')
                self.emit(f'call void @dv_get_type_name(ptr {obj_slot}, ptr {buf_cast}, i32 {buf_size})')
                return self._create_str_dv(buf_cast), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        # 判型家族（任务5b：数学.light 复数分派依赖 是列表；native 原缺）。
        # 复用 dv_get_type_name 的字符串判定，与 Python 腿 isinstance 语义对齐。
        if name in ('是列表', '是数组', 'is_list'):
            return self._gen_type_predicate(args, ('list',))
        if name in ('是字典', 'is_dict', 'is_map'):
            return self._gen_type_predicate(args, ('dict',))
        if name in ('是字符串', 'is_str', 'is_string'):
            return self._gen_type_predicate(args, ('str',))
        # T-0599：`是字节` 此前完全没有原生实现 —— 转译腿把它映射到
        # `_light_builtin.是字节`（src/code_generator.py:727 / :1781，语义
        # isinstance(值, bytes)），而 typed codegen 的判型家族只到 是字符串，
        # 于是 stdlib/编码解码.light 里每一处 `如果 是字节(数据):` 都在适配层
        # 落成「未定义的段落：是字节」（37 条既有红的主因）。
        # T-0609：原生腿补上一等 bytes（LV_TYPE_BYTES=27）后，这里落到
        # dv_isinstance(值, "bytes")，对 b"..." / bytes.fromhex / str.encode 产出的
        # 真 bytes 为真，对 str / 整数列表为假（与 CPython 同口径）。
        # T-0788：这条判型不再允许「恒假」——跨腿同答由
        # tests/unit/test_两腿语义一致性_判型.py 守门。
        if name in ('是字节', 'is_bytes'):
            return self._gen_type_predicate(args, ('bytes',))
        if name in ('是数值', '是数字', 'is_number'):
            return self._gen_type_predicate(args, ('int', 'float'))
        # 任务 P6(e)：数据验证.light 用 是整数/是浮点 区分类型检查分支
        if name in ('是整数', 'is_int', 'is_integer'):
            return self._gen_type_predicate(args, ('int',))
        if name in ('是浮点', '是浮点数', 'is_float'):
            return self._gen_type_predicate(args, ('float',))
        if name in ('是布尔', 'is_bool'):
            return self._gen_type_predicate(args, ('bool',))

        # T-1113：是负零 —— IEEE 754 负零（-0.0）判定。对齐纯光明真身
        # stdlib/内置核心判型.light:116-121（仅 float 且 ==0.0 且文本以 "-" 开头）
        # 与转译腿内联 lambda（copysign(1.0, v) < 0）。+0.0 / 整数 0 / 非零 /
        # 非浮点（含字符串 "-0.00"）一律假，不抛错。
        if name in ('是负零', 'is_negative_zero'):
            if args:
                slot = self._store_dv(args[0])
                r = self.new_register()
                self.emit(f'{r} = call i32 @dv_is_negative_zero(ptr {slot})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {r}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        # R127-C · S1 三内建补齐：是字母/是空白（对齐 stdlib/内置核心判型.light 的
        # str.isalpha/str.isspace 整串语义；ASCII 判定，Unicode 砍线见 runtime 注释）。
        if name in ('是字母', 'is_alpha'):
            if args:
                s_ptr = self.new_register()
                self.emit(f'{s_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 3')
                r = self.new_register()
                self.emit(f'{r} = call i32 @dv_str_isalpha(ptr {s_ptr})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {r}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'
        if name in ('是空白', 'is_space'):
            if args:
                s_ptr = self.new_register()
                self.emit(f'{s_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 3')
                r = self.new_register()
                self.emit(f'{r} = call i32 @dv_str_isspace(ptr {s_ptr})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {r}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'
        # 是文件：os.path.isfile 语义，复用 runtime 既有 dv_is_file（与 文件存在
        # 的 dv_file_exists = access(F_OK) 区分：目录会判假，对齐 Python 腿 stdlib/builtins.py:155）。
        if name in ('是文件', 'is_file'):
            if args:
                path_ptr = self.new_register()
                self.emit(f'{path_ptr} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 3')
                file_reg = self.new_register()
                self.emit(f'{file_reg} = call i32 @dv_is_file(ptr {path_ptr})')
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {file_reg}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('false'), 'dv'

        if name == '范围':
            return self._gen_typed_range(args)

        if name in ('list', '列表', '创建列表'):
            return self._gen_typed_list_from_builtin_args(args)

        # 字典操作
        if name in ('dict', '字典', '新建字典', '创建字典', '字典创建'):
            dict_dv = self._call_dv_func('dv_dict_new')
            return dict_dv, 'dv'

        if name in ('字典设置', '字典添加'):
            if len(args) >= 3:
                slot0 = self._store_dv(args[0])
                slot1 = self._store_dv(args[1])
                slot2 = self._store_dv(args[2])
                self.emit(f'call void @dv_dict_set(ptr {slot0}, ptr {slot0}, ptr {slot1}, ptr {slot2})')
                result = self._load_dv(slot0)
                return result, 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('字典获取',):
            if len(args) >= 3:
                # T7D：3 参（带默认值）→ dv_dict_get_def；此前签名收窄只传 2 参、
                # 默认值被静默丢弃（T6A-05 根因）。
                return self._call_dv_func('dv_dict_get_def', args[0], args[1], args[2]), 'dv'
            if len(args) >= 2:
                return self._call_dv_func('dv_dict_get', args[0], args[1]), 'dv'
            return self._call_dv_func('dv_null'), 'dv'

        if name in ('字典包含键', '字典有键'):
            if len(args) >= 2:
                return self._call_dv_func('dv_dict_has', args[0], args[1]), 'dv'
            return self._create_bool_dv('false'), 'dv'

        # T7B：注册 字典删除（runtime dv_dict_remove 早已存在但未注册；供缓存家族
        # 字典化时删除键用，行为对齐 Python dict.pop(key) 的静默缺失语义）。
        if name in ('字典删除', '字典移除'):
            if len(args) >= 2:
                slot0 = self._store_dv(args[0])
                slot1 = self._store_dv(args[1])
                self.emit(f'call void @dv_dict_remove(ptr {slot0}, ptr {slot0}, ptr {slot1})')
                return self._load_dv(slot0), 'dv'
            return self._create_int_dv('0'), 'dv'

        if name in ('字典键列表', '字典键', 'keys', '键'):
            if args:
                return self._call_dv_func('dv_dict_keys', args[0]), 'dv'
            return self._call_dv_func('dv_list_new'), 'dv'

        # 可空类型操作
        # R153：`是空` 与 `is_null`/`null?` **分家**（同一名单内按名分派不同原语）：
        #   · 是空          -> dv_is_empty（目标语义：null 或 空字符串）
        #   · is_null/null? -> dv_is_null（严格只判 null，语义不变）
        # 见 runtime_typed.c:dv_is_empty 处的注记：改 是空 不能顺手改 dv_is_null，
        # 否则「判 null」的任何内部/用户路径都会被静默换成「判空串」。
        #
        # ⚠️ 三个名字必须留在**同一个 `if name in (...)` 元组**里：能力清单生成器
        # （scripts/gen_native_capability_json.py）只从该元组形态提取内置名，拆成
        # `if name == '是空':` 会让 `是空` 从能力清单里静默消失（R153 实测）。
        if name in ('是空', 'is_null', 'null?'):
            if args:
                slot = self._store_dv(args[0])
                result = self.new_register()
                _原语 = 'dv_is_empty' if name == '是空' else 'dv_is_null'
                self.emit(f'{result} = call i32 @{_原语}(ptr {slot})')
                # L-075 修复：dv_* 返回 i32（bool tag），必须先 icmp 成 i1
                # 再交给 _create_bool_dv（其内部 zext i1 -> i32）；直接传 i32 会导致
                # clang -x ir 报 defined with type 'i32' but expected 'i1'。
                cmp = self.new_register()
                self.emit(f'{cmp} = icmp ne i32 {result}, 0')
                return self._create_bool_dv(cmp), 'dv'
            return self._create_bool_dv('true'), 'dv'

        if name in ('空合并', 'null_coalesce', '??'):
            if len(args) >= 2:
                v_slot = self._store_dv(args[0])
                default_slot = self._store_dv(args[1])
                result_slot = self._new_dv_slot()
                self.emit(f'call void @dv_null_coalesce(ptr {result_slot}, ptr {v_slot}, ptr {default_slot})')
                return self._load_dv(result_slot), 'dv'
            return self._call_dv_func('dv_null'), 'dv'

        if name in ('安全获取', 'safe_get', '?.'):
            if len(args) >= 2:
                obj_slot = self._store_dv(args[0])
                attr_slot = self._store_dv(args[1])
                result_slot = self._new_dv_slot()
                self.emit(f'call void @dv_safe_get(ptr {result_slot}, ptr {obj_slot}, ptr {attr_slot})')
                return self._load_dv(result_slot), 'dv'
            return self._call_dv_func('dv_null'), 'dv'

        # ---- 网络/Socket 内置函数 (Task B1) ----
        if name in ('创建socket', 'socket_create'):
            if len(args) >= 2:
                d_i64 = self.new_register()
                self.emit(f'{d_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                d_i32 = self.new_register()
                self.emit(f'{d_i32} = trunc i64 {d_i64} to i32')
                t_i64 = self.new_register()
                self.emit(f'{t_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                t_i32 = self.new_register()
                self.emit(f'{t_i32} = trunc i64 {t_i64} to i32')
                fd = self.new_register()
                self.emit(f'{fd} = call i32 @dv_socket_create(i32 {d_i32}, i32 {t_i32})')
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = sext i32 {fd} to i64')
                return self._create_int_dv(fd_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('连接socket', 'socket_connect'):
            if len(args) >= 3:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                host_ptr = self._extract_ptr_from_dv(args[1])
                port_i64 = self.new_register()
                self.emit(f'{port_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[2]}, 1')
                port_i32 = self.new_register()
                self.emit(f'{port_i32} = trunc i64 {port_i64} to i32')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_socket_connect(i32 {fd_i32}, ptr {host_ptr}, i32 {port_i32})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('发送socket', 'socket_send'):
            if len(args) >= 2:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                data_ptr = self._extract_ptr_from_dv(args[1])
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_socket_send(i32 {fd_i32}, ptr {data_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('接收socket', 'socket_recv'):
            if len(args) >= 2:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                mb_i64 = self.new_register()
                self.emit(f'{mb_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                mb_i32 = self.new_register()
                self.emit(f'{mb_i32} = trunc i64 {mb_i64} to i32')
                result_slot = self._new_dv_slot()
                self.emit(f'call void @dv_socket_recv(ptr {result_slot}, i32 {fd_i32}, i32 {mb_i32})')
                return self._load_dv(result_slot), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('关闭socket', 'socket_close'):
            if args:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_socket_close(i32 {fd_i32})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        # L-194③：给套接字设接收超时（秒，整型）。原生腿 recv 默认阻塞无超时，
        # keep-alive 沉默对端会永久挂起；设超时后 recv 超时返回，光明层 收全部 退出。
        if name in ('socket设置接收超时', 'socket_set_recv_timeout'):
            if len(args) >= 2:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                sec_i64 = self.new_register()
                self.emit(f'{sec_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                sec_i32 = self.new_register()
                self.emit(f'{sec_i32} = trunc i64 {sec_i64} to i32')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_socket_set_recv_timeout(i32 {fd_i32}, i32 {sec_i32})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('socket错误', 'socket_last_error'):
            err_ptr = self.new_register()
            self.emit(f'{err_ptr} = call ptr @dv_socket_last_error()')
            return self._create_str_dv(err_ptr), 'dv'

        if name in ('socket错误码', 'socket_last_error_code'):
            ret = self.new_register()
            self.emit(f'{ret} = call i32 @dv_socket_last_error_code()')
            ret_i64 = self.new_register()
            self.emit(f'{ret_i64} = sext i32 {ret} to i64')
            return self._create_int_dv(ret_i64), 'dv'

        # ---- R131 漏登补登：socket 服务端原语（C 层 + IR declare 早已就位，
        #      缺的只是 builtin 暴露；socket.light 头注已如实登记为缺口）。----
        # 绑定（服务端）：fd + host(空串=INADDR_ANY) + port
        if name in ('绑定socket', 'socket_bind'):
            if len(args) >= 3:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                host_ptr = self._extract_ptr_from_dv(args[1])
                port_i64 = self.new_register()
                self.emit(f'{port_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[2]}, 1')
                port_i32 = self.new_register()
                self.emit(f'{port_i32} = trunc i64 {port_i64} to i32')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_socket_bind(i32 {fd_i32}, ptr {host_ptr}, i32 {port_i32})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        # 监听：fd + backlog
        if name in ('监听socket', 'socket_listen'):
            if len(args) >= 2:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                bl_i64 = self.new_register()
                self.emit(f'{bl_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                bl_i32 = self.new_register()
                self.emit(f'{bl_i32} = trunc i64 {bl_i64} to i32')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_socket_listen(i32 {fd_i32}, i32 {bl_i32})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        # 接受连接：fd → 返回新连接 fd（阻塞）
        if name in ('接受socket', 'socket_accept'):
            if args:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_socket_accept(i32 {fd_i32})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        # 关闭读写（shutdown）：fd + how
        if name in ('socket关闭读写', 'socket_shutdown'):
            if len(args) >= 2:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                how_i64 = self.new_register()
                self.emit(f'{how_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                how_i32 = self.new_register()
                self.emit(f'{how_i32} = trunc i64 {how_i64} to i32')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_socket_shutdown(i32 {fd_i32}, i32 {how_i32})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        # 设置非阻塞：fd + enable(0/1)
        if name in ('设置非阻塞socket', 'socket_set_nonblocking'):
            if len(args) >= 2:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                en_i64 = self.new_register()
                self.emit(f'{en_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                en_i32 = self.new_register()
                self.emit(f'{en_i32} = trunc i64 {en_i64} to i32')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_socket_set_nonblocking(i32 {fd_i32}, i32 {en_i32})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        # 对端地址：fd → "host:port" 字符串
        if name in ('socket对端地址', 'socket_get_peer_addr'):
            if args:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                addr_ptr = self.new_register()
                self.emit(f'{addr_ptr} = call ptr @dv_socket_get_peer_addr(i32 {fd_i32})')
                return self._create_str_dv(addr_ptr), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        # T-1126：socket 常量运行期真值（C 头文件宏，四平台自适配）
        if name in ('socket_常量', 'socket_const'):
            if args:
                _cptr = self._extract_ptr_from_dv(args[0])
                _cret = self.new_register()
                self.emit(f'{_cret} = call i64 @dv_socket_const(ptr {_cptr})')
                return self._create_int_dv(_cret), 'dv'
            return self._create_int_dv('-1'), 'dv'

        # T-1126：socketpair(域, 类型) -> (fd, fd)
        if name in ('socket_create_pair', 'socketpair'):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_socketpair(ptr {res}, ptr {s0}, ptr {s1})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        # ---- T-0955：socket 对象式 API（Python socket 风格，接收者为 fd 整数）----
        # 运行时先例：LightValue* 实参由 codegen 存进临时槽后传槽指针。
        if name in ('fileno',):
            if args:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                return self._create_int_dv(fd_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('setsockopt',):
            if len(args) >= 4:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                s2 = self._store_dv(args[2])
                s3 = self._store_dv(args[3])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_setsockopt(ptr {res}, ptr {s0}, ptr {s1}, ptr {s2}, ptr {s3})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('getsockopt',):
            if len(args) >= 3:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                s2 = self._store_dv(args[2])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_getsockopt(ptr {res}, ptr {s0}, ptr {s1}, ptr {s2})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('gettimeout',):
            if args:
                s0 = self._store_dv(args[0])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_gettimeout(ptr {res}, ptr {s0})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('getsockname',):
            if args:
                s0 = self._store_dv(args[0])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_getsockname(ptr {res}, ptr {s0})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('getpeername',):
            if args:
                s0 = self._store_dv(args[0])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_getpeername(ptr {res}, ptr {s0})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('settimeout',):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_settimeout(ptr {res}, ptr {s0}, ptr {s1})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('setblocking',):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_setblocking(ptr {res}, ptr {s0}, ptr {s1})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('bind',):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_bind(ptr {res}, ptr {s0}, ptr {s1})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('listen',):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_listen(ptr {res}, ptr {s0}, ptr {s1})')
                return self._load_dv(res), 'dv'
            if args:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(self._create_int_dv('128'))
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_listen(ptr {res}, ptr {s0}, ptr {s1})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('accept',):
            if args:
                s0 = self._store_dv(args[0])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_accept(ptr {res}, ptr {s0})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('connect',):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_connect(ptr {res}, ptr {s0}, ptr {s1})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('send',):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_send(ptr {res}, ptr {s0}, ptr {s1})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('sendall',):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_sendall(ptr {res}, ptr {s0}, ptr {s1})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('recv',):
            if args:
                s0 = self._store_dv(args[0])
                max_dv = args[1] if len(args) >= 2 else self._create_int_dv('4096')
                s1 = self._store_dv(max_dv)
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_recv(ptr {res}, ptr {s0}, ptr {s1})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('recvfrom',):
            if args:
                s0 = self._store_dv(args[0])
                max_dv = args[1] if len(args) >= 2 else self._create_int_dv('4096')
                s1 = self._store_dv(max_dv)
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_recvfrom(ptr {res}, ptr {s0}, ptr {s1})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('sendto',):
            if len(args) >= 3:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                s2 = self._store_dv(args[2])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_sendto(ptr {res}, ptr {s0}, ptr {s1}, ptr {s2})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('shutdown',):
            if len(args) >= 2:
                s0 = self._store_dv(args[0])
                s1 = self._store_dv(args[1])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_sockobj_shutdown(ptr {res}, ptr {s0}, ptr {s1})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        # ---- T-0955：selectors 对象式 API（接收者为 poller 句柄 type=8）----
        if name in ('register',):
            if len(args) >= 3:
                p_ptr = self._extract_poller_ptr_from_dv(args[0])
                s1 = self._store_dv(args[1])
                s2 = self._store_dv(args[2])
                data_dv = args[3] if len(args) >= 4 else self._create_null_dv()
                s3 = self._store_dv(data_dv)
                res = self._new_dv_slot()
                self.emit(f'call void @dv_selectors_register(ptr {res}, ptr {p_ptr}, ptr {s1}, ptr {s2}, ptr {s3})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('unregister',):
            if len(args) >= 2:
                p_ptr = self._extract_poller_ptr_from_dv(args[0])
                s1 = self._store_dv(args[1])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_selectors_unregister(ptr {res}, ptr {p_ptr}, ptr {s1})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('select',):
            if args:
                p_ptr = self._extract_poller_ptr_from_dv(args[0])
                to_dv = args[1] if len(args) >= 2 else self._create_null_dv()
                s1 = self._store_dv(to_dv)
                res = self._new_dv_slot()
                self.emit(f'call void @dv_selectors_select(ptr {res}, ptr {p_ptr}, ptr {s1})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        if name in ('get_map',):
            if args:
                p_ptr = self._extract_poller_ptr_from_dv(args[0])
                res = self._new_dv_slot()
                self.emit(f'call void @dv_selectors_get_map(ptr {res}, ptr {p_ptr})')
                return self._load_dv(res), 'dv'
            return self._create_null_dv(), 'dv'

        # ---- IO 多路复用内置函数 (Task B2) ----
        if name in ('创建poller', 'poller_create'):
            poller_ptr = self.new_register()
            self.emit(f'{poller_ptr} = call ptr @dv_poller_create()')
            # 用 type=8 REF 存储 poller 指针在 str 字段
            slot = self._new_dv_slot()
            # 直接构造: type=8, str=poller_ptr
            self.emit(f'call void @dv_int(ptr {slot}, i64 0)')  # 先初始化
            # 内联设置 type=8 和 str 字段
            t_ptr = self.new_register()
            self.emit(f'{t_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {slot}, i32 0, i32 0')
            self.emit(f'store i32 8, ptr {t_ptr}')
            s_ptr = self.new_register()
            self.emit(f'{s_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {slot}, i32 0, i32 3')
            self.emit(f'store ptr {poller_ptr}, ptr {s_ptr}')
            return self._load_dv(slot), 'dv'

        if name in ('销毁poller', 'poller_destroy'):
            if args:
                p_ptr = self._extract_poller_ptr_from_dv(args[0])
                self.emit(f'call void @dv_poller_destroy(ptr {p_ptr})')
            return self._create_int_dv('0'), 'dv'

        if name in ('注册poller', 'poller_register'):
            if len(args) >= 3:
                p_ptr = self._extract_poller_ptr_from_dv(args[0])
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                ev_i64 = self.new_register()
                self.emit(f'{ev_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[2]}, 1')
                ev_i32 = self.new_register()
                self.emit(f'{ev_i32} = trunc i64 {ev_i64} to i32')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_poller_register(ptr {p_ptr}, i32 {fd_i32}, i32 {ev_i32})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        # R131 漏登补登：注销 poller 注册（C 层 dv_poller_unregister + IR declare
        # 早已就位，selectors.light 头注已登记为缺口；与 注册poller 对称）。
        if name in ('注销poller', 'poller_unregister'):
            if len(args) >= 2:
                p_ptr = self._extract_poller_ptr_from_dv(args[0])
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_poller_unregister(ptr {p_ptr}, i32 {fd_i32})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('poller_wait',):
            if len(args) >= 2:
                p_ptr = self._extract_poller_ptr_from_dv(args[0])
                to_i64 = self.new_register()
                self.emit(f'{to_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                to_i32 = self.new_register()
                self.emit(f'{to_i32} = trunc i64 {to_i64} to i32')
                fds_arr = self.new_register()
                self.emit(f'{fds_arr} = alloca i32, i32 256')
                ev_arr = self.new_register()
                self.emit(f'{ev_arr} = alloca i32, i32 256')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_poller_wait(ptr {p_ptr}, i32 {to_i32}, ptr {fds_arr}, ptr {ev_arr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        # ---- 事件循环内置函数 (Task B3) ----
        if name in ('运行事件循环', 'run_event_loop'):
            self.emit(f'call void @dv_scheduler_run_event_loop()')
            return self._create_int_dv('0'), 'dv'

        if name in ('睡眠', 'sleep'):
            if args:
                ms_i64 = self.new_register()
                self.emit(f'{ms_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                ms_i32 = self.new_register()
                self.emit(f'{ms_i32} = trunc i64 {ms_i64} to i32')
                if self._in_coroutine:
                    point_num = self._coro_resume_point
                    self._coro_resume_point += 1
                    resume_label = self._coro_resume_labels.get(point_num + 1)
                    rp_ptr = self.new_register()
                    self.emit(f'{rp_ptr} = getelementptr inbounds i8, ptr %coro, i32 4')
                    self.emit(f'store i32 {point_num + 1}, ptr {rp_ptr}')
                    self.emit(f'call void @dv_coro_sleep(ptr %coro, i32 {ms_i32})')
                    self.emit(f'ret void')
                    if resume_label:
                        self.emit(f'{resume_label}:')
                    else:
                        fallback = self.new_label(f'sleep_resume_{point_num}')
                        self.emit(f'{fallback}:')
                else:
                    self.emit(f'call void @dv_platform_sleep(i32 {ms_i32})')
            return self._create_int_dv('0'), 'dv'

        if name in ('await_io',):
            if len(args) >= 2:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                ev_i64 = self.new_register()
                self.emit(f'{ev_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                ev_i32 = self.new_register()
                self.emit(f'{ev_i32} = trunc i64 {ev_i64} to i32')
                if self._in_coroutine:
                    point_num = self._coro_resume_point
                    self._coro_resume_point += 1
                    resume_label = self._coro_resume_labels.get(point_num + 1)
                    rp_ptr = self.new_register()
                    self.emit(f'{rp_ptr} = getelementptr inbounds i8, ptr %coro, i32 4')
                    self.emit(f'store i32 {point_num + 1}, ptr {rp_ptr}')
                    self.emit(f'call void @dv_coro_await_io(ptr %coro, i32 {fd_i32}, i32 {ev_i32})')
                    self.emit(f'ret void')
                    if resume_label:
                        self.emit(f'{resume_label}:')
                    else:
                        fallback = self.new_label(f'io_resume_{point_num}')
                        self.emit(f'{fallback}:')
            return self._create_int_dv('0'), 'dv'

        # ---- 原生 TLS 内置函数 (Task B2-4) ----
        # 语义与 socket 家族对齐：句柄用 type=8 REF 装指针，返回码走 INT，
        # 收数据走 STR。握手返回 0=完成 / 1=WANT_READ / 2=WANT_WRITE / -1=错误，
        # 配合 `等待事件tls` + `await_io` 就能在事件循环里非阻塞握手。
        if name in ('包装tls', 'tls_wrap'):
            if len(args) >= 2:
                fd_i64 = self.new_register()
                self.emit(f'{fd_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[0]}, 1')
                fd_i32 = self.new_register()
                self.emit(f'{fd_i32} = trunc i64 {fd_i64} to i32')
                host_ptr = self._extract_ptr_from_dv(args[1])
                tls_ptr = self.new_register()
                self.emit(f'{tls_ptr} = call ptr @dv_tls_wrap(i32 {fd_i32}, ptr {host_ptr})')
                slot = self._new_dv_slot()
                self.emit(f'call void @dv_int(ptr {slot}, i64 0)')
                t_ptr = self.new_register()
                self.emit(f'{t_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {slot}, i32 0, i32 0')
                self.emit(f'store i32 8, ptr {t_ptr}')
                s_ptr = self.new_register()
                self.emit(f'{s_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {slot}, i32 0, i32 3')
                self.emit(f'store ptr {tls_ptr}, ptr {s_ptr}')
                return self._load_dv(slot), 'dv'
            return self._create_int_dv('-1'), 'dv'

        _tls_int_unary = {
            ('握手tls', 'tls_handshake'): 'dv_tls_handshake',
            ('等待事件tls', 'tls_want_event'): 'dv_tls_want_event',
            ('就绪tls', 'tls_is_ready'): 'dv_tls_is_ready',
            ('冲刷tls', 'tls_flush'): 'dv_tls_flush_public',
        }
        for _names, _cfunc in _tls_int_unary.items():
            if name in _names:
                if args:
                    t_ptr = self._extract_ptr_from_dv(args[0])
                    ret = self.new_register()
                    self.emit(f'{ret} = call i32 @{_cfunc}(ptr {t_ptr})')
                    ret_i64 = self.new_register()
                    self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                    return self._create_int_dv(ret_i64), 'dv'
                return self._create_int_dv('-1'), 'dv'

        if name in ('发送tls', 'tls_send'):
            if len(args) >= 2:
                t_ptr = self._extract_ptr_from_dv(args[0])
                data_ptr = self._extract_ptr_from_dv(args[1])
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_tls_send(ptr {t_ptr}, ptr {data_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('发送tls长度', 'tls_send_n'):
            """带长度的 TLS 发送：可发含 NUL 字节的二进制数据"""
            if len(args) >= 3:
                t_ptr = self._extract_ptr_from_dv(args[0])
                data_ptr = self._extract_ptr_from_dv(args[1])
                len_i64 = self.new_register()
                self.emit(f'{len_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[2]}, 1')
                len_i32 = self.new_register()
                self.emit(f'{len_i32} = trunc i64 {len_i64} to i32')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_tls_send_n(ptr {t_ptr}, ptr {data_ptr}, i32 {len_i32})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('接收tls', 'tls_recv'):
            if len(args) >= 2:
                t_ptr = self._extract_ptr_from_dv(args[0])
                mb_i64 = self.new_register()
                self.emit(f'{mb_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                mb_i32 = self.new_register()
                self.emit(f'{mb_i32} = trunc i64 {mb_i64} to i32')
                result_slot = self._new_dv_slot()
                self.emit(f'call void @dv_tls_recv(ptr {result_slot}, ptr {t_ptr}, i32 {mb_i32})')
                return self._load_dv(result_slot), 'dv'
            return self._create_str_dv(self.gen_string_constant("")), 'dv'

        if name in ('接收状态tls', 'tls_recv_status'):
            """查询最近一次 dv_tls_recv 的状态：0=有数据 / 1=WANT_READ / -1=ERROR / -2=CLOSED"""
            if args:
                t_ptr = self._extract_ptr_from_dv(args[0])
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_tls_recv_status(ptr {t_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('释放tls', 'tls_free'):
            if args:
                t_ptr = self._extract_ptr_from_dv(args[0])
                self.emit(f'call void @dv_tls_free(ptr {t_ptr})')
            return self._create_int_dv('0'), 'dv'

        if name in ('校验tls', 'tls_set_verify'):
            if len(args) >= 2:
                t_ptr = self._extract_ptr_from_dv(args[0])
                en_i64 = self.new_register()
                self.emit(f'{en_i64} = extractvalue {LIGHTVALUE_STRUCT} {args[1]}, 1')
                en_i32 = self.new_register()
                self.emit(f'{en_i32} = trunc i64 {en_i64} to i32')
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_tls_set_verify(ptr {t_ptr}, i32 {en_i32})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('信任证书tls', 'tls_add_trusted_cert'):
            if args:
                path_ptr = self._extract_ptr_from_dv(args[0])
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_tls_add_trusted_cert_file(ptr {path_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'

        if name in ('错误tls', 'tls_last_error'):
            err_ptr = self.new_register()
            self.emit(f'{err_ptr} = call ptr @dv_tls_last_error()')
            return self._create_str_dv(err_ptr), 'dv'

        if name in ('poller错误', 'poller_last_error'):
            err_ptr = self.new_register()
            self.emit(f'{err_ptr} = call ptr @dv_poller_last_error()')
            return self._create_str_dv(err_ptr), 'dv'

        if name in ('poller后端', 'poller_backend'):
            b_ptr = self.new_register()
            self.emit(f'{b_ptr} = call ptr @dv_poller_backend()')
            return self._create_str_dv(b_ptr), 'dv'

        if name in ('poller计数', 'poller_count'):
            if args:
                p_ptr = self._extract_poller_ptr_from_dv(args[0])
                ret = self.new_register()
                self.emit(f'{ret} = call i32 @dv_poller_count(ptr {p_ptr})')
                ret_i64 = self.new_register()
                self.emit(f'{ret_i64} = sext i32 {ret} to i64')
                return self._create_int_dv(ret_i64), 'dv'
            return self._create_int_dv('-1'), 'dv'
        return None

    def _gen_typed_list_from_builtin_args(self, args: List[str]) -> Tuple[str, str]:
        """从内置函数调用参数创建列表"""
        list_dv = self._call_dv_func('dv_list_new')
        if not args:
            return list_dv, 'dv'
        
        list_slot = self._new_dv_slot()
        self.emit(f'store {LIGHTVALUE_STRUCT} {list_dv}, ptr {list_slot}')
        
        for arg in args:
            cur_list = self.new_register()
            self.emit(f'{cur_list} = load {LIGHTVALUE_STRUCT}, ptr {list_slot}')
            new_list = self._call_dv_func('dv_list_append', cur_list, arg)
            self.emit(f'store {LIGHTVALUE_STRUCT} {new_list}, ptr {list_slot}')
        
        result = self.new_register()
        self.emit(f'{result} = load {LIGHTVALUE_STRUCT}, ptr {list_slot}')
        return result, 'dv'

    def _gen_type_predicate(self, args: List[str], type_names: tuple) -> Tuple[str, str]:
        """判型 builtin 共用生成（是列表/是字典/是字符串/是数值/是布尔）。

        经 dv_get_type_name 取运行时类型名，与任一目标名相等即真。
        runtime 的 type 名：NoneType/int/float/str/list/dict/bool（含 tuple 等）。
        """
        if not args:
            return self._create_bool_dv('false'), 'dv'
        obj_slot = self._store_dv(args[0])
        buf_size = 64
        buf_ptr = self.new_register()
        self.emit(f'{buf_ptr} = alloca [{buf_size} x i8]')
        buf_cast = self.new_register()
        self.emit(f'{buf_cast} = getelementptr inbounds [{buf_size} x i8], ptr {buf_ptr}, i32 0, i32 0')
        self.emit(f'call void @dv_get_type_name(ptr {obj_slot}, ptr {buf_cast}, i32 {buf_size})')
        # 逐名 strcmp，命中任一即真
        cmp_regs = []
        for tn in type_names:
            tn_reg = self.gen_string_constant(tn)
            r = self.new_register()
            self.emit(f'{r} = call i32 @strcmp(ptr {buf_cast}, ptr {tn_reg})')
            z = self.new_register()
            self.emit(f'{z} = icmp eq i32 {r}, 0')
            cmp_regs.append(z)
        if len(cmp_regs) == 1:
            final = cmp_regs[0]
        else:
            final = cmp_regs[0]
            for z in cmp_regs[1:]:
                or_reg = self.new_register()
                self.emit(f'{or_reg} = or i1 {final}, {z}')
                final = or_reg
        return self._create_bool_dv(final), 'dv'

    def _gen_typed_range(self, args: List[str]) -> Tuple[str, str]:
        """生成范围列表"""
        start_dv = args[0] if args else self._create_int_dv('1')
        end_dv = args[1] if len(args) > 1 else self._create_int_dv('10')

        # 提取数值
        start_i64 = self.new_register()
        end_i64 = self.new_register()
        self.emit(f'{start_i64} = extractvalue {LIGHTVALUE_STRUCT} {start_dv}, 1')
        self.emit(f'{end_i64} = extractvalue {LIGHTVALUE_STRUCT} {end_dv}, 1')

        list_dv = self._call_dv_func('dv_list_new')
        # 使用 alloca 保存列表
        list_slot = self._new_dv_slot()
        self.emit(f'store {LIGHTVALUE_STRUCT} {list_dv}, ptr {list_slot}')

        idx_slot = self._gen_alloca('i64')
        self.emit(f'store i64 {start_i64}, ptr {idx_slot}')

        range_cond = self.new_label('range_cond')
        range_body = self.new_label('range_body')
        range_end = self.new_label('range_end')
        self.emit(f'br label %{range_cond}')

        self.emit(f'{range_cond}:')
        cur = self.new_register()
        self.emit(f'{cur} = load i64, ptr {idx_slot}')
        cmp = self.new_register()
        self.emit(f'{cmp} = icmp sle i64 {cur}, {end_i64}')
        self.emit(f'br i1 {cmp}, label %{range_body}, label %{range_end}')

        self.emit(f'{range_body}:')
        cur_val = self.new_register()
        self.emit(f'{cur_val} = load i64, ptr {idx_slot}')
        elem_dv = self._create_int_dv(cur_val)
        list_val_load = self.new_register()
        self.emit(f'{list_val_load} = load {LIGHTVALUE_STRUCT}, ptr {list_slot}')
        new_list_dv = self._call_dv_func('dv_list_append', list_val_load, elem_dv)
        self.emit(f'store {LIGHTVALUE_STRUCT} {new_list_dv}, ptr {list_slot}')
        next_i = self.new_register()
        self.emit(f'{next_i} = add i64 {cur_val}, 1')
        self.emit(f'store i64 {next_i}, ptr {idx_slot}')
        self.emit(f'br label %{range_cond}')

        self.emit(f'{range_end}:')
        final = self.new_register()
        self.emit(f'{final} = load {LIGHTVALUE_STRUCT}, ptr {list_slot}')
        return final, 'dv'

    def _gen_typed_property_access(self, expr) -> Tuple[str, str]:
        """处理 obj.成员 (属性访问表达式)"""
        # T-0955：模块级属性 `socket.AF_INET` / `selectors.EVENT_READ` / `errno.EAGAIN`
        # 等。light 的「模块」只导出段落，stdlib/socket.light 把常量做成零参取值段；
        # 此前这里会把模块标识符求值成字符串再走 dv_property_get 得空。这里对
        # 「已导入模块名 + 非局部变量 + 目标模块存在同名零参段」直接调用该段。
        if isinstance(expr.obj, ast.Identifier):
            _mod_name = expr.obj.name
            _member_name = expr.property_name
            if (_mod_name in self._imported_modules
                    and _mod_name not in self._local_vars
                    and _mod_name not in self._current_func_params):
                # T-0956：模块属性指向类 → 返回可调用类值（如 codecs.增量解码器）
                if self._class_in_module(_member_name, _mod_name):
                    return self._gen_class_value(_member_name), 'dv'
                if self._seg_reg_key(_member_name, _mod_name) in self._segments:
                    _seg_params = self._segments[self._seg_reg_key(_member_name, _mod_name)] or []
                    if len(_seg_params) == 0:
                        _prev_mod = self._current_module
                        self._current_module = _mod_name
                        try:
                            return self._gen_typed_segment_call(_member_name, [], None)
                        finally:
                            self._current_module = _prev_mod
                    # 非零参段作为属性读取 → 函数值（可存变量再调用：f = 模块.段; f(...)）
                    return self._gen_qualified_segment_function_value(_mod_name, _member_name), 'dv'
                # 兼容：仍按模块作用域解析零参段（如别名再导出链）
                _prev_mod = self._current_module
                self._current_module = _mod_name
                try:
                    if self._local_seg_key(_member_name) in self._segments:
                        _seg_params2 = self._segments[self._local_seg_key(_member_name)] or []
                        if len(_seg_params2) == 0:
                            return self._gen_typed_segment_call(_member_name, [], None)
                finally:
                    self._current_module = _prev_mod
        obj_dv, _ = self._gen_expression(expr.obj)
        member = expr.property_name
        if member == '长度' or member == 'len' or member == '大小' or member == 'size':
            slot = self._store_dv(obj_dv)
            i64_val = self.new_register()
            self.emit(f'{i64_val} = call i64 @dv_len(ptr {slot})')
            return self._create_int_dv(i64_val), 'dv'
        obj_slot = self._store_dv(obj_dv)
        member_reg = self.gen_string_constant(member)
        result_slot = self._new_dv_slot()
        # L-203：运行时分派——dict（type 7）走 dv_dict_get，其余走 dv_class_get_member
        self.emit(f'call void @dv_property_get(ptr {result_slot}, ptr {obj_slot}, ptr {member_reg})')
        return self._load_dv(result_slot), 'dv'

    def _segment_return_class(self, module_name, raw_name, _depth=0):
        """T-0956：段函数若直接 `返回 <类名>`（如 Gate0 codecs 工厂返回增量解码器类），
        静态推断其返回的类名，用于链式调用结果的方法分派。"""
        if _depth > 8:
            return None
        resolved = self._resolve_import_chain(module_name, raw_name) if module_name else None
        if resolved is not None:
            module_name, raw_name = resolved
        key = self._seg_reg_key(raw_name, module_name)
        if key not in self._segment_bodies:
            key = self._seg_reg_key(raw_name, None)
        body = self._segment_bodies.get(key)
        if body is None:
            return None
        return self._scan_body_return_class(body, _depth)

    def _scan_body_return_class(self, stmts, _depth=0):
        if not stmts or _depth > 8:
            return None
        for st in stmts:
            if isinstance(st, ast.ReturnStatement) and st.value is not None:
                c = self._infer_class_value_expr(st.value, _depth + 1)
                if c:
                    return c
            for attr in ('body', 'then_body', 'else_body', 'try_body',
                         'catch_body', 'finally_body'):
                sub = getattr(st, attr, None)
                if isinstance(sub, list):
                    c = self._scan_body_return_class(sub, _depth + 1)
                    if c:
                        return c
        return None

    def _infer_class_value_expr(self, expr, _depth=0):
        """静态推断表达式结果是否为“类值”（返回类名，否则 None）。"""
        if expr is None or _depth > 12:
            return None
        if isinstance(expr, (ast.Identifier, ast.SegmentName)):
            name = expr.name
            if name in self._local_vars or name in self._current_func_params:
                return self._var_class_values.get(name)
            if name in self._classes:
                return name
            if name in self._imports:
                _m, _o = self._imports[name]
                if self._class_in_module(_o, _m):
                    return _o
            return None
        if isinstance(expr, ast.PropertyAccess):
            if isinstance(expr.obj, ast.Identifier):
                mod = expr.obj.name
                member = expr.property_name
                if (mod in self._imported_modules
                        and mod not in self._local_vars
                        and mod not in self._current_func_params
                        and self._class_in_module(member, mod)):
                    return member
            return None
        if isinstance(expr, ast.FunctionCall):
            return self._infer_call_returns_class(expr, _depth + 1)
        return None

    def _segment_return_class_from_callee(self, expr, _depth=0):
        """静态推断“调用 expr 这个函数值”所返回的类名（函数返回类值）。"""
        if expr is None or _depth > 12:
            return None
        if isinstance(expr, (ast.Identifier, ast.SegmentName)):
            name = expr.name
            if name in self._local_vars or name in self._current_func_params:
                return self._var_func_return_class.get(name)
            if name in self._imports:
                _m, _o = self._imports[name]
                if self._resolve_import_chain(_m, _o) is not None or \
                        self._seg_reg_key(_o, _m) in self._segments:
                    return self._segment_return_class(_m, _o, _depth + 1)
            if self._lookup_nested_seg(name) is not None or \
                    self._local_seg_key(name) in self._segments:
                return self._segment_return_class(self._current_module, name, _depth + 1)
            return None
        if isinstance(expr, ast.PropertyAccess):
            if isinstance(expr.obj, ast.Identifier):
                mod = expr.obj.name
                member = expr.property_name
                if (mod in self._imported_modules
                        and mod not in self._local_vars
                        and mod not in self._current_func_params
                        and self._seg_reg_key(member, mod) in self._segments):
                    return self._segment_return_class(mod, member, _depth + 1)
            return None
        return None

    def _infer_call_returns_class(self, call_expr, _depth=0):
        """静态推断 call_expr 的返回值是否为类值（返回类名，否则 None）。

        - `f(...)`（f 为返回类的段/变量）→ 类名；
        - `工厂(...)(...)`：内层返回类值，外层是类构造 → 结果为实例，不是类值（None）。
        """
        if not isinstance(call_expr, ast.FunctionCall) or _depth > 12:
            return None
        callee = call_expr.name
        if isinstance(callee, (ast.Identifier, ast.SegmentName, ast.PropertyAccess)):
            return self._segment_return_class_from_callee(callee, _depth + 1)
        return None

    def _infer_expr_instance_class(self, expr, _depth=0):
        """静态推断构造表达式产出的实例类名。"""
        if expr is None or _depth > 12:
            return None
        if isinstance(expr, ast.NewExpression) or (
                hasattr(ast, 'ClassInstantiation') and isinstance(expr, ast.ClassInstantiation)):
            cn = getattr(expr, 'class_name', None) or getattr(expr, 'name', None)
            if cn in self._var_class_values:
                return self._var_class_values.get(cn)
            if cn in self._classes:
                return cn
            if cn in self._imports:
                _m, _o = self._imports[cn]
                if self._class_in_module(_o, _m):
                    return _o
            return None
        if isinstance(expr, ast.FunctionCall):
            callee = expr.name
            # 直接类名/类值变量/返回类值的调用作为 callee → 构造该类的实例
            if isinstance(callee, (ast.Identifier, ast.SegmentName, ast.PropertyAccess)):
                c = self._infer_class_value_expr(callee, _depth + 1)
                if c:
                    return c
            # 链式：callee 本身是返回类值的调用（工厂(...)()）
            if isinstance(callee, ast.FunctionCall):
                c = self._infer_call_returns_class(callee, _depth + 1)
                if c:
                    return c
        return None

    def _infer_func_return_class_from_value(self, expr, _depth=0):
        """静态推断赋值 RHS 是否是“返回类值的函数值”（用于变量 f 后调用）。"""
        if expr is None or _depth > 12:
            return None
        if isinstance(expr, (ast.Identifier, ast.SegmentName, ast.PropertyAccess)):
            return self._segment_return_class_from_callee(expr, _depth + 1)
        return None

    def _note_instance_class(self, name: str, value_expr) -> None:
        """R125-A2：记录/清除局部变量的类实例来源。

        `设 c 为 新建 X()` → 记 c -> X；其它赋值（容器/标量/列表字面量）→ 清除，
        防止旧跟踪把后续容器变量误判成类实例。内置容器构造（新建 列表/字典/list/dict）
        不算类实例。T-0956：扩展动态构造（类值变量/工厂返回类链式构造）与
        可调用值变量（类值/返回类的函数值）的静态追踪。
        """
        cls = getattr(value_expr, 'class_name', None) if value_expr is not None else None
        if cls and cls not in ('列表', 'list', '字典', 'dict'):
            if cls in self._var_class_values:
                cls = self._var_class_values.get(cls)
            self._instance_classes[name] = cls
        else:
            inferred_cls = self._infer_expr_instance_class(value_expr)
            if inferred_cls and inferred_cls not in ('列表', 'list', '字典', 'dict'):
                self._instance_classes[name] = inferred_cls
            else:
                self._instance_classes.pop(name, None)
        cls_val = self._infer_class_value_expr(value_expr)
        if cls_val:
            self._var_class_values[name] = cls_val
        else:
            self._var_class_values.pop(name, None)
        fn_ret_cls = self._infer_func_return_class_from_value(value_expr)
        if fn_ret_cls:
            self._var_func_return_class[name] = fn_ret_cls
        else:
            self._var_func_return_class.pop(name, None)

    def _class_defines_method(self, class_name: str, method_name: str,
                              _seen=None) -> bool:
        """R125-A2：类（含 superclasses 继承链）是否定义了名为 method_name 的方法。"""
        if _seen is None:
            _seen = set()
        if class_name in _seen:
            return False
        _seen.add(class_name)
        cls_def = self._classes.get(class_name)
        if cls_def is None:
            return False
        for method in getattr(cls_def, 'methods', []) or []:
            if getattr(method, 'name', None) == method_name:
                return True
        for sup in getattr(cls_def, 'superclasses', []) or []:
            if self._class_defines_method(sup, method_name, _seen):
                return True
        return False

    def _recv_is_instance_method(self, prop, method_name: str) -> bool:
        """R125-A2：接收者是否为「已跟踪的类实例变量，且该类（含继承链）定义了此方法」。

        只对无点单级变量判定（`设 c 为 新建 X()` 的 c）。带点字段（己.数据 /
        parser 拍平的 `甲.乙` Identifier）与嵌套属性不在此列——容器字段的
        mutating builtin 写回语义（SSE 空行边界根因）原样保留。

        两个调用点的分派语义：
        - `_gen_typed_method_call`：为真则跳过 `_gen_typed_builtin`，落入
          dv_call_method 类方法通路（该通路自带 `_persist_to_receiver` 写回）；
        - `_gen_statement` 语句级 `x.清空()`：为真则**不把方法返回值写回变量**
          ——类方法返回值不是接收者本身，写回会把实例整个顶掉；接收者写回由
          dv_call_method 通路内部完成。
        """
        recv = prop.obj
        if not isinstance(recv, ast.Identifier) or '.' in recv.name:
            return False
        if recv.name in ('自', '己', 'self'):
            # R146-A 命名截胡治理（L-198 残余）：类方法体内 `己.写()` 等——若当前类定义了
            # 该同名方法，应走类方法而非被文件句柄/内置 mutating 名（dv_file_write 等）截胡。
            # 此前此处直接返回 False，导致 self 接收者的同名方法被内置分派吞掉。
            # R164-A（L-198 收口）：补 `自`——light 方法首参约定名 `自` 与 `己` 在
            # 方法入口共用同一槽位（见 _gen_typed_method 自身形参名绑定处），但本判定
            # 此前只认 `己/self`，于是 `等待 自.写(9)` 的 `自` 接收器漏过保护。
            if self._current_class is None:
                return False
            return self._class_defines_method(self._current_class, method_name)
        cls = self._instance_classes.get(recv.name)
        if cls is None:
            return False
        return self._class_defines_method(cls, method_name)

    def _recv_is_field(self, prop) -> bool:
        """接收者是否是需要写回的实例字段。

        light parser 把属性链拍平：
        - `己.数据` 作为接收者 → Identifier('己.数据')（带点）
        - `己.数据` 作为单级 PropertyAccess → PropertyAccess(obj=Identifier('己'), '数据')
        两者都表示「实例字段」，需要把 realloc 后的对象写回字段。
        """
        recv = prop.obj
        if isinstance(recv, ast.Identifier):
            # 带点（己.数据）= 实例字段；无点（栈）= 局部变量参数。
            # 两者都是可写回接收者：_persist_to_receiver 的情况一/二分别处理，
            # 不写回则跨调用累积丢失（数据结构轻量 入栈/出栈 的 栈 参数根因）。
            return True
        if isinstance(recv, ast.PropertyAccess) and isinstance(recv.obj, ast.Identifier):
            return True
        # R132-B（L-188）：接收者是索引访问（如 `嵌套[0].追加(9)`）——
        # dv_list_get 返回深拷贝副本，必须让 mutating 方法走内置分派，
        # 再由 _persist_to_receiver 沿 lvalue 链写回根变量。
        if isinstance(recv, ast.IndexAccess):
            return True
        return False

    def _persist_to_receiver(self, prop, value_reg: str) -> None:
        """方法调用后，把被重分配（realloc）的接收者写回到它的来源槽位。

        light 的 parser 把属性链拍平：
        - 单级变量（如 `局`）→ Identifier（无点）
        - 单级字段（如 `己.数据`）→ Identifier（带点，形如 `己.数据`）
        - 方法调用接收者 `己.方法()` → PropertyAccess(obj=Identifier('己'), property_name='方法')
        - 字段方法 `己.数据.追加()` → PropertyAccess(obj=Identifier('己.数据'), property_name='追加')

        本方法覆盖：
        - 单级变量：写回变量（set_var）。
        - 单级字段（带点 Identifier / 单级 PropertyAccess）：dv_class_set_member 写回
          字段并刷新属主（己/局），否则跨调用累积丢失（SSE 空行边界 0 事件根因）。
        其它形式（嵌套字段、表达式结果等）无法写回，跳过。

        prop 为 FunctionCall 的 name（PropertyAccess）；value_reg 为更新后的
        接收者 dv 寄存器（可能已被 realloc）。
        """
        recv = prop.obj

        # 情况一：单级变量（无点 Identifier），如 `局`
        if isinstance(recv, ast.Identifier) and '.' not in recv.name:
            obj_name = recv.name
            set_name = '己' if (self._method_result_ptr is not None and obj_name in ('self', '己')) else obj_name
            self.set_var(set_name, value_reg)
            return

        # 情况二：单级字段（parser 拍平为带点 Identifier，如 `己.数据`）
        if isinstance(recv, ast.Identifier) and '.' in recv.name:
            owner_name, field_name = recv.name.split('.', 1)
            if '.' in field_name:
                return  # 暂不支持更深嵌套（己.数据.子字段）
            set_owner_name = '己' if (self._method_result_ptr is not None and owner_name in ('self', '己')) else owner_name
            owner_dv = self.get_var(set_owner_name)
            if owner_dv is None:
                owner_dv, _ = self._gen_expression(ast.Identifier(name=owner_name))
            owner_slot = self._store_dv(owner_dv)
            member_reg = self.gen_string_constant(field_name)
            value_slot = self._store_dv(value_reg)
            self.emit(f'call void @dv_class_set_member(ptr {owner_slot}, ptr {member_reg}, ptr {value_slot})')
            updated_owner = self._load_dv(owner_slot)
            self.set_var(set_owner_name, updated_owner)
            return

        # 情况三：单级字段以 PropertyAccess 形式（如 `己.数据`）—— 备用分支
        if isinstance(recv, ast.PropertyAccess) and isinstance(recv.obj, ast.Identifier):
            owner_name = recv.obj.name
            field_name = recv.property_name
            set_owner_name = '己' if (self._method_result_ptr is not None and owner_name in ('self', '己')) else owner_name
            owner_dv = self.get_var(set_owner_name)
            if owner_dv is None:
                owner_dv, _ = self._gen_expression(recv.obj)
            owner_slot = self._store_dv(owner_dv)
            member_reg = self.gen_string_constant(field_name)
            value_slot = self._store_dv(value_reg)
            self.emit(f'call void @dv_class_set_member(ptr {owner_slot}, ptr {member_reg}, ptr {value_slot})')
            updated_owner = self._load_dv(owner_slot)
            self.set_var(set_owner_name, updated_owner)
            return

        # 情况四（R132-B / L-188）：接收者是索引访问（如 `嵌套[0].追加(9)`）。
        # 嵌套下标读-改-写回此前丢失：dv_list_get 返回深拷贝副本，副本上的
        # 修改没人写回宿主。这里复用 _gen_typed_index_assign 沿 lvalue 链把
        # mutating 方法返回的新容器逐层写回，直到根变量整体重绑定。
        if isinstance(recv, ast.IndexAccess):
            self._gen_typed_index_assign(recv, value_reg)
            return

        # 其它来源（嵌套属性、函数调用结果等）无法写回，跳过
        return

    def _gen_typed_method_call(self, expr: ast.FunctionCall) -> Tuple[str, str]:
        """处理 obj.方法(args) - FunctionCall with PropertyAccess name"""
        prop = expr.name  # PropertyAccess
        method_name = prop.property_name

        # T6B：sys.stderr.write(文本) / sys.stderr.flush() 链级改写。
        # 事件总线（A3-7）在错误隔离路径写 `sys.stderr.write(...)。sys.stderr.flush()。`
        # —— Python 腿绑定真 sys（对象属性链天然成立）；原生腿的模块只有「段落」
        # 没有属性值，`sys.stderr` 无法表达。这里在**求值接收者之前**拦截这条链：
        #   write(文本) -> dv_println（原生无 stderr 通道，回落 stdout，边界见交付报告）
        #   flush()     -> no-op（dv_println 无缓冲）
        if (isinstance(prop.obj, ast.PropertyAccess)
                and isinstance(prop.obj.obj, ast.Identifier)
                and prop.obj.obj.name == 'sys'
                and prop.obj.property_name == 'stderr'
                and method_name in ('write', 'flush')):
            if method_name == 'write' and expr.arguments:
                arg_dv, _ = self._gen_expression(expr.arguments[0])
                slot = self._store_dv(arg_dv)
                self.emit(f'call void @dv_println(ptr {slot})')
            return self._create_int_dv('0'), 'dv'

        # 检测是否是 super 调用（父.方法() 或 super.方法()）
        is_super_call = False
        if isinstance(prop.obj, ast.Identifier):
            obj_name = prop.obj.name
            if obj_name in ('super()', '父', 'super'):
                is_super_call = True
        
        if is_super_call and self._current_class is not None:
            # super 调用：使用 dv_call_super_method
            self_dv = self.get_var('己')
            if self_dv is None:
                return self._create_int_dv('0'), 'dv'
            
            obj_slot = self._self_lvalue_slot()
            method_name_reg = self.gen_string_constant(method_name)
            class_name_reg = self.gen_string_constant(self._current_class)
            
            num_args = len(expr.arguments)
            result_slot = self._new_dv_slot()
            num_args_i32 = self.new_register()
            self.emit(f'{num_args_i32} = add i32 0, {num_args}')
            
            if num_args == 0:
                self.emit(f'call void @dv_call_super_method(ptr {result_slot}, ptr {obj_slot}, ptr {class_name_reg}, ptr {method_name_reg}, ptr null, i32 {num_args_i32})')
            else:
                stack_save = self.new_register()
                self.emit(f'{stack_save} = call ptr @llvm.stacksave()')
                args_array = self.new_register()
                self.emit(f'{args_array} = alloca {LIGHTVALUE_STRUCT}, i32 {num_args}')
                
                for i, arg in enumerate(expr.arguments):
                    arg_dv, _ = self._gen_expression(arg)
                    arg_elem_ptr = self.new_register()
                    self.emit(f'{arg_elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {args_array}, i32 {i}')
                    self.emit(f'store {LIGHTVALUE_STRUCT} {arg_dv}, ptr {arg_elem_ptr}')
                
                self.emit(f'call void @dv_call_super_method(ptr {result_slot}, ptr {obj_slot}, ptr {class_name_reg}, ptr {method_name_reg}, ptr {args_array}, i32 {num_args_i32})')
                self.emit(f'call void @llvm.stackrestore(ptr {stack_save})')
            
            # 更新己变量
            updated_obj = self._load_dv(obj_slot)
            self.set_var('己', updated_obj)
            
            return self._load_dv(result_slot), 'dv'
        
        # _light_builtin 模块点访问：`_light_builtin.删除文件(路径)` 按名转发内置
        # （对齐转译腿 `_light_builtin.删除文件` -> `删除文件` 语义）。不把
        # `_light_builtin` 当接收者传参——它在原生腿只是模块名，求值成字符串会让
        # 内置分支把第一个参数取错（试图删除名为 "_light_builtin" 的文件）。
        if isinstance(prop.obj, ast.Identifier) and prop.obj.name == '_light_builtin':
            args_dv = []
            kw_values = {}
            for arg in expr.arguments:
                if isinstance(arg, ast.KeywordArg):
                    kw_values[arg.name] = self._gen_expression(arg.value)[0]
                else:
                    args_dv.append(self._gen_expression(arg)[0])
            if kw_values:
                args_dv = self._merge_kwargs(method_name, args_dv, kw_values)
            # T-1093：`_light_builtin.新建()` 等 8 个打开标志常量先于通用内置分发
            # （否则 新建 会被下面的列表构造分支劫持成空列表）。
            _flag_res = self._gen_open_flag_const(method_name)
            if _flag_res is not None:
                return _flag_res
            builtin_result = self._gen_typed_builtin(method_name, args_dv)
            if builtin_result is not None:
                return builtin_result
            self._reject_unknown_call(method_name, expr, kind='模块点访问')

        # T-0609：`bytes.fromhex(hx)`（对齐 CPython bytes.fromhex）。`bytes` 在原生腿
        # 不是变量、也没有模块对象 —— 必须在求值接收者之前拦截，否则会报
        # 「未定义变量 bytes」。空参 → 空 bytes；实参按只读值解引用。
        if isinstance(prop.obj, ast.Identifier) and prop.obj.name in ('bytes', '字节') \
                and method_name in ('fromhex', '从十六进制'):
            if expr.arguments:
                _hex_dv = self._gen_expression(expr.arguments[0])[0]
                return self._call_dv_func('dv_bytes_from_hex',
                                          self._deref_value(_hex_dv)), 'dv'
            return self._call_dv_func('dv_bytes_from_hex', 'ptr null'), 'dv'

        obj_dv, _ = self._gen_expression(prop.obj)

        # 检查是否是 类名.方法名() 形式的调用（通过类名调用类方法/静态方法）
        # T-1341：局部变量与类同名时（`设 流发送器 为 新建 流发送器(连接)`）
        # 必须先按实例方法走 dv_call_method；否则被当 `类名.静态方法` 调
        # dv_call_class_method，缺实例实参 → 静默返回空（HTTP 流式响应里
        # `流发送器.发(...)` 不发送任何 chunk，客户端见 200 OK + 空响应体）。
        if isinstance(prop.obj, ast.Identifier):
            obj_name = prop.obj.name
            if obj_name in self._classes and not self._ident_bound_as_value(obj_name):
                # 这是通过类名调用方法，先判断方法类型
                class_name = obj_name
                cls_def = self._classes[class_name]
                method_type = 'instance'
                # 在类的方法中查找
                for method in getattr(cls_def, 'methods', []) or []:
                    if method.name == method_name:
                        method_type = self._get_method_type(method)
                        break
                
                class_name_reg = self.gen_string_constant(class_name)
                method_name_reg = self.gen_string_constant(method_name)
                
                num_args = len(expr.arguments)
                result_slot = self._new_dv_slot()
                num_args_i32 = self.new_register()
                self.emit(f'{num_args_i32} = add i32 0, {num_args}')
                
                if num_args == 0:
                    if method_type == 'static':
                        self.emit(f'call void @dv_call_static_method(ptr {result_slot}, ptr {class_name_reg}, ptr {method_name_reg}, ptr null, i32 {num_args_i32})')
                    else:
                        self.emit(f'call void @dv_call_class_method(ptr {result_slot}, ptr {class_name_reg}, ptr {method_name_reg}, ptr null, i32 {num_args_i32})')
                else:
                    stack_save = self.new_register()
                    self.emit(f'{stack_save} = call ptr @llvm.stacksave()')
                    args_array = self.new_register()
                    self.emit(f'{args_array} = alloca {LIGHTVALUE_STRUCT}, i32 {num_args}')
                    
                    _cls_arg_asts = []
                    for i, arg in enumerate(expr.arguments):
                        arg_dv, _ = self._gen_expression(arg)
                        _cls_arg_asts.append(arg)
                        arg_elem_ptr = self.new_register()
                        self.emit(f'{arg_elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {args_array}, i32 {i}')
                        self.emit(f'store {LIGHTVALUE_STRUCT} {arg_dv}, ptr {arg_elem_ptr}')
                    
                    if method_type == 'static':
                        self.emit(f'call void @dv_call_static_method(ptr {result_slot}, ptr {class_name_reg}, ptr {method_name_reg}, ptr {args_array}, i32 {num_args_i32})')
                    else:
                        self.emit(f'call void @dv_call_class_method(ptr {result_slot}, ptr {class_name_reg}, ptr {method_name_reg}, ptr {args_array}, i32 {num_args_i32})')
                    # T-1036：类方法/静态方法形参写回调用侧（须在 stackrestore 前）
                    self._emit_args_writeback(args_array, _cls_arg_asts, num_args)
                    self.emit(f'call void @llvm.stackrestore(ptr {stack_save})')
                
                return self._load_dv(result_slot), 'dv'

        # 模块名.段落名(...) —— 模块级导入后通过模块名调用段函数。
        # 多模块编译时所有段都在同一个 codegen 中，直接分派到 _seg_f*，
        # 不走 dv_call_method（运行时无法解析段函数名，返回 null）。
        # (R10-11a 打回修复 f598a7b2，此处分派未合入 main，一并补回)
        if isinstance(prop.obj, ast.Identifier):
            obj_name = prop.obj.name
            # T-0956：模块名.类名(...) → 类值构造实例（module 属性类调用）
            if obj_name in self._imported_modules and self._class_in_module(method_name, obj_name):
                _mc_args = []
                _mc_kw = {}
                _mc_plain = []
                for _a in expr.arguments:
                    if isinstance(_a, ast.KeywordArg):
                        self._put_kwarg(_mc_kw, _a.name,
                                        self._gen_expression(_a.value)[0],
                                        "%s.%s" % (obj_name, method_name))
                    else:
                        _mc_args.append(self._gen_expression(_a)[0])
                        _mc_plain.append(_a)
                if _mc_kw:
                    _mc_args = self._merge_kwargs(method_name, _mc_args, _mc_kw,
                                                  class_name=method_name)
                    _mc_plain = None
                _callee_cls = self._gen_class_value(method_name)
                return self._gen_function_value_call(_callee_cls, _mc_args, _mc_plain, expr)
            # T9A：模块名.段落名 调用时，按 obj_name 作为模块名查找段定义
            _module_seg_name = method_name
            if obj_name in self._imported_modules and self._seg_reg_key(_module_seg_name, obj_name) not in self._segments:
                # T-1036：Python 风格模块函数名（如 stdlib/模式校验.light 的
                # `导入 re` + `re.search(...)`）映射到 light 门面导出的中文段名；
                # 此前直接落 dv_call_method 对非类对象返回 null，pattern 校验恒误报。
                _py_alias = {
                    'search': 're_搜索',
                    'match': 're_匹配',
                    'fullmatch': 're_完全匹配',
                    'findall': 're_查找所有',
                    'split': 're_分割',
                    'escape': 're_转义',
                    'compile': 're_编译',
                }.get(method_name) if obj_name == 're' else None
                if _py_alias and self._seg_reg_key(_py_alias, obj_name) in self._segments:
                    _module_seg_name = _py_alias

            if obj_name in self._imported_modules and self._seg_reg_key(_module_seg_name, obj_name) in self._segments:
                # 临时切换当前模块以解析到目标模块的段
                _prev = self._current_module
                self._current_module = obj_name
                try:
                    # R117-B：与 _gen_typed_function_call 同口径处理关键字参数——
                    # `json.dumps(记录, ensure_ascii=False)`（JSONL.light:57）走的
                    # 正是这条「模块名.段落名」通路，此前对每个实参无差别
                    # _gen_expression，KeywordArg 直接炸在表达式链尾。
                    _m_args = []
                    _m_kw = {}
                    _m_plain = []
                    for _a in expr.arguments:
                        if hasattr(ast, 'KeywordArg') and isinstance(_a, ast.KeywordArg):
                            _m_kw[_a.name] = self._gen_expression(_a.value)[0]
                        else:
                            _m_args.append(self._gen_expression(_a)[0])
                            _m_plain.append(_a)
                    if _m_kw:
                        _m_args = self._merge_kwargs(_module_seg_name, _m_args, _m_kw)
                        _m_plain = None
                    return self._gen_typed_segment_call(_module_seg_name, _m_args, _m_plain)
                finally:
                    self._current_module = _prev

        # 先检查是否是内置方法（列表、字符串等）
        # 内置方法调用：把对象作为第一个参数传给内置函数
        args_dv = [obj_dv]
        kw_values = {}
        method_arg_asts = []
        for arg in expr.arguments:
            if isinstance(arg, ast.KeywordArg):
                kw_values[arg.name] = self._gen_expression(arg.value)[0]
            else:
                args_dv.append(self._gen_expression(arg)[0])
                method_arg_asts.append(arg)
        if kw_values:
            args_dv = self._merge_kwargs(method_name, args_dv, kw_values)
            # 关键字参数重排后位置不再与 AST 对齐 → 放弃方法实参写回（同段落口径）
            method_arg_asts = None

        # 内置 mutating 方法名单（R125-A2 自下方 builtin 分派处上移复用）
        # L-186（R131-C）：补 `排序`/`反转`（同源理由见 5694 处注释）。此处名单决定
        # ① 类实例自带同名方法时是否让位给类方法（R125-A2 保护仍在），② 接收者是
        # 实例字段（己.数据）时是否把返回的**新列表**写回字段（4258）。
        mutating_methods = {'追加', 'append', '清空', 'clear', '设置', 'set', '插入', 'insert', '删除', 'remove', '弹出', 'pop', '移除', '弹栈',
                            '排序', 'sort', '反转', 'reverse'}
        # R125-A2：接收者是已跟踪的类实例变量、且方法名在该类继承链上有定义
        # ⇒ 优先走类方法（dv_call_method），不被内置 mutating 分派截胡——
        # 此前 `obj.清空()`（自定义类同名方法）被截胡成 dv_list_clear（转译腿正确、
        # 原生腿错误的根因）。收窄前提保留在 _recv_is_instance_method：只认无点
        # Identifier 接收器，容器字段（己.数据）不在跟踪名单里，写回语义原样保留。
        # R164-A（L-198 收口）：把「优先类方法」从 mutating_methods 名单扩到全部
        # 内置名。名单时代 `写/关闭/读` 等文件句柄内置不在名单里，于是类同名方法
        # `自.写(9)` 仍被 dv_file_write 截胡成静默空操作（实例属性从未被写）。
        # 前提不变——只有「接收器被跟踪为类实例且该类真定义了同名方法」才让位给
        # 类方法；文件句柄变量（打开文件() 产物，无 class_name）不在跟踪名单，
        # 其 写/关闭 分派行为不受影响。
        走类方法 = self._recv_is_instance_method(prop, method_name)

        # L-077：`.弹栈()` 的返回值是被弹的元素，不是新列表——写回接收者的
        # 新列表由 builtin 内部无法完成（那里拿不到接收者槽位），因此在这里
        # 单独分派：先求被弹值，再单独生成移除后的新列表并写回。
        # R125-A2：类实例自带 弹栈 方法时让位给类方法（走类方法分支）。
        # R132-B（L-190）：条件从 `not expr.arguments` 放宽——有参 `.弹出(i)`
        # 也要走这条通路，否则 _gen_typed_builtin 返回「被弹元素」会被
        # _gen_statement 写回变量绑定，把列表整个顶成被弹的值。
        if method_name in ('弹栈', 'pop', '弹出', '列表弹出', 'list_pop') and not 走类方法:
            slot0 = self._store_dv(obj_dv)
            size = self.new_register()
            self.emit(f'{size} = call i64 @dv_len(ptr {slot0})')
            last = self.new_register()
            self.emit(f'{last} = sub i64 {size}, 1')
            val_slot = self._new_dv_slot()
            idx_expr = f'{last}' if not expr.arguments else None
            if expr.arguments:
                idx_dv, _ = self._gen_expression(expr.arguments[0])
                idx_i64 = self.new_register()
                self.emit(f'{idx_i64} = extractvalue {LIGHTVALUE_STRUCT} {idx_dv}, 1')
                self.emit(f'call void @dv_list_get(ptr {val_slot}, ptr {slot0}, i64 {idx_i64})')
                newlist = self._call_dv_func('dv_list_remove', obj_dv, f'i64 {idx_i64}')
            else:
                self.emit(f'call void @dv_list_get(ptr {val_slot}, ptr {slot0}, i64 {last})')
                newlist = self._call_dv_func('dv_list_remove', obj_dv, f'i64 {last}')
            if self._recv_is_field(prop):
                self._persist_to_receiver(prop, newlist)
            elif isinstance(prop.obj, ast.Identifier):
                self.set_var(prop.obj.name, newlist)
            return self._load_dv(val_slot), 'dv'

        builtin_result = None if 走类方法 else self._gen_typed_builtin(method_name, args_dv)
        if builtin_result is not None:
            result_reg, _ = builtin_result
            # 内置 mutating 方法（追加/插入/删除/设置…）会把接收者 realloc 成新对象
            # 并以返回值给出。若接收者是实例字段（己.数据），必须把新对象写回字段，
            # 否则跨调用累积丢失（SSE 空行边界产出 0 事件的根因）。
            if method_name in mutating_methods and self._recv_is_field(prop):
                self._persist_to_receiver(prop, result_reg)
            return result_reg, 'dv'

        # 否则使用 dv_call_method 调用类方法
        # 己/self 方法调用：直接取接收者 lvalue 槽位，避免复制出共享缓冲的副本
        # 导致被调方法内 dv_class_set_member 释放后原 self 悬空（use-after-free）。
        # R164-A：`自` 与 `己` 共用同一槽位，一并走 lvalue 通路（L-198 收口）。
        if isinstance(prop.obj, ast.Identifier) and prop.obj.name in ('自', '己', 'self'):
            obj_slot = self._self_lvalue_slot()
        else:
            obj_slot = self._store_dv(obj_dv)
        method_name_reg = self.gen_string_constant(method_name)

        # R117-B：dv_call_method 通路也按「关键字参数重排后」的实参建数组——
        # 上面 args_dv 已把 kw_values 折进位置参数，这里必须复用它而不是再对
        # expr.arguments 逐个 _gen_expression（KeywordArg 会炸在表达式链尾，
        # 且 num_args 会把关键字参数重复计数）。args_dv[0] 是接收者。
        num_args = len(args_dv) - 1
        result_slot = self._new_dv_slot()
        num_args_i32 = self.new_register()
        self.emit(f'{num_args_i32} = add i32 0, {num_args}')

        if num_args == 0:
            self.emit(f'call void @dv_call_method(ptr {result_slot}, ptr {obj_slot}, ptr {method_name_reg}, ptr null, i32 {num_args_i32})')
        else:
            stack_save = self.new_register()
            self.emit(f'{stack_save} = call ptr @llvm.stacksave()')
            args_array = self.new_register()
            self.emit(f'{args_array} = alloca {LIGHTVALUE_STRUCT}, i32 {num_args}')

            for i, arg_dv in enumerate(args_dv[1:]):
                arg_elem_ptr = self.new_register()
                self.emit(f'{arg_elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {args_array}, i32 {i}')
                self.emit(f'store {LIGHTVALUE_STRUCT} {arg_dv}, ptr {arg_elem_ptr}')

            self.emit(f'call void @dv_call_method(ptr {result_slot}, ptr {obj_slot}, ptr {method_name_reg}, ptr {args_array}, i32 {num_args_i32})')
            # T-1036：类方法形参写回调用侧（须在 stackrestore 前，同段落调用）
            self._emit_args_writeback(args_array, method_arg_asts, num_args)
            self.emit(f'call void @llvm.stackrestore(ptr {stack_save})')
        
        # dv_call_method 会就地重分配接收者缓冲，obj_slot 即更新后的接收者。
        # 把其写回到来源（局部变量 或 实例字段）；非 lvalue 来源则跳过。
        self._persist_to_receiver(prop, self._load_dv(obj_slot))

        return self._load_dv(result_slot), 'dv'

    def _gen_self_method_call(self, method_name: str, args: List[str], arg_asts=None) -> Tuple[str, str]:
        """方法内部己.方法名(...) —— 对己对象调方法（dv_call_method）。

        与 _gen_typed_method_call 的通用分支共用同一套发射逻辑；调用方保证
        self._method_result_ptr 非空且 己 槽位存在。args 已经是求值后的 dv 寄存器。
        arg_asts：与 args 对齐的实参 AST，用于返回后把被调方写回 %args[i] 的
        容器/值搬回调用方变量槽（T-1036：类方法形参写回，与段落调用同口径）。
        """
        self_dv = self.get_var('己')
        obj_slot = self._self_lvalue_slot()
        method_name_reg = self.gen_string_constant(method_name)

        num_args = len(args)
        result_slot = self._new_dv_slot()
        num_args_i32 = self.new_register()
        self.emit(f'{num_args_i32} = add i32 0, {num_args}')

        if num_args == 0:
            self.emit(f'call void @dv_call_method(ptr {result_slot}, ptr {obj_slot}, ptr {method_name_reg}, ptr null, i32 {num_args_i32})')
        else:
            stack_save = self.new_register()
            self.emit(f'{stack_save} = call ptr @llvm.stacksave()')
            args_array = self.new_register()
            self.emit(f'{args_array} = alloca {LIGHTVALUE_STRUCT}, i32 {num_args}')

            for i, arg_dv in enumerate(args):
                arg_elem_ptr = self.new_register()
                self.emit(f'{arg_elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {args_array}, i32 {i}')
                self.emit(f'store {LIGHTVALUE_STRUCT} {arg_dv}, ptr {arg_elem_ptr}')

            self.emit(f'call void @dv_call_method(ptr {result_slot}, ptr {obj_slot}, ptr {method_name_reg}, ptr {args_array}, i32 {num_args_i32})')
            # T-1036：方法形参写回调用侧（须在 stackrestore 前，同段落调用）
            self._emit_args_writeback(args_array, arg_asts, num_args)
            self.emit(f'call void @llvm.stackrestore(ptr {stack_save})')

        # dv_call_method 会重分配对象缓冲，写回己槽位
        updated_obj = self._load_dv(obj_slot)
        self.set_var('己', updated_obj)

        return self._load_dv(result_slot), 'dv'

    def _collect_default_fields(self, class_name, _seen=None):
        """T-0973：收集类（含父类）声明的字段节点，用于实例创建时写默认值。"""
        if _seen is None:
            _seen = set()
        if class_name in _seen:
            return []
        _seen.add(class_name)
        cls_def = self._classes.get(class_name)
        if cls_def is None:
            return []
        result = []
        for sup in (getattr(cls_def, 'superclasses', None) or []):
            sup_name = sup if isinstance(sup, str) else getattr(sup, 'name', None)
            if sup_name:
                result.extend(self._collect_default_fields(sup_name, _seen))
        for fld in (getattr(cls_def, 'fields', None) or []):
            result.append(fld)
        return result

    def _gen_typed_class_instantiation(self, expr) -> Tuple[str, str]:
        """生成类实例化 new ClassName(args)"""
        class_name = expr.class_name if hasattr(expr, 'class_name') else str(getattr(expr, 'name', 'object'))
        if class_name == '列表' or class_name == 'list':
            return self._call_dv_func('dv_list_new'), 'dv'
        if class_name == '字典' or class_name == 'dict':
            return self._call_dv_func('dv_dict_new'), 'dv'
        # T-0956：导入类的别名（新建 局部名(...)）→ 先解析回真实类名；
        # 已知类名优先走类实例化，避免同名局部变量（如 `设 流发送器 为 新建 流发送器(连接)`）
        # 在赋值右值阶段读到未初始化槽而被误当成变量类值分派。
        _is_known_class = class_name in self._classes
        if not _is_known_class and class_name in self._imports:
            _imp_mod, _imp_orig = self._imports[class_name]
            if self._class_in_module(_imp_orig, _imp_mod):
                class_name = _imp_orig
                _is_known_class = True
        # T-0956：`新建 k(...)` 的 k 是变量/形参（持有类值）→ 运行时可调用值分派，
        # 不再把变量名 k 当成真实类名建对象。
        if not _is_known_class and (class_name in self._local_vars or class_name in self._current_func_params):
            _callee_val = self.get_var(class_name)
            if _callee_val is not None:
                _dyn_args = []
                _dyn_kw = {}
                _dyn_plain = []
                for _a in (getattr(expr, 'arguments', None) or []):
                    if isinstance(_a, ast.KeywordArg):
                        self._put_kwarg(_dyn_kw, _a.name,
                                        self._gen_expression(_a.value)[0], class_name)
                    else:
                        _dyn_args.append(self._gen_expression(_a)[0])
                        _dyn_plain.append(_a)
                if _dyn_kw:
                    _dyn_cls = self._var_class_values.get(class_name)
                    _dyn_args = self._merge_kwargs(
                        class_name, _dyn_args, _dyn_kw,
                        class_name=_dyn_cls or class_name)
                    _dyn_plain = None
                return self._gen_function_value_call(_callee_val, _dyn_args, _dyn_plain, expr)
        
        name_reg = self.gen_string_constant(class_name)
        result_slot = self._new_dv_slot()
        self.emit(f'call void @dv_class_new_named(ptr {result_slot}, ptr {name_reg})')

        # T-0973：初始化类字段默认值（`设 超时连接 等于 10.0` 等）。
        # 旧实现只 dv_register_attr 注册字段名，dv_class_new_named 把所有属性
        # 初始值写成空串；实例化后未在「构造」里显式赋值的字段读到的是 "" 而不是
        # 声明默认值，导致 流式.HTTP客户端.超时连接 读到 "" → settimeout(0) →
        # 套接字非阻塞 → connect 返回 WSAEWOULDBLOCK/10035，最小驱动回环连接失败。
        # 先按「父类字段→本类字段」写入默认值，再调用构造覆盖。
        if class_name in self._classes:
            for field_decl in self._collect_default_fields(class_name):
                field_name = getattr(field_decl, 'name', None)
                default_expr = getattr(field_decl, 'default_value', None)
                if default_expr is None:
                    default_expr = getattr(field_decl, 'value', None)
                if not field_name or default_expr is None:
                    continue
                field_reg = self.gen_string_constant(field_name)
                default_dv, default_kind = self._gen_expression(default_expr)
                if default_kind != 'dv':
                    continue
                default_slot = self._store_dv(default_dv)
                self.emit(f'call void @dv_class_set_member(ptr {result_slot}, ptr {field_reg}, ptr {default_slot})')

        # 检测构造函数：原生 AST 的 cls_def.constructor 未被解析器填充，
        # 故回退到「构造函数命名约定」(构造/初始化/构) 扫描方法名——与 src 后端
        # _CTOR_NAMES 对齐。注意构造函数经方法循环已按其真实名（如「构造」）注册，
        # 这里必须用真实名发起调用；此前错用类名「盒」导致 dv_find_method 返回
        # NULL、构造静默不执行，对象字段停留在默认值（轻量 UTF8 解码器原生腿产空
        # 串的根因）。
        CTOR_NAMES = ('构造', '初始化', '构')
        has_ctor = False
        ctor_name = None
        if class_name in self._classes:
            cls_def = self._classes[class_name]
            constructor = getattr(cls_def, 'constructor', None)
            if constructor is not None:
                has_ctor = True
                # 构造函数经 _gen_global_init 注册时一律以「类名」为方法名
                # （见下方注册段 3778 行附近的 dv_register_method(cls_name)），
                # 与 constructor.name（可能被解析器规范化为 __init__）无关。
                # 此处必须用 class_name 发起调用，否则 dv_call_method 查不到
                # 该名、构造静默不执行，对象字段停留在默认值（原生腿类构造
                # 加属性用例产空串的根因）。
                ctor_name = class_name
            else:
                for m in (getattr(cls_def, 'methods', []) or []):
                    mn = getattr(m, 'name', None)
                    if mn in CTOR_NAMES:
                        has_ctor = True
                        ctor_name = mn
                        break

        if has_ctor:
            obj_dv = self._load_dv(result_slot)
            obj_slot = self._store_dv(obj_dv)
            ctor_name_reg = self.gen_string_constant(ctor_name if ctor_name else class_name)
            
            # T-1055：同样按构造形参名绑定关键字实参。此前直接遍历
            # expr.arguments 并丢掉 KeywordArg.name，换序关键字会静默串值。
            raw_args = getattr(expr, 'arguments', []) or []
            ctor_args = []
            ctor_kw = {}
            for _a in raw_args:
                if isinstance(_a, ast.KeywordArg):
                    self._put_kwarg(ctor_kw, _a.name,
                                    self._gen_expression(_a.value)[0],
                                    "new %s" % class_name)
                else:
                    ctor_args.append(self._gen_expression(_a)[0])
            if ctor_kw:
                ctor_args = self._merge_kwargs(ctor_name or class_name, ctor_args,
                                               ctor_kw, class_name=class_name)
            args = ctor_args
            num_args = len(args)
            ctor_result_slot = self._new_dv_slot()

            num_args_i32 = self.new_register()
            self.emit(f'{num_args_i32} = add i32 0, {num_args}')
            
            if num_args == 0:
                self.emit(f'call void @dv_call_method(ptr {ctor_result_slot}, ptr {obj_slot}, ptr {ctor_name_reg}, ptr null, i32 {num_args_i32})')
            else:
                stack_save = self.new_register()
                self.emit(f'{stack_save} = call ptr @llvm.stacksave()')
                args_array = self.new_register()
                self.emit(f'{args_array} = alloca {LIGHTVALUE_STRUCT}, i32 {num_args}')
                
                for i, arg_dv in enumerate(args):
                    arg_elem_ptr = self.new_register()
                    self.emit(f'{arg_elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {args_array}, i32 {i}')
                    self.emit(f'store {LIGHTVALUE_STRUCT} {arg_dv}, ptr {arg_elem_ptr}')
                
                self.emit(f'call void @dv_call_method(ptr {ctor_result_slot}, ptr {obj_slot}, ptr {ctor_name_reg}, ptr {args_array}, i32 {num_args_i32})')
                self.emit(f'call void @llvm.stackrestore(ptr {stack_save})')
            
            updated_obj = self._load_dv(obj_slot)
            self.emit(f'store {LIGHTVALUE_STRUCT} {updated_obj}, ptr {result_slot}')
        
        # T-1341：把新建实例包装进运行时共享单元（结果槽变成 REF→cell）。
        # 这样变量别名（设 b 为 a）、函数传参/返回、容器内嵌、对象字段互持都共享
        # 同一实例（对齐 Python 腿引用语义）；字段读写的 R<id>: 句柄见 runtime_typed.c。
        self.emit(f'call void @dv_cell_wrap(ptr {result_slot})')
        return self._load_dv(result_slot), 'dv'

    def _emit_active_try_pops(self, count: int) -> None:
        """T-1279：在控制流出口前把被跨出的 try/with 帧逐层 dv_try_pop。"""
        for _ in range(count):
            self.emit('call void @dv_try_pop()')

    def _active_try_count(self) -> int:
        """当前词法上活跃（已 dv_try_push 未配对 dv_try_pop）的 try/with 帧数。"""
        return len(getattr(self, '_try_frames', ()))

    def _loop_exit_try_count(self) -> int:
        """跳出/继续最内层循环时，需要跨出的 try/with 帧数。

        帧里记录的是进入该帧时的循环嵌套深度；只有位于本层循环（及更内层）
        的帧才会被 break/continue 跨出。循环外的 try（深度更小）保持不动。
        """
        loop_depth = len(self._loop_break_labels)
        return sum(1 for d in getattr(self, '_try_frames', ()) if d >= loop_depth)

    def _gen_typed_try(self, stmt):
        """生成 try-catch 语句 - 使用内联 setjmp 避免栈帧失效问题"""
        # 获取 catch 子句列表（优先使用 catch_clauses，向后兼容 catch_body）
        catch_clauses = []
        if hasattr(stmt, 'catch_clauses') and stmt.catch_clauses and len(stmt.catch_clauses) > 0:
            catch_clauses = stmt.catch_clauses
        elif stmt.catch_body and len(stmt.catch_body) > 0:
            # 向后兼容：旧的单 catch 形式
            from dataclasses import dataclass
            catch_clauses = [type('CatchClause', (), {
                'catch_type': stmt.catch_type or '',
                'catch_var': stmt.catch_var or '',
                'catch_body': stmt.catch_body
            })()]
        
        has_catch = len(catch_clauses) > 0
        has_finally = bool(stmt.finally_body and len(stmt.finally_body) > 0)

        # 既无 catch 也无 finally：直接执行 try 体（不需要 setjmp）
        if not has_catch and not has_finally:
            for s in stmt.try_body:
                self._gen_statement(s)
            return

        has_else = bool(getattr(stmt, 'else_body', None) and len(stmt.else_body) > 0)
        end_lab = self.new_label('try_end')
        try_lab = self.new_label('try_body')
        if has_else:
            else_lab = self.new_label('try_else')

        if has_catch:
            dispatch_catch_lab = self.new_label('catch_dispatch')
        else:
            dispatch_catch_lab = self.new_label('catch_dispatch')

        if has_finally:
            finally_lab = self.new_label('finally_body')
            finally_from_try_lab = self.new_label('finally_from_try')
            # T-0974：无 catch 的 try/finally 必须区分「正常结束」与「异常路径」：
            # 此前两条路径汇入同一个 finally 后在末尾无条件重抛当前异常，
            # 正常关闭资源时会把上一轮已捕获的陈旧异常重新抛出 → 跳到失效 jmp_buf
            # ⇒ 0xC0000028。用 LightValue 槽存一个布尔标记。
            if not has_catch:
                finally_exc_flag_slot = self._new_dv_slot()

        # 获取 jmp_buf 指针
        jmp_buf_ptr = self.new_register()
        self.emit(f'{jmp_buf_ptr} = call ptr @dv_try_push()')
        # T-1279：dv_try_push() 达 MAX_TRY_DEPTH 时返回 NULL，直接 setjmp(NULL)
        # 会解引用空指针 → SIGSEGV。判空后跳可诊断的溢出出口（写 stderr 诊断后
        # 安全终止），不生成 setjmp(NULL)。
        try_overflow_lab = self.new_label('try_overflow')
        try_enter_lab = self.new_label('try_enter')
        try_buf_null = self.new_register()
        self.emit(f'{try_buf_null} = icmp eq ptr {jmp_buf_ptr}, null')
        self.emit(f'br i1 {try_buf_null}, label %{try_overflow_lab}, label %{try_enter_lab}')
        self.emit(f'{try_enter_lab}:')

        # 内联调用 setjmp（平台相关）
        if self.is_windows:
            frame_addr = self.new_register()
            setjmp_result = self.new_register()
            self.emit(f'{frame_addr} = call ptr @llvm.frameaddress.p0(i32 0)')
            self.emit(f'{setjmp_result} = call i32 @__intrinsic_setjmpex(ptr {jmp_buf_ptr}, ptr {frame_addr})')
        else:
            setjmp_result = self.new_register()
            self.emit(f'{setjmp_result} = call i32 @setjmp(ptr {jmp_buf_ptr})')

        cmp = self.new_register()
        self.emit(f'{cmp} = icmp ne i32 {setjmp_result}, 0')
        self.emit(f'br i1 {cmp}, label %{dispatch_catch_lab}, label %{try_lab}')

        # ---- try 块 ----
        self.emit(f'{try_lab}:')
        # R161-C（L-235）：本 try 体内若有 `等待`，await 处需要知道「异常该跳到哪个
        # catch 块」。把 dispatch 标签登记在栈上（嵌套 try 时取最内层）。
        # 只有协程内且 has_catch 时才登记；非协程路径不受影响。
        _prev_catch = getattr(self, '_coro_active_catch_label', None)
        if has_catch and self._in_coroutine:
            self._coro_active_catch_label = dispatch_catch_lab
        # T-1279：登记本 try 帧；try 体内的 return/break/continue 出口据此弹栈。
        self._try_frames.append(len(self._loop_break_labels))
        try:
            for s in stmt.try_body:
                self._gen_statement(s)
        finally:
            self._try_frames.pop()
            self._coro_active_catch_label = _prev_catch
        if not self._ends_with_terminator(stmt.try_body):
            self.emit(f'call void @dv_try_pop()')
            if has_else:
                self.emit(f'br label %{else_lab}')
            elif has_finally:
                self.emit(f'br label %{finally_from_try_lab}')
            else:
                self.emit(f'br label %{end_lab}')

        # T-0973：try-else（否则）——仅当 try 块正常完成（未抛异常、未 return）执行。
        if has_else:
            self.emit(f'{else_lab}:')
            for s in stmt.else_body:
                self._gen_statement(s)
            if not self._ends_with_terminator(stmt.else_body):
                if has_finally:
                    self.emit(f'br label %{finally_from_try_lab}')
                else:
                    self.emit(f'br label %{end_lab}')

        # ---- catch 分发 ----
        if has_catch:
            self.emit(f'{dispatch_catch_lab}:')
            self.emit(f'call void @dv_try_pop()')
            # R161-B（L-217，设计 §八）：`抛出` 经 longjmp 长跳转，会跳过 try 体内
            # 语句的正常出口 dv_reset ⇒ 那条语句入口到抛出点之间的临时缓冲被孤儿化
            # （bump 指针停在中途，后续语句的 reset 只回到自己的 mark，永久不回收）。
            # 在 catch 入口按**本 try 语句入口的 mark** 复位一次，把孤儿块整批回收；
            # 语义与正常路径一致（异常传播时 try 体局部值本就不再可见）。
            if self._l217_active and self._stmt_stack and self._stmt_stack[-1]:
                self.emit(f'call void @dv_reset(i64 {self._stmt_stack[-1]["mark"]})')

            # 获取当前异常对象
            exc_slot = self._new_dv_slot()
            self.emit(f'call void @dv_get_current_exception(ptr {exc_slot})')
            
            # 生成多个 catch 块的匹配逻辑
            catch_end_lab = self.new_label('catch_end')
            next_catch_labs = []
            
            for i, clause in enumerate(catch_clauses):
                catch_lab = self.new_label(f'catch_{i}')
                if i < len(catch_clauses) - 1:
                    next_catch_lab = self.new_label(f'catch_next_{i}')
                else:
                    next_catch_lab = catch_end_lab
                next_catch_labs.append(next_catch_lab)
                
                if clause.catch_type:
                    # 有类型过滤：检查异常类型是否匹配
                    type_reg = self.gen_string_constant(clause.catch_type)
                    match_result = self.new_register()
                    self.emit(f'{match_result} = call i32 @dv_exception_match(ptr {exc_slot}, ptr {type_reg})')
                    cmp_match = self.new_register()
                    self.emit(f'{cmp_match} = icmp ne i32 {match_result}, 0')
                    self.emit(f'br i1 {cmp_match}, label %{catch_lab}, label %{next_catch_lab}')
                else:
                    # 无类型过滤：直接匹配（捕获所有）
                    self.emit(f'br label %{catch_lab}')
                
                # catch 块体
                self.emit(f'{catch_lab}:')
                if clause.catch_var:
                    self.alloca_local(clause.catch_var)
                    exc_val = self._load_dv(exc_slot)
                    self.set_var(clause.catch_var, exc_val)
                for s in clause.catch_body:
                    self._gen_statement(s)
                if not self._ends_with_terminator(clause.catch_body):
                    if has_finally:
                        self.emit(f'br label %{finally_lab}')
                    else:
                        self.emit(f'br label %{end_lab}')
                
                # 下一个 catch 块的入口（如果不是最后一个）
                if i < len(catch_clauses) - 1:
                    self.emit(f'{next_catch_lab}:')
            
            # catch 全部不匹配：重新抛出异常
            self.emit(f'{catch_end_lab}:')
            if has_finally:
                self.emit(f'br label %{finally_lab}')
            else:
                # 没有 finally，重新抛出异常向外层传播
                self.emit(f'call void @dv_throw_exception(ptr {exc_slot})')
                self.emit(f'br label %{end_lab}')
        else:
            # 无 catch 但有 finally：异常先执行 finally，然后重新抛出
            self.emit(f'{dispatch_catch_lab}:')
            self.emit(f'call void @dv_try_pop()')
            self.emit(f'call void @dv_bool(ptr {finally_exc_flag_slot}, i32 1)')
            self.emit(f'br label %{finally_lab}')

        # ---- finally 块 ----
        if has_finally:
            # 从 try 块正常进入 finally
            self.emit(f'{finally_from_try_lab}:')
            if not has_catch:
                self.emit(f'call void @dv_bool(ptr {finally_exc_flag_slot}, i32 0)')
            self.emit(f'br label %{finally_lab}')

            self.emit(f'{finally_lab}:')
            for s in stmt.finally_body:
                self._gen_statement(s)

            if not self._ends_with_terminator(stmt.finally_body):
                if has_catch:
                    # 有 catch 时，finally 后直接结束
                    self.emit(f'br label %{end_lab}')
                else:
                    # 无 catch 时：仅异常路径才重抛（正常路径直接结束）
                    rethrow_lab = self.new_label('finally_rethrow')
                    flag_val = self.new_register()
                    flag_i = self.new_register()
                    flag_cmp = self.new_register()
                    self.emit(f'{flag_val} = load {{ i32, i64, double, ptr, i32, i32, i32, ptr }}, ptr {finally_exc_flag_slot}')
                    self.emit(f'{flag_i} = extractvalue {{ i32, i64, double, ptr, i32, i32, i32, ptr }} {flag_val}, 4')
                    self.emit(f'{flag_cmp} = trunc i32 {flag_i} to i1')
                    self.emit(f'br i1 {flag_cmp}, label %{rethrow_lab}, label %{end_lab}')
                    self.emit(f'{rethrow_lab}:')
                    exc_slot = self._new_dv_slot()
                    self.emit(f'call void @dv_get_current_exception(ptr {exc_slot})')
                    self.emit(f'call void @dv_throw_exception(ptr {exc_slot})')
                    self.emit(f'br label %{end_lab}')

        # T-1279：溢出保护出口——入口判空跳入，绝不执行 setjmp(NULL)。
        # 用既有运行时符号（dv_str/dv_write_error/dv_exit，不新增符号以保持能力清单一致）
        # 写 stderr 诊断后安全退出（exit 1），不再以空指针解引用 SIGSEGV 收场。
        self.emit(f'{try_overflow_lab}:')
        _ovf_msg = self.gen_string_constant(
            '[light] 运行时错误: try 嵌套深度超过上限 MAX_TRY_DEPTH=16，已安全终止\n')
        _ovf_slot = self._new_dv_slot()
        self.emit(f'call void @dv_str(ptr {_ovf_slot}, ptr {_ovf_msg})')
        self.emit(f'call void @dv_write_error(ptr {_ovf_slot})')
        self.emit('call void @dv_exit(i32 1)')
        self.emit('unreachable')

        self.emit(f'{end_lab}:')

    def _gen_typed_throw(self, stmt):
        """生成抛出异常语句"""
        dv_val, _ = self._gen_expression(stmt.value)
        slot = self._store_dv(dv_val)
        self.emit(f'call void @dv_throw_exception(ptr {slot})')

    def _gen_typed_assert(self, stmt):
        """R116-A：断言 <条件>。 / 断言 <条件>, <消息>。

        语义（与转译后端 Python `assert` 对齐）：
          - 条件为真 → no-op（不生成任何 IR，语句落空）；
          - 条件为假 → 抛 AssertionError（复用 dv_create_exception_with_cause）。
        """
        if getattr(stmt, 'condition', None) is None:
            # 兜底：无条件断言视为恒假。
            self._emit_assert_fail(stmt)
            return
        cond_dv, _ = self._gen_expression(stmt.condition)
        cond_slot = self._store_dv(cond_dv)
        truthy = self.new_register()
        self.emit(f'{truthy} = call i32 @dv_to_bool(ptr {cond_slot})')
        is_false = self.new_register()
        self.emit(f'{is_false} = icmp eq i32 {truthy}, 0')
        fail_lab = self.new_label('assert_fail')
        end_lab = self.new_label('assert_end')
        self.emit(f'br i1 {is_false}, label %{fail_lab}, label %{end_lab}')
        self.emit(f'{fail_lab}:')
        self._emit_assert_fail(stmt, end_lab)
        self.emit(f'{end_lab}:')

    def _emit_assert_fail(self, stmt, end_lab):
        """抛 AssertionError：dv_create_exception_with_cause(result, 'AssertionError', msg, null) + dv_throw_exception。

        消息只支持字符串字面量（C 端 dv_create_exception_with_cause 的 message 形参是
        const char*，必须是编译期字符串常量）；其余情况回落空串，不影响「断言失败即抛错」语义。
        dv_throw_exception 非 noreturn，抛完需补一条 br（运行期 longjmp 不会真的走到，
        但 IR 校验要求基本块有终止指令，参照 _gen_typed_try 的 rethrow 写法）。
        """
        exc_slot = self._new_dv_slot()
        class_const = self.gen_string_constant('AssertionError')
        msg_str = ''
        msg_node = getattr(stmt, 'message', None)
        if msg_node is not None and isinstance(msg_node, ast.StringLiteral):
            msg_str = getattr(msg_node, 'value', '') or ''
        msg_const = self.gen_string_constant(msg_str)
        self.emit(f'call void @dv_create_exception_with_cause(ptr {exc_slot}, ptr {class_const}, ptr {msg_const}, ptr null)')
        self.emit(f'call void @dv_throw_exception(ptr {exc_slot})')
        self.emit(f'br label %{end_lab}')

    def _gen_typed_with(self, stmt):
        """R116-A：使用 <上下文表达式> 为 <变量>：...结束。

        与转译后端 `code_generator._generate_with_stmt`（Python `with ctx as var:`）对齐语义：
          (1) 进入：求值上下文表达式得到 ctx 对象，调 `ctx.__enter__()`（原生腿实际发中文
              dunder `__进入__`，见下方 ⚠️ 约定）并把返回值绑定到变量；
          (2) 执行体；
          (3) 离开：无论正常结束还是体抛异常，都调 `ctx.__exit__()`（原生腿发 `__退出__`）；
              异常路径在 __exit__ 后重新抛出当前异常（异常不吞）。

        ⚠️ 双下划线名约定（对齐 code_generator.py:3607 / code_generator_unified.py:856）：
        light 类用**中文** dunder 定义方法（`__进入__` / `__退出__`），对象方法表也存中文名；
        转译后端在生成 Python 时才映射到 `__enter__` / `__exit__`。原生腿直接调中文名——
        若此处发英文 `__enter__`，`dv_call_method` 查不到方法 → 返回 null，绑定变量变 `空`。

        实现：复用原生腿既有的 setjmp try 机制（dv_try_push / setjmp / dv_try_pop /
        dv_throw_exception / dv_get_current_exception）包裹体；`__进入__` / `__退出__` 通过
        既有的通用方法调用 dv_call_method 发起，无需新增 runtime C 函数。

        已知限制（如实登记，未静默）：原生腿没有类型推断，无法在「编译期」确认 ctx 是否真有
        __enter__/__exit__——缺方法时由运行期 dv_call_method 的方法查找失败来暴露（而非
        编译期 _reject_unsupported_stmt）。若以后接了类型系统，再补编译期拒绝。
        """
        # (1) 进入：求值上下文对象
        ctx_dv, _ = self._gen_expression(stmt.context_expr)
        # 调 __enter__() 并（如有变量）绑定返回值
        enter_call = ast.FunctionCall(
            name=ast.PropertyAccess(obj=stmt.context_expr, property_name='__进入__'),
            arguments=[],
        )
        entered_dv, _ = self._gen_expression(enter_call)
        var = getattr(stmt, 'variable', None)
        if var:
            self.set_var(var, entered_dv)

        end_lab = self.new_label('with_end')
        try_lab = self.new_label('with_body')
        dispatch_lab = self.new_label('with_except')

        # setjmp try 包裹（与 _gen_typed_try 同构，仅没有 catch 变量）
        jmp_buf_ptr = self.new_register()
        self.emit(f'{jmp_buf_ptr} = call ptr @dv_try_push()')
        # T-1279：与 _gen_typed_try 同口径的判空——不得 setjmp(NULL)
        with_overflow_lab = self.new_label('with_overflow')
        with_enter_lab = self.new_label('with_enter')
        with_buf_null = self.new_register()
        self.emit(f'{with_buf_null} = icmp eq ptr {jmp_buf_ptr}, null')
        self.emit(f'br i1 {with_buf_null}, label %{with_overflow_lab}, label %{with_enter_lab}')
        self.emit(f'{with_enter_lab}:')
        if self.is_windows:
            frame_addr = self.new_register()
            setjmp_result = self.new_register()
            self.emit(f'{frame_addr} = call ptr @llvm.frameaddress.p0(i32 0)')
            self.emit(f'{setjmp_result} = call i32 @__intrinsic_setjmpex(ptr {jmp_buf_ptr}, ptr {frame_addr})')
        else:
            setjmp_result = self.new_register()
            self.emit(f'{setjmp_result} = call i32 @setjmp(ptr {jmp_buf_ptr})')
        cmp = self.new_register()
        self.emit(f'{cmp} = icmp ne i32 {setjmp_result}, 0')
        self.emit(f'br i1 {cmp}, label %{dispatch_lab}, label %{try_lab}')

        # ---- try 体 ----
        self.emit(f'{try_lab}:')
        # T-1279：with 也走 dv_try_push/dv_try_pop，登记帧供体内的 return/break/continue 弹栈
        self._try_frames.append(len(self._loop_break_labels))
        try:
            for s in stmt.body:
                self._gen_statement(s)
        finally:
            self._try_frames.pop()
        if not self._ends_with_terminator(stmt.body):
            # 正常离开：调 __exit__ 然后 dv_try_pop
            self._emit_with_exit(ctx_dv)
            self.emit(f'call void @dv_try_pop()')
            self.emit(f'br label %{end_lab}')

        # ---- 异常路径 ----
        self.emit(f'{dispatch_lab}:')
        self.emit(f'call void @dv_try_pop()')
        # 异常也走 __exit__（不吞异常），再重新抛出
        self._emit_with_exit(ctx_dv)
        exc_slot = self._new_dv_slot()
        self.emit(f'call void @dv_get_current_exception(ptr {exc_slot})')
        self.emit(f'call void @dv_throw_exception(ptr {exc_slot})')
        self.emit(f'br label %{end_lab}')

        # T-1279：溢出保护出口——入口判空跳入，绝不执行 setjmp(NULL)
        self.emit(f'{with_overflow_lab}:')
        _ovf_msg = self.gen_string_constant(
            '[light] 运行时错误: try 嵌套深度超过上限 MAX_TRY_DEPTH=16，已安全终止\n')
        _ovf_slot = self._new_dv_slot()
        self.emit(f'call void @dv_str(ptr {_ovf_slot}, ptr {_ovf_msg})')
        self.emit(f'call void @dv_write_error(ptr {_ovf_slot})')
        self.emit('call void @dv_exit(i32 1)')
        self.emit('unreachable')

        self.emit(f'{end_lab}:')

    def _emit_with_exit(self, ctx_dv):
        """调 ctx.__exit__()（0 参；多数 Light 上下文管理器的 __exit__ 不使用异常信息参数）。"""
        ctx_slot = self._store_dv(ctx_dv)
        method_name_reg = self.gen_string_constant('__退出__')
        result_slot = self._new_dv_slot()
        num_args = self.new_register()
        self.emit(f'{num_args} = add i32 0, 0')
        self.emit(f'call void @dv_call_method(ptr {result_slot}, ptr {ctx_slot}, ptr {method_name_reg}, ptr null, i32 {num_args})')

    def _collect_segment(self, seg, module_name=None, parent_reg_key=None):
        """覆盖父类方法：在收集阶段预先注册所有段名。

        T9A 修复：module_name 不为 None 时使用 (module_name, raw_name) 作为
        注册表 key，使跨模块同名段不互相覆盖；_safe_func_name 同步传入 module_name
        以获得模块隔离的 fN 编号。
        """
        raw_name = seg.name.name if hasattr(seg.name, 'name') else str(seg.name)
        if parent_reg_key is None:
            reg_key = self._seg_reg_key(raw_name, module_name)
        else:
            reg_key = f'__nested_{self._nested_seg_counter}__{raw_name}'
            self._nested_seg_counter += 1
            # T-1093：嵌套段继承父段所属模块，生成时 `_current_module` 才不丢。
            self._segment_module[reg_key] = module_name
        params = [(p.name, p.default_value) for p in seg.parameters]
        self._segments[reg_key] = params
        self._segment_order.append(reg_key)
        self._segment_bodies[reg_key] = seg.body
        # 保存 modifiers（用于异步段落识别）
        modifiers = getattr(seg, 'modifiers', None) or []
        self._segment_modifiers[reg_key] = list(modifiers)
        self._segment_parent[reg_key] = parent_reg_key
        self._seg_lookup[(parent_reg_key, raw_name)] = reg_key
        # 记录本段「自身」的局部声明名（设 X 为 … / 全局 X / 外层 X），
        # 供自由变量分析排除——这是本段直接绑定的局部变量，不是自由变量。
        local_decls = self._collect_own_local_decl_names(seg.body)
        self._segment_local_decls[reg_key] = local_decls
        # 预先注册到 _func_name_map，确保 f# 编号稳定（模块隔离）
        if parent_reg_key is None:
            self._safe_func_name(raw_name, module_name)
        else:
            self._safe_func_name(reg_key)
        # R130-A：递归收集本段体内的嵌套段落定义（它们各自成独立 @_seg_）
        for stmt in seg.body:
            if isinstance(stmt, ast.SegmentDefinition):
                self._collect_segment(stmt, module_name=module_name,
                                      parent_reg_key=reg_key)

    def _collect_statement(self, stmt):
        """覆盖父类方法"""
        super()._collect_statement(stmt)

    def _collect_own_local_decl_names(self, body):
        """R130-A：收集「本段自身」的局部声明名（设 X 为 … / 全局 X / 外层 X）。

        不深入到嵌套段落/类定义内部（那些是独立的自身作用域），因此返回的
        名字集合只代表本段直接绑定的局部变量，供自由变量分析排除。
        """
        names = set()
        for stmt in body:
            if stmt is None:
                continue
            if isinstance(stmt, ast.SegmentDefinition) or isinstance(stmt, ast.ClassDefinition):
                continue  # 子作用域自身的声明不算本段局部
            if isinstance(stmt, ast.VariableDeclaration):
                n = getattr(stmt, 'name', None)
                if n:
                    names.add(n)
            elif hasattr(ast, 'ScopeDeclaration') and isinstance(stmt, ast.ScopeDeclaration):
                for nm in (getattr(stmt, 'names', []) or []):
                    if nm:
                        names.add(nm)
            elif isinstance(stmt, ast.Assignment):
                tgt = getattr(stmt, 'target', None)
                if isinstance(tgt, ast.Identifier):
                    names.add(tgt.name)
        return names

    # ============================================================
    # R130-A：嵌套段落自由变量分析
    # ============================================================
    def _compute_all_free_vars(self):
        """R130-A：所有段收集完后，为每个嵌套段计算有序自由变量列表。

        自由变量 = 段体内引用的标识符，且其绑定落在某个祖先段（不在本段自身
        的 形参 + 局部声明 之内），也不是段名 / 模块全局（段名按名可寻址、
        全局按 @__var_ 可寻址，都不需要捕获）。自由变量按首次出现顺序记录，
        供 IR 层 env 打包 / 入口解包保持同一顺序。

        **级联传播**：本段体内定义的子段 C 若需要捕获变量 X，而 X 不在本段
        自身绑定内，则本段也必须捕获 X（否则本段体内创建 C 的函数值时读不到 X）。
        逐层向上传播直到收敛，保证任意深度嵌套的闭包都能取到最外层变量。
        """
        # 所有已注册段名（裸名集合）——用作排除：段名按名可寻址，不捕获
        all_seg_raw_names = {self._seg_raw_name(k) for k in self._segments}
        for reg_key in self._segments:
            self._segment_free_vars[reg_key] = self._compute_free_vars(
                reg_key, all_seg_raw_names)

        # 级联传播：子段 free_vars 中本段未绑定的名字，本段也须捕获。
        # 按深度从叶到根迭代直到收敛（父段在 _segment_parent 表里）。
        changed = True
        while changed:
            changed = False
            for reg_key in list(self._segments.keys()):
                if self._segment_parent.get(reg_key) is None:
                    continue
                parent = self._segment_parent[reg_key]
                parent_bound = {p[0] for p in self._segments.get(parent, [])} \
                    | self._segment_local_decls.get(parent, set())
                child_frees = self._segment_free_vars.get(reg_key, [])
                pv = self._segment_free_vars.setdefault(parent, [])
                for name in child_frees:
                    if name in parent_bound:
                        continue        # 父段自身已绑定，无需再捕获
                    if name in all_seg_raw_names:
                        continue        # 段名按名可寻址
                    if name not in pv:
                        pv.append(name)
                        changed = True

    def _compute_free_vars(self, reg_key, all_seg_raw_names):
        """计算单个段的自由变量有序列表。"""
        body = self._segment_bodies.get(reg_key, [])
        refs_in_order = self._collect_referenced_names(body)
        own_params = {p[0] for p in self._segments.get(reg_key, [])}
        own_locals = self._segment_local_decls.get(reg_key, set())
        own_bound = own_params | own_locals
        ancestor_bound = self._ancestor_bound_names(reg_key)
        free_vars = []
        for name in refs_in_order:
            if name in own_bound:
                continue          # 本段自身绑定（形参 / 局部），非自由变量
            if name in all_seg_raw_names:
                continue          # 段名按名可寻址，不捕获
            if name not in ancestor_bound:
                # 既不是本段绑定、也不是祖先局部、也不是段名
                # → 模块全局 / 内置 / 未绑定，无需捕获（全局按 @__var_ 寻址）
                continue
            if name not in free_vars:
                free_vars.append(name)
        return free_vars

    def _ancestor_bound_names(self, reg_key):
        """R130-A：reg_key 的所有祖先段（含父、祖父…）的 形参 ∪ 局部声明 并集。"""
        bound = set()
        cur = self._segment_parent.get(reg_key)
        while cur is not None:
            params = {p[0] for p in self._segments.get(cur, [])}
            bound |= params
            bound |= self._segment_local_decls.get(cur, set())
            cur = self._segment_parent.get(cur)
        return bound

    def _collect_referenced_names(self, body):
        """R130-A：收集段体内引用的标识符名（按首次出现顺序，不去重）。

        不深入嵌套段落 / 类定义子树（那些是独立作用域，其引用是各自的自由变量）；
        跳过函数调用的被调名（段名 / 内置，不是自由变量）与属性访问的属性名。
        """
        refs = []
        seen = set()

        def _walk(node):
            if node is None:
                return
            if isinstance(node, (ast.SegmentDefinition, ast.ClassDefinition)):
                return  # 子作用域：不 descend（其绑定是自身的）
            if isinstance(node, (ast.Identifier, ast.SegmentName)):
                n = getattr(node, 'name', None)
                if n and n not in seen:
                    refs.append(n)
                    seen.add(n)
                return
            if isinstance(node, ast.FunctionCall):
                # 被调名 .name：若是 Identifier，可能是**函数值形参/局部变量**被调用
                # （`原函数(*参数)` / `处理器(事件)`）——必须收集，否则闭包捕获不到它，
                # 运行期报「未定义的段落：原函数」。段名 / 内置名会在 _compute_free_vars
                # 里被 all_seg_raw_names 与 ancestor_bound 过滤，不会误捕获。
                if isinstance(node.name, (ast.Identifier, ast.SegmentName)):
                    # 被调名：可能是**函数值形参/局部变量**被调用（`原函数(*参数)` /
                    # `处理器(事件)`）——必须收集，否则闭包捕获不到它，运行期报
                    # 「未定义的段落：原函数」。适配层把被调名统一转成 SegmentName，
                    # 所以两类都收。内置函数名 / 静态段名会在 _compute_free_vars 里
                    # 被 all_seg_raw_names 与 ancestor_bound 过滤，不会误捕获。
                    _walk(node.name)
                elif isinstance(node.name, ast.PropertyAccess):
                    _walk(node.name)  # 下钻其 obj
                # 实参
                # R130-C：ast_nodes 的 FunctionCall 字段名是 **`arguments`**
                # （不是 `args`），此前用 getattr(node,'args') 取实参恒得 None，
                # 实参里的自由变量（如 缓存装饰器 的 `原函数`、`缓存表`）永远
                # 漏抓 → env 打包为空 → 闭包捕获彻底失效。两个名字都兼容取。
                call_args = (getattr(node, 'arguments', None)
                             or getattr(node, 'args', None)
                             or [])
                for a in call_args:
                    _walk(a)
                return
            if isinstance(node, ast.PropertyAccess):
                _walk(getattr(node, 'obj', None))  # 只下钻 obj，不下钻属性名
                return
            # 通用下降：AST 节点是 dataclass（__dict__ 常为空 / 用 __dataclass_fields__）
            # 或普通对象（__dict__）。必须把所有 ASTNode 子字段都下钻到，否则函数体内
            # 表达式里的标识符引用（如 BinaryOp 右操作数的 `增量`）会漏抓，
            # 导致自由变量分析把该变量当字符串常量、闭包捕获失效。
            def _recurse(v):
                if isinstance(v, ast.ASTNode):
                    _walk(v)
                elif isinstance(v, (list, tuple)):
                    for item in v:
                        if isinstance(item, ast.ASTNode):
                            _walk(item)
            d = getattr(node, '__dict__', None)
            if d:
                for v in d.values():
                    _recurse(v)
                return
            fields = getattr(node, '__dataclass_fields__', None)
            if fields:
                for fname in fields.keys():
                    _recurse(getattr(node, fname, None))
                return
            # 兜底：反射所有非下划线属性（覆盖其他自定义节点形态）
            for attr in dir(node):
                if attr.startswith('_'):
                    continue
                try:
                    v = getattr(node, attr)
                except Exception:
                    continue
                if isinstance(v, ast.ASTNode):
                    _walk(v)
        for stmt in body:
            _walk(stmt)
        return refs

    def _collect_match_pattern_bindings(self, pat):
        """R139-C：收集匹配模式里捕获的变量名，使其在 entry 块拿到槽位。

        覆盖：variable 绑定、type_check 绑定；list/tuple/dict 递归收集元素；
        rest 递归收集内层模式。'_' 视为通配，不收集。
        """
        if pat is None:
            return
        kind = getattr(pat, 'kind', '') or ''
        if kind in ('variable', 'type_check'):
            b = getattr(pat, 'binding', '') or ''
            if b and b != '_':
                self._local_vars.setdefault(b, None)
        elif kind in ('list', 'tuple', 'dict'):
            for e in (getattr(pat, 'elements', None) or []):
                self._collect_match_pattern_bindings(e)
        elif kind == 'rest':
            for e in (getattr(pat, 'elements', None) or []):
                self._collect_match_pattern_bindings(e)

    def _collect_vars_from_stmts(self, stmts):
        """覆盖父类：补充收集 try/catch 中的捕获变量。

        根因：基类 _collect_vars_from_stmts 只处理 VariableDeclaration /
        If / Foreach / While，遗漏了 TryStatement 的 catch 捕获变量。原生腿在
        entry 块按收集到的变量名批量 alloca（见 _gen_normal_segment 3777-3780），
        catch 变量因未被收集而缺失，运行时落到 _gen_typed_try 的
        alloca_local(clause.catch_var)（2625）走永不 flush 的 _pending_allocas，
        产生未定义值 `%N`（`use of undefined value '%N'`），这是原生腿 try/catch
        编译失败的直接原因。此处补齐 catch 变量收集，使其与其他局部变量一样获得
        entry 块 alloca。
        """
        for stmt in stmts:
            if stmt is None:
                continue
            if isinstance(stmt, ast.TryStatement):
                # 向后兼容：单 catch 变量
                if getattr(stmt, 'catch_var', None):
                    self._local_vars.setdefault(stmt.catch_var, None)
                for clause in (getattr(stmt, 'catch_clauses', None) or []):
                    cv = getattr(clause, 'catch_var', None)
                    if cv:
                        self._local_vars.setdefault(cv, None)
                    body = getattr(clause, 'catch_body', None)
                    if body:
                        self._collect_vars_from_stmts(body)
                for sub in (getattr(stmt, 'try_body', None) or []):
                    self._collect_vars_from_stmts([sub])
                for sub in (getattr(stmt, 'else_body', None) or []):
                    self._collect_vars_from_stmts([sub])
                for sub in (getattr(stmt, 'finally_body', None) or []):
                    self._collect_vars_from_stmts([sub])
            elif hasattr(ast, 'DestructuringAssignment') and isinstance(stmt, ast.DestructuringAssignment):
                # R115-A：解构目标（`设 [甲, 乙] 为 …`）。不收集的话它们只能落到
                # alloca_local 的 _pending_allocas（永不 flush）→ 未定义值 %N。
                for v in (getattr(stmt, 'variables', None) or []):
                    if v:
                        self._local_vars.setdefault(str(v), None)
            elif hasattr(ast, 'MatchStatement') and isinstance(stmt, ast.MatchStatement):
                # R115-A：分支体里的变量同样要在 entry 块拿到槽位；
                # R139-C：模式本身捕获的变量（变量绑定 / 类型检查绑定）也要预收集，
                # 否则 _gen_typed_match 里的 set_var 落到永不 flush 的 _pending_allocas
                # 产生未定义值（与解构赋值同一根因）。
                for case in (getattr(stmt, 'cases', None) or []):
                    self._collect_match_pattern_bindings(getattr(case, 'pattern', None))
                    self._collect_vars_from_stmts(getattr(case, 'body', None) or [])
            elif hasattr(ast, 'WithStatement') and isinstance(stmt, ast.WithStatement):
                # R116-A：绑定变量（使用 ctx 为 var：）必须在 entry 块拿到槽位，
                # 否则 _gen_typed_with 里的 set_var(var, entered_dv) 静默 no-op，
                # get_var 回退成把变量名当字符串常量（实测输出 "r" 而非 __enter__ 返回值）。
                v = getattr(stmt, 'variable', None)
                if v:
                    self._local_vars.setdefault(v, None)
                self._collect_vars_from_stmts(getattr(stmt, 'body', None) or [])
            else:
                # 其余类型交给基类递归处理（If/Foreach/While/VariableDeclaration）
                super()._collect_vars_from_stmts([stmt])

    def _collect_class(self, cls_def):
        """收集类定义"""
        self._classes[cls_def.name] = cls_def
        # T-0956：记录类所属模块（多模块收集阶段 compiler 会设置 _collecting_module；
        # 单模块 generate() 路径没有该标记，保持 None）。
        self._class_modules[cls_def.name] = getattr(self, '_collecting_module', None)

    def _collect_interface(self, iface_def):
        """收集接口定义（Level 7）"""
        self._interfaces[iface_def.name] = iface_def

    def _get_method_type(self, method_def) -> str:
        """判断方法类型：'instance' | 'class' | 'static'
        
        通过方法名前缀识别：
        - 以 '类' 开头 → 类方法
        - 以 '静' 开头 → 静态方法
        - 否则 → 实例方法
        """
        name = method_def.name if hasattr(method_def, 'name') else str(method_def)
        if name.startswith('类'):
            return 'class'
        if name.startswith('静'):
            return 'static'
        if getattr(method_def, 'is_static', False):
            return 'static'
        return 'instance'

    def _gen_typed_segment_call(self, name: str, args: List[str], arg_asts=None) -> Tuple[str, str]:
        # T9A：段调用使用当前模块上下文，确保跨模块同名段调用到正确的定义。
        # R130-A：优先解析嵌套段（_lookup_nested_seg）。
        # R165-A（L-235）：嵌套段被**就地按名直调**（未先封成函数值）时，修前此处
        # 恒传 `ptr null` 作第 4 参 env ⇒ 段入口解包通道读到 NULL，原生腿把自由变量
        # 静默读成 0/空（IR 铁证：`call void @_seg_f2(ptr %13, ptr null, i32 0, ptr null)`）。
        # 修法：被调嵌套段在 `_segment_free_vars` 登记了自由变量 ⇒ 复用
        # _emit_closure_env_pack 把调用方自由变量当前值打包传入；free_vars 为空
        # （含顶层段、无捕获嵌套段）仍传 null，天然安全。
        # env 所有权：同步段当次调用内用完即弃；异步包装段在 dv_coro_create 里已把
        # env **克隆**进协程帧随帧存活（runtime_typed.c R163-A），wrapper 返回后
        # 原数组即无主 ⇒ 调用点打完包、直调返回后立即 free，不留泄漏。
        reg_key = self._lookup_nested_seg(name)
        if reg_key is not None and reg_key != self._local_seg_key(name):
            safe = self._safe_func_name(reg_key)
            callee_free_vars = self._segment_free_vars.get(reg_key, [])
        else:
            safe = self._safe_func_name(name, self._current_module)
            callee_free_vars = []
        env_arg = self._emit_closure_env_pack(callee_free_vars)
        result_slot = self._new_dv_slot()
        # R10-11a 打回 A2：段函数返回路径会 dv_obj_release_slot(result_ptr) 释放旧值。
        # _new_dv_slot 来自复用型临时槽位池（不零初始化），O0 下残留垃圾可能被
        # 误判为 REF 指针 → memcpy 非法地址 → 段错误(rc=3221225477)。
        # O1+ 优化消除未初始化读取故不崩。与 _call_dv_func(L690) 同模式补 dv_null。
        self.emit(f'call void @dv_null(ptr {result_slot})')
        num_args = len(args)
        if num_args == 0:
            self.emit(f'call void @_seg_{safe}(ptr {result_slot}, ptr null, i32 0, ptr {env_arg})')
        else:
            stack_save = self.new_register()
            self.emit(f'{stack_save} = call ptr @llvm.stacksave()')
            args_arr = self.new_register()
            self.emit(f'{args_arr} = alloca {LIGHTVALUE_STRUCT}, i32 {num_args}')
            for i, arg_dv in enumerate(args):
                elem_ptr = self.new_register()
                self.emit(f'{elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {args_arr}, i64 {i}')
                self.emit(f'store {LIGHTVALUE_STRUCT} {arg_dv}, ptr {elem_ptr}')
            self.emit(f'call void @_seg_{safe}(ptr {result_slot}, ptr {args_arr}, i32 {num_args}, ptr {env_arg})')
            # T7B / T5C-02·04：写回（必须在 stackrestore 前）
            self._emit_args_writeback(args_arr, arg_asts, num_args)
            self.emit(f'call void @llvm.stackrestore(ptr {stack_save})')
        # R165-A（L-235）：就地直调的 env 包打完即弃（见上注）；无捕获时 env_arg
        # 是字符串 'null'，不 free。
        if env_arg != 'null':
            self.emit(f'call void @free(ptr {env_arg})')
        result = self.new_register()
        self.emit(f'{result} = load {LIGHTVALUE_STRUCT}, ptr {result_slot}')
        return result, 'dv'

    def _gen_typed_index_access(self, expr) -> Tuple[str, str]:
        # A9-S2：SliceExpr — 适配层把 obj[start:stop] 转成
        # IndexAccess(obj, FunctionCall('slice', start, stop))。在正常索引处理前拦截。
        if isinstance(expr.index, ast.FunctionCall) and \
                isinstance(expr.index.name, ast.Identifier) and \
                expr.index.name.name == 'slice':
            return self._gen_typed_slice(expr.obj, expr.index.arguments)
        obj_dv, _ = self._gen_expression(expr.obj)
        # 索引既要做成 i64（字符串/列表下标），也要保留 LightValue（字典键）。
        # 字符串用 i64；列表用 i64；字典（type=7）要传整个 LightValue 做键。
        if isinstance(expr.index, ast.NumberLiteral):
            idx_val = int(expr.index.value)
            i64_reg = f'{idx_val}'
            key_slot = self._new_dv_slot()
            self.emit(f'call void @dv_int(ptr {key_slot}, i64 {i64_reg})')
        else:
            idx_dv, _ = self._gen_expression(expr.index)
            i64_reg = self.new_register()
            self.emit(f'{i64_reg} = extractvalue {LIGHTVALUE_STRUCT} {idx_dv}, 1')
            key_slot = self._store_dv(idx_dv)
        obj_slot = self._store_dv(obj_dv)
        # 解引用 REF（dict 索引取值返回 REF，type=8）：否则字符串/列表索引的
        # type 判断误走 list 分支，dict 内字符串取字符读到垃圾（\u0000 等）。
        deref_slot = self._new_dv_slot()
        self.emit(f'call void @dv_deref_value(ptr {deref_slot}, ptr {obj_slot})')
        obj_slot = deref_slot
        type_reg = self.new_register()
        self.emit(f'{type_reg} = load i32, ptr {obj_slot}')
        is_str = self.new_register()
        self.emit(f'{is_str} = icmp eq i32 {type_reg}, 3')
        is_dict = self.new_register()
        self.emit(f'{is_dict} = icmp eq i32 {type_reg}, 7')
        is_tuple = self.new_register()
        self.emit(f'{is_tuple} = icmp eq i32 {type_reg}, 23')
        # T-0609：bytes(27) 下标 → 0..255 整数，与 str/dict/tuple/list 并存分派。
        is_bytes = self.new_register()
        self.emit(f'{is_bytes} = icmp eq i32 {type_reg}, 27')
        str_lab = self.new_label('idx_str')
        dict_lab = self.new_label('idx_dict')
        tuple_lab = self.new_label('idx_tuple')
        bytes_lab = self.new_label('idx_bytes')
        list_lab = self.new_label('idx_list')
        end_lab = self.new_label('idx_end')
        result_slot = self._new_dv_slot()
        not_str_lab = self.new_label('idx_not_str')
        self.emit(f'br i1 {is_str}, label %{str_lab}, label %{not_str_lab}')
        self.emit(f'{not_str_lab}:')
        not_dict_lab = self.new_label('idx_not_dict')
        self.emit(f'br i1 {is_dict}, label %{dict_lab}, label %{not_dict_lab}')
        self.emit(f'{not_dict_lab}:')
        not_tuple_lab = self.new_label('idx_not_tuple')
        self.emit(f'br i1 {is_tuple}, label %{tuple_lab}, label %{not_tuple_lab}')
        self.emit(f'{not_tuple_lab}:')
        self.emit(f'br i1 {is_bytes}, label %{bytes_lab}, label %{list_lab}')
        self.emit(f'{str_lab}:')
        self.emit(f'call void @dv_str_get(ptr {result_slot}, ptr {obj_slot}, i64 {i64_reg})')
        self.emit(f'br label %{end_lab}')
        self.emit(f'{dict_lab}:')
        self.emit(f'call void @dv_dict_get(ptr {result_slot}, ptr {obj_slot}, ptr {key_slot})')
        self.emit(f'br label %{end_lab}')
        self.emit(f'{tuple_lab}:')
        self.emit(f'call void @dv_tuple_get(ptr {result_slot}, ptr {obj_slot}, i64 {i64_reg})')
        self.emit(f'br label %{end_lab}')
        self.emit(f'{bytes_lab}:')
        self.emit(f'call void @dv_bytes_get(ptr {result_slot}, ptr {obj_slot}, i64 {i64_reg})')
        self.emit(f'br label %{end_lab}')
        self.emit(f'{list_lab}:')
        self.emit(f'call void @dv_list_get(ptr {result_slot}, ptr {obj_slot}, i64 {i64_reg})')
        self.emit(f'br label %{end_lab}')
        self.emit(f'{end_lab}:')
        result = self._load_dv(result_slot)
        return result, 'dv'

    @staticmethod
    def _is_null_arg(a) -> bool:
        """切片/下标分量的「未提供」判据。

        R74（L-180）：适配层给未提供的切片分量填的是 ast.NullLiteral 节点
        （表示 空/None），不是 Python 的 None。旧判据 args[i] is not None 把
        NullLiteral 当成「用户传了值」，于是 文本[0:8]（args = [0, 8, NullLiteral]）
        被误判为「传了 step」→ 抛 NotImplementedError。
        R65 之后切片解析开始恒定填充三元组（第三个分量是 NullLiteral），
        该误判一次性打红 105 条原生腿用例。
        """
        return a is None or isinstance(a, ast.NullLiteral)

    def _gen_typed_slice(self, obj_ast, args) -> Tuple[str, str]:
        """A9-S2: 切片 obj[start:stop] / obj[start:] / obj[:stop] / obj[:]

        适配层把 v3 SliceExpr 转成 FunctionCall('slice', start, stop, step)，
        包在 IndexAccess(obj, FunctionCall('slice',...)) 里。_gen_typed_index_access
        拦截后调到这里。推翻 C3-2「切片不做」决策——stdlib 用了 52 次，是最高频未支持节点。

        字符串用 dv_substr(result, str, start, len)；
        列表用 dv_list_new + 循环 dv_list_get + dv_list_append。
        step 参数暂不支持（stdlib 中 0 次使用）。
        """
        obj_dv, _ = self._gen_expression(obj_ast)
        obj_slot = self._store_dv(obj_dv)
        # T-1036：与索引访问同口径先解引用 REF——字典取值返回 REF(type=8)，
        # 不解引用会被下方 type==3 判定误判为非字符串而走列表切片分支返回空串，
        # 导致模式校验 `ref[长(前缀):]` 取不到 $defs 名、$ref 解析恒失败。
        deref_slot = self._new_dv_slot()
        self.emit(f'call void @dv_deref_value(ptr {deref_slot}, ptr {obj_slot})')
        obj_slot = deref_slot

        # 解析 start/stop（默认 start=0, stop=len）
        start_i64 = '0'
        stop_is_len = True
        stop_i64 = None

        if len(args) >= 1 and not self._is_null_arg(args[0]):
            start_dv, _ = self._gen_expression(args[0])
            start_i64 = self.new_register()
            self.emit(f'{start_i64} = extractvalue {LIGHTVALUE_STRUCT} {start_dv}, 1')
        if len(args) >= 2 and not self._is_null_arg(args[1]):
            stop_dv, _ = self._gen_expression(args[1])
            stop_i64 = self.new_register()
            self.emit(f'{stop_i64} = extractvalue {LIGHTVALUE_STRUCT} {stop_dv}, 1')
            stop_is_len = False
        if len(args) >= 3 and not self._is_null_arg(args[2]):
            raise NotImplementedError(
                f"原生后端切片暂不支持 step 参数"
                f"（源码行 {self._stmt_source_line(obj_ast)}）。"
            )

        # 获取对象类型（3=字符串, 27=bytes, 6=列表）——bytes 切片同样走 dv_substr
        type_reg = self.new_register()
        self.emit(f'{type_reg} = load i32, ptr {obj_slot}')
        is_str3 = self.new_register()
        self.emit(f'{is_str3} = icmp eq i32 {type_reg}, 3')
        is_bytes = self.new_register()
        self.emit(f'{is_bytes} = icmp eq i32 {type_reg}, 27')
        is_str = self.new_register()
        self.emit(f'{is_str} = or i1 {is_str3}, {is_bytes}')

        str_lab = self.new_label('slice_str')
        list_lab = self.new_label('slice_list')
        end_lab = self.new_label('slice_end')
        result_slot = self._new_dv_slot()

        not_str_lab = self.new_label('slice_not_str')
        self.emit(f'br i1 {is_str}, label %{str_lab}, label %{not_str_lab}')
        self.emit(f'{not_str_lab}:')
        self.emit(f'br label %{list_lab}')

        # ── 字符串切片：dv_substr(result, str, start, len) ──
        self.emit(f'{str_lab}:')
        if stop_is_len:
            str_len = self.new_register()
            self.emit(f'{str_len} = call i64 @dv_str_len(ptr {obj_slot})')
            slice_len = self.new_register()
            self.emit(f'{slice_len} = sub i64 {str_len}, {start_i64}')
        else:
            slice_len = self.new_register()
            self.emit(f'{slice_len} = sub i64 {stop_i64}, {start_i64}')
        # 处理负长度（start > stop → 空串）
        is_neg = self.new_register()
        self.emit(f'{is_neg} = icmp slt i64 {slice_len}, 0')
        safe_len = self.new_register()
        self.emit(f'{safe_len} = select i1 {is_neg}, i64 0, i64 {slice_len}')
        self.emit(f'call void @dv_substr(ptr {result_slot}, ptr {obj_slot}, i64 {start_i64}, i64 {safe_len})')
        self.emit(f'br label %{end_lab}')

        # ── 列表切片：创建新列表，循环复制 ──
        self.emit(f'{list_lab}:')
        new_list_dv = self._call_dv_func('dv_list_new')
        new_list_slot = self._new_dv_slot()
        self.emit(f'store {LIGHTVALUE_STRUCT} {new_list_dv}, ptr {new_list_slot}')

        list_len = self.new_register()
        self.emit(f'{list_len} = call i64 @dv_list_len(ptr {obj_slot})')

        if stop_is_len:
            stop_val = list_len
        else:
            stop_val = stop_i64

        # i = start
        i_slot = self._gen_alloca('i64')
        self.emit(f'store i64 {start_i64}, ptr {i_slot}')

        cond_lab = self.new_label('slice_cond')
        body_lab = self.new_label('slice_body')
        done_lab = self.new_label('slice_done')

        self.emit(f'br label %{cond_lab}')
        self.emit(f'{cond_lab}:')
        i_val = self.new_register()
        self.emit(f'{i_val} = load i64, ptr {i_slot}')
        cmp = self.new_register()
        self.emit(f'{cmp} = icmp slt i64 {i_val}, {stop_val}')
        self.emit(f'br i1 {cmp}, label %{body_lab}, label %{done_lab}')

        self.emit(f'{body_lab}:')
        elem_slot = self._new_dv_slot()
        self.emit(f'call void @dv_list_get(ptr {elem_slot}, ptr {obj_slot}, i64 {i_val})')
        # 用原地追加模式（result == list 同槽），避免 _call_dv_func 的
        # result_slot 未初始化导致 dv_list_append 跳过 dv_clone。
        cur_list = self.new_register()
        self.emit(f'{cur_list} = load {LIGHTVALUE_STRUCT}, ptr {new_list_slot}')
        list_arg_slot = self._store_dv(cur_list)
        elem_dv = self._load_dv(elem_slot)
        elem_arg_slot = self._store_dv(elem_dv)
        self.emit(f'call void @dv_list_append(ptr {list_arg_slot}, ptr {list_arg_slot}, ptr {elem_arg_slot})')
        new_list = self._load_dv(list_arg_slot)
        self.emit(f'store {LIGHTVALUE_STRUCT} {new_list}, ptr {new_list_slot}')
        next_i = self.new_register()
        self.emit(f'{next_i} = add i64 {i_val}, 1')
        self.emit(f'store i64 {next_i}, ptr {i_slot}')
        self.emit(f'br label %{cond_lab}')

        self.emit(f'{done_lab}:')
        final = self.new_register()
        self.emit(f'{final} = load {LIGHTVALUE_STRUCT}, ptr {new_list_slot}')
        self.emit(f'store {LIGHTVALUE_STRUCT} {final}, ptr {result_slot}')
        self.emit(f'br label %{end_lab}')

        self.emit(f'{end_lab}:')
        result = self._load_dv(result_slot)
        return result, 'dv'

    def _gen_typed_list_comprehension(self, expr) -> Tuple[str, str]:
        """A9-S2: 列表推导 [表达式 遍历 变量 之 列表 若 条件]

        适配层把 v3 ListComprehension 转成 v1 ListComprehension（保留
        expression/variable/iterable/condition 四字段）。这里生成循环：
        创建空列表 → 遍历 iterable → 设循环变量 → 检查 condition → 追加 expression。
        """
        # 生成可迭代对象
        iter_dv, _ = self._gen_expression(expr.iterable)
        iter_slot = self._store_dv(iter_dv)

        # 创建结果列表
        result_dv = self._call_dv_func('dv_list_new')
        result_slot = self._new_dv_slot()
        self.emit(f'store {LIGHTVALUE_STRUCT} {result_dv}, ptr {result_slot}')

        # 获取长度
        list_len = self.new_register()
        self.emit(f'{list_len} = call i64 @dv_list_len(ptr {iter_slot})')

        # 循环变量（用 slot pool 而非 alloca_local，因为 typed codegen
        # 不 flush _pending_allocas，alloca 指令会丢失导致未定义值）
        var_name = expr.variable
        var_slot = self._new_dv_slot()
        self._local_vars[var_name] = var_slot

        # i = 0
        i_slot = self._gen_alloca('i64')
        self.emit(f'store i64 0, ptr {i_slot}')

        cond_lab = self.new_label('lc_cond')
        body_lab = self.new_label('lc_body')
        filter_lab = self.new_label('lc_filter')
        append_lab = self.new_label('lc_append')
        next_lab = self.new_label('lc_next')
        done_lab = self.new_label('lc_done')

        self.emit(f'br label %{cond_lab}')
        self.emit(f'{cond_lab}:')
        i_val = self.new_register()
        self.emit(f'{i_val} = load i64, ptr {i_slot}')
        cmp = self.new_register()
        self.emit(f'{cmp} = icmp slt i64 {i_val}, {list_len}')
        self.emit(f'br i1 {cmp}, label %{body_lab}, label %{done_lab}')

        self.emit(f'{body_lab}:')
        # 取出元素
        elem_dv = self._call_dv_func('dv_list_get', iter_dv, f'i64 {i_val}')
        self.set_var(var_name, elem_dv)

        # 检查条件（如果有）
        if expr.condition is not None:
            cond_dv, _ = self._gen_expression(expr.condition)
            cond_i1 = self._gen_condition_i1(expr.condition, cond_dv)
            self.emit(f'br i1 {cond_i1}, label %{append_lab}, label %{next_lab}')
        else:
            self.emit(f'br label %{append_lab}')

        self.emit(f'{append_lab}:')
        # 计算输出表达式
        out_dv, _ = self._gen_expression(expr.expression)
        # 原地追加模式（result == list 同槽），避免未初始化 result_slot 问题
        cur_list = self.new_register()
        self.emit(f'{cur_list} = load {LIGHTVALUE_STRUCT}, ptr {result_slot}')
        list_arg_slot = self._store_dv(cur_list)
        elem_arg_slot = self._store_dv(out_dv)
        self.emit(f'call void @dv_list_append(ptr {list_arg_slot}, ptr {list_arg_slot}, ptr {elem_arg_slot})')
        new_list = self._load_dv(list_arg_slot)
        self.emit(f'store {LIGHTVALUE_STRUCT} {new_list}, ptr {result_slot}')
        self.emit(f'br label %{next_lab}')

        self.emit(f'{next_lab}:')
        next_i = self.new_register()
        self.emit(f'{next_i} = add i64 {i_val}, 1')
        self.emit(f'store i64 {next_i}, ptr {i_slot}')
        self.emit(f'br label %{cond_lab}')

        self.emit(f'{done_lab}:')
        final = self.new_register()
        self.emit(f'{final} = load {LIGHTVALUE_STRUCT}, ptr {result_slot}')
        return final, 'dv'

    # ============================================================
    # 生成器状态机底层支撑（R10-11b 第四批B）
    # ============================================================

    def _gen_entry_symbolic(self, prefix: str) -> str:
        """分配一个符号名寄存器（不参与 %N 自动编号），供回插 entry 的指令用。

        生成器正文里凡是**稍后文本上要插到 entry 块**的指令，必须用符号名：
        它们在生成时刻排在正文寄存器之后，数字寄存器名会破坏 LLVM 文本的
        单调编号约束；符号名没有这个约束，可被任意块引用。
        """
        self._gen_entry_name_seq += 1
        return f'%g{prefix}{self._gen_entry_name_seq}'

    def _gen_emit_entry_alloca(self, line: str):
        """生成器中发射 alloca：强制落进 entry 块。

        普通段里 `alloca` 就地发射没问题（每个块只进一次）；生成器的 `ret void`
        之后会从 entry 的 switch 直接跳进恢复块，就地 alloca 的块**不支配**恢复块，
        循环计数器（`遍历`/`范围`）就会变成 "instruction does not dominate all uses"。
        故生成器内所有 alloca 统一提到 entry。
        """
        if self._gen_entry_insert_idx is None:
            self.emit(line)
            return
        self._lines.insert(self._gen_entry_insert_idx, line)
        self._gen_entry_insert_idx += 1

    def _gen_alloca(self, ir_type: str) -> str:
        """发射一条 alloca，返回寄存器名（生成器/协程内自动提到 entry 块）。"""
        if self._gen_entry_insert_idx is not None:
            # T-0954：生成器每次 resume 都是重新调用状态机函数，entry 里的栈
            # alloca 每次都拿新的未初始化栈内存 → 遍历的 idx/len/gen_flag 跨
            # `生成` 丢失（第二轮 resume 读到垃圾）。改走 gen->scratch 持久堆槽，
            # 指令回插 entry（符号名），零初始化由运行时保证。
            idx = getattr(self, '_gen_scratch_index', 0)
            self._gen_scratch_index = idx + 1
            reg = self._gen_entry_symbolic('a')
            self._lines.insert(
                self._gen_entry_insert_idx,
                f'{reg} = call ptr @dv_gen_scratch(ptr %gen, i32 {idx}, i32 8)')
            self._gen_entry_insert_idx += 1
            return reg
        # R159-A（L-216 连带面）：协程同样必须提到 entry —— 挂起后从 switch 直接
        # 跳进 resume 块，就地 alloca 的块不支配 resume 块（遍历循环计数器即触发
        # "Instruction does not dominate all uses"）。用符号名回插，避免与正文
        # 数字寄存器编号冲突（同生成器口径）。
        #
        # R161-C（L-221/L-233，ASan + IR 实证的真根因）：**光提到 entry 不够**。
        # `dv_coro_resume` 每次都是**重新调用** `_coro_xxx`，entry 块的 alloca 每次
        # 都重新执行、返回一段**未初始化**的新栈内存 ⇒ 挂在循环计数器上的值跨挂起
        # 丢失。实测：`遍历 句 之 表: 设 合计 为 合计 加上 等待 句` 只跑**一轮**
        # （SUM=1 而非 3；W1 只打印 ITEM=1）——循环计数器 `%gc15` 是 alloca，resume
        # 后读到 0 ⇒ 条件 `i < len` 不成立 ⇒ 提前退出。
        # 修法：协程内的标量 alloca 改从 `coro->locals` **持久帧槽**取（与临时槽同
        # 一编号空间），再 GEP 到 **i64 字段**（偏移 8，避开偏移 0 的 `type` 字段）。
        # 这样：① 跨 resume 存活（堆分配）；② `type` 恒为 0（dv_coro_create 已
        # dv_null 初始化）⇒ `dv_coro_free` 对该槽为无操作，不会误释放标量字节。
        if self._coro_entry_insert_idx is not None:
            idx = self._coro_temp_slot_index
            self._coro_temp_slot_index += 1
            base = self._coro_temp_slot_base if self._coro_temp_slot_base is not None else 0
            slot = self._gen_entry_symbolic('gs')
            self._lines.insert(
                self._coro_entry_insert_idx,
                f'{slot} = call ptr @dv_coro_get_local(ptr %coro, i32 {base + idx})')
            self._coro_entry_insert_idx += 1
            field = self._gen_entry_symbolic('gf')
            self._lines.insert(
                self._coro_entry_insert_idx,
                f'{field} = getelementptr inbounds {LIGHTVALUE_STRUCT}, '
                f'ptr {slot}, i32 0, i32 1')
            self._coro_entry_insert_idx += 1
            return field
        reg = self.new_register()
        self.emit(f'{reg} = alloca {ir_type}')
        return reg

    def _gen_new_slot(self) -> str:
        """在生成器堆槽数组里取一个 LightValue 槽位。

        与普通段的 `_new_dv_slot`（栈上临时池）对应：生成器的槽必须活过
        `ret void`，所以放堆上；取槽指令一律插在 entry 块，保证支配所有恢复块。
        """
        if self._gen_slot_index >= self._gen_slot_budget:
            raise RuntimeError(
                f"生成器槽位溢出：段落「{self._current_func}」用掉 "
                f"{self._gen_slot_index} / {self._gen_slot_budget} 个槽位")
        idx = self._gen_slot_index
        self._gen_slot_index += 1
        reg = self._gen_entry_symbolic('s')
        self._lines.insert(
            self._gen_entry_insert_idx,
            f'{reg} = call ptr @dv_gen_slot(ptr %gen, i32 {idx})')
        self._gen_entry_insert_idx += 1
        return reg

    @staticmethod
    def _iter_ast_children(node):
        """遍历 AST 节点的子节点（dataclass 字段里的节点 / 节点列表）。

        slots dataclass 上 `vars()` 不可用，只能走 `dataclasses.fields`。
        `line`/`column` 等 int 字段天然被跳过（不是 dataclass）。
        """
        try:
            from dataclasses import fields, is_dataclass
        except ImportError:  # pragma: no cover
            return
        if not is_dataclass(node):
            return
        for f in fields(node):
            # R118 收口：TryStatement 的现代 `catch_clauses` 与向后兼容 `catch_body`
            # 是同一 catch 体的两份表示。预扫 `_段内生成点` 若两者都下探，会把段内
            # `生成` 点重复计数（预扫 > 发射）→ entry switch 引用未发射的恢复标签
            # （clang: use of undefined value '%gen_resume_…'）。有 catch_clauses 时
            # 跳过 catch_body；CatchClause 自身无 catch_clauses 字段，其 catch_body 照常下探。
            if f.name == 'catch_body' and getattr(node, 'catch_clauses', None):
                continue
            try:
                v = getattr(node, f.name)
            except Exception:
                continue
            # T-0971：IfStatement.elseif_bodies 等字段是**嵌套列表**（List[List[ASTNode]]）。
            # 旧实现只展开一层，`elif` 体里的 `生成` 点预扫漏计 → 状态机 entry 的
            # switch 少 case-range ⇒ 挂起后恢复落到 switch_end，后续语句静默跳过。
            # 统一递归展开任意深度的 list/tuple 容器，只产出 AST 节点。
            待展开 = [v]
            while 待展开:
                项 = 待展开.pop()
                if isinstance(项, (list, tuple)):
                    待展开.extend(项)
                elif is_dataclass(项):
                    yield 项

    def _段内生成点(self, body, 计数: bool) -> int:
        """统计段落体里的 `生成` 点数（不深入嵌套段落/类定义——它们各自成函数）。

        这是**发射前**的预扫：状态机 entry 块的 switch 需要先把全部恢复标签
        造出来，标签数取决于生成点数。
        """
        计数结果 = 0
        栈 = [s for s in (body or []) if s is not None]
        while 栈:
            node = 栈.pop()
            if isinstance(node, ast.YieldStatement):
                if not 计数:
                    return 1
                计数结果 += 1
                continue
            if isinstance(node, (ast.SegmentDefinition, ast.ClassDefinition)):
                continue
            for child in self._iter_ast_children(node):
                栈.append(child)
        return 计数结果

    def _段是生成器(self, body) -> bool:
        return self._段内生成点(body, 计数=False) > 0

    def _当前块已终止(self) -> bool:
        """最近一条实际发射的指令是不是终止指令（ret/br/switch/…）。

        生成器收尾要追加「finish + ret」，但正文可能已经以 `ret void`（生成点或
        `返回`）结尾——此时必须先起新块，否则同一块里出现两个终止指令。
        """
        for line in reversed(self._lines):
            s = line.strip()
            if not s or s.startswith(';'):
                continue
            if s.endswith(':'):
                # 最后一条是标签 —— 当前块是刚开的空块，还没写终止指令。
                # 这正是「正文以 `生成`/`返回` 收尾」和「循环正常结束」两种
                # 情形的共同形态，都必须补一条 br 到收尾块。
                return False
            return (s.startswith('ret ') or s.startswith('br ')
                    or s.startswith('switch ') or s.startswith('unreachable')
                    or s.startswith('indirectbr ') or s.startswith('resume '))
        return False

    def _gen_typed_list_from_args(self, args: List[str]) -> str:
        """C3-1：从一组已生成的 LightValue 构造列表（`列(1, 2, 3)`）。"""
        list_dv = self._call_dv_func('dv_list_new')
        list_slot = self._new_dv_slot()
        self.emit(f'store {LIGHTVALUE_STRUCT} {list_dv}, ptr {list_slot}')
        for elem_dv in args:
            cur = self.new_register()
            self.emit(f'{cur} = load {LIGHTVALUE_STRUCT}, ptr {list_slot}')
            new_list = self._call_dv_func('dv_list_append', cur, elem_dv)
            self.emit(f'store {LIGHTVALUE_STRUCT} {new_list}, ptr {list_slot}')
        final = self.new_register()
        self.emit(f'{final} = load {LIGHTVALUE_STRUCT}, ptr {list_slot}')
        return final

    def _gen_typed_dict_literal(self, expr) -> Tuple[str, str]:
        """C3-2：字典字面量 `[键: 值]`。runtime 侧 dv_dict_new/dv_dict_set 已有，
        缺的只是字面量构造——逐条目 dv_dict_set 进空字典。
        `**展开`（entries 里 key 为 None）本轮不做，显式报错。
        """
        dict_dv = self._call_dv_func('dv_dict_new')
        dict_slot = self._new_dv_slot()
        self.emit(f'store {LIGHTVALUE_STRUCT} {dict_dv}, ptr {dict_slot}')
        for entry in expr.entries:
            key, value = entry
            if key is None:
                self._reject_unsupported_expr('DictExpand', entry)
            key_dv, _ = self._gen_expression(key)
            value_dv, _ = self._gen_expression(value)
            cur = self.new_register()
            self.emit(f'{cur} = load {LIGHTVALUE_STRUCT}, ptr {dict_slot}')
            new_dict = self._call_dv_func('dv_dict_set', cur, key_dv, value_dv)
            self.emit(f'store {LIGHTVALUE_STRUCT} {new_dict}, ptr {dict_slot}')
        final = self.new_register()
        self.emit(f'{final} = load {LIGHTVALUE_STRUCT}, ptr {dict_slot}')
        return final, 'dv'

    def _gen_typed_string_interpolation(self, expr) -> Tuple[str, str]:
        """C3-2：字符串插值降级实现——拆成若干段 + 字符串拼接（dv_concat）。

        不真做 format 机制：每段先求值成字符串（字面段直接进字符串常量，
        表达式段求值后用 dv_concat 自动转字符串），逐段拼起来。
        """
        result_dv = self._create_str_dv(self.gen_string_constant(""))
        for part in expr.parts:
            if isinstance(part, str):
                part_dv = self._create_str_dv(self.gen_string_constant(part))
            else:
                part_dv, _ = self._gen_expression(part)
            result_dv = self._call_dv_func('dv_concat', result_dv, part_dv)
        return result_dv, 'dv'

    def _gen_typed_list_literal(self, expr) -> Tuple[str, str]:
        list_dv = self._call_dv_func('dv_list_new')
        list_slot = self._new_dv_slot()
        self.emit(f'store {LIGHTVALUE_STRUCT} {list_dv}, ptr {list_slot}')
        for elem in expr.elements:
            elem_dv, _ = self._gen_expression(elem)
            cur = self.new_register()
            self.emit(f'{cur} = load {LIGHTVALUE_STRUCT}, ptr {list_slot}')
            new_list = self._call_dv_func('dv_list_append', cur, elem_dv)
            self.emit(f'store {LIGHTVALUE_STRUCT} {new_list}, ptr {list_slot}')
        final = self.new_register()
        self.emit(f'{final} = load {LIGHTVALUE_STRUCT}, ptr {list_slot}')
        return final, 'dv'

    def _gen_typed_tuple_literal(self, expr) -> Tuple[str, str]:
        """R10-11a：元组字面量 (a, b) → dv_tuple_new + dv_tuple_append 逐元素构造"""
        tuple_dv = self._call_dv_func('dv_tuple_new')
        tuple_slot = self._new_dv_slot()
        self.emit(f'store {LIGHTVALUE_STRUCT} {tuple_dv}, ptr {tuple_slot}')
        for elem in expr.elements:
            elem_dv, _ = self._gen_expression(elem)
            cur = self.new_register()
            self.emit(f'{cur} = load {LIGHTVALUE_STRUCT}, ptr {tuple_slot}')
            new_tuple = self._call_dv_func('dv_tuple_append', cur, elem_dv)
            self.emit(f'store {LIGHTVALUE_STRUCT} {new_tuple}, ptr {tuple_slot}')
        final = self.new_register()
        self.emit(f'{final} = load {LIGHTVALUE_STRUCT}, ptr {tuple_slot}')
        return final, 'dv'

    def _gen_typed_conditional(self, expr) -> Tuple[str, str]:
        cond_dv, _ = self._gen_expression(expr.condition)
        zero_dv = self._create_int_dv('0')
        cond_slot = self._store_dv(cond_dv)
        zero_slot = self._store_dv(zero_dv)
        eq = self.new_register()
        self.emit(f'{eq} = call i32 @dv_eq(ptr {cond_slot}, ptr {zero_slot})')
        final = self.new_register()
        self.emit(f'{final} = icmp ne i32 {eq}, 0')

        then_lab = self.new_label('cond_then')
        else_lab = self.new_label('cond_else')
        end_lab = self.new_label('cond_end')
        result_slot = self._new_dv_slot()
        self.emit(f'br i1 {final}, label %{else_lab}, label %{then_lab}')

        self.emit(f'{then_lab}:')
        then_dv, _ = self._gen_expression(expr.then_expr)
        self.emit(f'store {LIGHTVALUE_STRUCT} {then_dv}, ptr {result_slot}')
        self.emit(f'br label %{end_lab}')

        self.emit(f'{else_lab}:')
        else_dv, _ = self._gen_expression(expr.else_expr)
        self.emit(f'store {LIGHTVALUE_STRUCT} {else_dv}, ptr {result_slot}')
        self.emit(f'br label %{end_lab}')

        self.emit(f'{end_lab}:')
        loaded = self.new_register()
        self.emit(f'{loaded} = load {LIGHTVALUE_STRUCT}, ptr {result_slot}')
        return loaded, 'dv'

    # ============================================================
    # 语句生成（重写，使用 LightValue）
    # ============================================================

    # A2-1：AstAdapter（src/compiler.py:305-307）对它不认识的 v3 节点不报错，
    # 而是包成 `ExpressionStatement(Identifier("<unknown:XXX>"))`。原生腿于是把
    # `全局 计数。`/`生成 X。` 编成一次标识符取值，既不实现也不提示——产物行为错误
    # 却编译成功。下面这个前缀就是那道伪装的唯一识别特征。
    _ADAPTER_UNKNOWN_PREFIX = '<unknown:'
    # 内置函数关键字参数签名：函数名 -> {关键字名: 位置索引}。
    # 打开文件(路径, 模式, encoding)；sort/排序(列表, reverse)。
    _BUILTIN_KWARGS = {
        '打开文件': {'encoding': 2},
        # R117-B 桶②：JSONL.light 写 open(路径, "r", encoding="utf-8")
        'open': {'encoding': 2},
        'sort': {'reverse': 1},
        'list_sort': {'reverse': 1},
        '排序': {'reverse': 1},
        '列表排序': {'reverse': 1},
        # T-1082：排序列表(序列, 反向, 键) 与 Python sorted(reverse=,key=) 对齐。
        '排序列表': {'reverse': 1, '键': 2, 'key': 2},
        'sorted_list': {'reverse': 1, '键': 2, 'key': 2},
        'sorted': {'reverse': 1, 'key': 2},
    }

    # 转译后端的正确调用方式，所有拒绝文案共用一份，避免文案漂移
    _FALLBACK_HINT = '原生后端暂不支持，请用转译后端（python -m cli.light_unified run）'

    @staticmethod
    def _stmt_source_line(stmt) -> str:
        """取语句的源码行号；取不到就说明取不到，不许伪造一个 0 出来。"""
        line = getattr(stmt, 'lineno', None)
        if not line:
            # AstAdapter 造 ExpressionStatement 时不带行号，内层表达式也没有
            inner = getattr(stmt, 'expression', None)
            line = getattr(inner, 'lineno', None) if inner is not None else None
        return str(line) if line else '未知（适配层未保留行号）'

    def _reject_unsupported_stmt(self, type_name: str, stmt):
        """原生后端遇到未实现的语句类型：显式炸，不许静默丢弃。"""
        # T-1869（3F）：L4 外语嵌入块（引 Python/Py/C/Go/MoonBit）在适配层会落成
        # `<unknown:EmbedBlock>`；原生腿不内嵌这些外部语言运行时，也不允许静默
        # 回退到 Python，必须给出明确的 L4 诊断并指路显式开关 + 转译腿。
        if type_name == "EmbedBlock":
            raise NotImplementedError(
                f"原生腿不支持 L4 外语嵌入块「EmbedBlock」"
                f"（源码行 {self._stmt_source_line(stmt)}）："
                f"原生腿不加载 Python/C/Go/MoonBit 外部语言运行时，也不会静默回退到 Python；"
                f"请改用 `--backend src --enable-l4` 转译腿运行/编译，或移除该嵌入块。"
            )
        raise NotImplementedError(
            f"原生后端暂不支持语句类型「{type_name}」"
            f"（源码行 {self._stmt_source_line(stmt)}）：{self._FALLBACK_HINT}"
        )

    def _reject_unsupported_expr(self, type_name: str, expr):
        """C3-1：原生后端遇到未实现的表达式类型：显式炸，不许静默编成整数 0。

        与 `_reject_unsupported_stmt` 同一口径（复用行号获取逻辑），区别只在
        「表达式」三字——让用户知道自己写坏的是表达式不是语句。
        """
        raise NotImplementedError(
            f"原生后端暂不支持表达式「{type_name}」"
            f"（源码行 {self._stmt_source_line(expr)}）：{self._FALLBACK_HINT}"
        )

    def _ends_with_terminator(self, stmts):
        """T-1108：循环外的 `跳过/跳出` 是 pass（对齐转译腿 code_generator.py:2194-2203）。

        基类无条件把 Break/Continue 当块终止，于是 `尝试 ... 捕获 错误: 跳过。`
        （捕获块外层没有循环）被当成已终止：`_gen_typed_try` 不再补 br，而
        `跳过` 在循环外本就不发射任何指令 ⇒ LLVM 报「基本块缺少终止指令」。
        这里只对 break/continue 增加循环上下文门禁（有循环 label 栈才算终止），
        其余形态（返回/if 全分支终止等）沿用基类递归。
        """
        if not stmts:
            return False
        last = stmts[-1]
        if isinstance(last, ast.BreakStatement):
            return bool(self._loop_break_labels)
        if isinstance(last, ast.ContinueStatement):
            return bool(self._loop_continue_labels)
        return super()._ends_with_terminator(stmts)

    def _reject_unknown_call(self, name: str, expr, kind: str = '段落'):
        """C3-1：调用了未定义的段落/函数：列出本模块已定义候选，不许静默编成 0。

        拼错名字的调用（`计算总和(表)` 写成 `计算总和`）是最坑的静默降级——
        旧行为编成 `结果 = 0` 且编译成功。现在报错并给出候选，省掉猜名字的时间。
        候选多于 10 个时截断到前 10 个 + 总数。
        """
        # T9A：从模块限定 key 中提取裸段名作为候选（去重）
        candidates = sorted(set(self._seg_raw_name(k) for k in self._segments.keys()))
        if len(candidates) > 10:
            cand_text = ', '.join(candidates[:10]) + f' 等共 {len(candidates)} 个'
        elif candidates:
            cand_text = ', '.join(candidates)
        else:
            cand_text = '（本模块未定义任何段落）'
        raise NotImplementedError(
            f"未定义的{kind}：{name}（源码行 {self._stmt_source_line(expr)}）。"
            f"本模块已定义：{cand_text}。{self._FALLBACK_HINT}"
        )

    def _gen_statement(self, stmt):
        if stmt is None:
            return
        # R161-B（L-217，设计 §6.3）：每条语句入口 mark、出口 reset —— 语句级
        # 临时值（拼接/repr/JSON/解引用… 的 arena 缓冲）整链回收，把「每次字面量
        # /临时串求值都泄漏」变成「随语句回收」。逃逸到具名槽/容器/返回值的值
        # 已在各自逃逸点提升为 OWNED（dv_move/dv_copy_own/dv_ret_finalize），
        # 不在本语句的回收范围内。
        self._stmt_push()
        try:
            self._gen_statement_inner(stmt)
        finally:
            self._stmt_pop()

    def _gen_statement_inner(self, stmt):
        # 设置调试位置（用于 !dbg 元数据）
        if self._debug:
            line = getattr(stmt, 'lineno', 0) if stmt else 0
            col = getattr(stmt, 'col_offset', 0) if stmt else 0
            self._set_debug_location(line, col)
        if isinstance(stmt, ast.VariableDeclaration):
            self._gen_typed_var_decl(stmt)
        elif isinstance(stmt, ast.Assignment):
            self._gen_typed_assignment(stmt)
        elif hasattr(ast, 'SelfAssignment') and isinstance(stmt, ast.SelfAssignment):
            self._gen_typed_self_assignment(stmt)
        elif isinstance(stmt, ast.CompoundAssignment):
            self._gen_typed_compound_assignment(stmt)
        elif isinstance(stmt, ast.IfStatement):
            self._gen_typed_if(stmt)
        elif isinstance(stmt, ast.ForeachStatement):
            self._gen_typed_foreach(stmt)
        elif isinstance(stmt, ast.WhileStatement):
            self._gen_typed_while(stmt)
        elif isinstance(stmt, ast.ReturnStatement):
            self._gen_typed_return(stmt)
        elif isinstance(stmt, ast.BreakStatement):
            self._gen_typed_break(stmt)
        elif isinstance(stmt, ast.ContinueStatement):
            self._gen_typed_continue(stmt)
        elif isinstance(stmt, ast.PrintStatement):
            self._gen_typed_print(stmt)
        elif isinstance(stmt, ast.TryStatement):
            self._gen_typed_try(stmt)
        elif isinstance(stmt, ast.ThrowStatement):
            self._gen_typed_throw(stmt)
        elif hasattr(ast, 'AssertStmt') and isinstance(stmt, ast.AssertStmt):
            self._gen_typed_assert(stmt)
        elif hasattr(ast, 'WithStatement') and isinstance(stmt, ast.WithStatement):
            self._gen_typed_with(stmt)
        elif isinstance(stmt, ast.ExpressionStatement):
            expr = stmt.expression
            # A2-1：先拆掉适配层的伪装——`<unknown:XXX>` 不是标识符，是一条被
            # 悄悄降级的语句，必须报出它原来的 v3 类型名。
            if isinstance(expr, ast.Identifier) and isinstance(expr.name, str) \
                    and expr.name.startswith(self._ADAPTER_UNKNOWN_PREFIX):
                inner = expr.name[len(self._ADAPTER_UNKNOWN_PREFIX):].rstrip('>')
                # R10-11b 后：`生成` 由适配层转成一等 YieldStatement 节点并走
                # _gen_typed_yield 状态机（本文件生成器段）。若这里仍出现
                # <unknown:YieldStmt> 伪装标识符，说明适配层漏转，必须报错而
                # 不许静默跳过（防静默降级）。
                self._reject_unsupported_stmt(inner, stmt)
            if isinstance(expr, ast.FunctionCall) and isinstance(expr.name, ast.PropertyAccess):
                method_name = expr.name.property_name
                obj = expr.name.obj
                # L-186（R131-C）：补 排序/反转——dv_list_sort/reverse 返回新列表不原地改，
                # 裸局部变量接收者须写回绑定（字段路径见 4224 名单）。
                mutating_methods = {'追加', 'append', '清空', 'clear', '设置', 'set', '插入', 'insert', '删除', 'remove', '弹出', 'pop', '移除', '弹栈',
                                    '排序', 'sort', '反转', 'reverse'}
                if method_name in mutating_methods:
                    # R125-A2：已跟踪类实例撞 mutating 名 → 走类方法、不写回返回值
                    # （机制与安全边界详注见 _recv_is_instance_method docstring）
                    if isinstance(obj, ast.Identifier) and self._recv_is_instance_method(expr.name, method_name):
                        self._gen_expression(expr)
                        return
                    # 情形一：裸局部变量 x.追加(...) —— 调用后把返回值写回 x 绑定
                    if isinstance(obj, ast.Identifier):
                        obj_name = obj.name
                        result_dv, _ = self._gen_expression(expr)
                        self.set_var(obj_name, result_dv)
                        return
            self._gen_expression(expr)
        elif isinstance(stmt, ast.SegmentDefinition):
            # R130-A：嵌套段落定义。定义本身 no-op——它已作为独立 @_seg_<safe>
            # 由 _collect_segment 递归注册生成；段名引用经 _lookup_nested_seg 解析。
            return
        elif isinstance(stmt, ast.ImportStatement):
            pass
        elif hasattr(ast, 'AsyncScope') and isinstance(stmt, ast.AsyncScope):
            self._gen_async_scope(stmt)
        elif isinstance(stmt, ast.YieldStatement):
            self._gen_typed_yield(stmt)
        elif hasattr(ast, 'ScopeDeclaration') and isinstance(stmt, ast.ScopeDeclaration):
            # R114-S1：`全局 计数。` / `外层 值。`（v3 ScopeDeclStmt）
            self._gen_typed_scope_decl(stmt)
        elif hasattr(ast, 'MatchStatement') and isinstance(stmt, ast.MatchStatement):
            # R115-A：`匹配 值：情况 …：`（v3 MatchStmt）
            self._gen_typed_match(stmt)
        elif hasattr(ast, 'DestructuringAssignment') and isinstance(stmt, ast.DestructuringAssignment):
            # R115-A：`设 [甲, 乙] 为 列表` / `设 甲, 乙 为 列表`
            self._gen_typed_destructuring(stmt)
        elif hasattr(ast, 'RunAsyncStmt') and isinstance(stmt, ast.RunAsyncStmt):
            self._gen_typed_run_async(stmt)
        else:
            # A2-1：链尾兜底。以前这里什么都没有，未知语句被静默吃掉。
            self._reject_unsupported_stmt(type(stmt).__name__, stmt)

    def _gen_typed_scope_decl(self, stmt: ast.ScopeDeclaration):
        """R114-S1：作用域声明 `全局 计数。` / `外层 值。`（v3 ScopeDeclStmt）。

        转译腿把它编成 Python 的 `global` / `nonlocal`。原生腿没有 Python 那套
        作用域栈，但有等价物：模块级变量本来就是 LLVM 全局 `@__var_<名字>`
        （`gen_global_var` 登记、`finalize` 发射），且 `get_var` / `set_var` 已经是
        **「`_globals` 优先于 `_local_vars`」**。所以 `全局 X` 在原生腿的落地就是
        把 X 挂进 `_globals`：之后段落体内对 X 的读写自动改走全局槽，语义与
        Python 的 `global` 一致——写回模块级变量，而不是新建一个同名局部槽。

        `外层`（nonlocal）只在嵌套段落里有意义。R130-A 起嵌套段落（SegmentDefinition）
已支持（**值捕获**），但**不做引用捕获**（红线 4），故 `外层` 跨层重绑仍不支持
→ 如实拒绝，绝不静默降级成 `全局`。
        """
        kind = getattr(stmt, 'kind', 'global') or 'global'
        names = list(getattr(stmt, 'names', []) or [])
        if kind != 'global':
            # `外层` 落在非嵌套段落里本来就无意义；这里按「未支持」口径报，
            # 不做任何降级。
            self._reject_unsupported_stmt('ScopeDeclStmt(nonlocal/外层)', stmt)
        # 与转译后端同口径：`全局` 只许写在段落体内（模块级变量本就是最外层，
        # 写了没意义，且会把段落内同名局部变量悄悄抬成全局）。
        if getattr(self, '_current_func', None) == '__init__':
            # 文案里带上 `ScopeDeclStmt`：C3-4 的口径是「每个未支持节点都要能自报
            # 家门」，只说「只能写在段落体内」会让它报了错却没人知道是哪类语句。
            raise NotImplementedError(
                f"原生后端暂不支持语句类型「ScopeDeclStmt」"
                f"（源码行 {self._stmt_source_line(stmt)}）："
                f"「全局」只能写在段落（函数）体内，模块级的变量本来就在最外层作用域，"
                f"无需声明。{self._FALLBACK_HINT}")
        for name in names:
            if not name:
                continue
            if name not in self._globals:
                self.gen_global_var(name)
            # 段落体内若已被 _collect_vars_from_stmts 批量预分配了同名局部槽，
            # 显式摘掉：读写已改走全局槽，留着只是个永不使用的 alloca，还会
            # 误导后来人以为这里写的是局部。
            self._local_vars.pop(name, None)

    # ------------------------------------------------------------------
    # R115-A：`匹配 …：情况 …：` 与 `设 [甲, 乙] 为 …`
    # ------------------------------------------------------------------

    # 本轮支持的模式种类：字面量 + 通配 + 变量绑定 + 守卫 + 序列 + 结构 + 类型模式。
    # 其余（嵌套分组解构等适配层未保留结构信息的形态）仍显式拒绝——静默降级成
    # 「默认分支」是最坏的假绿。
    _MATCH_LITERAL_KINDS = frozenset({'number', 'string', 'bool', 'null', 'literal'})

    # 光明类型名 → 运行时 isinstance 接受的英文名（对齐转译后端 _TYPE_NAME_MAP）。
    # 'object'/'任意' 在原生腿无对应标量类型，特殊当成「永远命中」（对齐 Python
    # `case object():` 匹配一切）。
    _MATCH_TYPE_NAME_MAP = {
        '整数': 'int', '整数型': 'int', '整型': 'int',
        '小数': 'float', '浮数': 'float', '浮点数': 'float', '浮点': 'float',
        '文本': 'str', '串': 'str', '字符串': 'str',
        '列表': 'list', '列': 'list', '数组': 'list',
        '字典': 'dict', '典': 'dict', '词典': 'dict', '映射': 'dict',
        '集合': 'set', '集': 'set',
        '布尔': 'bool', '布尔值': 'bool',
        '空': 'NoneType', '空值': 'NoneType',
        '任意': 'object', '任意类型': 'object',
    }

    def _match_type_name(self, name: str):
        """光明类型名 → 运行时 isinstance 名；未知返回 None（调用方应炸出）。

        'object' 作为合法但「永远命中」的特例，由调用方识别。
        """
        return self._MATCH_TYPE_NAME_MAP.get(name)

    def _bind_match_var(self, name, value_slot):
        """把 value_slot 里的 LightValue 绑定到模式变量 name。

        name 为 '' 或 '_' 时不动（通配/匿名）。底层 set_var 要求 name 已在
        entry 块预分配（见 _collect_vars_from_stmts 对匹配模式的预收集）。
        """
        if not name or name == '_':
            return
        dv = self._load_dv(value_slot)
        self.set_var(name, dv)

    def _gen_match_key_literal(self, key_py: str) -> str:
        """把字典模式的键（Python 字面量文本）落成 LightValue 槽位。

        key_py 形如 '"甲"' / '3' / 'True' / 'False' / 'None'。返回存该值的槽位指针。
        """
        if key_py[:1] in ('"', "'"):
            inner = key_py[1:-1]
            ptr = self.gen_string_constant(inner)
            slot = self._new_dv_slot()
            self.emit(f'call void @dv_str(ptr {slot}, ptr {ptr})')
            return slot
        if key_py == 'True':
            slot = self._new_dv_slot()
            self.emit(f'call void @dv_bool(ptr {slot}, i32 1)')
            return slot
        if key_py == 'False':
            slot = self._new_dv_slot()
            self.emit(f'call void @dv_bool(ptr {slot}, i32 0)')
            return slot
        if key_py == 'None':
            slot = self._new_dv_slot()
            self.emit(f'call void @dv_null(ptr {slot})')
            return slot
        try:
            if '.' in key_py or 'e' in key_py.lower():
                fv = float(key_py)
                return self._store_dv(self._call_dv_func('dv_float', f'double {fv}'))
            iv = int(key_py)
            return self._store_dv(self._create_int_dv(str(iv)))
        except ValueError:
            ptr = self.gen_string_constant(key_py)
            slot = self._new_dv_slot()
            self.emit(f'call void @dv_str(ptr {slot}, ptr {ptr})')
            return slot

    def _gen_typed_match(self, stmt: ast.MatchStatement):
        """R139-C：原生腿补齐变量绑定 / 守卫 / 序列 / 结构 / 类型模式。

        语义对齐转译后端（发 Python `match/case`）：按 cases 源码顺序逐条比较，
        命中第一条就执行并跳出；全不中且有 `情况 _：` → 走它；否则 no-op。
        """
        cases = list(getattr(stmt, 'cases', []) or [])
        subject_dv, _ = self._gen_expression(stmt.subject)
        subject_slot = self._store_dv(subject_dv)
        if not cases:
            return

        end_lab = self.new_label('match_end')
        test_labs = [self.new_label(f'match_test_{i}') for i in range(len(cases))]
        body_labs = [self.new_label(f'match_body_{i}') for i in range(len(cases))]

        self.emit(f'br label %{test_labs[0]}')
        for i, case in enumerate(cases):
            self.emit(f'{test_labs[i]}:')
            pat = getattr(case, 'pattern', None)
            kind = (getattr(pat, 'kind', '') or '') if pat is not None else ''
            next_lab = test_labs[i + 1] if i + 1 < len(cases) else end_lab

            rejected = False
            if kind == 'wildcard' or (kind == 'variable' and getattr(pat, 'binding', '') == '_'):
                # 无可反驳模式：必命中（保持原样发射，不做静默丢弃）。
                self.emit(f'br label %{body_labs[i]}')
            elif kind == 'variable':
                # `情况 甲：` —— 捕获整值，永远命中。
                self._bind_match_var(pat.binding, subject_slot)
                self.emit(f'br label %{body_labs[i]}')
            elif kind in self._MATCH_LITERAL_KINDS:
                lit_slot = self._store_dv(self._gen_match_pattern_literal(pat))
                eq = self.new_register()
                self.emit(f'{eq} = call i32 @dv_eq(ptr {subject_slot}, ptr {lit_slot})')
                hit = self.new_register()
                self.emit(f'{hit} = icmp ne i32 {eq}, 0')
                self.emit(f'br i1 {hit}, label %{body_labs[i]}, label %{next_lab}')
            elif kind in ('type_check', 'list', 'tuple', 'dict'):
                # 其余支持形态走 CPS 匹配：命中 → body_lab[i]，失配 → next_lab。
                self._gen_match_pattern_cps(pat, subject_slot, body_labs[i], next_lab)
            else:
                self._reject_unsupported_stmt(
                    f'MatchStmt(pattern={kind or "未知"})', stmt)
                # 拒绝后不能落到 body（会执行未匹配分支），直接跳到下一支。
                self.emit(f'br label %{next_lab}')
                rejected = True

            if rejected:
                continue

            # ---- 分支体（守卫在此求值）----
            self.emit(f'{body_labs[i]}:')
            self._gen_match_case_body_with_guard(case, test_labs, i, end_lab)
        self.emit(f'{end_lab}:')

    def _gen_match_case_body_with_guard(self, case, test_labs, i, end_lab):
        """执行分支体；若有守卫且守卫为假，落到下一支（而非默认分支）。"""
        guard = getattr(case, 'guard', None)
        if guard is not None:
            guard_dv, _ = self._gen_expression(guard)
            guard_slot = self._store_dv(guard_dv)
            truthy = self.new_register()
            self.emit(f'{truthy} = call i32 @dv_to_bool(ptr {guard_slot})')
            g = self.new_register()
            self.emit(f'{g} = icmp ne i32 {truthy}, 0')
            next_lab = test_labs[i + 1] if i + 1 < len(test_labs) else end_lab
            guard_ok = self.new_label('guard_ok')
            self.emit(f'br i1 {g}, label %{guard_ok}, label %{next_lab}')
            self.emit(f'{guard_ok}:')
        body = list(getattr(case, 'body', []) or [])
        for s in body:
            self._gen_statement(s)
        if not self._ends_with_terminator(body):
            self.emit(f'br label %{end_lab}')

    def _gen_match_pattern_cps(self, pat, subject_slot, hit_lab, fail_lab):
        """递归匹配单个模式（CPS）：命中 → br hit_lab（已做绑定），失配 → br fail_lab。

        注意：本方法只负责把控制流引向 hit_lab / fail_lab，不发射这两个 label
        （由调用方在落点处补），从而让嵌套匹配能串联到外层基本块。
        """
        kind = getattr(pat, 'kind', '') or ''
        if kind == 'wildcard':
            self.emit(f'br label %{hit_lab}')
        elif kind == 'variable':
            self._bind_match_var(getattr(pat, 'binding', ''), subject_slot)
            self.emit(f'br label %{hit_lab}')
        elif kind in self._MATCH_LITERAL_KINDS:
            lit_slot = self._store_dv(self._gen_match_pattern_literal(pat))
            eq = self.new_register()
            self.emit(f'{eq} = call i32 @dv_eq(ptr {subject_slot}, ptr {lit_slot})')
            hit = self.new_register()
            self.emit(f'{hit} = icmp ne i32 {eq}, 0')
            self.emit(f'br i1 {hit}, label %{hit_lab}, label %{fail_lab}')
        elif kind == 'type_check':
            self._gen_match_type_check_cps(pat, subject_slot, hit_lab, fail_lab)
        elif kind in ('list', 'tuple'):
            self._gen_match_sequence_cps(pat, kind, subject_slot, hit_lab, fail_lab)
        elif kind == 'dict':
            self._gen_match_mapping_cps(pat, subject_slot, hit_lab, fail_lab)
        elif kind == 'rest':
            # rest 只在序列内部展开；独立出现按「匹配一切」处理。
            self.emit(f'br label %{hit_lab}')
        else:
            self._reject_unsupported_stmt(
                f'MatchStmt(pattern={kind or "未知"})', pat)

    def _gen_match_type_check_cps(self, pat, subject_slot, hit_lab, fail_lab):
        type_name = getattr(pat, 'type_name', '') or ''
        mapped = self._match_type_name(type_name)
        if mapped is None:
            self._reject_unsupported_stmt(
                f'MatchStmt(type_check={type_name or "未知"})', pat)
        if mapped == 'object':
            # 永远命中（对齐 Python `case object():`）。
            self._bind_match_var(getattr(pat, 'binding', ''), subject_slot)
            self.emit(f'br label %{hit_lab}')
            return
        cls_ptr = self.gen_string_constant(mapped)
        cls_dv = self._create_str_dv(cls_ptr)
        cls_slot = self._store_dv(cls_dv)
        res = self.new_register()
        self.emit(f'{res} = call i32 @dv_isinstance_value(ptr {subject_slot}, ptr {cls_slot})')
        hit = self.new_register()
        self.emit(f'{hit} = icmp ne i32 {res}, 0')
        pass_lab = self.new_label('tc_pass')
        self.emit(f'br i1 {hit}, label %{pass_lab}, label %{fail_lab}')
        self.emit(f'{pass_lab}:')
        self._bind_match_var(getattr(pat, 'binding', ''), subject_slot)
        self.emit(f'br label %{hit_lab}')

    def _gen_match_sequence_cps(self, pat, kind, subject_slot, hit_lab, fail_lab):
        """list / tuple 模式：长度校验 + 逐元素递归；支持 `*余` 余项模式。"""
        elements = list(getattr(pat, 'elements', []) or [])
        len_func = 'dv_list_len' if kind == 'list' else 'dv_tuple_len'
        get_func = 'dv_list_get' if kind == 'list' else 'dv_tuple_get'

        len_reg = self.new_register()
        self.emit(f'{len_reg} = call i64 @{len_func}(ptr {subject_slot})')

        rest_idx = None
        for idx, e in enumerate(elements):
            if getattr(e, 'kind', '') == 'rest':
                rest_idx = idx
                break
        n = len(elements)
        after_count = (n - rest_idx - 1) if rest_idx is not None else 0

        len_ok = self.new_label('seq_len_ok')
        if rest_idx is not None:
            min_len = n - 1
            ok = self.new_register()
            self.emit(f'{ok} = icmp sge i64 {len_reg}, {min_len}')
            self.emit(f'br i1 {ok}, label %{len_ok}, label %{fail_lab}')
        else:
            ok = self.new_register()
            self.emit(f'{ok} = icmp eq i64 {len_reg}, {n}')
            self.emit(f'br i1 {ok}, label %{len_ok}, label %{fail_lab}')
        self.emit(f'{len_ok}:')

        for idx, e in enumerate(elements):
            if getattr(e, 'kind', '') == 'rest':
                # 余 = 切片 [idx, len - after_count)；rest 模式本身的变量在
                # 内层 elements[0].binding 上（如 `*余` → elements[0].binding='余'）。
                end_reg = self.new_register()
                self.emit(f'{end_reg} = sub i64 {len_reg}, {after_count}')
                res_slot = self._new_dv_slot()
                self.emit(f'call void @dv_null(ptr {res_slot})')
                self.emit(f'call void @dv_list_slice(ptr {res_slot}, ptr {subject_slot}, i64 {idx}, i64 {end_reg})')
                rest_binding = getattr(e.elements[0], 'binding', '') if getattr(e, 'elements', None) else ''
                self._bind_match_var(rest_binding, res_slot)
                continue  # rest 自身不会失配，继续下一元素
            elem_slot = self._new_dv_slot()
            self.emit(f'call void @{get_func}(ptr {elem_slot}, ptr {subject_slot}, i64 {idx})')
            elem_pass = self.new_label('seq_elem')
            self._gen_match_pattern_cps(e, elem_slot, elem_pass, fail_lab)
            self.emit(f'{elem_pass}:')
        self.emit(f'br label %{hit_lab}')

    def _gen_match_mapping_cps(self, pat, subject_slot, hit_lab, fail_lab):
        """dict 模式：每个键必须存在且对应值子模式命中。"""
        keys = getattr(pat, 'keys', []) or []
        elements = list(getattr(pat, 'elements', []) or [])
        if not keys:
            # `{}` 匹配任意字典（对齐 Python `case {}:` 匹配任何 dict）；
            # 仅校验 subject 是 dict 类型。
            cls_ptr = self.gen_string_constant('dict')
            cls_dv = self._create_str_dv(cls_ptr)
            cls_slot = self._store_dv(cls_dv)
            res = self.new_register()
            self.emit(f'{res} = call i32 @dv_isinstance_value(ptr {subject_slot}, ptr {cls_slot})')
            hit = self.new_register()
            self.emit(f'{hit} = icmp ne i32 {res}, 0')
            self.emit(f'br i1 {hit}, label %{hit_lab}, label %{fail_lab}')
            return
        for key_py, e in zip(keys, elements):
            key_slot = self._gen_match_key_literal(key_py)
            has_slot = self._new_dv_slot()
            self.emit(f'call void @dv_dict_has(ptr {has_slot}, ptr {subject_slot}, ptr {key_slot})')
            has_bool = self.new_register()
            self.emit(f'{has_bool} = call i32 @dv_to_bool(ptr {has_slot})')
            has = self.new_register()
            self.emit(f'{has} = icmp ne i32 {has_bool}, 0')
            has_ok = self.new_label('dict_has_ok')
            self.emit(f'br i1 {has}, label %{has_ok}, label %{fail_lab}')
            self.emit(f'{has_ok}:')
            val_slot = self._new_dv_slot()
            self.emit(f'call void @dv_dict_get(ptr {val_slot}, ptr {subject_slot}, ptr {key_slot})')
            elem_pass = self.new_label('dict_val')
            self._gen_match_pattern_cps(e, val_slot, elem_pass, fail_lab)
            self.emit(f'{elem_pass}:')
        self.emit(f'br label %{hit_lab}')

    def _gen_match_pattern_literal(self, pat) -> str:
        """把字面量模式编成一个供 `dv_eq` 比较的 LightValue。

        `kind='null'`（或任何没有值的模式）编成 null——与 `情况 空：` 对应。
        其余走通用表达式通路（NumberLiteral / StringLiteral / BooleanLiteral）。
        """
        kind = getattr(pat, 'kind', '')
        val = getattr(pat, 'value', None)
        if kind == 'null' or val is None:
            slot = self._new_dv_slot()
            self.emit(f'call void @dv_null(ptr {slot})')
            return self._load_dv(slot)
        dv, _ = self._gen_expression(val)
        return dv

    def _gen_typed_destructuring(self, stmt: ast.DestructuringAssignment):
        """R115-A：`设 [甲, 乙] 为 列表` / `设 甲, 乙 为 列表`（v3 DestructuringAssignment）

        语义对齐（转译后端 `code_generator` 发的是 Python 解包 `甲, 乙 = 值`）：
          * 按位置把第 i 个元素赋给第 i 个目标；
          * **元素个数不匹配 → 报错**，绝不少赋几个变量了事（Python 抛
            ValueError，原生腿抛一个带人数信息的异常）；
          * 目标先统一初始化成 null，避免不匹配路径上读到 alloca 里的垃圾。

        ⚠️ 范围：`variables` 是**名字列表**（适配层把 `style`/`targets`/`declare`
        都丢掉了），因此只能做「按位置解包」。嵌套分组 `设 [甲, [乙, 丙]] 为 …`
        与字典解构在适配层也不保留结构信息，本轮一律明确拒绝（空目标即拒绝）。
        """
        names = [str(v) for v in (getattr(stmt, 'variables', []) or []) if v]
        if not names:
            self._reject_unsupported_stmt('DestructuringAssignment(空目标/嵌套解构)', stmt)
        value_dv, _ = self._gen_expression(stmt.value)
        value_slot = self._store_dv(value_dv)

        # 目标槽位：优先用 entry 块已预分配的（_collect_vars_from_stmts 已补），
        # 缺失时 alloca_local 兜底；无论如何先置 null，杜绝读到未初始化栈垃圾。
        slots = []
        for name in names:
            slots.append(self.alloca_local(name))
        for slot in slots:
            self.emit(f'call void @dv_null(ptr {slot})')

        n = len(names)
        len_reg = self.new_register()
        self.emit(f'{len_reg} = call i64 @dv_len(ptr {value_slot})')
        ok = self.new_register()
        self.emit(f'{ok} = icmp eq i64 {len_reg}, {n}')

        ok_lab = self.new_label('destr_ok')
        bad_lab = self.new_label('destr_len_mismatch')
        end_lab = self.new_label('destr_end')
        self.emit(f'br i1 {ok}, label %{ok_lab}, label %{bad_lab}')

        self.emit(f'{bad_lab}:')
        msg = self.gen_string_constant(f'解构赋值失败：需要 {n} 个值，实际个数不匹配')
        exc_slot = self._new_dv_slot()
        self.emit(f'call void @dv_str(ptr {exc_slot}, ptr {msg})')
        self.emit(f'call void @dv_throw_exception(ptr {exc_slot})')
        self.emit(f'br label %{end_lab}')

        self.emit(f'{ok_lab}:')
        for i, name in enumerate(names):
            elem = self._call_dv_func('dv_foreach_get', value_dv, f'i64 {i}')
            self.set_var(name, elem)
        self.emit(f'br label %{end_lab}')
        self.emit(f'{end_lab}:')

    def _gen_typed_var_decl(self, stmt: ast.VariableDeclaration):
        name = stmt.name
        # 字段赋值形式：设 己.X 为 Y / 设 self.X 为 Y（在方法/构造内）。
        # 解析器会把「设 己.X」拍平成名为「己.X」的 VariableDeclaration，
        # 原生腿需在此显式降级为 dv_class_set_member（与 src 后端一致），
        # 否则会错误地建一个字面名为「己.X」的局部变量，导致字段写丢失（P0-2 双后端一致）。
        if (self._method_result_ptr is not None
                and (name.startswith('己.') or name.startswith('self.'))):
            attr_name = name.split('.', 1)[1] if '.' in name else name
            self_dv = self.get_var('己')
            if self_dv is not None:
                if stmt.value:
                    value_dv, _ = self._gen_expression(stmt.value)
                else:
                    value_dv = self._create_int_dv('0')
                obj_slot = self._self_lvalue_slot()
                member_reg = self.gen_string_constant(attr_name)
                value_slot = self._store_dv(value_dv)
                self.emit(f'call void @dv_class_set_member(ptr {obj_slot}, ptr {member_reg}, ptr {value_slot})')
                updated_dv = self._load_dv(obj_slot)
                self.set_var('己', updated_dv)
                return
        # 外部字段赋值形式：设 obj.field 为 Y（顶层/方法外，obj 为普通变量）。
        # 解析器把「设 d.错误」拍平成名为「d.错误」的 VariableDeclaration，
        # 原生腿需在此降级为 dv_class_set_member（与 src 后端一致）；否则会建一个
        # 字面名为「d.错误」的局部变量，字段写完全丢失——UTF8 解码器 strict 模式
        # 不抛错、原生 SSE 等依赖「实例字段外部改写」的模块 0 事件的根因。
        # 仅处理单级 owner.field；己/self 已由上方方法内分支覆盖。
        if ('.' in name
                and not name.startswith('己.')
                and not name.startswith('self.')):
            owner_name, attr_name = name.split('.', 1)
            if '.' not in attr_name:
                owner_dv = self.get_var(owner_name)
                if owner_dv is None:
                    owner_dv, _ = self._gen_expression(ast.Identifier(name=owner_name))
                if owner_dv is not None:
                    obj_slot = self._store_dv(owner_dv)
                    member_reg = self.gen_string_constant(attr_name)
                    if stmt.value:
                        value_dv, _ = self._gen_expression(stmt.value)
                    else:
                        value_dv = self._create_int_dv('0')
                    value_slot = self._store_dv(value_dv)
                    self.emit(f'call void @dv_class_set_member(ptr {obj_slot}, ptr {member_reg}, ptr {value_slot})')
                    # set_member 会重分配对象缓冲，把 owner 归位到新缓冲（消除悬空/泄漏）
                    updated_dv = self._load_dv(obj_slot)
                    self.set_var(owner_name, updated_dv)
                    return
        # T-1242：带 `全局` 声明的名字按全局槽存取，不分配局部 alloca；
        # 否则 alloca_local 会消耗一个临时编号但不发射指令（_pending_allocas
        # 永不 flush），造成 LLVM 文本 IR 编号断档（LLVM 14 报
        # `instruction expected to be numbered`）。
        if stmt.name not in self._globals:
            self.alloca_local(stmt.name)
        if stmt.value:
            dv_val, _ = self._gen_expression(stmt.value)
            # R125-A2：`设 c 为 新建 X()` 记录类实例来源（其它赋值自动清除）
            self._note_instance_class(stmt.name, stmt.value)
        else:
            dv_val = self._create_int_dv('0')
            self._note_instance_class(stmt.name, None)
        self.set_var(stmt.name, dv_val)
        var_type = None
        if stmt.type_annotation:
            var_type = self._map_type_name(stmt.type_annotation)
        elif stmt.value:
            var_type = self._infer_expr_type(stmt.value)
        self._set_var_type(stmt.name, var_type)

    def _map_type_name(self, type_name: str) -> Optional[str]:
        """将类型注解名称映射为内部类型常量"""
        type_map = {
            '数': 'INT', '整数': 'INT', 'int': 'INT', 'Int': 'INT',
            '浮点数': 'FLOAT', '小数': 'FLOAT', 'float': 'FLOAT', 'Float': 'FLOAT', 'double': 'FLOAT',
            '布尔': 'BOOL', 'bool': 'BOOL', 'Bool': 'BOOL',
            '串': 'STRING', '字符串': 'STRING', 'str': 'STRING', 'String': 'STRING',
            '列表': 'LIST', '数组': 'LIST', 'list': 'LIST', 'List': 'LIST',
        }
        return type_map.get(type_name)

    def _emit_index_set(self, obj_dv: str, idx_dv: str, value_dv: str) -> str:
        """对容器 dv 做一次索引写入，返回**写入后的新容器** dv。
        dv_index_set 按 obj 真实类型分派（list → dv_list_set 复制出新列表 /
        dict → dv_dict_set 原地更新共享散列表），新容器经 slot0 就地写回。"""
        slot0 = self._store_dv(obj_dv)
        slot1 = self._store_dv(idx_dv)
        slot2 = self._store_dv(value_dv)
        self.emit(f'call void @dv_index_set(ptr {slot0}, ptr {slot0}, ptr {slot1}, ptr {slot2})')
        return self._load_dv(slot0)

    def _writeback_lvalue_root(self, root_ast, container_dv: str):
        """把更新后的最外层容器写回 lvalue 根（变量或 己/对象成员）。"""
        if isinstance(root_ast, ast.Identifier):
            self.set_var(root_ast.name, container_dv)
            return
        if isinstance(root_ast, ast.PropertyAccess):
            member = root_ast.property_name
            if isinstance(root_ast.obj, ast.Identifier) and root_ast.obj.name in ('己', 'self'):
                obj_slot = self._self_lvalue_slot()
            else:
                obj_dv, _ = self._gen_expression(root_ast.obj)
                obj_slot = self._store_dv(obj_dv)
            member_reg = self.gen_string_constant(member)
            value_slot = self._store_dv(container_dv)
            self.emit(f'call void @dv_class_set_member(ptr {obj_slot}, ptr {member_reg}, ptr {value_slot})')
            if isinstance(root_ast.obj, ast.Identifier):
                obj_name = root_ast.obj.name
                set_name = '己' if (self._method_result_ptr is not None and obj_name in ('self', '己')) else obj_name
                self.set_var(set_name, self._load_dv(obj_slot))

    def _gen_typed_index_assign(self, target: ast.IndexAccess, value_dv: str):
        """嵌套容器索引赋值的多层写回（R11A-10 / R11C-2 codegen 侧）。

        dv_index_set 的 list 分支是复制出新容器、dict 分支是原地更新（realloc
        可能换缓冲）——都要求**把新容器写回宿主位置**。对 `设 外[k][0] 为 v`：
          1) 取 外[k] 得到内层容器，写入 v → 新内层容器；
          2) 把新内层容器经 外[k] 写回外容器 → 新外容器；
          3) 递归到根变量 外，整体重绑定。
        旧实现只支持 obj 为 Identifier 的单层（写回根变量即可），嵌套链路的
        中间新容器被丢弃 → 写不进（读回仍是旧值）。本递归把每一层都写回去。"""
        obj_ast = target.obj
        if isinstance(obj_ast, ast.IndexAccess):
            # 更深一层：先写本层，得到新容器，再继续向 obj_ast 所在位置写回
            idx_dv, _ = self._gen_expression(target.index)
            obj_dv, _ = self._gen_expression(obj_ast)
            new_container = self._emit_index_set(obj_dv, idx_dv, value_dv)
            self._gen_typed_index_assign(obj_ast, new_container)
            return
        # 本层 obj 是根（变量 / 成员）
        idx_dv, _ = self._gen_expression(target.index)
        obj_dv, _ = self._gen_expression(obj_ast)
        new_container = self._emit_index_set(obj_dv, idx_dv, value_dv)
        self._writeback_lvalue_root(obj_ast, new_container)

    def _gen_typed_assignment(self, stmt: ast.Assignment):
        if isinstance(stmt.target, ast.PropertyAccess):
            member = stmt.target.property_name
            value_dv, _ = self._gen_expression(stmt.value)
            # 己/self 字段写回：直接取接收者 lvalue 槽位，避免复制出共享缓冲的副本
            # 导致 dv_class_set_member 释放后原 self 悬空（use-after-free，P0-2 SSE 原生崩溃）。
            if isinstance(stmt.target.obj, ast.Identifier) and stmt.target.obj.name in ('己', 'self'):
                obj_slot = self._self_lvalue_slot()
            else:
                obj_dv, _ = self._gen_expression(stmt.target.obj)
                obj_slot = self._store_dv(obj_dv)
            member_reg = self.gen_string_constant(member)
            value_slot = self._store_dv(value_dv)
            self.emit(f'call void @dv_class_set_member(ptr {obj_slot}, ptr {member_reg}, ptr {value_slot})')
            if isinstance(stmt.target.obj, ast.Identifier):
                obj_name = stmt.target.obj.name
                # dv_class_set_member 会重分配对象缓冲，写回时把 self/己 归位到「己」槽位
                set_name = '己' if (self._method_result_ptr is not None and obj_name in ('self', '己')) else obj_name
                updated_dv = self._load_dv(obj_slot)
                self.set_var(set_name, updated_dv)
        elif isinstance(stmt.target, ast.Identifier):
            name = stmt.target.name
            # 方法内部：self.xxx 赋值
            if self._method_result_ptr is not None and name.startswith('self.') and len(name) > 5:
                attr_name = name[5:]
                self_dv = self.get_var('己')
                if self_dv is not None:
                    value_dv, _ = self._gen_expression(stmt.value)
                    obj_slot = self._self_lvalue_slot()
                    member_reg = self.gen_string_constant(attr_name)
                    value_slot = self._store_dv(value_dv)
                    self.emit(f'call void @dv_class_set_member(ptr {obj_slot}, ptr {member_reg}, ptr {value_slot})')
                    updated_dv = self._load_dv(obj_slot)
                    self.set_var('己', updated_dv)
                    return
            # 方法内部：己xxx 赋值
            if self._method_result_ptr is not None and name.startswith('己') and len(name) > 1:
                attr_name = name[1:]
                self_dv = self.get_var('己')
                if self_dv is not None:
                    value_dv, _ = self._gen_expression(stmt.value)
                    obj_slot = self._self_lvalue_slot()
                    member_reg = self.gen_string_constant(attr_name)
                    value_slot = self._store_dv(value_dv)
                    self.emit(f'call void @dv_class_set_member(ptr {obj_slot}, ptr {member_reg}, ptr {value_slot})')
                    updated_dv = self._load_dv(obj_slot)
                    self.set_var('己', updated_dv)
                    return
            name = self._get_var_name(stmt.target)
            dv_val, _ = self._gen_expression(stmt.value)
            self.set_var(name, dv_val)
            # R125-A2：重绑定时刷新类实例跟踪（新建 X() 记类名，其它赋值清除）
            if '.' not in name:
                self._note_instance_class(name, stmt.value)
            if isinstance(stmt.target, ast.Identifier):
                new_type = self._infer_expr_type(stmt.value)
                if new_type is not None:
                    old_type = self._get_var_type(name)
                    if old_type is None or old_type == new_type:
                        self._set_var_type(name, new_type)
                    else:
                        self._set_var_type(name, None)
        elif isinstance(stmt.target, ast.IndexAccess):
            # 容器[键/下标] 为 值：按运行时类型分派（T7B / T5C-03）。
            # 原来无条件 dv_dict_set —— 对列表会把它整体改写成 dict（元素全丢）。
            # T7B 改用 dv_index_set 运行时分派（list → dv_list_set / dict → dv_dict_set）；
            # R12B 进一步支持**嵌套**索引赋值（`外[k][0] 为 v` / `外[0][1] 为 v`）：
            # dv_list_set/dv_dict_set 是「产出新容器」语义，中间层新容器若丢弃则
            # 写不进去——必须沿 lvalue 链逐层把新容器写回其宿主，直到根变量/成员
            # 整体重绑定（R11A-10 / R11C-2 codegen 侧修复）。
            value_dv, _ = self._gen_expression(stmt.value)
            self._gen_typed_index_assign(stmt.target, value_dv)
        else:
            name = self._get_var_name(stmt.target)
            dv_val, _ = self._gen_expression(stmt.value)
            self.set_var(name, dv_val)
            new_type = self._infer_expr_type(stmt.value)
            if new_type is not None:
                old_type = self._get_var_type(name)
                if old_type is None or old_type == new_type:
                    self._set_var_type(name, new_type)
                else:
                    self._set_var_type(name, None)

    def _gen_typed_self_assignment(self, stmt):
        """生成 SelfAssignment 语句（己.属性名 为 值）"""
        self_dv = self.get_var('己')
        if self_dv is None:
            return
        attr_name = stmt.attr_name if hasattr(stmt, 'attr_name') else ''
        value_dv, _ = self._gen_expression(stmt.value)
        obj_slot = self._self_lvalue_slot()
        member_reg = self.gen_string_constant(attr_name)
        value_slot = self._store_dv(value_dv)
        self.emit(f'call void @dv_class_set_member(ptr {obj_slot}, ptr {member_reg}, ptr {value_slot})')
        updated_dv = self._load_dv(obj_slot)
        self.set_var('己', updated_dv)

    def _gen_typed_compound_assignment(self, stmt: ast.CompoundAssignment):
        if isinstance(stmt.target, str):
            name = stmt.target
        else:
            name = self._get_var_name(stmt.target)
        cur = self.get_var(name)
        if cur is None:
            return
        val_dv, _ = self._gen_expression(stmt.value)
        op_map = {'加': 'dv_add', '减': 'dv_sub', '乘': 'dv_mul', '除': 'dv_div',
                  '模': 'dv_mod', '幂': 'dv_pow'}
        func = op_map.get(stmt.operator, 'dv_add')
        result = self._call_dv_func(func, cur, val_dv)
        self.set_var(name, result)

    def _gen_typed_if(self, stmt: ast.IfStatement):
        cond_dv, _ = self._gen_expression(stmt.condition)
        final = self._gen_condition_i1(stmt.condition, cond_dv)

        then_lab = self.new_label('then')
        end_lab = self.new_label('endif')
        else_lab = self.new_label('else') if stmt.else_body else end_lab

        elseif_labs = [self.new_label('elseif') for _ in stmt.elseif_conditions]

        next_lab = elseif_labs[0] if elseif_labs else else_lab
        self.emit(f'br i1 {final}, label %{then_lab}, label %{next_lab}')

        self.emit(f'{then_lab}:')
        for s in stmt.then_body:
            self._gen_statement(s)
        if not self._ends_with_terminator(stmt.then_body):
            self.emit(f'br label %{end_lab}')

        for idx, (eif_cond, eif_body) in enumerate(zip(stmt.elseif_conditions, stmt.elseif_bodies)):
            eif_lab = elseif_labs[idx]
            next_l = elseif_labs[idx + 1] if idx + 1 < len(elseif_labs) else else_lab
            self.emit(f'{eif_lab}:')
            c_dv, _ = self._gen_expression(eif_cond)
            f = self._gen_condition_i1(eif_cond, c_dv)
            e_then = self.new_label('eif_then')
            self.emit(f'br i1 {f}, label %{e_then}, label %{next_l}')
            self.emit(f'{e_then}:')
            for s in eif_body:
                self._gen_statement(s)
            if not self._ends_with_terminator(eif_body):
                self.emit(f'br label %{end_lab}')

        if stmt.else_body:
            self.emit(f'{else_lab}:')
            for s in stmt.else_body:
                self._gen_statement(s)
            if not self._ends_with_terminator(stmt.else_body):
                self.emit(f'br label %{end_lab}')

        # 检查所有分支是否都以终止指令结束
        all_term = self._ends_with_terminator(stmt.then_body)
        for eif_body in (stmt.elseif_bodies or []):
            all_term = all_term and self._ends_with_terminator(eif_body)
        if stmt.else_body:
            all_term = all_term and self._ends_with_terminator(stmt.else_body)
        else:
            all_term = False  # 没有 else 分支时 endif 可达

        if all_term:
            # 所有分支都终止，endif 块不可达，但仍需终止指令
            self.emit(f'{end_lab}:')
            self.emit('unreachable')
        else:
            self.emit(f'{end_lab}:')

    def _gen_typed_foreach(self, stmt: ast.ForeachStatement):
        var_name = stmt.variable if isinstance(stmt.variable, str) else str(stmt.variable)
        self.alloca_local(var_name)
        list_dv, _ = self._gen_expression(stmt.iterable)

        # R10-11b：迭代对象可能是生成器（type=24）。两条消费路径——
        #   生成器：dv_gen_resume 拉一次 → dv_gen_value 取值
        #   列表/字符串/字典：既有 dv_len + dv_foreach_get 索引
        # ——各自的取值块把值写进**同一个**循环变量槽（entry 块预分配，支配
        # 整个循环），再 br 到同一份 body。因此 `跳出`/`跳过` 落点唯一，
        # 循环体只发射一遍，既有列表路径的取值方式一字未改。
        slot = self._store_dv(list_dv)
        is_gen = self.new_register()
        self.emit(f'{is_gen} = call i32 @dv_is_generator(ptr {slot})')
        is_gen_i1 = self.new_register()
        self.emit(f'{is_gen_i1} = icmp ne i32 {is_gen}, 0')
        # R159-A（L-216 连带面）：is_gen 也必须落内存槽 —— 循环体里有挂起点时，
        # `foreach_cont` 的回边可能从 resume 块进入（协程挂起后从 entry 的 switch
        # 直接跳回 resume_N），此时定义在 resume_0 里的 SSA 值 `%is_gen_i1`
        # 不支配 cont 块 → clang: Instruction does not dominate all uses
        # （实测：`遍历 任务 之 任务列表: 等待 任务()`）。与 idx/len 槽同口径。
        gen_flag_slot = self._gen_alloca('i1')
        self.emit(f'store i1 {is_gen_i1}, ptr {gen_flag_slot}')

        # T-0971：第三类迭代对象——异步生成器（type=105，协程状态机 + `生成`）。
        # `异步 遍历` 经 AST 适配器后与普通 `遍历` 同为 ForeachStatement，故在
        # 运行时按值的类型分派；协程内的每个 `遍历` 都保留一个恢复点（预扫同口径），
        # 仅当运行时进入本路径才真正挂起等待下一个产出。
        is_agen = self.new_register()
        self.emit(f'{is_agen} = call i32 @dv_is_async_gen(ptr {slot})')
        is_agen_i1 = self.new_register()
        self.emit(f'{is_agen_i1} = icmp ne i32 {is_agen}, 0')
        agen_flag_slot = self._gen_alloca('i1')
        self.emit(f'store i1 {is_agen_i1}, ptr {agen_flag_slot}')

        idx_slot = self._gen_alloca('i64')
        # len_val 不能用 SSA 值跨块传：list_loop 有一条回边来自 foreach_cont
        # （生成器路径也能绕到 cont，静态上 list_init 不支配 list_loop）。
        # 改走内存：entry 预分配两个 i64 槽，list_init 里 store，list_loop 里
        # load——load/store 不是 SSA 值，不适用支配规则。
        len_slot = self._gen_alloca('i64')

        gen_init_lab = self.new_label('foreach_gen_init')
        gen_loop_lab = self.new_label('foreach_gen_loop')
        gen_take_lab = self.new_label('foreach_gen_take')
        agen_check_lab = self.new_label('foreach_agen_check')
        agen_init_lab = self.new_label('foreach_agen_init')
        agen_loop_lab = self.new_label('foreach_agen_loop')
        agen_merge_lab = self.new_label('foreach_agen_merge')
        agen_take_lab = self.new_label('foreach_agen_take')
        list_init_lab = self.new_label('foreach_list_init')
        list_loop_lab = self.new_label('foreach_loop')
        list_take_lab = self.new_label('foreach_list_take')
        body_lab = self.new_label('foreach_body')
        cont_lab = self.new_label('foreach_cont')
        cont_non_agen_lab = self.new_label('foreach_cont_non_agen')
        end_lab = self.new_label('foreach_end')
        self._loop_break_labels.append(end_lab)
        self._loop_continue_labels.append(cont_lab)

        self.emit(f'br i1 {is_gen_i1}, label %{gen_init_lab}, label %{agen_check_lab}')
        self.emit(f'{agen_check_lab}:')
        agen_flag_chk = self.new_register()
        self.emit(f'{agen_flag_chk} = load i1, ptr {agen_flag_slot}')
        self.emit(f'br i1 {agen_flag_chk}, label %{agen_init_lab}, label %{list_init_lab}')

        # ── 生成器路径 ──
        self.emit(f'{gen_init_lab}:')
        self.emit(f'br label %{gen_loop_lab}')
        self.emit(f'{gen_loop_lab}:')
        produced = self.new_register()
        self.emit(f'{produced} = call i32 @dv_gen_resume(ptr {slot})')
        produced_i1 = self.new_register()
        self.emit(f'{produced_i1} = icmp ne i32 {produced}, 0')
        self.emit(f'br i1 {produced_i1}, label %{gen_take_lab}, label %{end_lab}')
        self.emit(f'{gen_take_lab}:')
        elem_slot = self._new_dv_slot()
        self.emit(f'call void @dv_gen_value(ptr {elem_slot}, ptr {slot})')
        elem_dv = self.new_register()
        self.emit(f'{elem_dv} = load {LIGHTVALUE_STRUCT}, ptr {elem_slot}')
        self.set_var(var_name, elem_dv)
        self.emit(f'br label %{body_lab}')

        # ── 异步生成器路径 ──
        self.emit(f'{agen_init_lab}:')
        self.emit(f'br label %{agen_loop_lab}')
        self.emit(f'{agen_loop_lab}:')
        if self._in_coroutine:
            # 消费者挂起，等异步生成器产出下一个值或结束（协程恢复点由预扫计入）
            point_num = self._coro_resume_point
            self._coro_resume_point += 1
            resume_label = (self._coro_resume_labels or {}).get(point_num + 1)
            rp_ptr = self.new_register()
            self.emit(f'{rp_ptr} = getelementptr inbounds i8, ptr %coro, i32 4')
            self.emit(f'store i32 {point_num + 1}, ptr {rp_ptr}')
            hung = self.new_register()
            self.emit(f'{hung} = call i32 @dv_agen_await_next(ptr %coro, ptr {slot})')
            hung_i1 = self.new_register()
            self.emit(f'{hung_i1} = icmp ne i32 {hung}, 0')
            suspend_lab = self.new_label('foreach_agen_suspend')
            self.emit(f'br i1 {hung_i1}, label %{suspend_lab}, label %{agen_merge_lab}')
            self.emit(f'{suspend_lab}:')
            self.emit('ret void')
            if resume_label:
                self.emit(f'{resume_label}:')
            else:
                fallback = self.new_label(f'foreach_agen_fallback_{point_num}')
                self.emit(f'{fallback}:')
            self.emit(f'br label %{agen_merge_lab}')
            self.emit(f'{agen_merge_lab}:')
            elem_slot_a = self._new_dv_slot()
            produced_a = self.new_register()
            self.emit(f'{produced_a} = call i32 @dv_agen_take(ptr {slot}, ptr {elem_slot_a})')
            produced_a_i1 = self.new_register()
            self.emit(f'{produced_a_i1} = icmp ne i32 {produced_a}, 0')
            self.emit(f'br i1 {produced_a_i1}, label %{agen_take_lab}, label %{end_lab}')
            self.emit(f'{agen_take_lab}:')
            elem_dv_a = self.new_register()
            self.emit(f'{elem_dv_a} = load {LIGHTVALUE_STRUCT}, ptr {elem_slot_a}')
            self.set_var(var_name, elem_dv_a)
            self.emit(f'br label %{body_lab}')
        else:
            # 非协程上下文（如模块顶层遍历异步生成器）：同步泵到下一个产出
            elem_slot_s = self._new_dv_slot()
            produced_s = self.new_register()
            self.emit(f'{produced_s} = call i32 @dv_agen_sync_next(ptr {slot}, ptr {elem_slot_s})')
            produced_s_i1 = self.new_register()
            self.emit(f'{produced_s_i1} = icmp ne i32 {produced_s}, 0')
            self.emit(f'br i1 {produced_s_i1}, label %{agen_take_lab}, label %{end_lab}')
            self.emit(f'{agen_take_lab}:')
            elem_dv_s = self.new_register()
            self.emit(f'{elem_dv_s} = load {LIGHTVALUE_STRUCT}, ptr {elem_slot_s}')
            self.set_var(var_name, elem_dv_s)
            self.emit(f'br label %{body_lab}')

        # ── 列表 / 字符串 / 字典路径 ──
        self.emit(f'{list_init_lab}:')
        self.emit(f'store i64 0, ptr {idx_slot}')
        len_val = self.new_register()
        # 用 dv_len（dict/list/str 统一取长）+ dv_foreach_get（list 取元素 / dict 取键）
        self.emit(f'{len_val} = call i64 @dv_len(ptr {slot})')
        self.emit(f'store i64 {len_val}, ptr {len_slot}')
        self.emit(f'br label %{list_loop_lab}')

        self.emit(f'{list_loop_lab}:')
        i = self.new_register()
        self.emit(f'{i} = load i64, ptr {idx_slot}')
        len_v = self.new_register()
        self.emit(f'{len_v} = load i64, ptr {len_slot}')
        cmp = self.new_register()
        self.emit(f'{cmp} = icmp slt i64 {i}, {len_v}')
        self.emit(f'br i1 {cmp}, label %{list_take_lab}, label %{end_lab}')

        self.emit(f'{list_take_lab}:')
        elem = self._call_dv_func('dv_foreach_get', list_dv, f'i64 {i}')
        self.set_var(var_name, elem)
        self.emit(f'br label %{body_lab}')

        # ── 共用循环体 ──
        self.emit(f'{body_lab}:')
        for s in stmt.body:
            self._gen_statement(s)
        if not self._ends_with_terminator(stmt.body):
            self.emit(f'br label %{cont_lab}')

        # ── 步进：列表路推进索引，生成器路的游标长在生成器自己身上 ──
        # 注意必须重新 load：%i 定义在 list_loop_lab，它不支配 cont_lab。
        self.emit(f'{cont_lab}:')
        cur_i = self.new_register()
        self.emit(f'{cur_i} = load i64, ptr {idx_slot}')
        next_i = self.new_register()
        self.emit(f'{next_i} = add i64 {cur_i}, 1')
        self.emit(f'store i64 {next_i}, ptr {idx_slot}')
        # R159-A：回边读内存槽里的 is_gen（resume 路径下 SSA 值不支配此处）
        cont_is_agen = self.new_register()
        self.emit(f'{cont_is_agen} = load i1, ptr {agen_flag_slot}')
        self.emit(f'br i1 {cont_is_agen}, label %{agen_loop_lab}, label %{cont_non_agen_lab}')
        self.emit(f'{cont_non_agen_lab}:')
        cont_is_gen = self.new_register()
        self.emit(f'{cont_is_gen} = load i1, ptr {gen_flag_slot}')
        self.emit(f'br i1 {cont_is_gen}, label %{gen_loop_lab}, label %{list_loop_lab}')

        self.emit(f'{end_lab}:')
        self._loop_break_labels.pop()
        self._loop_continue_labels.pop()

    def _gen_typed_while(self, stmt: ast.WhileStatement):
        cond_lab = self.new_label('while_cond')
        body_lab = self.new_label('while_body')
        end_lab = self.new_label('while_end')
        self._loop_break_labels.append(end_lab)
        self._loop_continue_labels.append(cond_lab)
        self.emit(f'br label %{cond_lab}')

        self.emit(f'{cond_lab}:')
        cond_dv, _ = self._gen_expression(stmt.condition)
        final = self._gen_condition_i1(stmt.condition, cond_dv)
        self.emit(f'br i1 {final}, label %{body_lab}, label %{end_lab}')

        self.emit(f'{body_lab}:')
        for s in stmt.body:
            self._gen_statement(s)
        if not self._ends_with_terminator(stmt.body):
            self.emit(f'br label %{cond_lab}')

        self.emit(f'{end_lab}:')
        self._loop_break_labels.pop()
        self._loop_continue_labels.pop()

    # ============================================================
    # T7B / T5C-02·T5C-04：段落参数写回（REF 调用约定）
    # ============================================================
    # 背景：段落实参经 `%args` 数组按值浅拷贝进形参槽（`load %struct, store`），
    # 于是在被调方对列表/字典形参的原地修改（追加导致 realloc、字典新增键导致
    # realloc）只改到形参壳，调用方原变量仍持有旧的 list_data 指针 —— 这正是
    # 「追加 对函数参数无效」「字典新增键经参数写回丢失」的根因。
    #
    # 修复：调用约定补上「写回」这一半 ——
    #   被调侧：段落出口把形参槽的值写回 %args[i]；
    #   调用侧：调用返回后把 %args[i] 的值写回实参变量槽。
    # 与 Python 保持一致的一点：形参若在体内被**重新绑定**（`设 形参 为 ...`、
    # 复合赋值、作为遍历变量），则不写回——Python 里重新绑定不影响实参。

    def _collect_rebound_names(self, stmts):
        """收集函数体内被重新绑定的名字集合（用于排除参数写回）。

        T7B 实测修复：此前只查 target/variable 两个字段，漏了主力赋值形态
        VariableDeclaration（`设 x 为 ...` 的重绑目标在 str 字段 name，不是
        Identifier）——导致 rebind 恒为空集、全部形参被登记出口写回，深度递归
        （re.light 回溯 VM 的 跑）的中途回溯态被写回污染调用方。现补齐：
          - VariableDeclaration.name（str）与 destructure_names（列表[str]）
          - Assignment/CompoundAssignment.target（Identifier）
          - ForeachStatement/WithStatement.variable（Identifier）
        """
        names = set()

        def visit(node):
            if node is None:
                return
            if isinstance(node, (list, tuple)):
                for n in node:
                    visit(n)
                return
            if isinstance(node, (ast.SegmentDefinition, ast.ClassDefinition)):
                return  # 嵌套段落/类各自成函数，其内重绑与当前函数形参无关
            if isinstance(node, ast.VariableDeclaration):
                if isinstance(node.name, str):
                    names.add(node.name)
                for dn in (node.destructure_names or []):
                    if isinstance(dn, str):
                        names.add(dn)
                for child in self._iter_ast_children(node):
                    visit(child)
                return
            tgt = getattr(node, 'target', None)
            if isinstance(tgt, ast.Identifier):
                names.add(tgt.name)
            var = getattr(node, 'variable', None)
            if isinstance(var, ast.Identifier):
                names.add(var.name)
            # 捕获变量（尝试/捕获 的 捕获变量）
            exc = getattr(node, 'exception_var', None)
            if isinstance(exc, ast.Identifier):
                names.add(exc.name)
            for child in self._iter_ast_children(node):
                visit(child)

        visit(stmts)
        return names

    @staticmethod
    def _split_param_name(pname):
        """拆分 parser 留在参数名里的 `*名字` / `**名字` 变参标记。

        parser（src/parser_stmt.py）把 `接收 *列表们` 产成
        Parameter(name='*列表们')，星号是名字的一部分。codegen 若照单全收，
        局部变量键就成了 '*列表们'，函数体里引用 `列表们` 时 get_var 落空 →
        一路掉进「未知标识符当字符串常量」兜底，于是变参被绑成字符串 "列表们"
        （T5C-05）。返回 (去星号名, 是否 *args, 是否 **kwargs)。
        """
        if isinstance(pname, str) and pname.startswith('**'):
            return pname[2:], False, True
        if isinstance(pname, str) and pname.startswith('*'):
            return pname[1:], True, False
        return pname, False, False

    @staticmethod
    def _is_self_param_name(pname) -> bool:
        """L-195：形参名是否是显式 self 引用（自/己/self）。

        与转译腿 `code_generator.py::_is_self_param` 同口径。parser 把源码里
        **显式写出**的 自/己/self 原样留在 `MethodDefinition.parameters` 里
        （AST 实证：`段落 加(自, 甲, 乙)` -> ['自','甲','乙']），而原生腿方法
        的 LLVM 签名是 `(ptr %result, ptr %self, ptr %args, i32 %num_args)`——
        self 走 %self 单独传，%args 只装用户实参。装载循环若把这个形参也当
        用户形参取 %args[i]，全部用户形参错位一位（实例.加(3,4,5) ->
        甲=4/乙=5/丙=空）。顶层段落无隐式 self，不受影响。
        """
        return pname in ('自', '己', 'self')

    def _emit_param_writeback(self) -> None:
        """段落返回出口：把「未被重新绑定」的形参槽写回 %args[i]。

        缺参保护是必需的：stdlib 大量用默认参调用（如 `X(a)` 调 `X(a, b=0)`），
        此时 args_arr 只有 num_args 个元素，对 i >= num_args 的形参位置做
        getelementptr + store 就是越界写 —— 实测直接 0xC0000005 段错误。
        """
        wb = getattr(self, '_seg_param_writeback', None)
        if not wb:
            return
        na = getattr(self, '_seg_num_args_reg', None)
        if na is None:
            return
        for i, slot in wb:
            cond = self.new_register()
            self.emit(f'{cond} = icmp slt i64 {i}, {na}')
            t_lab = self.new_label(f'wb_then{i}')
            e_lab = self.new_label(f'wb_end{i}')
            self.emit(f'br i1 {cond}, label %{t_lab}, label %{e_lab}')
            self.emit(f'{t_lab}:')
            elem_ptr = self.new_register()
            self.emit(f'{elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr %args, i64 {i}')
            if self._l217_active:
                # R161-B（L-217）：写回形参槽的值**可能已被本帧提升为私有 OWNED**
                # （`dv_take`/`dv_take_copy`）。直接 store 会把该 OWNED 指针共享给
                # 调用方 `%args[i]`，于是同一缓冲有两个持有者：调用方语句末清扫释放
                # 一次、被调方出口释放一次 = **双 free / 重复字符段**（实测 T6A-10
                # 跨模块 60 次调用输出不稳定）。写回改为 `dv_copy_own`：调用方拿到
                # 自己的私有副本，两边各释放各的。
                self.emit(f'call void @dv_copy_own(ptr {elem_ptr}, ptr {slot})')
            else:
                val = self.new_register()
                self.emit(f'{val} = load {LIGHTVALUE_STRUCT}, ptr {slot}')
                self.emit(f'store {LIGHTVALUE_STRUCT} {val}, ptr {elem_ptr}')
            self.emit(f'br label %{e_lab}')
            self.emit(f'{e_lab}:')

    def _emit_self_writeback(self) -> None:
        """非静态方法的出口前，把局部 己 槽位（其对象缓冲可能已被 dv_class_set_member
        free+realloc）写回 %self，使调用方的对象槽位看到最新缓冲，避免悬空指针 / UAF。

        light 的方法 prologue 会把 %self 按值拷进局部 己 槽位；方法内对 己.字段 的写
        入会改掉 己.str 指向的堆缓冲（free 旧 + malloc 新）。只有把 己 整体写回 %self，
        调用方持有的对象引用才跟着指向新缓冲，否则调用方下次读 obj->str 即 use-after-free
        （SSE 原生崩溃根因）。本函数对实例/类方法且存在 己 槽位时生效；静态方法或普通
        函数为无操作。写回必须在 ret 之前发射，绝不能落在终止指令之后。
        """
        if self._current_method_type == 'static':
            return
        self_var_slot = self._local_vars.get('己')
        if self_var_slot is None:
            return
        self.emit(f'call void @dv_obj_release_slot(ptr %self)')
        self_dv = self.new_register()
        self.emit(f'{self_dv} = load {LIGHTVALUE_STRUCT}, ptr {self_var_slot}')
        self.emit(f'store {LIGHTVALUE_STRUCT} {self_dv}, ptr %self')
        # writeback 移动：%self 取得 己 的缓冲后，清空 己 的持有，使 己 槽位后续
        # 释放（方法出口/被覆盖）为无操作，避免与 %self 双重释放。
        self.emit(f'call void @dv_value_disown(ptr {self_var_slot})')

    def _emit_gen_self_writeback(self) -> None:
        """T-0954：实例生成器方法结束出口把帧内 己 写回调用方接收者槽位。

        与普通方法 `_emit_self_writeback` / 协程 `_emit_coro_self_writeback` 同口径，
        但目标槽位登记在 LightGenerator.caller_self（包装方法里 dv_gen_bind_self）。
        只在生成器真正结束（`返回` / 体末）时发射；yield 挂起出口不发射。
        模块级生成器段、静态方法、类方法（无独立可写回的对象槽）为无操作。
        """
        slot = getattr(self, '_gen_self_slot', None)
        if not slot:
            return
        self.emit(f'call void @dv_gen_self_writeback(ptr %gen, ptr {slot})')

    def _gen_typed_break(self, stmt):
        """T-1279：跳出最内层循环前，把该循环体内活跃的 try/with 帧弹净。"""
        if self._loop_break_labels:
            self._emit_active_try_pops(self._loop_exit_try_count())
            self.emit(f'br label %{self._loop_break_labels[-1]}')

    def _gen_typed_continue(self, stmt):
        """T-1279：继续最内层循环前，把该循环体内活跃的 try/with 帧弹净。"""
        if self._loop_continue_labels:
            self._emit_active_try_pops(self._loop_exit_try_count())
            self.emit(f'br label %{self._loop_continue_labels[-1]}')

    def _gen_typed_return(self, stmt: ast.ReturnStatement):
        if self._gen_entry_insert_idx is not None:
            # R10-11b：生成器里的 `返回` 语义是「结束生成」（等价 StopIteration），
            # 不是往 %result 写值——生成器段没有 %result 这个形参，写到那儿
            # 就是 IR 未定义值。返回值本批丢弃（与 `生成` 序列不冲突）。
            self._emit_gen_self_writeback()   # T-0954：实例生成器方法先写回 己
            self.emit('call void @dv_gen_finish(ptr %gen)')
            # T-1279：退出生成器前弹掉当前活跃的 try/with 帧（防 __dv_try_level 泄漏累积）
            self._emit_active_try_pops(self._active_try_count())
            self.emit('ret void')
            return
        if self._in_coroutine:
            # 协程函数中的返回：存储结果到 coro->result，设置完成状态
            if stmt.value:
                dv_val, _ = self._gen_expression(stmt.value)
                # 存储到 coro->result
                # 假设 result 字段在 offset 16 (state 4 + resume_point 4 + padding 4 + func ptr 8 = 20? 不对)
                # 让我们用运行时函数更安全
                result_slot = self._store_dv(dv_val)
                self.emit(f'call void @dv_coro_set_result(ptr %coro, ptr {result_slot})')
            # R163-A（L-232）：协程完成出口把自由变量帧槽最新值写回 env
            # （与同步段出口 _emit_closure_env_writeback 同口径，L-098 闭包语义）。
            self._emit_closure_env_writeback()
            # R160-A（L-219 子缺陷②）：类内异步方法的完成出口先写回 己 → 调用方槽位
            # （必须在结果求值之后、写 state=DONE 之前；与普通方法出口顺序同口径）。
            self._emit_coro_self_writeback()
            # 设置 state = DV_CORO_DONE (3)
            state_ptr = self.new_register()
            self.emit(f'{state_ptr} = getelementptr inbounds i8, ptr %coro, i32 0')
            self.emit(f'store i32 3, ptr {state_ptr}')
            # T-1279：协程完成出口也须弹净活跃 try/with 帧
            self._emit_active_try_pops(self._active_try_count())
            self.emit(f'ret void')
        elif self._method_result_ptr is not None:
            self._emit_return_with_self_writeback(self._method_result_ptr, stmt.value)
        elif self._seg_result_ptr is not None:
            self._emit_return_with_self_writeback(self._seg_result_ptr, stmt.value)
        else:
            if stmt.value:
                # 关键顺序：先求值返回表达式（可能是 己.方法() 尾调用，会改写局部 己 槽位），
                # 再发射 self 写回，确保调用方对象槽位看到返回表达式产生的 己 最新状态。
                dv_val, _ = self._gen_expression(stmt.value)
                self._emit_self_writeback()
                if self._l217_active:
                    # R161-B（L-217，E5）：结构体按值返回也要收口成私有 OWNED。
                    ret_slot = self._store_dv(dv_val)
                    self.emit(f'call void @dv_ret_finalize(ptr {ret_slot})')
                    dv_val = self._load_dv(ret_slot)
                self._emit_epilogue_release()
                # T-1279：返回前把当前活跃的 try/with 帧全部弹净（try 内 `返回` 不再泄漏）
                self._emit_active_try_pops(self._active_try_count())
                self.emit('call void @dv_stack_pop()')
                self.emit(f'ret {LIGHTVALUE_STRUCT} {dv_val}')
            else:
                self._emit_self_writeback()
                null_dv = self._call_dv_func('dv_null')
                self._emit_epilogue_release()
                self._emit_active_try_pops(self._active_try_count())
                self.emit('call void @dv_stack_pop()')
                self.emit(f'ret {LIGHTVALUE_STRUCT} {null_dv}')

    def _emit_return_with_self_writeback(self, result_ptr: str, value) -> None:
        """方法/段落返回的通用出口：先求值返回表达式（其可能经 己.方法() 尾调用改写
        局部 己 槽位），再发射 self 写回，使 %self（调用方对象槽位）捕获返回表达式产生的
        己 最新状态。此顺序修复了「返回 己.方法()」类尾调用中 self 写回落在嵌套调用之前、
        导致嵌套方法对 己 的改写（如 当前字段 重置）被丢弃的 bug（SSE 原生 0 事件根因）。"""
        if value is not None:
            dv_val, _ = self._gen_expression(value)
            self._emit_self_writeback()
            self.emit(f'call void @dv_obj_release_slot(ptr {result_ptr})')
            self.emit(f'store {LIGHTVALUE_STRUCT} {dv_val}, ptr {result_ptr}')
            self.emit(f'call void @dv_obj_deepcopy_self(ptr {result_ptr})')
            # R161-B（L-217，E5）：返回值收口成调用方**私有**的 OWNED 普通字符串
            # （否则调用方拿到的指针与被调方具名槽同源，被调方出口释放后悬空）。
            self.emit(f'call void @dv_ret_finalize(ptr {result_ptr})')
        else:
            self._emit_self_writeback()
            self.emit(f'call void @dv_obj_release_slot(ptr {result_ptr})')
            self.emit(f'call void @dv_null(ptr {result_ptr})')
        # T7B / T5C-02·04：显式返回出口也要把形参写回 %args
        self._emit_param_writeback()
        # R130-C：嵌套段返回前把自由变量写回 env（dict/list 值字段同步）
        self._emit_closure_env_writeback()
        # R161-B（L-217，V2 epilogue）：释放本帧具名槽持有的私有 OWNED 字符串。
        # 必须在 dv_ret_finalize 之后（返回值已是调用方私有副本）。
        self._emit_epilogue_release()
        # T-1279：返回前把当前活跃的 try/with 帧全部弹净（try 内 `返回` 不再泄漏）
        self._emit_active_try_pops(self._active_try_count())
        self.emit('call void @dv_stack_pop()')
        self.emit('ret void')

    def _gen_typed_print(self, stmt: ast.PrintStatement):
        if stmt.value:
            dv_val, _ = self._gen_expression(stmt.value)
            slot = self._store_dv(dv_val)
            self.emit(f'call void @dv_println(ptr {slot})')
        else:
            null_slot = self._new_dv_slot()
            self.emit(f'call void @dv_null(ptr {null_slot})')
            self.emit(f'call void @dv_println(ptr {null_slot})')

    # ============================================================
    # 全局初始化
    # ============================================================

    def _gen_builtin_exception_classes(self):
        """注册内置异常类"""
        builtin_exceptions = [
            ("异常", "", ["消息", "类型", "栈追踪", "原因"]),
            ("运行时异常", "异常", []),
            ("值异常", "异常", []),
            ("索引异常", "异常", []),
            ("类型异常", "异常", []),
            ("IO异常", "异常", []),
            ("内存异常", "异常", []),
            ("算术异常", "异常", []),
            # 中文 Python 风格异常名别名（stdlib 直呼 运行时错误/类型错误/值错误 等，
            # 与内置中文名 运行时异常/类型异常/值异常 对齐，继承关系同 Python）
            ("运行时错误", "运行时异常", []),
            ("类型错误", "类型异常", []),
            ("值错误", "值异常", []),
            ("索引错误", "索引异常", []),
            ("读取错误", "IO异常", []),
            ("请求错误", "IO异常", []),
            # 中文 Python 风格文件异常名（stdlib/文件系统.light 直呼 `抛出 文件错误(...)`，
            # 对齐转译腿 src/code_generator.py exception_name_map['文件错误']='FileNotFoundError'
            # 的 IO 语义）。注册为 IO异常 子类，使 `捕获 IO异常` 能接住文件错误，
            # 行为对齐转译腿；此前裸名未注册导致 文件系统.light 整体编译失败（R150 踩雷）。
            ("文件错误", "IO异常", []),
            # "Exception"（英文）是 "异常"（中文）的别名基类：让二者在继承树中
            # 隶属同一根，否则用户代码 `继承 Exception` 抛出的异常无法被 `捕获 异常`
            # 接住（dv_isinstance 沿 super 链走到并列顶层 "Exception" 即失配重抛）。
            ("Exception", "异常", ["消息", "类型", "栈追踪", "原因"]),
            ("RuntimeException", "Exception", []),
            ("ValueError", "Exception", []),
            ("IndexError", "Exception", []),
            ("TypeError", "Exception", []),
            ("IOException", "Exception", []),
            ("MemoryError", "Exception", []),
            ("ArithmeticError", "Exception", []),
        ]
        
        for cls_name, super_name, attrs in builtin_exceptions:
            name_reg = self.gen_string_constant(cls_name)
            super_reg = self.gen_string_constant(super_name)
            _ = self.new_register()
            self.emit(f'{_} = call i32 @dv_register_class(ptr {name_reg}, ptr {super_reg})')
            
            for attr in attrs:
                attr_reg = self.gen_string_constant(attr)
                _ = self.new_register()
                self.emit(f'{_} = call i32 @dv_register_attr(ptr {name_reg}, ptr {attr_reg})')

    def _gen_global_init(self):
        self._current_func = '__init__'
        self._local_vars.clear()
        # R140-A（L-182）：模块级不是段落上下文，形参名集合清空。
        self._current_seg_param_names = set()
        # R125-A2：类实例跟踪随函数/段重置，防跨段同名变量误判
        self._instance_classes.clear()
        self._var_class_values.clear()
        self._var_func_return_class.clear()
        self._pending_allocas = []
        self._reg_counter = 0
        self._dv_ssa_to_slot.clear()
        self._temp_slot_index = 0
        self.emit(f'define void @__light_init() {{')
        self.emit('entry:')
        
        # 分配临时槽位池
        self._begin_temp_slot_pool()

        self._collect_vars_from_stmts(self._module_statements)
        for vname in self._local_vars.keys():
            reg = self.new_register()
            self.emit(f'{reg} = alloca {LIGHTVALUE_STRUCT}')
            # R161-B（L-217）：具名槽必须**先清零**——本线的释放判定（dv_slot_release
            # / dv_slot_set 的 rel_old）会读 type/str，未初始化栈垃圾会被误判成
            # 「type=3 的字符串」而去 free 一个野指针（实测 0xC0000005）。
            self.emit(f'store {LIGHTVALUE_STRUCT} zeroinitializer, ptr {reg}')
            self._entry_block_slots.add(reg)   # R161-B：仅 entry 块槽可在出口安全释放
            self._local_vars[vname] = reg

        # 注册内置异常类
        self._gen_builtin_exception_classes()

        # 注册所有接口（Level 7）
        for iface_name, iface_def in self._interfaces.items():
            name_reg = self.gen_string_constant(iface_name)
            _ = self.new_register()
            self.emit(f'{_} = call i32 @dv_register_interface(ptr {name_reg})')

            for method in iface_def.methods:
                method_name_reg = self.gen_string_constant(method.name)
                param_count = len(method.parameters)
                sig_reg = self.gen_string_constant(f"{method.name}/{param_count}")
                _ = self.new_register()
                self.emit(f'{_} = call i32 @dv_register_interface_method(ptr {name_reg}, ptr {method_name_reg}, ptr {sig_reg})')

        # 注册所有类
        for cls_name, cls_def in self._classes.items():
            name_reg = self.gen_string_constant(cls_name)
            # 目前只支持单继承，取第一个父类
            super_name = cls_def.superclasses[0] if cls_def.superclasses else ""
            super_reg = self.gen_string_constant(super_name)
            _ = self.new_register()
            self.emit(f'{_} = call i32 @dv_register_class(ptr {name_reg}, ptr {super_reg})')
            
            # 注册属性
            for attr in cls_def.fields:
                attr_reg = self.gen_string_constant(attr.name)
                _ = self.new_register()
                self.emit(f'{_} = call i32 @dv_register_attr(ptr {name_reg}, ptr {attr_reg})')
            
            # 注册方法
            methods = getattr(cls_def, 'methods', []) or []
            for method in methods:
                method_name_reg = self.gen_string_constant(method.name)
                method_safe_name = f'_method_{self._safe_func_name(cls_name)}_{self._safe_func_name(method.name)}'
                method_type = self._get_method_type(method)
                _ = self.new_register()
                if method_type == 'class':
                    self.emit(f'{_} = call i32 @dv_register_class_method(ptr {name_reg}, ptr {method_name_reg}, ptr @{method_safe_name})')
                elif method_type == 'static':
                    self.emit(f'{_} = call i32 @dv_register_static_method(ptr {name_reg}, ptr {method_name_reg}, ptr @{method_safe_name})')
                else:
                    self.emit(f'{_} = call i32 @dv_register_method(ptr {name_reg}, ptr {method_name_reg}, ptr @{method_safe_name})')

            # 注册类实现的接口（Level 7）
            implements = getattr(cls_def, 'interfaces', []) or []
            for iface_name in implements:
                iface_reg = self.gen_string_constant(iface_name)
                _ = self.new_register()
                self.emit(f'{_} = call i32 @dv_register_class_implements(ptr {name_reg}, ptr {iface_reg})')

            # 注册构造函数（方法名与类名相同）
            constructor = getattr(cls_def, 'constructor', None)
            if constructor is not None:
                ctor_name_reg = self.gen_string_constant(cls_name)
                ctor_safe_name = f'_method_{self._safe_func_name(cls_name)}_{self._safe_func_name(cls_name)}'
                _ = self.new_register()
                self.emit(f'{_} = call i32 @dv_register_method(ptr {name_reg}, ptr {ctor_name_reg}, ptr @{ctor_safe_name})')

        # R140-A（L-191）：逐语句切到「该语句所属模块」再生成。多模块编译时
        # `_module_statements` 混装了先被导入模块、后主模块的顶层语句（T7C 次序），
        # 若统一用主模块上下文生成，被导入模块顶层语句里的段调用会解析到主模块
        # 作用域 —— `节点.light` 顶层 `异步 运行 主环境()。` 因此在驱动模块里
        # 报「未定义的段落：主环境」（编译器符号表却列得出 `主环境`，内部矛盾）。
        for idx, stmt in enumerate(self._module_statements):
            prev_mod = self._current_module
            if idx < len(self._module_statement_modules):
                stmt_mod = self._module_statement_modules[idx]
                if stmt_mod is not None:
                    self._current_module = stmt_mod
            try:
                self._gen_global_statement(stmt)
            finally:
                self._current_module = prev_mod

        self._emit_epilogue_release()   # R161-B（L-217，V2 epilogue）
        self.emit('ret void')
        # 函数体发射完毕，用真实槽位用量回填池大小
        self._emit_temp_slot_pool()
        self.emit('}')
        self.emit_blank()

    def _gen_global_statement(self, stmt):
        if isinstance(stmt, ast.VariableDeclaration):
            name = stmt.name
            if name and name in self._globals:
                if stmt.value:
                    dv_val, _ = self._gen_expression(stmt.value)
                    # R125-A2：顶层（全局）变量同样跟踪类实例来源，
                    # 否则 `设 c 为 新建 X()` 后 `c.清空()` 仍被内置截胡。
                    self._note_instance_class(name, stmt.value)
                    safe = self._safe_var_name(name)
                    slot_alloc = self._new_dv_slot()
                    # For globals, store LightValue in a global struct
                    self.emit(f'store {LIGHTVALUE_STRUCT} {dv_val}, {LIGHTVALUE_STRUCT}* @__var_{safe}')
                else:
                    self._note_instance_class(name, None)
                return
        self._gen_statement(stmt)

    def gen_global_var(self, name, init_value=''):
        """覆盖：全局变量存 LightValue"""
        self._globals[name] = init_value

    # ============================================================
    # 段落函数生成
    # ============================================================

    def _gen_typed_segment(self, name, params, body, modifiers=None, module_name=None, reg_key=None):
        modifiers = modifiers or []
        # T-1093：多模块编译循环对嵌套段（裸字符串 reg_key）传 module_name=None，
        # 这里从收集期记录的归属表继承父段模块；否则段内 `_current_module` 丢成
        # None，嵌套段直呼本模块顶层段会被误判「未定义的段落」。
        if module_name is None and reg_key is not None:
            module_name = self._seg_module_name(reg_key)
        is_async = '异步' in modifiers or 'async' in [m.lower() for m in modifiers]

        # R130-A：记录「当前正在生成的段」与其自由变量，供段内引用解析与
        # 函数值 env 打包使用。顶层段无父（reg_key 即顶层 key），嵌套段有父链。
        prev_seg_reg_key = self._current_seg_reg_key
        prev_free_vars = self._current_free_vars
        prev_param_names = self._current_seg_param_names
        self._current_seg_reg_key = reg_key
        self._current_free_vars = self._segment_free_vars.get(reg_key, []) if reg_key is not None else []
        # R140-A（L-182）：登记本段形参名（含变参去 `*`/`**` 前缀）。段生成在
        # `_segment_order` 平铺循环里依次进行、互不嵌套，故直接覆盖、结束还原。
        self._current_seg_param_names = {
            self._split_param_name(p[0])[0] for p in (params or []) if p and p[0]}

        if is_async:
            self._gen_async_segment(name, params, body, module_name)
        elif self._段是生成器(body):
            # R10-11b：段落体里出现了 `生成` → 编成生成器（状态机 + 包装段）
            self._gen_generator_segment(name, params, body, module_name)
        else:
            self._gen_normal_segment(name, params, body, module_name)

        # R130-A：恢复外层段的上下文（段可能嵌套生成）
        self._current_seg_reg_key = prev_seg_reg_key
        self._current_free_vars = prev_free_vars
        self._current_seg_param_names = prev_param_names

    def _emit_closure_env_unpack(self, free_vars, env_param):
        """R130-A：在段入口生成「从 env 参数解包自由变量」的 IR。

        env 是 dv_call_value 透传的第 4 个实参（DvClosure.env）：一个值捕获的
        LightValue 堆数组，**元素 0 存长度 N**，元素 1..N 按自由变量同序存放。
        env 为 NULL（普通顶层段直接按名调用、或函数值未捕获）则跳过，自由变量
        槽保持零值（如实降级，不虚构值）。

        注意：改用 `%env` 参数而非全局变量——修订版 2.2.3 明确入口签名升级为
        (result, args, num_args, env)，不再依赖「当前闭包 env」全局指针。
        """
        env_isnull = self.new_register()
        self.emit(f'{env_isnull} = icmp eq ptr {env_param}, null')
        skip_lab = self.new_label('closure_env_skip')
        unpack_lab = self.new_label('closure_env_unpack')
        self.emit(f'br i1 {env_isnull}, label %{skip_lab}, label %{unpack_lab}')
        self.emit(f'{unpack_lab}:')
        for i, fv in enumerate(free_vars):
            slot = self._local_vars.get(fv)
            if slot is None:
                continue
            elem_ptr = self.new_register()
            self.emit(f'{elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, '
                      f'ptr {env_param}, i64 {i + 1}')
            val = self.new_register()
            self.emit(f'{val} = load {LIGHTVALUE_STRUCT}, ptr {elem_ptr}')
            self.emit(f'store {LIGHTVALUE_STRUCT} {val}, ptr {slot}')
        self.emit(f'br label %{skip_lab}')
        self.emit(f'{skip_lab}:')

    def _emit_closure_env_writeback(self):
        """R130-C：段返回前把自由变量局部槽的最新值写回 env 数组。

        与入口解包（_emit_closure_env_unpack）配对，方向相反。只同步**值字段**
        （type/i64/f64/str/boolean/list_size 等）：dict/list 的 list_data 指针在
        打包/解包时按 LightValue 结构体整块拷贝，天然共享同一底层数组，字典内
        `list_size` 的更新（字典设置）不会被写回——下次调用解包仍看到旧 length，
        表现为「缓存表每次进包装都像空字典」。

        env 为 NULL（顶层段直接按名调用 / 函数值未捕获）时跳过；自由变量若在
        段内被重新绑定，写回的是最新值（Python 闭包语义）。
        """
        free_vars = self._current_free_vars or []
        if not free_vars or not getattr(self, '_current_free_vars', None):
            return
        env_isnull = self.new_register()
        self.emit(f'{env_isnull} = icmp eq ptr %env, null')
        skip_lab = self.new_label('closure_env_wb_skip')
        wb_lab = self.new_label('closure_env_writeback')
        self.emit(f'br i1 {env_isnull}, label %{skip_lab}, label %{wb_lab}')
        self.emit(f'{wb_lab}:')
        for i, fv in enumerate(free_vars):
            slot = self._local_vars.get(fv)
            if slot is None:
                continue
            val = self.new_register()
            self.emit(f'{val} = load {LIGHTVALUE_STRUCT}, ptr {slot}')
            elem_ptr = self.new_register()
            self.emit(f'{elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, '
                      f'ptr %env, i64 {i + 1}')
            self.emit(f'store {LIGHTVALUE_STRUCT} {val}, ptr {elem_ptr}')
        self.emit(f'br label %{skip_lab}')
        self.emit(f'{skip_lab}:')

    def _gen_normal_segment(self, name, params, body, module_name=None):
        """生成普通（非异步）段落函数。

        T9A：module_name 用于 _safe_func_name 模块隔离 + 设置 _current_module
        使段内调用解析到本模块的同名段。
        """
        prev_module = self._current_module
        self._current_module = module_name
        self._current_func = name
        self._current_func_params = {}
        self._local_vars.clear()
        # R125-A2：类实例跟踪随函数/段重置，防跨段同名变量误判
        self._instance_classes.clear()
        self._var_class_values.clear()
        self._var_func_return_class.clear()
        self._pending_allocas = []
        self._reg_counter = 0
        self._dv_ssa_to_slot.clear()
        self._temp_slot_index = 0
        self._seg_result_ptr = '%result'
        # T-1093：嵌套段（__nested_N__名）的 safe 名以裸 reg_key 为键（module=None），
        # 与收集期预注册 / 引用点 `_safe_func_name(reg_key)` 同口径；若把继承来的
        # module_name 带进键，定义与引用会拿到两个不同的 fN（IR use of undefined value）。
        safe = self._safe_func_name(
            name, None if str(name).startswith('__nested_') else module_name)

        self.emit(f'define void @_seg_{safe}(ptr %result, ptr %args, i32 %num_args, ptr %env) {{')
        self.emit('entry:')
        
        # 分配临时槽位池（必须是 entry 块的第一个指令，避免动态 alloca）
        self._begin_temp_slot_pool()

        # 生成函数调试信息（DISubprogram）
        if self._debug:
            self._gen_debug_function(name, line=1, param_names=[p[0] for p in params])

        func_name_ptr = self.gen_string_constant(name)
        file_name_ptr = self.gen_string_constant("")
        self.emit(f'call void @dv_stack_push(ptr {func_name_ptr}, ptr {file_name_ptr}, i32 0)')

        self._collect_vars_from_stmts(body)
        # T7B / T5C-05：剥掉变参的 `*`/`**` 前缀后再登记局部变量
        cleaned_params = []
        vararg_kind = {}  # 形参下标 -> 'args' | 'kwargs'
        for idx, (pname, default_val) in enumerate(params):
            clean, is_va, is_kw = self._split_param_name(pname)
            cleaned_params.append((clean, default_val))
            if is_kw:
                vararg_kind[idx] = 'kwargs'
            elif is_va:
                vararg_kind[idx] = 'args'
        for clean, _ in cleaned_params:
            self._local_vars[clean] = None

        # R130-A：把本段要捕获的自由变量登记为局部槽位，使其既能被段体 get_var
        # 命中，也会在下方循环里拿到 entry 块 alloca。（自由变量是「非本段绑定、
        # 来自祖先段」的变量，DvClosure.env 里按同序存放，入口解包到这里。）
        for fv in self._current_free_vars:
            self._local_vars.setdefault(fv, None)

        for vname in self._local_vars.keys():
            reg = self.new_register()
            self.emit(f'{reg} = alloca {LIGHTVALUE_STRUCT}')
            # R161-B（L-217）：具名槽必须**先清零**——本线的释放判定（dv_slot_release
            # / dv_slot_set 的 rel_old）会读 type/str，未初始化栈垃圾会被误判成
            # 「type=3 的字符串」而去 free 一个野指针（实测 0xC0000005）。
            self.emit(f'store {LIGHTVALUE_STRUCT} zeroinitializer, ptr {reg}')
            self._entry_block_slots.add(reg)   # R161-B：仅 entry 块槽可在出口安全释放
            self._local_vars[vname] = reg

        # R130-A：嵌套段入口解包 env —— 从 dv_call_value 设置的「当前闭包 env」
        # 全局指针里，按自由变量同序取出，写入刚分配的局部槽。env 为 NULL（顶层段
        # 直接按名调用，或尚未捕获）时跳过，自由变量槽保持零值（如实降级）。
        if self._current_free_vars:
            self._emit_closure_env_unpack(self._current_free_vars, '%env')

        if params:
            num_args_sext = self.new_register()
            self.emit(f'{num_args_sext} = sext i32 %num_args to i64')
            # T7B：供 _emit_param_writeback 做越界判断
            self._seg_num_args_reg = num_args_sext

        for i, (pname, default_val) in enumerate(cleaned_params):
            param_slot = self._local_vars.get(pname)
            if param_slot is not None:
                # T7B / T5C-05：变参——把第 i 个起的全部剩余实参打包成列表/字典
                if i in vararg_kind:
                    fn = ('dv_collect_kwargs' if vararg_kind[i] == 'kwargs'
                          else 'dv_collect_varargs')
                    self.emit(f'call void @{fn}(ptr {param_slot}, ptr %args, i64 {num_args_sext}, i64 {i})')
                    continue
                in_bounds = self.new_register()
                self.emit(f'{in_bounds} = icmp slt i64 {i}, {num_args_sext}')
                then_lab = self.new_label('param_valid')
                else_lab = self.new_label('param_invalid')
                end_lab = self.new_label('param_end')
                self.emit(f'br i1 {in_bounds}, label %{then_lab}, label %{else_lab}')
                self.emit(f'{then_lab}:')
                elem_ptr = self.new_register()
                self.emit(f'{elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr %args, i64 {i}')
                param_val = self.new_register()
                self.emit(f'{param_val} = load {LIGHTVALUE_STRUCT}, ptr {elem_ptr}')
                self._emit_param_bind(param_slot, param_val)
                self.emit(f'br label %{end_lab}')
                self.emit(f'{else_lab}:')
                # 缺参：应用默认值（stdlib 的 缩进 = 0 / 美化 = 假 等），无默认值才用 null
                if default_val is not None:
                    default_dv, _ = self._gen_expression(default_val)
                    self.emit(f'store {LIGHTVALUE_STRUCT} {default_dv}, ptr {param_slot}')
                else:
                    null_slot = self._new_dv_slot()
                    self.emit(f'call void @dv_null(ptr {null_slot})')
                    null_val = self.new_register()
                    self.emit(f'{null_val} = load {LIGHTVALUE_STRUCT}, ptr {null_slot}')
                    self.emit(f'store {LIGHTVALUE_STRUCT} {null_val}, ptr {param_slot}')
                self.emit(f'br label %{end_lab}')
                self.emit(f'{end_lab}:')

        # T7B / T5C-02·04：登记出口写回的形参。
        # 排除：①变参（是新建容器，与实参无共享关系）；②体内被重新绑定的形参
        # （Python 语义：重新绑定不影响实参，写回反而会污染调用方变量）。
        rebound = self._collect_rebound_names(body)
        self._seg_param_writeback = []
        for i, (pname, _) in enumerate(cleaned_params):
            if i in vararg_kind or pname in rebound:
                continue
            slot = self._local_vars.get(pname)
            if slot is not None:
                self._seg_param_writeback.append((i, slot))

        for stmt in body:
            self._gen_statement(stmt)

        if not self._ends_with_terminator(body):
            self._emit_param_writeback()
            # R130-C：隐式结尾也要写回 env（自由变量可能被最后一句改写）
            self._emit_closure_env_writeback()
            self.emit(f'call void @dv_null(ptr %result)')
            self._emit_epilogue_release()   # R161-B（L-217，V2 epilogue）
            self.emit('call void @dv_stack_pop()')
            self.emit('ret void')
        # 函数体发射完毕，用真实槽位用量回填池大小
        self._emit_temp_slot_pool()
        self.emit('}')
        self.emit_blank()
        self._seg_param_writeback = []
        self._seg_num_args_reg = None
        self._seg_result_ptr = None
        self._current_module = prev_module
        # 结束函数调试作用域
        self._end_debug_function()

    # ============================================================
    # 生成器段（R10-11b 第四批B）
    # ============================================================
    # 形态：一个生成器段编出一对函数
    #   1. @_genf_<名>(ptr %gen)                     状态机（可重复进入）
    #   2. @_seg_<名>(ptr %result, ptr %args, i32)    包装段（建生成器 + 抄实参）
    # 与既有协程（@_coro_*）不共用：协程是推送式（调度器一路跑到完，挂起点
    # 由 sleep/io 驱动），生成器是拉取式（挂起在 `生成` 处把值交回消费者，
    # 下次 resume 从挂起点继续）。两套编号语义正交，混用会把 await 点与
    # yield 点搅在一起，故独立实现。
    def _gen_generator_segment(self, name, params, body, module_name=None):
        prev_module = self._current_module
        self._current_module = module_name
        # T-1093：嵌套段（__nested_N__名）的 safe 名以裸 reg_key 为键（module=None），
        # 与收集期预注册 / 引用点 `_safe_func_name(reg_key)` 同口径；若把继承来的
        # module_name 带进键，定义与引用会拿到两个不同的 fN（IR use of undefined value）。
        safe = self._safe_func_name(
            name, None if str(name).startswith('__nested_') else module_name)
        gen_func_name = f'_genf_{safe}'
        生成点数 = self._段内生成点(body, 计数=True)

        # ── 1. 状态机函数 ──────────────────────────────────────────
        self._current_func = name
        self._current_func_params = {}
        self._local_vars.clear()
        # R125-A2：类实例跟踪随函数/段重置，防跨段同名变量误判
        self._instance_classes.clear()
        self._var_class_values.clear()
        self._var_func_return_class.clear()
        self._pending_allocas = []
        self._reg_counter = 0
        self._dv_ssa_to_slot.clear()
        self._temp_slot_index = 0
        # 生成器不用栈上临时池：跨 `生成` 存活的状态必须在 gen->slots（堆）上
        self._temp_slot_pool = None
        self._temp_slot_pool_line = None
        self._seg_result_ptr = None
        self._current_module = prev_module
        self._gen_yield_index = 0
        self._gen_slot_index = 0
        self._gen_entry_name_seq = 0
        self._gen_scratch_index = 0

        self.emit(f'define void @{gen_func_name}(ptr %gen) {{')
        self.emit('entry:')
        state = self.new_register()
        self.emit(f'{state} = call i32 @dv_gen_state(ptr %gen)')
        # 恢复标签按预扫到的生成点数一次造齐——entry 的 switch 必须先知道全部落点。
        # R118-A 防御性硬化：前缀带 safe（生成器函数安全名），即便未来多 codegen
        # 实例 / 计数器重置，也能保证「生成器级」唯一前缀，不会与别处 gen_resume 撞名。
        self._gen_resume_labels = [self.new_label(f'gen_resume_{safe}_{i + 1}')
                                   for i in range(生成点数)]
        init_lab = self.new_label('gen_init')
        # 插入点必须在 switch **之前**：之后所有槽位指针 / alloca 都插到这里，
        # 每插一条就把 switch 往下推一行，于是它们始终留在 entry 块内、
        # 终止指令之前，且支配 init 块与全部恢复块。
        self._gen_entry_insert_idx = len(self._lines)
        if 生成点数:
            cases = ' '.join(f'i32 {i + 1}, label %{lab}'
                             for i, lab in enumerate(self._gen_resume_labels))
            self.emit(f'switch i32 {state}, label %{init_lab} [ {cases} ]')
        else:
            self.emit(f'br label %{init_lab}')

        self._collect_vars_from_stmts(body)
        param_names = [p[0] for p in params]
        for pname in param_names:
            self._local_vars[pname] = None
        # 参数先发槽：包装段按 0..n-1 抄实参，顺序必须对得上
        for pname in param_names:
            self._local_vars[pname] = self._gen_new_slot()
        for vname in list(self._local_vars.keys()):
            if self._local_vars[vname] is None:
                self._local_vars[vname] = self._gen_new_slot()

        self.emit(f'{init_lab}:')
        for stmt in body:
            self._gen_statement(stmt)

        # 收尾：正文可能已经以 `ret void` 结束（最后一个 `生成`，或 `返回`），
        # 那就先起新块再发 finish，避免同一块里两条终止指令。
        done_lab = self.new_label('gen_done')
        if not self._当前块已终止():
            self.emit(f'br label %{done_lab}')
        self.emit(f'{done_lab}:')
        self.emit('call void @dv_gen_finish(ptr %gen)')
        self.emit('ret void')
        self.emit('}')
        self.emit_blank()

        槽位数 = max(self._gen_slot_index, 1)
        self._gen_entry_insert_idx = None
        self._gen_resume_labels = []
        self._gen_yield_index = 0

        # ── 2. 包装段函数 ──────────────────────────────────────────
        self._current_func = name
        self._current_func_params = {}
        self._local_vars.clear()
        # R125-A2：类实例跟踪随函数/段重置，防跨段同名变量误判
        self._instance_classes.clear()
        self._var_class_values.clear()
        self._var_func_return_class.clear()
        self._pending_allocas = []
        self._reg_counter = 0
        self._dv_ssa_to_slot.clear()
        self._temp_slot_index = 0
        self._seg_result_ptr = '%result'

        self.emit(f'define void @_seg_{safe}(ptr %result, ptr %args, i32 %num_args, ptr %env) {{')
        self.emit('entry:')
        self._begin_temp_slot_pool()

        gen_ptr = self.new_register()
        self.emit(f'{gen_ptr} = call ptr @dv_gen_create(ptr @{gen_func_name}, i32 {槽位数})')

        if params:
            num_args_sext = self.new_register()
            self.emit(f'{num_args_sext} = sext i32 %num_args to i64')

        for i, (pname, default_val) in enumerate(params):
            in_bounds = self.new_register()
            self.emit(f'{in_bounds} = icmp slt i64 {i}, {num_args_sext}')
            then_lab = self.new_label('gen_arg_ok')
            else_lab = self.new_label('gen_arg_default')
            end_lab = self.new_label('gen_arg_end')
            self.emit(f'br i1 {in_bounds}, label %{then_lab}, label %{else_lab}')

            self.emit(f'{then_lab}:')
            src = self.new_register()
            self.emit(f'{src} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr %args, i64 {i}')
            val = self.new_register()
            self.emit(f'{val} = load {LIGHTVALUE_STRUCT}, ptr {src}')
            dst = self.new_register()
            self.emit(f'{dst} = call ptr @dv_gen_slot(ptr {gen_ptr}, i32 {i})')
            self.emit(f'store {LIGHTVALUE_STRUCT} {val}, ptr {dst}')
            self.emit(f'br label %{end_lab}')

            self.emit(f'{else_lab}:')
            dst2 = self.new_register()
            self.emit(f'{dst2} = call ptr @dv_gen_slot(ptr {gen_ptr}, i32 {i})')
            if default_val is not None:
                default_dv, _ = self._gen_expression(default_val)
                self.emit(f'store {LIGHTVALUE_STRUCT} {default_dv}, ptr {dst2}')
            else:
                self.emit(f'call void @dv_null(ptr {dst2})')
            self.emit(f'br label %{end_lab}')

            self.emit(f'{end_lab}:')

        # 包成 LightValue（type=24，str 存 LightGenerator*）返回
        self.emit(f'call void @dv_gen_make(ptr %result, ptr {gen_ptr})')
        self.emit('ret void')
        self._emit_temp_slot_pool()
        self.emit('}')
        self.emit_blank()
        self._seg_result_ptr = None

    def _gen_typed_yield(self, stmt: ast.YieldStatement):
        """`生成 表达式。` —— 生成器的挂起点。

        三件事：把值克隆进 ``gen->yielded``、写入「下一个恢复点」编号、然后
        ``ret void`` 把控制权交还消费者；恢复标签紧跟其后，下次 resume 时
        entry 的 switch 直接落到这里继续。

        编号靠 ``_gen_yield_index`` 按**发射顺序**递增，标签由预扫按**个数**
        造好，两者一一对应：漏行 / 乱序 / 复用同一恢复点都会让 IR 自相矛盾
        （switch 落点缺失或重复），编译期就炸，不会静默跑出漏行。
        """
        if getattr(stmt, 'is_from', False):
            raise NotImplementedError(
                f"原生后端暂不支持语句类型「YieldFromStmt」（源码行 "
                f"{self._stmt_source_line(stmt)}）：`生成 全部 X`（生成器委托）"
                f"未实现，请改写为 `遍历 项 之 X：` + `生成 项。`。"
                f"{self._FALLBACK_HINT}")
        # T-0971：异步生成器方法（`异步 段落 … 生成`）——协程状态机与 `生成` 共用
        # 同一套恢复点编号：`生成` 也是一个挂起点，产出值交给消费者后挂起，
        # 由 `异步 遍历` 逐次请求恢复。
        if self._in_coroutine and getattr(self, '_coro_async_gen', False):
            if stmt.value is not None:
                dv_val, _ = self._gen_expression(stmt.value)
                val_slot = self._store_dv(dv_val)
            else:
                val_slot = self._new_dv_slot()
                self.emit(f'call void @dv_null(ptr {val_slot})')
            point_num = self._coro_resume_point
            self._coro_resume_point += 1
            resume_label = (self._coro_resume_labels or {}).get(point_num + 1)
            rp_ptr = self.new_register()
            self.emit(f'{rp_ptr} = getelementptr inbounds i8, ptr %coro, i32 4')
            self.emit(f'store i32 {point_num + 1}, ptr {rp_ptr}')
            self.emit(f'call void @dv_agen_yield(ptr %coro, ptr {val_slot})')
            self.emit('ret void')
            if resume_label:
                self.emit(f'{resume_label}:')
            else:
                fallback = self.new_label(f'agen_resume_fallback_{point_num}')
                self.emit(f'{fallback}:')
            return
        if self._gen_entry_insert_idx is None:
            raise NotImplementedError(
                f"原生后端暂不支持语句类型「YieldStmt」（源码行 "
                f"{self._stmt_source_line(stmt)}）：`生成` 只能用在段落体内，"
                f"该段落会被编译为生成器；此处没有消费者。"
                f"{self._FALLBACK_HINT}")
        self._gen_yield_index += 1
        k = self._gen_yield_index
        if k > len(self._gen_resume_labels):
            raise RuntimeError(
                f"生成器「{self._current_func}」第 {k} 个 `生成` 超出预扫到的 "
                f"{len(self._gen_resume_labels)} 个恢复点——预扫与发射走了不同的"
                f"分支遍历，状态机编号已不可信")
        if stmt.value is not None:
            dv_val, _ = self._gen_expression(stmt.value)
            val_slot = self._store_dv(dv_val)
        else:
            val_slot = self._new_dv_slot()
            self.emit(f'call void @dv_null(ptr {val_slot})')
        self.emit(f'call void @dv_gen_yield(ptr %gen, ptr {val_slot}, i32 {k})')
        self.emit('ret void')
        self.emit(f'{self._gen_resume_labels[k - 1]}:')

    def _gen_async_segment(self, name, params, body, module_name=None):
        """生成异步段落：包括协程函数和包装段函数
        
        生成两个函数：
        1. _coro_xxx(ptr %coro) - 协程状态机函数（Duff's device 模式）
        2. _seg_xxx(ptr %result, ptr %args, i32 %num_args) - 包装函数，创建协程
        """
        prev_module = self._current_module
        self._current_module = module_name
        # T-1093：嵌套段（__nested_N__名）的 safe 名以裸 reg_key 为键（module=None），
        # 与收集期预注册 / 引用点 `_safe_func_name(reg_key)` 同口径；若把继承来的
        # module_name 带进键，定义与引用会拿到两个不同的 fN（IR use of undefined value）。
        safe = self._safe_func_name(
            name, None if str(name).startswith('__nested_') else module_name)
        coro_func_name = f'_coro_{safe}'
        
        # T-0971：`异步 段落 … 生成` = 异步生成器（协程状态机兼做生成器）。
        as_async_gen = self._段是生成器(body)
        # 第一步：生成协程状态机函数
        self._gen_coroutine_function(name, params, body, coro_func_name,
                                     as_async_gen=as_async_gen)
        
        # 第二步：生成包装段函数（创建协程并返回）
        self._current_func = name
        self._current_func_params = {}
        self._local_vars.clear()
        # R125-A2：类实例跟踪随函数/段重置，防跨段同名变量误判
        self._instance_classes.clear()
        self._var_class_values.clear()
        self._var_func_return_class.clear()
        self._pending_allocas = []
        self._reg_counter = 0
        self._seg_result_ptr = '%result'
        self._in_coroutine = False
        
        self.emit(f'define void @_seg_{safe}(ptr %result, ptr %args, i32 %num_args, ptr %env) {{')
        self.emit('entry:')
        
        func_name_ptr = self.gen_string_constant(name)
        file_name_ptr = self.gen_string_constant("")
        self.emit(f'call void @dv_stack_push(ptr {func_name_ptr}, ptr {file_name_ptr}, i32 0)')
        
        # 获取协程函数指针
        coro_func_ptr = self.new_register()
        self.emit(f'{coro_func_ptr} = ptrtoint ptr @{coro_func_name} to i64')
        
        # R161-A（L-228）：先清 _local_vars，避免与 _gen_coroutine_function 残留的变量
        # 计数叠加（后者已把 locals+params 写入，本处再 collect 会重复计数）。
        self._local_vars.clear()
        self._collect_vars_from_stmts(body)
        num_locals = len(self._local_vars)
        num_params = len(params)
        # R161-A（L-228）：临时槽也落在 coro->locals 持久帧槽（_new_dv_slot 发射
        # dv_coro_get_local），故 num_locals 须加上临时槽用量，否则下标越界。
        num_locals += int(getattr(self, '_coro_temp_slot_count', 0) or 0)
        # R163-A（L-232）：自由变量在状态机末尾追加了帧槽（见 _gen_coroutine_function），
        # wrapper 的 num_locals 必须同步加上，否则那几个槽 dv_coro_get_local 越界。
        num_locals += len(getattr(self, '_coro_free_vars', None) or [])

        # 调用 dv_coro_create 创建协程（R163-A：第 5 参透传本包装段收到的 %env，
        # runtime 克隆进协程帧随帧存活；无捕获时 %env 为 null）
        coro_handle = self.new_register()
        self.emit(f'{coro_handle} = call ptr @dv_coro_create(ptr @{coro_func_name}, ptr %args, i32 %num_args, i32 {num_locals + num_params}, ptr %env)')
        
        # 将协程句柄存储到 result 中（作为指针值存储在 LightValue 中）
        # 我们用 LightValue 的 type=DV_COROUTINE(100), value.ptr_val = coro_handle；
        # 异步生成器改走 dv_agen_make：type=105 且初始挂起等待消费者第一次请求。
        if as_async_gen:
            self.emit(f'call void @dv_agen_make(ptr %result, ptr {coro_handle})')
        else:
            self._store_coro_to_result(coro_handle, '%result')
        
        self.emit('call void @dv_stack_pop()')
        self.emit('ret void')
        self.emit('}')
        self.emit_blank()
        self._seg_result_ptr = None
    
    def _store_coro_to_result(self, coro_ptr, result_ptr):
        """将协程指针存储到 LightValue result 中"""
        # 设置 type = 100 (DV_TYPE_COROUTINE)
        type_ptr = self.new_register()
        self.emit(f'{type_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {result_ptr}, i32 0, i32 0')
        self.emit(f'store i32 100, ptr {type_ptr}')
        
        # 设置 ptr_val = coro_ptr
        ptr_val_ptr = self.new_register()
        self.emit(f'{ptr_val_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {result_ptr}, i32 0, i32 3')
        self.emit(f'store ptr {coro_ptr}, ptr {ptr_val_ptr}')
    
    def _gen_coroutine_function(self, name, params, body, coro_func_name,
                                self_param_name=None, as_async_gen=False):
        """生成协程状态机函数（Duff's device 模式）
        
        函数签名: void @_coro_xxx(ptr %coro)
        - %coro: 指向 LightCoroutine 结构体的指针
        
        使用两阶段法：
        1. 预扫描统计 await 点数量
        2. 生成带完整 switch 的函数

        R160-A（L-219 子缺陷②）：`self_param_name` 非空 = 本协程是**异步类方法**。
        源码 `异步 段落 心跳(自)` 的 `自` 是接收者占位符，由包装方法单独经
        args[0] 传入协程；`己` 与 `自` 共用同一 locals 槽（与 `_gen_typed_method`
        的 L-195 同口径），用户形参紧随其后 args[1..]。
        """
        # 第一阶段：预扫描统计挂起点（await + 异步生成器的 生成 + 协程内 遍历）
        num_await = self._count_await_points(body)
        # T-0971：是否为异步生成器（body 含 `生成`）。`_gen_typed_yield` 据此把
        # 产出改成协程挂起（共用恢复点编号），而不是走同步生成器的 `%gen` 状态机。
        self._coro_async_gen = bool(as_async_gen)
        self._coro_async_gen_emitted = 0
        
        self._current_func = name + '$coro'
        self._current_func_params = {}
        self._local_vars.clear()
        # R125-A2：类实例跟踪随函数/段重置，防跨段同名变量误判
        self._instance_classes.clear()
        self._var_class_values.clear()
        self._var_func_return_class.clear()
        self._pending_allocas = []
        self._reg_counter = 0
        self._in_coroutine = True
        self._coro_handle_ptr = '%coro'
        self._coro_resume_point = 0
        self._coro_self_slot = None
        # R161-A（L-228）：协程帧内「临时槽位」的持久化计数与 locals 基数。
        # 协程的临时槽由 `_new_dv_slot` 发射 `dv_coro_get_local` 落到 coro->locals
        # 持久数组（下标 = _coro_temp_slot_base + i）；wrapper 的 dv_coro_create 用
        # (locals 数 + 临时槽数) 作为 num_locals，使临时槽不越界。
        self._coro_temp_slot_index = 0
        self._coro_temp_slot_base = None
        self._coro_local_count = 0
        self._coro_local_count_saved = 0
        self._coro_temp_slot_count = 0   # R160-A：仅类内异步方法在下方置为接收者槽位
        # 保存 await 点标签映射: point_num -> resume_label
        self._coro_resume_labels = {}
        # 初始化临时槽位池（否则会使用上一个函数残留的池指针）
        self._temp_slot_index = 0
        self._dv_ssa_to_slot = {}
        # T9A 回归修复（4897ec90 引入）：下方函数尾 `self._current_module = prev_module`
        # 需要本函数开始时先把当前模块名存下来，否则协程段会抛 NameError: prev_module。
        # 此时 self._current_module 已由调用方 _gen_async_segment 切到本模块。
        prev_module = self._current_module
        
        # 协程函数定义处。B7 曾在此挂 TODO(移交:A7)，说「O2 会打坏协程 yield
        # 基本块（Duff's device），也许得在这儿发 optnone/noinline」——
        # **A7 已实测证伪**：O0/O1/O2/O3 四档全绿（12 格矩阵，见
        # tests/test_native_cli.py），协程在任何优化档下都对。当时那批 O2 崩溃的
        # 真元凶是 startup_optimizer.py 把函数属性写在返回类型之后产出非法 IR
        # （每个程序都有 __light_init，所以 O3 对任何源码都炸），以及
        # optimizer_pipeline 用 `\{[^}]*\}` 匹配函数体、遇到 `alloca { i64, i8* }`
        # 就把函数腰斩。两处 A7 已修。结论：**这里不需要加属性**。
        # R163-A（L-232）：状态机签名加第 5 参 ptr %env（捕获环境，与同步段
        # @_seg_<safe> 第 4 参同构）；resume_0 从 %env 解包自由变量到帧槽，
        # 出口写回。runtime 的 dv_coro_resume 每次传入 coro->env。
        self.emit(f'define void @{coro_func_name}(ptr %result, ptr %coro, ptr %args, i32 %num_args, ptr %env) {{')
        self.emit('entry:')
        # R159-A：switch 之前就是 entry 块尾部 —— 记下回插点，让 `_gen_alloca` /
        # `_new_dv_slot` 把 alloca / dv_coro_get_local 提到这里（挂起后 resume 块
        # 不支配就地 alloca）。**必须在此设置**，否则下方 `_begin_temp_slot_pool`
        # （R161-A：协程分支跳 alloca）与 `_new_dv_slot`（R161-A：协程分支改走
        # dv_coro_get_local 持久帧槽）看不到协程上下文，会退回栈 alloca。
        self._coro_entry_insert_idx = len(self._lines)
        
        # 分配临时槽位池（R161-A：协程内跳过栈 alloca，改走 coro->locals 持久帧槽）
        self._begin_temp_slot_pool()
        
        # 收集变量
        self._collect_vars_from_stmts(body)
        for param_name, _ in params:
            self._local_vars[param_name] = None
        # R163-A（L-232）：自由变量登记为协程帧槽（与 _gen_normal_segment 同口径）。
        # 排在 collect(body) 与 params 之后 ⇒ 帧槽下标在末尾；wrapper 的 num_locals
        # 已按 (collect + params + 临时槽 + 自由变量数) 分配，见 _gen_async_segment。
        # 快照到实例属性：两个 wrapper（段包装/方法包装）都读它，避免方法路径上
        # _current_free_vars 状态残留导致帧槽数与状态机槽位对不上。
        self._coro_free_vars = list(self._current_free_vars or [])
        for fv in self._coro_free_vars:
            self._local_vars.setdefault(fv, None)
        
        # 为协程局部变量分配索引（使用 coro->locals 数组，跨 await 持久化）
        var_names = list(self._local_vars.keys())
        self._coro_local_indices = {}  # var_name -> index
        for i, vname in enumerate(var_names):
            # 参数也放在 locals 中（索引 0..num_params-1）
            # 注意：dv_coro_create 的 num_locals 参数控制 locals 数组大小
            local_ptr = self.new_register()
            self.emit(f'{local_ptr} = call ptr @dv_coro_get_local(ptr %coro, i32 {i})')
            self._local_vars[vname] = local_ptr
            self._coro_local_indices[vname] = i
        # R161-A（L-228）：记录本协程的 locals 槽总数，wrapper 用它把临时槽接在
        # 变量槽之后（dv_coro_get_local 下标 = 变量槽数 + 临时槽序号）。
        self._coro_local_count = len(var_names)
        # 临时槽基数定死 = locals 数（临时槽紧跟在变量槽之后）。必须在 body 生成前
        # 设置，否则 _new_dv_slot 会以 base=0 发射 dv_coro_get_local，与变量槽重叠。
        self._coro_temp_slot_base = self._coro_local_count

        # R160-A 修复（#3/#4 第二层根因）：args→locals 拷贝 + self 深拷贝**必须只在
        # 首次执行（resume_point==0）时跑**。此前它们在 switch 之前，每次 resume 都重跑，
        # 把嵌套协程经 dv_coro_self_writeback 写回的 locals 更新冲掉（实证：内层写值=9，
        # 外层 resume_1 恢复时 prologue 又把 args[0] 的旧深拷贝值=0 拷回 locals[0]，
        # 最终读=0）。移到 resume_0 块内，与「locals 跨 await 持久化」语义一致。
        if self_param_name is not None:
            recv_slot = self._local_vars.get(self_param_name)
            if recv_slot is not None:
                if self_param_name != '己':
                    self._local_vars['己'] = recv_slot
                    self._coro_local_indices['己'] = self._coro_local_indices.get(self_param_name)
                self._coro_self_slot = recv_slot

        # 加载 resume_point
        # resume_point 在 LightCoroutine 的 offset 4 (state 在 offset 0)
        rp_ptr = self.new_register()
        self.emit(f'{rp_ptr} = getelementptr inbounds i8, ptr %coro, i32 4')
        rp_val = self.new_register()
        self.emit(f'{rp_val} = load i32, ptr {rp_ptr}')

        # 预先生成所有 resume 标签名。R118-A 防御性硬化：前缀带 coro_func_name
        # （协程函数安全名），保证「协程级」唯一前缀，不会与其它协程/生成器的
        # resume 标签撞名（即便未来多 codegen 实例并存）。
        resume_labels = []
        for i in range(num_await + 1):
            resume_labels.append(self.new_label(f'resume_{coro_func_name}_{i}'))
            self._coro_resume_labels[i] = resume_labels[i]

        # 生成 switch 语句（单行，避免验证器将 case 行误判为终止指令后的死代码）
        switch_end_label = self.new_label('coro_switch_end')
        cases = ' '.join(f'i32 {i}, label %{resume_labels[i]}' for i in range(num_await + 1))
        # R159-A：switch 之前就是 entry 块尾部 —— 记下回插点。已在 entry: 后设置
        # （_begin_temp_slot_pool / _new_dv_slot 依赖它判断协程上下文）。
        self.emit(f'switch i32 {rp_val}, label %{switch_end_label} [ {cases} ]')

        # 生成每个 resume 点和对应的代码
        # 注意：我们只有一个 resume_0 作为入口，然后在生成 body 时遇到 await 再插入 resume_N
        # 但 switch 已经引用了所有 resume_N 标签，所以它们必须存在
        # 策略：先生成 resume_0:，然后生成 body
        # 遇到 await 时，生成挂起代码 + ret void，然后生成下一个 resume_N:
        # 这样所有的 resume_N 标签都会被定义

        # resume_0: 开始执行
        self.emit(f'{resume_labels[0]}:')

        # R160-A 修复（#3/#4 第二层根因）：args→locals 拷贝 + self 深拷贝移到这里，
        # 只在首次执行时运行。否则每次 resume 都会用 args 的旧深拷贝覆盖 locals，
        # 冲掉嵌套协程写回的更新。
        #
        # R161-C（L-237，ASan + 最小复现实证的真根因）：**实参个数必须做越界保护 +
        # 缺参回落到默认值**。旧代码无条件 `dv_coro_get_arg(%, i)` 再 load：当调用方
        # 少传实参（形参带默认值，如 `并行(列表, 失败模式 等于 "逐条收集")` 只传 1 个）
        # 时，`dv_coro_get_arg` 按下标越界返回 **NULL**，紧接着 `load {…}, ptr NULL`
        # 就是空指针读 ⇒ 0xC0000005（实测最小复现：`异步 段落 甲(表, 模式 等于 "默认")`
        # 只传 1 实参必崩，同步段同形正常）。
        # 修法：与**同步段落**同口径（_gen_normal_segment 的 param_valid/invalid 分支）——
        # 逐参 `icmp slt i64 i, %num_args` 分流：在界内则从 args 取并做所有权转移；
        # 越界则走 `default_val` 求值，无默认值则置 null。
        for i, (pname, default_val) in enumerate(params):
            local_ptr = self._local_vars.get(pname)
            if local_ptr is None:
                continue
            in_bounds = self._gen_entry_symbolic('cib')
            na = self._gen_entry_symbolic('cna')
            # 注意（R161-C）：本段含多个分支、且在协程 prologue（可能被回插 entry），
            # 数字寄存器编号会与正文交错冲突（clang: "instruction expected to be
            # numbered '%N' or greater"）。故用**符号名**（_gen_entry_symbolic），
            # 与 _gen_alloca/_gen_new_slot 的回插口径一致。
            self.emit(f'{na} = sext i32 %num_args to i64')
            self.emit(f'{in_bounds} = icmp slt i64 {i}, {na}')
            valid_lab = self.new_label(f'coro_pv_{i}')
            invalid_lab = self.new_label(f'coro_pi_{i}')
            end_lab = self.new_label(f'coro_pe_{i}')
            self.emit(f'br i1 {in_bounds}, label %{valid_lab}, label %{invalid_lab}')

            # ---- 界内：取实参 + 所有权转移（args[i] 置空防双 free，R161-C L-230）----
            self.emit(f'{valid_lab}:')
            arg_ptr = self.new_register()
            self.emit(f'{arg_ptr} = call ptr @dv_coro_get_arg(ptr %coro, i32 {i})')
            arg_val = self.new_register()
            self.emit(f'{arg_val} = load {LIGHTVALUE_STRUCT}, ptr {arg_ptr}')
            self.emit(f'store {LIGHTVALUE_STRUCT} {arg_val}, ptr {local_ptr}')
            # R161-C（L-230）：**所有权转移**——上面是结构体浅拷，args[i] 与
            # locals[param] 会共享同一 str/list_data/闭包指针；而 `dv_coro_free`
            # 既逐项 `dv_free(&args[i])` 又逐项 `dv_free(&locals[i])` ⇒ 堆缓冲被
            # free 两次 = 0xC0000374（实测：任何**带堆值参数**的协程必崩，整数参数
            # 因无堆指针而幸存）。
            # 修法：拷贝完即把 args[i] 置空（`dv_null` 把 type/str 归零，使后续
            # `dv_free(&args[i])` 成为无操作），所有权归 locals 独占。
            # 这样对所有类型（STR/LIST/DICT/FUNCTION）统一安全，且不依赖
            # `dv_clone` 的 DICT 浅拷契约（L-204，禁动）。
            self.emit(f'call void @dv_null(ptr {arg_ptr})')
            self.emit(f'br label %{end_lab}')

            # ---- 越界：缺参 → 回落默认值（与同步段落同口径）----
            self.emit(f'{invalid_lab}:')
            if default_val is not None:
                default_dv, _ = self._gen_expression(default_val)
                self.emit(f'store {LIGHTVALUE_STRUCT} {default_dv}, ptr {local_ptr}')
            else:
                null_slot = self._new_dv_slot()
                self.emit(f'call void @dv_null(ptr {null_slot})')
                null_val = self.new_register()
                self.emit(f'{null_val} = load {LIGHTVALUE_STRUCT}, ptr {null_slot}')
                self.emit(f'store {LIGHTVALUE_STRUCT} {null_val}, ptr {local_ptr}')
            self.emit(f'br label %{end_lab}')

            self.emit(f'{end_lab}:')

        if self_param_name is not None:
            recv_slot = self._local_vars.get(self_param_name)
            if recv_slot is not None:
                self.emit(f'call void @dv_obj_deepcopy_self(ptr {recv_slot})')

        # R163-A（L-232）：自由变量从 %env 解包到帧槽。必须在 resume_0 块内
        # （与 args→locals 拷贝同块），只在首跑执行——否则每次 resume 都会用 env
        # 旧值冲掉帧内被嵌套协程写回的更新。env 为 null（顶层异步段无捕获）时跳过。
        if self._coro_free_vars:
            self._emit_closure_env_unpack(self._coro_free_vars, '%env')

        # 生成函数体语句
        for stmt in body:
            self._gen_statement(stmt)
        
        # 协程结束：设置 state = DONE
        if not self._ends_with_terminator(body):
            self._gen_coro_return()

        # T-0971：异步生成器预扫与发射必须一一对应（否则 switch 引用未发射标签）。
        if as_async_gen:
            已发射 = self._coro_resume_point
            if 已发射 != num_await:
                raise RuntimeError(
                    f"异步生成器「{name}」恢复点预扫 {num_await} 个，实际发射 "
                    f"{已发射} 个——预扫与发射分支不一致")
        
        # switch_end: 无效 resume_point
        self.emit(f'{switch_end_label}:')
        self.emit(f'ret void')
        
        # 函数体发射完毕，用真实槽位用量回填池大小
        self._emit_temp_slot_pool()
        self.emit('}')
        self.emit_blank()
        
        self._in_coroutine = False
        self._current_module = prev_module
        self._coro_async_gen = False
        self._coro_handle_ptr = None
        self._coro_resume_point = 0
        self._coro_resume_labels = None
        self._coro_entry_insert_idx = None
        self._coro_self_slot = None
        # R161-A（L-228）：状态机函数体发射完毕，把本次协程的 locals 数与临时槽
        # 用量**存回实例变量**，供 wrapper（_gen_async_segment / _gen_async_method）
        # 在 `dv_coro_create(..., num_locals)` 里把两者相加——否则临时槽的
        # `dv_coro_get_local` 会访问 coro->locals 越界（clang 不报错、运行时 OOB）。
        # `_coro_temp_slot_base` 也在此定死 = num_locals（临时槽紧跟在变量槽之后）。
        self._coro_local_count_saved = self._coro_local_count
        self._coro_temp_slot_count = self._coro_temp_slot_index
        self._coro_temp_slot_base = self._coro_local_count
        # 本次生成完毕，清空游标；保留 *_saved / *_count / *_base 供 wrapper 读取
        self._coro_temp_slot_index = 0
    
    def _emit_coro_self_writeback(self) -> None:
        """R160-A（L-219 子缺陷②）：类内异步方法协程的**完成出口**把帧内 己 写回
        调用方接收者槽位（`src/llvm/runtime_typed.c::dv_coro_self_writeback` 做所有权
        搬运：释放调用方旧缓冲 → 装入帧内值 → 帧内槽位 disown，与普通方法出口
        `_emit_self_writeback` 完全同口径）。

        只在协程**真正完成**的出口发射（`返回` / 体末落空）。挂起出口（state 仍
        RUNNING 的 `ret void`）绝不能发射：那会把帧内 己 搬空，恢复后 `己.X` 全读空。
        模块级异步段（无接收者）以及非协程上下文为无操作。
        """
        slot = getattr(self, '_coro_self_slot', None)
        if not slot:
            return
        self.emit(f'call void @dv_coro_self_writeback(ptr %coro, ptr {slot})')
    
    def _gen_coro_return(self):
        """生成协程返回（设置完成状态）"""
        # R163-A（L-232）：隐式结束出口同样写回 env（与显式返回同口径）。
        self._emit_closure_env_writeback()
        # 设置 state = DV_CORO_DONE (3)
        self._emit_coro_self_writeback()
        state_ptr = self.new_register()
        self.emit(f'{state_ptr} = getelementptr inbounds i8, ptr %coro, i32 0')
        self.emit(f'store i32 3, ptr {state_ptr}')
        self.emit(f'ret void')
    
    def _count_await_points(self, stmts) -> int:
        """预扫描语句块，统计 await 点数量"""
        count = 0
        for stmt in stmts:
            count += self._count_await_in_node(stmt)
        return count
    
    # R159-A（L-216 连带面）：通用递归的字段豁免表。
    # 只豁免「声明性字段」——它们的子节点在**别的函数**里生成，或者根本不是本函数体
    # 的求值路径；把它们算进本协程的挂起点数会**多算**（多算的后果同样是编译期红：
    # switch 引用一个从未 emit 的 resume 标签 → clang: use of undefined value）。
    #   · parameters   —— 形参默认值（Parameter.default_value）：段/匿名函数签名的一部分
    #   · generic_params / return_type / modifiers —— 纯声明元数据
    _AWAIT_WALK_SKIP_FIELDS = frozenset({
        'parameters', 'generic_params', 'return_type', 'modifiers',
    })

    def _count_await_in_node(self, node) -> int:
        """递归统计节点中的 await（挂起）点数量。

        R159-A（L-216）重写：**从「逐类穷举」改为「按 AST 字段通用递归」**。
        旧实现逐类 isinstance 分支，漏了 `TryStatement / MatchStatement /
        WithStatement / YieldStatement / ThrowStatement / PrintStatement /
        DeferStatement / AsyncScope / RunAsyncStmt / 各 comprehension / 各字面量容器`——
        这些节点里的挂起点不被计数 ⇒ `num_await` 欠计 ⇒ switch 少 case-range ⇒
        挂起点拿到一个**不在 switch 里**的 resume 标签（代码里 fallback 分支会 emit
        一个没人跳过来的标签）⇒ 恢复后 switch 落到 coro_switch_end，**协程后半段被
        静默跳过**（实测：`尝试: 睡眠(10) 输出("后")` 只输出 try 前那句）。
        通用递归按「有 AST 子节点就进去」写，新语句类型不再需要来这里补分支。

        唯一显式不递归的语句是 `SegmentDefinition`（嵌套段定义）：它在语句层是
        no-op（`_gen_statement` 直接 return，实体由 `_collect_segment` 注册成独立
        函数），把它的 body 算进外层协程会**多算**。R159-A 实证：`异步 段` 内嵌
        `段落 内(): 睡眠(5)` 且外层 `等待 内()` 时，旧实现 num_await=2（实际只有 1
        个挂起点）→ `switch ... i32 2, label %resume_..._2` 指向从未 emit 的标签 →
        clang: use of undefined value。
        """
        if node is None or not isinstance(node, ast.ASTNode):
            return 0

        # T-0971：异步生成器（协程 + `生成` 共用同一状态机）里，每个 `生成` 也是
        # 一个恢复点；其值表达式里若还有 `等待`，按 await 继续计入。
        if isinstance(node, ast.YieldStatement):
            return 1 + self._count_await_in_node(getattr(node, 'value', None))

        # T-0971：协程内每个 `遍历` 都可能消费异步生成器（`异步 遍历` 经 AST 适配器
        # 后与普通 `遍历` 同为 ForeachStatement），发射侧为该循环固定保留一个恢复点，
        # 预扫必须同口径计数，否则 switch 与发射标签错位。
        if isinstance(node, ast.ForeachStatement):
            return (1
                    + self._count_await_in_node(getattr(node, 'iterable', None))
                    + sum(self._count_await_in_node(s)
                          for s in (getattr(node, 'body', None) or [])))

        # ① `等待 表达式` 本身就是一个挂起点
        if isinstance(node, ast.AwaitExpression):
            # R139-A：内联 yield builtin（睡眠/异步睡眠/await_io）自身就是 yield 点，
            # builtin 分支已 emit 挂起 + ret void + resume 标签；若再递归 count
            # 它的 FunctionCall 会被双计数（num_await 多算 1 → 多生成一个从未 emit 的
            # resume 标签 → clang 报 use of undefined value）。
            if self._is_inline_yield_call(node.expression):
                return 1
            return 1 + self._count_await_in_node(node.expression)

        # ② 内联 yield builtin（睡眠/异步睡眠/await_io）调用自身是挂起点
        count = 0
        if isinstance(node, ast.FunctionCall):
            call_name = None
            if hasattr(node, 'name'):
                if hasattr(node.name, 'name'):
                    call_name = node.name.name
                elif isinstance(node.name, str):
                    call_name = node.name
            if call_name in ('睡眠', 'sleep', '异步睡眠', '睡眠异步', 'await_io'):
                count += 1

        # ③ 嵌套段定义：语句层 no-op，body 由独立函数生成，不计入本协程
        if isinstance(node, ast.SegmentDefinition):
            return count

        # ④ 通用递归：遍历该 dataclass 的所有 AST 子节点字段
        for 字段 in dataclasses.fields(node):
            if 字段.name in self._AWAIT_WALK_SKIP_FIELDS:
                continue
            # R159-A：TryStatement 的现代 `catch_clauses` 与向后兼容 `catch_body`
            # 是**同一 catch 体的两份表示**（src/compiler.py:_convert_try_stmt 分别
            # 对两个源列表各调一次 _to_list_stmts ⇒ 节点对象不同、内容相同）。
            # 两者都下探会把 catch 体里的挂起点**算两遍** ⇒ num_await 多算 ⇒
            # `switch ... i32 2, label %resume_..._2` 指向从未发射的恢复标签 ⇒
            # clang: use of undefined value。
            # 口径与同文件 `_iter_ast_children`（R118 收口）完全一致：
            # 有 catch_clauses 时跳过 catch_body；CatchClause 自身没有
            # catch_clauses 字段，其 catch_body 照常下探。
            if 字段.name == 'catch_body' and getattr(node, 'catch_clauses', None):
                continue
            值 = getattr(node, 字段.name, None)
            if isinstance(值, ast.ASTNode):
                count += self._count_await_in_node(值)
            elif isinstance(值, (list, tuple)):
                # T-0971：递归展开嵌套列表（如 IfStatement.elseif_bodies）——旧实现
                # 只看一层，elif 体里的挂起点会欠计。
                待展开 = list(值)
                while 待展开:
                    项 = 待展开.pop()
                    if isinstance(项, ast.ASTNode):
                        count += self._count_await_in_node(项)
                    elif isinstance(项, (list, tuple)):
                        待展开.extend(项)
        return count

    
    def _gen_await_expression(self, expr) -> Tuple[str, str]:
        """生成 await 表达式代码
        
        在协程函数中：
        1. 计算子表达式得到 future/协程
        2. 设置 resume_point = 当前点编号 + 1
        3. 调用 dv_coro_await 挂起
        4. ret void
        5. 恢复标签已在 switch 中预定义，下次从这里继续
        6. 返回 future 的结果
        
        不在协程中：直接返回子表达式结果（退化情况）
        """
        if not self._in_coroutine:
            # T-0973：同步入口（如 `段落 主(): 等待 主异步()`）等待协程句柄时，
            # 必须真正驱动事件循环跑到该协程结束，而不是把 type=100 句柄原样透传
            # （旧实现直接透传，导致 主异步 从未执行、stdout 为空）。
            # 非协程值（同步段落返回值等）由 dv_coro_await_sync 原样克隆透传。
            sub_dv, sub_kind = self._gen_expression(expr.expression)
            if sub_kind != 'dv':
                return sub_dv, sub_kind
            in_slot = self._new_dv_slot()
            out_slot = self._new_dv_slot()
            self.emit(f'store {LIGHTVALUE_STRUCT} {sub_dv}, ptr {in_slot}')
            self.emit(f'call void @dv_coro_await_sync(ptr {out_slot}, ptr {in_slot})')
            return self._load_dv(out_slot), 'dv'

        # R139-A：内联 yield builtin（睡眠 / 异步睡眠 / await_io）在协程内已由
        # builtin 分支自己 emit 挂起 + `ret void` + resume 标签，返回值在其恢复点
        # 之后构造。这里若再走 `_extract_ptr_from_dv` + `dv_coro_await`，会把 int dv
        # 的垃圾 ptr_val 当成 future 挂到无效地址（对 `等待 异步睡眠(x)` 复现：
        # 协程挂到垃圾 future 永不恢复）。故直接透传 builtin 的返回值。
        if self._is_inline_yield_call(expr.expression):
            return self._gen_expression(expr.expression)

        # 在协程中，生成挂起/恢复代码
        # 第一步：计算子表达式（future/协程）
        # T-0973：`等待 并发等待(任务表)` —— 原生腿用运行时辅助协程顺序等待
        # 列表里的每个协程句柄并收集结果列表；这里只把任务表交给
        # dv_coro_gather_create 生成一个 type=100 的辅助协程句柄，后面复用
        # 通用 await 挂起/恢复路径。任务表若只含已同步完成的句柄，也能正常返回。
        if self._is_gather_call(expr.expression):
            gather_args = getattr(expr.expression, 'arguments', None) or []
            # 持久槽：协程挂起后栈上临时值不可用，必须落 coro->locals
            tasks_slot = self._new_dv_slot()
            if gather_args:
                tasks_dv, tasks_kind = self._gen_expression(gather_args[0])
                if tasks_kind == 'dv':
                    self.emit(f'store {LIGHTVALUE_STRUCT} {tasks_dv}, ptr {tasks_slot}')
                else:
                    self.emit(f'call void @dv_null(ptr {tasks_slot})')
            else:
                self.emit(f'call void @dv_list_new(ptr {tasks_slot})')
            gather_slot = self._new_dv_slot()
            self.emit(f'call void @dv_coro_gather_create(ptr {gather_slot}, ptr {tasks_slot})')
            future_dv = self._load_dv(gather_slot)
        else:
            future_dv, _ = self._gen_expression(expr.expression)
        
        # 获取当前 await 点编号
        point_num = self._coro_resume_point
        self._coro_resume_point += 1
        
        # R139-A：挂起分支标签（1=已挂起时 ret void 走这里）
        await_suspended_label = self.new_label(f'await_suspended_{point_num}')

        # 生成 await 前的标签（用于调试）
        await_label = self.new_label(f'await_{point_num}')
        # 恢复标签已经在 switch 中预生成了
        resume_label = self._coro_resume_labels.get(point_num + 1)
        
        # R159-A（L-216 连带面）：**`等待` 对「非协程值」必须透明透传**。
        # 根因：原生腿把 stdlib/分布式/节点网络.请求 实现成**同步**段落（文件头登记的
        # 有意偏离：原生腿无 asyncio 锁/wait_for），而调用侧源码写的是
        # `等待 己.客户端.请求(...)`（转译腿里 请求 是 async def）。L-216 修好前
        # 整个程序按同步编译，`_in_coroutine` 恒为 False，`等待` 走「退化情况」直接
        # 返回子表达式值 —— 所以能跑。修好 L-216 后这些段真成了协程，`等待 <字典>`
        # 会拿字典的 ptr_val 当 LightCoroutine* 传给 dv_coro_await，取不到 future →
        # `dv_coro_get_await_result` 写 空 → 调用方拿到 空 → 对 空 取下标 → 段错误
        # （R159-A 实测：原生 worker rc=0xC0000005，注册成功、心跳正常，领任务 0）。
        # 判据用**运行时类型**（100 = DV_TYPE_COROUTINE，见 _store_coro_to_result）：
        #   · type == 100 → 走原协程挂起/恢复路径；
        #   · 其它        → 直接把子表达式的值当结果（与 L-216 修复前的退化语义一致，
        #                   也与 `等待` 在同步段里的既有语义一致）。
        # 这样同步段落返回的普通值、以及真正的协程句柄，同一条 `等待` 都成立。
        result_slot = self._new_dv_slot()
        await_passthru_label = self.new_label(f'await_passthru_{point_num}')
        await_merge_label = self.new_label(f'await_merge_{point_num}')
        dv_type_reg = self.new_register()
        self.emit(f'{dv_type_reg} = extractvalue {LIGHTVALUE_STRUCT} {future_dv}, 0')
        is_coro_reg = self.new_register()
        self.emit(f'{is_coro_reg} = icmp eq i32 {dv_type_reg}, 100')
        self.emit(f'br i1 {is_coro_reg}, label %{await_label}, label %{await_passthru_label}')

        # 非协程值：透传（不挂起、不占 resume 标签）
        self.emit(f'{await_passthru_label}:')
        self.emit(f'store {LIGHTVALUE_STRUCT} {future_dv}, ptr {result_slot}')
        self.emit(f'br label %{await_merge_label}')

        self.emit(f'{await_label}:')
        
        # 设置 resume_point = point_num + 1（下次恢复时跳到 resume_N）
        # resume_point 在 coro 结构体的 offset 4
        rp_ptr = self.new_register()
        self.emit(f'{rp_ptr} = getelementptr inbounds i8, ptr %coro, i32 4')
        self.emit(f'store i32 {point_num + 1}, ptr {rp_ptr}')
        
        # 从 future_dv 中提取 future 指针
        future_ptr = self._extract_ptr_from_dv(future_dv)
        
        # 调用 dv_coro_await(coro, future)
        # R139-A：dv_coro_await 返回 i32 —— 1=已挂起（ret void 等恢复），0=目标已就绪（继续）。
        # 旧实现无条件 ret void，目标 future->ready 时协程被误标 DONE，后续语句丢失。
        await_hung = self.new_register()
        self.emit(f'{await_hung} = call i32 @dv_coro_await(ptr %coro, ptr {future_ptr})')
        await_done_label = self.new_label(f'await_done_{point_num}')
        hung_zero = self.new_register()
        self.emit(f'{hung_zero} = icmp eq i32 {await_hung}, 0')
        self.emit(f'br i1 {hung_zero}, label %{await_done_label}, label %{await_suspended_label}')
        
        # 挂起返回（标签必须 emit，否则 br 引用了未定义标签）
        self.emit(f'{await_suspended_label}:')
        self.emit(f'ret void')        
        # 恢复点标签（必须定义，switch 引用了它）
        if resume_label:
            self.emit(f'{resume_label}:')
        else:
            # 理论上不应该发生，预扫描应该算准了
            fallback_label = self.new_label(f'resume_fallback_{point_num}')
            self.emit(f'{fallback_label}:')
        
        # R139-A：事件循环从 resume 标签恢复后，跳转到统一结果读取点（await_done）
        self.emit(f'br label %{await_done_label}')

        # 目标已就绪、未挂起：dv_coro_await 返回 0，直接跳到这里读结果
        self.emit(f'{await_done_label}:')

        # 从 future 中获取结果。
        # R161-C（L-235）：返回 1 = 被等待协程以未捕获异常终结 ⇒ 走到本协程的
        # catch 分发（若本协程此刻处在 try 里）；否则按旧行为继续。
        # 之前运行时里直接 longjmp 会跳到全局 try 栈顶（可能属于别的协程帧）⇒
        # 异常被吞或跳错帧。改为显式分支后跳转目标是本函数 IR 里真实存在的块。
        await_res = self.new_register()
        self.emit(f'{await_res} = call i32 @dv_coro_get_await_result'
                  f'(ptr %coro, ptr {result_slot})')
        if getattr(self, '_coro_active_catch_label', None) is not None:
            exc_raised = self.new_register()
            self.emit(f'{exc_raised} = icmp ne i32 {await_res}, 0')
            no_exc_lab = self.new_label('await_noexc')
            exc_lab = self.new_label('await_exc')
            self.emit(f'br i1 {exc_raised}, label %{exc_lab}, label %{no_exc_lab}')
            # R161-C（L-235）：被等待协程以未捕获异常终结 ⇒ **直接分支**到本协程的
            # catch 分发块（不动全局 try 栈、不 longjmp——awaiter 的 setjmp 帧可能
            # 已随挂起销毁，longjmp 过去是 UB）。先把异常登记为「当前异常」，使 catch
            # 变量经 dv_get_current_exception 取到正确对象。
            self.emit(f'{exc_lab}:')
            self.emit(f'call void @dv_set_current_exception(ptr {result_slot})')
            self.emit(f'br label %{self._coro_active_catch_label}')
            self.emit(f'{no_exc_lab}:')
        else:
            # 当前协程没有本地 try/catch：异常必须继续向父协程传播，不能当普通结果。
            exc_raised = self.new_register()
            self.emit(f'{exc_raised} = icmp ne i32 {await_res}, 0')
            fail_lab = self.new_label('await_fail')
            no_exc_lab = self.new_label('await_noexc')
            self.emit(f'br i1 {exc_raised}, label %{fail_lab}, label %{no_exc_lab}')
            self.emit(f'{fail_lab}:')
            self.emit(f'call void @dv_coro_fail_from_value(ptr %coro, ptr {result_slot})')
            self.emit(f'ret void')
            self.emit(f'{no_exc_lab}:')
        self.emit(f'br label %{await_merge_label}')

        # 协程路径与透传路径汇合：两条路径都把结果写进同一个槽
        self.emit(f'{await_merge_label}:')

        # 加载结果
        result_val = self._load_dv(result_slot)
        return result_val, 'dv'
    
    def _is_gather_call(self, node) -> bool:
        """T-0973：识别 `并发等待(任务表)` / asyncio.gather 等价调用。"""
        if not isinstance(node, ast.FunctionCall):
            return False
        name = None
        if hasattr(node, 'name'):
            if hasattr(node.name, 'name'):
                name = node.name.name
            elif isinstance(node.name, str):
                name = node.name
        return name in ('并发等待', 'gather')

    def _is_inline_yield_call(self, node) -> bool:
        """R139-A：判断表达式是否为「内联 yield builtin 调用」。

        这些 builtin 在协程内由 builtin 分支自己 emit 挂起（store resume_point、
        call dv_coro_sleep / dv_coro_await_io、`ret void`、resume 标签），并直接返回
        一个 dv（睡眠类返回 0）。`等待 该调用(x)` 的 AwaitExpression 无需再包一层
        dv_coro_await，否则会把非 future 的 ptr_val 当可等待对象，挂到垃圾地址。
        """
        if not isinstance(node, ast.FunctionCall):
            return False
        call_name = None
        if hasattr(node, 'name'):
            if hasattr(node.name, 'name'):
                call_name = node.name.name
            elif isinstance(node.name, str):
                call_name = node.name
        return call_name in ('睡眠', 'sleep', '异步睡眠', '睡眠异步', 'await_io')

    def _extract_ptr_from_dv(self, dv_val: str) -> str:
        """从 LightValue 中提取 ptr_val 字段"""
        # 需要先 store 到内存，然后用 GEP 取 ptr_val
        slot = self._store_dv(dv_val)
        ptr_val_ptr = self.new_register()
        self.emit(f'{ptr_val_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {slot}, i32 0, i32 3')
        ptr_val = self.new_register()
        self.emit(f'{ptr_val} = load ptr, ptr {ptr_val_ptr}')
        return ptr_val

    def _extract_poller_ptr_from_dv(self, dv_val: str) -> str:
        """经运行时 dv_deref 解析 poller 句柄（兼容字典取值返回的 REF 包装）。"""
        slot = self._store_dv(dv_val)
        ptr_val = self.new_register()
        self.emit(f'{ptr_val} = call ptr @dv_poller_resolve_ptr(ptr {slot})')
        return ptr_val
    
    def _gen_typed_run_async(self, stmt):
        """R119-A2：异步启动语句 `异步 运行 X()。` → asyncio.run(X()) 的原生等价。

        语义：求值 `X()`（一个 `异步 段落`）得到协程句柄（LightValue type=100，
        ptr_val = coro*），交由 runtime 调度器 `dv_coro_run_to_completion` 阻塞驱动至完成。

        runtime 已有完整的协程状态机 + 调度器（dv_coro_create / dv_coro_resume /
        dv_scheduler_run / dv_coro_run_to_completion，R10-11b 引入），故**无需新建
        异步运行时**——这与此前 R116-A 砍线时「需全新事件循环」的判断已经不符（当时
        协程设施尚未就绪）。实测可行，故本轮转正。

        限制：只能在**模块层 / 同步段**调用。在协程内部调用等于嵌套驱动调度器，会破坏
        协程状态机，故显式拒收（与 Python `asyncio.run` 不能写在 async 函数内同口径）。
        """
        if self._in_coroutine:
            self._reject_unsupported_stmt('RunAsyncStmt(協程内)', stmt)
            return
        # 求值 X() → 协程句柄
        coro_dv, _ = self._gen_expression(stmt.call)
        coro_ptr = self._extract_ptr_from_dv(coro_dv)
        self.emit(f'call void @dv_coro_run_to_completion(ptr {coro_ptr})')

    def _gen_async_scope(self, scope):
        """生成异步作用域（结构化并发）
        
        伪代码:
        1. 为每个任务创建协程
        2. 将所有协程加入调度器
        3. 运行调度器直到所有任务完成
        4. 收集结果（如果有 result_vars）
        """
        tasks = scope.tasks or []
        num_tasks = len(tasks)
        
        if num_tasks == 0:
            return
        
        # 存储所有协程句柄
        coro_handles = []
        
        for i, task in enumerate(tasks):
            # 任务是一个表达式（通常是异步函数调用）
            # 计算表达式得到协程句柄
            coro_dv, _ = self._gen_expression(task)
            coro_ptr = self._extract_ptr_from_dv(coro_dv)
            coro_handles.append(coro_ptr)
        
        # 将所有协程加入调度器队列并运行
        # 简化：逐个调用 dv_coro_run_to_completion
        # 注意：这不是真正的并发，只是串行执行
        # 真正的并发需要调度器队列
        for i, coro_ptr in enumerate(coro_handles):
            self.emit(f'call void @dv_coro_run_to_completion(ptr {coro_ptr})')
        
        # 如果有 result_vars，收集结果
        result_vars = getattr(scope, 'result_vars', None) or []
        for i, var_name in enumerate(result_vars):
            if i >= len(coro_handles):
                break
            result_slot = self._new_dv_slot()
            # 调用 dv_coro_get_result 获取结果指针
            result_ptr = self.new_register()
            self.emit(f'{result_ptr} = call ptr @dv_coro_get_result(ptr {coro_handles[i]})')
            # 复制结果
            result_val = self.new_register()
            self.emit(f'{result_val} = load {LIGHTVALUE_STRUCT}, ptr {result_ptr}')
            # 存储到变量
            self.alloca_local(var_name)
            var_slot = self._local_vars.get(var_name)
            if var_slot:
                self.emit(f'store {LIGHTVALUE_STRUCT} {result_val}, ptr {var_slot}')

    def _gen_module_alias(self, module_name: str, seg_name: str, safe_name: str):
        """为段函数生成模块前缀别名，使其他模块可通过 @_seg_{模块名}_{函数名} 引用"""
        alias_name = self._safe_func_name(f'{module_name}_{seg_name}')
        if alias_name != safe_name:
            self.emit(f'@_seg_{alias_name} = alias void (ptr, ptr, i32, ptr), void (ptr, ptr, i32, ptr)* @_seg_{safe_name}')

    def _gen_typed_class_methods(self, class_name, cls_def):
        """生成类的所有方法"""
        methods = getattr(cls_def, 'methods', []) or []
        for method in methods:
            self._gen_typed_method(class_name, method)
        constructor = getattr(cls_def, 'constructor', None)
        if constructor is not None:
            self._gen_typed_constructor(class_name, constructor)

    def _is_async_method(self, method_def) -> bool:
        """R160-A（L-219 子缺陷②）：类内 `异步 段落` 方法判定。

        真源 = parser 类体 `异步 段落 名(…)` 分支写进 `modifiers` 的 `'异步'`
        （`src/parser_stmt.py` 类体循环 → `_parse_async_paragraph`，经 AstAdapter 的
        `_ModifiersMethodDefinition` 透传）；与 `_gen_typed_segment` 判异步段同一口径。
        修前原生腿的**方法**生成路径从不读 modifiers（只有段路径读），于是类内异步
        方法被当普通方法生成 —— 这是 L-219 子缺陷②的 IR 级根因。
        """
        mods = getattr(method_def, 'modifiers', None) or []
        return '异步' in mods or '异' in mods or 'async' in [str(m).lower() for m in mods]

    def _gen_async_method(self, class_name, method_def, method_type):
        """R160-A（L-219 子缺陷②）：类内 `异步 段落` 方法 → 协程状态机 + 包装方法。

        修前行为（实测）：`异步 段落 心跳循环(自)` 按普通方法生成，
        `创建任务(己.心跳循环())` 的实参立即求值 —— 心跳体在调用点**同步跑完**
        （其内部 `当 己.运行` 是死循环），`运转` 的领任务主循环永不可达：
        原生分布式 worker 实测「注册 1 / 心跳 7 / **领任务 0** / 进程僵死」。
        方法内 `等待`/`睡眠` 也拿不到协程帧，挂起语义整体退化为同步调用。

        修法（最小侵入，与模块级 `_gen_async_segment` 同构，只多一步 self 绑定）：
          · ① `_coro_<类>_<方法>(ptr %result, ptr %coro, ptr %args, i32 %num_args)`
               —— Duff's device 状态机。实参布局 = [接收者, 用户形参...]：
               `己` 与源码里的接收者占位符（`自`）共用同一 locals 槽（L-195 口径），
               用户形参落在 args[1..]。
          · ② `_method_<类>_<方法>(ptr %result, ptr %self, ptr %args, i32 %num_args)`
               —— 包装方法，**签名与注册点（`dv_register_method`）完全不变**，
               经 `dv_coro_create_bound` 建协程（接收者深拷贝进 args[0]），
               把句柄（LightValue type=100）写进 %result 返回给调用方。
        静态方法（无接收者）同构走 ①/②，只是 args 布局不含接收者、`己` 不存在。
        """
        params = list(getattr(method_def, 'parameters', []) or [])
        self_param_name = None
        user_params = list(params)
        if method_type != 'static' and params:
            p0 = params[0]
            p0名 = p0.name if hasattr(p0, 'name') else str(p0)
            if self._is_self_param_name(p0名):
                self_param_name = p0名
                user_params = list(params[1:])

        # 协程实参布局：[接收者, 用户形参...]（与 dv_coro_create_bound 严格一致）
        coro_params = []
        if method_type != 'static':
            if self_param_name is None:
                # 未显式声明接收者占位符：合成 `己` 承接 args[0]
                self_param_name = '己'
            coro_params.append((self_param_name, None))
        for p in user_params:
            coro_params.append((p.name if hasattr(p, 'name') else str(p), None))

        safe_cls = self._safe_func_name(class_name)
        safe_m = self._safe_func_name(method_def.name)
        coro_func_name = f'_coro_{safe_cls}_{safe_m}'
        method_safe_name = f'_method_{safe_cls}_{safe_m}'
        body = list(getattr(method_def, 'body', []) or [])

        prev_method_ptr = self._method_result_ptr
        prev_class = self._current_class
        prev_method_type = self._current_method_type
        prev_param_names = self._current_seg_param_names
        prev_module = self._current_module
        try:
            # ① 状态机：方法体内 `己.X` / `己.方法()` 的解析依赖
            #    _method_result_ptr + _current_class（与 _gen_typed_method 同口径）。
            self._current_class = class_name
            self._current_method_type = method_type
            self._method_result_ptr = '%result'
            param_names = {(p.name if hasattr(p, 'name') else str(p)) for p in params if p}
            param_names.add('己')
            self._current_seg_param_names = param_names
            as_async_gen = self._段是生成器(body)
            self._gen_coroutine_function(method_def.name, coro_params, body,
                                         coro_func_name, self_param_name,
                                         as_async_gen=as_async_gen)

            # ② 方法签名包装器（`@_method_*` 名字与签名不变 ⇒ 注册点零改动）
            self._current_func = f'{class_name}.{method_def.name}'
            self._current_func_params = {}
            self._local_vars.clear()
            self._instance_classes.clear()
            self._var_class_values.clear()
            self._var_func_return_class.clear()
            self._pending_allocas = []
            self._reg_counter = 0
            self._dv_ssa_to_slot.clear()
            self._temp_slot_index = 0
            self._temp_slot_pool = None
            self._temp_slot_pool_line = None
            self._seg_result_ptr = None
            self._in_coroutine = False
            self._coro_handle_ptr = None
            self._coro_self_slot = None
            # R161-A（L-228）：协程帧内「临时槽位」的持久化计数与 locals 基数。
            # 协程的临时槽由 `_new_dv_slot` 发射 `dv_coro_get_local` 落到 coro->locals
            # 持久数组（下标 = _coro_temp_slot_base + i）；wrapper 的 dv_coro_create 用
            # (locals 数 + 临时槽数) 作为 num_locals，使临时槽不越界。
            self._coro_temp_slot_index = 0
            self._coro_temp_slot_base = None
            self._coro_local_count = 0

            if method_type == 'static':
                self.emit(f'define void @{method_safe_name}(ptr %result, ptr %args, i32 %num_args) {{')
            else:
                self.emit(f'define void @{method_safe_name}(ptr %result, ptr %self, ptr %args, i32 %num_args) {{')
            self.emit('entry:')

            method_name = f'{class_name}.{method_def.name}'
            func_name_ptr = self.gen_string_constant(method_name)
            file_name_ptr = self.gen_string_constant("")
            self.emit(f'call void @dv_stack_push(ptr {func_name_ptr}, ptr {file_name_ptr}, i32 0)')

            # R161-A（L-228）：先清 _local_vars，避免与 _gen_coroutine_function 残留的变量
            # 计数叠加（后者已把 locals+params 写入，本处再 collect 会重复计数）。
            self._local_vars.clear()
            self._collect_vars_from_stmts(body)
            # num_locals = 体局部变量 + 协程形参（含接收者）+ 临时槽位。
            # 多算只多分配几个槽位（无害）；少算会让状态机里的 dv_coro_get_local 返回 NULL → 写空指针。
            num_locals = len(self._local_vars) + len(coro_params) + int(getattr(self, '_coro_temp_slot_count', 0) or 0)
            # R163-A（L-232）：类异步方法一般无自由变量；防御性同步计数（有则补齐帧槽）。
            num_locals += len(getattr(self, '_coro_free_vars', None) or [])

            self_recv = '%self' if method_type != 'static' else 'null'
            coro_handle = self.new_register()
            self.emit(f'{coro_handle} = call ptr @dv_coro_create_bound(ptr @{coro_func_name}, '
                      f'ptr {self_recv}, ptr %args, i32 %num_args, i32 {num_locals})')
            if as_async_gen:
                self.emit(f'call void @dv_agen_make(ptr %result, ptr {coro_handle})')
            else:
                self._store_coro_to_result(coro_handle, '%result')

            self.emit('call void @dv_stack_pop()')
            self.emit('ret void')
            self.emit('}')
            self.emit_blank()
        finally:
            self._method_result_ptr = prev_method_ptr
            self._current_class = prev_class
            self._current_method_type = prev_method_type
            self._current_seg_param_names = prev_param_names
            self._current_module = prev_module

    def _gen_generator_method(self, class_name, method_def, method_type):
        """T-0954：类内同步 `段落` 方法内的 `生成`（YieldStmt）→ 生成器状态机。

        与模块级 `_gen_generator_segment` 同构（同一套 `_gen_entry_symbolic` /
        `_gen_new_slot` / `dv_gen_*` 状态机），只多一步接收者绑定：
          ① `@_genf_<类>_<方法>(ptr %gen)` —— Duff's device 状态机；
          ② `@_method_<类>_<方法>` —— 包装方法，签名与 `dv_register_method`
             注册点**不变**（实例/类方法 (result, self, args, n)，静态 (result, args, n)），
             建生成器并把 [己, 用户形参...] 写进 `gen->slots`，返回 type=24 生成器值。
        槽位布局（状态机与包装方法严格一致）：实例/类方法 slot 0 = 己，随后用户
        形参；静态方法从 slot 0 起就是用户形参；其余局部变量按收集顺序排后面。
        实例方法把 `己` 深拷贝成独立缓冲并登记 caller_self，生成器真正结束时
        `dv_gen_self_writeback` 搬回调用方槽位（挂起时不搬，防恢复后 己 读空）。
        """
        params = list(getattr(method_def, 'parameters', []) or [])
        自身形参名 = None
        绑定参数 = list(params)
        if method_type != 'static' and params:
            _p0 = params[0]
            _p0名 = _p0.name if hasattr(_p0, 'name') else str(_p0)
            if self._is_self_param_name(_p0名):
                自身形参名 = _p0名
                绑定参数 = list(params[1:])

        body = list(getattr(method_def, 'body', []) or [])
        生成点数 = self._段内生成点(body, 计数=True)

        safe_cls = self._safe_func_name(class_name)
        safe_m = self._safe_func_name(method_def.name)
        gen_func_name = f'_genf_{safe_cls}_{safe_m}'
        method_safe_name = f'_method_{safe_cls}_{safe_m}'

        prev_method_ptr = self._method_result_ptr
        prev_class = self._current_class
        prev_method_type = self._current_method_type
        prev_param_names = self._current_seg_param_names
        prev_module = self._current_module
        prev_func = getattr(self, '_current_func', None)
        prev_func_params = self._current_func_params
        try:
            # ── ① 状态机函数 @_genf_<类>_<方法>(ptr %gen) ──────────────
            self._current_func = f'{class_name}.{method_def.name}'
            self._current_func_params = {}
            self._current_class = class_name
            self._current_method_type = method_type
            self._method_result_ptr = '%result'   # 方法上下文哨兵（生成器内不落 %result）
            self._current_seg_param_names = {
                (p.name if hasattr(p, 'name') else str(p)) for p in params if p} | {'己'}
            self._local_vars.clear()
            self._instance_classes.clear()
            self._var_class_values.clear()
            self._var_func_return_class.clear()
            self._pending_allocas = []
            self._reg_counter = 0
            self._dv_ssa_to_slot.clear()
            self._temp_slot_index = 0
            self._temp_slot_pool = None
            self._temp_slot_pool_line = None
            self._seg_result_ptr = None
            self._gen_yield_index = 0
            self._gen_slot_index = 0
            self._gen_entry_name_seq = 0
            self._gen_self_slot = None
            self._gen_scratch_index = 0

            self.emit(f'define void @{gen_func_name}(ptr %gen) {{')
            self.emit('entry:')
            state = self.new_register()
            self.emit(f'{state} = call i32 @dv_gen_state(ptr %gen)')
            self._gen_resume_labels = [
                self.new_label(f'gen_resume_{safe_cls}_{safe_m}_{i + 1}')
                for i in range(生成点数)]
            init_lab = self.new_label('gen_init')
            self._gen_entry_insert_idx = len(self._lines)
            if 生成点数:
                cases = ' '.join(f'i32 {i + 1}, label %{lab}'
                                 for i, lab in enumerate(self._gen_resume_labels))
                self.emit(f'switch i32 {state}, label %{init_lab} [ {cases} ]')
            else:
                self.emit(f'br label %{init_lab}')

            self._collect_vars_from_stmts(body)
            # 槽位顺序与包装方法严格一致：[己（非静态）, 用户形参..., 其余局部...]
            if method_type != 'static':
                self._local_vars['己'] = self._gen_new_slot()   # slot 0
                if 自身形参名 is not None:
                    self._local_vars[自身形参名] = self._local_vars['己']
                if method_type == 'instance':
                    self._gen_self_slot = self._local_vars['己']
            for param in 绑定参数:
                pname = param.name if hasattr(param, 'name') else str(param)
                self._local_vars[pname] = self._gen_new_slot()
            for vname in list(self._local_vars.keys()):
                if self._local_vars[vname] is None:
                    self._local_vars[vname] = self._gen_new_slot()

            self.emit(f'{init_lab}:')
            for stmt in body:
                self._gen_statement(stmt)

            done_lab = self.new_label('gen_done')
            if not self._当前块已终止():
                self.emit(f'br label %{done_lab}')
            self.emit(f'{done_lab}:')
            self._emit_gen_self_writeback()
            self.emit('call void @dv_gen_finish(ptr %gen)')
            self.emit('ret void')
            self.emit('}')
            self.emit_blank()

            槽位数 = max(self._gen_slot_index, 1)
            self._gen_entry_insert_idx = None
            self._gen_resume_labels = []
            self._gen_yield_index = 0
            self._gen_self_slot = None

            # ── ② 包装方法 @_method_<类>_<方法>（签名/注册点不变） ──────
            self._current_func = f'{class_name}.{method_def.name}'
            self._current_func_params = {}
            self._local_vars.clear()
            self._instance_classes.clear()
            self._var_class_values.clear()
            self._var_func_return_class.clear()
            self._pending_allocas = []
            self._reg_counter = 0
            self._dv_ssa_to_slot.clear()
            self._temp_slot_index = 0
            self._temp_slot_pool = None
            self._temp_slot_pool_line = None
            self._method_result_ptr = '%result'
            self._current_class = class_name
            self._current_method_type = method_type

            if method_type == 'static':
                self.emit(f'define void @{method_safe_name}(ptr %result, ptr %args, i32 %num_args) {{')
            else:
                self.emit(f'define void @{method_safe_name}(ptr %result, ptr %self, ptr %args, i32 %num_args) {{')
            self.emit('entry:')
            self._begin_temp_slot_pool()

            gen_ptr = self.new_register()
            self.emit(f'{gen_ptr} = call ptr @dv_gen_create(ptr @{gen_func_name}, i32 {槽位数})')

            if method_type != 'static':
                slot0 = self.new_register()
                self.emit(f'{slot0} = call ptr @dv_gen_slot(ptr {gen_ptr}, i32 0)')
                self_dv = self.new_register()
                self.emit(f'{self_dv} = load {LIGHTVALUE_STRUCT}, ptr %self')
                self.emit(f'store {LIGHTVALUE_STRUCT} {self_dv}, ptr {slot0}')
                if method_type == 'instance':
                    self.emit(f'call void @dv_obj_deepcopy_self(ptr {slot0})')
                    self.emit(f'call void @dv_gen_bind_self(ptr {gen_ptr}, ptr %self)')

            if 绑定参数:
                num_args_sext = self.new_register()
                self.emit(f'{num_args_sext} = sext i32 %num_args to i64')

            base_slot = 0 if method_type == 'static' else 1
            for i, param in enumerate(绑定参数):
                slot_idx = base_slot + i
                in_bounds = self.new_register()
                self.emit(f'{in_bounds} = icmp slt i64 {i}, {num_args_sext}')
                then_lab = self.new_label('gen_arg_ok')
                else_lab = self.new_label('gen_arg_default')
                end_lab = self.new_label('gen_arg_end')
                self.emit(f'br i1 {in_bounds}, label %{then_lab}, label %{else_lab}')

                self.emit(f'{then_lab}:')
                src = self.new_register()
                self.emit(f'{src} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr %args, i64 {i}')
                val = self.new_register()
                self.emit(f'{val} = load {LIGHTVALUE_STRUCT}, ptr {src}')
                dst = self.new_register()
                self.emit(f'{dst} = call ptr @dv_gen_slot(ptr {gen_ptr}, i32 {slot_idx})')
                self.emit(f'store {LIGHTVALUE_STRUCT} {val}, ptr {dst}')
                self.emit(f'br label %{end_lab}')

                self.emit(f'{else_lab}:')
                dst2 = self.new_register()
                self.emit(f'{dst2} = call ptr @dv_gen_slot(ptr {gen_ptr}, i32 {slot_idx})')
                default_val = getattr(param, 'default_value', None)
                if default_val is not None:
                    default_dv, _ = self._gen_expression(default_val)
                    self.emit(f'store {LIGHTVALUE_STRUCT} {default_dv}, ptr {dst2}')
                else:
                    self.emit(f'call void @dv_null(ptr {dst2})')
                self.emit(f'br label %{end_lab}')

                self.emit(f'{end_lab}:')

            self.emit(f'call void @dv_gen_make(ptr %result, ptr {gen_ptr})')
            self.emit('ret void')
            self._emit_temp_slot_pool()
            self.emit('}')
            self.emit_blank()
        finally:
            self._method_result_ptr = prev_method_ptr
            self._current_class = prev_class
            self._current_method_type = prev_method_type
            self._current_seg_param_names = prev_param_names
            self._current_module = prev_module
            self._current_func = prev_func
            self._current_func_params = prev_func_params

    def _gen_typed_method(self, class_name, method_def):
        """生成单个方法函数
        
        根据方法类型生成不同签名：
        - 实例方法: void @_method_xxx(ptr result, ptr self, ptr args, i32 num_args)
        - 类方法: void @_method_xxx(ptr result, ptr cls_val, ptr args, i32 num_args)
        - 静态方法: void @_method_xxx(ptr result, ptr args, i32 num_args)
        """
        method_type = self._get_method_type(method_def)
        # R160-A（L-219 子缺陷②）：类内 `异步 段落` 走协程状态机 + 包装方法；
        # 普通（同步）方法路径一字不动。
        if self._is_async_method(method_def):
            self._gen_async_method(class_name, method_def, method_type)
            return
        # T-0954：类内同步方法体里出现 `生成`（YieldStmt）→ 复用段落生成器状态机，
        # 编成「状态机 + 返回生成器 LightValue 的绑定方法」，签名与注册点不变。
        if self._段是生成器(getattr(method_def, 'body', []) or []):
            self._gen_generator_method(class_name, method_def, method_type)
            return
        self._current_func = f'{class_name}.{method_def.name}'
        self._current_func_params = {}
        self._local_vars.clear()
        # T-1036：方法形参写回元数据按方法重置，避免沿用上一个函数/段的状态
        self._seg_param_writeback = []
        self._seg_num_args_reg = None
        # R125-A2：类实例跟踪随函数/段重置，防跨段同名变量误判
        self._instance_classes.clear()
        self._var_class_values.clear()
        self._var_func_return_class.clear()
        self._pending_allocas = []
        self._reg_counter = 0
        self._dv_ssa_to_slot.clear()
        self._temp_slot_index = 0
        self._temp_slot_pool = None
        self._temp_slot_pool_line = None
        self._method_result_ptr = '%result'
        self._current_class = class_name
        self._current_method_type = method_type

        method_safe_name = f'_method_{self._safe_func_name(class_name)}_{self._safe_func_name(method_def.name)}'

        if method_type == 'static':
            self.emit(f'define void @{method_safe_name}(ptr %result, ptr %args, i32 %num_args) {{')
        else:
            self.emit(f'define void @{method_safe_name}(ptr %result, ptr %self, ptr %args, i32 %num_args) {{')
        self.emit('entry:')

        # 分配临时槽位池（必须在 entry 块内、分支出现前，避免动态 alloca 爆栈）
        self._begin_temp_slot_pool()

        params = getattr(method_def, 'parameters', []) or []

        # R141-A2（L-195）：实例/类方法的第一个形参 `自` 是**接收者占位符**，
        # 它不占用 %args 槽位——调用方只把显式实参装进 args，接收者由 %self 单独传
        # （@_method_xxx(ptr %result, ptr %self, ptr %args, i32 %num_args)）。
        # 修前把 `自` 当成 args[0] 绑定，导致用户形参整体错位一位：
        #   `段落 加(自, a, b, c)` 以 `实例.加(3,4,5)` 调用 → a=4 / b=5 / c=空。
        # 修法：绑定 args 时跳过接收者占位符，用户形参与 args 下标一一对齐。
        # 只在首参名确实是接收者约定名（`自`/`己`/self，与转译腿 _SELF_NAMES
        # 同口径）时跳过——若方法首参是普通形参（未声明 `自`），保持原语义不动，
        # 避免误伤既有用例。
        自身形参名 = None
        绑定参数 = list(params)
        if method_type != 'static' and params:
            _p0 = params[0]
            _p0名 = _p0.name if hasattr(_p0, 'name') else str(_p0)
            if self._is_self_param_name(_p0名):
                自身形参名 = _p0名
                绑定参数 = list(params[1:])

        # 生成函数调试信息（DISubprogram）
        if self._debug:
            method_name_dbg = f'{class_name}.{method_def.name}'
            params_dbg = [p.name if hasattr(p, 'name') else str(p) for p in 绑定参数]
            if method_type != 'static':
                params_dbg = ['己'] + params_dbg
            self._gen_debug_function(method_name_dbg, line=getattr(method_def, 'lineno', 1), param_names=params_dbg)

        # 栈追踪：方法入口压栈
        method_name = f'{class_name}.{method_def.name}'
        func_name_ptr = self.gen_string_constant(method_name)
        file_name_ptr = self.gen_string_constant("")
        self.emit(f'call void @dv_stack_push(ptr {func_name_ptr}, ptr {file_name_ptr}, i32 0)')

        # R140-A（L-182）：方法形参同样遮蔽同名模块级全局（与段落同口径）。
        # 接收者占位符也算形参（它遮蔽同名全局），故这里仍用完整 params。
        prev_param_names = self._current_seg_param_names
        self._current_seg_param_names = {
            (p.name if hasattr(p, 'name') else str(p)) for p in params if p}

        self._collect_vars_from_stmts(getattr(method_def, 'body', []) or [])
        
        # 添加己（self/cls）变量（仅实例方法和类方法有）
        if method_type != 'static':
            self._local_vars['己'] = None
        # 添加方法参数（接收者占位符稍后与 `己` 共用槽位，不单独开槽）
        for param in 绑定参数:
            pname = param.name if hasattr(param, 'name') else str(param)
            self._local_vars[pname] = None

        for vname in self._local_vars.keys():
            reg = self.new_register()
            self.emit(f'{reg} = alloca {LIGHTVALUE_STRUCT}')
            # R161-B（L-217）：具名槽必须**先清零**——本线的释放判定（dv_slot_release
            # / dv_slot_set 的 rel_old）会读 type/str，未初始化栈垃圾会被误判成
            # 「type=3 的字符串」而去 free 一个野指针（实测 0xC0000005）。
            self.emit(f'store {LIGHTVALUE_STRUCT} zeroinitializer, ptr {reg}')
            self._entry_block_slots.add(reg)   # R161-B：仅 entry 块槽可在出口安全释放
            self._local_vars[vname] = reg

        # 加载 self/cls 变量（仅实例方法和类方法有）
        if method_type != 'static':
            self_var_slot = self._local_vars.get('己')
            if self_var_slot is not None:
                self_dv = self.new_register()
                self.emit(f'{self_dv} = load {LIGHTVALUE_STRUCT}, ptr %self')
                self.emit(f'store {LIGHTVALUE_STRUCT} {self_dv}, ptr {self_var_slot}')
                # prologue 深拷贝：己 拥有独立对象缓冲，使 dv_class_set_member 的
                # free+realloc 不再波及调用方 %self（修复 UAF），详见 runtime_typed.c。
                self.emit(f'call void @dv_obj_deepcopy_self(ptr {self_var_slot})')
                # R141-A2（L-195）：`自` 与 `己` 共用同一槽位（同一个接收者），
                # 使 `自.X` 与 `己.X` 行为一致；不做第二次深拷贝。
                if 自身形参名 is not None:
                    self._local_vars[自身形参名] = self_var_slot

        if 绑定参数:
            num_args_sext = self.new_register()
            self.emit(f'{num_args_sext} = sext i32 %num_args to i64')

        for i, param in enumerate(绑定参数):
            pname = param.name if hasattr(param, 'name') else str(param)
            param_slot = self._local_vars.get(pname)
            if param_slot is not None:
                in_bounds = self.new_register()
                self.emit(f'{in_bounds} = icmp slt i64 {i}, {num_args_sext}')
                then_lab = self.new_label('param_valid')
                else_lab = self.new_label('param_invalid')
                end_lab = self.new_label('param_end')
                self.emit(f'br i1 {in_bounds}, label %{then_lab}, label %{else_lab}')
                self.emit(f'{then_lab}:')
                elem_ptr = self.new_register()
                self.emit(f'{elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr %args, i64 {i}')
                param_val = self.new_register()
                self.emit(f'{param_val} = load {LIGHTVALUE_STRUCT}, ptr {elem_ptr}')
                self._emit_param_bind(param_slot, param_val)
                self.emit(f'br label %{end_lab}')
                self.emit(f'{else_lab}:')
                null_slot = self._new_dv_slot()
                self.emit(f'call void @dv_null(ptr {null_slot})')
                null_val = self.new_register()
                self.emit(f'{null_val} = load {LIGHTVALUE_STRUCT}, ptr {null_slot}')
                self.emit(f'store {LIGHTVALUE_STRUCT} {null_val}, ptr {param_slot}')
                self.emit(f'br label %{end_lab}')
                self.emit(f'{end_lab}:')

        # T-1036：与普通段落 T7B 同口径，登记方法形参出口写回 %args[i]——
        # 方法形参此前没有写回，导致 `errs.追加(...)` 这类经形参的容器原地修改
        # 只改到形参壳（list_size/list_data 副本），调用方变量始终看不到，
        # 模式校验器的错误列表恒为空 → 校验全部误判通过。
        rebound = self._collect_rebound_names(getattr(method_def, 'body', []) or [])
        self._seg_param_writeback = []
        if 绑定参数:
            self._seg_num_args_reg = num_args_sext
            for i, param in enumerate(绑定参数):
                pname = param.name if hasattr(param, 'name') else str(param)
                if pname in rebound:
                    continue
                slot = self._local_vars.get(pname)
                if slot is not None:
                    self._seg_param_writeback.append((i, slot))

        for stmt in (getattr(method_def, 'body', []) or []):
            self._gen_statement(stmt)

        # 出口兜底：方法体不以 返回/跳出 收尾时，把 己 写回 %self 并补一条空结果返回。
        # 显式 返回 已在 _gen_typed_return 的各分支各自写回 己→%self，此处仅在“体末尾
        # 没有终止指令”的兜底路径写回，绝不会产生「终止指令之后的多余指令」非法 IR。
        if not self._ends_with_terminator(getattr(method_def, 'body', []) or []):
            if method_type != 'static':
                self_var_slot = self._local_vars.get('己')
                if self_var_slot is not None:
                    self_dv = self.new_register()
                    self.emit(f'{self_dv} = load {LIGHTVALUE_STRUCT}, ptr {self_var_slot}')
                    self.emit(f'store {LIGHTVALUE_STRUCT} {self_dv}, ptr %self')
            # T-1036：隐式结尾同样把形参写回 %args[i]（与普通段落同口径）
            self._emit_param_writeback()
            self.emit(f'call void @dv_null(ptr %result)')
            self._emit_epilogue_release()   # R161-B（L-217，V2 epilogue）
            self.emit('ret void')
        # 函数体发射完毕，用真实槽位用量回填池大小
        self._emit_temp_slot_pool()
        self.emit('}')
        self.emit_blank()
        self._method_result_ptr = None
        self._current_class = None
        self._current_method_type = None
        self._current_seg_param_names = prev_param_names
        self._seg_param_writeback = []
        self._seg_num_args_reg = None
        # 结束函数调试作用域
        self._end_debug_function()

    def _gen_typed_constructor(self, class_name, constructor_def):
        """生成构造函数
        构造函数名就是类名，方法名与类名相同
        """
        original_name = constructor_def.name
        constructor_def.name = class_name
        try:
            self._gen_typed_method(class_name, constructor_def)
        finally:
            constructor_def.name = original_name

    def _gen_typed_main(self):
        self._reg_counter = 0
        self._dv_ssa_to_slot.clear()
        self._temp_slot_index = 0
        self._local_vars.clear()
        # R140-A（L-182）：main 顶层不是段落上下文，形参名集合清空。
        self._current_seg_param_names = set()
        # R125-A2：main 顶层是新作用域，类实例跟踪一并重置
        self._instance_classes.clear()
        self._var_class_values.clear()
        self._var_func_return_class.clear()
        self._pending_allocas = []
        self.emit(f'define i32 @main(i32 %argc, ptr %argv) {{')
        self.emit('entry:')

        # 生成 main 函数调试信息（DISubprogram）
        if self._debug:
            self._gen_debug_function('main', line=1, param_names=['argc', 'argv'])

        self._begin_temp_slot_pool()

        self.emit('call void @dv_init_args(i32 %argc, ptr %argv)')
        self.emit('call void @__light_init()')

        # P0-2：补齐原生腿入口约定，与 src 后端对齐——src 以 `段落 主:` 作为程序入口，
        # 原生腿此前只认 主程序/主入口/main，导致 src 写法的测试文件在原生腿无法直接运行。
        main_names = {'主程序', '主入口', 'main', '主'}
        main_called = False

        # 检查顶层是否已经调用了主程序
        for stmt in self._module_statements:
            if isinstance(stmt, ast.ExpressionStatement):
                expr = stmt.expression
                if isinstance(expr, ast.FunctionCall):
                    call_name = None
                    if hasattr(expr, 'name'):
                        if hasattr(expr.name, 'name'):
                            call_name = expr.name.name
                        elif isinstance(expr.name, str):
                            call_name = expr.name
                    if call_name and call_name in main_names:
                        main_called = True
                        break

        # 如果顶层没有调用主程序，但定义了主程序段落，则调用它
        if not main_called:
            for name in main_names:
                # T9A：主程序段在当前模块上下文中查找
                if self._local_seg_key(name) in self._segments:
                    params = self._segments[self._local_seg_key(name)]
                    safe = self._safe_func_name(name, self._current_module)
                    num_params = len(params)
                    result_slot = self._new_dv_slot()
                    if num_params == 0:
                        self.emit(f'call void @_seg_{safe}(ptr {result_slot}, ptr null, i32 0, ptr null)')
                    else:
                        args_arr = self._new_dv_slot()
                        for i in range(num_params):
                            elem_ptr = self.new_register()
                            self.emit(f'{elem_ptr} = getelementptr inbounds {LIGHTVALUE_STRUCT}, ptr {args_arr}, i64 {i}')
                            arg_idx = self.new_register()
                            self.emit(f'{arg_idx} = add i32 1, {i}')
                            has_arg = self.new_register()
                            self.emit(f'{has_arg} = icmp slt i32 {arg_idx}, %argc')
                            arg_then = self.new_label('arg_then')
                            arg_else = self.new_label('arg_else')
                            arg_end = self.new_label('arg_end')
                            self.emit(f'br i1 {has_arg}, label %{arg_then}, label %{arg_else}')
                            self.emit(f'{arg_then}:')
                            argv_ptr = self.new_register()
                            self.emit(f'{argv_ptr} = getelementptr inbounds ptr, ptr %argv, i32 {arg_idx}')
                            arg_str = self.new_register()
                            self.emit(f'{arg_str} = load ptr, ptr {argv_ptr}')
                            arg_slot = self._new_dv_slot()
                            self.emit(f'call void @dv_str(ptr {arg_slot}, ptr {arg_str})')
                            arg_val = self.new_register()
                            self.emit(f'{arg_val} = load {LIGHTVALUE_STRUCT}, ptr {arg_slot}')
                            self.emit(f'store {LIGHTVALUE_STRUCT} {arg_val}, ptr {elem_ptr}')
                            self.emit(f'br label %{arg_end}')
                            self.emit(f'{arg_else}:')
                            null_slot = self._new_dv_slot()
                            self.emit(f'call void @dv_null(ptr {null_slot})')
                            null_val = self.new_register()
                            self.emit(f'{null_val} = load {LIGHTVALUE_STRUCT}, ptr {null_slot}')
                            self.emit(f'store {LIGHTVALUE_STRUCT} {null_val}, ptr {elem_ptr}')
                            self.emit(f'br label %{arg_end}')
                            self.emit(f'{arg_end}:')
                        self.emit(f'call void @_seg_{safe}(ptr {result_slot}, ptr {args_arr}, i32 {num_params}, ptr null)')
                    main_called = True
                    break

        self._emit_epilogue_release()   # R161-B（L-217，V2 epilogue）
        self.emit('ret i32 0')
        # 函数体发射完毕，用真实槽位用量回填池大小
        self._emit_temp_slot_pool()
        self.emit('}')
        self.emit_blank()
        # 结束 main 函数调试作用域
        self._end_debug_function()

    # ============================================================
    # 变量管理（存储/加载 LightValue）
    # ============================================================

    def get_var(self, name):
        """获取 LightValue（覆写父类）"""
        if name in self._current_func_params:
            return self._current_func_params[name]
        # R140-A（L-182）：形参遮蔽同名模块级全局——形参是局部绑定，必须先于全局
        # 查找命中（对齐 Python 语义）。此前 `_globals` 检查排在 `_local_vars` 之前，
        # 形参与全局同名时被静默穿透成全局（R128-F 实测：`节点网络.写JSON(路径, 字典)`
        # 段内 `序列化缩进(字典, 2)` 写出的是全局 `字典`）。只对「当前段/方法的形参」
        # 走这条旁路，普通局部变量与全局的次序保持不变（`全局 X` 语义不动）。
        if name in self._current_seg_param_names and name in self._local_vars:
            slot = self._local_vars[name]
            reg = self.new_register()
            self.emit(f'{reg} = load {LIGHTVALUE_STRUCT}, ptr {slot}')
            self._dv_ssa_to_slot[reg] = slot
            return reg
        if name in self._globals:
            safe = self._safe_var_name(name)
            reg = self.new_register()
            self.emit(f'{reg} = load {LIGHTVALUE_STRUCT}, {LIGHTVALUE_STRUCT}* @__var_{safe}')
            # R114-S2：把全局槽本身登记成这个 SSA 的槽位。
            # 少了这一条，`_store_dv` 会给它另开一个临时槽，于是 `字典设置` /
            # `列表追加` 这类**原地修改**容器的 builtin 改的是副本，写不回全局
            # ——表现是「`全局` 声明了、编译也过了，但容器一直是空的」。
            # 容器类变量全靠这条链，别把它当成可选优化删掉。
            self._dv_ssa_to_slot[reg] = f'@__var_{safe}'
            return reg
        if name in self._local_vars:
            slot = self._local_vars[name]
            reg = self.new_register()
            self.emit(f'{reg} = load {LIGHTVALUE_STRUCT}, ptr {slot}')
            self._dv_ssa_to_slot[reg] = slot
            return reg
        return None

    def _emit_slot_assign(self, dst_slot: str, value_reg: str, dst_is_param: bool = False):
        """R161-B（L-217，E1 逃逸点）：把值写进具名槽位，并确立**一槽一所有权**。

        两个正交开关（与运行时 `dv_slot_set` 同口径）：
        - 是否可 move：来源是本帧刚产出的临时槽（rvalue）⇒ move（零拷贝提升为
          OWNED）；来源是别的具名槽/形参/全局（lvalue）⇒ copy（私有副本）。
        - 是否先释放目标旧值：**形参槽不能释放**——它的初值是调用方实参的浅拷
          （可能正是调用方具名槽的 OWNED 缓冲），释放会把调用方变量弄悬空。
        """
        src_slot = self._store_dv(value_reg)
        movable = self._slot_is_local_temp(src_slot)
        if dst_is_param:
            fn = 'dv_take' if movable else 'dv_take_copy'
        else:
            fn = 'dv_move' if movable else 'dv_copy_own'
        self.emit(f'call void @{fn}(ptr {dst_slot}, ptr {src_slot})')
        if movable:
            self._stmt_mark_escaped(src_slot)

    def set_var(self, name, value_reg):
        """设置变量（覆写父类）"""
        # R140-A（L-182）：形参写回也走局部槽，与 get_var 的形参优先口径一致
        # （形参与全局同名时不得把值写进全局）。
        is_param = name in self._current_seg_param_names and name in self._local_vars
        if is_param:
            slot = self._local_vars[name]
            if self._l217_active and value_reg:
                self._emit_slot_assign(slot, value_reg, dst_is_param=True)
            else:
                self.emit(f'store {LIGHTVALUE_STRUCT} {value_reg}, ptr {slot}')
            return
        if name in self._globals:
            safe = self._safe_var_name(name)
            if self._l217_active and value_reg:
                self._emit_slot_assign(f'@__var_{safe}', value_reg)
            else:
                self.emit(f'store {LIGHTVALUE_STRUCT} {value_reg}, {LIGHTVALUE_STRUCT}* @__var_{safe}')
        elif name in self._local_vars:
            slot = self._local_vars[name]
            if self._l217_active and value_reg:
                self._emit_slot_assign(slot, value_reg)
            else:
                self.emit(f'store {LIGHTVALUE_STRUCT} {value_reg}, ptr {slot}')
        elif name in self._current_func_params:
            self._current_func_params[name] = value_reg

    # ============================================================
    # finalize - 生成全局声明（使用 LightValue 结构体）
    # ============================================================

    def finalize(self) -> str:
        """生成最终 IR（覆写父类）"""
        # R161-B（L-217 步①丙）：发射 IMMORTAL 字面量常量池 + 边界全局
        # （恒定发射：无字面量时也发 1 字节占位 + size=0，供运行时区间判定）。
        self._emit_immortal_pool()
        # R12C（R11A-08）：发射本批按需的字符串辅助函数（此 finalize 为
        # 类内后定义者，实际生效；422 行的同名方法被本方法覆盖）
        self._emit_r12c_string_helpers()
        lines = []
        for s in self._string_decls:
            lines.append(s)
        if self._string_decls:
            lines.append('')
        for f in sorted(self._func_decls):
            lines.append(f)
        lines.append('')
        for name in self._globals:
            safe = self._safe_var_name(name)
            lines.append(f'@__var_{safe} = global {LIGHTVALUE_STRUCT} zeroinitializer')
        if self._globals:
            lines.append('')
        lines.extend(self._lines)
        # 追加 DWARF 调试元数据（必须出现在 IR 末尾）
        if self._debug and self._debug_metadata_lines:
            lines.append('')
            lines.extend(self._debug_metadata_lines)
        return '\n'.join(lines)