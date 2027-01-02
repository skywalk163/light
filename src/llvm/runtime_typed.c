/*
 * 光明 (Light) 运行时库 - 类型版 (v3)
 * 
 * 基于 LightValue 结构体，所有值携带类型标记。
 * 算术运算直接在原生类型上操作，避免 atoi/itoa 转换。
 * 
 * 类型系统：
 *   0 = NULL, 1 = INT, 2 = FLOAT, 3 = STRING, 4 = LIST, 5 = BOOL
 * 
 * 所有 LightValue 参数通过指针传递，避免 C/LLVM 结构体布局 ABI 不兼容。
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <time.h>
#include <math.h>
#include <sys/stat.h>
#ifndef _WIN32
#include <pwd.h>
#include <grp.h>
#endif
#include <ctype.h>
#include <errno.h>

/* ADR-1B（T-1851）：运行时 ABI 标签。
 * 随包 manifest.runtime_abi_tag 记录同一常量，编译/启动前校验，
 * 不匹配即报错退出（D9-6），不静默混用不同 ABI 的预编译运行时库。 */
#ifndef LIGHT_RUNTIME_ABI_TAG
#define LIGHT_RUNTIME_ABI_TAG "light-runtime-typed-abi-v1"
#endif

const char* dv_runtime_abi_tag(void) {
    return LIGHT_RUNTIME_ABI_TAG;
}

#ifdef _WIN32
/* WSAPoll 与 Schannel 需要 Vista+ 的 SDK 表面；必须在 winsock2.h 之前定死 */
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
/* winsock2.h must be included BEFORE windows.h to avoid redefinition */
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <io.h>
/* R150-A：文件建议锁需要 _open + _O_RDWR/_O_CREAT（MSVC 在 <fcntl.h> 里声明，
   <io.h> 不带出 _O_* 常量，缺这行 Windows 上是 use of undeclared identifier）。 */
#include <fcntl.h>
#include <direct.h>
/* T-1034：_getpid() 在 <process.h> 声明（末尾 D1 段也有一个 include，但本文件
   的 dv_getpid 定义在那里之前，必须在此提前带入声明）。 */
#include <process.h>
/* T-0249：CommandLineToArgvW 在 shellapi.h，且要链 shell32（见 get_link_libs） */
#include <shellapi.h>
#pragma comment(lib, "ws2_32.lib")
#pragma comment(lib, "shell32.lib")
/* T-0251 / T6A-11：链接期栈尺寸声明。
 *
 * 为什么由**运行时库**下这条 /STACK 指令，而不是改 compiler.py 的 link_args：
 * re.light 的回溯 VM（stdlib/re.light `re_内部_跑`）是**真递归**——多选分支、
 * `{n}` 重复体、嵌套 `循支` 每层回溯都要吃一帧（O0 下 `_seg_fN` 帧里还有
 * 一整套 LightValue 临时槽）。Windows 的 PE 默认栈只有 **1MB**（Linux/FreeBSD
 * 默认 8MB，所以本机/CI-POSIX 上不重现），20 次验证调用 / 长 IPv6 模式深度
 * 回溯就吃穿它，进程直接 `0xC00000FD`（STATUS_STACK_OVERFLOW）而不是返回错误
 * ——这正是 known_issues 里 T6A-11 那条「Windows ×4 进程级崩溃」的真身，
 * 与 T9B 修掉的**堆**损坏（0xC0000374）是两件事。
 *
 * 一处 8MB 让 Windows 与 POSIX 的默认栈口径对齐；DLL/EXE 谁带这条谁生效，
 * 三个链接点（compile_light_typed / compile_light_project / c_backend）都链
 * 本运行时，所以不必逐点改命令行。MSVC-lld 与 clang 的 COFF 链接器都认
 * `/STACK` 这条 `.drectve` 指令（llvm-readobj --coff-directives 可验）。
 */
#pragma comment(linker, "/STACK:8388608")
#define F_OK 0
#define access _access
/* MSVC 头文件不提供 POSIX 的 ssize_t（socket 段落用 send/recv 返回值）。
   用 intptr_t 定义，与 64 位 POSIX 的 ssize_t 同宽。 */
#ifndef _SSIZE_T_DEFINED
typedef intptr_t ssize_t;
#define _SSIZE_T_DEFINED
#endif
#else
#include <unistd.h>
/* R149-A：磁盘用量原语 dv_fs_statvfs 需要 statvfs()（Linux/glibc 与 FreeBSD/clang 均在此头）；
   缺失会在 FreeBSD 上 undeclared identifier，整条 clang 腿全崩。 */
#include <sys/statvfs.h>
/* R150-A：文件建议锁 dv_fs_lock/dv_fs_unlock 需要 flock() 与 LOCK_EX/SH/NB/UN 常量。
   glibc 的 <fcntl.h> 不一定带出它们，`sys/file.h` 在 Linux 与 FreeBSD/clang 上都在；
   缺这行会在 FreeBSD 上 undeclared identifier，整条 clang 腿全崩。 */
#include <sys/file.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <arpa/inet.h>
#include <sys/select.h>
#include <netdb.h>
/* SO_RCVTIMEO 的 timeval 在 POSIX 走 struct timeval（<sys/time.h>）；
   glibc 会经别的头间接带出，FreeBSD/clang 不会，缺这行在 FreeBSD 上是
   undeclared identifier，整条 clang 腿全崩。 */
#include <sys/time.h>
/* dv_socket_set_nonblocking 用 fcntl/F_GETFL/F_SETFL/O_NONBLOCK。
   glibc 会经别的头间接带出来，FreeBSD/clang 不会，缺这行在 FreeBSD 上是
   4 个 error（use of undeclared identifier），整条 clang 腿全崩。 */
#include <fcntl.h>
/* R151-D1：线程原语需要 pthread_create / pthread_join / pthread_t。
   Windows 走 <process.h> 的 _beginthreadex（见 D1 段内 #include <process.h>）。 */
#include <pthread.h>
#endif

/* T-1126：socket 超时状态清理（定义在 T-0955 socket 对象段；文件关闭分派处亦调用）。 */
static void dv_sock_timeout_clear(int fd);

/* ================================================================
 * 类型定义
 * ================================================================ */

typedef struct LightValue LightValue;
/* DuanValue is an alias for LightValue (legacy interface system) */
typedef LightValue DuanValue;
/* DuanMethodFunc: function pointer type for interface method dispatch */
typedef void (*DuanMethodFunc)(DuanValue* result, DuanValue* obj,
                               DuanValue* args, int num_args);
struct LightValue {
    int type;          /* 0=NULL 1=INT 2=FLOAT 3=STR 4=LIST 5=BOOL 6=OBJ 7=DICT 8=REF */
    int64_t i64;       /* INT */
    double f64;        /* FLOAT */
    char* str;         /* STR / REF (type=8 时存储 LightValue* 指针) */
    int boolean;       /* BOOL */
    /* LIST 类型专用字段 (type=4) */
    int list_size;     /* 当前元素数量 */
    int list_capacity; /* 分配的数组容量 */
    struct LightValue** list_data; /* 元素数组指针 */
    /* DICT 类型专用字段 (type=7) - 复用 list_data/list_size/list_capacity
       list_data 存储键值对: [key1, val1, key2, val2, ...]
       list_size = 键值对数量
       list_capacity = 已分配容量（对数，list_data 有 2*list_capacity 个槽位） */
};

/* type=8 REF: 引用类型，str 字段存储被引用的 LightValue* 指针
   用于 dv_dict_get 返回对字典内部值的引用，使原地修改（如列表追加）能传播回字典 */

/* 元组类型标记（type=23）：不可变序列，复用 list_data/list_size/list_capacity */
#define LV_TYPE_TUPLE 23

/* 函数值类型标记（type=25）：一等函数值（R118-A）。
 * 持有段/函数的入口指针与可选的环境（str 字段存 DvClosure*，见下方结构体）。
 * R129-E 起引入 DvClosure 承载捕获环境 env：普通段函数 env=NULL（向后兼容），
 * R130 才真正在 codegen 侧补捕获逻辑并透传 env。 */
#define LV_TYPE_FUNCTION 25

/* R161-D（E-7 业主裁定选项乙）：十进制高精度类型（type=26）。
 * 值以归一化十进制文本承载，str 指向一块 malloc 缓冲（如 "-123.45"）。
 * 与 STR(3) 在 repr / clone / free / 拼接 / 只读解引用 各中枢等价处理，
 * 但算术走纯十进制字符串运算，不经过二进制 double（0.1+0.2=="0.3"）。 */
#define LV_TYPE_DECIMAL 26

/* T-0609：字节串一等类型（type=27）。
 * 表示：str 指向一块带头缓冲（DV_HDR_SIZE + n + 1，尾部恒有 '\0'，便于复用
 * 只读 C 串路径），**权威长度**在 i64（字节数）——内嵌 NUL 不会被截断。
 * 生命周期与 STR(3) 完全同构（ARENA 临时值 / OWNED 逃逸副本，见 L-217 各闸门）：
 * dv_own / dv_slot_release / dv_slot_set / dv_ret_finalize / dv_temp_release /
 * dv_free / dv_clone 都按「字符串类」对待，只有 dv_owned_dup 需要按长度复制。
 * list_* 字段恒清零（本类型不用容器字段）。 */
#define LV_TYPE_BYTES 27
/* T-0956：一等类值（可调用对象）。str 指向内部驻留的类名字符串（不参与所有权
 * 释放/复制，等同标量）；变量/参数/容器可携带，dv_call_value 见 28 则执行类构造。 */
#define LV_TYPE_CLASS 28

/* R129-E：DvClosure 闭包地基（不改 LightValue 布局）。
 * LV_TYPE_FUNCTION 的 str 字段语义扩展为指向 DvClosure*：
 *   - fn_ptr：段入口指针（与 @_seg_<safe>(ptr result, ptr args_arr, i32 num_args) 同签名）
 *   - env：外层作用域捕获环境（R129-E 仅存着、调用时不透传；R130 才真正使用）
 * env==NULL 表示普通段函数（无捕获），行为与 E 线之前完全一致（向后兼容）。
 * 内存布局说明：LightValue.str 仍是 char*，类型大小不变，仅语义改为指向 DvClosure。 */
typedef struct {
    void* fn_ptr;          /* 段入口函数指针 */
    LightValue* env;       /* 捕获环境；NULL = 无捕获的普通段函数 */
} DvClosure;

/* 段函数指针类型：与 @_seg_<safe>(ptr result, ptr args_arr, i32 num_args, ptr env) 同签名。
 * R130-A：新增第 4 参 env（捕获环境）；普通顶层段 env==NULL，向后兼容。 */
typedef void (*DvSegFunc)(LightValue*, LightValue*, int, LightValue*);

/* R130-A：env 数组布局 = [元素0: 长度N(i64), 元素1..N: 捕获值]（LightValue 数组）。
 * 值捕获为**结构体浅拷贝**：每个元素是外层局部变量 LightValue 的副本，其堆负载
 * （字符串缓冲、list/dict 内部数组）仍归原作用域所有。因此释放/深拷贝只管理数组
 * 本身，**不递归 dv_free 各元素**——否则与捕获源的双 free 与逃逸悬垂风险无法消除。
 * 数组指针独立所有权：两个函数值（dv_clone 后）各自持有独立 env 数组，互不共享。 */
static void dv_closure_env_free(LightValue* env) {
    free(env);
}

static LightValue* dv_closure_env_clone(const LightValue* env) {
    if (!env) return NULL;
    long n = env[0].i64;           /* 元素 0 存长度 N */
    if (n < 0) return NULL;
    size_t count = (size_t)n + 1;
    LightValue* dst = (LightValue*)malloc(count * sizeof(LightValue));
    if (!dst) return NULL;
    for (size_t i = 0; i < count; i++) {
        dst[i] = env[i];           /* 浅拷贝：结构体副本，堆负载共享（值捕获语义） */
    }
    return dst;
}

/* ================================================================
 * 前向声明（避免隐式函数声明）
 * ================================================================ */

void dv_clone(LightValue* result, LightValue* v);
void dv_class_get_member(LightValue* result, LightValue* obj, const char* field_name);
/* L-203：属性访问运行时分派——dict→dv_dict_get，其余→dv_class_get_member */
void dv_property_get(LightValue* result, LightValue* obj, const char* field_name);
void dv_value_to_string(LightValue* result, LightValue* v);
int dv_is_object(LightValue* v);
/* 接口系统前向声明（Level 7） */
int dv_register_interface(const char* name);
int dv_register_interface_method(const char* interface_name, const char* method_name, const char* signature);
int dv_register_class_implements(const char* class_name, const char* interface_name);
int dv_class_implements_interface(const char* class_name, const char* interface_name);
int dv_call_interface_method(DuanValue* result, DuanValue* obj,
                              const char* interface_name, const char* method_name,
                              DuanValue* args, int num_args);
/* R151-D1：一等函数值调用（LV_TYPE_FUNCTION → DvClosure.fn_ptr）。
   线程体（D1 线程原语 / 目录监控回调）在独立线程里直接调它，而定义在文件后段
   （约 9700 行），必须前置声明，否则 ISO C99 报“隐式函数声明”。 */
void dv_call_value(LightValue* result, LightValue* fv, LightValue* args, int num_args);

/* ================================================================
 * 内部工具
 * ================================================================ */

/* T-0972 后续：poller 句柄注册表。
 * 原生腿的 selector 是 type=8（str 存 LightPoller*），与容器 REF（str 存
 * LightValue*）共用类型码。为让 selector 能存进类字段/容器并跨成员读写还原，
 * 这里给每个 LightPoller 分配稳定编号：自描述编码用 P<id>:，解码时查回指针；
 * dv_deref 也必须识别 poller 句柄，绝不能把 LightPoller* 当 LightValue* 解引用。 */
#define DV_POLLER_HANDLE_MAX 4096
static void* g_poller_handles[DV_POLLER_HANDLE_MAX];

static int dv_poller_handle_register(void* p) {
    if (!p) return 0;
    for (int i = 1; i < DV_POLLER_HANDLE_MAX; i++) {
        if (g_poller_handles[i] == p) return i;
    }
    for (int i = 1; i < DV_POLLER_HANDLE_MAX; i++) {
        if (!g_poller_handles[i]) { g_poller_handles[i] = p; return i; }
    }
    return 0;
}

static void dv_poller_handle_unregister(void* p) {
    if (!p) return;
    for (int i = 1; i < DV_POLLER_HANDLE_MAX; i++) {
        if (g_poller_handles[i] == p) { g_poller_handles[i] = NULL; return; }
    }
}

static void* dv_poller_handle_lookup(int id) {
    if (id <= 0 || id >= DV_POLLER_HANDLE_MAX) return NULL;
    return g_poller_handles[id];
}

static int dv_poller_handle_index(const void* p) {
    if (!p) return 0;
    for (int i = 1; i < DV_POLLER_HANDLE_MAX; i++) {
        if (g_poller_handles[i] == p) return i;
    }
    return 0;
}

static int dv_poller_is_handle_ptr(const void* p) {
    return dv_poller_handle_index(p) > 0;
}

/* 跟随 REF 链，返回实际值指针（用于原地修改操作） */
static LightValue* dv_deref(LightValue* v) {
    while (v && v->type == 8 && v->str) {
        if (dv_poller_is_handle_ptr(v->str)) break;  /* poller 句柄不是 REF */
        v = (LightValue*)v->str;
    }
    return v;
}

/* 从可能为 REF（如 连接["选择器"] 字典取值返回的 REF）的 LightValue 里解析
 * poller 句柄指针。codegen 的 selector/poller 方法调用不能直接拿 str 字段——
 * 那是 REF 目标 LightValue* 而非 LightPoller*，强转会在运行时写坏堆。 */
void* dv_poller_resolve_ptr(LightValue* v) {
    v = dv_deref(v);
    if (!v || v->type != 8 || !v->str) return NULL;
    return (void*)v->str;
}

/* 前置声明：dv_strdup 在 R161-B 起统一走「带头」的 OWNED 分配（见下），
 * 实现挪到 L-217 段内（需要 DvBufHdr 定义）。 */
static char* dv_strdup(const char* s);

/* T-0609：bytes 值构造（定义在「字符串操作」段内；dv_add_default 需前置声明）。 */
static void dv_bytes_assign(LightValue* result, const char* data, int64_t n);

/* ================================================================
 * R161-B（L-217）运行时值所有权：字面量常量区 + 语句级临时缓冲表
 * ================================================================
 *
 * 设计出处：`_R160_L217_运行时值所有权设计.md` §六（三态所有权）/
 * §6.3（语句边界 mark/reset）/§6.4（协程 suspend 规则）/§八（catch 入口）。
 *
 * 三态（**不新增 LightValue 字段、不改结构体布局**，靠缓冲头 + 指针区间判定）：
 *   - IMMORTAL：codegen 把所有字符串字面量汇集为模块级全局 `@dv_immortal_pool`
 *     （`@dv_immortal_size` 给字节数）。字面量求值**零分配**，永不释放。
 *     判定 = 指针落在 [pool, pool+size) 区间内（只做整数比较，不读内存，零风险）。
 *   - ARENA（临时）：运行时字符串生产函数（拼接 / repr / substr / 解码 / JSON /
 *     只读内置解引用…）用 `dv_tmp_alloc/dv_tmp_strdup` 分配，挂在 thread-local
 *     **临时缓冲表**上。语句出口 `dv_reset(mark)` 整链回收（不是逐块 free）。
 *   - OWNED：临时值逃逸到具名槽 / 全局 / 协程帧 / 生成器槽时，经 `dv_own` 从
 *     临时表**摘链并改 tag**（零拷贝提升），此后由该结构自己的释放点负责
 *     （`dv_slot_release` / 语句末槽位清扫 `dv_temp_release`）。
 *
 * 缓冲头（仅 ARENA/OWNED 有；普通 `dv_strdup` / OBJ 缓冲**没有**，走 `free` 兜底）：
 *   struct { prev; next; magic(u64); tag(u32); pad }  32 字节，str 指向头之后。
 *   magic 命中才认；未命中一律按旧行为 `free()`——**未迁移路径最坏是泄漏，
 *   不会误释放**（这是本机制的失败安全边界）。
 *
 * feature flag（反跑用，见交付报告 §反跑矩阵）：
 *   DV_L217=0          → 关掉「乙」（arena/逃逸/清扫全回旧路径：全部普通 malloc）
 *   DV_L217_IMMORTAL=0 → 关掉「丙」（字面量恢复 dv_strdup 老行为）
 *
 * 线程：临时表必须 thread-local（`dv_thread_spawn` 在独立线程跑段函数）。
 * ================================================================ */

#define DV_L217_MAGIC 0x4C32313744564248ULL  /* "L217DVBH" */
#define DV_TAG_ARENA  2u
#define DV_TAG_OWNED  3u

typedef struct DvBufHdr {
    unsigned long long magic;
    unsigned int tag;
    unsigned int pad_;
    size_t idx;              /* 在 thread-local 临时表里的下标（释放时置空该格） */
} DvBufHdr;

#define DV_HDR_SIZE ((size_t)sizeof(DvBufHdr))

#ifdef _WIN32
#define DV_THREAD_LOCAL __declspec(thread)
#else
#define DV_THREAD_LOCAL __thread
#endif

/* 临时表 = thread-local 指针数组（栈语义）。**为什么不用侵入式链表**：逃逸提升会
 * 把链上任意一个节点改成 OWNED，若从链中摘除，语句入口记下的 mark 节点可能就此
 * 消失，dv_reset 会走不到边界而把整条链（含调用方仍在用的缓冲）全 free 掉——这是
 * 实测踩到过的结构性坑。改成「下标向量」后：mark = 当时的数组长度（整数），提升
 * 只改 tag 不动数组，复位就是截断长度，边界永远成立。 */
static DV_THREAD_LOCAL DvBufHdr** g_dv_tmp_ptrs = NULL;
static DV_THREAD_LOCAL size_t g_dv_tmp_len = 0;
static DV_THREAD_LOCAL size_t g_dv_tmp_cap = 0;
static DV_THREAD_LOCAL int g_dv_l217 = -1;
static DV_THREAD_LOCAL int g_dv_l217_immortal = -1;

int dv_l217_enabled(void) {
    if (g_dv_l217 < 0) {
        const char* e = getenv("DV_L217");
        g_dv_l217 = (e && e[0] == '0') ? 0 : 1;
    }
    return g_dv_l217;
}

int dv_l217_immortal_enabled(void) {
    if (g_dv_l217_immortal < 0) {
        const char* e = getenv("DV_L217_IMMORTAL");
        g_dv_l217_immortal = (e && e[0] == '0') ? 0 : 1;
    }
    return g_dv_l217_immortal;
}

/* IMMORTAL 常量区边界：**由 codegen 在首次字面量求值时当场登记**（不引 extern 全局）。
 * 为什么不用 extern：C 层单测（tests/test_llvm_c_runtime.c）会独立链接 runtime_typed.c
 * 而不带任何 codegen 产物，任何 extern 数据都会变成 undefined symbol 直接编译失败。
 * 登记时机天然安全：任何 IMMORTAL 指针**必然**先经过 dv_str_immortal 才会存在。 */
static DV_THREAD_LOCAL const char* g_dv_immortal_lo = NULL;
static DV_THREAD_LOCAL const char* g_dv_immortal_hi = NULL;

static int dv_is_immortal_ptr(const char* s) {
    if (!g_dv_immortal_lo || !s) return 0;
    return s >= g_dv_immortal_lo && s < g_dv_immortal_hi;
}

static int dv_is_obj_str(const char* s) {
    return s && strncmp(s, "obj:", 4) == 0;
}

static DvBufHdr* dv_hdr_of(const char* s) {
    return (DvBufHdr*)(void*)((char*)s - DV_HDR_SIZE);
}

/* 指针是否**确实是**本机制分配的缓冲（magic 命中）。
 *
 * ⚠️ 顺序纪律：任何对 `v->str` 的判定都必须**先查 magic**，再谈 tag；绝不允许
 * 先做 `strncmp(s, "obj:", 4)` 之类的无界读——`v->str` 可能是：① 未初始化的
 * 槽位垃圾；② 已被 dv_reset 回收的悬挂指针。magic 检查只读固定的 8 字节。 */
static int dv_is_our_buf(const char* s, unsigned int* tag_out) {
    const DvBufHdr* h;
    if (!s) return 0;
    h = dv_hdr_of(s);
    if (h->magic != DV_L217_MAGIC) return 0;
    if (tag_out) *tag_out = h->tag;
    return 1;
}

static int dv_tmp_push(DvBufHdr* h) {
    if (g_dv_tmp_len == g_dv_tmp_cap) {
        size_t nc = g_dv_tmp_cap ? g_dv_tmp_cap * 2 : 256;
        DvBufHdr** np = (DvBufHdr**)realloc(g_dv_tmp_ptrs, nc * sizeof(DvBufHdr*));
        if (!np) return -1;
        g_dv_tmp_ptrs = np;
        g_dv_tmp_cap = nc;
    }
    h->idx = g_dv_tmp_len;
    g_dv_tmp_ptrs[g_dv_tmp_len++] = h;
    return 0;
}

/* 释放一个 OWNED 头并把临时表里对应的格子置空（避免复位时二次 free）。 */
static void dv_hdr_free(DvBufHdr* h) {
    h->magic = 0;
    if (h->idx != (size_t)-1 && h->idx < g_dv_tmp_len && g_dv_tmp_ptrs[h->idx] == h) {
        g_dv_tmp_ptrs[h->idx] = NULL;
    }
    h->idx = (size_t)-1;
    free(h);
}

/* 临时串分配（乙）：登记进临时表，语句出口 dv_reset 截断回收。
 *
 * 反跑（DV_L217=0）也**必须带头**（T-0598）：这条路径的缓冲会被内部拼接/字符串化
 * 等路径交给 dv_buf_free_raw / dv_buf_free，那两个函数靠读 `s - DV_HDR_SIZE` 的
 * magic 判定归属。若反跑态返回裸 malloc 指针，`s - 24` 就是越界读——在 macOS 上
 * 正好落在 malloc 区段的前置保护页 ⇒ 进程被 SIGBUS(-10) 打死（CI 的 P3' 反跑
 * 实测 rc=-10）。这里改成「一律带头、按 tag 决定归属」，反跑只是不登记进临时表
 * （dv_reset/槽位清扫本就整体关闭，斜率复原的漏点仍在），不再制造越界读。 */
char* dv_tmp_alloc(size_t n) {
    DvBufHdr* h;
    h = (DvBufHdr*)malloc(DV_HDR_SIZE + (n ? n : 1));
    if (!h) return (char*)malloc(n ? n : 1);   /* OOM 兜底：无头裸块，见下 */
    h->magic = DV_L217_MAGIC;
    h->pad_ = 0;
    h->idx = (size_t)-1;
    if (!dv_l217_enabled()) {
        /* 反跑：不登记、不参与 reset；tag=OWNED 让 dv_buf_free 仍按旧行为释放，
         * 与「裸 malloc + free」逐点等价（漏点仍是语句边界/槽位清扫被关掉）。 */
        h->tag = DV_TAG_OWNED;
        return (char*)(h + 1);
    }
    h->tag = DV_TAG_ARENA;
    if (dv_tmp_push(h) != 0) {
        /* 登记失败：降级成 OWNED 带头块（不 free 再裸 malloc，避免又出现无头指针） */
        h->tag = DV_TAG_OWNED;
        return (char*)(h + 1);
    }
    return (char*)(h + 1);
}

char* dv_tmp_strdup(const char* s) {
    if (!s) return NULL;
    size_t n = strlen(s) + 1;
    char* d = dv_tmp_alloc(n);
    if (d) memcpy(d, s, n);
    return d;
}

/* OWNED 私有副本（带头的普通堆块，**不进**临时表：它的释放点由持有它的具名槽/
 * 结构负责，不该被任何一次语句复位回收）。 */
static char* dv_owned_dup(const char* s) {
    DvBufHdr* h;
    size_t n;
    if (!s) return NULL;
    n = strlen(s) + 1;
    h = (DvBufHdr*)malloc(DV_HDR_SIZE + n);
    if (!h) return NULL;
    h->magic = DV_L217_MAGIC;
    h->tag = DV_TAG_OWNED;
    h->pad_ = 0;
    h->idx = (size_t)-1;
    memcpy((char*)(h + 1), s, n);
    return (char*)(h + 1);
}

/* OWNED 私有副本（按显式长度，T-0609）：bytes 缓冲可含内嵌 NUL，不能走 strlen。
 * 仍是带头、不进临时表的普通堆块，语义与 dv_owned_dup 完全一致。 */
static char* dv_owned_dup_n(const char* s, size_t n) {
    DvBufHdr* h;
    if (!s) return NULL;
    h = (DvBufHdr*)malloc(DV_HDR_SIZE + n + 1);
    if (!h) return NULL;
    h->magic = DV_L217_MAGIC;
    h->tag = DV_TAG_OWNED;
    h->pad_ = 0;
    h->idx = (size_t)-1;
    if (n) memcpy((char*)(h + 1), s, n);
    ((char*)(h + 1))[n] = '\0';
    return (char*)(h + 1);
}

/* OWNED 裸分配（带头、不进临时表、内容未初始化）：给需要自行填充缓冲的运行时
 * 内部路径用（如 OBJ 序列化串的 free+realloc）。**必须配 dv_buf_free_raw 释放**。 */
static char* dv_owned_alloc(size_t n) {
    DvBufHdr* h;
    if (n == 0) n = 1;
    h = (DvBufHdr*)malloc(DV_HDR_SIZE + n);
    if (!h) return NULL;
    h->magic = DV_L217_MAGIC;
    h->tag = DV_TAG_OWNED;
    h->pad_ = 0;
    h->idx = (size_t)-1;
    return (char*)(h + 1);
}

/* 释放任意运行时字符串缓冲（带头或不带头都安全）。OBJ 缓冲与内部临时缓冲
 * 的裸 free 必须走这里——否则带头缓冲会被按「数据指针」free，堆直接损坏。 */
static void dv_buf_free_raw(char* s) {
    DvBufHdr* h;
    if (!s) return;
    if (dv_is_immortal_ptr(s)) return;
    h = dv_hdr_of(s);
    if (h->magic == DV_L217_MAGIC) {
        dv_hdr_free(h);
        return;
    }
    free(s);
}

/* R161-B（L-217）：**所有**普通字符串分配统一走「带头」形态。
 *
 * 为什么必须统一（R161-B 实测踩到的真坑）：dv_is_our_buf 判定一个指针是不是本机制
 * 缓冲，靠读 `s - sizeof(DvBufHdr)` 处的 magic。若某个 strdup 产的缓冲**没有头**，
 * 那么 `s - 32` 落在别的 malloc 块里（甚至堆边界外）——读到随机值不等于 MAGIC 就
 * 侥幸安全，但**读这一下本身就是越界读**，在 FreeBSD/严格堆布局上直接 SIGSEGV
 * （实测 0.82：`客户端.请求` 路径 100% 段错误，本机 Windows 却不崩）。
 * 统一带头之后，`s - 32` 恒在合法块内，magic 恒可安全判定；
 * tag=OWNED ⇒ 由持有者 free（行为与旧 malloc 一致），不会再越界。 */
static char* dv_strdup(const char* s) {
    if (!s) return NULL;
    /* 反跑开关（DV_L217=0）用于「关掉乙后斜率应复原」，但**不能**因此退化成无头
     * 裸 malloc（T-0598）：那样 `s - DV_HDR_SIZE` 的 magic 探测就是越界读，在 macOS
     * 上会撞 malloc 区段前置保护页并收 SIGBUS(-10)（CI 的 P3' 反跑实测 rc=-10）。
     * 反跑照样带头、tag=OWNED；释放语义由 dv_slot_release / dv_temp_release /
     * dv_reset 的开关负责（它们整体早退 ⇒ 仍然泄漏、斜率仍复原），
     * dv_free / dv_buf_free 走 tag=OWNED 与旧 free 逐点等价。 */
    return dv_owned_dup(s);
}

/* dv_free 的 type-3 分支入口（见 dv_free 内注释）。 */
static void dv_buf_free(char* s) {
    DvBufHdr* h;
    if (!s) return;
    if (dv_is_immortal_ptr(s)) return;      /* 丙：常量区不释放 */
    h = dv_hdr_of(s);
    if (h->magic == DV_L217_MAGIC) {
        if (h->tag == DV_TAG_ARENA) return; /* 临时值：由 dv_reset 回收 */
        dv_hdr_free(h);
        return;
    }
    /* 无 magic：指针不是本机制分配的带头缓冲，八成已被释放（陈旧 OBJ/别名槽）。
     * 直接 free(s) 会把已释放/内部指针再交给堆 → 0xC0000374；宁可泄漏不误放。 */
    return;
}

/* 语句入口：记下当前临时表长度（整数句柄，可跨基本块传递、不怕中途提升）。 */
long long dv_mark(void) {
    return (long long)g_dv_tmp_len;
}

/* 语句出口：截断回语句入口长度。ARENA 缓冲整批回收；已提升为 OWNED 的**不释放**
 * （所有权已归某个具名槽/容器/返回值），只是从表里丢掉。 */
void dv_reset(long long mark) {
    size_t m, i;
    if (!dv_l217_enabled()) return;
    m = (size_t)mark;
    if (m > g_dv_tmp_len) return;
    for (i = g_dv_tmp_len; i-- > m; ) {
        DvBufHdr* h = g_dv_tmp_ptrs[i];
        g_dv_tmp_ptrs[i] = NULL;
        if (!h) continue;
        if (h->magic == DV_L217_MAGIC && h->tag == DV_TAG_ARENA) {
            h->magic = 0;
            h->idx = (size_t)-1;
            free(h);
        }
    }
    g_dv_tmp_len = m;
}

/* 逃逸提升（E1-E7）：临时值改为 OWNED —— 零拷贝，只改 tag（不动表，边界仍成立）。 */
void dv_own(LightValue* v) {
    DvBufHdr* h;
    if (!v || !v->str) return;
    if (v->type != 3 && v->type != LV_TYPE_DECIMAL && v->type != LV_TYPE_BYTES) return;
    if (v->type == 3 && dv_is_obj_str(v->str)) return;   /* OBJ 归既有协议，禁入本机制（必须先判；
                                                          bytes 首字节恰为 "obj:" 不算 OBJ） */
    if (dv_is_immortal_ptr(v->str)) return;  /* IMMORTAL 共享安全 */
    if (!dv_l217_enabled()) return;
    if (!dv_is_our_buf(v->str, NULL)) return;
    h = dv_hdr_of(v->str);
    if (h->tag == DV_TAG_ARENA) h->tag = DV_TAG_OWNED;
}

/* 槽位旧值释放：释放本槽位持有的**私有** OWNED 普通字符串。
 *
 * 安全性依据（R161-B 实测确立的不变量）：`dv_slot_set` 一律把具名槽的值**复制**
 * 成私有 OWNED，形参写回也走 `dv_copy_own` 复制 ⇒ **任一具名槽持有的 OWNED 串
 * 恰好只有它自己一个持有者**，在槽位出口/覆盖写前释放是安全的。
 *
 * 仍然不碰的四类（各自有明确归属）：
 *   - IMMORTAL：常量区，永不释放；
 *   - ARENA：归语句末 `dv_reset` 整批回收；
 *   - OBJ（"obj:" 前缀）：归既有 dv_obj_release_slot 协议（I4）；
 *   - 容器/函数/REF：非字符串路径，本函数直接跳过。
 * 机制外缓冲（无 magic 的裸 malloc，如未迁移路径产物）也跳过——宁可泄漏不可误放。 */
void dv_slot_release(LightValue* v) {
    unsigned int tag = 0;
    if (!v) return;
    if (v->type != 3 && v->type != LV_TYPE_DECIMAL && v->type != LV_TYPE_BYTES) return;
    if (!v->str) return;
    /* ⚠️ 顺序纪律（实测踩过）：**必须先判 OBJ**。OBJ 缓冲自 R161-B 起也由
     * dv_owned_alloc 分配（带 header），若先走 dv_is_our_buf 分支就会被当成普通
     * 字符串 free 掉，绕过 dv_obj_release_slot 的唯一所有权协议 ⇒ 后续
     * dv_class_set_member 的 free+realloc 撞上已释放块（0xC0000374）。
     * 实测症状：`导入 字节缓冲` 的程序在 __light_init 就崩。 */
    if (v->type == 3 && dv_is_obj_str(v->str)) return;  /* OBJ 归既有协议，本函数不碰（必须先判；
                                                        bytes(27) 的首字节恰为 "obj:" 也不算对象） */
    if (dv_is_immortal_ptr(v->str)) { v->str = NULL; v->type = 0; return; }
    if (!dv_l217_enabled()) { v->str = NULL; v->type = 0; return; }
    if (dv_is_our_buf(v->str, &tag)) {
        if (tag == DV_TAG_OWNED) dv_hdr_free(dv_hdr_of(v->str));
        v->str = NULL;
        v->type = 0;
        return;
    }
    v->str = NULL;
    v->type = 0;
}

/* 具名槽赋值的统一实现（E1 逃逸点）。两个正交开关：
 *   rel_old ：写入前是否释放目标槽旧值。**形参槽必须为 0**——形参入口的初值是
 *             调用方实参的浅拷（可能正是调用方具名槽的 OWNED 缓冲，见 T7B 写回
 *             协议），释放它会把调用方的变量弄悬空。
 *   copy_src：来源是否为「别人的槽」（具名变量/形参/全局）。是 ⇒ 同样复制。
 *
 * 实现统一为「**总是复制成私有 OWNED**」（实测订正，原设计想用 move 零拷贝）：
 * move 会让临时槽里的缓冲变成 OWNED、逃过语句末 reset，而本仓没有可靠单点释放者
 * （多槽/多帧共享）⇒ 永久泄漏（实测 P3' 20.9 MB/s）。改为复制后，源临时值留在
 * ARENA、随 reset 正常回收；具名槽拿到**私有**副本，可安全地在函数出口释放
 * （见 dv_slot_release 的「唯一所有权」标记）。 */
void dv_slot_set(LightValue* dst, LightValue* src, int rel_old, int copy_src) {
    (void)copy_src;
    if (!dst || !src || dst == src) return;
    if (!dv_l217_enabled()) { *dst = *src; return; }
    if (rel_old) {
        /* 别名保护（R162-B 实测确立）：src 与 dst 的旧值指向**同一块** OWNED 缓冲时，
         * 先释放旧值会让紧随其后的 `*dst = *src` 拿到悬挂指针，随后第 546 行
         * `dv_is_obj_str` 的 strncmp 就读已释放块（ASAN: heap-use-after-free in
         * strncmp ⇐ dv_slot_set:546 ⇐ dv_slot_release:519）。缓冲区仍由 src 一侧
         * 持有 / 按它自己的生命周期释放，故此处跳过释放即可，不泄漏。 */
        if (src->type == 3 && dst->type == 3 && src->str && src->str == dst->str) {
            rel_old = 0;
        } else {
            dv_slot_release(dst);
        }
    }
    *dst = *src;
    if ((dst->type != 3 && dst->type != LV_TYPE_DECIMAL && dst->type != LV_TYPE_BYTES) || !dst->str) return;
    if (dst->type == 3 && dv_is_obj_str(dst->str)) return;  /* I4：OBJ 走既有协议，浅拷（必须先判） */
    if (dst->type != LV_TYPE_BYTES && dv_is_immortal_ptr(dst->str)) return;  /* IMMORTAL 共享安全 */
    if (dst->type == LV_TYPE_BYTES) {
        /* T-0609：bytes 按显式长度复制（内嵌 NUL / 非 NUL 结尾都安全）。 */
        long long bn = dst->i64;
        if (bn < 0) bn = 0;
        dst->str = dv_owned_dup_n(dst->str, (size_t)bn);
        return;
    }
    if (!dv_is_our_buf(dst->str, NULL)) {
        dst->str = dv_owned_dup(dst->str);     /* 机制外缓冲：复制成私有 OWNED */
        return;
    }
    dst->str = dv_owned_dup(dst->str);         /* 私有副本（源留 ARENA 待 reset 回收） */
}

/* E1 具名槽赋值（move 语义）：src 是本帧刚产出的临时槽 ⇒ 所有权转移给 dst、
 * 目标旧值（私有 OWNED）先释放。src 槽位本身不清空——由 codegen 的语句逃逸
 * 记账保证它不被语句末清扫误释放。 */
void dv_move(LightValue* dst, LightValue* src) { dv_slot_set(dst, src, 1, 0); }

/* E1 具名槽赋值（copy 语义）：src 是别人的槽（具名变量 / 形参 / 全局）。 */
void dv_copy_own(LightValue* dst, LightValue* src) { dv_slot_set(dst, src, 1, 1); }

/* 形参槽写入（dst 初值是从调用方浅拷来的、可能被调用方持有的缓冲）：
 * 不释放旧值，只把新值变成私有 OWNED。 */
void dv_take(LightValue* dst, LightValue* src) { dv_slot_set(dst, src, 0, 0); }
void dv_take_copy(LightValue* dst, LightValue* src) { dv_slot_set(dst, src, 0, 1); }

/* E5 函数返回收口：把已经写进调用方 %result 的值变成调用方**私有**的 OWNED
 * （普通字符串才复制；OBJ 走 dv_obj_deepcopy_self、IMMORTAL 共享、容器浅拷）。
 * 少了这一步，返回具名槽的值会与被调方出口释放同指针 → 调用方悬空。 */
void dv_ret_finalize(LightValue* dst) {
    if (!dst || !dv_l217_enabled()) return;
    if (dst->type != 3 && dst->type != LV_TYPE_DECIMAL && dst->type != LV_TYPE_BYTES) return;
    if (!dst->str) return;
    if (dst->type == 3 && dv_is_obj_str(dst->str)) return;  /* OBJ 走 dv_obj_deepcopy_self（必须先判） */
    if (dst->type == LV_TYPE_BYTES) {
        long long bn = dst->i64;
        if (bn < 0) bn = 0;
        dst->str = dv_owned_dup_n(dst->str, (size_t)bn);   /* T-0609：按长度复制 */
        return;
    }
    if (dv_is_immortal_ptr(dst->str)) return;
    dst->str = dv_owned_dup(dst->str);
}

/* 单槽清扫：释放该临时槽位持有的 OWNED 普通字符串（ARENA 归 reset、IMMORTAL 不碰）。 */
void dv_temp_release(LightValue* v) {
    unsigned int tag = 0;
    if (!v) return;
    if (!dv_l217_enabled()) return;
    if (v->type != 3 && v->type != LV_TYPE_DECIMAL && v->type != LV_TYPE_BYTES) return;
    if (!v->str) return;
    if (dv_is_immortal_ptr(v->str)) return;
    /* magic 先查（只读固定 8 字节）：槽位可能持有已被 dv_reset 回收的悬挂指针，
       绝不做无界读（strncmp）之后再判断。 */
    if (!dv_is_our_buf(v->str, &tag)) return;
    if (tag == DV_TAG_OWNED) {
        dv_hdr_free(dv_hdr_of(v->str));
        v->str = NULL;
        v->type = 0;
    }
}

/* 临时槽位池整池零初始化（函数入口一次 memset）：槽位在首次写入前是「未初始化
 * 栈垃圾」，而 D-线/本线的释放判定都会读 type/str ⇒ 必须先清零成 NULL 值。
 * 运行时知道 sizeof(LightValue)，故 codegen 只传 (池指针, 槽位数)。 */
void dv_slots_zero(LightValue* pool, int n) {
    if (!pool || n <= 0) return;
    memset(pool, 0, (size_t)n * sizeof(LightValue));
}

/* 语句末清扫（按池下标）：codegen 传临时槽位池指针 + 槽位下标。
 * 之所以传 (池指针, 下标) 而不是槽位指针本身：池指针定义在 entry 块、支配全函数，
 * 而具体槽位的 GEP 可能定义在某个分支块里（语句出口在汇合块，不支配 → clang
 * "Instruction does not dominate all uses"）。 */
void dv_temp_release_at(LightValue* pool, int idx) {
    if (!pool || idx < 0) return;
    dv_temp_release(&pool[idx]);
}

/* V2 epilogue 按池下标释放具名槽位（R161-B）。
 * 为什么不用槽位指针：具名槽的 alloca 虽在 entry 块，但个别生成路径（如
 * `全局` 声明后从 _local_vars 摘掉的槽、嵌套段自由变量槽）会把 GEP 发在
 * 非 entry 块里 —— 直接传 `ptr %7` 到函数出口就是 clang 的
 * "use of undefined value '%7'"（实测 test_llvm_scope_decl）。改传
 * (池指针, 下标) 后，池指针定义在 entry、支配全函数，恒安全。 */
void dv_slot_release_at(LightValue* pool, int idx) {
    if (!pool || idx < 0) return;
    dv_slot_release(&pool[idx]);
}

/* 语句末批量清扫：codegen 传本语句新建的临时槽位池区间 [from, to)。
 * 只清 OWNED（逃逸后被 dv_move 清空的槽、ARENA 槽、容器槽都自动跳过）。 */
void dv_temp_slots_release(LightValue* pool, int from, int to) {
    int i;
    if (!pool || !dv_l217_enabled()) return;
    if (from < 0) from = 0;
    for (i = from; i < to; i++) dv_temp_release(&pool[i]);
}

/* 协程帧整链回收（线程退出/测试收口用；正常路径由语句 reset 覆盖）。 */
void dv_tmp_reset_all(void) {
    dv_reset((long long)0);
}

void dv_str_immortal(LightValue* result, const char* s, const char* pool_lo,
                     const void* size_ptr) {
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->boolean = 0;
    if (!s) s = "";
    if (!g_dv_immortal_lo && pool_lo) {
        unsigned long long n = size_ptr ? *(const unsigned long long*)size_ptr : 0ULL;
        g_dv_immortal_lo = pool_lo;
        g_dv_immortal_hi = pool_lo + (size_t)n;
    }
    if (dv_l217_immortal_enabled()) {
        result->str = (char*)s;              /* 丙：直接指向常量区，零分配 */
    } else {
        result->str = dv_strdup(s);          /* 反跑：恢复旧行为 */
    }
}

/* ================================================================
 * UTF-8 辅助（码位 / 字符自码位 / 字符感知索引 共用）
 * 原生腿没有一等 bytes 类型，字节级 UTF-8 解码必须在 C 侧完成。
 * ================================================================ */

/* 以 p 开头的 UTF-8 字符占用字节数（1..4）；非法首字节按 1 处理。 */
static size_t dv_utf8_seq_len(const unsigned char* p) {
    unsigned char c = p[0];
    if (c < 0x80) return 1;
    if ((c & 0xE0) == 0xC0) return 2;
    if ((c & 0xF0) == 0xE0) return 3;
    if ((c & 0xF8) == 0xF0) return 4;
    return 1;
}

/* 从 s（len 字节）解码第 1 个码点；*consumed 回写占用字节数。
   空串 -> -1（consumed=0）；非法/截断序列 -> U+FFFD（consumed=1）。 */
static int64_t dv_utf8_decode_cp(const unsigned char* s, size_t len, size_t* consumed) {
    if (len == 0) { *consumed = 0; return -1; }
    unsigned char c = s[0];
    int64_t cp;
    size_t need;
    if (c < 0x80) { *consumed = 1; return c; }
    else if ((c & 0xE0) == 0xC0) { cp = c & 0x1F; need = 2; }
    else if ((c & 0xF0) == 0xE0) { cp = c & 0x0F; need = 3; }
    else if ((c & 0xF8) == 0xF0) { cp = c & 0x07; need = 4; }
    else { *consumed = 1; return 0xFFFD; }
    if (len < need) { *consumed = 1; return 0xFFFD; }
    for (size_t i = 1; i < need; i++) {
        if ((s[i] & 0xC0) != 0x80) { *consumed = 1; return 0xFFFD; }
        cp = (cp << 6) | (s[i] & 0x3F);
    }
    *consumed = need;
    return cp;
}

/* 字符串的 Unicode 字符数（非字节数）。 */
static size_t dv_utf8_char_count(const char* s) {
    if (!s) return 0;
    const unsigned char* p = (const unsigned char*)s;
    size_t len = strlen(s);
    size_t n = 0, off = 0;
    while (off < len) {
        off += dv_utf8_seq_len(p + off);
        n++;
    }
    return n;
}

/* 字符串中第 idx 个字符（按 Unicode，idx>=0）的字节偏移。 */
static size_t dv_utf8_char_offset(const char* s, size_t idx) {
    const unsigned char* p = (const unsigned char*)s;
    size_t len = strlen(s);
    size_t off = 0;
    for (size_t i = 0; i < idx && off < len; i++) {
        off += dv_utf8_seq_len(p + off);
    }
    return off;
}

/* 码位(字符)：取字符串首字符的码点（等价 Python ord）。空/非串 -> 0。 */
void dv_ord(LightValue* result, LightValue* str_val) {
    result->type = 1; result->i64 = 0; result->f64 = 0.0; result->str = NULL; result->boolean = 0;
    if (!str_val || str_val->type != 3 || !str_val->str) return;
    const unsigned char* s = (const unsigned char*)str_val->str;
    size_t len = strlen((const char*)s);
    size_t consumed;
    int64_t cp = dv_utf8_decode_cp(s, len, &consumed);
    if (cp < 0) return;
    result->i64 = cp;
}

/* 字符自码位(n)：把码点编码成 UTF-8 字符串（等价 Python chr）。 */
void dv_chr(LightValue* result, LightValue* int_val) {
    result->type = 3; result->i64 = 0; result->f64 = 0.0; result->str = NULL; result->boolean = 0;
    int64_t cp = 0;
    if (int_val) {
        if (int_val->type == 1) cp = int_val->i64;
        else if (int_val->type == 3) cp = strtoll(int_val->str ? int_val->str : "0", NULL, 10);
    }
    if (cp < 0) cp = 0;
    unsigned char buf[5];
    size_t n;
    if (cp < 0x80) { buf[0] = (unsigned char)cp; n = 1; }
    else if (cp < 0x800) { buf[0] = 0xC0 | (cp >> 6); buf[1] = 0x80 | (cp & 0x3F); n = 2; }
    else if (cp < 0x10000) { buf[0] = 0xE0 | (cp >> 12); buf[1] = 0x80 | ((cp >> 6) & 0x3F); buf[2] = 0x80 | (cp & 0x3F); n = 3; }
    else { buf[0] = 0xF0 | (cp >> 18); buf[1] = 0x80 | ((cp >> 12) & 0x3F); buf[2] = 0x80 | ((cp >> 6) & 0x3F); buf[3] = 0x80 | (cp & 0x3F); n = 4; }
    buf[n] = '\0';
    result->str = dv_strdup((const char*)buf);
}

/* 十六进制(n)：码点 -> 大写十六进制字符串，无 0x 前缀（等价 format(n,'X')）。 */
void dv_hex(LightValue* result, LightValue* int_val) {
    result->type = 3; result->i64 = 0; result->f64 = 0.0; result->str = NULL; result->boolean = 0;
    int64_t v = 0;
    if (int_val) {
        if (int_val->type == 1) v = int_val->i64;
        else if (int_val->type == 3) v = strtoll(int_val->str ? int_val->str : "0", NULL, 10);
    }
    unsigned long long u = (unsigned long long)v;
    static const char HEXD[] = "0123456789ABCDEF";
    char buf[32];
    if (u == 0) {
        buf[0] = '0'; buf[1] = '\0';
    } else {
        int p = 31;
        /* buf 为 char[32]（下标 0..31），越界写 buf[32] 是 UB；
         * 真正的终止由下方 buf[digits]='\0' 完成，此处无需预置终止符。 */
        while (u > 0 && p >= 0) {
            buf[p] = HEXD[u & 0xF];
            u >>= 4;
            p--;
        }
        size_t start = (size_t)(p + 1);
        size_t digits = 32 - start;
        for (size_t i = 0; i < digits; i++) buf[i] = buf[start + i];
        buf[digits] = '\0';
    }
    result->str = dv_strdup(buf);
}

/* ================================================================
 * 值构造器 - 写结果到 result 指针，避免返回 struct 值
 * ================================================================ */

void dv_null(LightValue* result) {
    result->type = 0;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

int dv_is_null(LightValue* v) {
    return v && v->type == 0;
}

/* R153：光明关键字 `是空` 的目标语义 —— null **或** 空字符串。
   业主裁定：纯空白（" " / "\t"）**不算空**，由 `是空白` 单独覆盖；空容器也不算空。

   为什么新增原语而不是改 dv_is_null：
     · 名字叫 is_null 就该只判 null；它仍被 `is_null` / `null?` 两个别名直呼，
       用户可显式取用「严格判 null」语义；
     · `dv_is_null` 在 runtime 内部虽无调用点，但语义名实一旦错配，后续任何
       「判 null」的内部路径都可能被误换成「判空串」，属静默错误类。
   故两者从此分家：`是空` → dv_is_empty；`is_null`/`null?` → dv_is_null。 */
int dv_is_empty(LightValue* v) {
    if (!v) return 1;
    if (v->type == 0) return 1;                     /* null */
    if (v->type == 3 && v->str && v->str[0] == '\0') return 1;  /* 空字符串（type=3 STR） */
    return 0;
}

/* null 合并操作符：如果 v 是 null，返回 default_val，否则返回 v */
void dv_null_coalesce(LightValue* result, LightValue* v, LightValue* default_val) {
    if (v && v->type != 0) {
        dv_clone(result, v);
    } else {
        dv_clone(result, default_val);
    }
}

/* 安全获取属性：如果 obj 为 null，返回 null；否则返回 obj.属性 */
void dv_safe_get(LightValue* result, LightValue* obj, LightValue* attr_name) {
    if (!obj || obj->type == 0) {
        dv_null(result);
        return;
    }
    if (obj->type == 6) {  /* OBJ 类型 */
        dv_class_get_member(result, obj, attr_name->str);
    } else {
        dv_null(result);
    }
}

void dv_int(LightValue* result, int64_t x) {
    result->type = 1;
    result->i64 = x;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

void dv_float(LightValue* result, double x) {
    result->type = 2;
    result->i64 = 0;
    result->f64 = x;
    result->str = NULL;
    result->boolean = 0;
}

void dv_str(LightValue* result, const char* s) {
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = dv_strdup(s ? s : "");
    result->boolean = 0;
}

/* R161-B（L-217）：codegen 的 `_create_str_dv` 专用入口——把「表达式求值当场产出的
 * C 串」包成 STR LightValue。这类值**天然是临时值**（字面量走 dv_str_immortal，
 * 具名槽赋值走 dv_slot_set 提升，容器插入走 dv_clone，返回值走 dv_ret_finalize），
 * 所以分配在临时表上、由语句出口 dv_reset 整链回收。
 * 与 `dv_str` 的分工：`dv_str` 仍走普通 malloc，供运行时内部**需长期存活**的路径
 * （JSON 解析结果、解析器中间值、类字段串）使用——那些不能被 reset 回收。 */
void dv_str_tmp(LightValue* result, const char* s) {
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = dv_tmp_strdup(s ? s : "");
    result->boolean = 0;
}

void dv_bool(LightValue* result, int b) {
    result->type = 5;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = b ? 1 : 0;
}

/* ================================================================
 * 值销毁 / 复制
 * ================================================================ */

/* 协程容器参数共享引用表：dv_coro_create 对 LIST/DICT/TUPLE 实参做结构体浅拷
 * 以保持父子协程共享语义；但所有权转交局部槽后，子协程结束时的 dv_free 不能
 * 释放仍被调用方持有的 list_data（否则后续读取整只字典变空，实测连接字典
 * 「套接字」丢键 → recv EBADF）。按 list_data 指针记录共享引用数：首次共享
 * 记 2（原持有者 + 浅拷方），dv_free 碰到共享载荷只减计数、最后一个再真释放。 */
typedef struct { void* p; int count; } DvSharedPayload;
#define DV_SHARED_PAYLOAD_MAX 8192
static DvSharedPayload g_shared_payloads[DV_SHARED_PAYLOAD_MAX];

static void dv_shared_payload_track(void* p) {
    if (!p) return;
    for (int i = 0; i < DV_SHARED_PAYLOAD_MAX; i++) {
        if (g_shared_payloads[i].p == p) {
            g_shared_payloads[i].count++;
            return;
        }
    }
    for (int i = 0; i < DV_SHARED_PAYLOAD_MAX; i++) {
        if (!g_shared_payloads[i].p) {
            g_shared_payloads[i].p = p;
            g_shared_payloads[i].count = 2;  /* 原持有者 + 本次浅拷 */
            return;
        }
    }
}

/* 返回 1 表示载荷仍有其他持有者，本次 dv_free 只清结构体、不释放载荷。 */
static int dv_shared_payload_release(void* p) {
    if (!p) return 0;
    for (int i = 0; i < DV_SHARED_PAYLOAD_MAX; i++) {
        if (g_shared_payloads[i].p == p) {
            /* 共享载荷的别名可能经多次 load/clone 传播且无法精确计数；这里保守
             * 只清结构体、不释放载荷，避免任一副本释放后其余别名悬空。 */
            return 1;
        }
    }
    return 0;
}

/* 类字段里的函数值表：对象字段用自描述字符串存储，函数值（DvClosure*）
 * 不能按普通标量落成 N（否则 服务端.处理器 读回空）。序列化时把函数值
 * 深拷进本表并编码 C<id>:；解析时按 id 再克隆一份交调用方（调用方 dv_free
 * 拥有自己的副本，不会释放表里的母本）。
 *
 * T-1319 修复（大对象图重复序列化挂死/句柄耗尽）：
 *   - 旧实现每次序列化函数值都新建一个句柄（g_closure_handle_count++ 至 2048
 *     后静默落成 N，工具闭包读回成 null）；类字段每赋值一次就把整只字典里
 *     全部闭包重新登记一遍，O(n²) 次闭包 env 深拷贝直接耗尽表项。
 *   - 现改为按 DvClosure* 去重：同一个闭包对象无论被序列化多少次只占一个
 *     句柄；表按需动态扩容（不设硬上限，不会静默变 N）。
 * 表项随进程存活（母本常驻，数量=去重后的闭包实例数）。 */
static LightValue* g_closure_handles = NULL;
static const void** g_closure_handle_src = NULL;
static int g_closure_handle_count = 0;
static int g_closure_handle_cap = 0;
/* 指针 → id 的开放寻址哈希（容量 2 的幂，槽存 1 起算 id，0 空）。 */
static int* g_closure_hash = NULL;
static int g_closure_hash_cap = 0;

static unsigned dv_ptr_hash_u32(const void* p) {
    unsigned long long x = (unsigned long long)(uintptr_t)p;
    x ^= x >> 33;
    x *= 0xff51afd7ed558ccdULL;
    x ^= x >> 33;
    return (unsigned)(x & 0xffffffffu);
}

static void dv_closure_hash_rehash(int new_cap) {
    int* nt = (int*)calloc((size_t)new_cap, sizeof(int));
    if (!nt) return;
    for (int i = 0; i < g_closure_handle_count; i++) {
        unsigned h = dv_ptr_hash_u32(g_closure_handle_src[i]) & (unsigned)(new_cap - 1);
        while (nt[h]) h = (h + 1) & (unsigned)(new_cap - 1);
        nt[h] = i + 1;
    }
    free(g_closure_hash);
    g_closure_hash = nt;
    g_closure_hash_cap = new_cap;
}

/* 返回 1 起算的句柄 id；失败返回 0（不落成 N 以外的假句柄）。 */
void dv_free(LightValue* v);
static int dv_closure_handle_intern(LightValue* fnv) {
    if (!fnv || fnv->type != LV_TYPE_FUNCTION || !fnv->str) return 0;
    const void* srcp = (const void*)fnv->str;
    if (g_closure_hash && g_closure_hash_cap > 0) {
        unsigned h = dv_ptr_hash_u32(srcp) & (unsigned)(g_closure_hash_cap - 1);
        while (g_closure_hash[h]) {
            int id = g_closure_hash[h];
            if (id >= 1 && id <= g_closure_handle_count &&
                g_closure_handle_src[id - 1] == srcp) return id;
            h = (h + 1) & (unsigned)(g_closure_hash_cap - 1);
        }
    }
    if (g_closure_handle_count >= g_closure_handle_cap) {
        int nc = g_closure_handle_cap > 0 ? g_closure_handle_cap * 2 : 256;
        LightValue* nh = (LightValue*)realloc(g_closure_handles, (size_t)nc * sizeof(LightValue));
        if (!nh) return 0;
        g_closure_handles = nh;
        const void** ns = (const void**)realloc((void*)g_closure_handle_src, (size_t)nc * sizeof(void*));
        if (!ns) return 0;
        g_closure_handle_src = ns;
        g_closure_handle_cap = nc;
    }
    LightValue clone;
    memset(&clone, 0, sizeof(clone));
    dv_clone(&clone, fnv);
    if (clone.type != LV_TYPE_FUNCTION || !clone.str) {
        dv_free(&clone);
        return 0;
    }
    int id = g_closure_handle_count + 1;
    g_closure_handles[id - 1] = clone;
    g_closure_handle_src[id - 1] = srcp;
    g_closure_handle_count = id;
    if (g_closure_hash_cap == 0 || id * 2 >= g_closure_hash_cap) {
        int ncap = g_closure_hash_cap > 0 ? g_closure_hash_cap * 2 : 512;
        while (ncap < id * 4) ncap *= 2;
        dv_closure_hash_rehash(ncap);
    } else {
        unsigned h = dv_ptr_hash_u32(srcp) & (unsigned)(g_closure_hash_cap - 1);
        while (g_closure_hash[h]) h = (h + 1) & (unsigned)(g_closure_hash_cap - 1);
        g_closure_hash[h] = id;
    }
    return id;
}

/* T-1319：dv_free 对容器逐元素递归，循环引用（列表/字典自指）会把栈打爆。
 * 以线程局部深度计数设上界，超过后只清结构体不递归释放（宁可泄漏不崩）。 */
#define DV_FREE_MAX_DEPTH 256
static DV_THREAD_LOCAL int g_dv_free_depth = 0;

void dv_free(LightValue* v) {
    if (!v) return;
    if (g_dv_free_depth >= DV_FREE_MAX_DEPTH) {
        v->list_data = NULL;
        v->list_size = 0;
        v->list_capacity = 0;
        if (v->type != 8) v->str = NULL;
        v->type = 0;
        return;
    }
    g_dv_free_depth++;
    if (v->type == 8) {
        /* REF: 不释放引用目标，仅清空指针 */
        v->str = NULL;
        v->type = 0;
    } else if ((v->type == 3 || v->type == LV_TYPE_DECIMAL || v->type == LV_TYPE_BYTES) && v->str) {
        /* R161-B（L-217）：IMMORTAL 常量区跳过、ARENA 归 dv_reset 整链回收、
         * OWNED 逐块释放；机制外缓冲走 free 兜底。
         * OBJ 缓冲同样带头（R161-B 起由 dv_owned_alloc 分配）——这里**照常释放**，
         * 因为 dv_free 的调用方（协程帧/future/生成器/容器）确实持有该值；
         * 而 dv_slot_release 那条路径必须跳过 OBJ（归 dv_obj_release_slot 协议）。 */
        dv_buf_free(v->str);
        v->str = NULL;
    } else if (v->type == 4 && v->list_data) {
        if (dv_shared_payload_release(v->list_data)) {
            v->list_data = NULL;
            v->list_size = 0;
            v->list_capacity = 0;
        } else {
            for (int i = 0; i < v->list_size; i++) {
                if (v->list_data[i]) {
                    dv_free(v->list_data[i]);
                    free(v->list_data[i]);
                }
            }
            free(v->list_data);
            v->list_data = NULL;
            v->list_size = 0;
            v->list_capacity = 0;
        }
    } else if (v->type == 7 && v->list_data) {
        /* DICT: list_data 有 2*list_size 个条目 (key, val, key, val, ...) */
        if (dv_shared_payload_release(v->list_data)) {
            v->list_data = NULL;
            v->list_size = 0;
            v->list_capacity = 0;
        } else {
            for (int i = 0; i < 2 * v->list_size; i++) {
                if (v->list_data[i]) {
                    dv_free(v->list_data[i]);
                    free(v->list_data[i]);
                }
            }
            free(v->list_data);
            v->list_data = NULL;
            v->list_size = 0;
            v->list_capacity = 0;
        }
    } else if (v->type == LV_TYPE_FUNCTION && v->str) {
        /* R129-E：释放 DvClosure 结构体本身。
         * R130-A：值捕获的 env 数组所有权随函数值转移，一并释放（防泄漏）；
         * env==NULL（普通段函数）安全跳过。 */
        DvClosure* clo = (DvClosure*)(v->str);
        if (clo) {
            dv_closure_env_free(clo->env);
            free(clo);
            v->str = NULL;
        }
    }
    g_dv_free_depth--;
}

/* ================================================================
 * T-1319：克隆/深拷贝的循环引用与规模防护
 * ================================================================
 * 旧实现在 LIST / DICT 容器上无界递归：自引用容器（l 含 l）→ 无限递归
 * 栈溢出/挂死；共享子结构组成的 DAG → 指数级重复拷贝（对象图越大越慢）。
 * 现约定：
 *   - 当前递归路径上的容器再次出现（真正的循环回边）→ 断链为 空(N)；
 *     clone 结果不再带环，可以安全 dv_free。
 *   - 深度超过 DV_CLONE_MAX_DEPTH 或节点数超过预算 → 改为浅拷贝并登记
 *     共享载荷（不再递归），保证有界时间返回、不崩溃。
 *   - dv_deep_clone 对已克隆完成的容器做备忘（DAG 节点只克隆一次，
 *     再次遇到时共享同一份已克隆载荷并登记 shared_payload），避免指数爆炸。
 * 单次顶层克隆用独立的上下文结构，支持多线程并发调用。
 * ================================================================ */
#define DV_CLONE_MAX_DEPTH 256
#define DV_CLONE_NODE_BUDGET 2000000L

typedef struct {
    const LightValue* active[DV_CLONE_MAX_DEPTH];
    int depth;
    long nodes;
    int truncated;              /* 命中过深度/节点预算 → 有浅共享 */
} DvCloneCtx;

static int dv_clone_is_active(const DvCloneCtx* ctx, const LightValue* v) {
    for (int i = 0; i < ctx->depth; i++) {
        if (ctx->active[i] == v) return 1;
    }
    return 0;
}

/* 浅拷贝并登记共享载荷（保证日后任一副本 dv_free 不会释放别人的 list_data）。 */
static void dv_clone_share_shallow(LightValue* result, LightValue* v) {
    *result = *v;
    if ((v->type == 4 || v->type == 7 || v->type == LV_TYPE_TUPLE) && v->list_data) {
        dv_shared_payload_track(v->list_data);
        result->list_data = v->list_data;
    }
}

static void dv_clone_rec(DvCloneCtx* ctx, LightValue* result, LightValue* v) {
    if (!v) { dv_null(result); return; }
    if (v->type == 8) {
        /* REF: 复制引用（浅拷贝，指向同一目标） */
        result->type = 8;
        result->str = v->str;
        result->i64 = 0;
        result->f64 = 0.0;
        result->boolean = 0;
        result->list_size = 0;
        result->list_capacity = 0;
        result->list_data = NULL;
        return;
    }
    if (v->type == 4) {
        /* 循环回边 / 超深 / 超预算：不再递归，断链或浅共享 */
        if (dv_clone_is_active(ctx, v)) { dv_null(result); return; }
        if (ctx->depth >= DV_CLONE_MAX_DEPTH || ++ctx->nodes > DV_CLONE_NODE_BUDGET) {
            ctx->truncated = 1;
            dv_clone_share_shallow(result, v);
            return;
        }
        *result = *v;
        result->list_data = NULL;
        result->list_size = 0;
        result->list_capacity = 0;
        if (v->list_size > 0 && v->list_data) {
            int cap = v->list_capacity > 0 ? v->list_capacity : v->list_size;
            if (cap < v->list_size) cap = v->list_size;
            LightValue** nd = (LightValue**)malloc((size_t)cap * sizeof(LightValue*));
            if (!nd) { dv_null(result); return; }
            result->list_data = nd;
            result->list_capacity = cap;
            result->list_size = v->list_size;
            ctx->active[ctx->depth++] = v;
            for (int i = 0; i < v->list_size; i++) {
                if (v->list_data[i]) {
                    LightValue* e = (LightValue*)malloc(sizeof(LightValue));
                    if (e) {
                        dv_clone_rec(ctx, e, v->list_data[i]);
                        result->list_data[i] = e;
                    } else {
                        result->list_data[i] = NULL;
                    }
                } else {
                    result->list_data[i] = NULL;
                }
            }
            ctx->depth--;
        }
        return;
    }
    *result = *v;
    if (v->type == LV_TYPE_BYTES && v->str) {
        long long bn = v->i64;
        if (bn < 0) bn = 0;
        result->str = dv_owned_dup_n(v->str, (size_t)bn);   /* T-0609：bytes 按长度深拷贝 */
    } else if ((v->type == 3 || v->type == LV_TYPE_DECIMAL) && v->str) {
        result->str = dv_strdup(v->str);
    } else if (v->type == LV_TYPE_FUNCTION && v->str) {
        /* R129-E：深拷贝 DvClosure 结构体（避免双 free 与共享 fn_ptr 悬空）。
         * R130-A：env 数组一并**深拷贝**为新数组，禁止共享同一 env 指针——
         * 否则两份函数值会双 free 同一个 env，且拷贝方释放后原值悬垂。 */
        DvClosure* src = (DvClosure*)(v->str);
        DvClosure* dst = (DvClosure*)malloc(sizeof(DvClosure));
        if (!dst) {
            /* malloc 失败：*result=*v 已让 result->str 指向 v->str（共享指针），
             * 保持共享，避免 FUNCTION 值悬空导致后续 dv_call_value 解引用崩溃。 */
            return;
        }
        dst->fn_ptr = src->fn_ptr;
        dst->env = dv_closure_env_clone(src->env);
        result->str = (char*)dst;
    } else if (v->type == 7) {
        /* DICT: 保持**浅拷贝**（共享 list_data 指针）——既有契约不可动
         * （`字典删除(缓存,键)` 后 `返回 缓存` 依赖 result 与 target 共享存储）。
         * L-204 的独立副本由 dv_dict_set 调用 dv_deep_clone 解决。
         * T-1319：浅拷贝同样登记共享载荷，避免副本析构时释放原字典的 list_data。 */
        if (v->list_data) dv_shared_payload_track(v->list_data);
    }
}

void dv_clone(LightValue* result, LightValue* v) {
    DvCloneCtx ctx;
    memset(&ctx, 0, sizeof(ctx));
    dv_clone_rec(&ctx, result, v);
}

/* ---- dv_deep_clone 备忘表（DAG 去重） ---- */
typedef struct {
    const LightValue* src;
    LightValue* tmpl;   /* 已完成的克隆模板（堆，LightValue 结构体 + 独立载荷） */
} DvMemoEntry;

static void dv_memo_insert(DvMemoEntry** tbl, int* cap, int* count,
                           const LightValue* src, LightValue* cloned) {
    if (*count * 2 >= *cap) {
        int nc = *cap > 0 ? *cap * 2 : 64;
        DvMemoEntry* nt = (DvMemoEntry*)calloc((size_t)nc, sizeof(DvMemoEntry));
        if (!nt) return;
        for (int i = 0; i < *cap; i++) {
            if (!(*tbl)[i].src) continue;
            size_t h = ((size_t)(uintptr_t)(*tbl)[i].src >> 4) & (size_t)(nc - 1);
            while (nt[h].src) h = (h + 1) & (size_t)(nc - 1);
            nt[h] = (*tbl)[i];
        }
        free(*tbl);
        *tbl = nt;
        *cap = nc;
    }
    size_t h = ((size_t)(uintptr_t)src >> 4) & (size_t)(*cap - 1);
    while ((*tbl)[h].src && (*tbl)[h].src != src) h = (h + 1) & (size_t)(*cap - 1);
    if ((*tbl)[h].src == src) return;
    LightValue* tmpl = (LightValue*)malloc(sizeof(LightValue));
    if (!tmpl) return;
    *tmpl = *cloned;
    (*tbl)[h].src = src;
    (*tbl)[h].tmpl = tmpl;
    (*count)++;
}

static LightValue* dv_memo_lookup(DvMemoEntry* tbl, int cap, const LightValue* src) {
    if (!tbl || cap <= 0) return NULL;
    size_t h = ((size_t)(uintptr_t)src >> 4) & (size_t)(cap - 1);
    while (tbl[h].src) {
        if (tbl[h].src == src) return tbl[h].tmpl;
        h = (h + 1) & (size_t)(cap - 1);
    }
    return NULL;
}

typedef struct {
    DvCloneCtx base;
    DvMemoEntry* memo;
    int memo_cap;
    int memo_count;
} DvDeepCloneCtx;

/* L-204：容器值的**深拷贝**（只用于把值存入字典，见 dv_dict_set）。
 * 不改动通用 dv_clone 的 DICT 浅拷贝契约，只在真正需要独立副本的插入点使用。
 * 递归深拷贝 LIST(4) / DICT(7) 的每个条目；STRING(3) 走 dv_strdup；其余浅拷。 */
static void dv_deep_clone_rec(DvDeepCloneCtx* ctx, LightValue* result, LightValue* v) {
    if (result == v) return;
    if (!v) { dv_null(result); return; }
    if (v->type == 8) { *result = *v; result->list_data = NULL; result->list_size = 0; result->list_capacity = 0; return; }
    int is_container = (v->type == 4 || v->type == 7 || v->type == LV_TYPE_TUPLE);
    if (is_container) {
        if (dv_clone_is_active(&ctx->base, v)) { dv_null(result); return; }
        LightValue* tmpl = dv_memo_lookup(ctx->memo, ctx->memo_cap, v);
        if (tmpl) {
            *result = *tmpl;
            if (result->list_data) dv_shared_payload_track(result->list_data);
            return;
        }
        if (ctx->base.depth >= DV_CLONE_MAX_DEPTH ||
            ++ctx->base.nodes > DV_CLONE_NODE_BUDGET) {
            ctx->base.truncated = 1;
            dv_clone_share_shallow(result, v);
            return;
        }
    }
    *result = *v;
    result->list_data = NULL;
    result->list_size = 0;
    result->list_capacity = 0;
    if (v->type == LV_TYPE_BYTES && v->str) {
        long long bn = v->i64;
        if (bn < 0) bn = 0;
        result->str = dv_owned_dup_n(v->str, (size_t)bn);
        return;
    }
    if ((v->type == 3 || v->type == LV_TYPE_DECIMAL) && v->str) {
        result->str = dv_strdup(v->str);
        return;
    }
    if (v->type == LV_TYPE_FUNCTION && v->str) {
        DvClosure* src = (DvClosure*)(v->str);
        DvClosure* dst = (DvClosure*)malloc(sizeof(DvClosure));
        if (!dst) return;
        dst->fn_ptr = src->fn_ptr;
        dst->env = dv_closure_env_clone(src->env);
        result->str = (char*)dst;
        return;
    }
    if (is_container && v->list_size > 0 && v->list_data) {
        int n = (v->type == 7) ? 2 * v->list_size : v->list_size;
        int cap = v->list_capacity > 0 ? v->list_capacity : v->list_size;
        if (cap < 1) cap = 1;
        /* 统一按 dict 的上限分配（cap*2 个槽位），列表略多分配无害 */
        LightValue** nd = (struct LightValue**)malloc((size_t)cap * 2 * sizeof(LightValue*));
        if (!nd) return;
        result->list_capacity = cap;
        result->list_data = nd;
        result->list_size = v->list_size;
        for (int i = 0; i < cap * 2; i++) nd[i] = NULL;
        ctx->base.active[ctx->base.depth++] = v;
        for (int i = 0; i < n; i++) {
            if (v->list_data[i]) {
                LightValue* e = (LightValue*)malloc(sizeof(LightValue));
                if (e) {
                    dv_deep_clone_rec(ctx, e, v->list_data[i]);
                    nd[i] = e;
                }
            }
        }
        ctx->base.depth--;
        /* 仅当确有内容时才备忘（DAG 去重）；模板持有同一份独立载荷。 */
        if (result->list_size > 0) {
            dv_memo_insert(&ctx->memo, &ctx->memo_cap, &ctx->memo_count, v, result);
        }
    }
}

static void dv_deep_clone(LightValue* result, LightValue* v) {
    DvDeepCloneCtx ctx;
    memset(&ctx, 0, sizeof(ctx));
    dv_deep_clone_rec(&ctx, result, v);
    for (int i = 0; i < ctx.memo_cap; i++) {
        if (ctx.memo[i].tmpl) free(ctx.memo[i].tmpl);
    }
    free(ctx.memo);
}

/* ================================================================
 * 类型转换 - 取 LightValue* 避免 struct 传参 ABI 问题
 * ================================================================ */

int64_t dv_to_i64(LightValue* v) {
    v = dv_deref(v);
    switch (v->type) {
        case 1: return v->i64;
        case 2: return (int64_t)v->f64;
        case 5: return v->boolean ? 1 : 0;
        case 3: return v->str ? atoll(v->str) : 0;
        default: return 0;
    }
}

double dv_to_f64(LightValue* v) {
    v = dv_deref(v);
    switch (v->type) {
        case 1: return (double)v->i64;
        case 2: return v->f64;
        case 5: return v->boolean ? 1.0 : 0.0;
        case 3: return v->str ? atof(v->str) : 0.0;
        default: return 0.0;
    }
}

const char* dv_to_str(LightValue* v) {
    v = dv_deref(v);
    switch (v->type) {
        case 3: return v->str ? v->str : "";
        case LV_TYPE_CLASS: return v->str ? v->str : "";
        default: return "";
    }
}

int dv_to_bool(LightValue* v) {
    v = dv_deref(v);
    switch (v->type) {
        case 0: return 0;
        case 1: return v->i64 != 0;
        case 2: return v->f64 != 0.0;
        case 3: return v->str && v->str[0] != '\0';
        case 5: return v->boolean;
        case 4: return 1;  /* 非空列表为真 */
        case 7: return 1;  /* 非空字典为真 */
        case LV_TYPE_CLASS: return 1;  /* 类值恒为真（可调用对象非空） */
        default: return 0;
    }
}

/* R13A（R12C-L2243）：容器序列化深度上限——防自引用列表无限递归 */
#define DV_TO_STR_MAX_DEPTH 16

char* dv_to_string_depth(LightValue* v, int depth);

static char* dv_elem_to_string(LightValue* e, int depth) {
    e = dv_deref(e);
    if (e && e->type == 3) {
        size_t n = e->str ? strlen(e->str) : 0;
        char* out = dv_owned_alloc(n + 3);
        if (!out) return dv_strdup("''");
        out[0] = '\'';
        if (n) memcpy(out + 1, e->str, n);
        out[n + 1] = '\'';
        out[n + 2] = 0;
        return out;
    }
    return dv_to_string_depth(e, depth + 1);
}

static char* dv_container_to_string(LightValue* v, char open, char close, int depth) {
    if (depth > DV_TO_STR_MAX_DEPTH) {
        char* out = dv_owned_alloc(6);
        if (out) { out[0]=open; out[1]='.'; out[2]='.'; out[3]='.'; out[4]=close; out[5]=0; }
        return out ? out : dv_strdup("");
    }
    int count = (v->type == 7) ? v->list_size * 2 : v->list_size;
    if (count <= 0 || !v->list_data) {
        char* out = dv_owned_alloc(3);
        if (out) { out[0]=open; out[1]=close; out[2]=0; }
        return out ? out : dv_strdup("");
    }
    char** parts = (char**)malloc(sizeof(char*) * count);
    if (!parts) return dv_strdup("");
    size_t total = 0;
    for (int i = 0; i < count; i++) {
        parts[i] = dv_elem_to_string(v->list_data[i], depth);
        if (!parts[i]) parts[i] = dv_strdup("");
        total += strlen(parts[i]) + 2;
    }
    char* out = dv_owned_alloc(total + 4);
    if (!out) { for (int i=0;i<count;i++) dv_buf_free_raw(parts[i]); free(parts); return dv_strdup(""); }
    size_t pos = 0;
    out[pos++] = open;
    for (int i = 0; i < count; i++) {
        size_t el = strlen(parts[i]);
        memcpy(out + pos, parts[i], el);
        pos += el;
        if (i < count - 1) {
            if (v->type == 7 && (i % 2) == 0) { out[pos++]=':'; out[pos++]=' '; }
            else { out[pos++]=','; out[pos++]=' '; }
        }
    }
    out[pos++] = close;
    out[pos] = 0;
    for (int i = 0; i < count; i++) dv_buf_free_raw(parts[i]);
    free(parts);
    return out;
}

/* 前向声明（定义在下方，dv_is_object_str 在同文件后段） */
static int dv_is_object_str(const char* s);

/* L-187（R131-C）：类实例在原生腿被编码成 type=3 字符串
 * `obj:__class__\x1f<类名>\x1f<字段>\x1f<值>\x1f<字段>\x1f<值>…`，
 * dv_to_string 此前原样吐出这串裸结构（异常对象尤其不可读）。
 * 这里给**用户可见**的友好形态：有「消息」字段就输出消息（对齐 Python 腿
 * `str(异常对象)` = 消息），否则退回 `<类名> 对象`。
 * 值编码：字符串值形如 `S<len>:<content>`（栈追踪即 `S689:…`），需剥前缀。
 * 返回 NULL 表示不是对象串 / 解析失败，调用方回退到原行为。 */
static char* dv_object_pretty(const char* s) {
    if (!dv_is_object_str(s)) return NULL;
    const char* p = s + 4;                       /* 跳过 "obj:" */
    if (strncmp(p, "__class__", 9) != 0) return NULL;
    p += 9;
    if (*p == '\x1F') p++;
    const char* cls_end = strchr(p, '\x1F');
    if (!cls_end) return NULL;

    size_t cls_len = (size_t)(cls_end - p);
    char cls_name[128];
    if (cls_len > sizeof(cls_name) - 1) cls_len = sizeof(cls_name) - 1;
    memcpy(cls_name, p, cls_len);
    cls_name[cls_len] = '\0';

    /* 交替解析 <字段>\x1f<值>\x1f…，找「消息」 */
    const char* q = cls_end + 1;
    const char* msg = NULL;
    size_t msg_len = 0;
    while (*q) {
        const char* fe = strchr(q, '\x1F');
        if (!fe) break;
        size_t flen = (size_t)(fe - q);
        const char* v = fe + 1;
        const char* ve = strchr(v, '\x1F');
        if (!ve) ve = v + strlen(v);
        size_t vlen = (size_t)(ve - v);
        /* "消息" 的 UTF-8 是 6 字节 */
        if (flen == 6 && strncmp(q, "\xE6\xB6\x88\xE6\x81\xAF", 6) == 0) {
            msg = v; msg_len = vlen;
            break;
        }
        q = ve + 1;
    }

    if (msg && msg_len > 0) {
        /* 剥 `S<len>:` 前缀 */
        if (msg[0] == 'S') {
            const char* colon = (const char*)memchr(msg, ':', msg_len);
            if (colon && colon > msg + 1) {
                int all_digits = 1;
                for (const char* d = msg + 1; d < colon; d++) {
                    if (*d < '0' || *d > '9') { all_digits = 0; break; }
                }
                if (all_digits) {
                    size_t skip = (size_t)(colon - msg) + 1;
                    if (skip < msg_len) { msg += skip; msg_len -= skip; }
                }
            }
        }
        char* out = dv_owned_alloc(msg_len + 1);
        if (!out) return NULL;
        memcpy(out, msg, msg_len);
        out[msg_len] = '\0';
        return out;
    }

    /* 无消息字段（普通类实例）→ `<类名> 对象` */
    const char* suffix = " 对象";
    size_t total = strlen(cls_name) + strlen(suffix) + 1;
    char* out = dv_owned_alloc(total);
    if (!out) return NULL;
    snprintf(out, total, "%s%s", cls_name, suffix);
    return out;
}

/* T-0609：bytes 的 Python repr（b'...' / b"..."）。对齐 CPython 的可打印字节与
 * 转义口径：\t \n \r \\ 与 \xNN；引号按「含 ' 且不含 " 则用双引号」选取。 */
static char* dv_bytes_repr(LightValue* v) {
    const unsigned char* p = (const unsigned char*)(v->str ? v->str : "");
    long long n = v->i64 > 0 ? v->i64 : 0;
    long long i;
    int has_sq = 0, has_dq = 0;
    char quote = '\'';
    char* out;
    size_t pos = 0;
    static const char hexd[] = "0123456789abcdef";
    for (i = 0; i < n; i++) {
        if (p[i] == '\'') has_sq = 1;
        if (p[i] == '"') has_dq = 1;
    }
    if (has_sq && !has_dq) quote = '"';
    out = dv_owned_alloc((size_t)n * 4 + 8);
    if (!out) return dv_strdup("b''");
    out[pos++] = 'b';
    out[pos++] = quote;
    for (i = 0; i < n; i++) {
        unsigned char c = p[i];
        if (c == (unsigned char)quote || c == '\\') {
            out[pos++] = '\\';
            out[pos++] = (char)c;
        } else if (c == '\t') { out[pos++] = '\\'; out[pos++] = 't'; }
        else if (c == '\n') { out[pos++] = '\\'; out[pos++] = 'n'; }
        else if (c == '\r') { out[pos++] = '\\'; out[pos++] = 'r'; }
        else if (c >= 0x20 && c < 0x7f) { out[pos++] = (char)c; }
        else {
            out[pos++] = '\\';
            out[pos++] = 'x';
            out[pos++] = hexd[(c >> 4) & 0xF];
            out[pos++] = hexd[c & 0xF];
        }
    }
    out[pos++] = quote;
    out[pos] = '\0';
    return out;
}

char* dv_to_string_depth(LightValue* v, int depth) {
    v = dv_deref(v);
    char buf[128];
    switch (v->type) {
        case 0: return dv_strdup("空");
        case 1: snprintf(buf, sizeof(buf), "%lld", (long long)v->i64); return dv_strdup(buf);
        case 2: snprintf(buf, sizeof(buf), "%g", (double)v->f64); return dv_strdup(buf);
        case 3: {
            /* L-187：类实例（含异常对象）给友好形态，不再吐 obj: 裸结构 */
            if (v->str && dv_is_object_str(v->str)) {
                char* pretty = dv_object_pretty(v->str);
                if (pretty) return pretty;
            }
            return dv_strdup(v->str ? v->str : "");
        }
        /* R161-D(E-7)：十进制类型 repr = 归一化文本 */
        case LV_TYPE_DECIMAL:
            return dv_strdup(v->str ? v->str : "");
        /* T-0956：类值文本形态 = 类名（与既有字符串类值兼容；便于打印/调试）。 */
        case LV_TYPE_CLASS:
            return dv_strdup(v->str ? v->str : "");
        /* R152-E2（R159-D 实施）：标量中文 / 容器内对齐 src（true/false）。
         * dv_to_string 顶层 depth=0（标量），dv_elem_to_string /
         * dv_list_join 以 depth>=1 遍历容器元素 → 天然区分两条口径。 */
        /* R152-E2（R159-D 实施）：标量中文 / 容器内对齐 src（true/false）。
         * R161-B 注意：这一行是 R159-E3 的**源码锚点**（test_R159_E3_容器布尔repr.py
         * 逐字节比对），改动会直接红——保持原样，只让 dv_strdup 带头即可。 */
        case 5: return dv_strdup(v->boolean ? (depth > 0 ? "true" : "真")
                                            : (depth > 0 ? "false" : "假"));
        case 4: return dv_container_to_string(v, '[', ']', depth);
        case 7: return dv_container_to_string(v, '{', '}', depth);
        /* T-0609：bytes repr（b'...'），与 Python 对齐；容器内同形态。 */
        case LV_TYPE_BYTES: return dv_bytes_repr(v);
        default: return dv_strdup("");
    }
}

char* dv_to_string(LightValue* v) {
    return dv_to_string_depth(v, 0);
}

/* T-1113：repr(x) —— Python repr 口径。与 dv_to_string 的差异：
 *  · str 带引号并转义（含 ' 且不含 " 时用双引号，对齐 CPython 选引号规则）；
 *  · None → None；bool → True/False（dv_to_string 顶层是 空 / 真 / 假）；
 *  · list/dict 递归 repr（元素字符串带引号）；bytes 复用 dv_bytes_repr。
 * 供 lightharness stdlib/代理运行时.light 的错误诊断文案使用。 */
static char* dv_repr_quoted(const char* s) {
    size_t n = s ? strlen(s) : 0;
    size_t i, pos = 0;
    int has_sq = 0, has_dq = 0;
    char quote = '\'';
    char* out;
    static const char hexd[] = "0123456789abcdef";
    for (i = 0; i < n; i++) {
        if (s[i] == '\'') has_sq = 1;
        if (s[i] == '"') has_dq = 1;
    }
    if (has_sq && !has_dq) quote = '"';
    out = dv_owned_alloc(n * 4 + 8);
    if (!out) return dv_strdup("''");
    out[pos++] = quote;
    for (i = 0; i < n; i++) {
        unsigned char c = (unsigned char)s[i];
        if (c == (unsigned char)quote || c == '\\') {
            out[pos++] = '\\';
            out[pos++] = (char)c;
        } else if (c == '\n') { out[pos++] = '\\'; out[pos++] = 'n'; }
        else if (c == '\t') { out[pos++] = '\\'; out[pos++] = 't'; }
        else if (c == '\r') { out[pos++] = '\\'; out[pos++] = 'r'; }
        else if (c < 0x20 || c == 0x7f) {
            out[pos++] = '\\';
            out[pos++] = 'x';
            out[pos++] = hexd[(c >> 4) & 0xF];
            out[pos++] = hexd[c & 0xF];
        } else {
            out[pos++] = (char)c;
        }
    }
    out[pos++] = quote;
    out[pos] = '\0';
    return out;
}

static char* dv_repr_depth(LightValue* v, int depth) {
    char buf[128];
    v = dv_deref(v);
    if (!v) return dv_strdup("None");
    if (depth > DV_TO_STR_MAX_DEPTH) return dv_strdup("...");
    switch (v->type) {
        case 0: return dv_strdup("None");
        case 1:
            snprintf(buf, sizeof(buf), "%lld", (long long)v->i64);
            return dv_strdup(buf);
        case 2:
            /* Python repr(1.0) == '1.0'，%g 会退化成 '1'，此处补 .0。 */
            snprintf(buf, sizeof(buf), "%g", (double)v->f64);
            if (!strchr(buf, '.') && !strchr(buf, 'e') && !strchr(buf, 'E')
                    && !strchr(buf, 'n') && !strchr(buf, 'i')) {
                size_t l = strlen(buf);
                if (l + 3 < sizeof(buf)) {
                    buf[l] = '.';
                    buf[l + 1] = '0';
                    buf[l + 2] = '\0';
                }
            }
            return dv_strdup(buf);
        case 3: return dv_repr_quoted(v->str ? v->str : "");
        case 5: return dv_strdup(v->boolean ? "True" : "False");
        case LV_TYPE_BYTES: return dv_bytes_repr(v);
        case LV_TYPE_DECIMAL: return dv_strdup(v->str ? v->str : "");
        case LV_TYPE_CLASS: return dv_strdup(v->str ? v->str : "");
        case 4:
        case 7: {
            int n = v->list_size;
            int cnt = (v->type == 7) ? n * 2 : n;
            int i;
            size_t total = 0, pos = 0;
            char** parts;
            char* out;
            if (cnt <= 0 || !v->list_data) {
                return dv_strdup(v->type == 7 ? "{}" : "[]");
            }
            parts = (char**)malloc(sizeof(char*) * cnt);
            if (!parts) return dv_strdup(v->type == 7 ? "{}" : "[]");
            for (i = 0; i < cnt; i++) {
                parts[i] = dv_repr_depth(v->list_data[i], depth + 1);
                if (!parts[i]) parts[i] = dv_strdup("");
                total += strlen(parts[i]) + 2;
            }
            out = dv_owned_alloc(total + 4);
            if (!out) {
                for (i = 0; i < cnt; i++) dv_buf_free_raw(parts[i]);
                free(parts);
                return dv_strdup(v->type == 7 ? "{}" : "[]");
            }
            out[pos++] = (v->type == 7) ? '{' : '[';
            for (i = 0; i < cnt; i++) {
                size_t el = strlen(parts[i]);
                memcpy(out + pos, parts[i], el);
                pos += el;
                if (i < cnt - 1) {
                    if (v->type == 7 && (i % 2) == 0) { out[pos++] = ':'; out[pos++] = ' '; }
                    else { out[pos++] = ','; out[pos++] = ' '; }
                }
            }
            out[pos++] = (v->type == 7) ? '}' : ']';
            out[pos] = '\0';
            for (i = 0; i < cnt; i++) dv_buf_free_raw(parts[i]);
            free(parts);
            return out;
        }
        default: return dv_strdup("");
    }
}

void dv_repr(LightValue* result, LightValue* v) {
    char* s = dv_repr_depth(v, 0);
    dv_str(result, s);
    if (s) dv_buf_free_raw(s);
}


/* ================================================================
 * 算术运算（类型提升：int + float → float）
 * ================================================================ */

static int dv_promote(LightValue* a, LightValue* b) {
    return (a->type == 2 || b->type == 2) ? 2 : 1;
}

static int dv_is_object_str(const char* s) {
    if (!s) return 0;
    return strncmp(s, "obj:", 4) == 0;
}

void dv_add(LightValue* result, LightValue* a, LightValue* b);
void dv_sub(LightValue* result, LightValue* a, LightValue* b);
void dv_mul(LightValue* result, LightValue* a, LightValue* b);
void dv_div(LightValue* result, LightValue* a, LightValue* b);

static void dv_add_default(LightValue* result, LightValue* a, LightValue* b) {
    /* T-0609：bytes + bytes → bytes（逐字节拼接，内嵌 NUL 安全）。 */
    if (a->type == LV_TYPE_BYTES && b->type == LV_TYPE_BYTES) {
        long long na = a->i64 > 0 ? a->i64 : 0;
        long long nb = b->i64 > 0 ? b->i64 : 0;
        dv_bytes_assign(result, NULL, 0);            /* 先占位（分配失败也有合法值） */
        if (na + nb > 0) {
            char* buf = dv_tmp_alloc((size_t)(na + nb) + 1);
            if (buf) {
                if (na) memcpy(buf, a->str, (size_t)na);
                if (nb) memcpy(buf + na, b->str, (size_t)nb);
                buf[na + nb] = '\0';
                result->str = buf;
                result->i64 = na + nb;
            }
        }
        return;
    }
    /* 特殊：字符串拼接（十进制类型按文本拼接，E-7 全链路；bytes 混拼按 repr 串接） */
    if (a->type == 3 || a->type == LV_TYPE_DECIMAL || a->type == LV_TYPE_BYTES ||
        b->type == 3 || b->type == LV_TYPE_DECIMAL || b->type == LV_TYPE_BYTES) {
        char* sa = dv_to_string(a);
        char* sb = dv_to_string(b);
        char* r = (char*)malloc(strlen(sa) + strlen(sb) + 1);
        if (r) { sprintf(r, "%s%s", sa, sb); }
        dv_buf_free_raw(sa);
        dv_buf_free_raw(sb);
        if (r) {
            result->type = 3;
            result->i64 = 0;
            result->f64 = 0.0;
            /* R161-B（L-217）：拼接结果是**临时值** → 走临时表（语句出口整链回收）。
             * 若逃逸到具名槽，dv_move/dv_copy_own 会零拷贝提升为 OWNED。 */
            result->str = dv_tmp_strdup(r);
            result->boolean = 0;
        } else {
            result->type = 3;
            result->i64 = 0;
            result->f64 = 0.0;
            result->str = dv_tmp_strdup("");
            result->boolean = 0;
        }
        free(r);
        return;
    }
    if (dv_promote(a, b) == 2) {
        result->type = 2;
        result->i64 = 0;
        result->f64 = dv_to_f64(a) + dv_to_f64(b);
        result->str = NULL;
        result->boolean = 0;
        return;
    }
    result->type = 1;
    result->i64 = dv_to_i64(a) + dv_to_i64(b);
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

static void dv_sub_default(LightValue* result, LightValue* a, LightValue* b) {
    if (dv_promote(a, b) == 2) {
        result->type = 2;
        result->i64 = 0;
        result->f64 = dv_to_f64(a) - dv_to_f64(b);
        result->str = NULL;
        result->boolean = 0;
        return;
    }
    result->type = 1;
    result->i64 = dv_to_i64(a) - dv_to_i64(b);
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

static void dv_mul_default(LightValue* result, LightValue* a, LightValue* b) {
    if (dv_promote(a, b) == 2) {
        result->type = 2;
        result->i64 = 0;
        result->f64 = dv_to_f64(a) * dv_to_f64(b);
        result->str = NULL;
        result->boolean = 0;
        return;
    }
    result->type = 1;
    result->i64 = dv_to_i64(a) * dv_to_i64(b);
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

static void dv_div_default(LightValue* result, LightValue* a, LightValue* b) {
    if (dv_promote(a, b) == 2) {
        double denom = dv_to_f64(b);
        if (denom == 0.0) {
            dv_null(result);
            return;
        }
        result->type = 2;
        result->i64 = 0;
        result->f64 = dv_to_f64(a) / denom;
        result->str = NULL;
        result->boolean = 0;
        return;
    }
    int64_t denom = dv_to_i64(b);
    if (denom == 0) {
        dv_null(result);
        return;
    }
    result->type = 1;
    result->i64 = dv_to_i64(a) / denom;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

/* ================================================================
 * 数学函数
 * ================================================================ */

void dv_sin(LightValue* result, LightValue* a) {
    double x = dv_to_f64(a);
    result->type = 2;
    result->i64 = 0;
    result->f64 = sin(x);
    result->str = NULL;
    result->boolean = 0;
}

void dv_cos(LightValue* result, LightValue* a) {
    double x = dv_to_f64(a);
    result->type = 2;
    result->i64 = 0;
    result->f64 = cos(x);
    result->str = NULL;
    result->boolean = 0;
}

void dv_sqrt(LightValue* result, LightValue* a) {
    double x = dv_to_f64(a);
    if (x < 0) {
        dv_null(result);
        return;
    }
    result->type = 2;
    result->i64 = 0;
    result->f64 = sqrt(x);
    result->str = NULL;
    result->boolean = 0;
}

void dv_abs(LightValue* result, LightValue* a) {
    if (a->type == 1) {
        int64_t x = dv_to_i64(a);
        result->type = 1;
        result->i64 = x < 0 ? -x : x;
        result->f64 = 0.0;
        result->str = NULL;
        result->boolean = 0;
    } else {
        double x = dv_to_f64(a);
        result->type = 2;
        result->i64 = 0;
        result->f64 = fabs(x);
        result->str = NULL;
        result->boolean = 0;
    }
}

void dv_pow(LightValue* result, LightValue* a, LightValue* b) {
    double x = dv_to_f64(a);
    double y = dv_to_f64(b);
    result->type = 2;
    result->i64 = 0;
    result->f64 = pow(x, y);
    result->str = NULL;
    result->boolean = 0;
}

void dv_floor(LightValue* result, LightValue* a) {
    if (a->type == 1) {
        dv_clone(result, a);
        return;
    }
    double x = dv_to_f64(a);
    result->type = 1;
    result->i64 = (int64_t)floor(x);
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

void dv_ceil(LightValue* result, LightValue* a) {
    if (a->type == 1) {
        dv_clone(result, a);
        return;
    }
    double x = dv_to_f64(a);
    result->type = 1;
    result->i64 = (int64_t)ceil(x);
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

void dv_mod(LightValue* result, LightValue* a, LightValue* b) {
    if (a->type == 1 && b->type == 1) {
        int64_t x = dv_to_i64(a);
        int64_t y = dv_to_i64(b);
        if (y == 0) {
            dv_null(result);
            return;
        }
        result->type = 1;
        result->i64 = x % y;
        result->f64 = 0.0;
        result->str = NULL;
        result->boolean = 0;
    } else {
        double x = dv_to_f64(a);
        double y = dv_to_f64(b);
        if (y == 0.0) {
            dv_null(result);
            return;
        }
        result->type = 2;
        result->i64 = 0;
        result->f64 = fmod(x, y);
        result->str = NULL;
        result->boolean = 0;
    }
}

/* ----------------------------------------------------------------
 * 数学扩展（第三批移植）
 * ---------------------------------------------------------------- */

void dv_tan(LightValue* result, LightValue* a) {
    double x = dv_to_f64(a);
    result->type = 2;
    result->i64 = 0;
    result->f64 = tan(x);
    result->str = NULL;
    result->boolean = 0;
}

void dv_asin(LightValue* result, LightValue* a) {
    double x = dv_to_f64(a);
    result->type = 2;
    result->i64 = 0;
    result->f64 = asin(x);
    result->str = NULL;
    result->boolean = 0;
}

void dv_acos(LightValue* result, LightValue* a) {
    double x = dv_to_f64(a);
    result->type = 2;
    result->i64 = 0;
    result->f64 = acos(x);
    result->str = NULL;
    result->boolean = 0;
}

void dv_atan(LightValue* result, LightValue* a) {
    double x = dv_to_f64(a);
    result->type = 2;
    result->i64 = 0;
    result->f64 = atan(x);
    result->str = NULL;
    result->boolean = 0;
}

void dv_atan2(LightValue* result, LightValue* a, LightValue* b) {
    double x = dv_to_f64(a);
    double y = dv_to_f64(b);
    result->type = 2;
    result->i64 = 0;
    result->f64 = atan2(x, y);
    result->str = NULL;
    result->boolean = 0;
}

void dv_log(LightValue* result, LightValue* a) {
    double x = dv_to_f64(a);
    result->type = 2;
    result->i64 = 0;
    result->f64 = (x > 0) ? log(x) : 0.0;
    result->str = NULL;
    result->boolean = 0;
}

void dv_log2(LightValue* result, LightValue* a) {
    double x = dv_to_f64(a);
    result->type = 2;
    result->i64 = 0;
    result->f64 = (x > 0) ? log2(x) : 0.0;
    result->str = NULL;
    result->boolean = 0;
}

void dv_log10(LightValue* result, LightValue* a) {
    double x = dv_to_f64(a);
    result->type = 2;
    result->i64 = 0;
    result->f64 = (x > 0) ? log10(x) : 0.0;
    result->str = NULL;
    result->boolean = 0;
}

void dv_exp(LightValue* result, LightValue* a) {
    double x = dv_to_f64(a);
    result->type = 2;
    result->i64 = 0;
    result->f64 = exp(x);
    result->str = NULL;
    result->boolean = 0;
}

void dv_round(LightValue* result, LightValue* a) {
    if (a->type == 1) {
        dv_clone(result, a);
        return;
    }
    double x = dv_to_f64(a);
    result->type = 1;
    result->i64 = (int64_t)round(x);
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

void dv_trunc(LightValue* result, LightValue* a) {
    if (a->type == 1) {
        dv_clone(result, a);
        return;
    }
    double x = dv_to_f64(a);
    result->type = 1;
    result->i64 = (int64_t)trunc(x);
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

void dv_sign(LightValue* result, LightValue* a) {
    if (a->type == 1) {
        int64_t x = dv_to_i64(a);
        int64_t s = (x > 0) - (x < 0);
        result->type = 1;
        result->i64 = s;
        result->f64 = 0.0;
        result->str = NULL;
        result->boolean = 0;
        return;
    }
    double x = dv_to_f64(a);
    double s = (x > 0.0) - (x < 0.0);
    result->type = 2;
    result->i64 = 0;
    result->f64 = s;
    result->str = NULL;
    result->boolean = 0;
}

void dv_hypot(LightValue* result, LightValue* a, LightValue* b) {
    double x = dv_to_f64(a);
    double y = dv_to_f64(b);
    result->type = 2;
    result->i64 = 0;
    result->f64 = hypot(x, y);
    result->str = NULL;
    result->boolean = 0;
}

void dv_degrees(LightValue* result, LightValue* a) {
    double x = dv_to_f64(a);
    result->type = 2;
    result->i64 = 0;
    result->f64 = x * (180.0 / 3.14159265358979323846);
    result->str = NULL;
    result->boolean = 0;
}

void dv_radians(LightValue* result, LightValue* a) {
    double x = dv_to_f64(a);
    result->type = 2;
    result->i64 = 0;
    result->f64 = x * (3.14159265358979323846 / 180.0);
    result->str = NULL;
    result->boolean = 0;
}

void dv_min(LightValue* result, LightValue* a, LightValue* b) {
    if (dv_promote(a, b) == 2) {
        double x = dv_to_f64(a);
        double y = dv_to_f64(b);
        result->type = 2;
        result->i64 = 0;
        result->f64 = (x < y) ? x : y;
        result->str = NULL;
        result->boolean = 0;
        return;
    }
    int64_t x = dv_to_i64(a);
    int64_t y = dv_to_i64(b);
    result->type = 1;
    result->i64 = (x < y) ? x : y;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

void dv_max(LightValue* result, LightValue* a, LightValue* b) {
    if (dv_promote(a, b) == 2) {
        double x = dv_to_f64(a);
        double y = dv_to_f64(b);
        result->type = 2;
        result->i64 = 0;
        result->f64 = (x > y) ? x : y;
        result->str = NULL;
        result->boolean = 0;
        return;
    }
    int64_t x = dv_to_i64(a);
    int64_t y = dv_to_i64(b);
    result->type = 1;
    result->i64 = (x > y) ? x : y;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

/* 辗转相除法求最大公约数 */
static int64_t _i64_gcd(int64_t a, int64_t b) {
    if (a < 0) a = -a;
    if (b < 0) b = -b;
    while (b != 0) {
        int64_t t = a % b;
        a = b;
        b = t;
    }
    return a;
}

void dv_gcd(LightValue* result, LightValue* a, LightValue* b) {
    int64_t x = dv_to_i64(a);
    int64_t y = dv_to_i64(b);
    result->type = 1;
    result->i64 = _i64_gcd(x, y);
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

void dv_lcm(LightValue* result, LightValue* a, LightValue* b) {
    int64_t x = dv_to_i64(a);
    int64_t y = dv_to_i64(b);
    int64_t g = _i64_gcd(x, y);
    int64_t m = (g == 0) ? 0 : (x / g) * y;
    if (m < 0) m = -m;
    result->type = 1;
    result->i64 = m;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

/* ================================================================
 * 比较运算
 * ================================================================ */

int dv_eq(LightValue* a, LightValue* b) {
    /* 类型感知的相等判定：
     *  - 任一为 空(null, type 0)：仅当两者皆 空 时相等，否则不等
     *    （修复：原实现对非字符串/非浮点对一律走 dv_to_i64 比较，
     *     导致 字典/对象 与 空 都转为 i64=0 而误判相等，
     *     使得 `事件 != 空` 类判断恒为假，SSE 原生 0 事件根因之一）
     *  - 同为字符串(type 3)：按内容比较
     *  - 数值类型(int=1 / float=2，含跨数值类型如 1 == 1.0)：按数值比较
     *  - 同为非数值类型：按 i64 标识比较（bool/obj 等）
     *  - 类型不同：不等
     */
    a = dv_deref(a);
    b = dv_deref(b);
    if (a->type == 0 || b->type == 0) {
        return (a->type == 0 && b->type == 0) ? 1 : 0;
    }
    if (a->type == 3 && b->type == 3) {
        return (a->str && b->str && strcmp(a->str, b->str) == 0) ||
               (!a->str && !b->str);
    }
    /* T-0956：类值 vs 类名文本/类值互比。既有光明代码写 `类型(e) == 某类`
     * （类型() 返回字符串类名，某类是类值）或 `类型(e) == "ValueError"`，
     * 两种形态都应相等；其余类型仍不等。 */
    if (a->type == LV_TYPE_CLASS || b->type == LV_TYPE_CLASS) {
        int a_ok = (a->type == LV_TYPE_CLASS || a->type == 3);
        int b_ok = (b->type == LV_TYPE_CLASS || b->type == 3);
        if (!a_ok || !b_ok) return 0;
        return strcmp(a->str ? a->str : "", b->str ? b->str : "") == 0;
    }
    /* T-0609：bytes 按长度 + memcmp 比较；bytes 与 str 恒不等（对齐 Python）。 */
    if (a->type == LV_TYPE_BYTES && b->type == LV_TYPE_BYTES) {
        if (a->i64 != b->i64) return 0;
        if (a->i64 <= 0) return 1;
        if (!a->str || !b->str) return 0;
        return memcmp(a->str, b->str, (size_t)a->i64) == 0;
    }
    if ((a->type == 1 || a->type == 2) && (b->type == 1 || b->type == 2)) {
        return dv_to_f64(a) == dv_to_f64(b);
    }
    if (a->type == b->type) {
        return dv_to_i64(a) == dv_to_i64(b);
    }
    return 0;
}

int dv_cmp(LightValue* a, LightValue* b) {
    /* 返回 -1, 0, 1 用于 <, ==, > */
    if (a->type == 3 && b->type == 3) {
        if (!a->str && !b->str) return 0;
        if (!a->str) return -1;
        if (!b->str) return 1;
        return strcmp(a->str, b->str);
    }
    double fa = dv_to_f64(a);
    double fb = dv_to_f64(b);
    if (fa < fb) return -1;
    if (fa > fb) return 1;
    return 0;
}

int dv_lt(LightValue* a, LightValue* b) { return dv_cmp(a, b) < 0; }
int dv_gt(LightValue* a, LightValue* b) { return dv_cmp(a, b) > 0; }
int dv_le(LightValue* a, LightValue* b) { return dv_cmp(a, b) <= 0; }
int dv_ge(LightValue* a, LightValue* b) { return dv_cmp(a, b) >= 0; }

/* ================================================================
 * I/O 函数
 * ================================================================ */

void dv_print(LightValue* v) {
    char* s = dv_to_string(v);
    if (s) printf("%s", s);
    fflush(stdout);
    dv_buf_free_raw(s);
}

void dv_println(LightValue* v) {
    char* s = dv_to_string(v);
    if (s) printf("%s\n", s);
    fflush(stdout);
    dv_buf_free_raw(s);
}

/* T-1126：写入错误(文本) —— 对齐 lightharness Python 腿 builtins.py 语义：
 * 写 stderr 并立即 flush（不加换行）。UTF-8 字节直写，Windows/POSIX 同口径。 */
void dv_write_error(LightValue* v) {
    char* s = dv_to_string(v);
    if (s) fprintf(stderr, "%s", s);
    fflush(stderr);
    dv_buf_free_raw(s);
}

void dv_print_int(LightValue* result, int64_t n) {
    printf("%lld\n", (long long)n);
    result->type = 1;
    result->i64 = n;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

void dv_input(LightValue* result) {
    char buf[4096];
    if (fgets(buf, sizeof(buf), stdin)) {
        size_t len = strlen(buf);
        if (len > 0 && buf[len-1] == '\n') buf[len-1] = '\0';
        if (len > 1 && buf[len-2] == '\r') buf[len-2] = '\0';
        result->type = 3;
        result->i64 = 0;
        result->f64 = 0.0;
        result->str = dv_strdup(buf);
        result->boolean = 0;
        return;
    }
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = dv_strdup("");
    result->boolean = 0;
}

/* T-1242：读取N字节(n) —— 对齐 stdlib/builtins.py sys.stdin.read(n)。
 * 从 stdin 最多读 n 个字节（原始字节流，不做换行折叠）；读满 n 或 EOF 即停。 */
void dv_read_n_bytes(LightValue* result, int64_t n) {
    if (!result) return;
    if (n < 0) n = 0;
    char* buf = (char*)malloc((size_t)n + 1);
    size_t got = 0;
    if (buf) {
        while (got < (size_t)n) {
            size_t r = fread(buf + got, 1, (size_t)n - got, stdin);
            if (r == 0) break;
            got += r;
        }
        buf[got] = '\0';
    }
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = dv_strdup(buf ? buf : "");
    result->boolean = 0;
    if (buf) free(buf);
}

/* ================================================================
 * 字符串操作
 * ================================================================ */

void dv_concat(LightValue* result, LightValue* a, LightValue* b) {
    char* sa = dv_to_string(a);
    char* sb = dv_to_string(b);
    char* r = (char*)malloc(strlen(sa) + strlen(sb) + 1);
    if (r) { sprintf(r, "%s%s", sa, sb); }
    dv_buf_free_raw(sa);
    dv_buf_free_raw(sb);
    if (r) {
        result->type = 3;
        result->i64 = 0;
        result->f64 = 0.0;
        /* R161-B（L-217）：dv_concat 结果同样是临时值（同上 dv_add_default）。 */
        result->str = dv_tmp_strdup(r);
        result->boolean = 0;
    } else {
        result->type = 3;
        result->i64 = 0;
        result->f64 = 0.0;
        result->str = dv_tmp_strdup("");
        result->boolean = 0;
    }
    free(r);
}

/* ================================================================
 * T-0609：bytes 一等值原语（LV_TYPE_BYTES = 27）
 *
 * 表示的权威长度在 i64（字节数），str 指向带头缓冲（尾 NUL，仅为兼容只读 C 串
 * 路径；内嵌 NUL 不截断）。产出值是**临时值**（ARENA，随语句出口 dv_reset 回收），
 * 逃逸到具名槽/返回值时由 L-217 各闸门按长度提升成 OWNED 副本。
 * 编码参数只接受不做转换：原生腿内部字符串恒为 UTF-8，故 encode/decode 均按
 * UTF-8 字节流原样搬（ascii/latin-1 等差异已在 docs/原生腿能力边界.md §11.2 登记）。
 * ================================================================ */

static int dv_hexval(int c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

/* 内部：把 data 的前 n 字节写成一个**新分配的临时 bytes 值**（result 必须非空）。 */
static void dv_bytes_assign(LightValue* result, const char* data, int64_t n) {
    char* buf;
    if (!result) return;
    if (n < 0) n = 0;
    buf = dv_tmp_alloc((size_t)n + 1);
    if (buf) {
        if (n > 0 && data) memcpy(buf, data, (size_t)n);
        buf[n] = '\0';
    }
    result->type = LV_TYPE_BYTES;
    result->i64 = n;
    result->f64 = 0.0;
    result->str = buf;
    result->boolean = 0;
    result->list_size = 0;
    result->list_capacity = 0;
    result->list_data = NULL;
}

int64_t dv_bytes_len(LightValue* v) {
    if (!v) return 0;
    v = dv_deref(v);
    if (v->type != LV_TYPE_BYTES) return 0;
    return v->i64 > 0 ? v->i64 : 0;
}

/* b"..." 字面量：ptr 是 codegen 常量池里的 UTF-8/原始字节，n 为编译期长度。 */
void dv_bytes_raw(LightValue* result, const char* data, int64_t n) {
    if (!result) return;
    if (!data) n = 0;
    dv_bytes_assign(result, data, n);
}

/* bytes.fromhex(hex)：对齐 CPython——忽略 ASCII 空白；奇数位 / 非法字符返回空 bytes
 * （Python 抛 ValueError；原生腿异常边界见 docs/原生腿能力边界.md §11.2）。 */
void dv_bytes_from_hex(LightValue* result, LightValue* hex) {
    const char* s = NULL;
    long long slen = 0;
    long long n = 0;
    int hi = -1;
    char* buf;
    long long i;
    if (!result) return;
    if (hex) {
        hex = dv_deref(hex);
        if (hex->type == 3 && hex->str) { s = hex->str; slen = (long long)strlen(s); }
        else if (hex->type == LV_TYPE_BYTES && hex->str) { s = hex->str; slen = hex->i64; }
    }
    if (!s || slen <= 0) { dv_bytes_assign(result, "", 0); return; }
    buf = dv_tmp_alloc((size_t)(slen / 2) + 1);
    if (!buf) { dv_bytes_assign(result, "", 0); return; }
    for (i = 0; i < slen; i++) {
        unsigned char c = (unsigned char)s[i];
        int v;
        if (c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == '\v') continue;
        v = dv_hexval((int)c);
        if (v < 0) { n = 0; hi = -1; break; }
        if (hi < 0) {
            hi = v;
        } else {
            buf[n++] = (char)((hi << 4) | v);
            hi = -1;
        }
    }
    if (hi >= 0) n = 0;
    buf[n] = '\0';
    result->type = LV_TYPE_BYTES;
    result->i64 = n;
    result->f64 = 0.0;
    result->str = buf;
    result->boolean = 0;
    result->list_size = 0;
    result->list_capacity = 0;
    result->list_data = NULL;
}

/* str.encode(enc)：原生腿 str 内部即 UTF-8 字节流 → 原样搬成 bytes。
 * bytes 入参幂等返回副本；其它类型 → 空（保持「不支持即空」的既有边界）。 */
void dv_bytes_encode(LightValue* result, LightValue* v, const char* enc) {
    (void)enc;
    if (!result) return;
    if (!v) { dv_null(result); return; }
    v = dv_deref(v);
    if (v->type == LV_TYPE_BYTES) { dv_bytes_assign(result, v->str, v->i64); return; }
    if (v->type == 3 && v->str) { dv_bytes_assign(result, v->str, (int64_t)strlen(v->str)); return; }
    dv_null(result);
}

/* bytes.decode(enc)：UTF-8 字节流原样搬成 str（不做码表转换）。
 * 非 bytes 入参 → 空，保持旧行为（str 没有 decode）。 */
void dv_bytes_decode(LightValue* result, LightValue* v, const char* enc) {
    (void)enc;
    if (!result) return;
    if (!v) { dv_null(result); return; }
    v = dv_deref(v);
    if (v->type == LV_TYPE_BYTES && v->str) {
        dv_str(result, v->str);
        return;
    }
    dv_null(result);
}

/* b[i]：0..255 整数；支持负下标（与 list/str 一致）；越界 → 空。 */
void dv_bytes_get(LightValue* result, LightValue* v, int64_t index) {
    if (!result) return;
    if (!v) { dv_null(result); return; }
    v = dv_deref(v);
    if (v->type != LV_TYPE_BYTES) { dv_null(result); return; }
    if (index < 0) index += v->i64;
    if (index < 0 || index >= v->i64 || !v->str) { dv_null(result); return; }
    result->type = 1;
    result->i64 = (int64_t)(unsigned char)v->str[index];
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
    result->list_size = 0;
    result->list_capacity = 0;
    result->list_data = NULL;
}

int64_t dv_str_len(LightValue* v) {
    if (!v) return 0;
    v = dv_deref(v);
    if (v->type == LV_TYPE_BYTES) return v->i64 > 0 ? v->i64 : 0;
    if (v->type == 3 && v->str) return (int64_t)strlen(v->str);
    return 0;
}

void dv_substr(LightValue* result, LightValue* str, int64_t start, int64_t len) {
    if (str) str = dv_deref(str);
    if (str && str->type == LV_TYPE_BYTES && str->str) {
        int64_t n = str->i64 > 0 ? str->i64 : 0;
        int64_t st = start;
        if (st < 0) st = n + st;
        if (st < 0) st = 0;
        if (st >= n) { dv_bytes_assign(result, "", 0); return; }
        int64_t en = (len < 0) ? n : st + len;
        if (en > n) en = n;
        if (en <= st) { dv_bytes_assign(result, "", 0); return; }
        dv_bytes_assign(result, str->str + st, en - st);
        return;
    }
    if (!str || str->type != 3 || !str->str) {
        dv_str(result, "");
        return;
    }
    const char* s = str->str;
    int64_t n = (int64_t)dv_utf8_char_count(s);
    int64_t st = start;
    if (st < 0) st = n + st;
    if (st < 0) st = 0;
    if (st >= n) { dv_str(result, ""); return; }
    int64_t en;
    if (len < 0) en = n;
    else en = st + len;
    if (en > n) en = n;
    if (en <= st) { dv_str(result, ""); return; }
    /* 字符偏移 -> 字节偏移 */
    size_t byte_st = dv_utf8_char_offset(s, (size_t)st);
    size_t byte_en = dv_utf8_char_offset(s, (size_t)en);
    size_t blen = byte_en - byte_st;
    char* out = dv_tmp_alloc(blen + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (out) {
        memcpy(out, s + byte_st, blen);
        out[blen] = '\0';
    }
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = out;
    result->boolean = 0;
}

int64_t dv_str_find(LightValue* str, LightValue* sub) {
    str = dv_deref(str);
    sub = dv_deref(sub);
    if (!str || !sub) return -1;
    int str_is_bytes = (str->type == LV_TYPE_BYTES);
    int sub_is_bytes = (sub->type == LV_TYPE_BYTES);
    if ((str->type != 3 && !str_is_bytes) || (sub->type != 3 && !sub_is_bytes)) return -1;
    if (!str->str || !sub->str) return -1;
    if (str_is_bytes || sub_is_bytes) {
        /* bytes.find：按字节长度在包含 NUL 的缓冲里查找，返回字节下标。 */
        int64_t slen = str_is_bytes ? str->i64 : (int64_t)strlen(str->str);
        int64_t sublen = sub_is_bytes ? sub->i64 : (int64_t)strlen(sub->str);
        if (sublen == 0) return 0;
        if (slen < sublen) return -1;
        for (int64_t i = 0; i <= slen - sublen; i++) {
            if (memcmp(str->str + i, sub->str, (size_t)sublen) == 0) return i;
        }
        return -1;
    }
    const char* found = strstr(str->str, sub->str);
    if (!found) return -1;
    /* T-0957：返回值按字符（UTF-8 码点）偏移，对齐转译腿 Python str.find 与
     * dv_substr / dv_str_rfind 的字符语义（旧实现返回字节偏移，中文文本错位）。 */
    const char* s = str->str;
    const unsigned char* p = (const unsigned char*)s;
    size_t off = 0;
    size_t target = (size_t)(found - s);
    int64_t char_off = 0;
    while (off < target) {
        size_t step = dv_utf8_seq_len(p + off);
        if (step == 0) break;
        off += step;
        char_off++;
    }
    return char_off;
}

void dv_upper(LightValue* result, LightValue* str) {
    if (str->type != 3 || !str->str) {
        dv_str(result, "");
        return;
    }
    const char* s = str->str;
    int len = (int)strlen(s);
    char* out = dv_tmp_alloc(len + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (out) {
        for (int i = 0; i < len; i++) {
            out[i] = (char)toupper((unsigned char)s[i]);
        }
        out[len] = '\0';
    }
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = out;
    result->boolean = 0;
}

void dv_lower(LightValue* result, LightValue* str) {
    if (str->type != 3 || !str->str) {
        dv_str(result, "");
        return;
    }
    const char* s = str->str;
    int len = (int)strlen(s);
    char* out = dv_tmp_alloc(len + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (out) {
        for (int i = 0; i < len; i++) {
            out[i] = (char)tolower((unsigned char)s[i]);
        }
        out[len] = '\0';
    }
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = out;
    result->boolean = 0;
}

void dv_trim(LightValue* result, LightValue* str) {
    if (str->type != 3 || !str->str) {
        dv_str(result, "");
        return;
    }
    const char* s = str->str;
    int len = (int)strlen(s);
    int start = 0;
    int end = len - 1;
    while (start < len && isspace((unsigned char)s[start])) start++;
    while (end >= start && isspace((unsigned char)s[end])) end--;
    int out_len = end - start + 1;
    char* out = dv_tmp_alloc(out_len + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (out) {
        memcpy(out, s + start, out_len);
        out[out_len] = '\0';
    }
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = out;
    result->boolean = 0;
}

void dv_str_replace(LightValue* result, LightValue* str, LightValue* old_s, LightValue* new_s) {
    if (str->type != 3 || old_s->type != 3 || new_s->type != 3 || !str->str || !old_s->str || !new_s->str) {
        dv_str(result, "");
        return;
    }
    const char* s = str->str;
    const char* old_sub = old_s->str;
    const char* new_sub = new_s->str;
    int old_len = (int)strlen(old_sub);
    int new_len = (int)strlen(new_sub);
    if (old_len == 0) {
        dv_str(result, s);
        return;
    }
    int count = 0;
    const char* p = s;
    while ((p = strstr(p, old_sub)) != NULL) {
        count++;
        p += old_len;
    }
    int out_len = (int)strlen(s) + count * (new_len - old_len);
    char* out = dv_tmp_alloc(out_len + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (!out) {
        dv_str(result, "");
        return;
    }
    char* dst = out;
    p = s;
    while (1) {
        const char* found = strstr(p, old_sub);
        if (!found) {
            strcpy(dst, p);
            break;
        }
        memcpy(dst, p, found - p);
        dst += (found - p);
        memcpy(dst, new_sub, new_len);
        dst += new_len;
        p = found + old_len;
    }
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = out;
    result->boolean = 0;
}

/* ----------------------------------------------------------------
 * 字符串扩展（第三批移植）
 * ---------------------------------------------------------------- */

void dv_str_repeat(LightValue* result, LightValue* str, LightValue* times) {
    if (str->type != 3 || !str->str) {
        dv_str(result, "");
        return;
    }
    int64_t n = dv_to_i64(times);
    if (n <= 0) {
        dv_str(result, "");
        return;
    }
    size_t len = strlen(str->str);
    if (len == 0) {
        dv_str(result, "");
        return;
    }
    /* 防止溢出：单次最大 64MB */
    if (n > (64 * 1024 * 1024) / (int64_t)len) {
        n = (64 * 1024 * 1024) / (int64_t)len;
    }
    size_t out_len = len * (size_t)n;
    char* out = dv_tmp_alloc(out_len + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (!out) {
        dv_str(result, "");
        return;
    }
    out[0] = '\0';
    for (int64_t i = 0; i < n; i++) {
        strcat(out, str->str);
    }
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = out;
    result->boolean = 0;
}

int dv_str_contains(LightValue* str, LightValue* sub) {
    /* T-1036：解引用 REF——字典/列表取出的字符串是 REF(type=8)，
     * 不解引用会导致 `.开头/.包含` 等字符串成员对子项恒假（模式校验
     * 的 $ref 前缀判断走 .开头，ref 来自 schema["$ref"] 即 REF）。 */
    str = dv_deref(str);
    sub = dv_deref(sub);
    if (!str || !sub || str->type != 3 || sub->type != 3 || !str->str || !sub->str) {
        return 0;
    }
    return strstr(str->str, sub->str) != NULL;
}

int dv_str_starts_with(LightValue* str, LightValue* prefix) {
    str = dv_deref(str);
    prefix = dv_deref(prefix);
    if (!str || !prefix || str->type != 3 || prefix->type != 3 || !str->str || !prefix->str) {
        return 0;
    }
    size_t plen = strlen(prefix->str);
    if (plen == 0) return 1;
    return strncmp(str->str, prefix->str, plen) == 0;
}

/* R127-C · S1 三内建补齐：字符判型（对齐 Python str.isalpha / str.isspace 的
 * 整串语义：非空且每个字符都通过判定，空串判假）。
 * 能力边界（如实砍线）：仅 ASCII 字母/空白判定——libc isalpha/isspace 依赖
 * locale 且对 >255 的实参未定义；Python 层对 Unicode（如 '中'.isalpha()）
 * 判真的行为原生腿不支持，调用方需知悉。
 */
static int dv_ascii_isalpha(unsigned char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z');
}

static int dv_ascii_isspace(unsigned char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\v' || c == '\f' || c == '\r';
}

int dv_str_isalpha(const char* s) {
    if (!s || !*s) return 0;
    for (; *s; s++) {
        if (!dv_ascii_isalpha((unsigned char)*s)) return 0;
    }
    return 1;
}

int dv_str_isspace(const char* s) {
    if (!s || !*s) return 0;
    for (; *s; s++) {
        if (!dv_ascii_isspace((unsigned char)*s)) return 0;
    }
    return 1;
}

/* POSIX 风格路径连接（对齐 stdlib/内置核心路径.light 的 连接路径 口径）：
 *   b 以 '/' 开头 -> 返回 b（绝对路径丢弃前面全部）；
 *   a 为空 -> 返回 b；b 为空 -> 返回 a；
 *   否则 a 去尾斜杠 + '/' + b（a 已有尾斜杠不再补）。
 */
void dv_path_join(LightValue* result, LightValue* a, LightValue* b) {
    /* T-1129：dict/列表下标取值返回 REF（type=8），路径内建必须先解引用，
     * 否则 type!=3 走空串回落（连接路径(当前, 盒["值"]) 误返回当前目录）。 */
    a = dv_deref(a);
    b = dv_deref(b);
    if (!a || a->type != 3 || !a->str) { dv_clone(result, b); return; }
    if (!b || b->type != 3 || !b->str) { dv_clone(result, a); return; }
    const char* sa = a->str;
    const char* sb = b->str;
    if (sb[0] == '/') { dv_clone(result, b); return; }
    size_t la = strlen(sa);
    size_t lb = strlen(sb);
    if (la == 0) { dv_clone(result, b); return; }
    if (lb == 0) { dv_clone(result, a); return; }
    int need_sep = (sa[la-1] != '/');
    char* out = dv_tmp_alloc(la + (need_sep ? 1 : 0) + lb + 1);   /* R161-B（L-217）：临时表 */
    if (!out) { dv_str(result, ""); return; }
    memcpy(out, sa, la);
    size_t p = la;
    if (need_sep) out[p++] = '/';
    memcpy(out + p, sb, lb);
    out[p + lb] = '\0';
    result->type = 3;
    result->i64 = 0; result->f64 = 0.0; result->boolean = 0;
    result->list_size = 0; result->list_capacity = 0; result->list_data = NULL;
    result->str = out;
}

int dv_str_ends_with(LightValue* str, LightValue* suffix) {
    str = dv_deref(str);
    suffix = dv_deref(suffix);
    if (!str || !suffix || str->type != 3 || suffix->type != 3 || !str->str || !suffix->str) {
        return 0;
    }
    size_t slen = strlen(str->str);
    size_t flen = strlen(suffix->str);
    if (flen == 0) return 1;
    if (flen > slen) return 0;
    return strcmp(str->str + (slen - flen), suffix->str) == 0;
}

int64_t dv_str_count(LightValue* str, LightValue* sub) {
    str = dv_deref(str);
    sub = dv_deref(sub);
    if (!str || !sub || str->type != 3 || sub->type != 3 || !str->str || !sub->str) {
        return 0;
    }
    size_t sub_len = strlen(sub->str);
    if (sub_len == 0) return 0;
    int64_t count = 0;
    const char* p = str->str;
    while ((p = strstr(p, sub->str)) != NULL) {
        count++;
        p += sub_len;
    }
    return count;
}

void dv_str_rjust(LightValue* result, LightValue* str, LightValue* width, LightValue* fill) {
    if (str->type != 3 || !str->str) {
        dv_str(result, "");
        return;
    }
    int64_t w = dv_to_i64(width);
    size_t len = strlen(str->str);
    if ((int64_t)len >= w) {
        dv_str(result, str->str);
        return;
    }
    char fc = ' ';
    if (fill && fill->type == 3 && fill->str && fill->str[0]) {
        fc = fill->str[0];
    }
    int64_t pad = w - (int64_t)len;
    char* out = dv_tmp_alloc((size_t)w + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (!out) { dv_str(result, str->str); return; }
    memset(out, fc, (size_t)pad);
    strcpy(out + pad, str->str);
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = out;
    result->boolean = 0;
}

void dv_str_ljust(LightValue* result, LightValue* str, LightValue* width, LightValue* fill) {
    if (str->type != 3 || !str->str) {
        dv_str(result, "");
        return;
    }
    int64_t w = dv_to_i64(width);
    size_t len = strlen(str->str);
    if ((int64_t)len >= w) {
        dv_str(result, str->str);
        return;
    }
    char fc = ' ';
    if (fill && fill->type == 3 && fill->str && fill->str[0]) {
        fc = fill->str[0];
    }
    int64_t pad = w - (int64_t)len;
    char* out = dv_tmp_alloc((size_t)w + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (!out) { dv_str(result, str->str); return; }
    strcpy(out, str->str);
    memset(out + len, fc, (size_t)pad);
    out[w] = '\0';
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = out;
    result->boolean = 0;
}

void dv_str_center(LightValue* result, LightValue* str, LightValue* width, LightValue* fill) {
    if (str->type != 3 || !str->str) {
        dv_str(result, "");
        return;
    }
    int64_t w = dv_to_i64(width);
    size_t len = strlen(str->str);
    if ((int64_t)len >= w) {
        dv_str(result, str->str);
        return;
    }
    char fc = ' ';
    if (fill && fill->type == 3 && fill->str && fill->str[0]) {
        fc = fill->str[0];
    }
    int64_t total = w - (int64_t)len;
    int64_t left = total / 2;
    int64_t right = total - left;
    char* out = dv_tmp_alloc((size_t)w + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (!out) { dv_str(result, str->str); return; }
    memset(out, fc, (size_t)left);
    strcpy(out + left, str->str);
    memset(out + left + len, fc, (size_t)right);
    out[w] = '\0';
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = out;
    result->boolean = 0;
}

void dv_str_reverse(LightValue* result, LightValue* str) {
    if (str->type != 3 || !str->str) {
        dv_str(result, "");
        return;
    }
    size_t len = strlen(str->str);
    char* out = dv_tmp_alloc(len + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (!out) { dv_str(result, ""); return; }
    for (size_t i = 0; i < len; i++) {
        out[i] = str->str[len - 1 - i];
    }
    out[len] = '\0';
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = out;
    result->boolean = 0;
}

/* ================================================================
 * 列表操作
 * ================================================================ */

/* 列表初始化辅助函数 */
static void dv_list_init_internal(LightValue* result, int capacity) {
    result->type = 4;  /* LIST 类型 */
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
    result->list_size = 0;
    result->list_capacity = capacity > 0 ? capacity : 4;
    result->list_data = (struct LightValue**)malloc(result->list_capacity * sizeof(LightValue*));
    for (int i = 0; i < result->list_capacity; i++) {
        result->list_data[i] = NULL;
    }
}

/* 列表增长辅助函数 */
static void dv_list_grow(LightValue* list) {
    if (!list || list->type != 4) return;
    int new_capacity = list->list_capacity * 2;
    struct LightValue** new_data = (struct LightValue**)malloc(new_capacity * sizeof(LightValue*));
    for (int i = 0; i < list->list_size; i++) {
        new_data[i] = list->list_data[i];
    }
    for (int i = list->list_size; i < new_capacity; i++) {
        new_data[i] = NULL;
    }
    free(list->list_data);
    list->list_data = new_data;
    list->list_capacity = new_capacity;
}

/* 列表添加元素辅助函数 */
static void dv_list_add_internal(LightValue* list, LightValue* elem) {
    if (!list || list->type != 4 || !elem) return;
    if (list->list_size >= list->list_capacity) {
        dv_list_grow(list);
    }
    if (list->list_size < list->list_capacity) {
        list->list_data[list->list_size] = elem;
        list->list_size++;
    }
}

void dv_list_new(LightValue* result) {
    dv_list_init_internal(result, 4);
}

/* 遍历取值：list(type=4) 按索引取元素；dict(type=7) 取第 i 个键（list_data[2*i]）。
   供 _gen_typed_foreach 使用——旧实现只走 dv_list_len/dv_list_get，dict 遍历恒为 0 次。 */
void dv_foreach_get(LightValue* result, LightValue* v, int64_t i) {
    if (!result) return;
    dv_null(result);
    if (!v) return;
    v = dv_deref(v);  /* 跟随 REF（dict 索引取值返回 REF），否则 dict 内数组/列表遍历取到 null */
    if (v->type == 4 && v->list_data) {
        if (i >= 0 && i < v->list_size && v->list_data[i]) dv_clone(result, v->list_data[i]);
    } else if (v->type == 7 && v->list_data) {
        if (i >= 0 && i < v->list_size && v->list_data[2 * i]) dv_clone(result, v->list_data[2 * i]);
    }
}

int64_t dv_list_len(LightValue* v) {
    if (v->type != 4) return 0;
    return v->list_size;
}

int64_t dv_len(LightValue* v) {
    v = dv_deref(v);
    if (v->type == 3) {
        const char* s = v->str ? v->str : "";
        if (strncmp(s, "dict:", 5) == 0) {
            return atoll(s + 5);
        }
        /* 按 Unicode 字符计数，与 src 后端（Python len）语义一致 */
        return (int64_t)dv_utf8_char_count(s);
    }
    if (v->type == 4) {
        return v->list_size;
    }
    if (v->type == 7) {
        /* DICT: list_size 是键值对数量 */
        return v->list_size;
    }
    if (v->type == LV_TYPE_TUPLE) {
        return v->list_size;
    }
    /* T-0609：bytes 的 长 = 字节数（不是字符数，也不看 NUL）。 */
    if (v->type == LV_TYPE_BYTES) {
        return v->i64 > 0 ? v->i64 : 0;
    }
    return 0;
}

void dv_list_get(LightValue* result, LightValue* list, int64_t index) {
    list = dv_deref(list);
    if (list->type != 4) {
        dv_null(result);
        return;
    }
    if (index < 0 || index >= list->list_size) {
        dv_null(result);
        return;
    }
    LightValue* elem = list->list_data[index];
    if (elem) {
        dv_clone(result, elem);
    } else {
        dv_null(result);
    }
}

/* R139-C：模式匹配 `*余` 余项模式需要「切片」：把序列 [start, end) 区间拷成新列表。
   同时服务列表（type=4）与元组（LV_TYPE_TUPLE）的 rest 模式——Python 里 `*余`
   绑定到的就是一个 list，故产物统一是 type=4 列表（与 Python 语义一致）。 */
/* 前向声明：dv_list_slice 在 dv_list_append 定义之前使用它（避免隐式声明冲突）。 */
void dv_list_append(LightValue* result, LightValue* list, LightValue* elem);
void dv_list_slice(LightValue* result, LightValue* seq, int64_t start, int64_t end) {
    seq = dv_deref(seq);
    if ((seq->type != 4 && seq->type != LV_TYPE_TUPLE) || !seq->list_data) {
        dv_null(result);
        return;
    }
    int64_t n = seq->list_size;
    if (start < 0) start = 0;
    if (end > n) end = n;
    if (start > end) start = end;
    for (int64_t k = start; k < end; k++) {
        LightValue* e = seq->list_data[k];
        if (e) {
            LightValue ec = {0};
            dv_clone(&ec, e);
            dv_list_append(result, result, &ec);
        } else {
            LightValue nul = {0};
            dv_null(&nul);
            dv_list_append(result, result, &nul);
        }
    }
}

/* 解引用 REF 并把实际值复制到 result（供 codegen 索引前统一 deref，避免
   REF 字符串/列表因 type=8 被索引逻辑误判走错分支——dict 索引取值返回 REF，
   再对其做字符串/列表索引时 type 判断需先解引用） */
void dv_deref_value(LightValue* result, LightValue* v) {
    if (!result) return;
    if (!v) { dv_null(result); return; }
    LightValue* real = dv_deref(v);
    if (real != v) {
        dv_clone(result, real);
    } else if (v->type == 4) {
        /* L-229b：LIST 解引用必须深拷出独立 list_data。原 `*result = *v` 浅拷
         * 与源（常为全局 _结果槽表）共享 list_data 指针；协程帧拆除时 locals
         * 循环对每个槽调 dv_free，会连带 free 全局 list_data → 下次全局 append
         * 写已释放数组即 heap-use-after-free（实测第二次 选择睡眠 开槽 时 SIGSEGV）。
         * dv_clone 对 LIST 递归深拷，临时槽独占自己的 list_data，与源彻底解耦。 */
        dv_clone(result, v);
    } else {
        *result = *v;
        if ((v->type == 3 || v->type == LV_TYPE_DECIMAL) && v->str) {
            /* R161-B（L-217，P2 路径）：只读内置实参解引用产的串只活一条内置调用，
             * 属**非逃逸临时值** → 走临时表（设计 §6.2「非逃逸（留 ARENA）」）。 */
            result->str = dv_tmp_strdup(v->str);
        } else if (v->type == LV_TYPE_BYTES && v->str) {
            /* T-0609：bytes 同理复制成临时副本（按长度），避免临时槽清扫把具名槽的
             * OWNED 缓冲 free 掉造成悬空。 */
            long long _bn = v->i64 > 0 ? v->i64 : 0;
            char* _nb = dv_tmp_alloc((size_t)_bn + 1);
            if (_nb) {
                if (_bn) memcpy(_nb, v->str, (size_t)_bn);
                _nb[_bn] = '\0';
            }
            result->str = _nb;
        }
        /* R161 收口回退（2026-10-21）：R161-C（L-231）曾在此对 FUNCTION 追加
         * `dv_clone` 深拷闭包，修协程里「形参槽 vs 解引用临时槽」的 DvClosure
         * 双 free（实测 0xC0000374）。回退原因（0.82 双树 IR 对拍 + 插桩 trace
         * 实证）：该深拷使**每次**函数值解引用都克隆出新 DvClosure + 新 env
         * 数组，而源 env 永远 pristine；闭包对捕获容器的跨调用修改依赖段函数
         * 出口的 env 写回（写回只落在当次克隆体的 env 上，原 env 不变）⇒
         * 缓存/记忆化闭包永久 miss（test_R130_对象池缓存_原生腿 4 项全红），
         * 且每调多漏一份 DvClosure+env、多一次 O(N) env 拷贝。
         * 双 free 改由两道既有机制覆盖（无需本分支）：
         *   ① R161-C L-230：协程 prologue 把 args[i] 拷进 locals[形参] 后
         *      `dv_null` 置空 args[i]（所有权移交，dv_coro_free 的 args 循环成
         *      no-op，不会与 locals[形参] 双 free）；
         *   ② R161-C 同轮：`dv_coro_free` 对 locals 槽做 O(n²) 载荷指针去重
         *      （形参槽与解引用临时槽同 str ⇒ 后者置空，只释放一次）。
         * 回退后恢复 R160 语义：函数值解引用 = 浅拷结构体（R130-A 契约：
         * 堆负载共享、env 数组归闭包自身）。 */
    }
}

void dv_str_get(LightValue* result, LightValue* str_val, int64_t index) {
    if (!str_val || str_val->type != 3) {
        dv_null(result);
        return;
    }
    const char* s = str_val->str ? str_val->str : "";
    size_t nchars = dv_utf8_char_count(s);
    int64_t idx = index;
    if (idx < 0) idx += (int64_t)nchars;
    if (idx < 0 || idx >= (int64_t)nchars) {
        dv_null(result);
        return;
    }
    /* 第 idx 个字符按 Unicode 取字节，与 src 后端（Python 下标）语义一致 */
    size_t off = dv_utf8_char_offset(s, (size_t)idx);
    const unsigned char* p = (const unsigned char*)(s + off);
    size_t cl = dv_utf8_seq_len(p);
    size_t slen = strlen(s);
    char buf[5];
    size_t k = 0;
    while (k < cl && off + k < slen) { buf[k] = s[off + k]; k++; }
    buf[k] = '\0';
    dv_str(result, buf);
}

/* 列表操作：基于动态数组实现 */

void dv_list_append(LightValue* result, LightValue* list, LightValue* elem) {
    if (!result) return;

    /* 跟随 REF：如果 result 或 list 是 REF，找到实际目标 */
    LightValue* result_real = dv_deref(result);
    LightValue* list_real = dv_deref(list);

    /* 选择修改目标：优先 result_real（原地修改） */
    LightValue* target = (result_real == list_real) ? result_real : list_real;

    if (target->type != 4) {
        dv_list_new(target);
    }

    if (target->list_size >= target->list_capacity) {
        int new_cap = target->list_capacity * 2;
        if (new_cap < 4) new_cap = 4;
        LightValue** new_data = (LightValue**)realloc(target->list_data, new_cap * sizeof(LightValue*));
        if (!new_data) return;
        target->list_data = new_data;
        target->list_capacity = new_cap;
    }

    LightValue* elem_copy = (LightValue*)malloc(sizeof(LightValue));
    if (elem_copy) {
        dv_clone(elem_copy, elem);
        target->list_data[target->list_size] = elem_copy;
        target->list_size++;
    }

    /* 如果 result 是 REF，不需要更新 result（REF 指向 target，已自动反映修改） */
    /* 如果 result 不是 REF 且 != target，需要把结果复制到 result */
    if (result->type != 8 && result != target) {
        dv_clone(result, target);
    }
}

void dv_list_clear(LightValue* result, LightValue* list) {
    if (result == list) {
        /* 清空当前列表 */
        for (int i = 0; i < list->list_size; i++) {
            if (list->list_data[i]) {
                dv_free(list->list_data[i]);
                free(list->list_data[i]);
                list->list_data[i] = NULL;
            }
        }
        list->list_size = 0;
    } else {
        dv_list_new(result);
    }
}

void dv_list_set(LightValue* result, LightValue* list, int64_t index, LightValue* elem) {
    if (list->type != 4 || index < 0 || index >= list->list_size) {
        dv_clone(result, list);
        return;
    }
    
    /* 复制列表 */
    LightValue* new_list = (LightValue*)malloc(sizeof(LightValue));
    if (!new_list) { dv_clone(result, list); return; }
    
    dv_list_init_internal(new_list, list->list_capacity);
    for (int i = 0; i < list->list_size; i++) {
        LightValue* copy = (LightValue*)malloc(sizeof(LightValue));
        if (i == index && elem) {
            dv_clone(copy, elem);
        } else {
            dv_clone(copy, list->list_data[i]);
        }
        dv_list_add_internal(new_list, copy);
    }
    
    result->type = 4;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
    result->list_size = new_list->list_size;
    result->list_capacity = new_list->list_capacity;
    result->list_data = new_list->list_data;
    free(new_list);
}

void dv_list_insert(LightValue* result, LightValue* list, int64_t index, LightValue* elem) {
    if (list->type != 4) {
        dv_list_new(result);
        return;
    }
    
    if (index < 0) index = 0;
    if (index > list->list_size) index = list->list_size;
    
    /* 复制列表 */
    LightValue* new_list = (LightValue*)malloc(sizeof(LightValue));
    if (!new_list) { dv_clone(result, list); return; }
    
    dv_list_init_internal(new_list, list->list_capacity + 1);
    for (int i = 0; i < list->list_size; i++) {
        if (i == index) {
            LightValue* copy = (LightValue*)malloc(sizeof(LightValue));
            dv_clone(copy, elem);
            dv_list_add_internal(new_list, copy);
        }
        LightValue* copy = (LightValue*)malloc(sizeof(LightValue));
        dv_clone(copy, list->list_data[i]);
        dv_list_add_internal(new_list, copy);
    }
    if (index >= list->list_size) {
        LightValue* copy = (LightValue*)malloc(sizeof(LightValue));
        dv_clone(copy, elem);
        dv_list_add_internal(new_list, copy);
    }
    
    result->type = 4;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
    result->list_size = new_list->list_size;
    result->list_capacity = new_list->list_capacity;
    result->list_data = new_list->list_data;
    free(new_list);
}

void dv_list_remove(LightValue* result, LightValue* list, int64_t index) {
    if (list->type != 4 || index < 0 || index >= list->list_size) {
        dv_clone(result, list);
        return;
    }
    
    /* 复制列表（跳过要删除的元素） */
    LightValue* new_list = (LightValue*)malloc(sizeof(LightValue));
    if (!new_list) { dv_clone(result, list); return; }
    
    dv_list_init_internal(new_list, list->list_capacity);
    for (int i = 0; i < list->list_size; i++) {
        if (i == index) continue;
        LightValue* copy = (LightValue*)malloc(sizeof(LightValue));
        dv_clone(copy, list->list_data[i]);
        dv_list_add_internal(new_list, copy);
    }
    
    result->type = 4;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
    result->list_size = new_list->list_size;
    result->list_capacity = new_list->list_capacity;
    result->list_data = new_list->list_data;
    free(new_list);
}

/* 列表弹出：返回移除指定下标元素后的新列表（index<0 表示末尾，默认弹尾）。
 * 数据结构轻量.light 的 `列表弹出(己.数据)` 用法是「先取值、后弹出、弃返回值」，
 * 返回值即新列表，由调用方写回接收者（与 dv_list_remove 同语义）。
 */
void dv_list_pop(LightValue* result, LightValue* list, int64_t index) {
    if (list->type != 4 || list->list_size == 0) {
        dv_clone(result, list);
        return;
    }
    int64_t idx = index;
    if (idx < 0) idx = list->list_size - 1;
    dv_list_remove(result, list, idx);
}

int64_t dv_list_index_of(LightValue* list, LightValue* elem) {
    if (list->type != 4 || !elem) return -1;
    
    for (int i = 0; i < list->list_size; i++) {
        LightValue* e = list->list_data[i];
        if (e && dv_eq(e, elem)) {
            return i;
        }
    }
    return -1;
}

static int64_t dv_dict_find(LightValue* dict, LightValue* key);

int64_t dv_list_contains(LightValue* list, LightValue* elem) {
    /* `.包含(x)` 是多态成员判断：list 查元素、dict 查键、str 查子串。
     * 之前只走 dv_list_index_of（type!=4 直接返 -1），导致 响应.包含("流响应")
     * 恒为假，SSE 流响应分支永远进不去。 */
    if (!list || !elem) return 0;
    list = dv_deref(list);
    elem = dv_deref(elem);
    if (list->type == 7) {
        return dv_dict_find(list, elem) >= 0 ? 1 : 0;
    }
    if (list->type == 4) {
        return dv_list_index_of(list, elem) >= 0 ? 1 : 0;
    }
    if (list->type == 3) {
        return dv_str_contains(list, elem) ? 1 : 0;
    }
    return 0;
}

void dv_list_reverse(LightValue* result, LightValue* list) {
    if (list->type != 4) {
    list = dv_deref(list);
    /* R13A（R12C-L2239）：字符串接收者多态兜底——builtin 反转 此前只接
     * dv_list_reverse，字符串链式调用返回空列表（实为分派缺失）。 */
    if (list->type == 3) {
        dv_str_reverse(result, list);
        return;
    }
        dv_list_new(result);
        return;
    }
    
    LightValue* new_list = (LightValue*)malloc(sizeof(LightValue));
    if (!new_list) { dv_clone(result, list); return; }
    
    dv_list_init_internal(new_list, list->list_capacity);
    for (int i = list->list_size - 1; i >= 0; i--) {
        LightValue* copy = (LightValue*)malloc(sizeof(LightValue));
        dv_clone(copy, list->list_data[i]);
        dv_list_add_internal(new_list, copy);
    }
    
    result->type = 4;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
    result->list_size = new_list->list_size;
    result->list_capacity = new_list->list_capacity;
    result->list_data = new_list->list_data;
    free(new_list);
}

static int cmp_dv(const void* a, const void* b) {
    LightValue* va = *(LightValue**)a;
    LightValue* vb = *(LightValue**)b;
    if (!va && !vb) return 0;
    if (!va) return -1;
    if (!vb) return 1;
    char* sa = dv_to_string(va);
    char* sb = dv_to_string(vb);
    int cmp = strcmp(sa ? sa : "", sb ? sb : "");
    dv_buf_free_raw(sa);
    dv_buf_free_raw(sb);
    return cmp;
}

void dv_list_sort(LightValue* result, LightValue* list) {
    if (list->type != 4 || list->list_size <= 1) {
        dv_clone(result, list);
        return;
    }
    
    LightValue* new_list = (LightValue*)malloc(sizeof(LightValue));
    if (!new_list) { dv_clone(result, list); return; }
    
    dv_list_init_internal(new_list, list->list_capacity);
    for (int i = 0; i < list->list_size; i++) {
        LightValue* copy = (LightValue*)malloc(sizeof(LightValue));
        dv_clone(copy, list->list_data[i]);
        dv_list_add_internal(new_list, copy);
    }
    
    qsort(new_list->list_data, new_list->list_size, sizeof(LightValue*), cmp_dv);
    
    result->type = 4;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
    result->list_size = new_list->list_size;
    result->list_capacity = new_list->list_capacity;
    result->list_data = new_list->list_data;
    free(new_list);
}

void dv_str_split(LightValue* result, LightValue* str, LightValue* delim) {
    if (str->type != 3 || delim->type != 3 || !str->str || !delim->str) {
        dv_list_new(result);
        return;
    }
    const char* s = str->str;
    const char* d = delim->str;
    int d_len = (int)strlen(d);
    
    int count = 1;
    const char* p = s;
    if (d_len > 0) {
        while ((p = strstr(p, d)) != NULL) {
            count++;
            p += d_len;
        }
    }
    
    /* 创建 type=4 的列表 */
    LightValue* list = (LightValue*)malloc(sizeof(LightValue));
    if (!list) {
        dv_list_new(result);
        return;
    }
    dv_list_init_internal(list, count > 4 ? count : 4);
    
    p = s;
    for (int i = 0; i < count; i++) {
        const char* end;
        if (d_len > 0 && i < count - 1) {
            end = strstr(p, d);
        } else {
            end = p + strlen(p);
        }
        int part_len = (int)(end - p);
        char* part = (char*)malloc(part_len + 1);
        if (part) {
            memcpy(part, p, part_len);
            part[part_len] = '\0';
        }
        
        LightValue* elem = (LightValue*)malloc(sizeof(LightValue));
        if (elem) {
            dv_str(elem, part ? part : "");
            dv_list_add_internal(list, elem);
        }
        if (part) free(part);
        p = end + d_len;
    }
    
    result->type = 4;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
    result->list_size = list->list_size;
    result->list_capacity = list->list_capacity;
    result->list_data = list->list_data;
    free(list);
}

/* _light_bytes_split(内容, 分隔) —— R122-A1：补齐原生腿缺口。
 *
 * 由来：stdlib/字节缓冲.light 用编译器内嵌 helper `_light_bytes_split` 做分帧
 * （光明 parser 会拒绝 `b'...'.split(...)` 这种「bytes 字面量后跟 .方法」的成员
 * 调用，见 R72-E · L-175），转译腿在 src/code_generator.py:1483 把它 emit 进产物，
 * 而原生腿此前**完全没有对应实现** ⇒ 编译报「未定义的段落：_light_bytes_split」。
 *
 * 语义**严格对齐**转译腿 helper（src/code_generator.py:1483）：
 *   - _b 或 _sep 非 bytes，或 _sep 为空 → 返回只含 _b 一个元素的列表 [_b]
 *     （注意与 dv_str_split 的「返回空列表」不同，别照抄）；
 *   - 否则按 _sep 逐字节切分，返回元素为 bytes 的列表（不含分隔符，尾部空段保留）。
 *
 * ⚠️ 原生腿无一等 bytes 类型：字节串字面量 b"..." 落成 STRING（type=3），str 字段
 * 保存原始字节（UTF-8），故「按字节切分」= 对 str 做 strstr 式切分，与 Python
 * bytes.split 的字节语义一致。已知边界：**C 字符串不能承载内嵌 NUL**（\x00 会被
 * 当串尾截断）——这是原生腿 STRING 的既有边界，已在 docs/原生腿能力边界.md 登记。 */
void dv_bytes_split(LightValue* result, LightValue* buf, LightValue* sep) {
    LightValue* b;
    LightValue* s;
    int is_bytes;
    const char* base = NULL;
    long long blen = 0;
    const char* delim = NULL;
    long long d_len = 0;
    long long p = 0;

    if (!result) return;
    dv_list_new(result);
    if (!buf || !sep) return;

    b = dv_deref(buf);
    s = dv_deref(sep);

    /* T-0609：bytes(27) 与 STR(3) 都接受（b"..." 已不再落 STR）；分段类型跟随入参，
     * 与原表示保持兼容。非 bytes/str、空分隔 → [原内容]（宽容不炸，与 Python
     * bytes.split 空分隔抛 ValueError 的口径不同——转译腿 helper 就是这么写的）。 */
    if (!(b->type == 3 || b->type == LV_TYPE_BYTES) ||
        !(s->type == 3 || s->type == LV_TYPE_BYTES)) {
        LightValue only;
        if (b->type == 3) dv_str(&only, b->str ? b->str : "");
        else dv_clone(&only, b);
        dv_list_append(result, result, &only);
        dv_free(&only);
        return;
    }

    is_bytes = (b->type == LV_TYPE_BYTES);
    base = b->str ? b->str : "";
    blen = (b->type == LV_TYPE_BYTES) ? (b->i64 > 0 ? b->i64 : 0) : (long long)strlen(base);
    delim = s->str ? s->str : "";
    d_len = (s->type == LV_TYPE_BYTES) ? (s->i64 > 0 ? s->i64 : 0) : (long long)strlen(delim);

    if (d_len <= 0) {
        LightValue only;
        if (is_bytes) dv_bytes_assign(&only, base, blen);
        else dv_str(&only, base);
        dv_list_append(result, result, &only);
        dv_free(&only);
        return;
    }

    while (p + d_len <= blen) {
        long long hit = -1;
        long long k;
        for (k = p; k + d_len <= blen; k++) {
            if (memcmp(base + k, delim, (size_t)d_len) == 0) { hit = k; break; }
        }
        if (hit < 0) break;
        {
            long long seg_len = hit - p;
            LightValue seg;
            if (is_bytes) {
                dv_bytes_assign(&seg, base + p, seg_len);
            } else {
                char* part = (char*)malloc((size_t)seg_len + 1);
                if (!part) break;
                memcpy(part, base + p, (size_t)seg_len);
                part[seg_len] = '\0';
                dv_str(&seg, part);
                free(part);
            }
            dv_list_append(result, result, &seg);
            dv_free(&seg);
        }
        p = hit + d_len;
    }
    /* 尾段恒存在：b"a\nb" → [b"a", b"b"]；b"a\n" → [b"a", b""]；b"" → [b""] */
    {
        LightValue tail;
        if (is_bytes) dv_bytes_assign(&tail, base + p, blen - p);
        else dv_str(&tail, base + p);
        dv_list_append(result, result, &tail);
        dv_free(&tail);
    }
}

/* ================================================================
 * 字典操作 (type=7 DICT)
 * 字典存储格式: list_data = [key1*, val1*, key2*, val2*, ...]
 * list_size = 键值对数量, list_capacity = 已分配容量（对数）
 * 使用堆分配的 LightValue* 存储键值，使字典值（如列表）可被原地修改
 * ================================================================ */

void dv_dict_new(LightValue* result) {
    result->type = 7;  /* DICT 类型 */
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
    result->list_size = 0;
    result->list_capacity = 8;
    result->list_data = (struct LightValue**)calloc(result->list_capacity * 2, sizeof(LightValue*));
}

int64_t dv_dict_len(LightValue* v) {
    if (v->type != 7) return 0;
    return v->list_size;
}

/* 内部：查找键的位置，返回键值对索引，-1 表示未找到 */
static int64_t dv_dict_find(LightValue* dict, LightValue* key) {
    dict = dv_deref(dict);
    key = dv_deref(key);
    if (!dict || dict->type != 7 || !dict->list_data) return -1;
    /* T-1319 快路径：字符串键直接按字节比对（不分配临时字符串）。
     * 大字典解析/插入时旧实现对每个候选键都 dv_value_to_string + dv_free，
     * 2000 条键的解析退化为 O(n²) 次堆分配。 */
    if (key->type == 3) {
        const char* kc = key->str ? key->str : "";
        size_t kl = strlen(kc);
        for (int64_t i = 0; i < dict->list_size; i++) {
            LightValue* stored_key = dict->list_data[2 * i];
            if (!stored_key) continue;
            LightValue* sk = dv_deref(stored_key);
            if (sk && sk->type == 3) {
                const char* sc = sk->str ? sk->str : "";
                if (strlen(sc) == kl && memcmp(sc, kc, kl) == 0) return i;
                continue;
            }
            LightValue stored_key_str;
            dv_value_to_string(&stored_key_str, stored_key);
            const char* s = stored_key_str.str ? stored_key_str.str : "";
            int eq = (strlen(s) == kl && memcmp(s, kc, kl) == 0);
            dv_free(&stored_key_str);
            if (eq) return i;
        }
        return -1;
    }
    LightValue key_str;
    dv_value_to_string(&key_str, key);
    const char* key_cstr = key_str.str ? key_str.str : "";
    int key_len = (int)strlen(key_cstr);
    for (int64_t i = 0; i < dict->list_size; i++) {
        LightValue* stored_key = dict->list_data[2 * i];
        if (!stored_key) continue;
        LightValue stored_key_str;
        dv_value_to_string(&stored_key_str, stored_key);
        const char* sk = stored_key_str.str ? stored_key_str.str : "";
        int sklen = (int)strlen(sk);
        if (sklen == key_len && strncmp(sk, key_cstr, key_len) == 0) {
            dv_free(&stored_key_str);
            dv_free(&key_str);
            return i;
        }
        dv_free(&stored_key_str);
    }
    dv_free(&key_str);
    return -1;
}

static void dv_set_ref(LightValue* result, LightValue* real);

void dv_dict_set(LightValue* result, LightValue* dict, LightValue* key, LightValue* value) {
    /* T-1341：REF 目标写透。`字典设置(对象.字典字段, 键, 值)` 经 _store_dv 拿到的是
       指向真实字典的 REF 句柄（type=8），旧实现把句柄当“非字典”并 dv_dict_new 覆盖
       临时槽，写入丢在原字典之外（会话注册表字段丢键）。这里与 dv_index_set 的 REF
       路径同口径：改真实字典，result 维持 REF→real。 */
    if (dict && dict->type == 8) {
        LightValue* real = dv_deref(dict);
        if (real && real->type == 7) {
            if (result == dict) {
                LightValue tmp;
                dv_dict_set(&tmp, real, key, value);
                dv_set_ref(result, real);
                return;
            }
            dv_dict_set(result, real, key, value);
            return;
        }
    }
    /* 如果 result == dict（原地修改），直接修改 dict */
    LightValue* target = (result == dict) ? result : dict;

    if (target->type != 7) {
        /* 不是字典类型，创建新字典 */
        dv_dict_new(result);
        target = result;
    }

    /* 跟随 REF，避免将 REF 存入字典 */
    key = dv_deref(key);
    value = dv_deref(value);

    /* 查找键 */
    int64_t idx = dv_dict_find(target, key);

    if (idx >= 0) {
        /* 键存在，替换值 */
        LightValue* old_val = target->list_data[2 * idx + 1];
        /* R12B：REF 写透后回写同一存储 → no-op。
           dv_index_set 对 REF 句柄就地改写 real 后仍把 result 保持为指向
           real 的 REF，外层链回写会再对本键赋同一个 real —— 若按常规路径
           free(old_val) 再 clone(value) 会先释放 real 再读它（UAF）。 */
        if (old_val && dv_deref(value) == old_val) {
            if (result != target) dv_clone(result, target);
            return;
        }
        if (old_val) {
            dv_free(old_val);
            free(old_val);
        }
        /* 堆分配新值并深拷贝（对于列表会复制 list_data） */
        LightValue* new_val = (LightValue*)malloc(sizeof(LightValue));
        if (new_val) {
            /* L-204：存入的值做深拷贝——嵌套 dict 若浅拷贝会与外层共享 list_data，
               内层临时 dict 被 dv_free 深释放后外层悬空导致键/值读回错乱。 */
            dv_deep_clone(new_val, value);
            target->list_data[2 * idx + 1] = new_val;
        }
    } else {
        /* 键不存在，新增键值对 */
        if (target->list_size >= target->list_capacity) {
            int new_cap = target->list_capacity * 2;
            if (new_cap < 8) new_cap = 8;
            struct LightValue** new_data = (struct LightValue**)realloc(target->list_data, new_cap * 2 * sizeof(LightValue*));
            if (!new_data) {
                if (result != target) dv_clone(result, target);
                return;
            }
            /* 初始化新槽位为 NULL */
            for (int i = target->list_capacity * 2; i < new_cap * 2; i++) {
                new_data[i] = NULL;
            }
            target->list_data = new_data;
            target->list_capacity = new_cap;
        }
        /* 堆分配键和值 */
        LightValue* new_key = (LightValue*)malloc(sizeof(LightValue));
        LightValue* new_val = (LightValue*)malloc(sizeof(LightValue));
        if (new_key && new_val) {
            /* L-204：同「替换值」分支，插入的键/值都做深拷贝，杜绝共享 list_data 悬空。 */
            dv_deep_clone(new_key, key);
            dv_deep_clone(new_val, value);
            target->list_data[2 * target->list_size] = new_key;
            target->list_data[2 * target->list_size + 1] = new_val;
            target->list_size++;
        } else {
            if (new_key) free(new_key);
            if (new_val) free(new_val);
        }
    }

    /* 如果 result != target，需要把结果复制到 result */
    if (result != target) {
        dv_clone(result, target);
    }
}

void dv_dict_get(LightValue* result, LightValue* dict, LightValue* key) {
    /* R12B：REF 解引用——dv_list_get 已 deref 而此处缺失；dict 内嵌 dict
       时 `字典获取(字典获取(外,"k"), "x")` 的内层结果是 REF（type=8），
       不解引用会被误判为非字典返回空。 */
    dict = dv_deref(dict);
    /* T-1139：键同样要解 REF —— `类实例.字段` 读回是 REF，直接拿去做键
       （`字典[己.字段]`）会查不到，表现为句柄表取空/静默返回 null。 */
    key = dv_deref(key);
    if (dict->type != 7) {
        dv_null(result);
        return;
    }
    int64_t idx = dv_dict_find(dict, key);
    if (idx < 0) {
        dv_null(result);
        return;
    }
    LightValue* stored_val = dict->list_data[2 * idx + 1];
    if (!stored_val) {
        dv_null(result);
        return;
    }
    /* 返回 REF 引用，指向字典内部存储的值
       使原地修改（如 dv_list_append）通过 dv_deref 直接作用于 stored_val */
    result->type = 8;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = (char*)stored_val;
    result->boolean = 0;
    result->list_size = 0;
    result->list_capacity = 0;
    result->list_data = NULL;
}

/* 3 参 字典获取（T7D 新增）：键缺失时返回默认值（dv_dict_get 仅 2 参、缺失给空）。
   Python dict.get(key, default) 语义；默认值经 dv_clone 拷贝避免与调用侧槽位共享。 */
void dv_dict_get_def(LightValue* result, LightValue* dict, LightValue* key, LightValue* def) {
    dict = dv_deref(dict);
    key = dv_deref(key);
    if (!dict || dict->type != 7 || dv_dict_find(dict, key) < 0) {
        if (def && def->type != 0) {
            dv_clone(result, def);
        } else {
            dv_null(result);
        }
        return;
    }
    dv_dict_get(result, dict, key);
}

/* L-203：属性访问 obj.成员 运行时分派。
 * dict（type 7）：成员名作键走 dv_dict_get（与下标访问同语义）；
 * 其余（类实例等）：走 dv_class_get_member。
 * 成员名以 const char* 传入，dict 分支需先构造字符串键 LightValue 再调用。 */
void dv_property_get(LightValue* result, LightValue* obj, const char* field_name) {
    if (!obj) {
        dv_null(result);
        return;
    }
    /* REF 解引用：`d = 外["内"]` 得到的是指向内层 dict 的 REF（type 8），
       不解引用会被误判为非 dict 而落到 dv_class_get_member。 */
    obj = dv_deref(obj);
    if (obj->type == 7) {
        LightValue key;
        memset(&key, 0, sizeof(LightValue));
        key.type = 3;
        key.str = dv_strdup(field_name);
        key.i64 = 0;
        key.f64 = 0.0;
        key.boolean = 0;
        key.list_size = 0;
        key.list_capacity = 0;
        key.list_data = NULL;
        dv_dict_get(result, obj, &key);
        dv_free(&key);
    } else {
        dv_class_get_member(result, obj, field_name);
    }
}

void dv_dict_has(LightValue* result, LightValue* dict, LightValue* key) {
    /* T-1036：解引用 REF——嵌套字典经 字典[key] 取出是 REF(type=8)，
     * 不解引用会让 `己.有键(schema, "type")` 对子 schema 恒为假，
     * 模式校验器的 properties/items/$defs 递归校验整段被跳过。 */
    dict = dv_deref(dict);
    key = dv_deref(key);
    if (!dict || dict->type != 7) {
        result->type = 5;
        result->i64 = 0;
        result->f64 = 0.0;
        result->boolean = 0;
        return;
    }
    int64_t idx = dv_dict_find(dict, key);
    result->type = 5;
    result->i64 = 0;
    result->f64 = 0.0;
    result->boolean = (idx >= 0) ? 1 : 0;
}

void dv_dict_keys(LightValue* result, LightValue* dict) {
    dv_list_new(result);
    dict = dv_deref(dict);
    if (!dict || dict->type != 7 || !dict->list_data) return;
    for (int64_t i = 0; i < dict->list_size; i++) {
        LightValue* stored_key = dict->list_data[2 * i];
        if (!stored_key) continue;
        LightValue key_copy;
        dv_clone(&key_copy, stored_key);
        LightValue list_copy;
        dv_clone(&list_copy, result);
        dv_list_append(result, &list_copy, &key_copy);
        dv_free(&list_copy);
        dv_free(&key_copy);
    }
}

void dv_dict_values(LightValue* result, LightValue* dict) {
    dv_list_new(result);
    if (dict->type != 7 || !dict->list_data) return;
    for (int64_t i = 0; i < dict->list_size; i++) {
        LightValue* stored_val = dict->list_data[2 * i + 1];
        if (!stored_val) continue;
        LightValue val_copy;
        dv_clone(&val_copy, stored_val);
        LightValue list_copy;
        dv_clone(&list_copy, result);
        dv_list_append(result, &list_copy, &val_copy);
        dv_free(&list_copy);
        dv_free(&val_copy);
    }
}

void dv_dict_remove(LightValue* result, LightValue* dict, LightValue* key) {
    /* T-1341：REF 目标（对象字段里的字典句柄）写透到真实字典并保持 result 回指 REF */
    int was_ref = (dict && dict->type == 8);
    LightValue* real = dv_deref(dict);
    if (!real || real->type != 7) {
        if (was_ref) dv_set_ref(result, real ? real : dict);
        else dv_clone(result, dict);
        return;
    }
    int64_t idx = dv_dict_find(real, key);
    if (idx < 0) {
        if (was_ref) dv_set_ref(result, real);
        else dv_clone(result, real);
        return;
    }
    /* 释放要删除的键值 */
    LightValue* old_key = real->list_data[2 * idx];
    LightValue* old_val = real->list_data[2 * idx + 1];
    if (old_key) { dv_free(old_key); free(old_key); }
    if (old_val) { dv_free(old_val); free(old_val); }
    /* 将后续键值对前移 */
    for (int64_t i = idx; i < real->list_size - 1; i++) {
        real->list_data[2 * i] = real->list_data[2 * (i + 1)];
        real->list_data[2 * i + 1] = real->list_data[2 * (i + 1) + 1];
    }
    real->list_data[2 * (real->list_size - 1)] = NULL;
    real->list_data[2 * (real->list_size - 1) + 1] = NULL;
    real->list_size--;
    if (was_ref) dv_set_ref(result, real);
    else dv_clone(result, real);
}

/* ================================================================
 * 索引赋值统一入口（T7B / T5C-03 / R12B）
 * ================================================================ */
/* R12B：就地替换列表第 index 个元素（不重排数组、不复制整表、不改容量）。
   供 dv_index_set 的 REF 写透路径使用：`设 d 为 字典获取(外,"k")` 后
   `设 d[i] 为 v` —— d 是指向字典内部存储列表的 REF，只有就地改写存储
   才能让调用方看到修改（R11A-10 / R11C-2 两段式反跑判据）。非 REF 的
   普通列表句柄仍走 dv_list_set 复制语义（既有值语义不回归）。
   容器类旧元素（4/6/7/8/23）不释放：本运行时为浅拷贝/写时复制混合模型，
   dict 克隆共享存储，释放会打掉别名仍指向的数组（UAF），保守让其泄漏。 */
void dv_list_set_inplace(LightValue* list, int64_t index, LightValue* elem) {
    if (list->type != 4 || index < 0 || index >= list->list_size) return;
    LightValue* old = list->list_data[index];
    if (old && old->type != 4 && old->type != 7 && old->type != 8
        && old->type != 6 && old->type != 23) {
        dv_free(old);
        free(old);
    }
    LightValue* new_elem = (LightValue*)malloc(sizeof(LightValue));
    if (new_elem) {
        dv_clone(new_elem, elem);
        list->list_data[index] = new_elem;
    }
}

/* R12B：把 result 构造成指向 real 的 REF（type=8，str=指针）。 */
static void dv_set_ref(LightValue* result, LightValue* real) {
    result->type = 8;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = (char*)real;
    result->boolean = 0;
    result->list_size = 0;
    result->list_capacity = 0;
    result->list_data = NULL;
}

/* `设 容器[下标] 为 值` 的运行时分派：按 obj 的真实类型走列表写或字典写。
   此前 codegen 无条件调 dv_dict_set，对列表做索引赋值会把列表壳整体
   改写成 dict（dv_dict_new 覆盖 list_data —— 原数组泄漏、元素全丢或读出
   空值），实测 `设 池[0] 为 池[2]` 后 池[0] 仍是原值 1。
   R12B：obj 为 REF（dict 索引取值返回的句柄）时——列表就地替换元素、
   dict 原地更新，两者都**保持 result 为指向 real 的 REF**（写已穿透到
   真实存储，无需再逐层复制回写）；配合 dv_dict_set 的同存储 no-op，
   避免外层回写把刚被别名引用的旧容器 free 掉（UAF）。 */
void dv_index_set(LightValue* result, LightValue* obj, LightValue* index, LightValue* value) {
    LightValue* real = dv_deref(obj);
    if (real->type == 7) {
        if (obj->type == 8) {
            LightValue tmp;
            dv_dict_set(&tmp, real, index, value);
            dv_set_ref(result, real);
            return;
        }
        dv_dict_set(result, real, index, value);
        return;
    }
    if (real->type == 4) {
        int64_t idx = dv_to_i64(index);
        if (obj->type == 8) {
            dv_list_set_inplace(real, idx, value);
            dv_set_ref(result, real);
            return;
        }
        dv_list_set(result, real, idx, value);
        return;
    }
    /* 字符串/其它：不可变，Python 抛 TypeError；此处语义保持为「原值不动」 */
    dv_clone(result, real);
}

/* ================================================================
 * 变参收集（T7B / T5C-05）
 * ================================================================ */
/* 把 args[start .. num_args-1] 收集成一个列表，绑定到 `*名字` 变参。
   parser 把 `*列表们` 产成 Parameter(name='*列表们')，codegen 剥掉星号后
   用本函数把「从第 start 个起的全部剩余实参」打包成列表，与 Python 的
   *args 语义一致（此前未实现，变参名带星号导致函数体内引用落到
   「未知标识符当字符串常量」兜底，绑成字符串 "列表们"）。 */
void dv_collect_varargs(LightValue* result, LightValue* args, int64_t num_args, int64_t start) {
    dv_list_new(result);
    if (!args || start < 0) return;
    for (int64_t i = start; i < num_args; i++) {
        LightValue* copy = (LightValue*)malloc(sizeof(LightValue));
        if (!copy) break;
        dv_clone(copy, &args[i]);
        dv_list_add_internal(result, copy);
    }
}

/* 把 args[start .. num_args-1] 收集成字典，绑定到 `**名字`（kwargs）。
   约定：剩余实参按「键, 值」成对出现；奇数个时最后一个值补 null。 */
void dv_collect_kwargs(LightValue* result, LightValue* args, int64_t num_args, int64_t start) {
    dv_dict_new(result);
    if (!args || start < 0) return;
    for (int64_t i = start; i < num_args; i += 2) {
        LightValue key_copy, val_copy;
        dv_clone(&key_copy, &args[i]);
        if (i + 1 < num_args) {
            dv_clone(&val_copy, &args[i + 1]);
        } else {
            dv_null(&val_copy);
        }
        dv_dict_set(result, result, &key_copy, &val_copy);
        dv_free(&key_copy);
        dv_free(&val_copy);
    }
}

/* ================================================================
 * 时间函数
 * ================================================================ */

double dv_timestamp(void) {
    return (double)time(NULL);
}

#ifdef _WIN32
/* Windows CRT localtime 对负时间戳返回 NULL（无法格式化 1970 年前时间）；
   下面用「t=0 本地偏移 + 民用历换算」兜底，避免 strftime 读空指针崩溃。 */
static int64_t dv_days_from_civil(int64_t y, unsigned m, unsigned d) {
    y -= m <= 2;
    const int64_t era = (y >= 0 ? y : y - 399) / 400;
    const unsigned yoe = (unsigned)(y - era * 400);
    const unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
    const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    return era * 146097 + (int64_t)doe - 719468;
}

static void dv_civil_from_days(int64_t z, int* yy, unsigned* mm, unsigned* dd) {
    z += 719468;
    const int64_t era = (z >= 0 ? z : z - 146096) / 146097;
    const unsigned doe = (unsigned)(z - era * 146097);
    const unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    const int64_t y = (int64_t)yoe + era * 400;
    const unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    const unsigned mp = (5 * doy + 2) / 153;
    *dd = doy - (153 * mp + 2) / 5 + 1;
    *mm = mp + (mp < 10 ? 3 : (unsigned)-9);
    *yy = (int)(y + (*mm <= 2 ? 1 : 0));
}

static void dv_format_time_fallback(time_t t, struct tm* out) {
    int64_t off = 0;
    time_t zero = 0;
    struct tm* t0 = localtime(&zero);
    if (t0) {
        off = dv_days_from_civil(t0->tm_year + 1900, (unsigned)t0->tm_mon + 1, (unsigned)t0->tm_mday) * 86400
              + t0->tm_hour * 3600 + t0->tm_min * 60 + t0->tm_sec;
    }
    int64_t local = (int64_t)t + off;
    int64_t days = local / 86400;
    int64_t rem = local % 86400;
    if (rem < 0) { rem += 86400; days -= 1; }
    int yy; unsigned mm, dd;
    dv_civil_from_days(days, &yy, &mm, &dd);
    memset(out, 0, sizeof(*out));
    out->tm_year = yy - 1900;
    out->tm_mon = (int)mm - 1;
    out->tm_mday = (int)dd;
    out->tm_hour = (int)(rem / 3600);
    out->tm_min = (int)((rem % 3600) / 60);
    out->tm_sec = (int)(rem % 60);
    out->tm_wday = (int)(((days % 7) + 7 + 4) % 7);
    out->tm_yday = (int)(days - dv_days_from_civil(yy, 1, 1));
    out->tm_isdst = -1;
}
#endif

char* dv_format_time(double ts, const char* fmt) {
    if (!fmt) fmt = "%Y-%m-%d %H:%M:%S";
    time_t t = (time_t)ts;
    struct tm* tm_info = localtime(&t);
#ifdef _WIN32
    struct tm fallback;
    if (!tm_info) {
        dv_format_time_fallback(t, &fallback);
        tm_info = &fallback;
    }
#endif
    if (!tm_info) return dv_strdup("");
    char buffer[256];
    strftime(buffer, sizeof(buffer), fmt, tm_info);
    return dv_strdup(buffer);
}

/* ================================================================
 * 文件操作
 * ================================================================ */

#ifdef _WIN32
/* UTF-8 路径 → UTF-16：Windows 窄字符文件 API 按 ANSI 代码页解释，中文路径会误判。 */
static WCHAR* dv_path_to_wide(const char* path) {
    if (!path) return NULL;
    int n = MultiByteToWideChar(CP_UTF8, 0, path, -1, NULL, 0);
    if (n <= 0) return NULL;
    WCHAR* w = (WCHAR*)malloc((size_t)n * sizeof(WCHAR));
    if (!w) return NULL;
    if (MultiByteToWideChar(CP_UTF8, 0, path, -1, w, n) <= 0) { free(w); return NULL; }
    return w;
}
#endif

int dv_file_exists(const char* path) {
    if (!path) return 0;
#ifdef _WIN32
    WCHAR* w = dv_path_to_wide(path);
    if (!w) return 0;
    int ok = (_waccess(w, 0) == 0) ? 1 : 0;
    free(w);
    return ok;
#else
    return access(path, F_OK) == 0;
#endif
}

char* dv_read_file(const char* path) {
    if (!path) return dv_strdup("");
    FILE* f = fopen(path, "rb");
    if (!f) return dv_strdup("");
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    fseek(f, 0, SEEK_SET);
    char* buf = (char*)malloc(size + 1);
    if (buf) {
        fread(buf, 1, size, f);
        buf[size] = '\0';
    }
    fclose(f);
    return buf ? buf : dv_strdup("");
}

void dv_write_file(const char* path, const char* content) {
    if (!path || !content) return;
    FILE* f = fopen(path, "wb");
    if (f) {
        fwrite(content, 1, strlen(content), f);
        fclose(f);
    }
}

void dv_append_file(const char* path, const char* content) {
    if (!path || !content) return;
    FILE* f = fopen(path, "ab");
    if (f) {
        fwrite(content, 1, strlen(content), f);
        fclose(f);
    }
}

/* R164：原子写入（LH-28）原生实现。
 *
 * 对齐 stdlib/文件系统.py:原子写入 —— 同目录临时文件 → fsync → 设权限 →
 * os.replace 改名。目标与临时文件在同一目录/同一文件系统，改名是原子的，
 * 读者只会看到旧文件或新文件，不会读到半截内容。
 *
 * 权限：int64_t perms；负数表示「不指定」（对应光明 `权限 = 空`，type=0 的
 * 非 INT 值由 codegen 归一为 -1）。编码参数在原生腿忽略（字节直写 UTF-8，
 * 与 dv_open_file 口径一致）。
 */
static int dv_atomic_seq = 0;

int dv_atomic_write(const char* path, const char* content, int64_t perms) {
    if (!path || !content) return 0;
    size_t len = strlen(path);
    size_t cut = 0;
    for (size_t i = 0; i < len; i++) {
        if (path[i] == '/' || path[i] == '\\') cut = i + 1;
    }
    char dir[4096];
    if (cut >= sizeof(dir)) return 0;
    if (cut == 0) {
        dir[0] = '.'; dir[1] = '\0';
    } else {
        memcpy(dir, path, cut);
        dir[cut] = '\0';
    }
#ifdef _WIN32
    const char* sep = (cut > 0 && (dir[cut - 1] == '/' || dir[cut - 1] == '\\')) ? "" : "\\";
#else
    const char* sep = (cut > 0 && dir[cut - 1] == '/') ? "" : "/";
#endif
    char tmp[4300];
    int n = snprintf(tmp, sizeof(tmp), "%s%s.原子写入-%lld-%d.tmp",
                     dir, sep, (long long)(dv_timestamp() * 1000000.0),
                     (int)(dv_atomic_seq++));
    if (n <= 0 || (size_t)n >= sizeof(tmp)) return 0;

    FILE* f = fopen(tmp, "wb");
    if (!f) return 0;
    size_t clen = strlen(content);
    if (clen > 0 && fwrite(content, 1, clen, f) != clen) {
        fclose(f);
        remove(tmp);
        return 0;
    }
    fflush(f);
    if (perms >= 0) {
#ifdef _WIN32
        _chmod(tmp, (int)perms);   /* 失败不致命，对齐 .py 的 try/except OSError */
#else
        chmod(tmp, (mode_t)perms);
#endif
    }
#ifdef _WIN32
    _commit(_fileno(f));
    fclose(f);
    if (!MoveFileExA(tmp, path, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
        _unlink(tmp);
        return 0;
    }
#else
    fsync(fileno(f));
    fclose(f);
    if (rename(tmp, path) != 0) {
        remove(tmp);
        return 0;
    }
#endif
    return 1;
}

/* ================================================================
 * 文件句柄（type=22）：打开文件 -> 句柄对象，f.write/f.close 方法调用
 * POSIX fopen 无编码概念：encoding 参数忽略，字节直写（UTF-8 兼容）。
 * 句柄 str 字段存 FILE*（不参与 strdup/free），dv_free/dv_clone 对
 * type=22 仅浅拷贝不释放，生命周期由 dv_file_close 关闭后置空。
 * ================================================================ */
#define LV_TYPE_FILE 22

/* T-1054：原生进程/管道/流句柄。与文件句柄(22)分开，避免 read/write/close
 * 无条件按 FILE* 解引用；代码生成层统一保留 read/write/close 方法名，由这些
 * 入口按 LightValue.type 分派到文件实现或流实现。 */
#define DV_LV_PROCESS 29
#define DV_LV_STREAM 30

/* LV_TYPE_TUPLE (23) 已在文件头部定义 */

/* T-1054：read/write/close 的类型化分派（实现在 runtime 文件末尾）。
 * 文件句柄继续走原 FILE* 路径；流句柄走管道/子进程路径。 */
static void dv_np_stream_write_impl(LightValue* result, LightValue* handle, LightValue* text);
static void dv_np_stream_read_impl(LightValue* result, LightValue* handle, LightValue* count);
static void dv_np_stream_readline_impl(LightValue* result, LightValue* handle);
static void dv_np_stream_close_impl(LightValue* result, LightValue* handle);

/* 前向声明（异常机制定义于本文件后部；dv_open_file 打开失败时需抛 IO异常，
 * 对齐转译腿 Python open 的 FileNotFoundError 语义，供 文件系统.文件存在 的
 * 尝试/捕获 接住）。 */
void dv_create_exception_with_cause(LightValue* result, const char* class_name,
                                    const char* message, LightValue* cause);
void dv_throw_exception(LightValue* exception_obj);
void dv_open_file(LightValue* result, const char* path, const char* mode, const char* encoding) {
    (void)encoding; /* POSIX 无编码参数，字节直写 */
    if (!result) return;
    dv_null(result);
    if (!path || !mode) return;
    FILE* fp = fopen(path, mode);
    if (!fp) {
        /* 对齐转译腿 Python open：文件不存在/打开失败抛 IO异常
         * （FileNotFoundError 语义）。文件系统.light 的 文件存在 依赖
         * 「打开文件 失败抛异常」被 尝试/捕获 接住后返回 假。 */
        char msg[512];
        snprintf(msg, sizeof(msg), "无法打开文件: %s", path ? path : "");
        LightValue exc;
        dv_null(&exc);
        dv_create_exception_with_cause(&exc, "IOException", msg, NULL);
        dv_throw_exception(&exc);
        dv_free(&exc);
        return;
    }
    result->type = LV_TYPE_FILE;
    result->str = (char*)fp;
    result->i64 = 0;
    result->f64 = 0.0;
    result->boolean = 0;
    result->list_size = 0; result->list_capacity = 0; result->list_data = NULL;
}

void dv_file_write(LightValue* result, LightValue* handle, LightValue* text) {
    if (!result) return;
    dv_null(result);
    /* T-1054：方法名 write/写 保持语言层不变，按句柄类型分派。 */
    if (handle && handle->type == DV_LV_STREAM) {
        dv_np_stream_write_impl(result, handle, text);
        return;
    }
    if (!handle || handle->type != LV_TYPE_FILE || !handle->str) return;
    if (!text || text->type != 3 || !text->str) return;
    FILE* fp = (FILE*)handle->str;
    size_t n = fwrite(text->str, 1, strlen(text->str), fp);
    result->type = 1;
    result->i64 = (int64_t)n;
}

static void dv_poller_destroy_handle(void* p);

void dv_file_close(LightValue* result, LightValue* handle) {
    if (!result) return;
    dv_null(result);
    if (!handle) return;
    /* T-0955：`.close()` 在原生腿统一走本分支。socket 句柄是 INT fd、
     * selector 句柄是 type=8（str 存 LightPoller*），此前都会被当文件句柄
     * 静默忽略（socket 永不真关、selector 泄漏）。这里按类型分派真实关闭。 */
    if (handle->type == DV_LV_STREAM) {
        dv_np_stream_close_impl(result, handle);
        return;
    }
    if (handle->type == 1) {
        int fd = (int)handle->i64;
        if (fd >= 0) {
#ifdef _WIN32
            closesocket((SOCKET)fd);
#else
            close(fd);
#endif
            dv_sock_timeout_clear(fd);
        }
        handle->i64 = -1;
        return;
    }
    if (handle->type == 8) {
        /* 选择器句柄可能是直接 LightPoller*，也可能经字典/字段取回变成 REF→LightValue
         * （type=8→LightValue{type=8,str=LightPoller*}）；必须统一解析后再销毁，
         * 否则会把 LightValue* 当 LightPoller* 释放 → 堆损坏 0xC0000374。 */
        void* p = dv_poller_resolve_ptr(handle);
        if (p) dv_poller_destroy_handle(p);
        handle->str = NULL;
        return;
    }
    if (handle->type != LV_TYPE_FILE || !handle->str) return;
    int rc = fclose((FILE*)handle->str);
    handle->str = NULL; /* 防重复 close / 防误用已关闭句柄 */
    result->type = 5;
    result->boolean = (rc == 0);
}

/* f.read(): from current file position to EOF (aligned with Python file.read()).
 * str field holds malloc'd content (LightValue* output, same as dv_file_write);
 * failure (no handle / not file / closed) -> result null; freed by dv_free type=3. */
void dv_file_read(LightValue* result, LightValue* handle) {
    if (!result) return;
    dv_null(result);
    if (handle && handle->type == DV_LV_STREAM) {
        dv_np_stream_read_impl(result, handle, NULL);
        return;
    }
    if (!handle || handle->type != LV_TYPE_FILE || !handle->str) return;
    FILE* fp = (FILE*)handle->str;
    long pos = ftell(fp);
    fseek(fp, 0, SEEK_END);
    long end = ftell(fp);
    fseek(fp, pos, SEEK_SET);
    long n = (end > pos) ? (end - pos) : 0;
    char* buf = dv_tmp_alloc((size_t)n + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (!buf) return;
    size_t got = (n > 0) ? fread(buf, 1, (size_t)n, fp) : 0;
    buf[got] = '\0';
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->boolean = 0;
    result->list_size = 0; result->list_capacity = 0; result->list_data = NULL;
    result->str = buf;
}

/* T-1035：f.readline() —— 读取一行（对齐 Python 文本模式 readline 口径）。
 *   · 返回整行（含行尾 '\n'）；文件末尾返回**空串** ""（不是 null ——
 *     JSONL.light 的 `当 行 != ""` 循环依赖空串终止；此前原生腿无该原语，
 *     句柄.readline() 落 dv_call_method 返回 null，打印「空」且 != "" 恒真挂起）；
 *   · 换行归一：'\r\n' / 单独 '\r' 统一归一为 '\n'（对齐 Python 文本模式
 *     universal newlines；Windows CRT 文本模式已把 CRLF 折成 LF，POSIX 侧
 *     在此显式归一，保证两平台读同一 CRLF 文件结果一致）；
 *   · 句柄为空/非文件/已关闭：返回空串（不抛，与其它文件原语静默口径一致）。
 * 字符串由 dv_tmp_alloc 分配，与 dv_file_read 同一临时值口径（dv_free 统一回收）。 */
void dv_file_readline(LightValue* result, LightValue* handle) {
    if (!result) return;
    dv_null(result);
    if (handle && handle->type == DV_LV_STREAM) {
        dv_np_stream_readline_impl(result, handle);
        return;
    }
    FILE* fp = NULL;
    if (handle && handle->type == LV_TYPE_FILE && handle->str) {
        fp = (FILE*)handle->str;
    }
    size_t cap = 128;
    size_t len = 0;
    char* buf = (char*)malloc(cap);
    if (!buf) return;
    if (fp) {
        for (;;) {
            int ch = fgetc(fp);
            if (ch == EOF) break;
            if (ch == '\r') {
                int nxt = fgetc(fp);
                if (nxt != EOF && nxt != '\n') ungetc(nxt, fp);
                ch = '\n';
            }
            if (len + 2 > cap) {
                size_t ncap = cap * 2;
                char* nb = (char*)realloc(buf, ncap);
                if (!nb) {
                    free(buf);
                    return;
                }
                buf = nb;
                cap = ncap;
            }
            buf[len++] = (char)ch;
            if (ch == '\n') break;
        }
    }
    buf[len] = '\0';
    char* out = dv_tmp_alloc(len + 1);
    if (!out) {
        free(buf);
        return;
    }
    memcpy(out, buf, len + 1);
    free(buf);
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->boolean = 0;
    result->list_size = 0; result->list_capacity = 0; result->list_data = NULL;
    result->str = out;
}

int64_t dv_file_size(const char* path) {
    if (!path) return 0;
    FILE* f = fopen(path, "rb");
    if (!f) return 0;
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    fclose(f);
    return (int64_t)size;
}

int dv_delete_file(const char* path) {
    if (!path) return -1;
    return remove(path);
}

#ifndef _WIN32
#include <dirent.h>
#endif

/* T-1113：IEEE 754 负零（-0.0）判定。对齐纯光明真身
   stdlib/内置核心判型.light:116-121 与转译腿 lambda（copysign(1.0, v) < 0）。
   仅浮点 -0.0 为真；+0.0 / 整数 0 / 非零 / 非浮点一律假（不抛错）。 */
int dv_is_negative_zero(LightValue* v) {
    if (!v) return 0;
    v = dv_deref(v);
    if (!v || v->type != 2) return 0;
    return (v->f64 == 0.0 && signbit((double)v->f64)) ? 1 : 0;
}

void dv_list_dir(LightValue* result, const char* path) {
    dv_list_new(result);
    if (!path) return;
    
#ifdef _WIN32
    /* Windows 实现 */
    char search_path[1024];
    snprintf(search_path, sizeof(search_path), "%s\\*", path);
    WIN32_FIND_DATAA find_data;
    HANDLE hFind = FindFirstFileA(search_path, &find_data);
    if (hFind == INVALID_HANDLE_VALUE) return;
    
    do {
        if (strcmp(find_data.cFileName, ".") == 0 || strcmp(find_data.cFileName, "..") == 0) {
            continue;
        }
        LightValue elem;
        dv_str(&elem, find_data.cFileName);
        LightValue tmp;
        dv_list_append(&tmp, result, &elem);
        dv_free(result);
        dv_clone(result, &tmp);
        dv_free(&elem);
        dv_free(&tmp);
    } while (FindNextFileA(hFind, &find_data));
    
    FindClose(hFind);
#else
    /* POSIX 实现 */
    DIR* dir = opendir(path);
    if (!dir) return;
    
    struct dirent* entry;
    while ((entry = readdir(dir)) != NULL) {
        if (strcmp(entry->d_name, ".") == 0 || strcmp(entry->d_name, "..") == 0) {
            continue;
        }
        LightValue elem;
        dv_str(&elem, entry->d_name);
        LightValue tmp;
        dv_list_append(&tmp, result, &elem);
        dv_free(result);
        dv_clone(result, &tmp);
        dv_free(&elem);
        dv_free(&tmp);
    }
    closedir(dir);
#endif
}

/* ================================================================
 * 文件系统扩展
 * ================================================================ */

int dv_mkdir(const char* path) {
    if (!path) return -1;
#ifdef _WIN32
    WCHAR* w = dv_path_to_wide(path);
    if (!w) return -1;
    int rc = _wmkdir(w);
    free(w);
    return rc;
#else
    return mkdir(path, 0755);
#endif
}

int dv_rmdir(const char* path) {
    if (!path) return -1;
#ifdef _WIN32
    return _rmdir(path);
#else
    return rmdir(path);
#endif
}

int dv_rename_file(const char* old_path, const char* new_path) {
    if (!old_path || !new_path) return -1;
    return rename(old_path, new_path);
}

/* T-1034 / T-1138：os.replace 原生原语 —— 覆盖式改名（对齐 Python os.replace）。
   · POSIX：rename(2) 同文件系统原子替换，目标存在则原子覆盖；
   · Windows：CRT rename() 目标存在会失败（EEXIST），Python os.replace 在 Windows
     走 MoveFileExW(MOVEFILE_REPLACE_EXISTING)。运行时字符串口径为 UTF-8 字节，
     MoveFileExA 按系统 ANSI 代码页解释，中文/空格路径会误判为路径不存在而失败；
     因此先用 dv_path_to_wide(CP_UTF8) 转成 UTF-16 再调 MoveFileExW，与
     dv_file_exists / dv_mkdir 等既有 Windows 文件原语同口径。
   返回 0 成功、-1 失败（路径为空、转码失败或系统调用失败）。不抛异常，异常由
   codegen 侧（原子替换内建 / stdlib/os.light 的 replace 经 `替换文件` 内建）
   按 IOException 抛出。 */
int dv_replace_file(const char* src, const char* dst) {
    if (!src || !dst) return -1;
#ifdef _WIN32
    WCHAR* wsrc = dv_path_to_wide(src);
    WCHAR* wdst = dv_path_to_wide(dst);
    int ok = 0;
    if (wsrc && wdst) {
        /* T-1331：对齐 POSIX rename(2) 语义——源是目录、目标是已存在的非目录时
         * rename 必败（ENOTDIR）。Windows 的 MoveFileExW(MOVEFILE_REPLACE_EXISTING)
         * 在这种组合下会直接成功（目录顶掉文件），与 POSIX 腿行为不一致；这里先拒。 */
        struct _stat sst, dstst;
        int src_is_dir = (_wstat(wsrc, &sst) == 0) && (sst.st_mode & _S_IFDIR);
        int dst_exists = (_wstat(wdst, &dstst) == 0);
        if (src_is_dir && dst_exists && !(dstst.st_mode & _S_IFDIR)) {
            free(wsrc);
            free(wdst);
            return -1;
        }
        ok = MoveFileExW(wsrc, wdst, MOVEFILE_REPLACE_EXISTING) ? 1 : 0;
    }
    free(wsrc);
    free(wdst);
    return ok ? 0 : -1;
#else
    return rename(src, dst);
#endif
}

int dv_copy_file(const char* src, const char* dst) {
    if (!src || !dst) return -1;
    FILE* fin = fopen(src, "rb");
    if (!fin) return -1;
    FILE* fout = fopen(dst, "wb");
    if (!fout) { fclose(fin); return -1; }
    char buf[8192];
    size_t n;
    while ((n = fread(buf, 1, sizeof(buf), fin)) > 0) {
        fwrite(buf, 1, n, fout);
    }
    fclose(fin);
    fclose(fout);
    return 0;
}

int dv_is_file(const char* path) {
    if (!path) return 0;
    struct stat st;
#ifdef _WIN32
    WCHAR* w = dv_path_to_wide(path);
    if (!w) return 0;
    struct _stat wst;
    int rc = _wstat(w, &wst);
    free(w);
    if (rc != 0) return 0;
    return (wst.st_mode & _S_IFREG) ? 1 : 0;
#else
    if (stat(path, &st) != 0) return 0;
    return (st.st_mode & S_IFREG) ? 1 : 0;
#endif
}

int dv_is_dir(const char* path) {
    if (!path) return 0;
    struct stat st;
#ifdef _WIN32
    WCHAR* w = dv_path_to_wide(path);
    if (!w) return 0;
    struct _stat wst;
    int rc = _wstat(w, &wst);
    free(w);
    if (rc != 0) return 0;
    return (wst.st_mode & _S_IFDIR) ? 1 : 0;
#else
    if (stat(path, &st) != 0) return 0;
    return (st.st_mode & S_IFDIR) ? 1 : 0;
#endif
}

/* ================================================================
 * Base64 编码/解码
 * ================================================================ */

static const char b64_enc_table[] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

static int b64_dec_val(char c) {
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (c == '+') return 62;
    if (c == '/') return 63;
    return -1;
}

char* dv_base64_encode(const char* data, int len) {
    if (!data || len <= 0) return dv_strdup("");
    int out_len = 4 * ((len + 2) / 3);
    char* out = dv_tmp_alloc(out_len + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (!out) return dv_strdup("");
    int i = 0, j = 0;
    while (i < len) {
        unsigned int octet_a = (i < len) ? (unsigned char)data[i++] : 0;
        unsigned int octet_b = (i < len) ? (unsigned char)data[i++] : 0;
        unsigned int octet_c = (i < len) ? (unsigned char)data[i++] : 0;
        unsigned int triple = (octet_a << 16) | (octet_b << 8) | octet_c;
        out[j++] = b64_enc_table[(triple >> 18) & 0x3F];
        out[j++] = b64_enc_table[(triple >> 12) & 0x3F];
        out[j++] = b64_enc_table[(triple >> 6) & 0x3F];
        out[j++] = b64_enc_table[triple & 0x3F];
    }
    int mod = len % 3;
    if (mod >= 1) out[out_len - 1] = '=';
    if (mod == 1) out[out_len - 2] = '=';
    out[out_len] = '\0';
    return out;
}

char* dv_base64_decode(const char* str, int* out_len) {
    if (!str) { if (out_len) *out_len = 0; return dv_strdup(""); }
    int in_len = (int)strlen(str);
    while (in_len > 0 && str[in_len - 1] == '=') in_len--;
    int decoded_len = (in_len * 3) / 4;
    char* out = (char*)malloc(decoded_len + 1);
    if (!out) { if (out_len) *out_len = 0; return dv_strdup(""); }
    int i = 0, j = 0;
    while (i < in_len) {
        int v0 = b64_dec_val(str[i++]);
        int v1 = (i < in_len) ? b64_dec_val(str[i++]) : 0;
        int v2 = (i < in_len) ? b64_dec_val(str[i++]) : 0;
        int v3 = (i < in_len) ? b64_dec_val(str[i++]) : 0;
        if (v0 < 0 || v1 < 0 || v2 < 0 || v3 < 0) break;
        unsigned int triple = ((unsigned int)v0 << 18) | ((unsigned int)v1 << 12) | ((unsigned int)v2 << 6) | (unsigned int)v3;
        if (j < decoded_len) out[j++] = (char)((triple >> 16) & 0xFF);
        if (j < decoded_len) out[j++] = (char)((triple >> 8) & 0xFF);
        if (j < decoded_len) out[j++] = (char)(triple & 0xFF);
    }
    out[j] = '\0';
    if (out_len) *out_len = j;
    return out;
}

/* ================================================================
 * MD5 算法
 * ================================================================ */

typedef struct {
    uint32_t state[4];
    uint32_t count[2];
    unsigned char buffer[64];
} md5_ctx_t;

static void md5_transform(uint32_t state[4], const unsigned char block[64]);
static void md5_encode(unsigned char* output, const uint32_t* input, int len);
static void md5_decode(uint32_t* output, const unsigned char* input, int len);

static const unsigned char md5_padding[64] = {
    0x80, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
};

#define F(x, y, z) (((x) & (y)) | ((~x) & (z)))
#define G(x, y, z) (((x) & (z)) | ((y) & (~z)))
#define H(x, y, z) ((x) ^ (y) ^ (z))
#define I(x, y, z) ((y) ^ ((x) | (~z)))
#define ROTATE_LEFT(x, n) (((x) << (n)) | ((x) >> (32 - (n))))
#define FF(a, b, c, d, x, s, ac) { (a) += F((b), (c), (d)) + (x) + (uint32_t)(ac); (a) = ROTATE_LEFT((a), (s)); (a) += (b); }
#define GG(a, b, c, d, x, s, ac) { (a) += G((b), (c), (d)) + (x) + (uint32_t)(ac); (a) = ROTATE_LEFT((a), (s)); (a) += (b); }
#define HH(a, b, c, d, x, s, ac) { (a) += H((b), (c), (d)) + (x) + (uint32_t)(ac); (a) = ROTATE_LEFT((a), (s)); (a) += (b); }
#define II(a, b, c, d, x, s, ac) { (a) += I((b), (c), (d)) + (x) + (uint32_t)(ac); (a) = ROTATE_LEFT((a), (s)); (a) += (b); }

static void md5_init(md5_ctx_t* ctx) {
    ctx->count[0] = ctx->count[1] = 0;
    ctx->state[0] = 0x67452301;
    ctx->state[1] = 0xefcdab89;
    ctx->state[2] = 0x98badcfe;
    ctx->state[3] = 0x10325476;
}

static void md5_update(md5_ctx_t* ctx, const unsigned char* input, unsigned int input_len) {
    unsigned int i, index, part_len;
    index = (unsigned int)((ctx->count[0] >> 3) & 0x3F);
    if ((ctx->count[0] += ((uint32_t)input_len << 3)) < ((uint32_t)input_len << 3))
        ctx->count[1]++;
    ctx->count[1] += ((uint32_t)input_len >> 29);
    part_len = 64 - index;
    if (input_len >= part_len) {
        memcpy(&ctx->buffer[index], input, part_len);
        md5_transform(ctx->state, ctx->buffer);
        for (i = part_len; i + 63 < input_len; i += 64)
            md5_transform(ctx->state, &input[i]);
        index = 0;
    } else { i = 0; }
    memcpy(&ctx->buffer[index], &input[i], input_len - i);
}

static void md5_final(unsigned char digest[16], md5_ctx_t* ctx) {
    unsigned char bits[8];
    unsigned int index, pad_len;
    md5_encode(bits, ctx->count, 8);
    index = (unsigned int)((ctx->count[0] >> 3) & 0x3f);
    pad_len = (index < 56) ? (56 - index) : (120 - index);
    md5_update(ctx, md5_padding, pad_len);
    md5_update(ctx, bits, 8);
    md5_encode(digest, ctx->state, 16);
    memset(ctx, 0, sizeof(*ctx));
}

static void md5_transform(uint32_t state[4], const unsigned char block[64]) {
    uint32_t a = state[0], b = state[1], c = state[2], d = state[3], x[16];
    md5_decode(x, block, 64);
    FF(a, b, c, d, x[ 0],  7, 0xd76aa478);
    FF(d, a, b, c, x[ 1], 12, 0xe8c7b756);
    FF(c, d, a, b, x[ 2], 17, 0x242070db);
    FF(b, c, d, a, x[ 3], 22, 0xc1bdceee);
    FF(a, b, c, d, x[ 4],  7, 0xf57c0faf);
    FF(d, a, b, c, x[ 5], 12, 0x4787c62a);
    FF(c, d, a, b, x[ 6], 17, 0xa8304613);
    FF(b, c, d, a, x[ 7], 22, 0xfd469501);
    FF(a, b, c, d, x[ 8],  7, 0x698098d8);
    FF(d, a, b, c, x[ 9], 12, 0x8b44f7af);
    FF(c, d, a, b, x[10], 17, 0xffff5bb1);
    FF(b, c, d, a, x[11], 22, 0x895cd7be);
    FF(a, b, c, d, x[12],  7, 0x6b901122);
    FF(d, a, b, c, x[13], 12, 0xfd987193);
    FF(c, d, a, b, x[14], 17, 0xa679438e);
    FF(b, c, d, a, x[15], 22, 0x49b40821);
    GG(a, b, c, d, x[ 1],  5, 0xf61e2562);
    GG(d, a, b, c, x[ 6],  9, 0xc040b340);
    GG(c, d, a, b, x[11], 14, 0x265e5a51);
    GG(b, c, d, a, x[ 0], 20, 0xe9b6c7aa);
    GG(a, b, c, d, x[ 5],  5, 0xd62f105d);
    GG(d, a, b, c, x[10],  9, 0x02441453);
    GG(c, d, a, b, x[15], 14, 0xd8a1e681);
    GG(b, c, d, a, x[ 4], 20, 0xe7d3fbc8);
    GG(a, b, c, d, x[ 9],  5, 0x21e1cde6);
    GG(d, a, b, c, x[14],  9, 0xc33707d6);
    GG(c, d, a, b, x[ 3], 14, 0xf4d50d87);
    GG(b, c, d, a, x[ 8], 20, 0x455a14ed);
    GG(a, b, c, d, x[13],  5, 0xa9e3e905);
    GG(d, a, b, c, x[ 2],  9, 0xfcefa3f8);
    GG(c, d, a, b, x[ 7], 14, 0x676f02d9);
    GG(b, c, d, a, x[12], 20, 0x8d2a4c8a);
    HH(a, b, c, d, x[ 5],  4, 0xfffa3942);
    HH(d, a, b, c, x[ 8], 11, 0x8771f681);
    HH(c, d, a, b, x[11], 16, 0x6d9d6122);
    HH(b, c, d, a, x[14], 23, 0xfde5380c);
    HH(a, b, c, d, x[ 1],  4, 0xa4beea44);
    HH(d, a, b, c, x[ 4], 11, 0x4bdecfa9);
    HH(c, d, a, b, x[ 7], 16, 0xf6bb4b60);
    HH(b, c, d, a, x[10], 23, 0xbebfbc70);
    HH(a, b, c, d, x[13],  4, 0x289b7ec6);
    HH(d, a, b, c, x[ 0], 11, 0xeaa127fa);
    HH(c, d, a, b, x[ 3], 16, 0xd4ef3085);
    HH(b, c, d, a, x[ 6], 23, 0x04881d05);
    HH(a, b, c, d, x[ 9],  4, 0xd9d4d039);
    HH(d, a, b, c, x[12], 11, 0xe6db99e5);
    HH(c, d, a, b, x[15], 16, 0x1fa27cf8);
    HH(b, c, d, a, x[ 2], 23, 0xc4ac5665);
    II(a, b, c, d, x[ 0],  6, 0xf4292244);
    II(d, a, b, c, x[ 7], 10, 0x432aff97);
    II(c, d, a, b, x[14], 15, 0xab9423a7);
    II(b, c, d, a, x[ 5], 21, 0xfc93a039);
    II(a, b, c, d, x[12],  6, 0x655b59c3);
    II(d, a, b, c, x[ 3], 10, 0x8f0ccc92);
    II(c, d, a, b, x[10], 15, 0xffeff47d);
    II(b, c, d, a, x[ 1], 21, 0x85845dd1);
    II(a, b, c, d, x[ 8],  6, 0x6fa87e4f);
    II(d, a, b, c, x[15], 10, 0xfe2ce6e0);
    II(c, d, a, b, x[ 6], 15, 0xa3014314);
    II(b, c, d, a, x[13], 21, 0x4e0811a1);
    II(a, b, c, d, x[ 4],  6, 0xf7537e82);
    II(d, a, b, c, x[11], 10, 0xbd3af235);
    II(c, d, a, b, x[ 2], 15, 0x2ad7d2bb);
    II(b, c, d, a, x[ 9], 21, 0xeb86d391);
    state[0] += a; state[1] += b; state[2] += c; state[3] += d;
    memset(x, 0, sizeof(x));
}

static void md5_encode(unsigned char* output, const uint32_t* input, int len) {
    int i, j;
    for (i = 0, j = 0; j < len; i++, j += 4) {
        output[j] = (unsigned char)(input[i] & 0xff);
        output[j + 1] = (unsigned char)((input[i] >> 8) & 0xff);
        output[j + 2] = (unsigned char)((input[i] >> 16) & 0xff);
        output[j + 3] = (unsigned char)((input[i] >> 24) & 0xff);
    }
}

static void md5_decode(uint32_t* output, const unsigned char* input, int len) {
    int i, j;
    for (i = 0, j = 0; j < len; i++, j += 4) {
        output[i] = ((uint32_t)input[j]) | (((uint32_t)input[j + 1]) << 8) |
                    (((uint32_t)input[j + 2]) << 16) | (((uint32_t)input[j + 3]) << 24);
    }
}

static char* hex_encode(const unsigned char* data, int len) {
    static const char hex[] = "0123456789abcdef";
    char* out = (char*)malloc(len * 2 + 1);
    if (!out) return dv_strdup("");
    for (int i = 0; i < len; i++) {
        out[i * 2] = hex[(data[i] >> 4) & 0xF];
        out[i * 2 + 1] = hex[data[i] & 0xF];
    }
    out[len * 2] = '\0';
    return out;
}

char* dv_md5(const char* data, int len) {
    if (!data || len <= 0) return dv_strdup("d41d8cd98f00b204e9800998ecf8427e");
    md5_ctx_t ctx;
    unsigned char digest[16];
    md5_init(&ctx);
    md5_update(&ctx, (const unsigned char*)data, (unsigned int)len);
    md5_final(digest, &ctx);
    return hex_encode(digest, 16);
}

/* ================================================================
 * SHA-1 算法
 * ================================================================ */

typedef struct {
    uint32_t state[5];
    uint32_t count[2];
    unsigned char buffer[64];
} sha1_ctx_t;

static void sha1_transform(uint32_t state[5], const unsigned char buffer[64]);

#define SHA1_ROTATE_LEFT(value, bits) (((value) << (bits)) | ((value) >> (32 - (bits))))
#define SHA1_BLOCK_DATA(i) (block[i] = (SHA1_ROTATE_LEFT(block[i - 3] ^ block[i - 8] ^ block[i - 14] ^ block[i - 16], 1)))

static void sha1_init(sha1_ctx_t* ctx) {
    ctx->count[0] = ctx->count[1] = 0;
    ctx->state[0] = 0x67452301;
    ctx->state[1] = 0xEFCDAB89;
    ctx->state[2] = 0x98BADCFE;
    ctx->state[3] = 0x10325476;
    ctx->state[4] = 0xC3D2E1F0;
}

static void sha1_update(sha1_ctx_t* ctx, const unsigned char* data, uint32_t len) {
    uint32_t i, j;
    j = (ctx->count[0] >> 3) & 0x3F;
    if ((ctx->count[0] += len << 3) < (len << 3)) ctx->count[1]++;
    ctx->count[1] += len >> 29;
    if ((j + len) > 63) {
        memcpy(&ctx->buffer[j], data, (i = 64 - j));
        sha1_transform(ctx->state, ctx->buffer);
        for (; i + 63 < len; i += 64)
            sha1_transform(ctx->state, &data[i]);
        j = 0;
    } else { i = 0; }
    memcpy(&ctx->buffer[j], &data[i], len - i);
}

static void sha1_final(unsigned char digest[20], sha1_ctx_t* ctx) {
    uint32_t i, j;
    unsigned char bits[8];
    for (i = 0; i < 8; i++)
        bits[i] = (unsigned char)((ctx->count[(i >= 4 ? 0 : 1)] >> ((3 - (i & 3)) * 8)) & 255);
    unsigned char c = 0200;
    sha1_update(ctx, &c, 1);
    while ((ctx->count[0] & 504) != 448) {
        c = 0;
        sha1_update(ctx, &c, 1);
    }
    sha1_update(ctx, bits, 8);
    for (i = 0; i < 20; i++)
        digest[i] = (unsigned char)((ctx->state[i >> 2] >> ((3 - (i & 3)) * 8)) & 255);
    memset(ctx, 0, sizeof(*ctx));
}

static void sha1_transform(uint32_t state[5], const unsigned char buffer[64]) {
    uint32_t a, b, c, d, e;
    uint32_t block[80];
    int i;
    for (i = 0; i < 16; i++)
        block[i] = ((uint32_t)buffer[i * 4] << 24) | ((uint32_t)buffer[i * 4 + 1] << 16) |
                   ((uint32_t)buffer[i * 4 + 2] << 8) | (uint32_t)buffer[i * 4 + 3];
    for (i = 16; i < 80; i++)
        block[i] = SHA1_ROTATE_LEFT(block[i - 3] ^ block[i - 8] ^ block[i - 14] ^ block[i - 16], 1);
    a = state[0]; b = state[1]; c = state[2]; d = state[3]; e = state[4];
    for (i = 0; i < 20; i++) {
        uint32_t tmp = SHA1_ROTATE_LEFT(a, 5) + ((b & c) | (~b & d)) + e + block[i] + 0x5A827999;
        e = d; d = c; c = SHA1_ROTATE_LEFT(b, 30); b = a; a = tmp;
    }
    for (i = 20; i < 40; i++) {
        uint32_t tmp = SHA1_ROTATE_LEFT(a, 5) + (b ^ c ^ d) + e + block[i] + 0x6ED9EBA1;
        e = d; d = c; c = SHA1_ROTATE_LEFT(b, 30); b = a; a = tmp;
    }
    for (i = 40; i < 60; i++) {
        uint32_t tmp = SHA1_ROTATE_LEFT(a, 5) + ((b & c) | (b & d) | (c & d)) + e + block[i] + 0x8F1BBCDC;
        e = d; d = c; c = SHA1_ROTATE_LEFT(b, 30); b = a; a = tmp;
    }
    for (i = 60; i < 80; i++) {
        uint32_t tmp = SHA1_ROTATE_LEFT(a, 5) + (b ^ c ^ d) + e + block[i] + 0xCA62C1D6;
        e = d; d = c; c = SHA1_ROTATE_LEFT(b, 30); b = a; a = tmp;
    }
    state[0] += a; state[1] += b; state[2] += c; state[3] += d; state[4] += e;
}

char* dv_sha1(const char* data, int len) {
    if (!data || len <= 0) return dv_strdup("da39a3ee5e6b4b0d3255bfef95601890afd80709");
    sha1_ctx_t ctx;
    unsigned char digest[20];
    sha1_init(&ctx);
    sha1_update(&ctx, (const unsigned char*)data, (uint32_t)len);
    sha1_final(digest, &ctx);
    return hex_encode(digest, 20);
}

static int r13c_uuid_parse_ns16(const char* ns, unsigned char out[16]) {
    int hi = 1, n = 0;
    unsigned char byte = 0;
    if (!ns) return 0;
    for (const char* p = ns; *p && n < 16; p++) {
        if (*p == '-') continue;
        int v;
        if (*p >= '0' && *p <= '9') v = *p - '0';
        else if (*p >= 'a' && *p <= 'f') v = *p - 'a' + 10;
        else if (*p >= 'A' && *p <= 'F') v = *p - 'A' + 10;
        else return 0;
        if (hi) { byte = (unsigned char)(v << 4); hi = 0; }
        else { byte |= (unsigned char)v; out[n++] = byte; hi = 1; }
    }
    return n == 16;
}

static void r13c_uuid_format(const unsigned char u[16], char* out /* >=37 */) {
    snprintf(out, 37,
        "%02x%02x%02x%02x-%02x%02x-%02x%02x-%02x%02x-%02x%02x%02x%02x%02x%02x",
        u[0], u[1], u[2], u[3], u[4], u[5], u[6], u[7],
        u[8], u[9], u[10], u[11], u[12], u[13], u[14], u[15]);
}

static void r13c_uuid_named(LightValue* result, LightValue* ns_dv,
                            LightValue* name_dv, int use_md5) {
    unsigned char ns[16], u[16];
    ns_dv = dv_deref(ns_dv);
    name_dv = dv_deref(name_dv);
    if (!ns_dv || ns_dv->type != 3 || !ns_dv->str ||
        !r13c_uuid_parse_ns16(ns_dv->str, ns)) {
        dv_str(result, "");
        return;
    }
    const char* name = (name_dv && name_dv->type == 3 && name_dv->str)
                       ? name_dv->str : "";
    size_t name_len = strlen(name);
    size_t total = 16 + name_len;
    char* data = (char*)malloc(total);
    char* out = (char*)malloc(37);
    if (!data || !out) {
        free(data); free(out);
        dv_str(result, "");
        return;
    }
    memcpy(data, ns, 16);
    if (name_len) memcpy(data + 16, name, name_len);
    char* hex = use_md5 ? dv_md5(data, (int)total) : dv_sha1(data, (int)total);
    free(data);
    if (!hex) { free(out); dv_str(result, ""); return; }
    for (int i = 0; i < 16; i++) {
        unsigned b = 0;
        sscanf(hex + 2 * i, "%2x", &b);
        u[i] = (unsigned char)b;
    }
    free(hex);
    u[6] = (unsigned char)((u[6] & 0x0F) | (use_md5 ? 0x30 : 0x50));
    u[8] = (unsigned char)((u[8] & 0x3F) | 0x80);
    r13c_uuid_format(u, out);
    dv_str(result, out);
    free(out);
}

void dv_uuid5(LightValue* result, LightValue* ns, LightValue* name) {
    r13c_uuid_named(result, ns, name, 0);
}

void dv_uuid3(LightValue* result, LightValue* ns, LightValue* name) {
    r13c_uuid_named(result, ns, name, 1);
}

/* ================================================================
 * SHA-256 算法
 * ================================================================ */

typedef struct {
    uint32_t state[8];
    uint32_t count[2];
    unsigned char buffer[64];
} sha256_ctx_t;

static const uint32_t sha256_k[64] = {
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2
};

#define SHA256_ROTR(x,n) (((x) >> (n)) | ((x) << (32 - (n))))
#define SHA256_S0(x) (SHA256_ROTR(x, 7) ^ SHA256_ROTR(x, 18) ^ ((x) >> 3))
#define SHA256_S1(x) (SHA256_ROTR(x, 17) ^ SHA256_ROTR(x, 19) ^ ((x) >> 10))
#define SHA256_E0(x) (SHA256_ROTR(x, 2) ^ SHA256_ROTR(x, 13) ^ SHA256_ROTR(x, 22))
#define SHA256_E1(x) (SHA256_ROTR(x, 6) ^ SHA256_ROTR(x, 11) ^ SHA256_ROTR(x, 25))
#define SHA256_CH(x,y,z) (((x) & (y)) ^ (~(x) & (z)))
#define SHA256_MAJ(x,y,z) (((x) & (y)) ^ ((x) & (z)) ^ ((y) & (z)))

static void sha256_transform(sha256_ctx_t* ctx, const unsigned char data[64]) {
    uint32_t a, b, c, d, e, f, g, h, t1, t2, m[64];
    int i, j;
    for (i = 0, j = 0; i < 16; i++, j += 4)
        m[i] = ((uint32_t)data[j] << 24) | ((uint32_t)data[j + 1] << 16) |
               ((uint32_t)data[j + 2] << 8) | (uint32_t)data[j + 3];
    for (; i < 64; i++)
        m[i] = SHA256_S1(m[i - 2]) + m[i - 7] + SHA256_S0(m[i - 15]) + m[i - 16];
    a = ctx->state[0]; b = ctx->state[1]; c = ctx->state[2]; d = ctx->state[3];
    e = ctx->state[4]; f = ctx->state[5]; g = ctx->state[6]; h = ctx->state[7];
    for (i = 0; i < 64; i++) {
        t1 = h + SHA256_E1(e) + SHA256_CH(e, f, g) + sha256_k[i] + m[i];
        t2 = SHA256_E0(a) + SHA256_MAJ(a, b, c);
        h = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
    }
    ctx->state[0] += a; ctx->state[1] += b; ctx->state[2] += c; ctx->state[3] += d;
    ctx->state[4] += e; ctx->state[5] += f; ctx->state[6] += g; ctx->state[7] += h;
}

static void sha256_init(sha256_ctx_t* ctx) {
    ctx->count[0] = ctx->count[1] = 0;
    ctx->state[0] = 0x6a09e667; ctx->state[1] = 0xbb67ae85;
    ctx->state[2] = 0x3c6ef372; ctx->state[3] = 0xa54ff53a;
    ctx->state[4] = 0x510e527f; ctx->state[5] = 0x9b05688c;
    ctx->state[6] = 0x1f83d9ab; ctx->state[7] = 0x5be0cd19;
}

static void sha256_update(sha256_ctx_t* ctx, const unsigned char* data, uint32_t len) {
    uint32_t i;
    for (i = 0; i < len; i++) {
        ctx->buffer[(ctx->count[0] >> 3) & 0x3F] = data[i];
        ctx->count[0] += 8;
        if ((ctx->count[0] & 0x1FF) == 0) {
            sha256_transform(ctx, ctx->buffer);
            ctx->count[1]++;
            ctx->count[0] = 0;
        }
    }
}

static void sha256_final(unsigned char digest[32], sha256_ctx_t* ctx) {
    uint32_t i;
    /* T7D 修复：长度编码。count[1] 是「已完成 512 位块数」、count[0] 是当前块
       残余位数（0..511），总位数 = count[1]*512 + count[0]。原实现把两半当
       32 位大端直接拼（总位数以 2^32 为进位），仅 <64B（count[1]=0）时正确；
       ≥64B（多块）长度字段错误 → 摘要全错。此缺陷潜藏至 HMAC 触发
       （T7D 定界时 104B sha256 对拍失败暴露，T5B 只哈希过短串未暴露）。 */
    uint64_t total_bits = ((uint64_t)ctx->count[1] << 9) | ctx->count[0];
    unsigned char bits[8];
    for (i = 0; i < 8; i++) {
        bits[i] = (unsigned char)((total_bits >> (56 - i * 8)) & 0xFF);
    }
    unsigned char pad = 0x80;
    sha256_update(ctx, &pad, 1);
    while ((ctx->count[0] & 0x1FF) != 448) {
        pad = 0;
        sha256_update(ctx, &pad, 1);
    }
    sha256_update(ctx, bits, 8);
    for (i = 0; i < 32; i++)
        digest[i] = (unsigned char)((ctx->state[i >> 2] >> (24 - (i & 3) * 8)) & 0xFF);
}

char* dv_sha256(const char* data, int len) {
    if (!data || len <= 0) return dv_strdup("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    sha256_ctx_t ctx;
    unsigned char digest[32];
    sha256_init(&ctx);
    sha256_update(&ctx, (const unsigned char*)data, (uint32_t)len);
    sha256_final(digest, &ctx);
    return hex_encode(digest, 32);
}

/* ================================================================
 * SHA-512 算法（T7D 新增）
 * 光明语言缺位移/按位运算符，无法在 i64 上可靠模拟 64 位无符号逻辑右移
 * （整除 向零取整、2^63 超 i64 上界），故 SHA-512 在 C 层实现。
 * 输出 128 位小写十六进制，与 Python hashlib.sha512().hexdigest() 一致。
 * ================================================================ */

typedef struct {
    uint64_t state[8];
    uint64_t bitlen;              /* 已处理字节数（按位计数） */
    unsigned char buffer[128];
    size_t buflen;
} sha512_ctx_t;

static const uint64_t sha512_k[80] = {
    0x428a2f98d728ae22ULL,0x7137449123ef65cdULL,0xb5c0fbcfec4d3b2fULL,0xe9b5dba58189dbbcULL,
    0x3956c25bf348b538ULL,0x59f111f1b605d019ULL,0x923f82a4af194f9bULL,0xab1c5ed5da6d8118ULL,
    0xd807aa98a3030242ULL,0x12835b0145706fbeULL,0x243185be4ee4b28cULL,0x550c7dc3d5ffb4e2ULL,
    0x72be5d74f27b896fULL,0x80deb1fe3b1696b1ULL,0x9bdc06a725c71235ULL,0xc19bf174cf692694ULL,
    0xe49b69c19ef14ad2ULL,0xefbe4786384f25e3ULL,0x0fc19dc68b8cd5b5ULL,0x240ca1cc77ac9c65ULL,
    0x2de92c6f592b0275ULL,0x4a7484aa6ea6e483ULL,0x5cb0a9dcbd41fbd4ULL,0x76f988da831153b5ULL,
    0x983e5152ee66dfabULL,0xa831c66d2db43210ULL,0xb00327c898fb213fULL,0xbf597fc7beef0ee4ULL,
    0xc6e00bf33da88fc2ULL,0xd5a79147930aa725ULL,0x06ca6351e003826fULL,0x142929670a0e6e70ULL,
    0x27b70a8546d22ffcULL,0x2e1b21385c26c926ULL,0x4d2c6dfc5ac42aedULL,0x53380d139d95b3dfULL,
    0x650a73548baf63deULL,0x766a0abb3c77b2a8ULL,0x81c2c92e47edaee6ULL,0x92722c851482353bULL,
    0xa2bfe8a14cf10364ULL,0xa81a664bbc423001ULL,0xc24b8b70d0f89791ULL,0xc76c51a30654be30ULL,
    0xd192e819d6ef5218ULL,0xd69906245565a910ULL,0xf40e35855771202aULL,0x106aa07032bbd1b8ULL,
    0x19a4c116b8d2d0c8ULL,0x1e376c085141ab53ULL,0x2748774cdf8eeb99ULL,0x34b0bcb5e19b48a8ULL,
    0x391c0cb3c5c95a63ULL,0x4ed8aa4ae3418acbULL,0x5b9cca4f7763e373ULL,0x682e6ff3d6b2b8a3ULL,
    0x748f82ee5defb2fcULL,0x78a5636f43172f60ULL,0x84c87814a1f0ab72ULL,0x8cc702081a6439ecULL,
    0x90befffa23631e28ULL,0xa4506cebde82bde9ULL,0xbef9a3f7b2c67915ULL,0xc67178f2e372532bULL,
    0xca273eceea26619cULL,0xd186b8c721c0c207ULL,0xeada7dd6cde0eb1eULL,0xf57d4f7fee6ed178ULL,
    0x06f067aa72176fbaULL,0x0a637dc5a2c898a6ULL,0x113f9804bef90daeULL,0x1b710b35131c471bULL,
    0x28db77f523047d84ULL,0x32caab7b40c72493ULL,0x3c9ebe0a15c9bebcULL,0x431d67c49c100d4cULL,
    0x4cc5d4becb3e42b6ULL,0x597f299cfc657e2aULL,0x5fcb6fab3ad6faecULL,0x6c44198c4a475817ULL
};

static const uint64_t sha512_h0[8] = {
    0x6a09e667f3bcc908ULL,0xbb67ae8584caa73bULL,0x3c6ef372fe94f82bULL,0xa54ff53a5f1d36f1ULL,
    0x510e527fade682d1ULL,0x9b05688c2b3e6c1fULL,0x1f83d9abfb41bd6bULL,0x5be0cd19137e2179ULL
};

static uint64_t sha512_rotr(uint64_t x, int n) {
    return (x >> n) | (x << (64 - n));
}

static void sha512_init(sha512_ctx_t* ctx) {
    ctx->bitlen = 0;
    ctx->buflen = 0;
    memcpy(ctx->state, sha512_h0, sizeof(sha512_h0));
}

static void sha512_transform(sha512_ctx_t* ctx, const unsigned char block[128]) {
    uint64_t w[80];
    int i;
    for (i = 0; i < 16; i++) {
        w[i] = ((uint64_t)block[i * 8] << 56) | ((uint64_t)block[i * 8 + 1] << 48) |
               ((uint64_t)block[i * 8 + 2] << 40) | ((uint64_t)block[i * 8 + 3] << 32) |
               ((uint64_t)block[i * 8 + 4] << 24) | ((uint64_t)block[i * 8 + 5] << 16) |
               ((uint64_t)block[i * 8 + 6] << 8) | ((uint64_t)block[i * 8 + 7]);
    }
    for (i = 16; i < 80; i++) {
        uint64_t s0 = sha512_rotr(w[i - 15], 1) ^ sha512_rotr(w[i - 15], 8) ^ (w[i - 15] >> 7);
        uint64_t s1 = sha512_rotr(w[i - 2], 19) ^ sha512_rotr(w[i - 2], 61) ^ (w[i - 2] >> 6);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint64_t a = ctx->state[0], b = ctx->state[1], c = ctx->state[2], d = ctx->state[3];
    uint64_t e = ctx->state[4], f = ctx->state[5], g = ctx->state[6], h = ctx->state[7];
    for (i = 0; i < 80; i++) {
        uint64_t S1 = sha512_rotr(e, 14) ^ sha512_rotr(e, 18) ^ sha512_rotr(e, 41);
        uint64_t ch = (e & f) ^ (~e & g);
        uint64_t t1 = h + S1 + ch + sha512_k[i] + w[i];
        uint64_t S0 = sha512_rotr(a, 28) ^ sha512_rotr(a, 34) ^ sha512_rotr(a, 39);
        uint64_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint64_t t2 = S0 + maj;
        h = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
    }
    ctx->state[0] += a; ctx->state[1] += b; ctx->state[2] += c; ctx->state[3] += d;
    ctx->state[4] += e; ctx->state[5] += f; ctx->state[6] += g; ctx->state[7] += h;
}

static void sha512_update(sha512_ctx_t* ctx, const unsigned char* data, uint64_t len) {
    ctx->bitlen += len * 8;
    if (ctx->buflen > 0) {
        size_t fill = 128 - ctx->buflen;
        if (len < fill) {
            memcpy(ctx->buffer + ctx->buflen, data, (size_t)len);
            ctx->buflen += (size_t)len;
            return;
        }
        memcpy(ctx->buffer + ctx->buflen, data, fill);
        sha512_transform(ctx, ctx->buffer);
        data += fill;
        len -= fill;
        ctx->buflen = 0;
    }
    while (len >= 128) {
        sha512_transform(ctx, data);
        data += 128;
        len -= 128;
    }
    if (len > 0) {
        memcpy(ctx->buffer, data, (size_t)len);
        ctx->buflen = (size_t)len;
    }
}

static void sha512_final(unsigned char digest[64], sha512_ctx_t* ctx) {
    uint64_t bitlen = ctx->bitlen;
    unsigned char pad = 0x80;
    unsigned char zero = 0;
    sha512_update(ctx, &pad, 1);
    while (ctx->buflen != 112) {
        sha512_update(ctx, &zero, 1);
    }
    unsigned char bits[16];
    memset(bits, 0, sizeof(bits));
    for (int i = 0; i < 8; i++) {
        bits[8 + i] = (unsigned char)((bitlen >> (56 - i * 8)) & 0xff);
    }
    sha512_update(ctx, bits, 16);
    for (int i = 0; i < 8; i++) {
        for (int b = 0; b < 8; b++) {
            digest[i * 8 + b] = (unsigned char)((ctx->state[i] >> (56 - b * 8)) & 0xff);
        }
    }
    memset(ctx, 0, sizeof(*ctx));
}

char* dv_sha512(const char* data, int len) {
    /* SHA-512("") */
    if (!data || len <= 0) {
        return dv_strdup("cf83e1357eefb8bdf1542850d66d8007d620e4050b5715dc83f4a921d36ce9ce47d0d13c5d85f2b0ff8318d2877eec2f63b931bd47417a81a538327af927da3e");
    }
    sha512_ctx_t ctx;
    unsigned char digest[64];
    sha512_init(&ctx);
    sha512_update(&ctx, (const unsigned char*)data, (uint64_t)len);
    sha512_final(digest, &ctx);
    return hex_encode(digest, 64);
}

/* HMAC/PBKDF2-SHA256 单轮（T7D 新增）
 * 对齐 stdlib/哈希.py 的 HMAC_SHA256(key, text) 语义：
 *   hashlib.pbkdf2_hmac('sha256', password=text, salt=key, iterations=1)
 * 即 U1 = HMAC-SHA256(Key=text, Msg=key || INT32_BE(1))。消息尾部含 NUL 字节
 * （b'\x00\x00\x00\x01'），而 dv_sha256 以 strlen 取长度（非二进制安全），
 * 故在 C 层用 sha256_ctx（显式长度、二进制安全）构造完整 HMAC。 */
char* dv_pbkdf2_hmac_sha256_1(const char* pw, const char* salt) {
    if (!pw) pw = "";
    if (!salt) salt = "";
    size_t klen = strlen(pw);
    size_t slen = strlen(salt);
    unsigned char key[64];
    if (klen > 64) {
        sha256_ctx_t c;
        sha256_init(&c);
        sha256_update(&c, (const unsigned char*)pw, (uint32_t)klen);
        unsigned char d[32];
        sha256_final(d, &c);
        memcpy(key, d, 32);
        memset(key + 32, 0, 32);
    } else {
        memset(key, 0, 64);
        memcpy(key, pw, klen);
    }
    uint64_t mlen = 64 + (uint64_t)slen + 4;
    unsigned char* msg = (unsigned char*)malloc((size_t)mlen);
    if (!msg) return dv_strdup("");
    for (int i = 0; i < 64; i++) msg[i] = key[i] ^ 0x36;
    memcpy(msg + 64, salt, slen);
    msg[64 + slen] = 0;
    msg[64 + slen + 1] = 0;
    msg[64 + slen + 2] = 0;
    msg[64 + slen + 3] = 1;
    unsigned char inner[32];
    sha256_ctx_t c1;
    sha256_init(&c1);
    sha256_update(&c1, msg, (uint32_t)mlen);
    sha256_final(inner, &c1);
    free(msg);
    unsigned char outer[96];
    for (int i = 0; i < 64; i++) outer[i] = key[i] ^ 0x5c;
    memcpy(outer + 64, inner, 32);
    unsigned char dk[32];
    sha256_ctx_t c2;
    sha256_init(&c2);
    sha256_update(&c2, outer, 96);
    sha256_final(dk, &c2);
    return hex_encode(dk, 32);
}

/* ================================================================
 * JSON 操作
 * ================================================================ */

static char* list_to_json_inner(const char* list, int indent, int depth) {
    if (!list || strncmp(list, "list:", 5) != 0) return dv_strdup("[]");
    int len = atoi(list + 5);
    
    size_t est = 4;
    for (int i = 0; i < len; i++) {
        LightValue list_val;
        LightValue elem;
        dv_str(&list_val, list);
        dv_list_get(&elem, &list_val, i);
        char* es = dv_to_string(&elem);
        est += strlen(es) + 4;
        dv_buf_free_raw(es);
        dv_free(&elem);
        dv_free(&list_val);
    }
    
    char* r = (char*)malloc(est + indent * 2 + 64);
    if (!r) return dv_strdup("[]");
    
    char* wp = r;
    *wp++ = '[';
    if (indent > 0) { *wp++ = '\n'; }
    
    const char* p = strchr(list + 5, ':');
    if (!p) { *wp++ = ']'; *wp = '\0'; return r; }
    p++;
    
    for (int i = 0; i < len; i++) {
        if (indent > 0) {
            for (int s = 0; s < indent; s++) *wp++ = ' ';
        }
        
        const char* end = strchr(p, '\x1f');
        if (!end) end = p + strlen(p);
        
        int is_num = 1;
        for (const char* c = p; c < end; c++) {
            if (*c != '-' && *c != '.' && (*c < '0' || *c > '9')) { is_num = 0; break; }
        }
        
        if (is_num && end > p && *p != '.') {
            size_t len = end - p;
            memcpy(wp, p, len); wp += len;
        } else {
            *wp++ = '"';
            size_t len = end - p;
            memcpy(wp, p, len); wp += len;
            *wp++ = '"';
        }
        
        if (i < len - 1) *wp++ = ',';
        if (indent > 0) *wp++ = '\n';
        p = (*end == '\x1f') ? end + 1 : end;
    }
    
    if (indent > 0 && len > 0) {
        for (int s = 0; s < indent - 2; s++) *wp++ = ' ';
    }
    *wp++ = ']';
    *wp = '\0';
    return r;
}

char* light_list_to_json(const char* list, int indent) {
    return list_to_json_inner(list, indent, 0);
}

/* ================================================================
 * 系统操作
 * ================================================================ */

#ifdef _WIN32
/* Windows CRT `_putenv_s(name, "")` 会删除变量，无法表达「值为空串的已存在变量」；
   用覆盖表保存空值变量名，让 环境变量/环境枚举 与 POSIX `setenv(name, "", 1)` 三态一致。 */
#define DV_ENV_EMPTY_MAX 128
static char* dv_env_empty_names[DV_ENV_EMPTY_MAX];
static int dv_env_empty_count = 0;

static int dv_env_empty_find(const char* name) {
    if (!name) return -1;
    for (int i = 0; i < dv_env_empty_count; i++) {
        if (dv_env_empty_names[i] && _stricmp(dv_env_empty_names[i], name) == 0) return i;
    }
    return -1;
}

static void dv_env_empty_add(const char* name) {
    if (!name || dv_env_empty_find(name) >= 0) return;
    if (dv_env_empty_count >= DV_ENV_EMPTY_MAX) return;
    size_t n = strlen(name) + 1;
    char* copy = (char*)malloc(n);
    if (!copy) return;
    memcpy(copy, name, n);
    dv_env_empty_names[dv_env_empty_count++] = copy;
}

static void dv_env_empty_remove(const char* name) {
    int idx = dv_env_empty_find(name);
    if (idx < 0) return;
    free(dv_env_empty_names[idx]);
    dv_env_empty_names[idx] = dv_env_empty_names[--dv_env_empty_count];
    dv_env_empty_names[dv_env_empty_count] = NULL;
}
#endif

/* R154-A（L-213 根治）：缺 key 用 **NULL 指针** 表达“缺失”，不再用空串冒充。
   为什么不能用返回值字符串表达缺失：`""` 是合法的环境变量值（`export X=`），
   与“变量根本不存在”是两种状态。旧实现缺 key 返 dv_strdup("")，调用方
   （codegen 侧）拿到非 NULL 指针后无从分辨，只能一律当空串 → 三态塌成两态：
     · 缺 key 1 参：src 腿 None vs 原生 ""（分歧）；
     · 缺 key 2 参：默认值被静默丢弃（`os.light:getenv(名, 默认)` 永远走不到默认分支）。
   codegen 侧（_gen_typed_builtin 的 `环境变量` 分支）据 `ptr null` 判定缺失后
   选 null（`dv_null` 写合并槽）或回填实参默认值/变量值，与 src 腿
   `os.environ.get` 三态对齐。
   注意：name 为 NULL（非法调用）仍按缺失处理 —— 与“变量不存在”同归 null 更安全，
   避免把编程错误伪装成一个"存在的空值变量"。 */
char* dv_getenv(const char* name) {
    if (!name) return NULL;
    const char* val = getenv(name);
#ifdef _WIN32
    if (!val && dv_env_empty_find(name) >= 0) return dv_strdup("");
#endif
    return val ? dv_strdup(val) : NULL;
}

char* dv_str_join(const char* list, const char* sep) {
    if (!list || strncmp(list, "list:", 5) != 0) return dv_strdup("");
    
    const char* colon = strchr(list + 5, ':');
    if (!colon) return dv_strdup("");
    
    int64_t len = atoll(list + 5);
    if (len <= 0) return dv_strdup("");
    
    size_t sep_len = sep ? strlen(sep) : 0;
    size_t total = 0;
    const char* p = colon + 1;
    
    for (int64_t i = 0; i < len; i++) {
        const char* end = strchr(p, '\x1f');
        if (!end) end = p + strlen(p);
        total += (end - p);
        if (i < len - 1) total += sep_len;
        p = end + 1;
    }
    
    char* result = (char*)malloc(total + 1);
    if (!result) return dv_strdup("");
    
    char* wp = result;
    p = colon + 1;
    
    for (int64_t i = 0; i < len; i++) {
        const char* end = strchr(p, '\x1f');
        if (!end) end = p + strlen(p);
        size_t elen = end - p;
        memcpy(wp, p, elen);
        wp += elen;
        if (i < len - 1 && sep_len > 0) {
            memcpy(wp, sep, sep_len);
            wp += sep_len;
        }
        p = end + 1;
    }
    
    *wp = '\0';
    return result;
}

/* 原生列表版 join（T7D 新增，取代 legacy dv_str_join）。
   定界证据：dv_str_join 按旧解释器 "list:<len>:<elem>\x1f..." 序列化串解析，
   而 codegen 把原生 LightValue 列表壳（type=4 的 list_data）当 char* 传入 →
   协议不匹配恒返空串（T6A-04）。本函数吃原生 LightValue 列表：元素为字符串直用，
   否则按 转文本（dv_to_string）拼接 —— 与 workaround 前 stdlib 手写 _格_连接
   行为一致，分隔符取 sep 的 str 字段。 */
void dv_list_join(LightValue* result, LightValue* list, LightValue* sep) {
    dv_str(result, "");
    if (!list || list->type != 4 || !list->list_data || list->list_size <= 0) return;
    const char* sep_str = (sep && sep->type == 3 && sep->str) ? sep->str : "";
    size_t sep_len = strlen(sep_str);
    size_t total = 0;
    for (int i = 0; i < list->list_size; i++) {
        LightValue* e = list->list_data[i];
        if (!e) continue;
        e = dv_deref(e);
        size_t elen = 0;
        if (e->type == 3 && e->str) {
            elen = strlen(e->str);
        } else {
            char* s = dv_to_string_depth(e, 1);
            if (s) { elen = strlen(s); dv_buf_free_raw(s); }
        }
        total += elen;
        if (i < list->list_size - 1) total += sep_len;
    }
    char* out = dv_tmp_alloc(total + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (!out) return;
    char* wp = out;
    for (int i = 0; i < list->list_size; i++) {
        LightValue* e = list->list_data[i];
        if (!e) continue;
        e = dv_deref(e);
        char* s = NULL;
        int owned = 0;
        if (e->type == 3 && e->str) {
            s = e->str;
        } else {
            s = dv_to_string_depth(e, 1);
            owned = 1;
        }
        size_t elen = s ? strlen(s) : 0;
        if (elen) { memcpy(wp, s, elen); wp += elen; }
        if (owned) dv_buf_free_raw(s);
        if (i < list->list_size - 1 && sep_len > 0) {
            memcpy(wp, sep_str, sep_len);
            wp += sep_len;
        }
    }
    *wp = '\0';
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = out;
    result->boolean = 0;
}

int dv_setenv(const char* name, const char* value) {
    if (!name || !value) return -1;
#ifdef _WIN32
    if (value[0] == '\0') {
        int rc = _putenv_s(name, "") == 0 ? 0 : -1;
        if (rc == 0) dv_env_empty_add(name);
        return rc;
    }
    dv_env_empty_remove(name);
    return _putenv_s(name, value) == 0 ? 0 : -1;
#else
    return setenv(name, value, 1);
#endif
}

char* dv_getcwd(void) {
    char buf[4096];
#ifdef _WIN32
    if (_getcwd(buf, sizeof(buf)) == NULL) return dv_strdup("");
#else
    if (getcwd(buf, sizeof(buf)) == NULL) return dv_strdup("");
#endif
    return dv_strdup(buf);
}

/* T-1034：当前进程号（对齐 Python os.getpid）。返回 i64 与原生 INT 口径一致；
   Windows 走 <process.h> 的 _getpid()，POSIX 走 <unistd.h> 的 getpid()。 */
int64_t dv_getpid(void) {
#ifdef _WIN32
    return (int64_t)_getpid();
#else
    return (int64_t)getpid();
#endif
}

int dv_chdir(const char* path) {
    if (!path) return -1;
#ifdef _WIN32
    return _chdir(path);
#else
    return chdir(path);
#endif
}

int dv_system(const char* cmd) {
    if (!cmd) return -1;
    return system(cmd);
}

void dv_exit(int code) {
    exit(code);
}

static int _dv_argc = 0;
static char** _dv_argv = NULL;

#ifdef _WIN32
/* L-262 / T-0249：Windows 上 CRT 交给 main 的 argv 是按 ANSI/OEM 代码页解码的
 * 窄字节（en-US runner 的 ACP=1252），中文实参在进入 main 之前就已经被改写成
 * '?' —— 再往后怎么转码都救不回来。所以 Windows 分支不再从 argc/argv 取参，
 * 改走宽字符入口：GetCommandLineW + CommandLineToArgvW，逐格按 CP_UTF8 窄化后
 * 存回 _dv_argv，使 dv_get_args 与其它 dv_* 入口一样只见到 UTF-8 字节流。
 * 非 Windows 平台的 argv 本身就是 UTF-8，dv_init_args 原样保存（见 #else）。 */
static char* _dv_wide_to_utf8(const WCHAR* w) {
    if (!w) return NULL;
    int n = WideCharToMultiByte(CP_UTF8, 0, w, -1, NULL, 0, NULL, NULL);
    if (n <= 0) return NULL;
    char* out = (char*)malloc((size_t)n);
    if (!out) return NULL;
    if (WideCharToMultiByte(CP_UTF8, 0, w, -1, out, n, NULL, NULL) <= 0) {
        free(out);
        return NULL;
    }
    return out;
}

static void _dv_init_args_win(void) {
    int argc = 0;
    LPWSTR* wargv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!wargv || argc <= 0) {
        if (wargv) LocalFree((HLOCAL)wargv);
        _dv_argc = 0;
        _dv_argv = NULL;
        return;
    }
    char** argv = (char**)calloc((size_t)argc, sizeof(char*));
    if (!argv) {
        LocalFree((HLOCAL)wargv);
        _dv_argc = 0;
        _dv_argv = NULL;
        return;
    }
    for (int i = 0; i < argc; i++) {
        argv[i] = _dv_wide_to_utf8(wargv[i]);
        /* 单格转换失败也留一格空串，绝不让表断在中间（长度口径仍对齐） */
        if (!argv[i]) argv[i] = dv_strdup("");
    }
    LocalFree((HLOCAL)wargv);
    _dv_argc = argc;
    _dv_argv = argv;
}
#endif

void dv_init_args(int argc, char** argv) {
#ifdef _WIN32
    /* CRT 的 argc/argv 已按 ACP 解码，不可信：一律从宽字符命令行重建 */
    (void)argc;
    (void)argv;
    _dv_init_args_win();
#else
    _dv_argc = argc;
    _dv_argv = argv;
#endif
}

/* L-262：把 argv 里的一格按 UTF-8 取出来。
 *
 * Windows 分支的 _dv_argv 由 _dv_init_args_win 用宽字符入口重建，已经是 UTF-8
 * 字节流，这里原样落值，不再做代码页猜测（历史上的两跳转码
 * MultiByteToWideChar(CP_ACP) → WideCharToMultiByte(CP_UTF8) 正是 en-US runner
 * 上中文实参变 '?' 的病灶，已删除）。
 * 非 Windows 平台 argv 本身就是 UTF-8，同样原样使用。 */
static void _dv_arg_to_str(LightValue* result, const char* raw) {
    dv_str(result, raw ? raw : "");
}

void dv_get_args(LightValue* result) {
    dv_list_new(result);
    if (_dv_argc <= 0 || !_dv_argv) return;
    /* L-262：跳过 argv[0]（程序自身路径），对齐 `sys.argv[1:]` 口径。
       argv[0] 是**产物自己的路径**（原生产物是独立进程），而转译腿的
       `参数列表()` 是 CLI 注入的用户实参、不含程序名 —— 不跳这一格，
       两条腿就差 1，且 `参数列表()[0]` 会静默取到不同的东西。 */
    for (int i = 1; i < _dv_argc; i++) {
        LightValue elem;
        _dv_arg_to_str(&elem, _dv_argv[i]);
        LightValue tmp;
        dv_list_append(&tmp, result, &elem);
        dv_free(result);
        dv_clone(result, &tmp);
        dv_free(&elem);
        dv_free(&tmp);
    }
}

/* ================================================================
 * 异常处理 (Try/Catch/Throw)
 * ================================================================ */

#include <setjmp.h>

#define MAX_TRY_DEPTH 16
static jmp_buf __dv_jmp_bufs[MAX_TRY_DEPTH];
static int __dv_try_level = -1;
static char __dv_exception_str[1024];
static void* __dv_current_jmp_buf = NULL;  // 当前活跃的 jmp_buf

/* 调用栈追踪系统 */
#define MAX_CALL_STACK 64
#define MAX_STACK_ENTRY_LEN 128
typedef struct {
    char func_name[MAX_STACK_ENTRY_LEN];
    char file_name[MAX_STACK_ENTRY_LEN];
    int line_number;
} StackEntry;

static StackEntry __dv_call_stack[MAX_CALL_STACK];
static int __dv_call_stack_size = 0;

/* 【R138-A 流X / L-187 残余】每个 try 级别的「进入前调用栈深度」快照。
 * longjmp 会跨过 __dv_call_stack 上的帧（那些帧的 dv_stack_pop 永不执行），
 * 因此 dv_try_pop 必须把栈深度截断回进入 try 前的值，否则异常对象的
 * 「栈追踪」字段会带上前序调用的残留帧（栈深度单调累积）。 */
static int __dv_try_saved_stack_size[MAX_TRY_DEPTH];

void dv_stack_push(const char* func_name, const char* file_name, int line_number) {
    if (__dv_call_stack_size < MAX_CALL_STACK) {
        StackEntry* entry = &__dv_call_stack[__dv_call_stack_size];
        strncpy(entry->func_name, func_name ? func_name : "unknown", MAX_STACK_ENTRY_LEN - 1);
        entry->func_name[MAX_STACK_ENTRY_LEN - 1] = '\0';
        strncpy(entry->file_name, file_name ? file_name : "", MAX_STACK_ENTRY_LEN - 1);
        entry->file_name[MAX_STACK_ENTRY_LEN - 1] = '\0';
        entry->line_number = line_number;
        __dv_call_stack_size++;
    }
}

void dv_stack_pop(void) {
    if (__dv_call_stack_size > 0) {
        __dv_call_stack_size--;
    }
}

int dv_get_stack_trace(char* buf, int buf_size) {
    if (!buf || buf_size <= 0) return 0;
    buf[0] = '\0';
    
    for (int i = __dv_call_stack_size - 1; i >= 0; i--) {
        StackEntry* entry = &__dv_call_stack[i];
        char entry_str[MAX_STACK_ENTRY_LEN * 2];
        if (entry->line_number > 0) {
            snprintf(entry_str, sizeof(entry_str), "    at %s (%s:%d)\n",
                    entry->func_name, entry->file_name, entry->line_number);
        } else {
            snprintf(entry_str, sizeof(entry_str), "    at %s\n", entry->func_name);
        }
        strncat(buf, entry_str, buf_size - strlen(buf) - 1);
    }
    return (int)strlen(buf);
}

int dv_get_stack_size(void) {
    return __dv_call_stack_size;
}

void dv_clear_stack_trace(void) {
    __dv_call_stack_size = 0;
}

void dv_try_enter(int* result, void* jmp_buf_ptr) {
    __dv_try_level++;
    if (__dv_try_level < MAX_TRY_DEPTH) {
        int r = setjmp(__dv_jmp_bufs[__dv_try_level]);
        *result = r;
        if (r != 0) {
            __dv_try_level--;
            return;
        }
    } else {
        *result = 0;
    }
}

void* dv_try_push(void) {
    __dv_try_level++;
    if (__dv_try_level >= MAX_TRY_DEPTH) {
        __dv_try_level--;
        return NULL;
    }
    /* 【R138-A 流X / L-187 残余】保存进入 try 前的调用栈深度，供 dv_try_pop 截断 */
    __dv_try_saved_stack_size[__dv_try_level] = __dv_call_stack_size;
    return (void*)__dv_jmp_bufs[__dv_try_level];
}

int dv_setjmp_at_level(int level) {
    if (level < 0 || level >= MAX_TRY_DEPTH) return -1;
    return setjmp(__dv_jmp_bufs[level]);
}

void dv_try_pop(void) {
    if (__dv_try_level >= 0) {
        /* 【R138-A 流X / L-187 残余】把调用栈深度截断回进入该 try 前的快照。
         * longjmp 跨过的帧永不 dv_stack_pop（catch 分发路径也经此处），
         * 不截断会让 __dv_call_stack_size 残留高位帧，异常对象「栈追踪」串台。 */
        if (__dv_call_stack_size > __dv_try_saved_stack_size[__dv_try_level])
            __dv_call_stack_size = __dv_try_saved_stack_size[__dv_try_level];
        __dv_try_level--;
    }
    /* R161-C（L-235）：catch 分发块无条件发射 dv_try_pop。正常 longjmp 路径下
     * level ≥ 0（有帧可弹）；但从 **await 异常分支**进入 catch 时，本协程的 try
     * 帧可能已在 `dv_coro_resume` 的上下文切换里被复位掉（level 已是 -1 或别人的
     * 帧）。此处**幂等**：无帧则视作 no-op，绝不越界减到负数（那会让后续
     * dv_throw_exception 读到 __dv_jmp_bufs[-1] ⇒ 未定义行为）。 */
    if (__dv_try_level < -1) __dv_try_level = -1;
}

void dv_try_end(void) {
    if (__dv_try_level >= 0) __dv_try_level--;
}

void dv_throw(LightValue* exc) {
    if (__dv_try_level < 0 || __dv_try_level >= MAX_TRY_DEPTH) return;
    char* s = dv_to_string(exc);
    strncpy(__dv_exception_str, s ? s : "unknown", 1023);
    __dv_exception_str[1023] = '\0';
    dv_buf_free_raw(s);
    int level = __dv_try_level;
    longjmp(__dv_jmp_bufs[level], 1);
}

char* dv_get_exception_str(void) {
    return __dv_exception_str;
}

void dv_clear_exception(void) {
    __dv_exception_str[0] = '\0';
}

/* ================================================================
 * 异常类系统（基于类系统的异常）
 * ================================================================ */

/* 前置声明和常量 */
#ifndef MAX_CLASS_NAME_LEN
#define MAX_CLASS_NAME_LEN 64
#endif
void dv_get_class_name(LightValue* obj, char* buf, int buf_size);
int dv_is_object(LightValue* v);
int dv_isinstance(LightValue* obj, const char* class_name);
int dv_isinstance_value(LightValue* obj, LightValue* class_value);
void dv_class_get_member(LightValue* result, LightValue* obj, const char* field_name);
void dv_class_set_member(LightValue* obj, const char* field_name, LightValue* value);
void dv_class_new_named(LightValue* result, const char* class_name);  // 前向声明

static LightValue __dv_current_exception_obj;
static int __dv_has_exception_obj = 0;

void dv_throw_exception(LightValue* exception_obj) {
    /* 【R142-C / L-187 残余】rethrow 保护：异常对象可能已被抛过一次，
     * 「栈追踪」字段已含原始抛出点（如 catch 不匹配 rethrow、catch 内再抛、
     * finally 穿透后 rethrow 这些路径）。若已有非空栈追踪，**不再覆盖**，
     * 否则用截断后的栈抹掉原始帧，与 Python 腿 traceback 分叉。
     * 首次抛时 dv_create_exception_with_cause 已把该字段设为空串，正常写入。 */
    int has_stack = 0;
    if (exception_obj && dv_is_object(exception_obj)) {
        LightValue existing_stack;
        dv_null(&existing_stack);
        dv_class_get_member(&existing_stack, exception_obj, "栈追踪");
        if (existing_stack.type == 3 && existing_stack.str && existing_stack.str[0]) {
            has_stack = 1;
        }
        dv_free(&existing_stack);
    }

    /* 获取当前栈追踪（仅首次抛写，rethrow 保留原始） */
    char stack_trace[4096];
    dv_get_stack_trace(stack_trace, sizeof(stack_trace));

    if (!has_stack) {
        /* 设置异常的栈追踪属性 */
        LightValue stack_val;
        dv_str(&stack_val, stack_trace);
        dv_class_set_member(exception_obj, "栈追踪", &stack_val);
        dv_free(&stack_val);
    }
    
    if (__dv_try_level < 0 || __dv_try_level >= MAX_TRY_DEPTH) {
        /* 没有 try 块，直接打印错误信息并退出 */
        char class_name[MAX_CLASS_NAME_LEN];
        dv_get_class_name(exception_obj, class_name, sizeof(class_name));
        
        LightValue msg_val;
        dv_null(&msg_val);
        dv_class_get_member(&msg_val, exception_obj, "消息");
        char* msg_str = dv_to_string(&msg_val);
        
        fprintf(stderr, "未捕获的异常: %s: %s\n", 
                class_name[0] ? class_name : "未知异常",
                msg_str ? msg_str : "");
        if (stack_trace[0]) {
            fprintf(stderr, "调用栈:\n%s", stack_trace);
        }
        dv_buf_free_raw(msg_str);
        dv_free(&msg_val);
        exit(1);
    }
    
    /* 保存异常对象 */
    dv_clone(&__dv_current_exception_obj, exception_obj);
    __dv_has_exception_obj = 1;
    
    /* 同时保存字符串形式，用于向后兼容 */
    char* s = dv_to_string(exception_obj);
    strncpy(__dv_exception_str, s ? s : "unknown", 1023);
    __dv_exception_str[1023] = '\0';
    dv_buf_free_raw(s);
    
    int level = __dv_try_level;
    longjmp(__dv_jmp_bufs[level], 1);
}

/* 创建带原因的异常 */
void dv_create_exception_with_cause(LightValue* result, const char* class_name, 
                                   const char* message, LightValue* cause) {
    /* 先创建普通异常对象 */
    dv_class_new_named(result, class_name);
    
    /* 设置消息 */
    LightValue msg_val;
    dv_str(&msg_val, message ? message : "");
    dv_class_set_member(result, "消息", &msg_val);
    dv_free(&msg_val);
    
    /* 如果有原因，设置原因属性 */
    if (cause) {
        LightValue cause_clone;
        dv_clone(&cause_clone, cause);
        dv_class_set_member(result, "原因", &cause_clone);
        dv_free(&cause_clone);
    }
    
    /* 设置空栈追踪（稍后抛出时会填充） */
    LightValue empty_stack;
    dv_str(&empty_stack, "");
    dv_class_set_member(result, "栈追踪", &empty_stack);
    dv_free(&empty_stack);
}

/* 获取异常的完整描述（包括原因链） */
int dv_exception_to_full_string(LightValue* exception_obj, char* buf, int buf_size) {
    if (!buf || buf_size <= 0) return 0;
    buf[0] = '\0';
    
    LightValue current_ex;
    dv_clone(&current_ex, exception_obj);
    
    int depth = 0;
    while (current_ex.type == 6 && dv_is_object(&current_ex)) {  // TYPE_OBJ
        if (depth > 0) {
            strncat(buf, "\n原因: ", buf_size - strlen(buf) - 1);
        }
        
        char class_name[MAX_CLASS_NAME_LEN];
        dv_get_class_name(&current_ex, class_name, sizeof(class_name));
        
        LightValue msg_val;
        dv_null(&msg_val);
        dv_class_get_member(&msg_val, &current_ex, "消息");
        char* msg_str = dv_to_string(&msg_val);
        
        char ex_line[512];
        snprintf(ex_line, sizeof(ex_line), "%s: %s", 
                class_name[0] ? class_name : "异常",
                msg_str ? msg_str : "");
        strncat(buf, ex_line, buf_size - strlen(buf) - 1);
        
        dv_buf_free_raw(msg_str);
        dv_free(&msg_val);
        
        /* 获取栈追踪 */
        LightValue stack_val;
        dv_null(&stack_val);
        dv_class_get_member(&stack_val, &current_ex, "栈追踪");
        char* stack_str = dv_to_string(&stack_val);
        if (stack_str && stack_str[0]) {
            strncat(buf, "\n调用栈:\n", buf_size - strlen(buf) - 1);
            strncat(buf, stack_str, buf_size - strlen(buf) - 1);
        }
        dv_buf_free_raw(stack_str);
        dv_free(&stack_val);
        
        /* 获取原因，继续循环 */
        LightValue next_ex;
        dv_null(&next_ex);
        dv_class_get_member(&next_ex, &current_ex, "原因");
        
        dv_free(&current_ex);
        
        if (next_ex.type == 6 && dv_is_object(&next_ex)) {
            dv_clone(&current_ex, &next_ex);
            dv_free(&next_ex);
            depth++;
        } else {
            dv_free(&next_ex);
            break;
        }
        
        if (depth > 10) break;  // 防止循环引用
    }
    
    dv_free(&current_ex);
    return (int)strlen(buf);
}

void dv_get_current_exception(LightValue* result) {
    if (__dv_has_exception_obj) {
        dv_clone(result, &__dv_current_exception_obj);
    } else {
        dv_str(result, __dv_exception_str);
    }
}

/* R161-C（L-235）：**不 longjmp** 地登记当前异常。
 *
 * 用途：协程 await 拿到「被等待协程以未捕获异常终结」后，awaiter 需要走自己的
 * catch 分发，但**不能**用 `dv_throw_exception`——那会 longjmp 到全局 try 栈顶的
 * setjmp 缓冲；若 awaiter 的 try 帧是在**挂起之前**建立的，其 C 栈帧已随挂起销毁，
 * longjmp 过去就是未定义行为（实测静默吞异常或跳错帧）。
 * 由 codegen 在 await 点直接 `br` 到本协程 IR 里真实存在的 catch 块，
 * 再用本函数把异常登记进全局「当前异常」，使 catch 变量的
 * `dv_get_current_exception` 取到正确对象。 */
void dv_set_current_exception(LightValue* exc) {
    if (!exc) return;
    dv_clone(&__dv_current_exception_obj, exc);
    __dv_has_exception_obj = 1;
    {
        char* s = dv_to_string(exc);
        strncpy(__dv_exception_str, s ? s : "unknown", 1023);
        __dv_exception_str[1023] = '\0';
        dv_buf_free_raw(s);
    }
}

int dv_exception_match(LightValue* ex, const char* type_name) {
    if (!ex || !type_name) return 0;

    /* T-0955：`捕获 异常 e:` 是 lightharness / 现代光明代码的统一兜底写法，
     * parser 把它解析成 catch_type="异常" + catch_var="e"。此前对象异常走
     * dv_isinstance("BlockingIOError","异常") 恒假，导致所有 `捕获 异常 e`
     * 都接不住异常（异常继续向外逃逸）。对齐 Python `except Exception`：
     * 「异常 / Exception / BaseException」作为捕获类型时匹配任意抛出的异常
     * 对象；具体类型名（ValueError/BlockingIOError/...）仍走 isinstance。 */
    if (dv_is_object(ex)) {
        if (strcmp(type_name, "异常") == 0 || strcmp(type_name, "Exception") == 0
            || strcmp(type_name, "BaseException") == 0) {
            return 1;
        }
        return dv_isinstance(ex, type_name);
    }

    /* 字符串异常：特殊处理，匹配 "异常" 或 "Exception" */
    if (ex->type == 3 && ex->str) {
        if (strcmp(type_name, "异常") == 0 || strcmp(type_name, "Exception") == 0) {
            return 1;
        }
    }

    return 0;
}

void dv_clear_exception_obj(void) {
    if (__dv_has_exception_obj) {
        dv_free(&__dv_current_exception_obj);
        __dv_has_exception_obj = 0;
    }
    __dv_exception_str[0] = '\0';
}

/* 转换为字符串 */
/* ================================================================
 * 类型转换
 * ================================================================ */

void dv_to_int(LightValue* result, LightValue* v) {
    if (v->type == 1) {
        dv_clone(result, v);
        return;
    }
    if (v->type == 5) {
        /* R13A（R12A-L2001）：bool→int 运行时映射，对齐 Python int(True)=1。
         * bool dv 的真值在 boolean 字段（i64 字段恒 0）。 */
        result->type = 1;
        result->i64 = v->boolean ? 1 : 0;
        result->f64 = 0.0;
        result->str = NULL;
        result->boolean = 0;
        return;
    }
    if (v->type == 2) {
        result->type = 1;
        result->i64 = (int64_t)v->f64;
        result->f64 = 0.0;
        result->str = NULL;
        result->boolean = 0;
        return;
    }
    if (v->type == 3 && v->str) {
        int64_t val = 0;
        if (v->str[0] == '-' || v->str[0] == '+') {
            int sign = (v->str[0] == '-') ? -1 : 1;
            val = 0;
            for (const char* p = v->str + 1; *p; p++) {
                if (*p >= '0' && *p <= '9') {
                    val = val * 10 + (*p - '0');
                } else {
                    break;
                }
            }
            val *= sign;
        } else {
            val = 0;
            for (const char* p = v->str; *p; p++) {
                if (*p >= '0' && *p <= '9') {
                    val = val * 10 + (*p - '0');
                } else {
                    break;
                }
            }
        }
        result->type = 1;
        result->i64 = val;
        result->f64 = 0.0;
        result->str = NULL;
        result->boolean = 0;
        return;
    }
    result->type = 1;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

void dv_to_float(LightValue* result, LightValue* v) {
    /* R12B：REF 解引用——dv_dict_get 返回 type=8 REF（指向字典内部存储值）。
       其它标量转换器（dv_to_i64/f64/bool/string）均以 dv_deref 开头，唯独此处
       遗漏：dict 取出的数值经真除（dv_to_float 预转换）路径被当成 0.0。
       （R11A-04：`v 除以 2` 返 0，整除不受影响——dv_div 内部 dv_to_f64 会 deref。） */
    v = dv_deref(v);
    if (v->type == 2) {
        dv_clone(result, v);
        return;
    }
    if (v->type == 1) {
        result->type = 2;
        result->i64 = 0;
        result->f64 = (double)v->i64;
        result->str = NULL;
        result->boolean = 0;
        return;
    }
    if (v->type == 3 && v->str) {
        double val = 0.0;
        int i = 0;
        int sign = 1;
        if (v->str[0] == '-') {
            sign = -1;
            i = 1;
        } else if (v->str[0] == '+') {
            i = 1;
        }
        for (; v->str[i]; i++) {
            if (v->str[i] >= '0' && v->str[i] <= '9') {
                val = val * 10 + (v->str[i] - '0');
            } else if (v->str[i] == '.') {
                double frac = 0.1;
                i++;
                for (; v->str[i]; i++) {
                    if (v->str[i] >= '0' && v->str[i] <= '9') {
                        val += (v->str[i] - '0') * frac;
                        frac *= 0.1;
                    } else {
                        break;
                    }
                }
                break;
            } else {
                break;
            }
        }
        result->type = 2;
        result->i64 = 0;
        result->f64 = val * sign;
        result->str = NULL;
        result->boolean = 0;
        return;
    }
    result->type = 2;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
}

void dv_to_bool_val(LightValue* result, LightValue* v) {
    int b = dv_to_bool(v);
    result->type = 5;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = b;
}

void dv_value_to_string(LightValue* result, LightValue* v) {
    char* s = dv_to_string(v);
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    /* R161-B（L-217，P4 同族）：repr 结果是**临时值**（只活一条表达式）→ 临时表。
     * 注意 `dv_to_string` 本身仍返回普通 malloc（它的调用方会 free 它），不能改。 */
    result->str = dv_tmp_strdup(s ? s : "");
    result->boolean = 0;
    dv_buf_free_raw(s);
}

/* ================================================================
 * 类 / 对象支持
 * ================================================================ */

/* 对象内部表示: "obj:field1\x1evalue1\x1efield2\x1evalue2..." */
#define OBJ_PREFIX "obj:"

/* ----------------------------------------------------------------
 * 对象缓冲唯一所有权辅助（P0-2 验收④：消除 dv_class_set_member 的 UAF 止血泄漏）
 *
 * 原生腿中对象以 type==3 字符串（"obj:" 前缀）表示，str 指向一块堆缓冲。
 * 该缓冲会被 dv_class_set_member 反复 free+realloc，且方法 prologue 会把 %self
 * 按值拷进局部 己（共享同一缓冲指针）——若直接 free 会造成 UAF。故采用「唯一所有权
 * + 深拷贝」模型（不需要全局引用计数）：
 *   - dv_obj_deepcopy_self：prologue / 赋值时把持有者的对象缓冲深拷贝到独立堆块，
 *     使每个持有者各有独立缓冲，set_member 的 free+realloc 不再波及他人（修复 UAF）。
 *   - dv_obj_release_slot：覆盖写前释放槽位旧有的对象缓冲（writeback 把 己 归位到
 *     %self 前，调用方旧缓冲已无其它持有者，可安全释放 → 消除 per-set_member 增长）。
 *   - dv_value_disown：writeback 移动后清空槽位 str，使后续释放对该槽位为无操作，
 *     避免与调用方/方法出口的重复释放造成双重释放。
 * 对象缓冲是普通 malloc 字符串，由 dv_free 的 type-3 分支统一 free（程序退出时
 * 由 OS 回收；本仓代码生成器不在局部槽位出口 emit dv_free，属既有模型）。
 * ---------------------------------------------------------------- */
int dv_is_obj_buffer(const char* s) {
    return s && strncmp(s, OBJ_PREFIX, strlen(OBJ_PREFIX)) == 0;
}
void dv_obj_release_slot(LightValue* v) {
    if (v && v->type == 3 && dv_is_obj_buffer(v->str)) {
        dv_buf_free_raw(v->str);   /* R161-B：OBJ 缓冲现带 header，必须按 tag 释放 */
        v->str = NULL;
    }
}
void dv_obj_deepcopy_self(LightValue* v) {
    if (v && v->type == 3 && dv_is_obj_buffer(v->str)) {
        char* d = dv_strdup(v->str);
        if (d) v->str = d;
    }
}
void dv_value_disown(LightValue* v) {
    if (v) v->str = NULL;
}

void dv_class_new(LightValue* result, int num_fields) {
    char prefix[32];
    snprintf(prefix, sizeof(prefix), "%s%d:", OBJ_PREFIX, num_fields);
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = dv_strdup(prefix);
    result->boolean = 0;
}

/* ================================================================
 * 字段值的有类型序列化（让列表/字典等类型能在对象字段的字符串存储中无损往返）
 *
 * 原生腿的对象字段原本只能用 int/float/字符串三种类型：列表/字典经 dv_to_string
 * 变成字符串、读回时又被当成字符串，导致 己.字段.追加 每次都从空列表重新开始
 * （SSE 等依赖「列表型实例字段」的模块在原生后端产出 0 事件的根因）。
 *
 * 这里把字段值序列化为「带类型标记的自描述字符串」，格式（均不含 \x1F 字段分隔符）：
 *   N              空
 *   B0 / B1        布尔
 *   I<十进制>      整数
 *   F<十进制>      浮点
 *   S<len>:<raw>   字符串，len 为字符数，后跟 ':' 与原始内容
 *   L<count>:<e1><e2>...  列表，count 为元素数，各元素为完整自描述编码
 *   D<count>:<k1><v1>...  字典，count 为键值对数
 * ================================================================ */
/* T-1319 重写：自描述编码序列化/解析。
 * 旧实现问题：
 *   1) 序列化每个容器都要先递归序列化全部子项算长度、再递归序列化一遍写内容，
 *      两倍工作量；且无环检测，自引用容器无限递归。
 *   2) 每个函数值每次序列化都新建句柄+深拷贝 env，重复赋值把 2048 句柄耗尽后
 *      静默落成 N（闭包读回变 null）。
 *   3) 解析时列表逐元素 dv_list_append（内部再 dv_clone 一遍）、字典逐条
 *      dv_dict_set（内部再 dv_deep_clone 一遍），大注册表解析退化为 O(n²)。
 * 现改为：
 *   - 单趟增长缓冲输出，格式与原编码逐字节一致；
 *   - 递归栈环检测 + 深度/节点预算，命中即落 N，保证有界时间返回；
 *   - 函数值经 dv_closure_handle_intern 按闭包实例去重（同一实例只登记一次）；
 *   - 解析按“所有权移交”直接挂到容器，不做第二次克隆；并有深度上界。
 * ================================================================ */
#define DV_SER_MAX_DEPTH 128
#define DV_SER_NODE_BUDGET 2000000L

typedef struct {
    char* data;
    size_t len;
    size_t cap;
    int oom;
} DvSerBuf;

static int dv_ser_reserve(DvSerBuf* b, size_t extra) {
    if (b->oom) return 0;
    size_t need = b->len + extra + 1;
    if (need <= b->cap) return 1;
    size_t nc = b->cap > 0 ? b->cap : 128;
    while (nc < need) nc *= 2;
    char* nd = (char*)realloc(b->data, nc);
    if (!nd) { b->oom = 1; return 0; }
    b->data = nd;
    b->cap = nc;
    return 1;
}

static void dv_ser_append(DvSerBuf* b, const char* s, size_t n) {
    if (!dv_ser_reserve(b, n)) return;
    if (n) memcpy(b->data + b->len, s, n);
    b->len += n;
    b->data[b->len] = '\0';
}

static void dv_ser_append_cstr(DvSerBuf* b, const char* s) {
    dv_ser_append(b, s, strlen(s));
}

typedef struct {
    const LightValue* active[DV_SER_MAX_DEPTH];
    int depth;
    long nodes;
} DvSerCtx;

static int dv_ser_is_active(const DvSerCtx* ctx, const LightValue* v) {
    for (int i = 0; i < ctx->depth; i++) {
        if (ctx->active[i] == v) return 1;
    }
    return 0;
}

static void dv_ser_typed_buf(DvSerBuf* b, LightValue* v, DvSerCtx* ctx);

/* 解析侧“所有权移交”写入列表：直接存 elem 结构体（elem 不再由调用方释放）。 */
static void dv_list_push_owned(LightValue* list, LightValue* elem) {
    if (!list || list->type != 4 || !elem) return;
    if (list->list_size >= list->list_capacity) {
        int nc = list->list_capacity * 2;
        if (nc < 4) nc = 4;
        LightValue** nd = (LightValue**)realloc(list->list_data, (size_t)nc * sizeof(LightValue*));
        if (!nd) return;
        list->list_data = nd;
        list->list_capacity = nc;
    }
    LightValue* p = (LightValue*)malloc(sizeof(LightValue));
    if (!p) return;
    *p = *elem;
    memset(elem, 0, sizeof(*elem));   /* 所有权已移交 */
    list->list_data[list->list_size++] = p;
}

/* 解析侧“所有权移交”写入字典：键存在则替换（复用槽位指针）。 */
static void dv_dict_put_owned(LightValue* dict, LightValue* key, LightValue* val) {
    if (!dict || dict->type != 7 || !key || !val) return;
    int64_t idx = dv_dict_find(dict, key);
    if (idx >= 0) {
        LightValue* old_k = dict->list_data[2 * idx];
        LightValue* old_v = dict->list_data[2 * idx + 1];
        if (old_k) { dv_free(old_k); *old_k = *key; memset(key, 0, sizeof(*key)); }
        if (old_v) { dv_free(old_v); *old_v = *val; memset(val, 0, sizeof(*val)); }
        return;
    }
    if (dict->list_size >= dict->list_capacity) {
        int nc = dict->list_capacity * 2;
        if (nc < 8) nc = 8;
        LightValue** nd = (LightValue**)realloc(dict->list_data, (size_t)nc * 2 * sizeof(LightValue*));
        if (!nd) return;
        for (int i = dict->list_capacity * 2; i < nc * 2; i++) nd[i] = NULL;
        dict->list_data = nd;
        dict->list_capacity = nc;
    }
    LightValue* kp = (LightValue*)malloc(sizeof(LightValue));
    LightValue* vp = (LightValue*)malloc(sizeof(LightValue));
    if (!kp || !vp) { free(kp); free(vp); return; }
    *kp = *key; *vp = *val;
    memset(key, 0, sizeof(*key));
    memset(val, 0, sizeof(*val));
    dict->list_data[2 * dict->list_size] = kp;
    dict->list_data[2 * dict->list_size + 1] = vp;
    dict->list_size++;
}

static void dv_ser_typed_buf(DvSerBuf* b, LightValue* v, DvSerCtx* ctx) {
    v = dv_deref(v);
    if (!v) { dv_ser_append_cstr(b, "N"); return; }
    char num[64];
    switch (v->type) {
        case 0: dv_ser_append_cstr(b, "N"); return;
        case 5: dv_ser_append_cstr(b, v->boolean ? "B1" : "B0"); return;
        case 1:
            snprintf(num, sizeof(num), "I%lld", (long long)v->i64);
            dv_ser_append_cstr(b, num); return;
        case 2:
            snprintf(num, sizeof(num), "F%g", v->f64);
            dv_ser_append_cstr(b, num); return;
        case 3: {
            size_t len = v->str ? strlen(v->str) : 0;
            snprintf(num, sizeof(num), "S%zu:", len);
            dv_ser_append_cstr(b, num);
            if (len && v->str) dv_ser_append(b, v->str, len);
            return;
        }
        /* T-0609：bytes 字段自描述编码 `Y<len>:<raw>`，内嵌 NUL 无损往返。 */
        case LV_TYPE_BYTES: {
            size_t len = v->i64 > 0 ? (size_t)v->i64 : 0;
            snprintf(num, sizeof(num), "Y%zu:", len);
            dv_ser_append_cstr(b, num);
            if (len && v->str) dv_ser_append(b, v->str, len);
            return;
        }
        case 4:
        case 7: {
            /* 循环回边 / 超深 / 超预算：落 N，保证有界返回 */
            if (dv_ser_is_active(ctx, v)) { dv_ser_append_cstr(b, "N"); return; }
            if (ctx->depth >= DV_SER_MAX_DEPTH || ++ctx->nodes > DV_SER_NODE_BUDGET) {
                dv_ser_append_cstr(b, "N"); return;
            }
            int pairs = v->list_size;
            if (v->type == 4) {
                snprintf(num, sizeof(num), "L%d:", pairs);
                dv_ser_append_cstr(b, num);
            } else {
                snprintf(num, sizeof(num), "D%d:", pairs);
                dv_ser_append_cstr(b, num);
            }
            if (!v->list_data) return;
            int total = (v->type == 7) ? pairs * 2 : pairs;
            ctx->active[ctx->depth++] = v;
            for (int i = 0; i < total; i++) {
                if (b->oom) break;
                dv_ser_typed_buf(b, v->list_data[i], ctx);
            }
            ctx->depth--;
            return;
        }
        case 8: {
            /* poller 句柄按稳定编号往返；普通 REF 值则序列化其目标值。 */
            int hid = dv_poller_handle_index(v->str);
            if (hid > 0) {
                snprintf(num, sizeof(num), "P%d:", hid);
                dv_ser_append_cstr(b, num);
                return;
            }
            if (v->str) {
                LightValue* target = (LightValue*)v->str;
                if (dv_ser_is_active(ctx, target) || ctx->depth >= DV_SER_MAX_DEPTH) {
                    dv_ser_append_cstr(b, "N"); return;
                }
                ctx->active[ctx->depth++] = target;
                dv_ser_typed_buf(b, target, ctx);
                ctx->depth--;
                return;
            }
            dv_ser_append_cstr(b, "N"); return;
        }
        case LV_TYPE_FUNCTION: {
            int id = dv_closure_handle_intern(v);
            if (id > 0) {
                snprintf(num, sizeof(num), "C%d:", id);
                dv_ser_append_cstr(b, num);
            } else {
                dv_ser_append_cstr(b, "N");
            }
            return;
        }
        default: dv_ser_append_cstr(b, "N"); return;
    }
}

static char* dv_serialize_typed(LightValue* v) {
    DvSerBuf b;
    memset(&b, 0, sizeof(b));
    DvSerCtx ctx;
    memset(&ctx, 0, sizeof(ctx));
    dv_ser_typed_buf(&b, v, &ctx);
    if (b.oom || !b.data) {
        free(b.data);
        return dv_strdup("N");
    }
    char* out = dv_owned_alloc(b.len + 1);
    if (!out) { free(b.data); return dv_strdup("N"); }
    memcpy(out, b.data, b.len + 1);
    free(b.data);
    return out;
}

/* 跳过十进制整数/浮点数的尾部 */
static const char* dv_skip_number(const char* s) {
    if (*s == '+' || *s == '-') s++;
    while (*s >= '0' && *s <= '9') s++;
    if (*s == '.') { s++; while (*s >= '0' && *s <= '9') s++; }
    if (*s == 'e' || *s == 'E') {
        s++;
        if (*s == '+' || *s == '-') s++;
        while (*s >= '0' && *s <= '9') s++;
    }
    return s;
}

/* T-1319：解析递归上界（防恶意/损坏编码把栈打爆）。 */
#define DV_PARSE_MAX_DEPTH 256
static const char* dv_typed_value_end(const char* s);

/* 解析一个自描述编码的值，*pp 前进到该值之后；结果写入 result */
static void dv_parse_typed_depth(const char** pp, LightValue* result, int depth) {
    const char* s = *pp;
    if (!s || !*s) { dv_null(result); *pp = s; return; }
    if (depth > DV_PARSE_MAX_DEPTH) {
        *pp = dv_typed_value_end(s);
        dv_null(result);
        return;
    }
    char tag = s[0];
    if (tag == 'N') { dv_null(result); *pp = s + 1; return; }
    if (tag == 'B') {
        result->type = 5; result->i64 = 0; result->f64 = 0.0; result->str = NULL;
        result->boolean = (s[1] == '1'); result->list_data = NULL; result->list_size = 0; result->list_capacity = 0;
        *pp = s + 2; return;
    }
    if (tag == 'I') {
        result->type = 1; result->i64 = atoll(s + 1); result->f64 = 0.0; result->str = NULL;
        result->boolean = 0; result->list_data = NULL; result->list_size = 0; result->list_capacity = 0;
        *pp = dv_skip_number(s + 1); return;
    }
    if (tag == 'F') {
        result->type = 2; result->f64 = atof(s + 1); result->i64 = 0; result->str = NULL;
        result->boolean = 0; result->list_data = NULL; result->list_size = 0; result->list_capacity = 0;
        *pp = dv_skip_number(s + 1); return;
    }
    if (tag == 'S') {
        const char* p = s + 1;
        size_t len = 0;
        while (*p >= '0' && *p <= '9') { len = len * 10 + (size_t)(*p - '0'); p++; }
        if (*p == ':') p++;
        /* R162-A（L-217 收口）：读回的字符串是**逃逸到 LightValue 的值**，
         * 后续由 dv_free → dv_buf_free 按「带头缓冲」判定释放；若这里用裸 malloc
         * 产无头缓冲，dv_buf_free 读 s-24 的 magic 就是一次越界读
         * （Linux/glibc 实测 SIGSEGV，ASAN 报 heap-buffer-overflow）。故改带头的
         * dv_owned_alloc（tag=OWNED ⇒ 行为与旧 malloc 一致，只是多了头部）。 */
        char* buf = dv_owned_alloc(len + 1);
        if (!buf) { dv_str(result, ""); *pp = p; return; }
        memcpy(buf, p, len);
        buf[len] = '\0';
        result->type = 3; result->i64 = 0; result->f64 = 0.0; result->str = buf;
        result->boolean = 0; result->list_data = NULL; result->list_size = 0; result->list_capacity = 0;
        *pp = p + len; return;
    }
    /* poller 句柄 `P<id>:` → type=8(str=LightPoller*)，按注册表查回。 */
    if (tag == 'P') {
        const char* p = s + 1;
        int hid = 0;
        while (*p >= '0' && *p <= '9') { hid = hid * 10 + (*p - '0'); p++; }
        if (*p == ':') p++;
        void* h = dv_poller_handle_lookup(hid);
        if (h) {
            result->type = 8; result->i64 = 0; result->f64 = 0.0;
            result->str = (char*)h; result->boolean = 0;
            result->list_data = NULL; result->list_size = 0; result->list_capacity = 0;
        } else {
            dv_null(result);
        }
        *pp = p; return;
    }
    /* 函数值 `C<id>:` → 从函数值表克隆一份（新 DvClosure 副本归调用方）。 */
    if (tag == 'C') {
        const char* p = s + 1;
        int cid = 0;
        while (*p >= '0' && *p <= '9') { cid = cid * 10 + (*p - '0'); p++; }
        if (*p == ':') p++;
        if (cid >= 1 && cid <= g_closure_handle_count &&
            g_closure_handles[cid - 1].type == LV_TYPE_FUNCTION) {
            dv_clone(result, &g_closure_handles[cid - 1]);
        } else {
            dv_null(result);
        }
        *pp = p; return;
    }
    /* T-0609：bytes 字段 `Y<len>:<raw>` → LV_TYPE_BYTES（i64 = 字节数）。 */
    if (tag == 'Y') {
        const char* p = s + 1;
        size_t len = 0;
        char* buf;
        while (*p >= '0' && *p <= '9') { len = len * 10 + (size_t)(*p - '0'); p++; }
        if (*p == ':') p++;
        buf = dv_owned_alloc(len + 1);
        if (!buf) { dv_null(result); *pp = p + len; return; }
        memcpy(buf, p, len);
        buf[len] = '\0';
        result->type = LV_TYPE_BYTES; result->i64 = (int64_t)len; result->f64 = 0.0;
        result->str = buf; result->boolean = 0;
        result->list_data = NULL; result->list_size = 0; result->list_capacity = 0;
        *pp = p + len; return;
    }
    if (tag == 'L') {
        const char* p = s + 1;
        int count = 0;
        while (*p >= '0' && *p <= '9') { count = count * 10 + (*p - '0'); p++; }
        if (*p == ':') p++;
        dv_list_new(result);
        for (int i = 0; i < count && *p; i++) {
            LightValue elem;
            memset(&elem, 0, sizeof(elem));
            dv_parse_typed_depth(&p, &elem, depth + 1);
            dv_list_push_owned(result, &elem);   /* 所有权移交，不再 dv_clone */
        }
        *pp = p; return;
    }
    if (tag == 'D') {
        const char* p = s + 1;
        int count = 0;
        while (*p >= '0' && *p <= '9') { count = count * 10 + (*p - '0'); p++; }
        if (*p == ':') p++;
        dv_dict_new(result);
        for (int i = 0; i < count && *p; i++) {
            LightValue k, val;
            memset(&k, 0, sizeof(k));
            memset(&val, 0, sizeof(val));
            dv_parse_typed_depth(&p, &k, depth + 1);
            dv_parse_typed_depth(&p, &val, depth + 1);
            dv_dict_put_owned(result, &k, &val);  /* 所有权移交，不再 dv_deep_clone */
        }
        *pp = p; return;
    }
    /* 兜底：无标记值按字符串（到 \x1F 或行尾） */
    {
        const char* p = s;
        while (*p && *p != '\x1F') p++;
        size_t len = (size_t)(p - s);
        char* buf = dv_owned_alloc(len + 1);   /* 同上：逃逸值必须带头 */
        if (!buf) { dv_str(result, ""); *pp = p; return; }
        memcpy(buf, s, len);
        buf[len] = '\0';
        result->type = 3; result->i64 = 0; result->f64 = 0.0; result->str = buf;
        result->boolean = 0; result->list_data = NULL; result->list_size = 0; result->list_capacity = 0;
        *pp = p; return;
    }
}

static void dv_parse_typed(const char** pp, LightValue* result) {
    dv_parse_typed_depth(pp, result, 0);
}
/* R145-B：计算自描述编码值在字段存储中的**精确**结束位置。
 *
 * 旧实现（dv_class_get_member / dv_class_set_member）用 strchr(found, '\x1F')
 * 找值尾。嵌套对象被序列化为 S<len>:obj:__class__\x1F...（含内部 \x1F），
 * strchr 会停在**第一个内部 \x1F** 上，读回对象被截断为 "S<len>:obj:__class__"
 * （类名与全部字段丢失）；列表/字典同理。C 级复现（v4.c）：真实值长度 42，
 * strchr 只给出 17。
 *
 * 按 dv_serialize_typed / dv_parse_typed 的自描述语法精确扫描，返回指向
 * 该值**之后**（落在尾部 \x1F 上，调用方保持分隔符）的指针。无标记值
 * 回退到 strchr 语义（到 \x1F 或行尾），与旧行为一致。
 */
static const char* dv_typed_value_end(const char* s) {
    if (!s || !*s) return s;
    char tag = s[0];
    const char* p;
    switch (tag) {
        case 'N': return s + 1;
        case 'B': return s + 2;                       /* B0 / B1 */
        case 'I':
        case 'F': return dv_skip_number(s + 1);
        case 'S':
        case 'Y': {   /* T-0609：Y<len>:<raw> = bytes 字段，长度前缀同 S */
            p = s + 1;
            size_t len = 0;
            while (*p >= '0' && *p <= '9') { len = len * 10 + (size_t)(*p - '0'); p++; }
            if (*p == ':') p++;
            return p + len;
        }
        case 'P':   /* poller 句柄编号 P<id>: */
        case 'C':   /* 函数值编号 C<id>: */
        case 'R': { /* T-1341：可变值共享单元句柄 R<id>:（对象字段存取） */
            p = s + 1;
            while (*p >= '0' && *p <= '9') p++;
            if (*p == ':') p++;
            return p;
        }
        case 'L': {
            p = s + 1;
            int count = 0;
            while (*p >= '0' && *p <= '9') { count = count * 10 + (*p - '0'); p++; }
            if (*p == ':') p++;
            for (int i = 0; i < count; i++) p = dv_typed_value_end(p);
            return p;
        }
        case 'D': {
            p = s + 1;
            int count = 0;
            while (*p >= '0' && *p <= '9') { count = count * 10 + (*p - '0'); p++; }
            if (*p == ':') p++;
            for (int i = 0; i < count * 2; i++) p = dv_typed_value_end(p);
            return p;
        }
        default: {
            p = s;
            while (*p && *p != '\x1F') p++;
            return p;
        }
    }
}

/* ================================================================
 * T-1341：可变值共享单元（cell）—— 对象字段/类实例的引用共享语义
 *
 * 旧实现：对象字段把值（含列表/字典/子对象）按值序列化进对象缓冲，读字段再
 * 反序列化成一份新副本；于是
 *   · `设 挂 为 容器.表` 后改 `挂`，`容器.表` 看不到（别名写入丢失）；
 *   · `容器.表[...] 为 ...` / `字典设置(容器.表, ...)` 改的是临时副本；
 *   · `持.子 为 会` 后 `会.记录事件(...)`，`持.子` 看不到（保存会话丢事件）。
 * Python 腿是引用共享。这里给可变值（列表/字典/类实例）一个进程级稳定身份：
 * cell 表项持有一份 LightValue，所有别名拿到的是指向同一 cell 的 REF（type=8，
 * 现有 REF 机制：dv_index_set/dv_list_append/dv_dict_set 等已按 REF 写透）。
 *
 * 编码：
 *   · 对象字段值 → `R<id>:`（只对可变值；标量仍走既有自描述编码，按值拷贝）；
 *   · 类实例化（codegen `dv_cell_wrap`）→ 返回值槽直接变成 REF→cell，
 *     于是 `设 b 为 a`、函数传参/返回、容器内嵌、对象字段互持都共享同一实例。
 * 生命周期：cell 进程内不回收（与闭包句柄表 g_closure_handles 同策略），
 * 避免与 L-217「一槽一所有权」的释放闸门交叉产生 double-free/UAF。
 * ================================================================ */
typedef struct {
    LightValue** cells;   /* 1-based：id = 下标 + 1 */
    int count;
    int cap;
    LightValue** hkeys;   /* cell 指针 → id 的开放寻址哈希表 */
    int* hids;
    int hcap;
} DvCellTable;
static DvCellTable g_dv_cells = {NULL, 0, 0, NULL, NULL, 0};

static unsigned dv_cell_ptr_hash(const void* p) {
    uintptr_t x = (uintptr_t)p;
    x ^= x >> 33;
    x *= (uintptr_t)0xff51afd7ed558ccdULL;
    x ^= x >> 33;
    return (unsigned)(x & 0xffffffffu);
}

static void dv_cell_rehash(int ncap) {
    LightValue** nk = (LightValue**)calloc((size_t)ncap, sizeof(LightValue*));
    int* ni = (int*)calloc((size_t)ncap, sizeof(int));
    if (!nk || !ni) { free(nk); free(ni); return; }
    for (int id = 1; id <= g_dv_cells.count; id++) {
        LightValue* c = g_dv_cells.cells[id - 1];
        if (!c) continue;
        unsigned h = dv_cell_ptr_hash(c) & (unsigned)(ncap - 1);
        while (nk[h]) h = (h + 1) & (unsigned)(ncap - 1);
        nk[h] = c;
        ni[h] = id;
    }
    free(g_dv_cells.hkeys);
    free(g_dv_cells.hids);
    g_dv_cells.hkeys = nk;
    g_dv_cells.hids = ni;
    g_dv_cells.hcap = ncap;
}

/* cell 指针 → id（不是 cell 返回 0） */
static int dv_cell_lookup(const LightValue* cell) {
    if (!cell || g_dv_cells.hcap == 0) return 0;
    unsigned mask = (unsigned)(g_dv_cells.hcap - 1);
    unsigned h = dv_cell_ptr_hash(cell) & mask;
    while (g_dv_cells.hkeys[h]) {
        if (g_dv_cells.hkeys[h] == cell) return g_dv_cells.hids[h];
        h = (h + 1) & mask;
    }
    return 0;
}

static int dv_cell_needs_ref(const LightValue* target) {
    if (!target) return 0;
    if (target->type == 4 || target->type == 7) return 1;
    if (target->type == 3 && target->str && strncmp(target->str, OBJ_PREFIX, strlen(OBJ_PREFIX)) == 0) return 1;
    return 0;
}

/* 把 *v 的可变负载移入新 cell，并把 *v 就地改写为 REF→cell；返回 cell id（0=未包装）。
 * 若 v 已是 REF：沿引用链找到目标——目标是 cell 直接复用 id；目标是非 cell 存储值
 * （如字典/列表元素槽）则把那个存储值就地包装成 cell。 */
static int dv_cell_adopt_ptr(LightValue* v) {
    if (!v) return 0;
    if (v->type == 8) {
        LightValue* target = dv_deref(v);
        if (!target) return 0;
        int id = dv_cell_lookup(target);
        if (id > 0) return id;
        if (!dv_cell_needs_ref(target)) return 0;
        return dv_cell_adopt_ptr(target);
    }
    if (!dv_cell_needs_ref(v)) return 0;
    int existing = dv_cell_lookup(v);
    if (existing > 0) return existing;
    if (g_dv_cells.count >= 2000000) return 0; /* 防御：异常程序不无限膨胀 */
    LightValue* cell = (LightValue*)malloc(sizeof(LightValue));
    if (!cell) return 0;
    *cell = *v;                 /* 负载所有权移交给 cell */
    dv_set_ref(v, cell);        /* 原槽位改指 REF→cell（不再拥有负载） */
    if (g_dv_cells.count >= g_dv_cells.cap) {
        int ncap = g_dv_cells.cap > 0 ? g_dv_cells.cap * 2 : 256;
        LightValue** nc = (LightValue**)realloc(g_dv_cells.cells, (size_t)ncap * sizeof(LightValue*));
        if (!nc) { return 0; }
        g_dv_cells.cells = nc;
        g_dv_cells.cap = ncap;
    }
    int id = g_dv_cells.count + 1;
    g_dv_cells.cells[id - 1] = cell;
    g_dv_cells.count = id;
    if (g_dv_cells.hcap == 0 || id * 2 >= g_dv_cells.hcap) {
        int ncap = g_dv_cells.hcap > 0 ? g_dv_cells.hcap * 2 : 512;
        while (ncap < id * 4) ncap *= 2;
        dv_cell_rehash(ncap);
    } else {
        unsigned mask = (unsigned)(g_dv_cells.hcap - 1);
        unsigned h = dv_cell_ptr_hash(cell) & mask;
        while (g_dv_cells.hkeys[h]) h = (h + 1) & mask;
        g_dv_cells.hkeys[h] = cell;
        g_dv_cells.hids[h] = id;
    }
    return id;
}

static LightValue* dv_cell_by_id(int id) {
    if (id <= 0 || id > g_dv_cells.count) return NULL;
    return g_dv_cells.cells[id - 1];
}

/* codegen 调用：把新建的类实例槽位包装成共享单元（REF→cell）。
 * 多一层保险：只有类实例缓冲（obj: 前缀）才包装；其它值不受影响。 */
void dv_cell_wrap(LightValue* v) {
    if (!v) return;
    if (v->type == 8) return;
    if (!dv_cell_needs_ref(v)) return;
    (void)dv_cell_adopt_ptr(v);
}

/* T-1341：按「字段边界」精确查找字段值起点（name 后必须紧跟 \x1F，且匹配起点
 * 必须是字段起点）。旧实现用 strstr(name\x1F)，会把 `列表\x1F...` 里的 `表\x1F`
 * 当成字段「表」命中：写 `甲.表` 会改掉 `甲.列表`，读 `甲.表` 也拿到 `列表` 的值
 * （共享单元句柄 R<id>: 下这是致命的字段串号）。返回 value 起点，找不到返回 NULL。 */
static const char* dv_obj_find_field_value(const char* fields, const char* field_name) {
    if (!fields || !field_name || !field_name[0]) return NULL;
    size_t nlen = strlen(field_name);
    const char* p = fields;
    while (*p) {
        if (strncmp(p, field_name, nlen) == 0 && p[nlen] == '\x1F') return p + nlen + 1;
        const char* sep = strchr(p, '\x1F');
        if (!sep) return NULL;
        const char* val = sep + 1;
        const char* vend;
        if (strncmp(p, "__class__", 9) == 0 && p[9] == '\x1F') {
            /* 类名是未加类型标记的原始串（可为 Popen/Ixxx 等任意首字母），
               不能交给 dv_typed_value_end 按类型标签解析；直接扫到下一个 \x1F。 */
            vend = strchr(val, '\x1F');
            if (!vend) return NULL;
        } else {
            vend = dv_typed_value_end(val);
            if (!vend) return NULL;
        }
        p = (*vend == '\x1F') ? vend + 1 : vend;
    }
    return NULL;
}

void dv_class_set_member(LightValue* obj, const char* field_name, LightValue* value) {
    if (obj) obj = dv_deref(obj);          /* T-1341：REF→cell 的实例同样可写 */
    if (!obj || obj->type != 3 || !obj->str) return;
    if (strncmp(obj->str, OBJ_PREFIX, strlen(OBJ_PREFIX)) != 0) return;
    /* T-1341：可变值（列表/字典/类实例）存共享单元句柄 R<id>:；标量保持按值编码 */
    char* field_str = NULL;
    if (value && (dv_cell_needs_ref(value) || (value->type == 8 && dv_cell_needs_ref(dv_deref(value))))) {
        int cid = dv_cell_adopt_ptr(value);
        if (cid > 0) {
            char rbuf[32];
            snprintf(rbuf, sizeof(rbuf), "R%d:", cid);
            size_t rl = strlen(rbuf);
            field_str = dv_owned_alloc(rl + 1);
            if (field_str) { memcpy(field_str, rbuf, rl + 1); }
        }
    }
    if (!field_str) field_str = dv_serialize_typed(value);
    size_t field_name_len = strlen(field_name);
    size_t field_str_len = strlen(field_str);
    
    const char* data_start = obj->str + strlen(OBJ_PREFIX);
    const char* p = data_start;
    
    /* 查找字段是否已存在 */
    char search[512];
    size_t search_len = field_name_len + 1;
    if (search_len >= sizeof(search)) {
        dv_buf_free_raw(field_str);
        return;
    }
    memcpy(search, field_name, field_name_len);
    search[field_name_len] = '\x1F';
    search[field_name_len + 1] = '\0';

    (void)search; (void)search_len;
    const char* existing_val = dv_obj_find_field_value(p, field_name);
    int field_exists = (existing_val != NULL);
    
    if (field_exists) {
        /* 字段已存在，更新其值 */
        const char* val_start = existing_val;
        /* R145-B: precise typed-value end, replaces strchr early truncation */
        const char* val_end = dv_typed_value_end(val_start);
        if (!val_end) val_end = val_start + strlen(val_start);

        size_t old_val_len = (size_t)(val_end - val_start);
        size_t before_len = val_start - obj->str;
        size_t after_len = strlen(val_end);

        size_t new_len = before_len + field_str_len + after_len + 1;
        char* new_str = dv_owned_alloc(new_len);
        if (new_str) {
            memcpy(new_str, obj->str, before_len);
            memcpy(new_str + before_len, field_str, field_str_len);
            memcpy(new_str + before_len + field_str_len, val_end, after_len);
            new_str[before_len + field_str_len + after_len] = '\0';
            dv_buf_free_raw(obj->str);   /* R161-B：按 tag 释放（带 header） */
            obj->str = new_str;
        }
    } else {
        /* 字段不存在，追加 */
        size_t new_len = strlen(obj->str) + field_name_len + field_str_len + 3;
        char* new_str = dv_owned_alloc(new_len);
        if (new_str) {
            size_t pos = 0;
            memcpy(new_str + pos, obj->str, strlen(obj->str));
            pos += strlen(obj->str);
            memcpy(new_str + pos, field_name, field_name_len);
            pos += field_name_len;
            new_str[pos++] = '\x1F';
            memcpy(new_str + pos, field_str, field_str_len);
            pos += field_str_len;
            new_str[pos++] = '\x1F';
            new_str[pos] = '\0';
            dv_buf_free_raw(obj->str);   /* R161-B：按 tag 释放（带 header） */
            obj->str = new_str;
        }
    }
    dv_buf_free_raw(field_str);
}

void dv_class_get_member(LightValue* result, LightValue* obj, const char* field_name) {
    if (obj) obj = dv_deref(obj);          /* T-1341：REF→cell 的实例同样可读 */
    if (!obj || obj->type != 3 || !obj->str) {
        dv_str(result, "");
        return;
    }
    if (strncmp(obj->str, OBJ_PREFIX, strlen(OBJ_PREFIX)) != 0) {
        dv_str(result, "");
        return;
    }
    
    /* 查找 field_name\x1Evalue\x1E */
    const char* p = obj->str + strlen(OBJ_PREFIX);
    char search[256];
    snprintf(search, sizeof(search), "%s%c", field_name, '\x1F');

    (void)search;
    const char* found = dv_obj_find_field_value(p, field_name);
    if (!found) {
        dv_str(result, "");
        return;
    }
    
    /* R145-B: precise typed-value end, replaces strchr early truncation */
    const char* end = dv_typed_value_end(found);
    if (!end) end = found + strlen(found);

    size_t len = (size_t)(end - found);
    /* 带头缓冲：`val` 既可能被下面的 dv_parse_typed 直接接手释放，也可能在
     * 兜底分支成为 LightValue.str（由 dv_free 释放）——两种都必须按 tag 释放，
     * 故一律 dv_owned_alloc + dv_buf_free_raw（裸 malloc 会触发 s-24 越界读）。 */
    char* val = dv_owned_alloc(len + 1);
    if (val) {
        memcpy(val, found, len);
        val[len] = '\0';

        /* 有类型标记的值（列表/字典/整数/浮点/布尔/空/字节）按自描述编码还原类型 */
        char tag = val[0];
        if (tag == 'R') {
            /* T-1341：可变值共享单元句柄 → 返回指向 cell 的 REF（别名共享同一份） */
            long cid = atol(val + 1);
            LightValue* cell = dv_cell_by_id((int)cid);
            dv_buf_free_raw(val);
            if (cell) { dv_set_ref(result, cell); return; }
            dv_str(result, "");
            return;
        }
        if (tag == 'N' || tag == 'B' || tag == 'I' || tag == 'F' || tag == 'S' ||
            tag == 'L' || tag == 'D' || tag == 'Y' || tag == 'P' || tag == 'C') {
            const char* p = val;
            dv_parse_typed(&p, result);
            dv_buf_free_raw(val);
            return;
        }

        /* 兜底：无标记值（类默认空值 / __class__）按原启发式判定类型 */
        /* 检测类型并返回 */
        int is_int = 1, is_float = 0, dot = 0;
        int neg = (len > 0 && val[0] == '-') ? 1 : 0;
        for (size_t i = neg; i < len; i++) {
            if (val[i] < '0' || val[i] > '9') { is_int = 0; break; }
        }
        if (is_int && len > (size_t)neg) {
            result->type = 1;
            result->i64 = atoll(val);
            result->f64 = 0.0;
            result->str = NULL;
            result->boolean = 0;
            dv_buf_free_raw(val);
            return;
        }
        neg = (len > 0 && val[0] == '-') ? 1 : 0;
        for (size_t i = neg; i < len; i++) {
            if (val[i] == '.') { dot++; continue; }
            if (val[i] < '0' || val[i] > '9') { is_float = 0; break; }
            is_float = 1;
        }
        if (is_float && dot == 1) {
            result->type = 2;
            result->i64 = 0;
            result->f64 = atof(val);
            result->str = NULL;
            result->boolean = 0;
            dv_buf_free_raw(val);
            return;
        }
        result->type = 3;
        result->i64 = 0;
        result->f64 = 0.0;
        result->str = val;
        result->boolean = 0;
        return;
    }
    dv_str(result, "");
}

/* ================================================================
 * 类元信息系统
 * ================================================================ */

#define MAX_CLASS_NAME_LEN 64
#define CLASS_FIELD_PREFIX "__class__"
#define CLASS_FIELD_PREFIX_LEN 9  /* strlen("__class__") */
#define MAX_INHERIT_DEPTH 32

#define MAX_CLASSES 128
#define MAX_METHODS_PER_CLASS 64
#define MAX_ATTRS_PER_CLASS 128
#define MAX_INTERFACES 64
#define MAX_METHODS_PER_INTERFACE 32

typedef struct {
    char name[MAX_CLASS_NAME_LEN];
    int num_methods;
    char method_names[MAX_METHODS_PER_INTERFACE][MAX_CLASS_NAME_LEN];
    char method_signatures[MAX_METHODS_PER_INTERFACE][MAX_CLASS_NAME_LEN];
} LightInterfaceInfo;

typedef struct {
    char name[MAX_CLASS_NAME_LEN];
    char super_name[MAX_CLASS_NAME_LEN];
    int num_methods;
    char method_names[MAX_METHODS_PER_CLASS][MAX_CLASS_NAME_LEN];
    void* method_ptrs[MAX_METHODS_PER_CLASS];
    int method_flags[MAX_METHODS_PER_CLASS];  /* 0=实例方法, 1=类方法, 2=静态方法 */
    int num_attrs;
    char attr_names[MAX_ATTRS_PER_CLASS][MAX_CLASS_NAME_LEN];
    int num_implemented_interfaces;
    char implemented_interfaces[MAX_INTERFACES][MAX_CLASS_NAME_LEN];
} LightClassInfo;

static LightClassInfo __dv_classes[MAX_CLASSES];
static int __dv_num_classes = 0;
static LightInterfaceInfo __dv_interfaces[MAX_INTERFACES];
static int __dv_num_interfaces = 0;

/* 前置声明 */
LightClassInfo* dv_find_class(const char* name);

/* T-0957：内置异常基类（异常/Exception）的 `构造(消息)` 实现。
 * 用户异常类通常写 `类 路径护栏错误 继承 Exception: 段落 构造(消息): 父.构造(消息)`；
 * 此前内置异常类只注册了名/属性、没有 `构造` 方法，父.构造 静默 no-op 导致「消息」
 * 字段为空（捕获后转字符串只得到“路径护栏错误 对象”）。现在注册该方法，按 Python
 * BaseException(msg) 口径写入「消息」字段（空参写空串）。 */
static void dv_builtin_exception_ctor(LightValue* result, LightValue* self,
                                      LightValue* args, int num_args) {
    if (result) dv_null(result);
    if (!self) return;
    if (args && num_args > 0) {
        LightValue msg;
        dv_null(&msg);
        dv_clone(&msg, dv_deref(&args[0]));
        dv_class_set_member(self, "消息", &msg);
        dv_free(&msg);
    } else {
        LightValue empty_msg;
        dv_str(&empty_msg, "");
        dv_class_set_member(self, "消息", &empty_msg);
        dv_free(&empty_msg);
    }
}

/* 注册类，返回类索引，失败返回 -1 */
int dv_register_class(const char* name, const char* super_name) {
    if (!name || !name[0]) return -1;
    if (__dv_num_classes >= MAX_CLASSES) return -1;
    
    /* 检查是否已存在 */
    LightClassInfo* existing = dv_find_class(name);
    if (existing) {
        return (int)(existing - __dv_classes);
    }
    
    LightClassInfo* cls = &__dv_classes[__dv_num_classes];
    memset(cls, 0, sizeof(LightClassInfo));
    strncpy(cls->name, name, MAX_CLASS_NAME_LEN - 1);
    cls->name[MAX_CLASS_NAME_LEN - 1] = '\0';
    if (super_name && super_name[0]) {
        strncpy(cls->super_name, super_name, MAX_CLASS_NAME_LEN - 1);
        cls->super_name[MAX_CLASS_NAME_LEN - 1] = '\0';
    }
    cls->num_methods = 0;
    cls->num_attrs = 0;

    /* T-0957：异常根系内置类自动挂 `构造`（继承链 dv_find_method 可查）。 */
    if (strcmp(name, "异常") == 0 || strcmp(name, "Exception") == 0) {
        strncpy(cls->method_names[cls->num_methods], "构造", MAX_CLASS_NAME_LEN - 1);
        cls->method_names[cls->num_methods][MAX_CLASS_NAME_LEN - 1] = '\0';
        cls->method_ptrs[cls->num_methods] = (void*)dv_builtin_exception_ctor;
        cls->method_flags[cls->num_methods] = 0;
        cls->num_methods++;
    }
    
    __dv_num_classes++;
    return __dv_num_classes - 1;
}

/* 按名查找类，找不到返回 NULL */
LightClassInfo* dv_find_class(const char* name) {
    if (!name || !name[0]) return NULL;
    for (int i = 0; i < __dv_num_classes; i++) {
        if (strcmp(__dv_classes[i].name, name) == 0) {
            return &__dv_classes[i];
        }
    }
    return NULL;
}

/* 注册方法（内部通用函数），method_flag: 0=实例方法, 1=类方法, 2=静态方法 */
static int dv_register_method_internal(const char* class_name, const char* method_name, void* func_ptr, int method_flag) {
    if (!class_name || !method_name || !func_ptr) return -1;
    
    LightClassInfo* cls = dv_find_class(class_name);
    if (!cls) return -1;
    if (cls->num_methods >= MAX_METHODS_PER_CLASS) return -1;
    
    /* 检查方法是否已存在 */
    for (int i = 0; i < cls->num_methods; i++) {
        if (strcmp(cls->method_names[i], method_name) == 0) {
            cls->method_ptrs[i] = func_ptr;
            cls->method_flags[i] = method_flag;
            return 0;
        }
    }
    
    strncpy(cls->method_names[cls->num_methods], method_name, MAX_CLASS_NAME_LEN - 1);
    cls->method_names[cls->num_methods][MAX_CLASS_NAME_LEN - 1] = '\0';
    cls->method_ptrs[cls->num_methods] = func_ptr;
    cls->method_flags[cls->num_methods] = method_flag;
    cls->num_methods++;
    return 0;
}

/* 注册实例方法，成功返回 0，失败返回 -1 */
int dv_register_method(const char* class_name, const char* method_name, void* func_ptr) {
    return dv_register_method_internal(class_name, method_name, func_ptr, 0);
}

/* 注册类方法，成功返回 0，失败返回 -1 */
int dv_register_class_method(const char* class_name, const char* method_name, void* func_ptr) {
    return dv_register_method_internal(class_name, method_name, func_ptr, 1);
}

/* 注册静态方法，成功返回 0，失败返回 -1 */
int dv_register_static_method(const char* class_name, const char* method_name, void* func_ptr) {
    return dv_register_method_internal(class_name, method_name, func_ptr, 2);
}

/* 内部辅助：递归查找方法（带深度限制） */
static void* dv_find_method_inner(const char* class_name, const char* method_name, int depth) {
    if (!class_name || !method_name) return NULL;
    if (depth > MAX_INHERIT_DEPTH) return NULL;
    
    LightClassInfo* cls = dv_find_class(class_name);
    if (!cls) return NULL;
    
    /* 在当前类中查找 */
    for (int i = 0; i < cls->num_methods; i++) {
        if (strcmp(cls->method_names[i], method_name) == 0) {
            return cls->method_ptrs[i];
        }
    }
    
    /* 递归查找父类 */
    if (cls->super_name[0] != '\0') {
        return dv_find_method_inner(cls->super_name, method_name, depth + 1);
    }
    
    return NULL;
}

/* 查找方法（递归查找父类），找不到返回 NULL */
void* dv_find_method(const char* class_name, const char* method_name) {
    return dv_find_method_inner(class_name, method_name, 0);
}

/* 注册属性，成功返回 0，失败返回 -1 */
int dv_register_attr(const char* class_name, const char* attr_name) {
    if (!class_name || !attr_name) return -1;
    
    LightClassInfo* cls = dv_find_class(class_name);
    if (!cls) return -1;
    if (cls->num_attrs >= MAX_ATTRS_PER_CLASS) return -1;
    
    /* 检查属性是否已存在 */
    for (int i = 0; i < cls->num_attrs; i++) {
        if (strcmp(cls->attr_names[i], attr_name) == 0) {
            return 0;
        }
    }
    
    strncpy(cls->attr_names[cls->num_attrs], attr_name, MAX_CLASS_NAME_LEN - 1);
    cls->attr_names[cls->num_attrs][MAX_CLASS_NAME_LEN - 1] = '\0';
    cls->num_attrs++;
    return 0;
}

/* ================================================================
 * 接口系统（Level 7）
 * ================================================================ */

/* 查找接口，找不到返回 NULL */
static LightInterfaceInfo* dv_find_interface(const char* name) {
    if (!name) return NULL;
    for (int i = 0; i < __dv_num_interfaces; i++) {
        if (strcmp(__dv_interfaces[i].name, name) == 0) {
            return &__dv_interfaces[i];
        }
    }
    return NULL;
}

/* 注册接口，返回 0 表示成功，-1 表示失败 */
int dv_register_interface(const char* name) {
    if (!name) return -1;

    /* 已存在则跳过 */
    if (dv_find_interface(name)) return 0;

    if (__dv_num_interfaces >= MAX_INTERFACES) return -1;

    LightInterfaceInfo* iface = &__dv_interfaces[__dv_num_interfaces];
    memset(iface, 0, sizeof(LightInterfaceInfo));
    strncpy(iface->name, name, MAX_CLASS_NAME_LEN - 1);
    iface->name[MAX_CLASS_NAME_LEN - 1] = '\0';
    __dv_num_interfaces++;
    return 0;
}

/* 注册接口方法，返回 0 表示成功，-1 表示失败
 * signature 格式："方法名/参数个数"
 */
int dv_register_interface_method(const char* interface_name, const char* method_name, const char* signature) {
    if (!interface_name || !method_name) return -1;

    LightInterfaceInfo* iface = dv_find_interface(interface_name);
    if (!iface) return -1;

    if (iface->num_methods >= MAX_METHODS_PER_INTERFACE) return -1;

    /* 检查是否已注册 */
    for (int i = 0; i < iface->num_methods; i++) {
        if (strcmp(iface->method_names[i], method_name) == 0) {
            return 0;
        }
    }

    strncpy(iface->method_names[iface->num_methods], method_name, MAX_CLASS_NAME_LEN - 1);
    iface->method_names[iface->num_methods][MAX_CLASS_NAME_LEN - 1] = '\0';
    if (signature) {
        strncpy(iface->method_signatures[iface->num_methods], signature, MAX_CLASS_NAME_LEN - 1);
        iface->method_signatures[iface->num_methods][MAX_CLASS_NAME_LEN - 1] = '\0';
    }
    iface->num_methods++;
    return 0;
}

/* 检查类是否实现指定接口，返回 1 表示实现，0 表示未实现
 * 注意：当前实现仅基于显式声明，未来可扩展为基于方法签名检查
 */
/* 注册类实现的接口，返回 0 表示成功，-1 表示失败 */
int dv_register_class_implements(const char* class_name, const char* interface_name) {
    if (!class_name || !interface_name) return -1;

    LightClassInfo* cls = dv_find_class(class_name);
    if (!cls) return -1;

    if (cls->num_implemented_interfaces >= MAX_INTERFACES) return -1;

    /* 检查是否已注册 */
    for (int i = 0; i < cls->num_implemented_interfaces; i++) {
        if (strcmp(cls->implemented_interfaces[i], interface_name) == 0) {
            return 0;
        }
    }

    strncpy(cls->implemented_interfaces[cls->num_implemented_interfaces],
            interface_name, MAX_CLASS_NAME_LEN - 1);
    cls->implemented_interfaces[cls->num_implemented_interfaces][MAX_CLASS_NAME_LEN - 1] = '\0';
    cls->num_implemented_interfaces++;
    return 0;
}

int dv_class_implements_interface(const char* class_name, const char* interface_name) {
    if (!class_name || !interface_name) return 0;

    LightClassInfo* cls = dv_find_class(class_name);
    if (!cls) return 0;

    /* 显式声明检查 */
    for (int i = 0; i < cls->num_implemented_interfaces; i++) {
        if (strcmp(cls->implemented_interfaces[i], interface_name) == 0) {
            return 1;
        }
    }

    /* 递归检查父类 */
    if (cls->super_name[0] != '\0') {
        return dv_class_implements_interface(cls->super_name, interface_name);
    }

    return 0;
}

/* 通过接口调用方法（接口 vtable 分发）
 *
 * 根据对象类型查找方法，验证对象类是否实现了指定接口，
 * 然后调用该方法。这是接口多态的核心实现。
 *
 * 参数：
 *   result: 输出结果
 *   obj: 对象指针
 *   interface_name: 接口名
 *   method_name: 方法名
 *   args: 参数数组
 *   num_args: 参数个数
 *
 * 返回：0 表示成功，-1 表示失败（接口未实现或方法未找到）
 */
int dv_call_interface_method(DuanValue* result, DuanValue* obj,
                              const char* interface_name, const char* method_name,
                              DuanValue* args, int num_args) {
    if (!result || !obj || !interface_name || !method_name) {
        if (result) dv_null(result);
        return -1;
    }
    obj = dv_deref(obj);                   /* T-1341 */

    /* 获取对象类名 */
    char class_name[MAX_CLASS_NAME_LEN];
    dv_get_class_name(obj, class_name, sizeof(class_name));
    if (!class_name[0]) {
        dv_null(result);
        return -1;
    }

    /* 验证类是否实现了指定接口 */
    if (!dv_class_implements_interface(class_name, interface_name)) {
        dv_null(result);
        return -1;
    }

    /* 在类层次中查找方法 */
    void* func_ptr = dv_find_method(class_name, method_name);
    if (!func_ptr) {
        dv_null(result);
        return -1;
    }

    /* 调用方法 */
    DuanMethodFunc method = (DuanMethodFunc)func_ptr;
    dv_null(result);
    method(result, obj, args, num_args);
    return 0;
}

/* 内部辅助：递归收集父类所有属性（带深度限制） */
static void collect_all_attrs_inner(const char* class_name, char attrs[][MAX_CLASS_NAME_LEN], int* count, int depth) {
    if (!class_name || !class_name[0] || !attrs || !count) return;
    if (depth > MAX_INHERIT_DEPTH) return;
    
    LightClassInfo* cls = dv_find_class(class_name);
    if (!cls) return;
    
    /* 先递归收集父类属性 */
    if (cls->super_name[0] != '\0') {
        collect_all_attrs_inner(cls->super_name, attrs, count, depth + 1);
    }
    
    /* 添加当前类的属性（去重） */
    for (int i = 0; i < cls->num_attrs; i++) {
        int found = 0;
        for (int j = 0; j < *count; j++) {
            if (strcmp(attrs[j], cls->attr_names[i]) == 0) {
                found = 1;
                break;
            }
        }
        if (!found && *count < MAX_ATTRS_PER_CLASS) {
            strncpy(attrs[*count], cls->attr_names[i], MAX_CLASS_NAME_LEN - 1);
            attrs[*count][MAX_CLASS_NAME_LEN - 1] = '\0';
            (*count)++;
        }
    }
}

/* 递归收集父类所有属性 */
static void collect_all_attrs(const char* class_name, char attrs[][MAX_CLASS_NAME_LEN], int* count) {
    collect_all_attrs_inner(class_name, attrs, count, 0);
}

/* 带类名的对象创建 */
static void dv_utf8_decoder_register(void);

void dv_class_new_named(LightValue* result, const char* class_name) {
    if (class_name && strcmp(class_name, "UTF8增量解码器") == 0) {
        dv_utf8_decoder_register();
    }

    if (!result || !class_name || !class_name[0]) {
        dv_str(result, "");
        return;
    }
    
    char safe_name[MAX_CLASS_NAME_LEN];
    size_t name_len = strlen(class_name);
    if (name_len > MAX_CLASS_NAME_LEN - 1) name_len = MAX_CLASS_NAME_LEN - 1;
    memcpy(safe_name, class_name, name_len);
    safe_name[name_len] = '\0';
    
    /* 收集所有属性 */
    char all_attrs[MAX_ATTRS_PER_CLASS][MAX_CLASS_NAME_LEN];
    int num_all_attrs = 0;
    memset(all_attrs, 0, sizeof(all_attrs));
    collect_all_attrs(safe_name, all_attrs, &num_all_attrs);
    
    /* 计算字符串长度：
       "obj:__class__\x1fClassName\x1fattr1\x1f\x1fattr2\x1f\x1f..."
    */
    size_t total_len = strlen(OBJ_PREFIX) + CLASS_FIELD_PREFIX_LEN + 1 + name_len + 1; /* "__class__" + \x1f + class_name + \x1f */
    for (int i = 0; i < num_all_attrs; i++) {
        total_len += strlen(all_attrs[i]) + 2; /* attr + \x1f + \x1f */
    }
    total_len += 1; /* 终止符 */
    
    /* 带头缓冲（R162-A）：对象缓冲一律由 dv_obj_release_slot / dv_buf_free_raw 释放，
     * 而它们靠读 s-24 的 magic 判 tag；裸 malloc 会越界读（Linux 实测 SIGSEGV）。 */
    char* buf = dv_owned_alloc(total_len);
    if (!buf) {
        dv_str(result, "");
        return;
    }
    
    /* 构建对象字符串 */
    size_t pos = 0;
    memcpy(buf + pos, OBJ_PREFIX, strlen(OBJ_PREFIX));
    pos += strlen(OBJ_PREFIX);
    
    /* 添加 __class__ 字段 */
    memcpy(buf + pos, CLASS_FIELD_PREFIX, CLASS_FIELD_PREFIX_LEN);
    pos += CLASS_FIELD_PREFIX_LEN;
    buf[pos++] = '\x1F';
    memcpy(buf + pos, safe_name, name_len);
    pos += name_len;
    buf[pos++] = '\x1F';
    
    /* 添加所有属性，初始值为空 */
    for (int i = 0; i < num_all_attrs; i++) {
        memcpy(buf + pos, all_attrs[i], strlen(all_attrs[i]));
        pos += strlen(all_attrs[i]);
        buf[pos++] = '\x1F';
        buf[pos++] = '\x1F';
    }
    
    buf[pos] = '\0';
    
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = buf;
    result->boolean = 0;
}

/* 获取对象类名 */
void dv_get_class_name(LightValue* obj, char* buf, int buf_size) {
    if (!buf || buf_size <= 0) return;
    buf[0] = '\0';
    
    obj = dv_deref(obj);                   /* T-1341：REF→cell 的实例 */
    if (!obj || obj->type != 3 || !obj->str) return;
    if (strncmp(obj->str, OBJ_PREFIX, strlen(OBJ_PREFIX)) != 0) return;
    
    const char* p = obj->str + strlen(OBJ_PREFIX);
    
    /* 构建 "__class__\x1f" 用于比较 */
    char class_field[CLASS_FIELD_PREFIX_LEN + 2];
    memcpy(class_field, CLASS_FIELD_PREFIX, CLASS_FIELD_PREFIX_LEN);
    class_field[CLASS_FIELD_PREFIX_LEN] = '\x1f';
    class_field[CLASS_FIELD_PREFIX_LEN + 1] = '\0';
    size_t class_field_len = CLASS_FIELD_PREFIX_LEN + 1;
    
    if (strncmp(p, class_field, class_field_len) != 0) {
        return;
    }
    
    const char* class_start = p + class_field_len;
    const char* end = strchr(class_start, '\x1F');
    if (!end) end = class_start + strlen(class_start);
    
    size_t len = end - class_start;
    if (len > (size_t)(buf_size - 1)) len = (size_t)(buf_size - 1);
    memcpy(buf, class_start, len);
    buf[len] = '\0';
}

/* 方法函数指针类型 */
typedef void (*LightMethodFunc)(LightValue* result, LightValue* self, LightValue* args, int num_args);

/* 调用对象方法 */
/* T-1321：协程任务句柄（type=100）的方法分派（done()/exception()/result() 等），
 * 定义在协程运行时区（见 dv_coro_is_done 之后），这里前置声明。 */
int dv_task_method_dispatch(LightValue* result, LightValue* obj, const char* method_name);

void dv_call_method(LightValue* result, LightValue* obj, const char* method_name, LightValue* args, int num_args) {
    if (!result || !obj || !method_name) {
        if (result) dv_null(result);
        return;
    }
    /* T-1341：REF→cell 的实例先解引用（任务句柄/其它类型不受影响） */
    obj = dv_deref(obj);
    /* T-1321：协程任务句柄不是类实例，但 `创建任务` 返回的句柄需支持
     * asyncio.Task 风格方法（done() 等）；先于类名查表分派。 */
    if (dv_task_method_dispatch(result, obj, method_name)) return;
    
    char class_name[MAX_CLASS_NAME_LEN];
    dv_get_class_name(obj, class_name, sizeof(class_name));
    
    if (!class_name[0]) {
        dv_null(result);
        return;
    }
    
    void* func_ptr = dv_find_method(class_name, method_name);
    if (!func_ptr) {
        dv_null(result);
        return;
    }
    
    LightMethodFunc method = (LightMethodFunc)func_ptr;
    dv_null(result);
    method(result, obj, args, num_args);
}

/* 调用父类方法（从指定类的父类开始查找） */
void dv_call_super_method(LightValue* result, LightValue* obj, const char* class_name, const char* method_name, LightValue* args, int num_args) {
    if (!result || !obj || !class_name || !method_name) {
        if (result) dv_null(result);
        return;
    }
    obj = dv_deref(obj);                   /* T-1341 */
    
    LightClassInfo* cls = dv_find_class(class_name);
    if (!cls || cls->super_name[0] == '\0') {
        dv_null(result);
        return;
    }
    
    void* func_ptr = dv_find_method(cls->super_name, method_name);
    if (!func_ptr) {
        dv_null(result);
        return;
    }
    
    LightMethodFunc method = (LightMethodFunc)func_ptr;
    dv_null(result);
    method(result, obj, args, num_args);
}

/* 内部辅助：递归查找方法及类型（带深度限制） */
static void* dv_find_method_with_flag_inner(const char* class_name, const char* method_name, int* out_flag, int depth) {
    if (!class_name || !method_name) return NULL;
    if (depth > MAX_INHERIT_DEPTH) return NULL;
    
    LightClassInfo* cls = dv_find_class(class_name);
    if (!cls) return NULL;
    
    /* 在当前类中查找 */
    for (int i = 0; i < cls->num_methods; i++) {
        if (strcmp(cls->method_names[i], method_name) == 0) {
            if (out_flag) *out_flag = cls->method_flags[i];
            return cls->method_ptrs[i];
        }
    }
    
    /* 递归查找父类 */
    if (cls->super_name[0] != '\0') {
        return dv_find_method_with_flag_inner(cls->super_name, method_name, out_flag, depth + 1);
    }
    
    return NULL;
}

/* 查找方法并返回类型，找不到返回 NULL */
static void* dv_find_method_with_flag(const char* class_name, const char* method_name, int* out_flag) {
    return dv_find_method_with_flag_inner(class_name, method_name, out_flag, 0);
}

/* 类方法函数指针类型：第一个参数是类名（字符串LightValue*） */
typedef void (*LightClassMethodFunc)(LightValue* result, LightValue* cls_val, LightValue* args, int num_args);

/* 静态方法函数指针类型：没有 self/cls 参数 */
typedef void (*LightStaticMethodFunc)(LightValue* result, LightValue* args, int num_args);

/* 调用类方法（通过类名调用） */
void dv_call_class_method(LightValue* result, const char* class_name, const char* method_name, LightValue* args, int num_args) {
    if (!result || !class_name || !method_name) {
        if (result) dv_null(result);
        return;
    }
    
    int method_flag = 0;
    void* func_ptr = dv_find_method_with_flag(class_name, method_name, &method_flag);
    if (!func_ptr) {
        dv_null(result);
        return;
    }
    
    /* 构建类值（用字符串表示类对象，内容为类名） */
    LightValue cls_val;
    dv_str(&cls_val, class_name);
    
    if (method_flag == 1) {
        /* 类方法：签名 void func(result, cls_val, args, num_args) */
        LightClassMethodFunc method = (LightClassMethodFunc)func_ptr;
        dv_null(result);
        method(result, &cls_val, args, num_args);
    } else if (method_flag == 2) {
        /* 静态方法：签名 void func(result, args, num_args) */
        LightStaticMethodFunc method = (LightStaticMethodFunc)func_ptr;
        dv_null(result);
        method(result, args, num_args);
    } else {
        /* 实例方法不能通过类名直接调用，返回空 */
        dv_null(result);
    }
    
    dv_free(&cls_val);
}

/* 调用静态方法（通过类名调用） */
void dv_call_static_method(LightValue* result, const char* class_name, const char* method_name, LightValue* args, int num_args) {
    if (!result || !class_name || !method_name) {
        if (result) dv_null(result);
        return;
    }
    
    int method_flag = 0;
    void* func_ptr = dv_find_method_with_flag(class_name, method_name, &method_flag);
    if (!func_ptr) {
        dv_null(result);
        return;
    }
    
    if (method_flag == 2) {
        /* 静态方法：签名 void func(result, args, num_args) */
        LightStaticMethodFunc method = (LightStaticMethodFunc)func_ptr;
        dv_null(result);
        method(result, args, num_args);
    } else if (method_flag == 1) {
        /* 类方法也可以通过静态方式调用，传入类名 */
        LightValue cls_val;
        dv_str(&cls_val, class_name);
        LightClassMethodFunc method = (LightClassMethodFunc)func_ptr;
        dv_null(result);
        method(result, &cls_val, args, num_args);
        dv_free(&cls_val);
    } else {
        /* 实例方法不能通过类名直接调用，返回空 */
        dv_null(result);
    }
}

/* ================================================================
 * 运算符重载支持
 * ================================================================ */

int dv_is_object(LightValue* v) {
    v = dv_deref(v);                       /* T-1341：REF→cell 的类实例 */
    if (!v || v->type != 3 || !v->str) return 0;
    return strncmp(v->str, OBJ_PREFIX, strlen(OBJ_PREFIX)) == 0;
}

static int dv_try_operator_overload(LightValue* result, LightValue* a, LightValue* b, const char* op_name_cn, const char* op_name_en) {
    if (!dv_is_object(a)) return 0;
    
    char class_name[MAX_CLASS_NAME_LEN];
    dv_get_class_name(a, class_name, sizeof(class_name));
    if (!class_name[0]) return 0;
    
    void* func_ptr = dv_find_method(class_name, op_name_cn);
    if (!func_ptr) {
        func_ptr = dv_find_method(class_name, op_name_en);
    }
    if (!func_ptr) return 0;
    
    LightValue args[1];
    dv_clone(&args[0], b);
    
    LightMethodFunc method = (LightMethodFunc)func_ptr;
    method(result, a, args, 1);
    
    dv_free(&args[0]);
    return 1;
}

void dv_add(LightValue* result, LightValue* a, LightValue* b) {
    if (dv_try_operator_overload(result, a, b, "加", "__add__")) {
        return;
    }
    dv_add_default(result, a, b);
}

void dv_sub(LightValue* result, LightValue* a, LightValue* b) {
    if (dv_try_operator_overload(result, a, b, "减", "__sub__")) {
        return;
    }
    dv_sub_default(result, a, b);
}

void dv_mul(LightValue* result, LightValue* a, LightValue* b) {
    if (dv_try_operator_overload(result, a, b, "乘", "__mul__")) {
        return;
    }
    dv_mul_default(result, a, b);
}

void dv_div(LightValue* result, LightValue* a, LightValue* b) {
    if (dv_try_operator_overload(result, a, b, "除", "__div__")) {
        return;
    }
    dv_div_default(result, a, b);
}

/* ================================================================
 * 类型判断与 isinstance
 * ================================================================ */

static int dv_isinstance_inner(const char* class_name, const char* target_class, int depth) {
    if (!class_name || !target_class) return 0;
    if (depth > MAX_INHERIT_DEPTH) return 0;
    
    if (strcmp(class_name, target_class) == 0) {
        return 1;
    }
    
    LightClassInfo* cls = dv_find_class(class_name);
    if (!cls) return 0;
    
    if (cls->super_name[0] != '\0') {
        return dv_isinstance_inner(cls->super_name, target_class, depth + 1);
    }
    
    return 0;
}

/* R124-A1：原生标量判型（前置声明，定义在 dv_isinstance 之后） */
static int dv_scalar_isinstance(LightValue* obj, const char* target);

int dv_isinstance(LightValue* obj, const char* class_name) {
    if (!obj || !class_name || !class_name[0]) return 0;

    /* R124-A1：原生标量判型（本轮修复）—— 原实现 obj->type != 3 即 return 0，
     * 只服务类实例，导致 8 种标量形态恒假。这里先解引用 REF（dict/list 索引
     * 返回 REF，语义对齐 Python 的 isinstance 对引用目标判型），再按 type 分派。
     *
     * 类实例在原生腿用 type==3 + OBJ_PREFIX（"obj:"）字符串承载，与普通字符串
     * 共用 type==3，必须先判 OBJ_PREFIX，把「类实例路径」完整保留（红线：一个不改）。
     */
    obj = dv_deref(obj);
    if (!obj) return 0;

    if (obj->type == 3 && obj->str
        && strncmp(obj->str, OBJ_PREFIX, strlen(OBJ_PREFIX)) == 0) {
        char obj_class[MAX_CLASS_NAME_LEN];
        dv_get_class_name(obj, obj_class, sizeof(obj_class));
        if (!obj_class[0]) return 0;
        return dv_isinstance_inner(obj_class, class_name, 0);
    }

    /* 类实例之外的路径：原生标量（含 None）判型。
     * T-0609 起 bytes 是一等类型（LV_TYPE_BYTES=27），由 dv_scalar_isinstance
     * 的 27 分支返回 "bytes"；这里不再有「bytes 恒假」的边界。
     * T-0788：`是字节` 的跨腿一致性由 tests/unit/test_两腿语义一致性_判型.py 守。 */
    return dv_scalar_isinstance(obj, class_name);
}

/* R124-A1：原生标量判型。target 为单个类型名字符串；元组形态由 codegen 侧展开
 * 为逐个 dv_isinstance 调用后 or 聚合（不改此签名，保持 ABI 稳定）。 */
static int dv_scalar_isinstance(LightValue* obj, const char* target) {
    if (!obj || !target || !target[0]) return 0;

    switch (obj->type) {
        case 0: return strcmp(target, "NoneType") == 0;
        case 1: return strcmp(target, "int") == 0;
        case 2: return strcmp(target, "float") == 0;
        case 3:
            /* type==3 且非 OBJ_PREFIX：遗留 "list:" 序列化串 → list；否则普通 str。
             * bytes 不在此分支：T-0609 起 bytes 有独立类型 27（见下方 LV_TYPE_BYTES）。 */
            if (obj->str && strncmp(obj->str, "list:", 5) == 0) {
                return strcmp(target, "list") == 0;
            }
            return strcmp(target, "str") == 0;
        case 4: return strcmp(target, "list") == 0;
        case 5: return strcmp(target, "bool") == 0;
        case 6: {
            /* type==6 OBJ：走类实例继承链（dv_isinstance 的 OBJ_PREFIX 分支之外，
             * type==6 的旧形态同样按类实例判）。 */
            char cn[MAX_CLASS_NAME_LEN];
            dv_get_class_name(obj, cn, sizeof(cn));
            if (!cn[0]) return 0;
            return dv_isinstance_inner(cn, target, 0);
        }
        case 7: return strcmp(target, "dict") == 0;
        /* T-0609：bytes 一等类型（type=27）——`是字节` 的真值来源。 */
        case LV_TYPE_BYTES: return strcmp(target, "bytes") == 0;
        case LV_TYPE_TUPLE: return strcmp(target, "tuple") == 0;
        case 24: return strcmp(target, "generator") == 0;
        case 25: return strcmp(target, "function") == 0;
        default: return 0;
    }
}

/* R124-A1：isinstance 值形态（对齐 Python isinstance(对象, 类型或类型元组)）。
 * 第二参 class_value 是完整的 LightValue：
 *   - type==3（str）→ 内容即类型名，单名判型；
 *   - LV_TYPE_TUPLE（元组字面量 (int, float)）→ 逐元素判型，任一命中即真
 *     （与 Python isinstance 的元组语义一致）；
 *   - 其它 → 假（与 Python 对非类型第二参 TypeError 不同，已登记为边界）。
 * 该入口让 codegen 只需一处改动（把第二参整个 LightValue 传入），
 * 而不必在 LLVM IR 里手工展开元组。
 */
int dv_isinstance_value(LightValue* obj, LightValue* class_value) {
    if (!obj || !class_value) return 0;
    class_value = dv_deref(class_value);

    if ((class_value->type == 3 || class_value->type == LV_TYPE_CLASS) && class_value->str) {
        return dv_isinstance(obj, class_value->str);
    }

    if (class_value->type == LV_TYPE_TUPLE && class_value->list_data) {
        for (int i = 0; i < class_value->list_size; i++) {
            LightValue* elem = class_value->list_data[i];
            if (!elem) continue;
            elem = dv_deref(elem);
            if ((elem->type != 3 && elem->type != LV_TYPE_CLASS) || !elem->str) continue;
            if (dv_isinstance(obj, elem->str)) return 1;
        }
        return 0;
    }

    return 0;
}

void dv_get_type_name(LightValue* obj, char* buf, int buf_size) {
    if (!buf || buf_size <= 0) return;
    buf[0] = '\0';
    
    obj = dv_deref(obj);                   /* T-1341：REF→cell 的类实例 */
    if (!obj) return;
    
    switch (obj->type) {
        case 0:
            strncpy(buf, "NoneType", buf_size - 1);
            buf[buf_size - 1] = '\0';
            break;
        case 1:
            strncpy(buf, "int", buf_size - 1);
            buf[buf_size - 1] = '\0';
            break;
        case 2:
            strncpy(buf, "float", buf_size - 1);
            buf[buf_size - 1] = '\0';
            break;
        case 3:
            if (obj->str && strncmp(obj->str, OBJ_PREFIX, strlen(OBJ_PREFIX)) == 0) {
                dv_get_class_name(obj, buf, buf_size);
            } else if (obj->str && strncmp(obj->str, "list:", 5) == 0) {
                strncpy(buf, "list", buf_size - 1);
                buf[buf_size - 1] = '\0';
            } else {
                strncpy(buf, "str", buf_size - 1);
                buf[buf_size - 1] = '\0';
            }
            break;
        case 4:
            strncpy(buf, "list", buf_size - 1);
            buf[buf_size - 1] = '\0';
            break;
        case 5:
            strncpy(buf, "bool", buf_size - 1);
            buf[buf_size - 1] = '\0';
            break;
        case 6:
            dv_get_class_name(obj, buf, buf_size);
            break;
        case 7:
            strncpy(buf, "dict", buf_size - 1);
            buf[buf_size - 1] = '\0';
            break;
        case LV_TYPE_BYTES:
            strncpy(buf, "bytes", buf_size - 1);
            buf[buf_size - 1] = '\0';
            break;
        case 8: {
            /* REF：解引用一层返回底层类型名 */
            LightValue* inner = (LightValue*)obj->str;
            if (inner) dv_get_type_name(inner, buf, buf_size);
            else { strncpy(buf, "NoneType", buf_size - 1); buf[buf_size - 1] = '\0'; }
            break;
        }
        case 25:
            strncpy(buf, "function", buf_size - 1);
            buf[buf_size - 1] = '\0';
            break;
        case LV_TYPE_CLASS:
            strncpy(buf, "type", buf_size - 1);
            buf[buf_size - 1] = '\0';
            break;
        default:
            strncpy(buf, "未知", buf_size - 1);
            buf[buf_size - 1] = '\0';
            break;
    }
}

/* ================================================================
 * 协程/异步支持
 * ================================================================ */

/* 协程状态枚举 */
#define DV_CORO_READY    0  /* 就绪，可运行 */
#define DV_CORO_RUNNING  1  /* 运行中 */
#define DV_CORO_SUSPENDED 2 /* 已挂起（等待中） */
#define DV_CORO_DONE     3  /* 已完成 */
#define DV_CORO_ERROR    4  /* 出错 */

/* 协程函数指针类型：
   void coro_func(LightValue* result, void* coro_handle, LightValue* args,
                  int num_args, LightValue* env)

   协程函数通过 coro_handle 中的 resume_point 控制执行位置（Duff's device）。
   R163-A（L-232）：新增第 5 参 env（捕获环境，随帧存活的克隆数组；无捕获为 NULL）。
*/
typedef void (*LightCoroFunc)(LightValue*, void*, LightValue*, int, LightValue*);

/* 最大协程数 */
#define DV_MAX_COROUTINES 4096

/* 协程句柄结构体 */
typedef struct LightCoroutine {
    int state;             /* 协程状态：DV_CORO_* */
    int resume_point;      /* 恢复点（Duff's device 的 case 标签） */
    LightCoroFunc func;     /* 协程函数指针 */
    LightValue result;      /* 返回值/当前结果 */
    LightValue* args;       /* 参数数组（堆分配） */
    int num_args;          /* 参数数量 */
    /* 局部变量槽位（用于保存挂起时的局部变量状态） */
    LightValue* locals;     /* 局部变量数组（堆分配） */
    int num_locals;        /* 局部变量数量 */
    /* 等待的 Future（如果在等待某个异步操作） */
    struct LightFuture* waiting_for;
    /* 关联的 Future（当协程完成时自动完成此 future） */
    struct LightFuture* future;
    /* 调度器链表指针 */
    struct LightCoroutine* next;
    /* R160-A（L-219 子缺陷②）：类内 `异步 段落` 方法的**调用方接收者槽位**指针。
     * 协程出口（dv_coro_self_writeback）把协程帧里的 己 整体写回此处，使调用方
     * 槽位看到协程内对 己.字段 的写入（与普通方法 _emit_self_writeback 同口径）；
     * 模块级异步段（非方法）为 NULL。放在结构体末尾，既有的 state=offset 0 /
     * resume_point=offset 4 偏移不动（codegen 侧按偏移取 resume_point）。 */
    LightValue* caller_self;
    /* R161-C（L-234）：本协程上次挂起时的全局 try 栈深度快照。全局 try 栈
     * （__dv_try_level/__dv_jmp_bufs）是单份的，而协程可交错执行；resume 时
     * 用它把全局深度复位到「本协程的上下文」，避免 longjmp 跳到别的协程的
     * setjmp 缓冲（实测 0xC0000028）。放结构体末尾，既有偏移不动。 */
    int try_depth_saved;
    /* R161-C（L-235）：协程内未捕获的异常（由 dv_coro_resume 的边界兜底捕获），
     * 等 awaiter `等待` 时原样重抛。has_pending_exc=1 表示 pending_exc 有效。 */
    LightValue pending_exc;
    int has_pending_exc;

    /* R163-A（L-232）：捕获环境克隆（与同步闭包 env 同构：[len, v1, v2, ...]）。
     * 由 dv_closure_env_clone 从 wrapper 收到的 env 浅拷克隆进本帧——必须随帧
     * 存活（不得栈上借用），否则外层 DvClosure 释放后 env 悬垂。元素堆负载与外层
     * 共享（值捕获语义）；本数组本身在 dv_coro_free 里 free。无捕获时为 NULL。 */
    LightValue* env;
    /* T-0971：异步生成器（协程状态机 + `生成`）。
     * is_async_gen=1 表示本协程由 `dv_agen_make` 包装成 type=105 的异步生成器；
     * 每次 `生成` 把值放进 agen_value 并挂起，等待消费者（agen_waiter）下一次请求；
     * 协程完成（DONE/ERROR）时置 agen_done 并唤醒消费者。放在末尾，既有偏移不动。 */
    int is_async_gen;
    int agen_done;
    int agen_has_value;
    LightValue agen_value;
    struct LightCoroutine* agen_waiter;
    /* T-0973：`并发等待(任务表)` 辅助协程字段（放在末尾，既有偏移不动）。
     * gather_targets 是本辅助协程创建时按任务表快照出的协程句柄数组（独立
     * malloc，dv_coro_free 释放数组本身）；gather_index 为下一个待收集的任务下标；
     * resume_point>0 表示刚从下标 resume_point-1 的 await 恢复，需先取回结果。 */
    struct LightCoroutine** gather_targets;
    int gather_count;
    int gather_index;
    /* T-1321：任务句柄生命周期。`创建任务` 包装过的协程标记 is_task=1：
     *  - 完成后只释放重帧（args/locals/env），保留 LightCoroutine 壳 + result/
     *    pending_exc/future，使 `任务.done()` / `.exception()` / `.result()` 在完成
     *    后（含已被 `等待` 过后）仍可安全查询，不再出现 use-after-free；
     *  - num_coros 在 frame_released 时 -1（不占用 DV_MAX_COROUTINES 名额）。 */
    int is_task;
    int frame_released;
} LightCoroutine;

/* Future/Promise 结构体 */
typedef struct LightFuture {
    int ready;             /* 是否已完成 */
    LightValue result;      /* 结果值 */
    int has_error;         /* 是否有错误 */
    char error_msg[256];   /* 错误消息 */
    /* 等待这个 future 的协程链表 */
    LightCoroutine* waiters;
    /* R119-B 修复：引用计数 = 持有者协程(1) + 每个 awaiter(1)；归零即释放 future。
     * 持有者协程完成后若仅剩自身这一引用，由 dv_future_unref 连带回收该协程。 */
    int refcount;
    /* 持有者协程（用于完成时连带回收；无持有者（如 dv_future_from_value）为 NULL） */
    struct LightCoroutine* owner;
} LightFuture;

/* 协程调度器 */
typedef struct LightScheduler {
    LightCoroutine* run_queue;   /* 可运行队列 */
    LightCoroutine* all_coros;   /* 所有协程（用于清理） */
    int num_coros;              /* 当前协程数 */
} LightScheduler;

/* 全局调度器实例 */
static LightScheduler g_scheduler = { NULL, NULL, 0 };


/* 前置声明 */
LightFuture* dv_future_create(void);
void dv_future_complete(LightFuture* f, LightValue* result);
void dv_coro_free(LightCoroutine* coro);   /* R119-B：回收已完成协程 */
static void dv_future_ref(LightFuture* f); /* R119-B：future 引用 +1 */
static void dv_future_unref(LightFuture* f); /* R119-B：future 引用 -1，归零释放 */
/* R139-A：`dv_coro_run_to_completion` 定义在本块之前，需驱动它后面定义的事件
 * 循环 `dv_scheduler_run_event_loop`（B3），故在此前置声明。 */
void dv_scheduler_run_event_loop(void);

/* 内部：创建协程
 * R163-A（L-232）：新增第 5 参 env（捕获环境 [len,v1,...]，wrapper 透传自同步段
 * %env）。NULL = 无捕获（顶层异步段/类异步方法）。非 NULL 时克隆进本帧随帧存活，
 * 协程状态机 resume_0 从 %env 解包自由变量。 */
LightCoroutine* dv_coro_create(LightCoroFunc func, LightValue* args, int num_args, int num_locals, LightValue* env) {
    if (g_scheduler.num_coros >= DV_MAX_COROUTINES) {
        return NULL;
    }
    LightCoroutine* coro = (LightCoroutine*)malloc(sizeof(LightCoroutine));
    if (!coro) return NULL;

    coro->state = DV_CORO_READY;
    coro->resume_point = 0;
    coro->func = func;
    dv_null(&coro->result);

    /* R163-A（L-232）：克隆 env 数组进帧（浅拷结构体，元素堆负载与外层共享——
     * 值捕获语义，与同步闭包 dv_closure_env_clone 同口径）。数组本身归本帧，
     * dv_coro_free 里 free；不递归释放元素。env==NULL 安全跳过。 */
    coro->env = dv_closure_env_clone(env);
    
    /* 复制参数
     * R161-A（L-228 深层根因）：`memcpy` 浅拷 → 协程挂起后恢复时读调用方栈实参的
     * 悬垂指针（0xC0000005/0xC0000374 崩溃）。改为逐参 `dv_clone` 深拷：字符串/函数
     * 值/列表各得独立缓冲，与 `dv_coro_free` 的逐槽 `dv_free` 严格配对。
     * 零参时置 NULL（dv_coro_get_arg 越界返回 NULL 由调用方容错）。
     *
     * R161-C（L-236，实测订正）：对 **LIST/DICT 参数改为浅拷（共享）**，只对
     * STR/FUNCTION/DECIMAL 深拷。依据《L-217 设计》§十三 R1 的**保守选项**
     * （该表原文即「建议保守」）：
     *   - 深拷容器会切断「子协程向父的表追加」这一既有共享语义 ⇒ E5 协程库的
     *     `并行/竞速/选择*` 全靠「共享结果表 + 轮询」实现，深拷后子协程写的是
     *     自己的副本、父协程永远读到空表 ⇒ **轮询死循环 / 结果丢失**
     *     （实测：M5 选择睡眠挂死、S1/S3/S10/AR2 崩、X2/X3 `N=0`）。
     *   - 浅拷容器保持与 R160 基线**完全一致的语义**（基线实测同为共享，X2 在
     *     基线树上也是 N=0 ⇒ 说明「共享」是既有事实，不是本线引入）。
     * 字符串/闭包仍深拷：那些才是 A 线 L-228 修的真实目标（跨挂起悬垂指针），
     * 且字符串值不可变（设计 §2.5 事实 A），深拷无共享语义损失。
     * DICT 用浅拷同时满足 L-204「dict 浅拷」刻意契约（禁破）。 */
    coro->num_args = num_args;
    if (num_args > 0 && args) {
        coro->args = (LightValue*)malloc(sizeof(LightValue) * num_args);
        if (coro->args) {
            for (int i = 0; i < num_args; i++) {
                LightValue* src = &args[i];
                if (src->type == 4 || src->type == 7 || src->type == LV_TYPE_TUPLE) {
                    coro->args[i] = *src;   /* 容器：浅拷（共享 list_data，R160 语义） */
                    if (src->type == 4 || src->type == 7) {
                        dv_shared_payload_track(src->list_data);  /* 共享载荷引用+1，防子协程结束误释放 */
                    }
                } else {
                    dv_clone(&coro->args[i], src);   /* 字符串/闭包：深拷（防悬垂） */
                }
            }
        }
    } else {
        coro->args = NULL;
    }
    
    /* 分配局部变量槽位 */
    coro->num_locals = num_locals;
    if (num_locals > 0) {
        coro->locals = (LightValue*)malloc(sizeof(LightValue) * num_locals);
        if (coro->locals) {
            for (int i = 0; i < num_locals; i++) {
                dv_null(&coro->locals[i]);
            }
        }
    } else {
        coro->locals = NULL;
    }
    
    coro->waiting_for = NULL;
    coro->future = dv_future_create();
    if (coro->future) {
        coro->future->owner = coro;   /* 持有者引用计入 refcount */
        coro->future->refcount = 1;
    }
    coro->next = NULL;
    coro->caller_self = NULL;   /* R160-A：仅类内异步方法经 dv_coro_create_bound 设置 */
    coro->try_depth_saved = -1;  /* R161-C（L-234）：初始无 try 帧 */
    dv_null(&coro->pending_exc);  /* R161-C（L-235）：无待重抛异常 */
    coro->has_pending_exc = 0;
    /* T-0971：异步生成器字段初始化 */
    coro->is_async_gen = 0;
    coro->agen_done = 0;
    coro->agen_has_value = 0;
    dv_null(&coro->agen_value);
    coro->agen_waiter = NULL;
    /* T-0973：并发等待辅助协程字段初始化 */
    coro->gather_targets = NULL;
    coro->gather_count = 0;
    coro->gather_index = 0;
    coro->is_task = 0;
    coro->frame_released = 0;
    
    /* 添加到调度器的可运行队列 */
    if (g_scheduler.run_queue == NULL) {
        g_scheduler.run_queue = coro;
    } else {
        LightCoroutine* c = g_scheduler.run_queue;
        while (c->next) c = c->next;
        c->next = coro;
    }

    g_scheduler.num_coros++;

    return coro;
}

/* R160-A（L-219 子缺陷②）：带接收者（self）绑定地创建协程。
 *
 * 背景：原生腿的**类内 `异步 段落`** 此前被当普通方法生成（无状态机、无
 * dv_coro_create）。`创建任务(己.心跳循环())` 于是把方法体在调用点**同步跑完**
 * ——实际行为是心跳循环把 `运转` 的领任务主循环永久占住（实测 worker
 * 领任务=0、心跳 7 次后僵死），独立心跳协程根本不存在。修复由 codegen 把类内
 * 异步方法生成「状态机 + 方法签名包装器」，包装器调用本函数建协程：
 *
 *   · 协程实参槽 = [接收者, 用户形参...]（total = num_args + 1）；
 *   · 接收者**深拷贝**一份放进 args[0] —— 若与调用方槽位共享 obj 缓冲，协程体
 *     内 dv_class_set_member 的 free+realloc 会把调用方的 LightValue.str 悬空
 *     （R140-A 已认定该 UAF 家族）；协程帧的 己 还会再深拷贝一次，故 args[0]
 *     与帧内 己 各自独占，dv_coro_free 释放 args[0] 不会波及他人；
 *   · `caller_self` 记下调用方槽位，供协程出口 dv_coro_self_writeback 写回。
 *
 * 生命周期契约：调用方槽位须存活到本协程结束（本仓用法 = 创建后 await 它，
 * 如 `设 心跳任务 为 创建任务(己.心跳循环())` … `等待 心跳任务`）。
 */
LightCoroutine* dv_coro_create_bound(LightCoroFunc func, LightValue* self_slot,
                                     LightValue* args, int num_args, int num_locals) {
    int total = num_args + 1;
    LightValue* all = (LightValue*)malloc(sizeof(LightValue) * total);
    if (!all) return NULL;
    if (self_slot) {
        all[0] = *self_slot;
        dv_obj_deepcopy_self(&all[0]);   /* 独立缓冲：不与调用方槽位共享 */
    } else {
        dv_null(&all[0]);
    }
    for (int i = 0; i < num_args; i++) {
        all[i + 1] = args[i];
    }

    /* R163-A（L-232）：类异步方法不是嵌套闭包，无捕获环境 ⇒ 第 5 参 NULL。 */
    LightCoroutine* coro = dv_coro_create(func, all, total, num_locals, NULL);
    free(all);   /* dv_coro_create 已按值复制进 coro->args，缓冲所有权随之转移 */
    if (coro) coro->caller_self = self_slot;
    return coro;
}

/* R160-A（L-219 子缺陷②）：协程出口把帧内 己 写回调用方槽位。
 *
 * 与普通方法出口 _emit_self_writeback 完全同口径：释放调用方旧缓冲 → 装入帧内
 * 值 → 帧内槽位置空（disown，避免与 dv_coro_free 对 locals 的释放双重 free）。
 * 只在「协程真正完成」的出口调用：挂起（ret void 但 state 仍 RUNNING/SUSPENDED）
 * 时**不得**调用，否则帧内 己 被搬空，恢复后 己.X 全部读空。
 * caller_self 为 NULL（模块级异步段）时为无操作。
 */
void dv_coro_self_writeback(LightCoroutine* coro, LightValue* self_frame) {
    if (!coro || !self_frame) return;
    LightValue* target = coro->caller_self;
    if (!target) return;
    dv_obj_release_slot(target);
    *target = *self_frame;
    dv_value_disown(self_frame);
    coro->caller_self = NULL;   /* 只写回一次 */
}

/* ================================================================
 * T-0971：异步生成器（协程状态机 + `生成`）运行时
 *
 * 生命周期：dv_agen_make 把新建协程登记为 type=105 并摘下就绪队列（等消费者
 * 第一次请求才启动）。消费者 `异步 遍历` 每次调用 dv_agen_await_next：登记
 * agen_waiter、把生成器放回就绪队列、消费者置 SUSPENDED；生成器在 `生成` 处调
 * dv_agen_yield 存值并唤醒消费者；生成器正常结束/异常时由 dv_coro_resume 置
 * agen_done 并唤醒消费者。消费者恢复后 dv_agen_take 取值，取不到即结束循环。
 * ================================================================ */
#define LV_TYPE_ASYNC_GEN 105

static int dv_coro_queue_contains(LightCoroutine* target) {
    if (!target) return 0;
    for (LightCoroutine* c = g_scheduler.run_queue; c; c = c->next) {
        if (c == target) return 1;
    }
    return 0;
}

static void dv_coro_queue_enqueue(LightCoroutine* target) {
    if (!target) return;
    target->next = NULL;
    if (!g_scheduler.run_queue) {
        g_scheduler.run_queue = target;
        return;
    }
    LightCoroutine* tail = g_scheduler.run_queue;
    while (tail->next) tail = tail->next;
    tail->next = target;
}

static void dv_coro_queue_remove(LightCoroutine* target) {
    if (!target) return;
    if (g_scheduler.run_queue == target) {
        g_scheduler.run_queue = target->next;
        target->next = NULL;
        return;
    }
    for (LightCoroutine* c = g_scheduler.run_queue; c && c->next; c = c->next) {
        if (c->next == target) {
            c->next = target->next;
            target->next = NULL;
            return;
        }
    }
}

static void dv_agen_wake_waiter(LightCoroutine* g) {
    if (!g) return;
    LightCoroutine* w = g->agen_waiter;
    if (!w) return;
    if (w->state == DV_CORO_DONE || w->state == DV_CORO_ERROR) return;
    w->state = DV_CORO_READY;
    if (!dv_coro_queue_contains(w)) dv_coro_queue_enqueue(w);
}

int dv_is_async_gen(LightValue* v) {
    return (v && v->type == LV_TYPE_ASYNC_GEN && v->str) ? 1 : 0;
}

/* 把已创建的协程包装成异步生成器（type=105，初始挂起等消费者请求） */
void dv_agen_make(LightValue* result, LightCoroutine* coro) {
    if (!result) return;
    dv_null(result);
    if (!coro) return;
    coro->is_async_gen = 1;
    coro->agen_done = 0;
    coro->agen_has_value = 0;
    dv_null(&coro->agen_value);
    coro->agen_waiter = NULL;
    dv_coro_queue_remove(coro);
    coro->state = DV_CORO_SUSPENDED;
    result->type = LV_TYPE_ASYNC_GEN;
    result->str = (char*)coro;
}

/* 生成器 `生成` 点：保存产出值、挂起、唤醒等待的消费者 */
void dv_agen_yield(LightCoroutine* coro, LightValue* val) {
    if (!coro) return;
    dv_free(&coro->agen_value);
    if (val) dv_clone(&coro->agen_value, val);
    else dv_null(&coro->agen_value);
    coro->agen_has_value = 1;
    coro->state = DV_CORO_SUSPENDED;
    coro->waiting_for = NULL;
    dv_agen_wake_waiter(coro);
}

/* 消费者请求下一个值：已就绪/已结束返回 0（不挂起），否则挂起并返回 1 */
int dv_agen_await_next(LightCoroutine* consumer, LightValue* agenval) {
    if (!consumer || !dv_is_async_gen(agenval)) return 0;
    LightCoroutine* g = (LightCoroutine*)agenval->str;
    if (g->agen_has_value || g->agen_done) return 0;
    if (g->state == DV_CORO_DONE || g->state == DV_CORO_ERROR) {
        g->agen_done = 1;
        return 0;
    }
    g->agen_waiter = consumer;
    consumer->state = DV_CORO_SUSPENDED;
    consumer->waiting_for = NULL;
    if (g->state != DV_CORO_RUNNING) {
        g->state = DV_CORO_READY;
        if (!dv_coro_queue_contains(g)) dv_coro_queue_enqueue(g);
    }
    return 1;
}

/* 消费者恢复后取产出值：有值拷贝到 out 并返回 1，否则返回 0（迭代结束） */
int dv_agen_take(LightValue* agenval, LightValue* out) {
    if (out) dv_null(out);
    if (!out || !dv_is_async_gen(agenval)) return 0;
    LightCoroutine* g = (LightCoroutine*)agenval->str;
    if (g->agen_has_value) {
        dv_clone(out, &g->agen_value);
        dv_free(&g->agen_value);
        dv_null(&g->agen_value);
        g->agen_has_value = 0;
        g->agen_waiter = NULL;
        return 1;
    }
    g->agen_waiter = NULL;
    return 0;
}

/* 非协程上下文（如顶层 `遍历`）同步泵异步生成器到下一个产出 */
int dv_agen_sync_next(LightValue* agenval, LightValue* out) {
    if (out) dv_null(out);
    if (!dv_is_async_gen(agenval)) return 0;
    LightCoroutine* g = (LightCoroutine*)agenval->str;
    if (!g->agen_has_value && !g->agen_done) {
        g->agen_waiter = NULL;
        if (g->state != DV_CORO_DONE && g->state != DV_CORO_ERROR) {
            g->state = DV_CORO_READY;
            if (!dv_coro_queue_contains(g)) dv_coro_queue_enqueue(g);
            dv_scheduler_run_event_loop();
        }
    }
    return dv_agen_take(agenval, out);
}

/* T-1321：`创建任务` 句柄标记。codegen 在 创建任务 builtin 分支调用：
 * 把返回的协程句柄（type=100；可能经 REF 包装）标记为任务，使其完成后保留
 * 句柄壳供 done()/exception()/result() 安全查询（见 dv_coro_task_release_frame）。 */
void dv_coro_mark_task(LightValue* v) {
    if (!v) return;
    LightValue* t = v;
    if (t->type == 8 && t->str) t = (LightValue*)t->str;
    if (t && t->type == 100 && t->str) {
        ((LightCoroutine*)t->str)->is_task = 1;
    }
}

/* T-1321：释放任务协程的重帧，保留句柄壳 + result/pending_exc/future。
 * 必须在协程体已经返回之后调用（状态机不再访问 args/locals/env）。 */
static void dv_coro_task_release_frame(LightCoroutine* coro) {
    if (!coro || coro->frame_released) return;
    coro->frame_released = 1;
    if (g_scheduler.num_coros > 0) g_scheduler.num_coros--;
    if (coro->gather_targets) {
        free(coro->gather_targets);
        coro->gather_targets = NULL;
    }
    /* locals 与保留的 coro->result 可能指向同一堆缓冲：先摘空同指针槽位，
     * 再对 locals 之间做一次指针去重（与 dv_coro_free 同口径）。 */
    if (coro->locals && coro->result.type != 0) {
        const void* res_payload = (const void*)coro->result.str;
        const void* res_data = (const void*)coro->result.list_data;
        for (int i = 0; i < coro->num_locals; i++) {
            LightValue* L = &coro->locals[i];
            if (L->type == 0) continue;
            if ((res_payload && (const void*)L->str == res_payload) ||
                (res_data && (const void*)L->list_data == res_data)) {
                dv_null(L);
            }
        }
    }
    if (coro->locals && coro->num_locals > 1) {
        for (int i = 0; i < coro->num_locals; i++) {
            LightValue* a = &coro->locals[i];
            if (a->type == 0) continue;
            for (int j = i + 1; j < coro->num_locals; j++) {
                LightValue* b = &coro->locals[j];
                if (b->type == 0) continue;
                if ((a->str && b->str && a->str == b->str) ||
                    (a->list_data && b->list_data && a->list_data == b->list_data)) {
                    dv_null(b);
                }
            }
        }
    }
    if (coro->args) {
        for (int i = 0; i < coro->num_args; i++) dv_free(&coro->args[i]);
        free(coro->args);
        coro->args = NULL;
    }
    coro->num_args = 0;
    if (coro->locals) {
        for (int i = 0; i < coro->num_locals; i++) {
            if (coro->locals[i].type == 4 || coro->locals[i].type == 7 || coro->locals[i].type == 5) {
                dv_null(&coro->locals[i]);
            } else {
                dv_free(&coro->locals[i]);
            }
        }
        free(coro->locals);
        coro->locals = NULL;
    }
    coro->num_locals = 0;
    if (coro->env) { free(coro->env); coro->env = NULL; }
}

/* 内部：恢复协程（执行一步） */
static int dv_coro_resume(LightCoroutine* coro) {
    if (!coro || coro->state == DV_CORO_DONE || coro->state == DV_CORO_ERROR) {
        return -1;
    }
    
    coro->state = DV_CORO_RUNNING;

    int caller_try_level = __dv_try_level;
    jmp_buf caller_jmp_bufs[MAX_TRY_DEPTH];
    int caller_try_sizes[MAX_TRY_DEPTH];
    
    /* R161-C（L-234，实测 0xC0000028）：`__dv_try_level` / `__dv_jmp_bufs` 是
     * **全局**的 try 栈，而协程是「可挂起、可交错」的执行体——A 协程挂起时它的
     * try 帧还留在全局栈上，调度器转头去跑 B 协程，B 的 try_push 就在 A 的帧之上。
     * 此时若 A（或 B）抛出，`dv_throw` 取的 `__dv_jmp_bufs[__dv_try_level]` 指向
     * **别的协程**的 setjmp 缓冲，longjmp 跳进一个已失效/不匹配的栈帧 ⇒
     * 0xC0000028（STATUS_STACK_BUFFER_OVERRUN）/ 访问违例。
     *
     * 实测触发面：**异常从协程内向外传播**（E1/E3/E4 全崩），而「协程内自捕获」
     * （E2）正常——因为后者在同一帧内 push/pop，不跨协程交错。
     *
     * 修法：每次 resume **保存并复位** try 栈深度到「本协程上次挂起时的快照」，
     * 让协程只在自己的 try 帧上下文里跑；返回前再把当前深度存回协程。
     *   进入：设全局 depth = coro->try_depth_saved（挂起时存的值）
     *   退出：coro->try_depth_saved = 当前全局 depth（供下次 resume 恢复）
     * 这样任一时点全局 try 栈都只属于**正在运行的那个协程**，longjmp 目标恒正确。
     * 代价：协程内的 try 帧无法跨挂起保留（挂起即复位）——但这是**正确的语义**：
     * 该 try 的 setjmp 帧随 C 栈销毁，跨挂起继续用它本来就是未定义行为。 */
    {
        /* 保存调用方（调度器/嵌套 pump 所在协程）的 try 上下文，恢复本协程自己的
         * 深度；退出时还原本协程深度并**完整还原调用方**（此前只置 -1，恢复
         * 后的调用方 try 栈与 jmp_buf 全部失效 → 重新抛异常时 0xC0000028）。 */
        caller_try_level = __dv_try_level;
        memcpy(caller_jmp_bufs, __dv_jmp_bufs, sizeof(caller_jmp_bufs));
        memcpy(caller_try_sizes, __dv_try_saved_stack_size, sizeof(caller_try_sizes));
        int saved_level = coro->try_depth_saved;
        if (saved_level < -1) saved_level = -1;
        if (saved_level >= MAX_TRY_DEPTH) saved_level = MAX_TRY_DEPTH - 1;
        __dv_try_level = saved_level;
    }

    /* R161-C（L-235）：**协程体是本协程异常传播的边界**。协程内未捕获的异常不能
     * 让 `longjmp` 冲出 `coro->func` 之后继续沿 C 栈向上（那会跨过调度器的
     * resume/事件循环帧，把全局 try 状态与调用栈搞乱 ⇒ 实测 0xC0000028）。
     * 这里在本函数内再设一层 setjmp 兜底：
     *   - 协程内抛且内部无人捕获 → longjmp 回到这里 ⇒ 记录异常到协程对象；
     *     等 awaiter 在 `等待` 时把它**原样重新抛出**（语义 = 异常穿透协程边界，
     *     与 Python asyncio 的 task 异常行为一致：await 时抛到等待方）。
     *   - 协程内已有捕获 ⇒ 正常返回，兜底 setjmp 不触发。 */
    {
        int guarded = 0;
        if (__dv_try_level < MAX_TRY_DEPTH - 1) {
            __dv_try_level++;
            __dv_try_saved_stack_size[__dv_try_level] = __dv_call_stack_size;
            if (setjmp(__dv_jmp_bufs[__dv_try_level]) == 0) {
                guarded = 1;
                coro->func(&coro->result, coro, coro->args, coro->num_args, coro->env);
                __dv_try_level--;
            } else {
                /* 协程内未捕获异常：记到协程上，稍后由 awaiter 重抛 */
                __dv_try_level--;
                coro->state = DV_CORO_ERROR;
                dv_get_current_exception(&coro->pending_exc);
                coro->has_pending_exc = 1;
                if (coro->future && !coro->future->ready) {
                    dv_future_complete(coro->future, &coro->result);
                }
            }
        }
        if (!guarded) {
            /* try 栈已满（极端深度）：退回无保护直接调用，保持旧行为 */
            coro->func(&coro->result, coro, coro->args, coro->num_args, coro->env);
        }
    }

    /* 退出时把本协程实际用到的 try 深度存回（下次恢复用），再还原调用方上下文 */
    coro->try_depth_saved = __dv_try_level;
    __dv_try_level = caller_try_level;
    memcpy(__dv_jmp_bufs, caller_jmp_bufs, sizeof(caller_jmp_bufs));
    memcpy(__dv_try_saved_stack_size, caller_try_sizes, sizeof(caller_try_sizes));

    if (coro->state == DV_CORO_RUNNING) {
        /* 函数返回了但没挂起，说明执行完毕 */
        coro->state = DV_CORO_DONE;
    }

    /* T-0971：异步生成器真正结束（正常/异常）时唤醒等待下一个值的消费者，
     * 由 dv_agen_take 返回 0 结束 `异步 遍历`。yield 挂起时 state=SUSPENDED，不进此分支。 */
    if (coro->is_async_gen &&
        (coro->state == DV_CORO_DONE || coro->state == DV_CORO_ERROR)) {
        coro->agen_done = 1;
        dv_agen_wake_waiter(coro);
    }

    /* R160-A 修复：协程已完成但 future 未完成时，补完成 future（唤醒等待者）。
     * 根因：体末落空无显式 `返回` 时，codegen 直接 store state=DONE（不走上面的
     * RUNNING→DONE 分支），也不调 dv_coro_set_result → future 永远不 ready →
     * `等待 无返回协程` 的外层协程永远挂死（P2/P3 嵌套异步写实例红的根因）。
     * 有显式 `返回 值` 的路径已在 dv_coro_set_result 里完成 future，这里幂等跳过。 */
    if (coro->state == DV_CORO_DONE && coro->future && !coro->future->ready) {
        dv_future_complete(coro->future, &coro->result);
    }

    /* T-1321：任务协程已终结 → 立刻释放重帧（args/locals/env），句柄壳保留
     * 状态与 result/pending_exc 供 done()/exception()/result() 查询（含被 await 过后）。 */
    if (coro->is_task && (coro->state == DV_CORO_DONE || coro->state == DV_CORO_ERROR)) {
        dv_coro_task_release_frame(coro);
    }

    return 0;
}

/* 创建 Future */
LightFuture* dv_future_create() {
    LightFuture* f = (LightFuture*)malloc(sizeof(LightFuture));
    if (!f) return NULL;
    f->ready = 0;
    dv_null(&f->result);
    f->has_error = 0;
    f->error_msg[0] = '\0';
    f->waiters = NULL;
    f->refcount = 0;   /* 持有者引用在 dv_coro_create 里置 1；await 时由 awaiter 加 1 */
    f->owner = NULL;
    return f;
}

/* 完成 Future（设置结果） */
/* T-0973：future 结果做深拷贝（含嵌套 LIST/DICT/TUPLE/FUNCTION），避免
 * coro->result / future->result / 协程局部槽之间对 nested dict list_data 共享
 * 导致的悬垂与双释放（0xC0000374）。 */
void dv_future_complete(LightFuture* f, LightValue* result) {
    if (!f || f->ready) return;

    dv_deep_clone(&f->result, result);
    f->ready = 1;

    /* 唤醒所有等待的协程 */
    LightCoroutine* c = f->waiters;
    while (c) {
        LightCoroutine* next = c->next;
        c->state = DV_CORO_READY;
        /* 注意：不清除 waiting_for，因为 dv_coro_get_await_result 需要从中读取结果 */
        c->next = NULL;
        /* 添加回可运行队列 */
        if (g_scheduler.run_queue == NULL) {
            g_scheduler.run_queue = c;
        } else {
            LightCoroutine* r = g_scheduler.run_queue;
            while (r->next) r = r->next;
            r->next = c;
        }
        c = next;
    }
    f->waiters = NULL;
}

/* 协程挂起自己，等待另一个协程完成
 * 注意：第二个参数是目标协程（LightCoroutine*），不是 LightFuture*
 * 这是为了支持 "await 另一个协程" 的常见模式
 *
 * R139-A：返回 i32 —— 1 表示「已挂起」（调用方须 `ret void`，等事件循环恢复）；
 * 0 表示「目标已就绪、未挂起」（调用方必须继续执行，不能 `ret void`）。
 * 根因：旧实现无条件返回，codegen 也无条件 `ret void`；当目标 future->ready=1
 * 时协程实际未挂起，却被 `dv_coro_resume` 按「函数返回但 state 仍是 RUNNING」
 * 误标为 DV_CORO_DONE，主协程后续语句（`等待 t2` 之后）全部丢失
 * （探针 `_r139_scratch/probe_async.py` A4 双任务并行复现：r1=甲 打印后
 * 无声无息退出，r2 与最终输出丢失）。
 */
int dv_coro_await(LightCoroutine* coro, LightCoroutine* target) {
    if (!coro || !target) return 0;

    /* 获取目标协程关联的 future */
    LightFuture* future = target->future;
    if (!future) return 0;

    if (future->ready) {
        /* 目标已经完成，直接返回（不挂起） */
        coro->waiting_for = future;
        dv_future_ref(future);   /* 登记 awaiter 引用，与挂起分支一致 */
        return 0;
    }
    
    /* 如果目标还未运行，确保它会被加入 run_queue */
    if (target->state == DV_CORO_READY) {
        /* 检查是否已在 run_queue 中 */
        int in_queue = 0;
        LightCoroutine* c = g_scheduler.run_queue;
        while (c) {
            if (c == target) {
                in_queue = 1;
                break;
            }
            c = c->next;
        }
        if (!in_queue) {
            target->next = NULL;
            if (g_scheduler.run_queue == NULL) {
                g_scheduler.run_queue = target;
            } else {
                LightCoroutine* last = g_scheduler.run_queue;
                while (last->next) last = last->next;
                last->next = target;
            }
        }
    }
    
    /* 挂起当前协程，等待 future */
    coro->state = DV_CORO_SUSPENDED;
    coro->waiting_for = future;
    dv_future_ref(future);   /* awaiter 引用 +1，与 dv_coro_get_await_result 的 unref 配对 */

    /* 添加到 future 的等待链表 */
    coro->next = future->waiters;
    future->waiters = coro;

    return 1;
}

/* 运行调度器（直到没有可运行的协程） */
void dv_scheduler_run() {
    while (g_scheduler.run_queue) {
        /* 取出第一个协程 */
        LightCoroutine* coro = g_scheduler.run_queue;
        g_scheduler.run_queue = coro->next;
        coro->next = NULL;
        
        /* 恢复执行 */
        dv_coro_resume(coro);
    }
}

/* 启动协程并运行到完成（阻塞式，用于顶层异步调用）。
 *
 * R139-A：驱动改用 `dv_scheduler_run_event_loop`（完整事件循环），而非裸
 * `dv_scheduler_run`（只循环 run_queue）。根因实测：`等待 异步睡眠(0.05)` 在
 * 协程内让出后，协程挂到 timer 链表（g_timer_head），run_queue 立即变空，
 * 裸调度循环退出 —— 协程**永不恢复**，`异步 运行` 后的代码与返回值全部丢失
 * （探针 `_r139_scratch/probe_async.py` A1/A2/A4 复现）。事件循环会处理到期
 * 定时器（dv_process_timers）与 IO 就绪（poller），与 `运行事件循环` 内置
 * 同一条腿，顶层 `异步 运行` 由此获得完整的 await 语义。
 */
void dv_coro_run_to_completion(LightCoroutine* coro) {
    if (!coro) return;
    
    /* 如果协程已经完成，直接返回 */
    if (coro->state == DV_CORO_DONE || coro->state == DV_CORO_ERROR) {
        return;
    }
    
    /* 如果协程是 READY 状态且不在 run_queue 中，把它加进去 */
    if (coro->state == DV_CORO_READY) {
        /* 检查是否已经在 run_queue 中（简单检查：遍历队列） */
        int in_queue = 0;
        LightCoroutine* c = g_scheduler.run_queue;
        while (c) {
            if (c == coro) {
                in_queue = 1;
                break;
            }
            c = c->next;
        }
        if (!in_queue) {
            /* 添加到队列尾部 */
            coro->next = NULL;
            if (g_scheduler.run_queue == NULL) {
                g_scheduler.run_queue = coro;
            } else {
                LightCoroutine* last = g_scheduler.run_queue;
                while (last->next) last = last->next;
                last->next = coro;
            }
        }
    }
    
    /* R139-A：改用完整事件循环（处理 timer/IO 就绪），否则 `等待 异步睡眠` 让出后
     * 协程挂到 timer 链表而 run_queue 已空，裸 `dv_scheduler_run` 会立即退出，
     * 协程永不恢复（探针 `_r139_scratch/probe_async.py` A1/A2/A4 复现）。 */
    dv_scheduler_run_event_loop();
}

/* 获取协程结果（必须在完成后调用） */
LightValue* dv_coro_get_result(LightCoroutine* coro) {
    if (!coro) return NULL;
    return &coro->result;
}

/* 获取协程局部变量的指针（用于跨 await 持久化局部变量）
 * 返回 coro->locals[index] 的指针
 */
LightValue* dv_coro_get_local(LightCoroutine* coro, int index) {
    if (!coro || !coro->locals || index < 0 || index >= coro->num_locals) {
        return NULL;
    }
    return &coro->locals[index];
}

/* 获取协程参数的指针
 * 返回 coro->args[index] 的指针
 */
LightValue* dv_coro_get_arg(LightCoroutine* coro, int index) {
    if (!coro || !coro->args || index < 0 || index >= coro->num_args) {
        return NULL;
    }
    return &coro->args[index];
}

/* 获取 await 的结果：从 coro->waiting_for->result 复制到 out。
 *
 * R161-C（L-235）返回值语义：
 *   0 = 正常（out 已填结果或空值）
 *   1 = 被等待协程**以未捕获异常终结**；此时 out 已填异常对象，由 **codegen**
 *       决定往哪跳（走本协程的 catch 分发），而不是在这里 longjmp。
 *
 * 为什么不在运行时里直接 `dv_throw_exception`（早期实现踩过）：awaiter 的 try
 * 帧是它自己 setjmp 的，而本函数在 `dv_coro_resume` 的边界兜底帧之内、又在
 * 调度器的 C 栈上；此处 longjmp 会跳到**全局 try 栈顶**的 `__dv_jmp_bufs[level]`，
 * 那个缓冲可能属于已经返回的别的协程帧 ⇒ 实测「异常被静默吞掉或跳错帧」。
 * 改由 codegen 显式分支后，跳转目标是**本函数 IR 里真实存在的 catch 块**，
 * 由 LLVM 保证支配关系正确。 */
/* await 点拿到被等待协程的未捕获异常、而当前协程没有本地 catch 帧时：
 * 把异常登记到本协程并置 ERROR，codegen 随即 ret void 退出本次 resume；
 * 由父协程在它的 await 点通过 dv_coro_get_await_result 重抛。 */
void dv_coro_fail_from_value(LightCoroutine* coro, LightValue* exc) {
    if (!coro) return;
    dv_free(&coro->pending_exc);
    dv_null(&coro->pending_exc);
    if (exc) dv_deep_clone(&coro->pending_exc, exc);
    coro->has_pending_exc = 1;
    coro->state = DV_CORO_ERROR;
    if (coro->future && !coro->future->ready) {
        dv_future_complete(coro->future, &coro->result);
    }
}

int dv_coro_get_await_result(LightCoroutine* coro, LightValue* out) {
    if (!coro || !out) return 0;
    LightFuture* f = coro->waiting_for;
    /* 被等待协程以异常终结 ⇒ 把异常对象交给调用方，返回 1 让 codegen 分支 */
    {
        LightCoroutine* owner = f ? f->owner : NULL;
        if (owner && owner->has_pending_exc) {
            dv_clone(out, &owner->pending_exc);
            coro->waiting_for = NULL;
            dv_future_unref(f);
            /* R161-C（L-235）修正：**不写全局 `__dv_current_exception_obj`**。
             * 它是单份全局，多个协程交错时会把「别人协程的异常」写进去 ⇒ 实测
             * E4：成功工人（真）被污染的全局异常误判成（假）。
             * 正确做法：让 codegen 在 await 点**直接分支**到本协程的 catch 分发块，
             * 并把 out 里的异常对象交给 catch 的变量绑定（见 dv_set_current_exception）。 */
            return 1;
        }
    }
    if (f && f->ready) {
        dv_deep_clone(out, &f->result);
    } else {
        dv_null(out);
    }
    /* 清除 waiting_for 引用并释放 awaiter 对 future 的引用 */
    coro->waiting_for = NULL;
    dv_future_unref(f);
    return 0;
}

/* 设置协程结果 */
void dv_coro_set_result(LightCoroutine* coro, LightValue* val) {
    if (!coro || !val) return;
    dv_free(&coro->result);
    dv_null(&coro->result);
    dv_deep_clone(&coro->result, val);
    /* 同时完成关联的 future（唤醒等待者） */
    if (coro->future && !coro->future->ready) {
        dv_future_complete(coro->future, val);
    }
}

/* 检查协程是否完成 */
int dv_coro_is_done(LightCoroutine* coro) {
    return coro && (coro->state == DV_CORO_DONE || coro->state == DV_CORO_ERROR);
}

/* T-1321：协程任务句柄（LightValue type=100，str 指向 LightCoroutine）的
 * Task 风格方法面。返回 1 表示已处理（result 已写），0 表示不是任务句柄/未知方法，
 * 交回 dv_call_method 走既有类方法查表（保持旧行为）。 */
int dv_task_method_dispatch(LightValue* result, LightValue* obj, const char* method_name) {
    if (!obj || obj->type != 100 || !obj->str || !method_name) return 0;
    LightCoroutine* coro = (LightCoroutine*)obj->str;
    if (!result) return 1;
    if (strcmp(method_name, "done") == 0 || strcmp(method_name, "已完成") == 0) {
        dv_bool(result, dv_coro_is_done(coro));
        return 1;
    }
    if (strcmp(method_name, "cancelled") == 0 || strcmp(method_name, "已取消") == 0) {
        /* 原生腿仍不支持 task.cancel()；对未取消的任务返回 假（与 asyncio 一致）。 */
        dv_bool(result, 0);
        return 1;
    }
    if (strcmp(method_name, "exception") == 0 || strcmp(method_name, "异常") == 0) {
        /* 子任务未捕获异常可观测：完成且有异常时返回异常对象，否则 空。 */
        if (coro->state == DV_CORO_ERROR && coro->has_pending_exc) {
            dv_deep_clone(result, &coro->pending_exc);
        } else {
            dv_null(result);
        }
        return 1;
    }
    if (strcmp(method_name, "result") == 0 || strcmp(method_name, "结果") == 0) {
        if (coro->state == DV_CORO_DONE) {
            dv_deep_clone(result, &coro->result);
        } else {
            dv_null(result);
        }
        return 1;
    }
    return 0;
}

/* 把已经独立持有堆负载的 LightValue 移入列表（不克隆、不释放源）。
 * 不能直接用 dv_list_append：它对 DICT 走浅拷（dv_clone 契约），随后释放 rv
 * 会与列表元素共享同一 list_data ⇒ 堆损坏（T-0973 探针实测 0xC0000374）。 */
static void dv_gather_list_append_move(LightValue* list, LightValue* elem) {
    if (!list) return;
    if (list->type != 4) dv_list_new(list);
    if (list->list_size >= list->list_capacity) {
        int new_cap = list->list_capacity > 0 ? list->list_capacity * 2 : 4;
        LightValue** nd = (LightValue**)realloc(list->list_data,
                                                (size_t)new_cap * sizeof(LightValue*));
        if (!nd) return;
        list->list_data = nd;
        list->list_capacity = new_cap;
    }
    LightValue* copy = (LightValue*)malloc(sizeof(LightValue));
    if (!copy) return;
    if (elem) {
        *copy = *elem;   /* 所有权移动；elem 置空，避免调用方再次释放 */
        dv_null(elem);
    } else {
        dv_null(copy);
    }
    list->list_data[list->list_size++] = copy;
}

/* T-0973：`并发等待(任务表)` 辅助协程。
 *
 * 原生协程的 LightFuture 只支持「一个协程挂在一个 future 的 waiters 链表」，
 * 而 LightCoroutine 只有一个 next 指针，不能同时挂在多个目标 future 上。
 * 因此创建一个内部辅助协程，逐个 `dv_coro_await` 任务表里的协程句柄，按顺序
 * 收集每个结果到 result 列表，再把整个列表作为辅助协程的结果返回给调用方。
 * 这样调用方只 await 一个普通 type=100 句柄，复用既有的挂起/恢复/异常路径。 */
static void dv_gather_coro_func(LightValue* result, void* handle,
                                LightValue* args, int num_args, LightValue* env) {
    (void)result; (void)args; (void)num_args; (void)env;
    LightCoroutine* self = (LightCoroutine*)handle;
    if (!self) return;
    if (self->resume_point > 0) {
        int idx = self->resume_point - 1;
        LightValue rv;
        dv_null(&rv);
        int exc = dv_coro_get_await_result(self, &rv);
        self->resume_point = 0;
        if (exc) {
            self->has_pending_exc = 1;
            dv_clone(&self->pending_exc, &rv);
            dv_free(&rv);
            self->state = DV_CORO_ERROR;
            if (self->future && !self->future->ready) {
                LightValue nul;
                dv_null(&nul);
                dv_future_complete(self->future, &nul);
            }
            return;
        }
        dv_gather_list_append_move(&self->result, &rv);
        self->gather_index = idx + 1;
    } else if (self->gather_index == 0 && self->result.type != 4) {
        dv_list_new(&self->result);
    }
    while (self->gather_index < self->gather_count) {
        LightCoroutine* target = self->gather_targets
            ? self->gather_targets[self->gather_index] : NULL;
        /* 注意：即使 target 已完成也必须调用 dv_coro_await —— future 已 ready
         * 时它返回 0（不挂起）并登记 waiting_for，后续 get_await_result 才读得到结果。 */
        if (target) {
            if (dv_coro_await(self, target)) {
                self->resume_point = self->gather_index + 1;
                return;
            }
        }
        LightValue rv;
        dv_null(&rv);
        if (target) {
            int exc = dv_coro_get_await_result(self, &rv);
            if (exc) {
                self->has_pending_exc = 1;
                dv_clone(&self->pending_exc, &rv);
                dv_free(&rv);
                self->state = DV_CORO_ERROR;
                if (self->future && !self->future->ready) {
                    LightValue nul;
                    dv_null(&nul);
                    dv_future_complete(self->future, &nul);
                }
                return;
            }
        }
        dv_gather_list_append_move(&self->result, &rv);
        self->gather_index++;
    }
    self->resume_point = 0;
}

void dv_coro_gather_create(LightValue* out, LightValue* tasks) {
    if (!out) return;
    dv_null(out);
    LightCoroutine* helper = dv_coro_create(dv_gather_coro_func, NULL, 0, 0, NULL);
    if (!helper) return;
    if (tasks) {
        LightValue* t = dv_deref(tasks);
        if ((t->type == 4 || t->type == LV_TYPE_TUPLE) && t->list_data && t->list_size > 0) {
            int n = t->list_size;
            helper->gather_targets = (LightCoroutine**)calloc((size_t)n, sizeof(LightCoroutine*));
            if (helper->gather_targets) {
                int count = 0;
                for (int i = 0; i < n; i++) {
                    LightValue* e = t->list_data[i];
                    if (e && e->type == 8 && e->str) e = dv_deref(e);
                    if (e && e->type == 100 && e->str) {
                        helper->gather_targets[count++] = (LightCoroutine*)e->str;
                    } else {
                        helper->gather_targets[count++] = NULL;
                    }
                }
                helper->gather_count = count;
            }
        }
    }
    out->type = 100;
    out->str = (char*)helper;
}

/* T-0973：同步语境 `等待 协程()` —— 真正驱动被测协程跑到完成并取回结果。
 * 非协程值原样克隆透传（与既有「等待 对非协程值透明」语义一致）。 */
void dv_coro_await_sync(LightValue* out, LightValue* val) {
    if (!out) return;
    dv_null(out);
    if (!val) return;
    LightValue* v = dv_deref(val);
    if (!v) return;
    if (v->type != 100 || !v->str) {
        dv_clone(out, v);
        return;
    }
    LightCoroutine* target = (LightCoroutine*)v->str;
    /* 保留调用方（同步代码/同步等待所在协程）的 try 栈：run_to_completion 内
     * dv_coro_resume 会把全局 try 栈切换到被等待协程并在退出时置 -1。 */
    int saved_level = __dv_try_level;
    int saved_cs = __dv_call_stack_size;
    jmp_buf saved_bufs[MAX_TRY_DEPTH];
    int saved_sizes[MAX_TRY_DEPTH];
    memcpy(saved_bufs, __dv_jmp_bufs, sizeof(saved_bufs));
    memcpy(saved_sizes, __dv_try_saved_stack_size, sizeof(saved_sizes));
    dv_coro_run_to_completion(target);
    __dv_try_level = saved_level;
    __dv_call_stack_size = saved_cs;
    memcpy(__dv_jmp_bufs, saved_bufs, sizeof(saved_bufs));
    memcpy(__dv_try_saved_stack_size, saved_sizes, sizeof(saved_sizes));
    if (target->has_pending_exc) {
        dv_deep_clone(out, &target->pending_exc);
        dv_throw_exception(out);
        return;
    }
    dv_deep_clone(out, &target->result);
}

/* 把 LightValue 包装成 Future（同步值 → 已完成的 Future） */
LightFuture* dv_future_from_value(LightValue* val) {
    LightFuture* f = dv_future_create();
    if (f && val) {
        dv_clone(&f->result, val);
        f->ready = 1;
    }
    return f;
}

/* R119-B 修复：Future / Coroutine 引用计数回收
 *
 * 根因：旧调度器在协程完成后**从不释放** LightCoroutine / LightFuture / args /
 * locals，且 g_scheduler.num_coros 只增不减（上限 DV_MAX_COROUTINES=4096）。
 * 长循环（如分布式 worker 的「逐任务执行」「心跳/注册」）每轮新建一个被 await
 * 的子协程，累积泄漏 → 内存单调增长直至 SIGSEGV（实测 `节点` worker 残余 ~29 MB/s）。
 *
 * 修复：为 Future 引入引用计数（持有者协程 1 + 每个 awaiter 1）。await 时 +1，
 * dv_coro_get_await_result 时 -1；归零即释放 future。当持有者协程已完成且为最后
 * 引用时，由 dv_future_unref 连带 dv_coro_free 回收该协程（含其 args/locals/result）。
 *
 * ⚠️ waiting_for 还可能指向 (LightFuture*) 伪装的 timer / io_wait（见 dv_coro_sleep
 * / dv_coro_await_io），那些**不走** refcount，仅由对应 resume 路径在唤醒时置 NULL，
 * 与本回收互不相干，切勿混淆。 */
static void dv_future_ref(LightFuture* f) {
    if (f) f->refcount++;
}

static void dv_future_unref(LightFuture* f) {
    if (!f) return;
    f->refcount--;
    if (f->refcount <= 0) {
        dv_free(&f->result);
        free(f);
        return;
    }
    /* 仅剩持有者引用（refcount==1）且该协程已完成 → 连带回收持有者协程。
     * T-1321：任务句柄（is_task=1）不可整块释放（调用方仍可能持有 type=100 句柄
     * 调 done()/exception()/result()，整块 free 会 UAF）；只确保重帧已释放，保留句柄壳。 */
    if (f->refcount == 1 && f->owner && f->owner->state == DV_CORO_DONE) {
        if (f->owner->is_task) {
            dv_coro_task_release_frame(f->owner);
        } else {
            dv_coro_free(f->owner);
        }
    }
}

/* R161-C（L-232，ASan 实证的中枢缺陷）：`coro->future->result` 与本协程的
 * `result` / `locals[]` 会**互为别名**（同一 list_data / str 指针），于是回收链
 *   dv_coro_get_await_result → dv_future_unref → dv_coro_free(owner)
 *     → dv_future_unref(同一 future) → dv_free(&f->result)
 * 会对已被 coro_free 释放的缓冲再释放一次 ⇒ heap-use-after-free。
 *
 * 处置：在 `dv_coro_free` 里，把 alias 检查扩展到「future 的 result」这一路——
 * 凡是 coro 侧要释放的缓冲，若 future->result 也指向它，就把 future->result 摘空
 * （把它置 NULL 值），使随后 `dv_free(&f->result)` 成为 no-op。
 * 所有权归属：缓冲由 coro 侧释放（协程帧是它的生产地），future 只是搬运者。 */
static void dv_coro_detach_future_aliases(LightCoroutine* coro) {
    LightFuture* f = coro ? coro->future : NULL;
    if (!f) return;
    {
        const void* r_str = (const void*)f->result.str;
        const void* r_data = (const void*)f->result.list_data;
        if (!r_str && !r_data) return;
        /* coro->result 同名则摘 future 侧 */
        if ((r_str && f->result.str == coro->result.str) ||
            (r_data && f->result.list_data == coro->result.list_data)) {
            dv_null(&f->result);
            return;
        }
        /* locals[] 任意槽同名则摘 future 侧 */
        for (int i = 0; i < coro->num_locals; i++) {
            LightValue* L = &coro->locals[i];
            if (L->type == 0) continue;
            if ((r_str && L->str == f->result.str) ||
                (r_data && L->list_data == f->result.list_data)) {
                dv_null(&f->result);
                return;
            }
        }
        /* args[] 任意槽同名也摘（与 locals 同理） */
        for (int i = 0; i < coro->num_args && coro->args; i++) {
            LightValue* A = &coro->args[i];
            if (A->type == 0) continue;
            if ((r_str && A->str == f->result.str) ||
                (r_data && A->list_data == f->result.list_data)) {
                dv_null(&f->result);
                return;
            }
        }
    }
}

void dv_coro_free(LightCoroutine* coro) {
    if (!coro || coro->func == NULL) return;  /* 防重复释放 */
    /* 摘除仍在调度器中的引用（防御；正常完成时已从 run_queue 弹出） */
    if (!coro->frame_released && g_scheduler.num_coros > 0) g_scheduler.num_coros--;
    coro->frame_released = 1;
    /* R161-C（L-230/L-231 同族根因，ASan 实证）：
     * `coro->result` 与某个 `locals[i]` 会**指向同一堆缓冲** —— 因为协程的返回
     * 表达式在 body 里先物化到一个 locals 槽（返回值临时槽也住在 `coro->locals`），
     * 随后 `dv_coro_set_result` 经 `dv_clone` 把**同一 list_data/str 指针**存进
     * `coro->result`。于是下面「先 dv_free(result) 再逐个 dv_free(locals[i])」会对
     * 同一缓冲释放两次。
     *
     * ASan 实证（`_r161_scratch/c_asan_report.txt`）：
     *   heap-use-after-free @ runtime_typed.c:882 (dv_free 读 list_data[i])
     *     ← dv_coro_free:6711 (locals 循环)
     *     ← dv_future_unref:6697 ← dv_coro_get_await_result:6641
     *   同一处 free 栈在 :887 (free list_data) 也出现 ⇒ 同一调用内释放两次。
     *
     * 修法：把 result **摘离** locals——free result 后，把 locals 中与它同指针的槽
     * 清空（`dv_null` 使后续 dv_free 成为 no-op），再做 locals 循环。这样：
     *   - 缓冲只被释放一次（谁先谁负责，此处定 result 先）；
     *   - 非别名的 locals 槽仍按原样释放，不改变其它语义。
     * 判据用「指针相等」而非类型，对 STR/LIST/DICT/FUNCTION 一律成立且零额外分配。 */
    {
        LightValue* res = &coro->result;
        if (coro->locals && res->type != 0) {
            const void* res_payload = (const void*)res->str;
            const void* res_data = (const void*)res->list_data;
            for (int i = 0; i < coro->num_locals; i++) {
                LightValue* L = &coro->locals[i];
                if (L->type == 0) continue;
                /* 同 str 指针（STR/DECIMAL/FUNCTION/REF）或同 list_data（LIST/DICT）
                 * ⇒ 与 result 是同一缓冲，摘空本槽位避免二次释放。 */
                if ((res_payload && (const void*)L->str == res_payload) ||
                    (res_data && (const void*)L->list_data == res_data)) {
                    dv_null(L);
                }
            }
        }
    }
    /* R161-C：locals 槽之间也可能互为别名（ASan 实证：同一 list_data 被两个
     * locals 槽同时持有）。做一次 O(n²) 去重：按「堆载荷指针」判同源，后者置空。
     * 槽位数是协程局部量级（实测 ≤ 数十），二次方开销可忽略。
     * 只比较载荷指针（str/list_data），不比较标量字段——标量无堆缓冲、重复无害。 */
    if (coro->locals && coro->num_locals > 1) {
        for (int i = 0; i < coro->num_locals; i++) {
            LightValue* a = &coro->locals[i];
            if (a->type == 0) continue;
            for (int j = i + 1; j < coro->num_locals; j++) {
                LightValue* b = &coro->locals[j];
                if (b->type == 0) continue;
                if ((a->str && b->str && a->str == b->str) ||
                    (a->list_data && b->list_data && a->list_data == b->list_data)) {
                    dv_null(b);
                }
            }
        }
    }
    dv_coro_detach_future_aliases(coro);
    dv_free(&coro->result);
    /* T-0971：异步生成器未消费完的产出值 */
    dv_free(&coro->agen_value);
    /* T-0973：并发等待辅助协程的目标数组（元素指针不拥有） */
    if (coro->gather_targets) {
        free(coro->gather_targets);
        coro->gather_targets = NULL;
    }
    if (coro->has_pending_exc) {
        dv_free(&coro->pending_exc);   /* R161-C（L-235）：待重抛异常对象 */
        coro->has_pending_exc = 0;
    }
    if (coro->args) {
        for (int i = 0; i < coro->num_args; i++) dv_free(&coro->args[i]);
        free(coro->args);
    }
    if (coro->locals) {
        for (int i = 0; i < coro->num_locals; i++) {
            if (coro->locals[i].type == 4 || coro->locals[i].type == 7 || coro->locals[i].type == 5) {
                /* 容器局部槽可能与其他槽/结果浅共享元素或 list_data，逐槽深释放会
                 * 重复释放；协程帧收尾时只清结构体（Gate0 阶段保守处理）。 */
                dv_null(&coro->locals[i]);
            } else {
                dv_free(&coro->locals[i]);
            }
        }
        free(coro->locals);
    }
    /* R163-A（L-232）：释放 env 克隆数组本身。不递归释放元素——元素堆负载与外层
     * 共享（值捕获语义，dv_closure_env_clone 只拷结构体），与 dv_closure_env_free 同口径。 */
    if (coro->env) { free(coro->env); coro->env = NULL; }
    LightFuture* f = coro->future;
    coro->future = NULL;
    coro->func = NULL;  /* 标记已释放，防 dv_coro_free 重入/重复释放 */
    if (f) dv_future_unref(f);  /* 释放持有者引用 → 可能归零释放 future */
    free(coro);
}

/* ================================================================
 * B1: 网络/Socket 原语
 * ================================================================ */

#ifdef _WIN32
static int g_winsock_initialized = 0;

static void dv_winsock_init(void) {
    if (!g_winsock_initialized) {
        WSADATA wsa;
        WSAStartup(MAKEWORD(2, 2), &wsa);
        g_winsock_initialized = 1;
    }
}

/* MSVC 没有 __attribute__((constructor))，用 CRT 段注册 */
#if defined(_MSC_VER)
#pragma section(".CRT$XCU", read)
static void __cdecl dv_winsock_ctor(void) { dv_winsock_init(); }
__declspec(allocate(".CRT$XCU")) void (*dv_winsock_ptr)(void) = dv_winsock_ctor;
#endif
#endif /* _WIN32 */

static char g_socket_error_msg[256] = {0};
static int g_socket_error_code = 0;

int dv_socket_create(int domain, int type) {
#ifdef _WIN32
    dv_winsock_init();
#endif
    int fd = (int)socket(domain, type, 0);
    if (fd < 0) {
#ifdef _WIN32
        g_socket_error_code = WSAGetLastError();
#else
        g_socket_error_code = errno;
#endif
    } else {
        dv_sock_timeout_clear(fd);
    }
    return fd;
}

/* T-1126：socket 选项/协议常量运行期真值（按当前编译目标 C 头文件宏取值）。
 * 供 stdlib/socket.light 零参段调用；不存在的平台常量返回 -1（由门面转 空）。 */
int64_t dv_socket_const(const char* name) {
    if (!name) return -1;
    if (strcmp(name, "AF_INET") == 0) return (int64_t)AF_INET;
    if (strcmp(name, "AF_INET6") == 0) return (int64_t)AF_INET6;
#ifndef _WIN32
#ifdef AF_UNIX
    if (strcmp(name, "AF_UNIX") == 0) return (int64_t)AF_UNIX;
#endif
#endif
    if (strcmp(name, "SOCK_STREAM") == 0) return (int64_t)SOCK_STREAM;
    if (strcmp(name, "SOCK_DGRAM") == 0) return (int64_t)SOCK_DGRAM;
    if (strcmp(name, "SOL_SOCKET") == 0) return (int64_t)SOL_SOCKET;
    if (strcmp(name, "SO_REUSEADDR") == 0) return (int64_t)SO_REUSEADDR;
#ifdef SO_REUSEPORT
    if (strcmp(name, "SO_REUSEPORT") == 0) return (int64_t)SO_REUSEPORT;
#endif
    if (strcmp(name, "SO_KEEPALIVE") == 0) return (int64_t)SO_KEEPALIVE;
    if (strcmp(name, "SO_BROADCAST") == 0) return (int64_t)SO_BROADCAST;
    if (strcmp(name, "SO_RCVBUF") == 0) return (int64_t)SO_RCVBUF;
    if (strcmp(name, "SO_SNDBUF") == 0) return (int64_t)SO_SNDBUF;
#ifdef TCP_NODELAY
    if (strcmp(name, "TCP_NODELAY") == 0) return (int64_t)TCP_NODELAY;
#endif
    if (strcmp(name, "IPPROTO_IP") == 0) return (int64_t)IPPROTO_IP;
    if (strcmp(name, "IPPROTO_TCP") == 0) return (int64_t)IPPROTO_TCP;
#ifdef IPPROTO_UDP
    if (strcmp(name, "IPPROTO_UDP") == 0) return (int64_t)IPPROTO_UDP;
#endif
    return -1;
}

int dv_socket_connect(int fd, const char* host, int port) {
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons((u_short)port);

    /* 尝试直接 inet_addr，失败则 getaddrinfo */
    unsigned long ip = inet_addr(host);
    if (ip == INADDR_NONE) {
        struct hostent* he = gethostbyname(host);
        if (!he) {
            g_socket_error_code = -1;
            snprintf(g_socket_error_msg, sizeof(g_socket_error_msg), "无法解析主机: %s", host);
            return -1;
        }
        memcpy(&addr.sin_addr, he->h_addr_list[0], he->h_length);
    } else {
        addr.sin_addr.s_addr = ip;
    }

    int ret = connect(fd, (struct sockaddr*)&addr, sizeof(addr));
    if (ret < 0) {
#ifdef _WIN32
        g_socket_error_code = WSAGetLastError();
        snprintf(g_socket_error_msg, sizeof(g_socket_error_msg), "connect: errno %d", g_socket_error_code);
#else
        g_socket_error_code = errno;
        snprintf(g_socket_error_msg, sizeof(g_socket_error_msg), "connect: errno %d (%s)", errno, strerror(errno));
#endif
    }
    return ret;
}

int dv_socket_bind(int fd, const char* host, int port) {
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons((u_short)port);
    addr.sin_addr.s_addr = (host && host[0]) ? inet_addr(host) : htonl(INADDR_ANY);
    return bind(fd, (struct sockaddr*)&addr, sizeof(addr));
}

int dv_socket_listen(int fd, int backlog) {
    return listen(fd, backlog);
}

int dv_socket_accept(int fd) {
    struct sockaddr_in addr;
    socklen_t len = sizeof(addr);
    return (int)accept(fd, (struct sockaddr*)&addr, &len);
}

int dv_socket_send(int fd, const char* data) {
    if (!data) return 0;
    int len = (int)strlen(data);
    return (int)send(fd, data, len, 0);
}

void dv_socket_recv(LightValue* result, int fd, int max_bytes) {
    if (!result) return;
    if (max_bytes <= 0) max_bytes = 4096;
    /* L-194② 防御：单次 recv 上限夹到 16 MiB，避免恶意/异常 最大字节 触发巨型 malloc。 */
    if (max_bytes > 16777216) max_bytes = 16777216;
    char* buf = (char*)malloc(max_bytes + 1);
    if (!buf) { dv_null(result); return; }
    int n = (int)recv(fd, buf, max_bytes, 0);
    if (n <= 0) {
        /* n == 0：对端有序关闭（EOF）；n < 0：出错（含 SO_RCVTIMEO 超时 → EAGAIN）。
           两种都返回空串「退出信号」给光明层 收全部（其退出条件即 长(块)==0）。
           L-194②：把错误码/文案记进 g_socket_error_*，使「EOF 还是出错」可诊断，
           不再静默吞掉（旧实现错误与 EOF 同返回 ""，调用方无法区分）。 */
        if (n < 0) {
#ifdef _WIN32
            g_socket_error_code = WSAGetLastError();
            snprintf(g_socket_error_msg, sizeof(g_socket_error_msg),
                     "recv: WSA %d", g_socket_error_code);
#else
            g_socket_error_code = errno;
            snprintf(g_socket_error_msg, sizeof(g_socket_error_msg),
                     "recv: errno %d (%s)", errno, strerror(errno));
#endif
        }
        free(buf);
        dv_str(result, "");
        return;
    }
    buf[n] = '\0';
    dv_str(result, buf);
    free(buf);
}

/* L-194③：给套接字设「接收超时」（秒，>=1）。keep-alive 沉默对端不再永久阻塞 recv——
   超时后 recv 返回 -1（EAGAIN/ETIMEDOUT）→ dv_socket_recv 返回空串 → 光明层 收全部
   退出（见上）。Windows 的 SO_RCVTIMEO 取 DWORD 毫秒；POSIX 取 struct timeval。
   失败仅记录错误码、不影响后续逻辑（超时本就是兜底护栏，非硬依赖）。 */
int dv_socket_set_recv_timeout(int fd, int sec) {
    if (sec < 1) sec = 1;
#ifdef _WIN32
    DWORD ms = (DWORD)(sec * 1000);
    return setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, (const char*)&ms, sizeof(ms));
#else
    struct timeval tv;
    tv.tv_sec = sec;
    tv.tv_usec = 0;
    return setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
#endif
}

int dv_socket_close(int fd) {
#ifdef _WIN32
    return closesocket(fd);
#else
    return close(fd);
#endif
}

int dv_socket_shutdown(int fd, int how) {
    return shutdown(fd, how);
}

int dv_socket_set_nonblocking(int fd, int enable) {
#ifdef _WIN32
    u_long mode = enable ? 1 : 0;
    return ioctlsocket(fd, FIONBIO, &mode);
#else
    int flags = fcntl(fd, F_GETFL, 0);
    if (flags < 0) return -1;
    if (enable) flags |= O_NONBLOCK; else flags &= ~O_NONBLOCK;
    return fcntl(fd, F_SETFL, flags);
#endif
}

const char* dv_socket_last_error(void) {
    return g_socket_error_msg;
}

int dv_socket_last_error_code(void) {
    return g_socket_error_code;
}

const char* dv_socket_get_peer_addr(int fd) {
    static char buf[64];
    struct sockaddr_in addr;
    socklen_t len = sizeof(addr);
    if (getpeername(fd, (struct sockaddr*)&addr, &len) == 0) {
        snprintf(buf, sizeof(buf), "%s:%d", inet_ntoa(addr.sin_addr), ntohs(addr.sin_port));
    } else {
        buf[0] = '\0';
    }
    return buf;
}

/* ================================================================
 * T-0955：socket / selectors 对象式 API 运行时支撑
 *
 * 目标：让 lightharness stdlib 里 Python 风格的
 *   socket.socket(...).setsockopt(...)/bind((host, port))/listen/accept/
 *   getsockname/getpeername/settimeout/setblocking/connect/send/sendall/
 *   recv/shutdown/close 与 selectors.DefaultSelector().register(...)/
 *   unregister/select/get_map/close 在原生腿上有真实语义（不是空壳）。
 *
 * 设计：
 *   - socket 句柄仍是整数 fd（与既有 socket_create 返回值同构），对象方法由
 *     codegen 的 `_gen_typed_builtin` 按方法名分派到下列 `dv_sockobj_*`。
 *   - 非阻塞 EAGAIN/EWOULDBLOCK 抛 BlockingIOError，且异常对象带 errno 字段，
 *     与 lightharness 选择器.light 的 getattr(e, "errno", 空) 判定对齐。
 *   - selectors 复用 LightPoller；register 额外在 poller 里深拷贝存下
 *     fileobj/data，供 select()/get_map() 组装 Python selectors 的 SelectorKey
 *     对象（字段 fileobj/data/events/fd）。
 * ================================================================ */

/* dv_tuple_* 定义在本文件靠后位置，这里先给原型 */
void dv_tuple_new(LightValue* result);
void dv_tuple_append(LightValue* result, LightValue* tuple, LightValue* elem);
void dv_tuple_get(LightValue* result, LightValue* tuple, int64_t index);

/* T-1126：socket 超时状态表（gettimeout 对齐 Python：None=空 / 0.0 / 秒）。
 * 只在 settimeout/setblocking 更新，socket 创建/accept/socketpair/close 清理。 */
static int* g_sock_to_fd = NULL;
static double* g_sock_to_sec = NULL;
static unsigned char* g_sock_to_has = NULL;
static int g_sock_to_len = 0;
static int g_sock_to_cap = 0;

static int dv_sock_timeout_find(int fd) {
    if (fd < 0) return -1;
    for (int i = 0; i < g_sock_to_len; i++) {
        if (g_sock_to_fd[i] == fd) return i;
    }
    return -1;
}

static void dv_sock_timeout_set(int fd, int has, double sec) {
    if (fd < 0) return;
    int idx = dv_sock_timeout_find(fd);
    if (idx < 0) {
        if (g_sock_to_len >= g_sock_to_cap) {
            int ncap = g_sock_to_cap ? g_sock_to_cap * 2 : 32;
            int* nfd = (int*)realloc(g_sock_to_fd, sizeof(int) * (size_t)ncap);
            if (!nfd) return;
            g_sock_to_fd = nfd;
            double* nsec = (double*)realloc(g_sock_to_sec, sizeof(double) * (size_t)ncap);
            if (!nsec) return;
            g_sock_to_sec = nsec;
            unsigned char* nhas = (unsigned char*)realloc(g_sock_to_has, sizeof(unsigned char) * (size_t)ncap);
            if (!nhas) return;
            g_sock_to_has = nhas;
            g_sock_to_cap = ncap;
        }
        idx = g_sock_to_len++;
        g_sock_to_fd[idx] = fd;
    }
    g_sock_to_has[idx] = (unsigned char)(has ? 1 : 0);
    g_sock_to_sec[idx] = sec;
}

static void dv_sock_timeout_clear(int fd) {
    int idx = dv_sock_timeout_find(fd);
    if (idx < 0) return;
    int last = g_sock_to_len - 1;
    if (idx != last) {
        g_sock_to_fd[idx] = g_sock_to_fd[last];
        g_sock_to_sec[idx] = g_sock_to_sec[last];
        g_sock_to_has[idx] = g_sock_to_has[last];
    }
    g_sock_to_len = last;
}

static int dv_sockobj_fd(LightValue* v) {
    if (!v) return -1;
    LightValue* d = dv_deref(v);
    if (!d) return -1;
    if (d->type == 1) return (int)d->i64;
    return -1;
}

static int dv_sockobj_errno(void) {
#ifdef _WIN32
    return WSAGetLastError();
#else
    return errno;
#endif
}

static int dv_sockobj_is_wouldblock(int e) {
#ifdef _WIN32
    return e == WSAEWOULDBLOCK || e == WSAEINPROGRESS || e == WSAEALREADY;
#else
    return e == EAGAIN || e == EWOULDBLOCK || e == EINPROGRESS;
#endif
}

static void dv_sockobj_throw_errno(const char* cls, int code, const char* what) {
    char msg[256];
    snprintf(msg, sizeof(msg), "%s: errno %d", what, code);
    LightValue exc;
    dv_create_exception_with_cause(&exc, cls, msg, NULL);
    LightValue ev;
    dv_int(&ev, (int64_t)code);
    dv_class_set_member(&exc, "errno", &ev);
    dv_free(&ev);
    dv_throw_exception(&exc);
}

/* 解析 (host, port) 元组；成功 0，失败 -1 */
static int dv_sockobj_parse_addr(LightValue* addr_v, char* host, size_t host_cap, int* port_out) {
    LightValue* a = dv_deref(addr_v);
    if (!a) return -1;
    if (a->type != LV_TYPE_TUPLE) return -1;
    LightValue hv, pv;
    dv_null(&hv);
    dv_null(&pv);
    dv_tuple_get(&hv, a, 0);
    dv_tuple_get(&pv, a, 1);
    const char* hs = dv_to_str(&hv);
    if (!hs) hs = "";
    snprintf(host, host_cap, "%s", hs);
    *port_out = (int)dv_to_i64(&pv);
    dv_free(&hv);
    dv_free(&pv);
    return 0;
}

static void dv_sockobj_make_addr(LightValue* result, const char* host, int port) {
    LightValue hv, pv;
    dv_str(&hv, host ? host : "");
    dv_int(&pv, (int64_t)port);
    dv_tuple_new(result);
    dv_tuple_append(result, result, &hv);
    dv_tuple_append(result, result, &pv);
    dv_free(&hv);
    dv_free(&pv);
}

static const char* dv_sockobj_data_bytes(LightValue* v, int64_t* len_out) {
    v = dv_deref(v);
    if (!v) { *len_out = 0; return ""; }
    if (v->type == LV_TYPE_BYTES) {
        *len_out = v->i64 > 0 ? v->i64 : 0;
        return v->str ? v->str : "";
    }
    if (v->type == 3) {
        const char* s = v->str ? v->str : "";
        *len_out = (int64_t)strlen(s);
        return s;
    }
    *len_out = 0;
    return "";
}

void dv_sockobj_fileno(LightValue* result, LightValue* fd_v) {
    if (!result) return;
    int fd = dv_sockobj_fd(fd_v);
    dv_int(result, (int64_t)fd);
}

void dv_sockobj_settimeout(LightValue* result, LightValue* fd_v, LightValue* sec_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "settimeout");
        return;
    }
    LightValue* sv = dv_deref(sec_v);
    if (!sv || sv->type == 0) {
        /* settimeout(None)：阻塞模式 + 清除超时 */
        dv_socket_set_nonblocking(fd, 0);
        dv_sock_timeout_set(fd, 0, 0.0);
#ifdef _WIN32
        DWORD ms = 0;
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, (const char*)&ms, sizeof(ms));
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, (const char*)&ms, sizeof(ms));
#else
        struct timeval tv;
        tv.tv_sec = 0; tv.tv_usec = 0;
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
#endif
        return;
    }
    double secs = dv_to_f64(sv);
    if (secs <= 0.0) {
        /* Python settimeout(0)：非阻塞 */
        dv_socket_set_nonblocking(fd, 1);
        dv_sock_timeout_set(fd, 1, 0.0);
        return;
    }
    dv_socket_set_nonblocking(fd, 0);
    dv_sock_timeout_set(fd, 1, secs);
#ifdef _WIN32
    DWORD ms = (DWORD)(secs * 1000.0 + 0.5);
    if (ms < 1) ms = 1;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, (const char*)&ms, sizeof(ms));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, (const char*)&ms, sizeof(ms));
#else
    struct timeval tv;
    tv.tv_sec = (time_t)secs;
    tv.tv_usec = (suseconds_t)((secs - (double)tv.tv_sec) * 1000000.0 + 0.5);
    if (tv.tv_usec >= 1000000) { tv.tv_sec += 1; tv.tv_usec = 0; }
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
#endif
}

void dv_sockobj_gettimeout(LightValue* result, LightValue* fd_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "gettimeout");
        return;
    }
    int idx = dv_sock_timeout_find(fd);
    if (idx < 0 || !g_sock_to_has[idx]) {
        dv_null(result);
        return;
    }
    dv_float(result, g_sock_to_sec[idx]);
}

void dv_sockobj_setblocking(LightValue* result, LightValue* fd_v, LightValue* flag_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "setblocking");
        return;
    }
    int blocking = dv_to_bool(flag_v) ? 1 : 0;
    if (dv_socket_set_nonblocking(fd, blocking ? 0 : 1) != 0) {
        dv_sockobj_throw_errno("OSError", dv_sockobj_errno(), "setblocking");
        return;
    }
    if (blocking) {
        dv_sock_timeout_set(fd, 0, 0.0);
    } else {
        dv_sock_timeout_set(fd, 1, 0.0);
    }
}

/* T-1126：getsockopt —— 读回整数型选项（SO_REUSEADDR/SO_RCVBUF/TCP_NODELAY 等）。
 * 归一化口径与 setsockopt 一致，兼容旧门面硬编码字面量。 */
void dv_sockobj_getsockopt(LightValue* result, LightValue* fd_v, LightValue* level_v,
                           LightValue* opt_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "getsockopt");
        return;
    }
    int level = (int)dv_to_i64(level_v);
    int opt = (int)dv_to_i64(opt_v);
#ifdef _WIN32
    if (level == 65535 || level == SOL_SOCKET) level = SOL_SOCKET;
    if (level == 1) level = SOL_SOCKET;
#else
    if (level == 65535) level = SOL_SOCKET;
#endif
    if (level == SOL_SOCKET) {
        if (opt == 2) opt = SO_REUSEADDR;
#ifdef SO_REUSEPORT
        else if (opt == 15) opt = SO_REUSEPORT;
#endif
        else if (opt == 9) opt = SO_KEEPALIVE;
        else if (opt == 32) opt = SO_BROADCAST;
    }
    int ival = 0;
    socklen_t ilen = (socklen_t)sizeof(ival);
    if (getsockopt(fd, level, opt, (char*)&ival, &ilen) != 0) {
        dv_sockobj_throw_errno("OSError", dv_sockobj_errno(), "getsockopt");
        return;
    }
    dv_int(result, (int64_t)ival);
}

void dv_sockobj_setsockopt(LightValue* result, LightValue* fd_v, LightValue* level_v,
                           LightValue* opt_v, LightValue* val_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "setsockopt");
        return;
    }
    int level = (int)dv_to_i64(level_v);
    int opt = (int)dv_to_i64(opt_v);
    /* light stdlib/socket.light 的常量是跨平台字面量（SOL_SOCKET=65535 是
     * Windows/Darwin 值、SO_REUSEADDR=2 是 Linux 值）。这里按平台归一化，
     * 让调用方写 `setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)`
     * 在三个平台落到真实选项。 */
#ifdef _WIN32
    if (level == 65535 || level == SOL_SOCKET) level = SOL_SOCKET;
    if (level == 1) level = SOL_SOCKET;  /* Linux SOL_SOCKET 字面量兜底 */
#else
    if (level == 65535) level = SOL_SOCKET;  /* Windows/Darwin 字面量兜底 */
#endif
    if (level == SOL_SOCKET) {
        if (opt == 2) opt = SO_REUSEADDR;
#ifdef SO_REUSEPORT
        else if (opt == 15) opt = SO_REUSEPORT;
#endif
        else if (opt == 9) opt = SO_KEEPALIVE;
        else if (opt == 32) opt = SO_BROADCAST;
    }
    LightValue* vv = dv_deref(val_v);
    int rc = -1;
    if (vv && vv->type == 1 && level == SOL_SOCKET
        && (opt == SO_RCVTIMEO || opt == SO_SNDTIMEO)) {
        /* 超时类选项：按秒（浮点/整数）转成 timeval / DWORD 毫秒 */
#ifndef _WIN32
        struct timeval tv;
        double secs = (double)vv->i64;
        if (secs < 0) secs = 0;
        tv.tv_sec = (time_t)secs;
        tv.tv_usec = 0;
        rc = setsockopt(fd, level, opt, &tv, sizeof(tv));
#else
        DWORD ms = (DWORD)(vv->i64 * 1000);
        rc = setsockopt(fd, level, opt, (const char*)&ms, sizeof(ms));
#endif
    } else if (vv && (vv->type == LV_TYPE_BYTES || vv->type == 3)) {
        int64_t n = 0;
        const char* data = dv_sockobj_data_bytes(vv, &n);
        rc = setsockopt(fd, level, opt, data, (socklen_t)n);
    } else {
        int ival = vv ? (int)dv_to_i64(vv) : 0;
        rc = setsockopt(fd, level, opt, (const char*)&ival, sizeof(ival));
    }
    if (rc != 0) {
        dv_sockobj_throw_errno("OSError", dv_sockobj_errno(), "setsockopt");
    }
}

void dv_sockobj_bind(LightValue* result, LightValue* fd_v, LightValue* addr_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    char host[256]; int port = 0;
    if (fd < 0 || dv_sockobj_parse_addr(addr_v, host, sizeof(host), &port) != 0) {
        dv_sockobj_throw_errno("OSError", EINVAL, "bind");
        return;
    }
    if (dv_socket_bind(fd, host, port) != 0) {
#ifdef _WIN32
        int e = WSAGetLastError();
#else
        int e = errno;
#endif
        dv_sockobj_throw_errno("OSError", e, "bind");
    }
}

void dv_sockobj_listen(LightValue* result, LightValue* fd_v, LightValue* backlog_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    int backlog = (int)dv_to_i64(backlog_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "listen");
        return;
    }
    if (dv_socket_listen(fd, backlog) != 0) {
#ifdef _WIN32
        int e = WSAGetLastError();
#else
        int e = errno;
#endif
        dv_sockobj_throw_errno("OSError", e, "listen");
    }
}

void dv_sockobj_accept(LightValue* result, LightValue* fd_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "accept");
        return;
    }
    struct sockaddr_in addr;
    socklen_t len = sizeof(addr);
    memset(&addr, 0, sizeof(addr));
    int nfd = (int)accept(fd, (struct sockaddr*)&addr, &len);
    if (nfd < 0) {
        int e = dv_sockobj_errno();
        const char* cls = dv_sockobj_is_wouldblock(e) ? "BlockingIOError" : "OSError";
        dv_sockobj_throw_errno(cls, e, "accept");
        return;
    }
    /* 对齐 Python socket.accept()：无论监听套接字是否非阻塞，返回的新连接
     * 默认是阻塞模式（macOS/BSD 的 accept 会继承 O_NONBLOCK，此处显式复位）。 */
    dv_socket_set_nonblocking(nfd, 0);
    dv_sock_timeout_clear(nfd);
    char host[64];
    snprintf(host, sizeof(host), "%s", inet_ntoa(addr.sin_addr));
    LightValue addr_t;
    dv_sockobj_make_addr(&addr_t, host, (int)ntohs(addr.sin_port));
    LightValue newfd;
    dv_int(&newfd, (int64_t)nfd);
    dv_tuple_new(result);
    dv_tuple_append(result, result, &newfd);
    dv_tuple_append(result, result, &addr_t);
    dv_free(&addr_t);
    dv_free(&newfd);
}

void dv_sockobj_connect(LightValue* result, LightValue* fd_v, LightValue* addr_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    char host[256]; int port = 0;
    if (fd < 0 || dv_sockobj_parse_addr(addr_v, host, sizeof(host), &port) != 0) {
        dv_sockobj_throw_errno("OSError", EINVAL, "connect");
        return;
    }
    if (dv_socket_connect(fd, host, port) != 0) {
        int e = dv_sockobj_errno();
        const char* cls = dv_sockobj_is_wouldblock(e) ? "BlockingIOError"
                        : (e == ETIMEDOUT ? "TimeoutError" : "OSError");
        dv_sockobj_throw_errno(cls, e, "connect");
    }
}

void dv_sockobj_getsockname(LightValue* result, LightValue* fd_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "getsockname");
        return;
    }
    struct sockaddr_in addr;
    socklen_t len = sizeof(addr);
    memset(&addr, 0, sizeof(addr));
    if (getsockname(fd, (struct sockaddr*)&addr, &len) != 0) {
        dv_sockobj_throw_errno("OSError", dv_sockobj_errno(), "getsockname");
        return;
    }
    char host[64];
    snprintf(host, sizeof(host), "%s", inet_ntoa(addr.sin_addr));
    dv_sockobj_make_addr(result, host, (int)ntohs(addr.sin_port));
}

void dv_sockobj_getpeername(LightValue* result, LightValue* fd_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "getpeername");
        return;
    }
    struct sockaddr_in addr;
    socklen_t len = sizeof(addr);
    memset(&addr, 0, sizeof(addr));
    if (getpeername(fd, (struct sockaddr*)&addr, &len) != 0) {
        dv_sockobj_throw_errno("OSError", dv_sockobj_errno(), "getpeername");
        return;
    }
    char host[64];
    snprintf(host, sizeof(host), "%s", inet_ntoa(addr.sin_addr));
    dv_sockobj_make_addr(result, host, (int)ntohs(addr.sin_port));
}

void dv_sockobj_send(LightValue* result, LightValue* fd_v, LightValue* data_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "send");
        return;
    }
    int64_t len = 0;
    const char* data = dv_sockobj_data_bytes(data_v, &len);
    ssize_t n = send(fd, data, (size_t)len, 0);
    if (n < 0) {
        int e = dv_sockobj_errno();
        const char* cls = dv_sockobj_is_wouldblock(e) ? "BlockingIOError" : "OSError";
        dv_sockobj_throw_errno(cls, e, "send");
        return;
    }
    dv_int(result, (int64_t)n);
}

void dv_sockobj_sendall(LightValue* result, LightValue* fd_v, LightValue* data_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "sendall");
        return;
    }
    int64_t len = 0;
    const char* data = dv_sockobj_data_bytes(data_v, &len);
    int64_t off = 0;
    while (off < len) {
        ssize_t n = send(fd, data + off, (size_t)(len - off), 0);
        if (n < 0) {
#ifndef _WIN32
            if (errno == EINTR) continue;
#endif
            int e = dv_sockobj_errno();
            const char* cls = dv_sockobj_is_wouldblock(e) ? "BlockingIOError" : "OSError";
            dv_sockobj_throw_errno(cls, e, "sendall");
            return;
        }
        if (n == 0) break;
        off += (int64_t)n;
    }
    dv_int(result, off);
}

void dv_sockobj_recv(LightValue* result, LightValue* fd_v, LightValue* max_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "recv");
        return;
    }
    int max_bytes = (int)dv_to_i64(max_v);
    if (max_bytes <= 0) max_bytes = 4096;
    if (max_bytes > 16777216) max_bytes = 16777216;
    char* buf = (char*)malloc((size_t)max_bytes + 1);
    if (!buf) {
        dv_bytes_assign(result, "", 0);
        return;
    }
    ssize_t n = recv(fd, buf, (size_t)max_bytes, 0);
    if (n < 0) {
#ifndef _WIN32
        if (errno == EINTR) { free(buf); dv_bytes_assign(result, "", 0); return; }
#endif
        int e = dv_sockobj_errno();
        free(buf);
        const char* cls = dv_sockobj_is_wouldblock(e) ? "BlockingIOError" : "OSError";
        dv_sockobj_throw_errno(cls, e, "recv");
        return;
    }
    dv_bytes_assign(result, buf, (int64_t)n);
    free(buf);
}

void dv_sockobj_shutdown(LightValue* result, LightValue* fd_v, LightValue* how_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    int how = (int)dv_to_i64(how_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "shutdown");
        return;
    }
    if (dv_socket_shutdown(fd, how) != 0) {
        dv_sockobj_throw_errno("OSError", dv_sockobj_errno(), "shutdown");
    }
}

void dv_sockobj_close(LightValue* result, LightValue* fd_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    if (fd >= 0) {
        dv_socket_close(fd);
        dv_sock_timeout_clear(fd);
    }
}

/* T-1126：recvfrom(上限) -> [bytes, [host, port]] */
void dv_sockobj_recvfrom(LightValue* result, LightValue* fd_v, LightValue* max_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    if (fd < 0) {
        dv_sockobj_throw_errno("OSError", EBADF, "recvfrom");
        return;
    }
    int max_bytes = (int)dv_to_i64(max_v);
    if (max_bytes <= 0) max_bytes = 4096;
    if (max_bytes > 16777216) max_bytes = 16777216;
    char* buf = (char*)malloc((size_t)max_bytes + 1);
    if (!buf) {
        dv_bytes_assign(result, "", 0);
        return;
    }
    struct sockaddr_in addr;
    socklen_t alen = (socklen_t)sizeof(addr);
    memset(&addr, 0, sizeof(addr));
    ssize_t n = recvfrom(fd, buf, (size_t)max_bytes, 0, (struct sockaddr*)&addr, &alen);
    if (n < 0) {
#ifndef _WIN32
        if (errno == EINTR) { free(buf); dv_bytes_assign(result, "", 0); return; }
#endif
        int e = dv_sockobj_errno();
        free(buf);
        const char* cls = dv_sockobj_is_wouldblock(e) ? "BlockingIOError" : "OSError";
        dv_sockobj_throw_errno(cls, e, "recvfrom");
        return;
    }
    LightValue bv;
    dv_bytes_assign(&bv, buf, (int64_t)n);
    free(buf);
    char host[64];
    snprintf(host, sizeof(host), "%s", inet_ntoa(addr.sin_addr));
    LightValue addr_t;
    dv_sockobj_make_addr(&addr_t, host, (int)ntohs(addr.sin_port));
    dv_tuple_new(result);
    dv_tuple_append(result, result, &bv);
    dv_tuple_append(result, result, &addr_t);
    dv_free(&bv);
    dv_free(&addr_t);
}

/* T-1126：sendto(bytes, (host, port)) -> 实际发送字节数 */
void dv_sockobj_sendto(LightValue* result, LightValue* fd_v, LightValue* data_v,
                       LightValue* addr_v) {
    if (!result) return;
    dv_null(result);
    int fd = dv_sockobj_fd(fd_v);
    char host[256];
    int port = 0;
    if (fd < 0 || dv_sockobj_parse_addr(addr_v, host, sizeof(host), &port) != 0) {
        dv_sockobj_throw_errno("OSError", EINVAL, "sendto");
        return;
    }
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons((u_short)port);
    if (inet_pton(AF_INET, host, &addr.sin_addr) != 1) {
        addr.sin_addr.s_addr = inet_addr(host);
    }
    int64_t len = 0;
    const char* data = dv_sockobj_data_bytes(data_v, &len);
    ssize_t n = sendto(fd, data, (size_t)len, 0, (struct sockaddr*)&addr, sizeof(addr));
    if (n < 0) {
        int e = dv_sockobj_errno();
        const char* cls = dv_sockobj_is_wouldblock(e) ? "BlockingIOError" : "OSError";
        dv_sockobj_throw_errno(cls, e, "sendto");
        return;
    }
    dv_int(result, (int64_t)n);
}

/* T-1126：socketpair(domain, type) -> (fd_listen_side, fd_peer_side)。
 * POSIX 走 socketpair(2)；Windows 无原生 socketpair，按 CPython 同策略用
 * 127.0.0.1:0 的 loopback TCP 监听+连接+accept 仿真，四平台统一返回两 fd。 */
void dv_sockobj_socketpair(LightValue* result, LightValue* domain_v, LightValue* type_v) {
    if (!result) return;
    dv_null(result);
    int domain = (int)dv_to_i64(domain_v);
    int type = (int)dv_to_i64(type_v);
    int fds[2] = {-1, -1};
#ifdef _WIN32
    (void)domain;
    dv_winsock_init();
    int lfd = (int)socket(AF_INET, SOCK_STREAM, 0);
    if (lfd < 0) {
        dv_sockobj_throw_errno("OSError", WSAGetLastError(), "socketpair");
        return;
    }
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = 0;
    if (bind(lfd, (struct sockaddr*)&addr, sizeof(addr)) != 0) {
        int e = WSAGetLastError(); closesocket((SOCKET)lfd);
        dv_sockobj_throw_errno("OSError", e, "socketpair");
        return;
    }
    socklen_t alen = (socklen_t)sizeof(addr);
    if (getsockname(lfd, (struct sockaddr*)&addr, &alen) != 0 || listen(lfd, 1) != 0) {
        int e = WSAGetLastError(); closesocket((SOCKET)lfd);
        dv_sockobj_throw_errno("OSError", e, "socketpair");
        return;
    }
    int cfd = (int)socket(AF_INET, SOCK_STREAM, 0);
    if (cfd < 0) {
        int e = WSAGetLastError(); closesocket((SOCKET)lfd);
        dv_sockobj_throw_errno("OSError", e, "socketpair");
        return;
    }
    if (connect(cfd, (struct sockaddr*)&addr, sizeof(addr)) != 0) {
        int e = WSAGetLastError();
        closesocket((SOCKET)cfd); closesocket((SOCKET)lfd);
        dv_sockobj_throw_errno("OSError", e, "socketpair");
        return;
    }
    int sfd = (int)accept(lfd, NULL, NULL);
    if (sfd < 0) {
        int e = WSAGetLastError();
        closesocket((SOCKET)cfd); closesocket((SOCKET)lfd);
        dv_sockobj_throw_errno("OSError", e, "socketpair");
        return;
    }
    closesocket((SOCKET)lfd);
    fds[0] = cfd;
    fds[1] = sfd;
#else
    if (socketpair(domain, type, 0, fds) != 0) {
        dv_sockobj_throw_errno("OSError", errno, "socketpair");
        return;
    }
#endif
    dv_sock_timeout_clear(fds[0]);
    dv_sock_timeout_clear(fds[1]);
    LightValue a, b;
    dv_int(&a, (int64_t)fds[0]);
    dv_int(&b, (int64_t)fds[1]);
    dv_tuple_new(result);
    dv_tuple_append(result, result, &a);
    dv_tuple_append(result, result, &b);
    dv_free(&a);
    dv_free(&b);
}

/* ================================================================
 * B2: IO 多路复用 (WSAPoll / poll，select 为编译期 fallback)
 *
 * 后端选择是**编译期**的，不做运行期动态选择（运行期选择会引入难查的
 * 平台差异）：
 *   - Windows           → WSAPoll（Vista+）
 *   - POSIX             → poll
 *   - -DDV_POLLER_FORCE_SELECT → select（保留的 fallback）
 *
 * 上限：WSAPoll/poll 两条路径**没有 FD_SETSIZE 硬上限**，注册表按需
 * 翻倍增长。select fallback 仍受 FD_SETSIZE 限制，超限时
 * dv_poller_register 返回 -1 并写 g_poller_error，**绝不静默丢 fd**。
 * ================================================================ */

#define DV_POLL_READ  1
#define DV_POLL_WRITE 2

/* 兼容旧口径：初始容量，不再是硬上限（select fallback 除外） */
#define DV_POLLER_MAX 256

#if defined(DV_POLLER_FORCE_SELECT)
#  define DV_POLLER_BACKEND_SELECT 1
#  define DV_POLLER_BACKEND_NAME "select"
#elif defined(_WIN32)
#  define DV_POLLER_BACKEND_WSAPOLL 1
#  define DV_POLLER_BACKEND_NAME "WSAPoll"
#else
#  define DV_POLLER_BACKEND_POLL 1
#  define DV_POLLER_BACKEND_NAME "poll"
#endif

#if defined(DV_POLLER_BACKEND_POLL)
#include <poll.h>
#endif

/* 三条后端的字段/标志名对齐 */
#if defined(DV_POLLER_BACKEND_WSAPOLL)
#  define SOCKET_LIKE_FD    SOCKET
#  define POLLRDNORM_COMPAT POLLRDNORM
#  define POLLWRNORM_COMPAT POLLWRNORM
#  define POLLHUP_COMPAT    POLLHUP
#  define POLLERR_COMPAT    POLLERR
#  define POLLNVAL_COMPAT   POLLNVAL
#elif defined(DV_POLLER_BACKEND_POLL)
#  define SOCKET_LIKE_FD    int
#  define POLLRDNORM_COMPAT (POLLIN | POLLRDNORM)
#  define POLLWRNORM_COMPAT (POLLOUT | POLLWRNORM)
#  define POLLHUP_COMPAT    POLLHUP
#  define POLLERR_COMPAT    POLLERR
#  define POLLNVAL_COMPAT   POLLNVAL
#endif


typedef struct {
    int* registered_fds;       /* 按需增长 */
    int* registered_events;
    /* T-0955：selectors 对象式 API 元数据（与 registered_fds 平行维护）。
     * registered_fileobjs/registered_data 以 LightValue 值拷贝保存（深拷贝），
     * 供 get_map()/select() 组装 SelectorKey。裸 poller_register 调用时初始为 NULL。 */
    LightValue* registered_fileobjs;
    LightValue* registered_data;
    int num_registered;
    int capacity;
#if defined(DV_POLLER_BACKEND_WSAPOLL)
    WSAPOLLFD* pfds;
    int pfds_capacity;
#elif defined(DV_POLLER_BACKEND_POLL)
    struct pollfd* pfds;
    int pfds_capacity;
#else
    fd_set read_fds;
    fd_set write_fds;
    int max_fd;
#endif
} LightPoller;

static char g_poller_error[256] = {0};

const char* dv_poller_last_error(void) {
    return g_poller_error;
}

const char* dv_poller_backend(void) {
    return DV_POLLER_BACKEND_NAME;
}

LightPoller* dv_poller_create(void) {
    LightPoller* p = (LightPoller*)calloc(1, sizeof(LightPoller));
    if (!p) return NULL;
    p->capacity = DV_POLLER_MAX;
    p->registered_fds = (int*)calloc(p->capacity, sizeof(int));
    p->registered_events = (int*)calloc(p->capacity, sizeof(int));
    p->registered_fileobjs = (LightValue*)calloc(p->capacity, sizeof(LightValue));
    p->registered_data = (LightValue*)calloc(p->capacity, sizeof(LightValue));
    if (!p->registered_fds || !p->registered_events
        || !p->registered_fileobjs || !p->registered_data) {
        free(p->registered_fds);
        free(p->registered_events);
        free(p->registered_fileobjs);
        free(p->registered_data);
        free(p);
        return NULL;
    }
    dv_poller_handle_register(p);
    return p;
}

/* 把注册表扩到至少 need 个槽位。成功返回 0，失败返回 -1（并写错误文本） */
static int dv_poller_grow(LightPoller* p, int need) {
    if (need <= p->capacity) return 0;
    int cap = p->capacity ? p->capacity : DV_POLLER_MAX;
    while (cap < need) cap *= 2;
    /* 两步 realloc：先 realloc 到临时指针，都成功才 swap + 更新 capacity。
     * 避免第二个 realloc 失败时 registered_fds 已更新但 capacity 未更新，
     * 导致后续操作读写不匹配的缓冲区。 */
    int* nf = (int*)realloc(p->registered_fds, (size_t)cap * sizeof(int));
    int* ne = nf ? (int*)realloc(p->registered_events, (size_t)cap * sizeof(int)) : NULL;
    if (!nf || !ne) {
        /* realloc 失败时原指针仍有效，不需要 free 原来的；
         * 但 nf 可能在 ne 失败前已分配，需要释放 */
        free(nf);
        free(ne);
        snprintf(g_poller_error, sizeof(g_poller_error),
                 "poller 扩容失败（目标 %d 项），拒绝注册而不静默丢 fd", cap);
        return -1;
    }
    int oldcap = p->capacity;
    LightValue* nfo = (LightValue*)calloc((size_t)cap, sizeof(LightValue));
    LightValue* nda = (LightValue*)calloc((size_t)cap, sizeof(LightValue));
    if (!nfo || !nda) {
        free(nfo);
        free(nda);
        /* 两个新数组分配失败：已扩容的 fd/events 保留（realloc 已成功），
         * 元数据数组仍按旧容量工作——register 会检查容量，失败则拒绝。 */
        p->registered_fds = nf;
        p->registered_events = ne;
        snprintf(g_poller_error, sizeof(g_poller_error),
                 "poller 元数据扩容失败（目标 %d 项），拒绝注册", cap);
        return -1;
    }
    if (p->registered_fileobjs && oldcap > 0)
        memcpy(nfo, p->registered_fileobjs, (size_t)oldcap * sizeof(LightValue));
    if (p->registered_data && oldcap > 0)
        memcpy(nda, p->registered_data, (size_t)oldcap * sizeof(LightValue));
    free(p->registered_fileobjs);
    free(p->registered_data);
    p->registered_fileobjs = nfo;
    p->registered_data = nda;
    p->registered_fds = nf;
    p->registered_events = ne;
    p->capacity = cap;
    return 0;
}

int dv_poller_register(LightPoller* p, int fd, int events) {
    if (!p) {
        snprintf(g_poller_error, sizeof(g_poller_error), "poller 为空，无法注册 fd %d", fd);
        return -1;
    }
    if (fd < 0) {
        snprintf(g_poller_error, sizeof(g_poller_error), "非法 fd %d，拒绝注册", fd);
        return -1;
    }
    /* 检查是否已注册 */
    for (int i = 0; i < p->num_registered; i++) {
        if (p->registered_fds[i] == fd) {
            p->registered_events[i] = events;
            return 0;
        }
    }
#if defined(DV_POLLER_BACKEND_SELECT)
    /* select fallback：FD_SETSIZE 是硬上限，超限必须明确报错而不是静默丢 */
    if (p->num_registered >= (int)FD_SETSIZE) {
        snprintf(g_poller_error, sizeof(g_poller_error),
                 "select 后端已达 FD_SETSIZE=%d 上限，拒绝注册 fd %d（改用 WSAPoll/poll 后端）",
                 (int)FD_SETSIZE, fd);
        return -1;
    }
#ifndef _WIN32
    /* POSIX select：fd 值本身必须 < FD_SETSIZE，否则 FD_SET 越界写 */
    if (fd >= (int)FD_SETSIZE) {
        snprintf(g_poller_error, sizeof(g_poller_error),
                 "select 后端 fd %d >= FD_SETSIZE=%d，FD_SET 会越界，拒绝注册",
                 fd, (int)FD_SETSIZE);
        return -1;
    }
#endif
#endif
    if (dv_poller_grow(p, p->num_registered + 1) != 0) return -1;
    p->registered_fds[p->num_registered] = fd;
    p->registered_events[p->num_registered] = events;
    p->num_registered++;
    return 0;
}

int dv_poller_unregister(LightPoller* p, int fd) {
    if (!p) return -1;
    for (int i = 0; i < p->num_registered; i++) {
        if (p->registered_fds[i] == fd) {
            /* 用最后一个元素填补 */
            if (p->registered_fileobjs) dv_free(&p->registered_fileobjs[i]);
            if (p->registered_data) dv_free(&p->registered_data[i]);
            p->num_registered--;
            p->registered_fds[i] = p->registered_fds[p->num_registered];
            p->registered_events[i] = p->registered_events[p->num_registered];
            if (p->registered_fileobjs) {
                p->registered_fileobjs[i] = p->registered_fileobjs[p->num_registered];
                memset(&p->registered_fileobjs[p->num_registered], 0, sizeof(LightValue));
            }
            if (p->registered_data) {
                p->registered_data[i] = p->registered_data[p->num_registered];
                memset(&p->registered_data[p->num_registered], 0, sizeof(LightValue));
            }
            return 0;
        }
    }
    return -1;
}

int dv_poller_count(LightPoller* p) {
    return p ? p->num_registered : -1;
}

/* 带容量的等待：out_capacity 是 out_fds/out_events 的槽位数。
 * 就绪数超过容量时**不静默截断**：返回 -1 并写错误文本。 */
int dv_poller_wait_n(LightPoller* p, int timeout_ms, int* out_fds, int* out_events,
                     int out_capacity) {
    if (!p || p->num_registered == 0) return 0;
    if (!out_fds || !out_events || out_capacity <= 0) {
        snprintf(g_poller_error, sizeof(g_poller_error), "dv_poller_wait_n 输出缓冲非法");
        return -1;
    }

#if defined(DV_POLLER_BACKEND_SELECT)
    FD_ZERO(&p->read_fds);
    FD_ZERO(&p->write_fds);
#ifndef _WIN32
    p->max_fd = -1;
#endif
    for (int i = 0; i < p->num_registered; i++) {
        int fd = p->registered_fds[i];
        int events = p->registered_events[i];
        if (events & DV_POLL_READ) FD_SET(fd, &p->read_fds);
        if (events & DV_POLL_WRITE) FD_SET(fd, &p->write_fds);
#ifndef _WIN32
        if (fd > p->max_fd) p->max_fd = fd;
#endif
    }
    struct timeval tv;
    struct timeval* ptv = NULL;
    if (timeout_ms >= 0) {
        tv.tv_sec = timeout_ms / 1000;
        tv.tv_usec = (timeout_ms % 1000) * 1000;
        ptv = &tv;
    }
    int ready;
#ifdef _WIN32
    ready = select(0, &p->read_fds, &p->write_fds, NULL, ptv);
#else
    ready = select(p->max_fd + 1, &p->read_fds, &p->write_fds, NULL, ptv);
#endif
    if (ready <= 0) return 0;
    int count = 0;
    for (int i = 0; i < p->num_registered; i++) {
        int fd = p->registered_fds[i];
        int ev = 0;
        if (FD_ISSET(fd, &p->read_fds)) ev |= DV_POLL_READ;
        if (FD_ISSET(fd, &p->write_fds)) ev |= DV_POLL_WRITE;
        if (!ev) continue;
        if (count >= out_capacity) {
            snprintf(g_poller_error, sizeof(g_poller_error),
                     "就绪 fd 数超出输出缓冲容量 %d，拒绝截断上报", out_capacity);
            return -1;
        }
        out_fds[count] = fd;
        out_events[count] = ev;
        count++;
    }
    return count;
#else
    /* WSAPoll / poll 共用路径：pollfd 数组按注册数增长 */
    if (p->pfds_capacity < p->num_registered) {
        int cap = p->pfds_capacity ? p->pfds_capacity : DV_POLLER_MAX;
        while (cap < p->num_registered) cap *= 2;
#if defined(DV_POLLER_BACKEND_WSAPOLL)
        WSAPOLLFD* np = (WSAPOLLFD*)realloc(p->pfds, (size_t)cap * sizeof(WSAPOLLFD));
#else
        struct pollfd* np = (struct pollfd*)realloc(p->pfds, (size_t)cap * sizeof(struct pollfd));
#endif
        if (!np) {
            snprintf(g_poller_error, sizeof(g_poller_error),
                     "pollfd 数组扩容失败（目标 %d 项）", cap);
            return -1;
        }
        p->pfds = np;
        p->pfds_capacity = cap;
    }

    for (int i = 0; i < p->num_registered; i++) {
        p->pfds[i].fd = (SOCKET_LIKE_FD)p->registered_fds[i];
        short ev = 0;
        if (p->registered_events[i] & DV_POLL_READ) ev |= POLLRDNORM_COMPAT;
        if (p->registered_events[i] & DV_POLL_WRITE) ev |= POLLWRNORM_COMPAT;
        p->pfds[i].events = ev;
        p->pfds[i].revents = 0;
    }

    int ready;
#if defined(DV_POLLER_BACKEND_WSAPOLL)
    ready = WSAPoll(p->pfds, (ULONG)p->num_registered, timeout_ms);
#else
    ready = poll(p->pfds, (nfds_t)p->num_registered, timeout_ms);
#endif
    if (ready < 0) {
#ifdef _WIN32
        snprintf(g_poller_error, sizeof(g_poller_error),
                 "%s 失败: errno %d", DV_POLLER_BACKEND_NAME, WSAGetLastError());
#else
        snprintf(g_poller_error, sizeof(g_poller_error),
                 "%s 失败: errno %d (%s)", DV_POLLER_BACKEND_NAME, errno, strerror(errno));
#endif
        return -1;
    }
    if (ready == 0) return 0;

    int count = 0;
    for (int i = 0; i < p->num_registered; i++) {
        short re = p->pfds[i].revents;
        if (!re) continue;
        int ev = 0;
        if (re & (POLLRDNORM_COMPAT | POLLHUP_COMPAT | POLLERR_COMPAT | POLLNVAL_COMPAT))
            ev |= DV_POLL_READ;
        if (re & POLLWRNORM_COMPAT) ev |= DV_POLL_WRITE;
        if (!ev) continue;
        if (count >= out_capacity) {
            snprintf(g_poller_error, sizeof(g_poller_error),
                     "就绪 fd 数超出输出缓冲容量 %d，拒绝截断上报", out_capacity);
            return -1;
        }
        out_fds[count] = p->registered_fds[i];
        out_events[count] = ev;
        count++;
    }
    return count;
#endif
}

/* 兼容旧 ABI：codegen 生成的调用点固定分配 256 槽位的输出数组。
 * wait_n 返回 -1 时表示真正的错误（超容量、poll 失败等），不能静默吞成 0
 * （0 表示"没有就绪"，调用方无法区分）。此处往 stderr 打错误后返回 0，
 * 保持 ABI 兼容但不再静默。 */
int dv_poller_wait(LightPoller* p, int timeout_ms, int* out_fds, int* out_events) {
    int n = dv_poller_wait_n(p, timeout_ms, out_fds, out_events, 256);
    if (n < 0) {
        fprintf(stderr, "dv_poller_wait: %s\n", dv_poller_last_error());
        return 0;
    }
    return n;
}

void dv_poller_destroy(LightPoller* p) {
    if (!p) return;
    dv_poller_handle_unregister(p);
    if (p->registered_fileobjs) {
        for (int i = 0; i < p->num_registered; i++) dv_free(&p->registered_fileobjs[i]);
    }
    if (p->registered_data) {
        for (int i = 0; i < p->num_registered; i++) dv_free(&p->registered_data[i]);
    }
    free(p->registered_fds);
    free(p->registered_events);
    free(p->registered_fileobjs);
    free(p->registered_data);
#if !defined(DV_POLLER_BACKEND_SELECT)
    free(p->pfds);
#endif
    free(p);
}

static void dv_poller_destroy_handle(void* p) {
    dv_poller_destroy((LightPoller*)p);
}

/* ---------------- selectors 对象式 API ---------------- */

/* 在 poller 注册表里找 fd 的槽位下标；找不到 -1 */
static int dv_selector_slot_index(LightPoller* p, int fd) {
    if (!p) return -1;
    for (int i = 0; i < p->num_registered; i++) {
        if (p->registered_fds[i] == fd) return i;
    }
    return -1;
}

static void dv_selector_build_key(LightValue* result, LightPoller* p, int idx) {
    if (!result) return;
    dv_class_new_named(result, "SelectorKey");
    LightValue tmp;
    if (p->registered_fileobjs && idx >= 0 && idx < p->num_registered) {
        dv_clone(&tmp, &p->registered_fileobjs[idx]);
        dv_class_set_member(result, "fileobj", &tmp);
        dv_free(&tmp);
    }
    if (p->registered_data && idx >= 0 && idx < p->num_registered) {
        dv_clone(&tmp, &p->registered_data[idx]);
        dv_class_set_member(result, "data", &tmp);
        dv_free(&tmp);
    }
    dv_int(&tmp, (int64_t)(idx >= 0 ? p->registered_events[idx] : 0));
    dv_class_set_member(result, "events", &tmp);
    dv_free(&tmp);
    dv_int(&tmp, (int64_t)(idx >= 0 ? p->registered_fds[idx] : -1));
    dv_class_set_member(result, "fd", &tmp);
    dv_free(&tmp);
}

void dv_selectors_register(LightValue* result, LightPoller* p, LightValue* fileobj_v,
                           LightValue* events_v, LightValue* data_v) {
    if (!result) return;
    dv_null(result);
    if (!p) return;
    LightValue* fo = dv_deref(fileobj_v);
    if (!fo) return;
    int fd = (int)dv_to_i64(fo);
    if (fd < 0) {
        dv_sockobj_throw_errno("ValueError", EINVAL, "register: invalid fileobj");
        return;
    }
    int events = (int)dv_to_i64(events_v);
    if (dv_poller_register(p, fd, events) != 0) {
        dv_sockobj_throw_errno("OSError", EINVAL, dv_poller_last_error());
        return;
    }
    int idx = dv_selector_slot_index(p, fd);
    if (idx >= 0) {
        if (p->registered_fileobjs) {
            dv_free(&p->registered_fileobjs[idx]);
            dv_clone(&p->registered_fileobjs[idx], fo);
        }
        if (p->registered_data) {
            LightValue* dv = dv_deref(data_v);
            dv_free(&p->registered_data[idx]);
            if (dv) dv_clone(&p->registered_data[idx], dv);
            else dv_null(&p->registered_data[idx]);
        }
        dv_selector_build_key(result, p, idx);
    }
}

void dv_selectors_unregister(LightValue* result, LightPoller* p, LightValue* fileobj_v) {
    if (!result) return;
    dv_null(result);
    if (!p) return;
    int fd = (int)dv_to_i64(fileobj_v);
    if (dv_poller_unregister(p, fd) != 0) {
        dv_sockobj_throw_errno("KeyError", ENOENT, "unregister");
    }
}

/* 协作式等待支持（定义在事件循环段，selectors 在此之前）：在协程内做阻塞
 * selector 等待时，推进同进程其它就绪协程/定时器（如 HTTP 服务端任务），
 * 避免单线程调度器被同步 select 阻塞而死锁。 */
static void dv_scheduler_pump_coop(void);
static int64_t dv_now_ms(void);
void dv_platform_sleep(int ms);

void dv_selectors_select(LightValue* result, LightPoller* p, LightValue* timeout_v) {
    if (!result) return;
    dv_list_new(result);
    if (!p || p->num_registered <= 0) return;
    int timeout_ms = -1;
    LightValue* tv = dv_deref(timeout_v);
    if (tv && tv->type != 0) {
        double secs = dv_to_f64(tv);
        if (secs >= 0.0) {
            if (secs == 0.0) timeout_ms = 0;
            else {
                timeout_ms = (int)(secs * 1000.0 + 0.5);
                if (timeout_ms < 1) timeout_ms = 1;
            }
        }
    }
    int cap = p->num_registered;
    int* fds = (int*)calloc((size_t)cap, sizeof(int));
    int* evs = (int*)calloc((size_t)cap, sizeof(int));
    if (!fds || !evs) { free(fds); free(evs); return; }
    int n = 0;
    if (timeout_ms != 0 && g_scheduler.num_coros > 0) {
        int64_t deadline = (timeout_ms > 0) ? (dv_now_ms() + (int64_t)timeout_ms) : -1;
        while (1) {
            n = dv_poller_wait_n(p, 0, fds, evs, cap);
            if (n > 0) break;
            dv_scheduler_pump_coop();
            n = dv_poller_wait_n(p, 0, fds, evs, cap);
            if (n > 0) break;
            if (deadline >= 0 && dv_now_ms() >= deadline) { n = 0; break; }
            dv_platform_sleep(1);
        }
    } else {
        n = dv_poller_wait_n(p, timeout_ms, fds, evs, cap);
    }
    for (int i = 0; i < n; i++) {
        int idx = dv_selector_slot_index(p, fds[i]);
        LightValue key;
        dv_null(&key);
        dv_selector_build_key(&key, p, idx);
        LightValue evv;
        dv_int(&evv, (int64_t)evs[i]);
        LightValue item;
        dv_tuple_new(&item);
        dv_tuple_append(&item, &item, &key);
        dv_tuple_append(&item, &item, &evv);
        dv_list_append(result, result, &item);
        dv_free(&item);
        dv_free(&evv);
        dv_free(&key);
    }
    free(fds);
    free(evs);
}

void dv_selectors_get_map(LightValue* result, LightPoller* p) {
    if (!result) return;
    dv_dict_new(result);
    if (!p) return;
    for (int i = 0; i < p->num_registered; i++) {
        LightValue key;
        dv_null(&key);
        dv_selector_build_key(&key, p, i);
        LightValue fd_key;
        dv_int(&fd_key, (int64_t)p->registered_fds[i]);
        dv_dict_set(result, result, &fd_key, &key);
        dv_free(&key);
        dv_free(&fd_key);
    }
}

void dv_selectors_close(LightValue* result, LightPoller* p) {
    if (!result) return;
    dv_null(result);
    dv_poller_destroy(p);
}


/* ================================================================
 * B3: 事件循环 — 调度器 IO 唤醒 + sleep
 * ================================================================ */

/* IO 等待队列 */
typedef struct LightIOWait {
    int fd;
    int events;
    LightCoroutine* coro;
    struct LightIOWait* next;
} LightIOWait;

/* 定时器链表 */
typedef struct LightTimer {
    int64_t expire_ms;
    LightCoroutine* coro;
    struct LightTimer* next;
} LightTimer;

static LightIOWait* g_io_wait_head = NULL;
static LightTimer* g_timer_head = NULL;
static LightPoller* g_poller = NULL;

static int64_t dv_now_ms(void) {
#ifdef _WIN32
    static LARGE_INTEGER freq = {0};
    if (freq.QuadPart == 0) QueryPerformanceFrequency(&freq);
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    return (int64_t)(now.QuadPart * 1000 / freq.QuadPart);
#else
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
#endif
}

/* 让当前协程挂起等待 IO
 *
 * 注册失败（poller 满 / 扩容失败 / 非法 fd）时**不静默丢 fd**：
 * 往 stderr 打醒目错误，并把协程直接放回 run_queue，让它继续往下跑
 * （后续 recv 会以自己的错误路径失败），而不是永远挂在等待队列里。 */
void dv_coro_await_io(LightCoroutine* coro, int fd, int events) {
    if (!coro || fd < 0) return;
    if (!g_poller) g_poller = dv_poller_create();
    if (!g_poller) {
        fprintf(stderr, "[光明·事件循环] poller 创建失败，fd %d 无法等待 IO\n", fd);
        coro->state = DV_CORO_READY;
        coro->waiting_for = NULL;
        coro->next = g_scheduler.run_queue;
        g_scheduler.run_queue = coro;
        return;
    }
    if (dv_poller_register(g_poller, fd, events) != 0) {
        fprintf(stderr, "[光明·事件循环] fd %d 注册 poller 失败：%s\n",
                fd, dv_poller_last_error());
        coro->state = DV_CORO_READY;
        coro->waiting_for = NULL;
        coro->next = g_scheduler.run_queue;
        g_scheduler.run_queue = coro;
        return;
    }

    LightIOWait* entry = (LightIOWait*)calloc(1, sizeof(LightIOWait));
    if (!entry) {
        fprintf(stderr, "[光明·事件循环] IO 等待项分配失败，fd %d 放回就绪队列\n", fd);
        dv_poller_unregister(g_poller, fd);
        coro->state = DV_CORO_READY;
        coro->waiting_for = NULL;
        coro->next = g_scheduler.run_queue;
        g_scheduler.run_queue = coro;
        return;
    }
    entry->fd = fd;
    entry->events = events;
    entry->coro = coro;
    entry->next = g_io_wait_head;
    g_io_wait_head = entry;

    coro->state = DV_CORO_SUSPENDED;
    coro->waiting_for = (LightFuture*)entry;
}

/* 让当前协程睡眠 ms 毫秒 */
void dv_coro_sleep(LightCoroutine* coro, int ms) {
    if (!coro) return;
    /* 异步睡眠(0) / 亚毫秒睡眠（fptosi 截断成 0）语义是「让出一次调度」：
     * 不能直接返回（否则协程体随后 ret，dv_coro_resume 会误判 DONE），
     * 也不能立即重新入队（忙等协程会占满 run_queue 饿死定时器）；
     * 统一按 1ms 定时器挂起，让事件循环有机会推进其它定时器/IO。 */
    if (ms <= 0) ms = 1;

    LightTimer* timer = (LightTimer*)calloc(1, sizeof(LightTimer));
    if (!timer) return;
    timer->expire_ms = dv_now_ms() + ms;
    timer->coro = coro;
    timer->next = NULL;

    /* 按到期时间插入排序 */
    if (!g_timer_head || timer->expire_ms < g_timer_head->expire_ms) {
        timer->next = g_timer_head;
        g_timer_head = timer;
    } else {
        LightTimer* cur = g_timer_head;
        while (cur->next && cur->next->expire_ms <= timer->expire_ms) {
            cur = cur->next;
        }
        timer->next = cur->next;
        cur->next = timer;
    }

    coro->state = DV_CORO_SUSPENDED;
    coro->waiting_for = (LightFuture*)timer;
}

/* 平台级 sleep（非协程环境） */
void dv_platform_sleep(int ms) {
#ifdef _WIN32
    Sleep(ms);
#else
    struct timespec ts;
    ts.tv_sec = ms / 1000;
    ts.tv_nsec = (ms % 1000) * 1000000;
    nanosleep(&ts, NULL);
#endif
}

/* 处理到期定时器，返回下一个定时器剩余毫秒（-1 表示无定时器） */
static int dv_process_timers(void) {
    if (!g_timer_head) return -1;

    int64_t now = dv_now_ms();
    int count = 0;

    while (g_timer_head && g_timer_head->expire_ms <= now) {
        LightTimer* t = g_timer_head;
        g_timer_head = t->next;

        /* 唤醒协程：放回 run_queue */
        t->coro->state = DV_CORO_READY;
        t->coro->waiting_for = NULL;
        t->coro->next = g_scheduler.run_queue;
        g_scheduler.run_queue = t->coro;
        free(t);
        count++;
    }

    if (g_timer_head) {
        int64_t remaining = g_timer_head->expire_ms - dv_now_ms();
        return remaining > 0 ? (int)remaining : 0;
    }
    return -1;
}

/* 单步推进调度器：跑完当前就绪协程、唤醒到期定时器；保存/恢复全局 try 栈，
 * 因为当前正在协程 C 栈中调用 selector，嵌套 resume 会复用同一份全局 try 栈。 */
static void dv_scheduler_pump_coop(void) {
    int saved_level = __dv_try_level;
    int saved_cs = __dv_call_stack_size;
    jmp_buf saved_bufs[MAX_TRY_DEPTH];
    int saved_sizes[MAX_TRY_DEPTH];
    memcpy(saved_bufs, __dv_jmp_bufs, sizeof(saved_bufs));
    memcpy(saved_sizes, __dv_try_saved_stack_size, sizeof(saved_sizes));
    for (int round = 0; round < 2; round++) {
        while (g_scheduler.run_queue) {
            LightCoroutine* coro = g_scheduler.run_queue;
            g_scheduler.run_queue = coro->next;
            coro->next = NULL;
            dv_coro_resume(coro);
        }
        if (round == 0) dv_process_timers();
    }
    __dv_try_level = saved_level;
    __dv_call_stack_size = saved_cs;
    memcpy(__dv_jmp_bufs, saved_bufs, sizeof(saved_bufs));
    memcpy(__dv_try_saved_stack_size, saved_sizes, sizeof(saved_sizes));
}

/* 事件循环主函数 */
void dv_scheduler_run_event_loop(void) {
    while (g_scheduler.run_queue || g_io_wait_head || g_timer_head) {
        /* 1. 跑完所有就绪协程 */
        while (g_scheduler.run_queue) {
            LightCoroutine* coro = g_scheduler.run_queue;
            g_scheduler.run_queue = coro->next;
            coro->next = NULL;
            dv_coro_resume(coro);
        }

        /* 2. 处理到期定时器 */
        int timer_remaining = dv_process_timers();

        /* T-1321 公平调度修复：dv_process_timers 可能刚把到期协程放回 run_queue，
         * 并让 g_timer_head 指向更晚的定时器（timer_remaining 变大）。旧代码此时
         * 直接进入第 4 步按「下一个定时器」阻塞睡眠，刚被唤醒的协程/它唤醒的
         * 父协程被晾到下一轮定时器到期才跑 —— 实测 accept 轮询循环（1ms 让出）
         * 里 创建任务 的连接协程（50ms 睡眠）反而先跑完，父循环被整段拖慢。
         * run_queue 非空时必须立刻回到第 1 步推进它，不得睡到更晚的定时器。 */
        if (g_scheduler.run_queue) continue;

        /* 3. 计算 poller 超时 */
        int poll_timeout;
        if (g_io_wait_head) {
            poll_timeout = (timer_remaining >= 0) ? timer_remaining : -1;
        } else if (timer_remaining >= 0) {
            poll_timeout = timer_remaining;
        } else {
            /* R160-A（L-219 子缺陷①）：不能无条件 break。
             * 根因：`dv_process_timers()` 可能刚把到期定时器对应的协程放回
             * run_queue（唤醒成功）、并让 g_timer_head 变空（返回 -1）。此时
             * run_queue 非空，但旧的 `else { break; }` 直接退出事件循环——
             * 刚被唤醒的协程永远不再 resume，其 `睡眠` 之后的语句被静默跳过
             * （实证：`睡眠(2)` 高负载下 miss `sleep后`，R159 基线 L1 门
             * `协程-0` 红即此）。改为：run_queue 非空 → continue 回去跑完
             * 刚唤醒的协程；真正既无 IO 等待、无定时器、也无就绪协程时才退出。
             * （R160-A 复现：0.82 并行 1600 次 miss 3 次 = 0.19%，改后同口径 0。） */
            if (g_scheduler.run_queue) {
                continue;
            }
            break;  /* 没有IO等待、没有定时器、没有就绪协程 → 退出 */
        }

        /* 4. 调用 poller 等待 IO 就绪 */
        if (g_io_wait_head && g_poller) {
            /* 输出缓冲按注册数分配，就绪数永远装得下 —— 不给「静默截断」留口子 */
            int cap = dv_poller_count(g_poller);
            if (cap < 1) cap = 1;
            int* out_fds = (int*)malloc((size_t)cap * sizeof(int));
            int* out_events = (int*)malloc((size_t)cap * sizeof(int));
            if (!out_fds || !out_events) {
                free(out_fds);
                free(out_events);
                fprintf(stderr, "[光明·事件循环] 就绪缓冲分配失败，退出事件循环\n");
                break;
            }
            int ready = dv_poller_wait_n(g_poller, poll_timeout, out_fds, out_events, cap);
            if (ready < 0) {
                fprintf(stderr, "[光明·事件循环] poller 等待失败：%s\n", dv_poller_last_error());
                free(out_fds);
                free(out_events);
                break;
            }

            /* 5. 把就绪 fd 对应的协程移回 run_queue */
            for (int i = 0; i < ready; i++) {
                LightIOWait** pp = &g_io_wait_head;
                while (*pp) {
                    LightIOWait* entry = *pp;
                    if (entry->fd == out_fds[i]) {
                        *pp = entry->next;
                        entry->coro->state = DV_CORO_READY;
                        entry->coro->waiting_for = NULL;
                        entry->coro->next = g_scheduler.run_queue;
                        g_scheduler.run_queue = entry->coro;
                        dv_poller_unregister(g_poller, entry->fd);
                        free(entry);
                        break;
                    }
                    pp = &entry->next;
                }
            }
            free(out_fds);
            free(out_events);
        } else if (poll_timeout > 0) {
            /* 只有定时器，没有IO等待：睡眠到下一个定时器到期 */
            dv_platform_sleep(poll_timeout);
            dv_process_timers();
        }
    }
}

/* ================================================================
 * R10-11b（第四批B）：生成器（type=24；23 号保留给元组 LV_TYPE_TUPLE）
 *
 * 为什么不用既有协程 `dv_coro_*`：那套是**推送式**调度器模型——协程被丢进
 * run_queue 由 `dv_coro_run_to_completion` 一路跑到完，挂起点靠 sleep/io 事件
 * 驱动，消费者拿不到中间值。生成器要的是**拉取式**：挂起在 `生成` 处、把值
 * 交回消费者、下次迭代再从挂起点继续。两套状态机语义正交，混用会把「await
 * 点编号」与「yield 点编号」搅在一起，故独立实现一套轻量状态机。
 *
 * 状态机形态（Duff's device）：生成器段被编成 `void f(LightGenerator* g)`，
 * 入口按 `g->state` switch 跳到对应恢复点；`生成` 处把值存进 `g->yielded`、
 * 把下一个恢复点写进 `g->state` 然后 `ret void`。因为函数每次恢复都是**重新
 * 调用**，任何跨 `生成` 存活的状态都不能留在 C 栈上——全部变量槽（参数 + 局部
 * + 表达式临时槽）都在 `g->slots` 堆数组里，槽指针由 codegen 在 entry 块一次
 * 取好（`dv_gen_slot`），从而支配所有恢复块，不会踩 LLVM 的
 * "instruction does not dominate all uses"。
 *
 * 生命周期：本批**不回收**生成器（无 GC、无引用计数）。单个生成器结构体很小
 * （几十字节 + 槽数组），stdlib 用法是一次性消费完；登记为已知债务。
 * ================================================================ */
#define LV_TYPE_GENERATOR 24

typedef struct LightGenerator LightGenerator;
typedef void (*LightGenFunc)(LightGenerator* g);

struct LightGenerator {
    LightGenFunc func;   /* 状态机函数指针 */
    int state;           /* 0=未启动, >0=下一个恢复点, -1=已完成 */
    int num_slots;       /* 槽位数（参数 + 局部 + 临时） */
    LightValue* slots;   /* 堆上槽位数组，跨 yield 存活 */
    LightValue yielded;  /* 本轮产出值 */
    LightValue* caller_self; /* T-0954：实例生成器方法的调用方接收者槽位（结束写回用） */
    void* scratch[32];   /* T-0954：生成器内循环计数器/标志的持久标量槽（跨 resume 存活） */
};

LightGenerator* dv_gen_create(void* func, int num_slots) {
    if (!func || num_slots < 1) return NULL;
    LightGenerator* g = (LightGenerator*)malloc(sizeof(LightGenerator));
    if (!g) return NULL;
    g->func = (LightGenFunc)func;
    g->state = 0;
    g->num_slots = num_slots;
    g->slots = (LightValue*)malloc(sizeof(LightValue) * (size_t)num_slots);
    if (!g->slots) { free(g); return NULL; }
    for (int i = 0; i < num_slots; i++) dv_null(&g->slots[i]);
    dv_null(&g->yielded);
    g->caller_self = NULL;
    memset(g->scratch, 0, sizeof(g->scratch));
    return g;
}

/* T-0954：生成器内标量持久槽（循环计数器 i64 / 标志 i1）。
 * 生成器每次 resume 都是重新调用状态机函数，entry 块里的栈 alloca 每次都是
 * 一段新的未初始化栈内存——`遍历` 的 idx/len/gen_flag 跨 `生成` 就丢。这里按
 * idx 惰性分配一块零初始化堆内存（每生成器一槽，首次调用后跨 resume 恒返同一块）。 */
void* dv_gen_scratch(LightGenerator* g, int idx, int size) {
    if (!g || idx < 0 || idx >= 32) return NULL;
    if (!g->scratch[idx]) {
        size_t n = (size > 0) ? (size_t)size : 8;
        g->scratch[idx] = calloc(1, n);
    }
    return g->scratch[idx];
}

/* T-0954：类内生成器方法的绑定接收者。
 * 包装方法把 [己] 槽深拷贝进 gen->slots[0]（独立缓冲，与调用方隔离，避免
 * dv_class_set_member free+realloc 共享缓冲导致 UAF）；这里记下调用方槽位
 * （实例方法的 %self 指针），生成器完成时由 dv_gen_self_writeback 搬运回去，
 * 与普通方法出口 _emit_self_writeback / 协程 dv_coro_self_writeback 同口径。 */
void dv_gen_bind_self(LightGenerator* g, LightValue* self_slot) {
    if (!g) return;
    g->caller_self = self_slot;
}

/* T-0954：实例生成器方法的完成出口把帧内 己 写回调用方槽位。
 * 只在生成器真正结束（返回/体末）时调用；挂起（yield 的 ret void）不调用，
 * 否则会把槽位搬空、恢复后 己.X 全读空。无绑定接收者时为无操作。 */
void dv_gen_self_writeback(LightGenerator* g, LightValue* self_frame) {
    if (!g || !self_frame) return;
    LightValue* target = g->caller_self;
    if (!target) return;
    dv_obj_release_slot(target);
    *target = *self_frame;
    dv_value_disown(self_frame);
    g->caller_self = NULL;
}

void dv_gen_free(LightGenerator* g) {
    if (!g) return;
    if (g->slots) {
        for (int i = 0; i < g->num_slots; i++) dv_free(&g->slots[i]);
        free(g->slots);
        g->slots = NULL;
    }
    free(g);
}

/* 取第 idx 个槽位；越界返回槽位 0 而不是 NULL——宁可污染一个槽，也不给
   codegen 一个空指针去 store（空指针 store 是段错误，越界是可诊断的 bug）。 */
LightValue* dv_gen_slot(LightGenerator* g, int idx) {
    if (!g || !g->slots || g->num_slots < 1) return NULL;
    if (idx < 0) idx = 0;
    if (idx >= g->num_slots) idx = g->num_slots - 1;
    return &g->slots[idx];
}

int dv_gen_state(LightGenerator* g) {
    return g ? g->state : -1;
}

/* `生成 值。`：把值拷进 yielded（dv_clone 深拷贝，防调用方槽位被复用后
   产出值跟着变），写入下一个恢复点。真正的 `ret void` 由 codegen 发。 */
void dv_gen_yield(LightGenerator* g, LightValue* val, int next_state) {
    if (!g) return;
    dv_free(&g->yielded);
    if (val) dv_clone(&g->yielded, val);
    else dv_null(&g->yielded);
    g->state = next_state;
}

void dv_gen_finish(LightGenerator* g) {
    if (!g) return;
    g->state = -1;
}

/* 把生成器包成 LightValue（type=24，str 字段存 LightGenerator*）。
   注意：不接管所有权——dv_clone 对 type=24 是浅拷贝（共享指针），
   dv_free 对 type=24 是 no-op，故本批不做释放。 */
void dv_gen_make(LightValue* result, LightGenerator* g) {
    if (!result) return;
    dv_null(result);
    if (!g) return;
    result->type = LV_TYPE_GENERATOR;
    result->str = (char*)g;
    result->i64 = 0;
    result->f64 = 0.0;
    result->boolean = 0;
    result->list_size = 0; result->list_capacity = 0; result->list_data = NULL;
}

int dv_is_generator(LightValue* v) {
    return (v && v->type == LV_TYPE_GENERATOR && v->str) ? 1 : 0;
}

/* 推进一步：调用状态机一次。返回 1 = 产出了一个值（可从 dv_gen_value 取），
   0 = 生成器结束。已结束时重复调用恒返回 0（幂等，防消费者多取一次）。 */
int dv_gen_resume(LightValue* genval) {
    if (!dv_is_generator(genval)) return 0;
    LightGenerator* g = (LightGenerator*)genval->str;
    if (g->state < 0) return 0;
    g->func(g);
    return (g->state < 0) ? 0 : 1;
}

void dv_gen_value(LightValue* result, LightValue* genval) {
    if (!result) return;
    dv_null(result);
    if (!dv_is_generator(genval)) return;
    LightGenerator* g = (LightGenerator*)genval->str;
    dv_clone(result, &g->yielded);
}

/* ================================================================
 * T4c: 文件系统句柄链配套 —— 路径 dirname/basename/abspath + 递归建目录
 *
 * 语义对齐 stdlib/builtins.py 对应函数（转译腿 _light_builtin.XXX 的 Python os 层）：
 *   dv_path_dirname  = os.path.dirname （posixpath.split 的 head）
 *   dv_path_basename = os.path.basename（posixpath.split 的 tail）
 *   dv_abspath       = os.path.abspath （相对路径基于 cwd 拼接 + normpath 规范化）
 *   dv_makedirs      = os.makedirs(path, exist_ok=True)（逐级建父目录，已存在不算错）
 * 本段位于非 TLS 区域末尾；TLS 段（T7 所属）在其下方，勿动。
 * ================================================================ */

static int dv_mkdir_one(const char* path) {
    if (!path || !*path) return -1;
#ifdef _WIN32
    WCHAR* w = dv_path_to_wide(path);
    if (!w) return -1;
    int rc = _wmkdir(w);
    free(w);
    return rc;
#else
    return mkdir(path, 0755);
#endif
}

void dv_path_dirname(LightValue* result, LightValue* path) {
    if (!result) return;
    dv_null(result);
    path = dv_deref(path);
    if (!path || path->type != 3 || !path->str) { dv_str(result, ""); return; }
    const char* s = path->str;
    const char* last = NULL;
    for (const char* p = s; *p; p++) {
        if (*p == '/') last = p;
    }
    size_t head_len = (last == NULL) ? 0 : (size_t)(last - s) + 1;
    int all_slash = 1;
    for (size_t i = 0; i < head_len; i++) {
        if (s[i] != '/') { all_slash = 0; break; }
    }
    if (head_len > 0 && !all_slash) {
        while (head_len > 0 && s[head_len - 1] == '/') head_len--;
    }
    char* out = dv_tmp_alloc(head_len + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (!out) { dv_str(result, ""); return; }
    memcpy(out, s, head_len);
    out[head_len] = '\0';
    result->type = 3;
    result->i64 = 0; result->f64 = 0.0; result->boolean = 0;
    result->list_size = 0; result->list_capacity = 0; result->list_data = NULL;
    result->str = out;
}

void dv_path_basename(LightValue* result, LightValue* path) {
    if (!result) return;
    dv_null(result);
    path = dv_deref(path);
    if (!path || path->type != 3 || !path->str) { dv_str(result, ""); return; }
    const char* s = path->str;
    const char* last = NULL;
    for (const char* p = s; *p; p++) {
        if (*p == '/') last = p;
    }
    dv_str(result, (last == NULL) ? s : (last + 1));
}

/* 路径规范化：折叠 '.'、'..' 与重复分隔符（os.path.normpath 主要语义）。
 * 输入分隔符 '/' 与 '\\' 均接受（Windows）；输出统一用 '/'。 */
static void dv_normpath(char* out, size_t outsz, const char* s) {
    if (!out || outsz == 0) return;
    char tmp[16384];
    size_t tl = 0;
    for (const char* p = s; *p && tl + 1 < sizeof(tmp); p++) {
        char c = (*p == '\\') ? '/' : *p;
        tmp[tl++] = c;
    }
    tmp[tl] = '\0';
    char drive[4] = {0};
    const char* body = tmp;
    if (tl >= 2 && tmp[1] == ':' &&
        ((tmp[0] >= 'A' && tmp[0] <= 'Z') || (tmp[0] >= 'a' && tmp[0] <= 'z'))) {
        drive[0] = tmp[0]; drive[1] = ':'; drive[2] = '\0';
        body = tmp + 2;
    }
    /* 是否绝对路径：以盘符前缀之后的 body 是否以 '/' 开头为准（修复
     * Windows 盘符绝对路径 'G:/x' 被误判为相对、盘符后分隔符丢失的问题）。 */
    int is_abs = (body[0] == '/');
    char* segs[8192];
    int n = 0;
    char* tok = strtok(body, "/");
    while (tok && n < 8192) {
        if (strcmp(tok, ".") == 0) { tok = strtok(NULL, "/"); continue; }
        if (strcmp(tok, "..") == 0) {
            if (n > 0 && strcmp(segs[n - 1], "..") != 0) { n--; }
            else if (!is_abs && !(drive[0])) { segs[n++] = tok; }
            tok = strtok(NULL, "/");
            continue;
        }
        segs[n++] = tok;
        tok = strtok(NULL, "/");
    }
    size_t o = 0;
    if (drive[0] && o + 2 < outsz) { out[o++] = drive[0]; out[o++] = ':'; }
    if (is_abs && o + 1 < outsz) out[o++] = '/';
    for (int i = 0; i < n && o < outsz; i++) {
        size_t l = strlen(segs[i]);
        if (o + l + 1 >= outsz) break;
        if (i > 0 && !(o > 0 && out[o - 1] == '/')) out[o++] = '/';
        memcpy(out + o, segs[i], l);
        o += l;
    }
    if (o == 0 && !drive[0]) { out[0] = '.'; o = 1; }
    out[o] = '\0';
}

void dv_abspath(LightValue* result, LightValue* path) {
    if (!result) return;
    dv_null(result);
    path = dv_deref(path);
    if (!path || path->type != 3 || !path->str) { dv_str(result, ""); return; }
    const char* s = path->str;
    int is_abs = 0;
#ifdef _WIN32
    if (s[0] == '/' || s[0] == '\\' ||
        (((s[0] >= 'A' && s[0] <= 'Z') || (s[0] >= 'a' && s[0] <= 'z')) && s[1] == ':')) {
        is_abs = 1;
    }
#else
    if (s[0] == '/') is_abs = 1;
#endif
    char joined[16384];
    const char* src = s;
    if (!is_abs) {
#ifdef _WIN32
        char cwd[MAX_PATH];
        if (_getcwd(cwd, sizeof(cwd)) == NULL) { dv_str(result, s); return; }
        size_t cl = strlen(cwd);
        if (cl > 0 && cwd[cl - 1] != '/' && cwd[cl - 1] != '\\') {
            snprintf(joined, sizeof(joined), "%s\\%s", cwd, s);
        } else {
            snprintf(joined, sizeof(joined), "%s%s", cwd, s);
        }
#else
        char cwd[4096];
        if (getcwd(cwd, sizeof(cwd)) == NULL) { dv_str(result, s); return; }
        size_t cl = strlen(cwd);
        if (cl > 0 && cwd[cl - 1] != '/') {
            snprintf(joined, sizeof(joined), "%s/%s", cwd, s);
        } else {
            snprintf(joined, sizeof(joined), "%s%s", cwd, s);
        }
#endif
        src = joined;
    }
    char norm[16384];
    dv_normpath(norm, sizeof(norm), src);
    dv_str(result, norm);
}

int dv_makedirs(const char* path) {
    if (!path || !*path) return -1;
    char* copy = dv_strdup(path);
    if (!copy) return -1;
    int rc = 0;
    size_t start = 1;
    if (copy[0] && copy[1] == ':') {
        start = 2; /* Windows 盘符 "X:" 不参与逐级 */
        /* 跳过盘符根分隔符：否则首个截断段是 "X:"，_wstat("X:") 失败会把整次创建判死 */
        if (copy[2] == '/' || copy[2] == '\\') start = 3;
    }
    for (char* p = copy + start; *p; p++) {
        if (*p == '/' || *p == '\\') {
            char saved = *p;
            *p = '\0';
            if (*copy != '\0' && dv_mkdir_one(copy) != 0 && dv_is_dir(copy) != 1) {
                rc = -1; *p = saved; break;
            }
            *p = saved;
        }
    }
    if (rc == 0 && *copy != '\0') {
        if (dv_mkdir_one(copy) != 0 && dv_is_dir(copy) != 1) rc = -1;
    }
    dv_buf_free_raw(copy);   /* R161-B：copy 来自 dv_strdup（带 header） */
    return rc;
}

/* ================================================================
 * R147-A：文件系统 16 段地板原语（TRUNK，本轮唯一 src/ 写者）
 *
 * 背景：R145-C 把 16 段（stat 时间族/二进制族/环境枚举/真实路径/
 * 路径比较/筛选目录列表/比较文件信息/按时间筛选目录）下架登记 R146，
 * 根因是原生腿缺地板原语而 src 腿 builtin_map + builtins.py 已有
 * （真实路径:1295 / 文件状态:1300 / 环境枚举:1353 / 读二进制文件:1506 /
 * 写入二进制文件:1496）——R131 漏登的文件系统族部分。本轮补 5 个 C 绑定，
 * 使 stdlib/文件系统.light 的 `_light_builtin.X` 模块点转发在原生腿可编。
 *
 * 两腿对齐基准（.light 门面两腿同源，语义以 src 腿 builtins.py 为准）：
 *   - 文件状态：dict 键名 = Python os.stat_result 字段（st_size/…），
 *     使 .light 的 `状态.st_mtime` 属性访问两腿同形（src=Python 属性，
 *     native=dict 键，L-203 的 dv_property_get 已打通 type7 分支）。
 *   - 读二进制文件：bytes = 整数列表（0-255），与 dv_random_bytes /
 *     dv_decode_str 的既有「原生腿无 bytes 类型」口径一致。
 *   - 写入二进制文件：接受整数列表或字符串；自动建父目录（对齐
 *     builtins.py:1496 的 makedirs 语义）。
 *   - 环境枚举：[[名, 值], ...]（对齐 os.environ.items()）。
 * ================================================================ */

/* stat() → dict（键名对齐 os.stat_result；取不到返回 null，对齐
 * builtins.py:文件状态 的 None 语义，供 .light 的 是空 守卫分支接住）。 */
void dv_file_stat(LightValue* result, LightValue* path) {
    if (!result) return;
    dv_null(result);
    if (!path) return;
    path = dv_deref(path);
    if (path->type != 3 || !path->str) return;
    struct stat st;
    if (stat(path->str, &st) != 0) return;   /* 不存在/无权限 → null */
    dv_dict_new(result);
    LightValue k, v;
#define DV_STAT_SET_INT(KEY, VAL) \
    do { \
        dv_str(&k, KEY); dv_int(&v, (int64_t)(VAL)); \
        dv_dict_set(result, result, &k, &v); \
        dv_free(&k); dv_free(&v); \
    } while (0)
#define DV_STAT_SET_FLOAT(KEY, VAL) \
    do { \
        dv_str(&k, KEY); dv_float(&v, (double)(VAL)); \
        dv_dict_set(result, result, &k, &v); \
        dv_free(&k); dv_free(&v); \
    } while (0)
#define DV_STAT_SET_STR(KEY, VAL) \
    do { \
        dv_str(&k, KEY); dv_str(&v, (VAL)); \
        dv_dict_set(result, result, &k, &v); \
        dv_free(&k); dv_free(&v); \
    } while (0)
    DV_STAT_SET_INT("st_size", st.st_size);
    DV_STAT_SET_FLOAT("st_mtime", (double)st.st_mtime);
    DV_STAT_SET_FLOAT("st_atime", (double)st.st_atime);
    DV_STAT_SET_FLOAT("st_ctime", (double)st.st_ctime);
    DV_STAT_SET_INT("st_mode", st.st_mode);
    DV_STAT_SET_INT("st_ino", st.st_ino);
    DV_STAT_SET_INT("st_nlink", st.st_nlink);
    DV_STAT_SET_INT("st_uid", st.st_uid);
    DV_STAT_SET_INT("st_gid", st.st_gid);
    DV_STAT_SET_INT("st_dev", st.st_dev);
    /* POSIX：pwd/grp 解析属主/属组名（对齐 文件系统.py:获取文件所有者）；
       Windows/缺失条目解析为空串，由 .light 退回字符串化 uid/gid。 */
    {
        char _uname_buf[256]; _uname_buf[0] = '\0';
        char _gname_buf[256]; _gname_buf[0] = '\0';
#ifndef _WIN32
        struct passwd* _pw = getpwuid(st.st_uid);
        if (_pw && _pw->pw_name) snprintf(_uname_buf, sizeof(_uname_buf), "%s", _pw->pw_name);
        struct group* _gr = getgrgid(st.st_gid);
        if (_gr && _gr->gr_name) snprintf(_gname_buf, sizeof(_gname_buf), "%s", _gr->gr_name);
#endif
        DV_STAT_SET_STR("st_user", _uname_buf);
        DV_STAT_SET_STR("st_group", _gname_buf);
    }
#undef DV_STAT_SET_STR
#undef DV_STAT_SET_INT
#undef DV_STAT_SET_FLOAT
}

/* R149-A：文件系统平台原语第一批（对齐 stdlib/文件系统.py 参考语义）。
 * 覆盖：是否可执行(access) / 设置权限(chmod) / 创建符号链接(symlink) /
 * 读取符号链接(readlink) / 磁盘族(statvfs)。
 * Windows 边界：symlink / readlink / statvfs 在 Windows 无等价或语义不同，
 * 按 #ifdef 分支返回 false / null，属已登记边界（登记 R150）。 */

/* 是否可执行：os.access(path, X_OK)。
 * POSIX：access(p, X_OK)；Windows 无执行位概念，退化为 _access(p, 0)（存在性），
 * 与 CPython os.access 在 Windows 上的实际行为一致（已知边界，如实登记）。 */
void dv_fs_access(LightValue* result, LightValue* path, int64_t mode) {
    if (!result) return;
    dv_null(result);
    if (!path) return;
    path = dv_deref(path);
    if (path->type != 3 || !path->str) return;
#ifdef _WIN32
    int r = _access(path->str, 0);
#else
    int r = access(path->str, (int)mode);
#endif
    dv_bool(result, r == 0 ? 1 : 0);
}

/* 设置权限：os.chmod(path, mode)。成功 true；不存在/无权限 → false。 */
void dv_fs_chmod(LightValue* result, LightValue* path, int64_t mode) {
    if (!result) return;
    dv_null(result);
    if (!path) return;
    path = dv_deref(path);
    if (path->type != 3 || !path->str) return;
#ifdef _WIN32
    int r = _chmod(path->str, (int)mode);
#else
    int r = chmod(path->str, (mode_t)mode);
#endif
    dv_bool(result, r == 0 ? 1 : 0);
}

/* 创建符号链接：os.symlink(target, linkpath)。成功 true / 失败 false。
 * Windows 无 POSIX symlink 等价（需 CreateSymbolicLinkW + 特权）→ false（登记边界）。 */
void dv_fs_symlink(LightValue* result, LightValue* target, LightValue* linkpath) {
    if (!result) return;
    dv_null(result);
    if (!target || !linkpath) return;
    target = dv_deref(target);
    linkpath = dv_deref(linkpath);
    if (target->type != 3 || !target->str) return;
    if (linkpath->type != 3 || !linkpath->str) return;
#ifdef _WIN32
    dv_bool(result, 0);
#else
    dv_bool(result, symlink(target->str, linkpath->str) == 0 ? 1 : 0);
#endif
}

/* 读取符号链接：os.readlink(path) → 目标字符串；非链接/失败 → null。
 * Windows 无等价（需 DeviceIoControl 解析 reparse point）→ null（登记边界）。 */
void dv_fs_readlink(LightValue* result, LightValue* path) {
    if (!result) return;
    dv_null(result);
    if (!path) return;
    path = dv_deref(path);
    if (path->type != 3 || !path->str) return;
#ifndef _WIN32
    char buf[4096];
    ssize_t n = readlink(path->str, buf, sizeof(buf) - 1);
    if (n < 0) return;
    buf[n] = '\0';
    dv_str(result, buf);
#endif
}

/* 磁盘用量：statvfs → dict（总数/可用/已用/剩余，单位字节；使用情况 = 已用占比 %）。
 * 一次 C 调用覆盖 磁盘总空间/磁盘可用空间/磁盘已用空间/磁盘使用情况/获取磁盘使用情况 五段。
 * Windows 无 statvfs（需 GetDiskFreeSpaceEx）→ null（登记边界）。 */
void dv_fs_statvfs(LightValue* result, LightValue* path) {
    if (!result) return;
    dv_null(result);
    if (!path) return;
    path = dv_deref(path);
    if (path->type != 3 || !path->str) return;
    int64_t total = 0, avail = 0, used = 0;
#ifdef _WIN32
    /* Windows：GetDiskFreeSpaceExA（同 shutil.disk_usage 在 Windows 上的底层调用）。
       used = 总数 - 总空闲（对齐 POSIX 侧 (f_blocks-f_bfree)*frsize 的口径）。 */
    ULARGE_INTEGER free_avail, total_bytes, total_free;
    if (!GetDiskFreeSpaceExA(path->str, &free_avail, &total_bytes, &total_free)) return;
    total = (int64_t)total_bytes.QuadPart;
    avail = (int64_t)free_avail.QuadPart;
    used = total - (int64_t)total_free.QuadPart;
#else
    struct statvfs vfs;
    if (statvfs(path->str, &vfs) != 0) return;
    int64_t free_b = (int64_t)vfs.f_bfree * (int64_t)vfs.f_frsize;
    total = (int64_t)vfs.f_blocks * (int64_t)vfs.f_frsize;
    avail = (int64_t)vfs.f_bavail * (int64_t)vfs.f_frsize;
    used = total - free_b;
#endif
    dv_dict_new(result);
    LightValue k, v;
#define DV_VFS_SET(KEY, VAL) \
    do { \
        dv_str(&k, KEY); dv_int(&v, (int64_t)(VAL)); \
        dv_dict_set(result, result, &k, &v); \
        dv_free(&k); dv_free(&v); \
    } while (0)
    /* 键名与取值严格对齐 stdlib/文件系统.py 的 shutil.disk_usage 口径：
         总空间 = f_blocks*frsize；已用空间 = (f_blocks-f_bfree)*frsize；
         可用空间 = f_bavail*frsize（非 root 可用，同 shutil.disk_usage().free）；
         使用率 = 已用/总*100。 */
    DV_VFS_SET("总空间", total);
    DV_VFS_SET("已用空间", used);
    DV_VFS_SET("可用空间", avail);
    if (total > 0) {
        dv_str(&k, "使用率");
        dv_float(&v, (double)used * 100.0 / (double)total);
        dv_dict_set(result, result, &k, &v);
        dv_free(&k); dv_free(&v);
    }
#undef DV_VFS_SET
}

/* ---------------------------------------------------------------------------
 * R150-A：文件建议锁（对齐 stdlib/文件系统.py 的 文件锁定/文件解锁 口径）
 *
 * 语义（与 .py 逐条对齐，测试即判据）：
 *   - 文件锁定(路径, 共享)：不存在的文件**会被自动创建**（O_CREAT）并返回真；
 *   - 同一路径重复锁定：复用已登记的 fd（不重复 open，避免句柄泄漏）；
 *   - 文件解锁(路径)：未登记过 → 返回假；解锁成功 → 关 fd、撤登记、返回真（**幂等第二次为假**）。
 *
 * 锁表是进程内 static（runtime 无线程，无需加锁保护）。
 * POSIX：flock(LOCK_EX|LOCK_NB / LOCK_SH|LOCK_NB)，解锁 LOCK_UN；
 * Windows：LockFileEx(LOCKFILE_EXCLUSIVE_LOCK|LOCKFILE_FAIL_IMMEDIATELY)，解锁 UnlockFileEx。
 * ------------------------------------------------------------------------- */
#define DV_LOCK_MAX 64
#define DV_LOCK_PATH_MAX 1024

typedef struct {
    char path[DV_LOCK_PATH_MAX];
    int fd;
} DvLockEnt;

static DvLockEnt g_dv_locks[DV_LOCK_MAX];
static int g_dv_lock_n = 0;

#ifdef _WIN32
#define _dv_lock_close(fd) _close(fd)
#else
#define _dv_lock_close(fd) close(fd)
#endif

/* 返回 -1 表示未登记 */
static int _dv_lock_find(const char* path) {
    int i;
    for (i = 0; i < g_dv_lock_n; i++) {
        if (strcmp(g_dv_locks[i].path, path) == 0) return i;
    }
    return -1;
}

/* 打开（不存在则创建）并返回 fd；失败返回 -1 */
static int _dv_lock_open(const char* path) {
#ifdef _WIN32
    return _open(path, _O_RDWR | _O_CREAT, 0666);
#else
    return open(path, O_RDWR | O_CREAT, 0666);
#endif
}

/* 文件锁定(路径, 共享) → bool */
void dv_fs_lock(LightValue* result, LightValue* path, int64_t share) {
    if (!result) return;
    dv_null(result);
    if (!path) return;
    path = dv_deref(path);
    if (path->type != 3 || !path->str) return;

    /* 幂等：本进程已持有该路径的锁 → 直接成功，不再加一次。
       理由（实测）：Windows msvcrt 对「同一 fd 的同一字节区间」重复 locking 会失败，
       若按「重开 fd 再锁」实现，Windows 上重复锁定就会返回假 —— 两腿必须同一口径，
       故统一取「已持有即成功」这条最有意义的语义。 */
    if (_dv_lock_find(path->str) >= 0) { dv_bool(result, 1); return; }

    int fd = _dv_lock_open(path->str);
    if (fd < 0) { dv_bool(result, 0); return; }

    int ok = 0;
#ifdef _WIN32
    HANDLE h = (HANDLE)_get_osfhandle(fd);
    OVERLAPPED ov;
    memset(&ov, 0, sizeof(ov));
    DWORD flags = LOCKFILE_FAIL_IMMEDIATELY;
    if (!share) flags |= LOCKFILE_EXCLUSIVE_LOCK;
    if (h != INVALID_HANDLE_VALUE && LockFileEx(h, flags, 0, 1, 0, &ov)) ok = 1;
#else
    int op = share ? (LOCK_SH | LOCK_NB) : (LOCK_EX | LOCK_NB);
    if (flock(fd, op) == 0) ok = 1;
#endif

    if (!ok) {
        _dv_lock_close(fd);            /* 本次刚开的，锁失败就别留句柄 */
        dv_bool(result, 0);
        return;
    }

    if (g_dv_lock_n >= DV_LOCK_MAX) {
        /* 表满：先解锁再关 fd，回滚以免留下「加了锁但查不到」的幽灵状态 */
#ifdef _WIN32
        {
            HANDLE rh = (HANDLE)_get_osfhandle(fd);
            OVERLAPPED rov;
            memset(&rov, 0, sizeof(rov));
            if (rh != INVALID_HANDLE_VALUE) UnlockFileEx(rh, 0, 1, 0, &rov);
        }
#else
        flock(fd, LOCK_UN);
#endif
        _dv_lock_close(fd);
        dv_bool(result, 0);
        return;
    }
    strncpy(g_dv_locks[g_dv_lock_n].path, path->str, DV_LOCK_PATH_MAX - 1);
    g_dv_locks[g_dv_lock_n].path[DV_LOCK_PATH_MAX - 1] = '\0';
    g_dv_locks[g_dv_lock_n].fd = fd;
    g_dv_lock_n++;
    dv_bool(result, 1);
}

/* 文件解锁(路径) → bool（未登记返回假，天然支持「重复解锁为假」） */
void dv_fs_unlock(LightValue* result, LightValue* path) {
    if (!result) return;
    dv_null(result);
    if (!path) return;
    path = dv_deref(path);
    if (path->type != 3 || !path->str) return;

    int idx = _dv_lock_find(path->str);
    if (idx < 0) { dv_bool(result, 0); return; }   /* 未锁定 / 已解过 */

    int fd = g_dv_locks[idx].fd;
#ifdef _WIN32
    HANDLE h = (HANDLE)_get_osfhandle(fd);
    OVERLAPPED ov;
    memset(&ov, 0, sizeof(ov));
    if (h != INVALID_HANDLE_VALUE) UnlockFileEx(h, 0, 1, 0, &ov);
#else
    flock(fd, LOCK_UN);
#endif
    _dv_lock_close(fd);

    /* 尾部元素补位，保持表紧凑 */
    int last = g_dv_lock_n - 1;
    if (idx != last) g_dv_locks[idx] = g_dv_locks[last];
    g_dv_lock_n--;
    dv_bool(result, 1);
}

/* ---------------------------------------------------------------------------
 * R151-C：设置文件所有者（对齐 stdlib/文件系统.py:708 设置文件所有者）
 *
 * 语义（与 .py 逐条对齐，测试即判据）：
 *   - Windows：抛 NotImplementedError("Windows 不支持 chown 操作")；
 *   - POSIX：chown(path, uid, gid)；uid/gid 传 -1 表示不修改该 ID
 *     （透传 POSIX chown(2) 的 -1 语义）；失败抛 IOException。
 *
 * 本函数是 C 线配套 D 线原语 dv_fs_chown（D 线未就绪且该原语极小独立、
 * 不在 D1/D2/D3 批次内，由 C 线一并落地以闭合 native 腿双语义复验）。
 * ------------------------------------------------------------------------- */
void dv_fs_chown(LightValue* result, LightValue* path, int64_t uid, int64_t gid) {
    if (!result) return;
    dv_null(result);
    if (!path) return;
    path = dv_deref(path);
    if (path->type != 3 || !path->str) return;

#ifdef _WIN32
    {
        LightValue exc;
        dv_create_exception_with_cause(&exc, "NotImplementedError",
            "Windows 不支持 chown 操作", NULL);
        dv_throw_exception(&exc);
        return; /* dv_throw_exception 是 longjmp，不到达 */
    }
#else
    if (chown(path->str, (uid_t)uid, (gid_t)gid) != 0) {
        char buf[256];
        snprintf(buf, sizeof(buf), "chown('%s') 失败: %s", path->str, strerror(errno));
        LightValue exc;
        dv_create_exception_with_cause(&exc, "IOException", buf, NULL);
        dv_throw_exception(&exc);
        return;
    }
#endif
}

/* ================================================================
 * R151-D1：线程原语 + 目录监控（轮询）
 *
 * 对齐 stdlib/文件系统.py 的 _目录监控器 / 目录监控 / 停止目录监控 / 停止所有监控。
 *
 * 平台封装：POSIX → pthread_create / pthread_join；
 *           Windows → _beginthreadex / WaitForSingleObject。
 * 进程内句柄表 g_dv_threads（本 runtime 无锁——登记「协同式停止」边界）。
 *
 * 目录监控（轮询模式，与 .py 逐条对齐）：
 *   - 快照 = 目录下**递归**匹配 模式（fnmatch 语义，匹配文件名）的文件 → {全路径: mtime}；
 *   - 每 轮询间隔 秒重取快照，diff 出 创建 / 删除 / 修改 三类事件；
 *   - 每事件回调 回调函数('创建'|'修改'|'删除', 全路径)。
 *
 * ⚠️ 已登记边界（本批次不消）：
 *   1) 回调在**监控线程内**执行。runtime 异常机制用**全局** jmp_buf（非 thread-local），
 *      回调抛异常若无人接就会 exit(1)。故此处每回调用局部 try 级兜底吞掉异常
 *      （与 .py 的 `except Exception: pass` 同口径），**不向主线程传播**。
 *   2) dv_thread_stop 对普通段是**协同式**：置停止标志后由段自行配合（监控循环轮询该标志），
 *      不能强杀正在跑的 C 函数。
 *   3) 通配匹配是 fnmatch 最小子集（* ? [seq]/[!seq]），**大小写敏感**
 *      （Python fnmatch 在 Windows 上大小写不敏感，差异已登记）。
 * ================================================================ */

#ifdef _WIN32
#include <process.h>
#endif

#define DV_THREAD_MAX 64
#define DV_WATCH_PATH_MAX 1024
#define DV_WATCH_PAT_MAX 256
#define DV_WATCH_ID_MAX 64
#define DV_WATCH_SNAP_MAX 1024

typedef struct {
    char path[DV_WATCH_PATH_MAX];
    double mtime;
} DvWatchEnt;

typedef struct {
    int used;
    int is_watch;
#ifdef _WIN32
    HANDLE tid;
#else
    pthread_t tid;
#endif
    volatile int stop_flag;
    /* 通用线程（dv_thread_spawn） */
    LightValue fn;
    LightValue args;   /* 列表：元素即实参 */
    LightValue ret;
    int has_ret;
    /* 目录监控 */
    char watch_path[DV_WATCH_PATH_MAX];
    char watch_pattern[DV_WATCH_PAT_MAX];
    double interval;
    LightValue cb;
    char id[DV_WATCH_ID_MAX];
} DvThreadEnt;

static DvThreadEnt g_dv_threads[DV_THREAD_MAX];
static int g_dv_watch_seq = 0;

/* fnmatch 最小子集：* ? [seq]（[!..]/[^..] 取反）。大小写敏感（见文件头登记）。 */
static int dv_glob_match_impl(const char* p, const char* s) {
    for (; *p; p++, s++) {
        if (*p == '*') {
            while (*(p + 1) == '*') p++;
            if (!*(p + 1)) return 1;
            for (; *s; s++) {
                if (dv_glob_match_impl(p + 1, s)) return 1;
            }
            return dv_glob_match_impl(p + 1, s);
        } else if (*p == '?') {
            if (!*s) return 0;
        } else if (*p == '[') {
            const char* q = p + 1;
            int neg = 0;
            char c = *s;
            int matched = 0;
            if (*q == '!' || *q == '^') { neg = 1; q++; }
            if (!c) return 0;
            while (*q && *q != ']') {
                if (q[1] == '-' && q[2] && q[2] != ']') {
                    if (c >= q[0] && c <= q[2]) matched = 1;
                    q += 3;
                } else {
                    if (c == *q) matched = 1;
                    q++;
                }
            }
            if (*q == ']') p = q;
            if (matched == neg) return 0;
        } else {
            if (*p != *s) return 0;
        }
    }
    return *s == '\0';
}

static double dv_watch_mtime(const char* full) {
#ifdef _WIN32
    struct _stat st;
    if (_stat(full, &st) == 0) return (double)st.st_mtime;
#else
    struct stat st;
    if (stat(full, &st) == 0) return (double)st.st_mtime;
#endif
    return 0.0;
}

/* 递归收集 dir 下匹配 pattern 的文件全路径（去尾分隔符由调用方保证）。 */
static int dv_watch_collect(const char* dir, const char* pattern,
                            DvWatchEnt* out, int n, int cap) {
#ifdef _WIN32
    char search[DV_WATCH_PATH_MAX + 8];
    WIN32_FIND_DATAA fd;
    HANDLE h;
    snprintf(search, sizeof(search), "%s\\*", dir);
    h = FindFirstFileA(search, &fd);
    if (h == INVALID_HANDLE_VALUE) return n;
    do {
        char full[DV_WATCH_PATH_MAX];
        if (strcmp(fd.cFileName, ".") == 0 || strcmp(fd.cFileName, "..") == 0) continue;
        snprintf(full, sizeof(full), "%s\\%s", dir, fd.cFileName);
        if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) {
            n = dv_watch_collect(full, pattern, out, n, cap);
        } else if (n < cap && dv_glob_match_impl(pattern, fd.cFileName)) {
            strncpy(out[n].path, full, DV_WATCH_PATH_MAX - 1);
            out[n].path[DV_WATCH_PATH_MAX - 1] = '\0';
            out[n].mtime = dv_watch_mtime(full);
            n++;
        }
    } while (FindNextFileA(h, &fd));
    FindClose(h);
#else
    DIR* d = opendir(dir);
    struct dirent* e;
    if (!d) return n;
    while ((e = readdir(d)) != NULL) {
        char full[DV_WATCH_PATH_MAX];
        struct stat st;
        if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0) continue;
        snprintf(full, sizeof(full), "%s/%s", dir, e->d_name);
        if (stat(full, &st) == 0 && S_ISDIR(st.st_mode)) {
            n = dv_watch_collect(full, pattern, out, n, cap);
        } else if (n < cap && dv_glob_match_impl(pattern, e->d_name)) {
            strncpy(out[n].path, full, DV_WATCH_PATH_MAX - 1);
            out[n].path[DV_WATCH_PATH_MAX - 1] = '\0';
            out[n].mtime = dv_watch_mtime(full);
            n++;
        }
    }
    closedir(d);
#endif
    return n;
}

static int dv_snap_find(DvWatchEnt* arr, int n, const char* path) {
    int i;
    for (i = 0; i < n; i++) {
        if (strcmp(arr[i].path, path) == 0) return i;
    }
    return -1;
}

/* 触发一次回调：局部 try 级兜底，回调抛异常被吞（.py `except: pass` 同口径）。 */
static void dv_watch_fire(DvThreadEnt* e, const char* kind, const char* path) {
    LightValue arr[2];
    LightValue res;
    int saved_level = __dv_try_level;
    int saved_stack = __dv_call_stack_size;
    volatile int threw = 0;
    dv_str(&arr[0], kind);
    dv_str(&arr[1], path);
    dv_null(&res);
    if (__dv_try_level + 1 < MAX_TRY_DEPTH) {
        int lvl;
        __dv_try_level++;
        lvl = __dv_try_level;
        __dv_try_saved_stack_size[lvl] = __dv_call_stack_size;
        if (setjmp(__dv_jmp_bufs[lvl]) != 0) {
            threw = 1;
            __dv_try_level = saved_level;
            __dv_call_stack_size = saved_stack;
        }
    }
    if (!threw) {
        dv_call_value(&res, &e->cb, arr, 2);
        __dv_try_level = saved_level;
    }
    dv_free(&res);
    dv_free(&arr[0]);
    dv_free(&arr[1]);
}

/* 监控线程主体：初始快照 + 轮询 diff。 */
static void dv_watch_loop(DvThreadEnt* e) {
    DvWatchEnt* prev = (DvWatchEnt*)malloc(sizeof(DvWatchEnt) * DV_WATCH_SNAP_MAX);
    DvWatchEnt* cur = (DvWatchEnt*)malloc(sizeof(DvWatchEnt) * DV_WATCH_SNAP_MAX);
    int prev_n;
    if (!prev || !cur) { free(prev); free(cur); return; }
    prev_n = dv_watch_collect(e->watch_path, e->watch_pattern, prev, 0, DV_WATCH_SNAP_MAX);
    while (!e->stop_flag) {
        int cur_n, i, j;
        DvWatchEnt* t;
        dv_platform_sleep((int)(e->interval * 1000.0 + 0.5));
        if (e->stop_flag) break;
        cur_n = dv_watch_collect(e->watch_path, e->watch_pattern, cur, 0, DV_WATCH_SNAP_MAX);
        for (i = 0; i < cur_n; i++) {
            j = dv_snap_find(prev, prev_n, cur[i].path);
            if (j < 0) dv_watch_fire(e, "创建", cur[i].path);
            else if (prev[j].mtime != cur[i].mtime) dv_watch_fire(e, "修改", cur[i].path);
        }
        for (j = 0; j < prev_n; j++) {
            if (dv_snap_find(cur, cur_n, prev[j].path) < 0) dv_watch_fire(e, "删除", prev[j].path);
        }
        t = prev; prev = cur; cur = t;
        prev_n = cur_n;
    }
    free(prev);
    free(cur);
}

#ifdef _WIN32
static unsigned __stdcall dv_thread_entry(void* arg) {
#else
static void* dv_thread_entry(void* arg) {
#endif
    DvThreadEnt* e = &g_dv_threads[(int)(intptr_t)arg];
    if (e->is_watch) {
        dv_watch_loop(e);
    } else {
        int n = (e->args.type == 4) ? e->args.list_size : 0;
        LightValue* arr = NULL;
        LightValue res;
        int saved_level = __dv_try_level;
        volatile int threw = 0;
        if (n > 0) {
            int i;
            arr = (LightValue*)malloc(sizeof(LightValue) * (size_t)n);
            for (i = 0; i < n; i++) {
                LightValue* el = e->args.list_data ? e->args.list_data[i] : NULL;
                if (el) arr[i] = *el;
                else dv_null(&arr[i]);
            }
        }
        dv_null(&res);
        if (__dv_try_level + 1 < MAX_TRY_DEPTH) {
            int lvl;
            __dv_try_level++;
            lvl = __dv_try_level;
            __dv_try_saved_stack_size[lvl] = __dv_call_stack_size;
            if (setjmp(__dv_jmp_bufs[lvl]) != 0) {
                threw = 1;
                __dv_try_level = saved_level;
                __dv_call_stack_size = __dv_try_saved_stack_size[lvl];
            }
        }
        if (!threw) {
            dv_call_value(&res, &e->fn, arr, n);
            __dv_try_level = saved_level;
        }
        e->ret = res;
        e->has_ret = 1;
        free(arr);
    }
#ifdef _WIN32
    return 0;
#else
    return NULL;
#endif
}

static int dv_thread_alloc_slot(void) {
    int i;
    for (i = 0; i < DV_THREAD_MAX; i++) {
        if (!g_dv_threads[i].used) return i;
    }
    return -1;
}

/* 通用线程：dv_thread_spawn(结果, 段函数值, 实参列表) → 句柄(int)；失败 -1。
 * 线程体在独立线程里 dv_call_value(fn, args...)，返回值由 dv_thread_join 取。 */
void dv_thread_spawn(LightValue* result, LightValue* fn, LightValue* args_list) {
    int idx;
    DvThreadEnt* e;
    if (!result) return;
    dv_null(result);
    if (!fn) { dv_int(result, -1); return; }
    fn = dv_deref(fn);
    if (fn->type != LV_TYPE_FUNCTION) { dv_int(result, -1); return; }
    idx = dv_thread_alloc_slot();
    if (idx < 0) { dv_int(result, -1); return; }
    e = &g_dv_threads[idx];
    memset(e, 0, sizeof(*e));
    e->used = 1;
    e->is_watch = 0;
    e->fn = *fn;
    dv_null(&e->args);
    if (args_list) {
        LightValue* a = dv_deref(args_list);
        if (a && a->type == 4) dv_clone(&e->args, a);
    }
    dv_null(&e->ret);
    e->has_ret = 0;
#ifdef _WIN32
    e->tid = (HANDLE)_beginthreadex(NULL, 0, dv_thread_entry, (void*)(intptr_t)idx, 0, NULL);
    if (!e->tid) { e->used = 0; dv_int(result, -1); return; }
#else
    if (pthread_create(&e->tid, NULL, dv_thread_entry, (void*)(intptr_t)idx) != 0) {
        e->used = 0; dv_int(result, -1); return;
    }
#endif
    dv_int(result, idx);
}

/* 回收句柄：等线程结束，返回段返回值（监控线程返回空）。 */
void dv_thread_join(LightValue* result, int64_t handle) {
    DvThreadEnt* e;
    if (!result) return;
    dv_null(result);
    if (handle < 0 || handle >= DV_THREAD_MAX) return;
    e = &g_dv_threads[handle];
    if (!e->used) return;
    e->stop_flag = 1;
#ifdef _WIN32
    WaitForSingleObject(e->tid, INFINITE);
    CloseHandle(e->tid);
#else
    pthread_join(e->tid, NULL);
#endif
    if (e->has_ret) dv_clone(result, &e->ret);
    dv_free(&e->ret);
    dv_free(&e->args);
    e->used = 0;
}

/* 协同式停止：置停止标志。监控循环会轮询；普通段需自行配合（边界已登记）。 */
void dv_thread_stop(LightValue* result, int64_t handle) {
    DvThreadEnt* e;
    if (!result) return;
    dv_null(result);
    if (handle < 0 || handle >= DV_THREAD_MAX) { dv_bool(result, 0); return; }
    e = &g_dv_threads[handle];
    if (!e->used) { dv_bool(result, 0); return; }
    e->stop_flag = 1;
    dv_bool(result, 1);
}

/* 目录监控(目录路径, 回调函数, 模式='*', 轮询间隔=1.0) → 监控器 ID 字符串。
 * 起不来（表满 / 目录不可用 / 回调非函数值）返回空串。 */
void dv_fs_watch_start(LightValue* result, LightValue* dir, LightValue* cb,
                       LightValue* pattern, double interval) {
    int idx;
    DvThreadEnt* e;
    const char* pat = "*";
    size_t dl;
    if (!result) return;
    dv_null(result);
    if (!dir || !cb) { dv_str(result, ""); return; }
    dir = dv_deref(dir);
    cb = dv_deref(cb);
    if (dir->type != 3 || !dir->str || cb->type != LV_TYPE_FUNCTION) { dv_str(result, ""); return; }
    idx = dv_thread_alloc_slot();
    if (idx < 0) { dv_str(result, ""); return; }
    e = &g_dv_threads[idx];
    memset(e, 0, sizeof(*e));
    e->used = 1;
    e->is_watch = 1;
    strncpy(e->watch_path, dir->str, DV_WATCH_PATH_MAX - 1);
    e->watch_path[DV_WATCH_PATH_MAX - 1] = '\0';
    dl = strlen(e->watch_path);
    while (dl > 1 && (e->watch_path[dl - 1] == '/' || e->watch_path[dl - 1] == '\\')) {
        e->watch_path[--dl] = '\0';
    }
    if (pattern) {
        LightValue* pv = dv_deref(pattern);
        if (pv && pv->type == 3 && pv->str && pv->str[0]) pat = pv->str;
    }
    strncpy(e->watch_pattern, pat, DV_WATCH_PAT_MAX - 1);
    e->watch_pattern[DV_WATCH_PAT_MAX - 1] = '\0';
    e->interval = (interval < 0.1) ? 0.1 : interval;   /* .py: max(轮询间隔, 0.1) */
    e->cb = *cb;
    g_dv_watch_seq++;
    snprintf(e->id, DV_WATCH_ID_MAX, "watch_%d", g_dv_watch_seq);
#ifdef _WIN32
    e->tid = (HANDLE)_beginthreadex(NULL, 0, dv_thread_entry, (void*)(intptr_t)idx, 0, NULL);
    if (!e->tid) { e->used = 0; dv_str(result, ""); return; }
#else
    if (pthread_create(&e->tid, NULL, dv_thread_entry, (void*)(intptr_t)idx) != 0) {
        e->used = 0; dv_str(result, ""); return;
    }
#endif
    dv_str(result, e->id);
}

/* 停止目录监控(监控器ID) → bool（未知 ID 返回假）。 */
void dv_fs_watch_stop(LightValue* result, LightValue* id) {
    int i;
    if (!result) return;
    dv_null(result);
    if (!id) { dv_bool(result, 0); return; }
    id = dv_deref(id);
    if (id->type != 3 || !id->str) { dv_bool(result, 0); return; }
    for (i = 0; i < DV_THREAD_MAX; i++) {
        DvThreadEnt* e = &g_dv_threads[i];
        if (e->used && e->is_watch && strcmp(e->id, id->str) == 0) {
            e->stop_flag = 1;
#ifdef _WIN32
            WaitForSingleObject(e->tid, INFINITE);
            CloseHandle(e->tid);
#else
            pthread_join(e->tid, NULL);
#endif
            e->used = 0;
            dv_bool(result, 1);
            return;
        }
    }
    dv_bool(result, 0);
}

/* 停止所有监控() → int（被停止的监控器数量）。 */
void dv_fs_watch_stop_all(LightValue* result) {
    int i;
    int cnt = 0;
    if (!result) return;
    dv_null(result);
    for (i = 0; i < DV_THREAD_MAX; i++) {
        DvThreadEnt* e = &g_dv_threads[i];
        if (e->used && e->is_watch) {
            e->stop_flag = 1;
#ifdef _WIN32
            WaitForSingleObject(e->tid, INFINITE);
            CloseHandle(e->tid);
#else
            pthread_join(e->tid, NULL);
#endif
            e->used = 0;
            cnt++;
        }
    }
    dv_int(result, cnt);
}

/* ================================================================
 * R151-D2：归档/解压（store 模式 zip + 未压缩 tar）
 *
 * 对齐 stdlib/文件系统.py 的 归档 / 解压 参考语义。
 * 禁新增第三方依赖：zip 走 store 模式（无压缩），tar 走 ustar 未压缩。
 * 格式名：zip / tar / gztar / bztar / xztar（后三者仅 zip/tar 落地，
 * 压缩后缀由 .py 层 gzip/bzip2/xz 处理，C 层只做打包）。
 * ================================================================ */

/* ---------- tar 工具（ustar 未压缩，512 字节块） ---------- */
#define TAR_BLOCK 512
#define TAR_HEADER 512

struct tar_header {
    char name[100];
    char mode[8];
    char uid[8];
    char gid[8];
    char size[12];
    char mtime[12];
    char checksum[8];
    char typeflag;
    char linkname[100];
    char magic[6];
    char version[2];
    char uname[32];
    char gname[32];
    char devmajor[8];
    char devminor[8];
    char prefix[155];
    char padding[12];
};

static void dv_tar_set_octal(char* dst, size_t dst_len, uint64_t val) {
    char buf[32];
    snprintf(buf, sizeof(buf), "%0*lo ", (int)dst_len - 1, (unsigned long)val);
    strncpy(dst, buf, dst_len);
}

static uint64_t dv_tar_parse_octal(const char* s, size_t n) {
    uint64_t v = 0;
    size_t i;
    for (i = 0; i < n && s[i] && s[i] != ' ' && s[i] != '\0'; i++) {
        if (s[i] >= '0' && s[i] <= '7') {
            v = v * 8 + (uint64_t)(s[i] - '0');
        } else {
            break;
        }
    }
    return v;
}

static int dv_tar_checksum(const struct tar_header* h) {
    const unsigned char* p = (const unsigned char*)h;
    int sum = 0;
    size_t i;
    for (i = 0; i < sizeof(struct tar_header); i++) {
        sum += (int)p[i];
    }
    return sum;
}

static void dv_tar_fill_header(struct tar_header* h, const char* name,
                               uint64_t size, char typeflag) {
    memset(h, 0, sizeof(struct tar_header));
    strncpy(h->name, name, 99);
    h->name[99] = '\0';
    dv_tar_set_octal(h->mode, 8, 0644);
    dv_tar_set_octal(h->uid, 8, 0);
    dv_tar_set_octal(h->gid, 8, 0);
    dv_tar_set_octal(h->size, 12, size);
    dv_tar_set_octal(h->mtime, 12, (uint64_t)time(NULL));
    memset(h->checksum, ' ', 8);
    h->typeflag = typeflag;
    strncpy(h->magic, "ustar", 6);
    h->magic[5] = '\0';
    strncpy(h->version, "00", 2);
    int cs = dv_tar_checksum(h);
    dv_tar_set_octal(h->checksum, 8, (uint64_t)cs);
}

/* 递归打包 dir 到 tar 文件 fp。 */
/* 前向声明：dv_mkdir_p 定义于本文件更靠后（zip/tar 解压之后），
   但 dv_tar_extract_file / dv_zip_extract_file 在前面就用到它；
   ISO C99 不允许隐式声明，必须前置声明，否则 FreeBSD/clang 报
   “conflicting types for 'dv_mkdir_p'” 整条 clang 腿全崩。 */
static void dv_mkdir_p(const char* path);
static int dv_tar_pack_recursive(FILE* fp, const char* dir, const char* base) {
    char path[DV_WATCH_PATH_MAX];
    size_t base_len = strlen(base);
#ifdef _WIN32
    char search[DV_WATCH_PATH_MAX + 8];
    WIN32_FIND_DATAA fd;
    HANDLE h;
    snprintf(search, sizeof(search), "%s\\*", dir);
    h = FindFirstFileA(search, &fd);
    if (h == INVALID_HANDLE_VALUE) return 0;
    do {
        if (strcmp(fd.cFileName, ".") == 0 || strcmp(fd.cFileName, "..") == 0) continue;
        snprintf(path, sizeof(path), "%s\\%s", dir, fd.cFileName);
        char entry_name[DV_WATCH_PATH_MAX];
        if (base_len > 0 && base[base_len - 1] == '/') {
            snprintf(entry_name, sizeof(entry_name), "%s%s", base, fd.cFileName);
        } else if (base_len > 0) {
            snprintf(entry_name, sizeof(entry_name), "%s/%s", base, fd.cFileName);
        } else {
            snprintf(entry_name, sizeof(entry_name), "%s", fd.cFileName);
        }
        if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) {
            struct tar_header h;
            size_t en_len = strlen(entry_name);
            if (en_len + 1 < sizeof(entry_name)) {
                entry_name[en_len] = '/';
                entry_name[en_len + 1] = '\0';
            }
            dv_tar_fill_header(&h, entry_name, 0, '5');
            fwrite(&h, 1, TAR_HEADER, fp);
            dv_tar_pack_recursive(fp, path, entry_name);
        } else {
            struct _stat st;
            if (_stat(path, &st) != 0) continue;
            struct tar_header h;
            dv_tar_fill_header(&h, entry_name, (uint64_t)st.st_size, '0');
            fwrite(&h, 1, TAR_HEADER, fp);
            FILE* inf = fopen(path, "rb");
            if (inf) {
                char buf[65536];
                size_t n;
                uint64_t remaining = (uint64_t)st.st_size;
                while (remaining > 0) {
                    n = remaining > sizeof(buf) ? sizeof(buf) : remaining;
                    size_t got = fread(buf, 1, n, inf);
                    if (got == 0) break;
                    fwrite(buf, 1, got, fp);
                    remaining -= (uint64_t)got;
                }
                fclose(inf);
                /* 512 字节填充 */
                size_t pad = (int)st.st_size % TAR_BLOCK;
                if (pad > 0) {
                    char zero[512] = {0};
                    fwrite(zero, 1, TAR_BLOCK - pad, fp);
                }
            }
        }
    } while (FindNextFileA(h, &fd));
    FindClose(h);
#else
    DIR* d = opendir(dir);
    struct dirent* e;
    if (!d) return 0;
    while ((e = readdir(d)) != NULL) {
        if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0) continue;
        snprintf(path, sizeof(path), "%s/%s", dir, e->d_name);
        char entry_name[DV_WATCH_PATH_MAX];
        if (base_len > 0 && base[base_len - 1] == '/') {
            snprintf(entry_name, sizeof(entry_name), "%s%s", base, e->d_name);
        } else if (base_len > 0) {
            snprintf(entry_name, sizeof(entry_name), "%s/%s", base, e->d_name);
        } else {
            snprintf(entry_name, sizeof(entry_name), "%s", e->d_name);
        }
        struct stat st;
        if (stat(path, &st) != 0) continue;
        if (S_ISDIR(st.st_mode)) {
            struct tar_header h;
            size_t en_len = strlen(entry_name);
            if (en_len + 1 < sizeof(entry_name)) {
                entry_name[en_len] = '/';
                entry_name[en_len + 1] = '\0';
            }
            dv_tar_fill_header(&h, entry_name, 0, '5');
            fwrite(&h, 1, TAR_HEADER, fp);
            dv_tar_pack_recursive(fp, path, entry_name);
        } else {
            struct tar_header h;
            dv_tar_fill_header(&h, entry_name, (uint64_t)st.st_size, '0');
            fwrite(&h, 1, TAR_HEADER, fp);
            FILE* inf = fopen(path, "rb");
            if (inf) {
                char buf[65536];
                size_t n;
                uint64_t remaining = (uint64_t)st.st_size;
                while (remaining > 0) {
                    n = remaining > sizeof(buf) ? sizeof(buf) : remaining;
                    size_t got = fread(buf, 1, n, inf);
                    if (got == 0) break;
                    fwrite(buf, 1, got, fp);
                    remaining -= (uint64_t)got;
                }
                fclose(inf);
                size_t pad = (int)st.st_size % TAR_BLOCK;
                if (pad > 0) {
                    char zero[512] = {0};
                    fwrite(zero, 1, TAR_BLOCK - pad, fp);
                }
            }
        }
    }
    closedir(d);
#endif
}

/* 解压 tar：逐块读 header，写文件。 */
static int dv_tar_extract_file(const char* tar_path, const char* out_dir) {
    FILE* inf = fopen(tar_path, "rb");
    if (!inf) return 0;
    char out_base[DV_WATCH_PATH_MAX];
    snprintf(out_base, sizeof(out_base), "%s/", out_dir);
    size_t out_base_len = strlen(out_base);

    while (1) {
        struct tar_header h;
        if (fread(&h, 1, TAR_HEADER, inf) != TAR_HEADER) break;
        if (h.name[0] == '\0') break;  /* 结束块 */
        int cs = dv_tar_checksum(&h);
        /* 临时恢复 checksum 字段再验算 */
        char saved_cs[8];
        memcpy(saved_cs, h.checksum, 8);
        memset(h.checksum, ' ', 8);
        int cs2 = dv_tar_checksum(&h);
        memcpy(h.checksum, saved_cs, 8);
        if (cs != cs2) break;  /* 校验和不对，停止 */

        uint64_t size = dv_tar_parse_octal(h.size, 12);
        char full_path[DV_WATCH_PATH_MAX];
        if (h.name[0] == '/') {
            /* 绝对路径，去掉前导 / */
            snprintf(full_path, sizeof(full_path), "%s%s", out_base, h.name + 1);
        } else {
            snprintf(full_path, sizeof(full_path), "%s%s", out_base, h.name);
        }
        /* 规范化：去掉 .. 越界 */
        if (strstr(full_path, "..")) {
            fseek(inf, (long)((size + TAR_BLOCK - 1) / TAR_BLOCK * TAR_BLOCK), SEEK_CUR);
            continue;
        }
        if (h.typeflag == '5') {
            /* 目录 */
            dv_mkdir_p(full_path);
        } else {
            /* 文件：建父目录 */
            char parent[DV_WATCH_PATH_MAX];
            const char* last_slash = strrchr(full_path, '/');
            if (last_slash) {
                size_t plen = (size_t)(last_slash - full_path);
                if (plen < sizeof(parent) - 1) {
                    memcpy(parent, full_path, plen);
                    parent[plen] = '\0';
                    dv_mkdir_p(parent);
                }
            }
            FILE* outf = fopen(full_path, "wb");
            if (outf) {
                uint64_t remaining = size;
                char buf[65536];
                while (remaining > 0) {
                    size_t to_read = remaining > sizeof(buf) ? sizeof(buf) : remaining;
                    size_t got = fread(buf, 1, to_read, inf);
                    if (got == 0) break;
                    fwrite(buf, 1, got, outf);
                    remaining -= (uint64_t)got;
                }
                fclose(outf);
            } else {
                fseek(inf, (long)((size + TAR_BLOCK - 1) / TAR_BLOCK * TAR_BLOCK), SEEK_CUR);
            }
            /* 跳过填充 */
            size_t pad = size % TAR_BLOCK;
            if (pad > 0) fseek(inf, (long)(TAR_BLOCK - pad), SEEK_CUR);
        }
    }
    fclose(inf);
    return 1;
}

/* ---------- zip store 工具 ---------- */
#define ZIP_LOCAL_SIG 0x04034b50u
#define ZIP_CENTRAL_SIG 0x02014b50u
#define ZIP_END_SIG 0x06054b50u

struct zip_local_header {
    uint32_t signature;
    uint16_t version_needed;
    uint16_t flags;
    uint16_t compression;
    uint16_t mod_time;
    uint16_t mod_date;
    uint32_t crc32;
    uint32_t compressed_size;
    uint32_t uncompressed_size;
    uint16_t name_len;
    uint16_t extra_len;
};

struct zip_central_header {
    uint32_t signature;
    uint16_t version_made;
    uint16_t version_needed;
    uint16_t flags;
    uint16_t compression;
    uint16_t mod_time;
    uint16_t mod_date;
    uint32_t crc32;
    uint32_t compressed_size;
    uint32_t uncompressed_size;
    uint16_t name_len;
    uint16_t extra_len;
    uint16_t comment_len;
    uint16_t disk_start;
    uint16_t internal_attr;
    uint32_t external_attr;
    uint32_t offset;
};

struct zip_end_record {
    uint32_t signature;
    uint16_t disk_num;
    uint16_t central_disk;
    uint16_t disk_entries;
    uint16_t total_entries;
    uint32_t central_size;
    uint32_t central_offset;
    uint16_t comment_len;
};

static uint32_t dv_zip_dos_time(time_t t) {
    struct tm* tm = localtime(&t);
    if (!tm) return 0;
    uint16_t mod_time = (uint16_t)((tm->tm_hour << 11) | (tm->tm_min << 5) | (tm->tm_sec / 2));
    uint16_t mod_date = (uint16_t)(((tm->tm_year - 80) << 9) | ((tm->tm_mon + 1) << 5) | tm->tm_mday);
    return ((uint32_t)mod_date << 16) | (uint32_t)mod_time;
}

static uint32_t dv_crc32(const unsigned char* buf, size_t len) {
    static uint32_t table[256];
    static int inited = 0;
    if (!inited) {
        inited = 1;
        uint32_t i, j;
        for (i = 0; i < 256; i++) {
            uint32_t c = i;
            for (j = 0; j < 8; j++) {
                c = (c & 1) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
            }
            table[i] = c;
        }
    }
    uint32_t crc = 0xFFFFFFFFu;
    size_t i;
    for (i = 0; i < len; i++) {
        crc = table[(crc ^ buf[i]) & 0xFF] ^ (crc >> 8);
    }
    return crc ^ 0xFFFFFFFFu;
}

/* 递归打包 dir 到 zip 文件 fp，返回已写入的 central dir 条目数。 */
static int dv_zip_pack_recursive(FILE* fp, const char* dir, const char* base,
                                 struct zip_central_header* cent, int cent_idx, int cent_cap) {
    char path[DV_WATCH_PATH_MAX];
#ifdef _WIN32
    char search[DV_WATCH_PATH_MAX + 8];
    WIN32_FIND_DATAA fd;
    HANDLE h;
    snprintf(search, sizeof(search), "%s\\*", dir);
    h = FindFirstFileA(search, &fd);
    if (h == INVALID_HANDLE_VALUE) return cent_idx;
    do {
        if (strcmp(fd.cFileName, ".") == 0 || strcmp(fd.cFileName, "..") == 0) continue;
        snprintf(path, sizeof(path), "%s\\%s", dir, fd.cFileName);
        char entry_name[DV_WATCH_PATH_MAX];
        if (base[0] == '\0') {
            snprintf(entry_name, sizeof(entry_name), "%s", fd.cFileName);
        } else {
            snprintf(entry_name, sizeof(entry_name), "%s/%s", base, fd.cFileName);
        }
        if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) {
            size_t en_len = strlen(entry_name);
            if (en_len + 1 < sizeof(entry_name)) {
                entry_name[en_len] = '/';
                entry_name[en_len + 1] = '\0';
            }
            cent_idx = dv_zip_pack_recursive(fp, path, entry_name, cent, cent_idx, cent_cap);
        } else {
            struct _stat st;
            if (_stat(path, &st) != 0) continue;
            FILE* inf = fopen(path, "rb");
            if (!inf) continue;
            long data_start = ftell(fp);
            struct zip_local_header lh;
            memset(&lh, 0, sizeof(lh));
            lh.signature = ZIP_LOCAL_SIG;
            lh.compression = 0;  /* store */
            lh.mod_time = (uint16_t)(dv_zip_dos_time(st.st_mtime) & 0xFFFF);
            lh.mod_date = (uint16_t)(dv_zip_dos_time(st.st_mtime) >> 16);
            size_t en_len = strlen(entry_name);
            lh.name_len = (uint16_t)en_len;
            fwrite(&lh, 1, sizeof(lh), fp);
            fwrite(entry_name, 1, en_len, fp);
            /* 读文件算 CRC32 */
            unsigned char buf[65536];
            uint32_t crc = 0;
            uint64_t remaining = (uint64_t)st.st_size;
            uint64_t total_read = 0;
            while (remaining > 0) {
                size_t to_read = remaining > sizeof(buf) ? sizeof(buf) : remaining;
                size_t got = fread(buf, 1, to_read, inf);
                if (got == 0) break;
                crc = dv_crc32(buf, got) ^ crc;
                fwrite(buf, 1, got, fp);
                remaining -= (uint64_t)got;
                total_read += (uint64_t)got;
            }
            fclose(inf);
            long data_end = ftell(fp);
            /* 回填 local header */
            long cur = ftell(fp);
            fseek(fp, data_start, SEEK_SET);
            lh.crc32 = crc;
            lh.compressed_size = (uint32_t)total_read;
            lh.uncompressed_size = (uint32_t)st.st_size;
            fwrite(&lh, 1, sizeof(lh), fp);
            fseek(fp, cur, SEEK_SET);
            /* central dir entry */
            if (cent_idx < cent_cap) {
                struct zip_central_header* ch = &cent[cent_idx];
                memset(ch, 0, sizeof(*ch));
                ch->signature = ZIP_CENTRAL_SIG;
                ch->compression = 0;
                ch->mod_time = lh.mod_time;
                ch->mod_date = lh.mod_date;
                ch->crc32 = crc;
                ch->compressed_size = (uint32_t)total_read;
                ch->uncompressed_size = (uint32_t)st.st_size;
                ch->name_len = (uint16_t)en_len;
                ch->offset = (uint32_t)data_start;
                cent_idx++;
            }
        }
    } while (FindNextFileA(h, &fd));
    FindClose(h);
#else
    DIR* d = opendir(dir);
    struct dirent* e;
    if (!d) return cent_idx;
    while ((e = readdir(d)) != NULL) {
        if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0) continue;
        snprintf(path, sizeof(path), "%s/%s", dir, e->d_name);
        char entry_name[DV_WATCH_PATH_MAX];
        if (base[0] == '\0') {
            snprintf(entry_name, sizeof(entry_name), "%s", e->d_name);
        } else {
            snprintf(entry_name, sizeof(entry_name), "%s/%s", base, e->d_name);
        }
        struct stat st;
        if (stat(path, &st) != 0) continue;
        if (S_ISDIR(st.st_mode)) {
            size_t en_len = strlen(entry_name);
            if (en_len + 1 < sizeof(entry_name)) {
                entry_name[en_len] = '/';
                entry_name[en_len + 1] = '\0';
            }
            cent_idx = dv_zip_pack_recursive(fp, path, entry_name, cent, cent_idx, cent_cap);
        } else {
            FILE* inf = fopen(path, "rb");
            if (!inf) continue;
            long data_start = ftell(fp);
            struct zip_local_header lh;
            memset(&lh, 0, sizeof(lh));
            lh.signature = ZIP_LOCAL_SIG;
            lh.compression = 0;
            lh.mod_time = (uint16_t)(dv_zip_dos_time(st.st_mtime) & 0xFFFF);
            lh.mod_date = (uint16_t)(dv_zip_dos_time(st.st_mtime) >> 16);
            size_t en_len = strlen(entry_name);
            lh.name_len = (uint16_t)en_len;
            fwrite(&lh, 1, sizeof(lh), fp);
            fwrite(entry_name, 1, en_len, fp);
            unsigned char buf[65536];
            uint32_t crc = 0;
            uint64_t remaining = (uint64_t)st.st_size;
            uint64_t total_read = 0;
            while (remaining > 0) {
                size_t to_read = remaining > sizeof(buf) ? sizeof(buf) : remaining;
                size_t got = fread(buf, 1, to_read, inf);
                if (got == 0) break;
                crc = dv_crc32(buf, got) ^ crc;
                fwrite(buf, 1, got, fp);
                remaining -= (uint64_t)got;
                total_read += (uint64_t)got;
            }
            fclose(inf);
            long cur = ftell(fp);
            fseek(fp, data_start, SEEK_SET);
            lh.crc32 = crc;
            lh.compressed_size = (uint32_t)total_read;
            lh.uncompressed_size = (uint32_t)st.st_size;
            fwrite(&lh, 1, sizeof(lh), fp);
            fseek(fp, cur, SEEK_SET);
            if (cent_idx < cent_cap) {
                struct zip_central_header* ch = &cent[cent_idx];
                memset(ch, 0, sizeof(*ch));
                ch->signature = ZIP_CENTRAL_SIG;
                ch->compression = 0;
                ch->mod_time = lh.mod_time;
                ch->mod_date = lh.mod_date;
                ch->crc32 = crc;
                ch->compressed_size = (uint32_t)total_read;
                ch->uncompressed_size = (uint32_t)st.st_size;
                ch->name_len = (uint16_t)en_len;
                ch->offset = (uint32_t)data_start;
                cent_idx++;
            }
        }
    }
    closedir(d);
#endif
    return cent_idx;
}

/* 解压 zip store 模式。 */
static int dv_zip_extract_file(const char* zip_path, const char* out_dir) {
    FILE* inf = fopen(zip_path, "rb");
    if (!inf) return 0;
    char out_base[DV_WATCH_PATH_MAX];
    snprintf(out_base, sizeof(out_base), "%s/", out_dir);

    while (1) {
        long pos = ftell(inf);
        struct zip_local_header lh;
        if (fread(&lh, 1, sizeof(lh), inf) != sizeof(lh)) break;
        if (lh.signature != ZIP_LOCAL_SIG) break;
        if (lh.compression != 0) {
            /* 非 store 模式，跳过 */
            fseek(inf, pos, SEEK_SET);
            /* 找下一个 local header */
            int found = 0;
            unsigned char buf[4096];
            size_t n = fread(buf, 1, sizeof(buf), inf);
            size_t i;
            for (i = 0; i + 3 < n; i++) {
                if (buf[i] == 0x50 && buf[i+1] == 0x4b && buf[i+2] == 0x03 && buf[i+3] == 0x04) {
                    fseek(inf, pos + (long)(sizeof(lh) + i), SEEK_SET);
                    found = 1;
                    break;
                }
            }
            if (!found) break;
            continue;
        }
        char* name = (char*)malloc(lh.name_len + 1);
        if (!name) break;
        if (fread(name, 1, lh.name_len, inf) != lh.name_len) {
            free(name);
            break;
        }
        name[lh.name_len] = '\0';
        fseek(inf, lh.extra_len, SEEK_CUR);  /* 跳过 extra */

        char full_path[DV_WATCH_PATH_MAX];
        if (name[0] == '/') {
            snprintf(full_path, sizeof(full_path), "%s%s", out_base, name + 1);
        } else {
            snprintf(full_path, sizeof(full_path), "%s%s", out_base, name);
        }
        free(name);
        if (strstr(full_path, "..")) {
            fseek(inf, pos + (long)sizeof(lh) + (long)lh.name_len + (long)lh.extra_len + (long)lh.compressed_size, SEEK_SET);
            continue;
        }
        /* 建父目录 */
        char* last_slash = strrchr(full_path, '/');
        if (last_slash) {
            *last_slash = '\0';
            dv_mkdir_p(full_path);
            *last_slash = '/';
        }
        FILE* outf = fopen(full_path, "wb");
        if (outf) {
            unsigned char buf[65536];
            uint32_t remaining = lh.compressed_size;
            while (remaining > 0) {
                uint32_t to_read = remaining > sizeof(buf) ? sizeof(buf) : remaining;
                size_t got = fread(buf, 1, to_read, inf);
                if (got == 0) break;
                fwrite(buf, 1, got, outf);
                remaining -= (uint32_t)got;
            }
            fclose(outf);
        } else {
            fseek(inf, lh.compressed_size, SEEK_CUR);
        }
    }
    fclose(inf);
    return 1;
}

/* 递归创建目录（mkdir -p）。 */
static void dv_mkdir_p(const char* path) {
    char tmp[DV_WATCH_PATH_MAX];
    size_t len = strlen(path);
    if (len >= sizeof(tmp) - 1) return;
    strcpy(tmp, path);
    size_t i;
    for (i = 0; i < len; i++) {
        if (tmp[i] == '/' || (tmp[i] == '\\' && i > 0)) {
            char saved = tmp[i];
            tmp[i] = '\0';
#ifdef _WIN32
            _mkdir(tmp);
#else
            mkdir(tmp, 0755);
#endif
            tmp[i] = saved;
        }
    }
#ifdef _WIN32
    _mkdir(path);
#else
    mkdir(path, 0755);
#endif
}

/* 归档：源路径 → 目标归档文件。格式：zip / tar。返回目标路径（空串=失败）。 */
void dv_archive_create(LightValue* result, LightValue* src, LightValue* dst, LightValue* fmt) {
    if (!result) return;
    dv_null(result);
    if (!src) { dv_str(result, ""); return; }
    src = dv_deref(src);
    if (src->type != 3 || !src->str) { dv_str(result, ""); return; }
    const char* src_path = src->str;
    const char* format = "zip";
    if (fmt) {
        fmt = dv_deref(fmt);
        if (fmt->type == 3 && fmt->str) format = fmt->str;
    }
    char dst_path[DV_WATCH_PATH_MAX];
    if (dst && dst->type == 3 && dst->str) {
        strncpy(dst_path, dst->str, sizeof(dst_path) - 1);
    } else {
        /* 自动生成目标路径：源路径 + 扩展名 */
        const char* ext = strcmp(format, "tar") == 0 ? ".tar" : ".zip";
        snprintf(dst_path, sizeof(dst_path), "%s%s", src_path, ext);
    }
    dst_path[sizeof(dst_path) - 1] = '\0';

    int ok = 0;
    if (strcmp(format, "tar") == 0) {
        FILE* fp = fopen(dst_path, "wb");
        if (fp) {
            dv_tar_pack_recursive(fp, src_path, "");
            /* 写两个结束块 */
            char zero[1024] = {0};
            fwrite(zero, 1, 1024, fp);
            fclose(fp);
            ok = 1;
        }
    } else if (strcmp(format, "zip") == 0) {
        FILE* fp = fopen(dst_path, "wb");
        if (fp) {
            struct zip_central_header* cent = (struct zip_central_header*)malloc(sizeof(struct zip_central_header) * 1024);
            if (cent) {
                int cent_idx = dv_zip_pack_recursive(fp, src_path, "", cent, 0, 1024);
                long central_start = ftell(fp);
                int i;
                for (i = 0; i < cent_idx; i++) {
                    fwrite(&cent[i], 1, sizeof(struct zip_central_header), fp);
                }
                long central_end = ftell(fp);
                struct zip_end_record er;
                memset(&er, 0, sizeof(er));
                er.signature = ZIP_END_SIG;
                er.total_entries = (uint16_t)cent_idx;
                er.central_size = (uint32_t)(central_end - central_start);
                er.central_offset = (uint32_t)central_start;
                fwrite(&er, 1, sizeof(er), fp);
                free(cent);
                ok = 1;
            }
            fclose(fp);
        }
    }
    if (ok) {
        dv_str(result, dst_path);
    } else {
        dv_str(result, "");
    }
}

/* 解压：归档文件 → 目标目录。格式：zip / tar。 */
void dv_archive_extract(LightValue* result, LightValue* archive, LightValue* dst, LightValue* fmt) {
    if (!result) return;
    dv_null(result);
    if (!archive) return;
    archive = dv_deref(archive);
    if (archive->type != 3 || !archive->str) return;
    const char* archive_path = archive->str;
    const char* format = NULL;
    if (fmt) {
        fmt = dv_deref(fmt);
        if (fmt->type == 3 && fmt->str) format = fmt->str;
    }
    char out_dir[DV_WATCH_PATH_MAX];
    if (dst && dst->type == 3 && dst->str) {
        strncpy(out_dir, dst->str, sizeof(out_dir) - 1);
    } else {
        /* 自动生成目标目录：归档路径去掉扩展名 */
        const char* last_dot = strrchr(archive_path, '.');
        if (last_dot) {
            size_t len = (size_t)(last_dot - archive_path);
            if (len < sizeof(out_dir) - 1) {
                memcpy(out_dir, archive_path, len);
                out_dir[len] = '\0';
            } else {
                strncpy(out_dir, archive_path, sizeof(out_dir) - 1);
            }
        } else {
            strncpy(out_dir, archive_path, sizeof(out_dir) - 1);
        }
    }
    out_dir[sizeof(out_dir) - 1] = '\0';

    /* 自动检测格式 */
    if (!format) {
        const char* dot = strrchr(archive_path, '.');
        if (dot) {
            if (strcmp(dot, ".zip") == 0) format = "zip";
            else if (strcmp(dot, ".tar") == 0) format = "tar";
            else if (strcmp(dot, ".tar.gz") == 0 || strcmp(dot, ".tgz") == 0) format = "gztar";
            else if (strcmp(dot, ".tar.bz2") == 0 || strcmp(dot, ".tbz2") == 0) format = "bztar";
            else if (strcmp(dot, ".tar.xz") == 0 || strcmp(dot, ".txz") == 0) format = "xztar";
        }
        if (!format) format = "zip";  /* 默认 */
    }

    if (strcmp(format, "tar") == 0) {
        dv_mkdir_p(out_dir);
        dv_tar_extract_file(archive_path, out_dir);
    } else if (strcmp(format, "zip") == 0) {
        dv_mkdir_p(out_dir);
        dv_zip_extract_file(archive_path, out_dir);
    } else {
        /* gztar/bztar/xztar：C 层只做 tar 打包，压缩由 .py 层处理。
         * 解压时 .py 层先解压缩再调 C 层 tar 解压。
         * 此处直接按 tar 处理（假设已解压）。 */
        dv_mkdir_p(out_dir);
        dv_tar_extract_file(archive_path, out_dir);
    }
}

/* ================================================================
 * R151-D3：统计族（均值/方差/标准差/中位数/求和/最小/最大）
 *
 * 对齐 stdlib/数学.py 的 中位数/方差/均值 等高阶函数。
 * 输入为 LightValue 列表（type=4），元素为 int/float。
 * 输出为 double（或 int 的 求和/最小/最大）。
 * ================================================================ */

/* 从 LightValue 提取 double（int 或 float 都行）。 */
static double dv_stat_to_double(LightValue* v) {
    v = dv_deref(v);
    if (v->type == 1) return (double)v->i64;
    if (v->type == 2) return v->f64;
    return 0.0;
}

/* 比较回调（用于 qsort）。 */
static int dv_stat_cmp_double(const void* a, const void* b) {
    double da = *(const double*)a;
    double db = *(const double*)b;
    if (da < db) return -1;
    if (da > db) return 1;
    return 0;
}

/* 求和。 */
void dv_stat_sum(LightValue* result, LightValue* list) {
    if (!result) return;
    dv_null(result);
    if (!list) { dv_int(result, 0); return; }
    list = dv_deref(list);
    if (list->type != 4) { dv_int(result, 0); return; }
    double s = 0.0;
    int64_t i;
    for (i = 0; i < list->list_size; i++) {
        LightValue* el = list->list_data[i];
        if (el) s += dv_stat_to_double(el);
    }
    dv_float(result, s);
}

/* 均值。 */
void dv_stat_mean(LightValue* result, LightValue* list) {
    if (!result) return;
    dv_null(result);
    if (!list) { dv_float(result, 0.0); return; }
    list = dv_deref(list);
    if (list->type != 4 || list->list_size == 0) { dv_float(result, 0.0); return; }
    double s = 0.0;
    int64_t i;
    for (i = 0; i < list->list_size; i++) {
        LightValue* el = list->list_data[i];
        if (el) s += dv_stat_to_double(el);
    }
    dv_float(result, s / (double)list->list_size);
}

/* 方差（样本方差，n-1 分母）。 */
void dv_stat_var(LightValue* result, LightValue* list) {
    if (!result) return;
    dv_null(result);
    if (!list) { dv_float(result, 0.0); return; }
    list = dv_deref(list);
    if (list->type != 4 || list->list_size < 2) { dv_float(result, 0.0); return; }
    double s = 0.0;
    int64_t i;
    for (i = 0; i < list->list_size; i++) {
        LightValue* el = list->list_data[i];
        if (el) s += dv_stat_to_double(el);
    }
    double mean = s / (double)list->list_size;
    double ss = 0.0;
    for (i = 0; i < list->list_size; i++) {
        LightValue* el = list->list_data[i];
        if (el) {
            double d = dv_stat_to_double(el) - mean;
            ss += d * d;
        }
    }
    dv_float(result, ss / (double)(list->list_size - 1));
}

/* 标准差（样本）。 */
void dv_stat_std(LightValue* result, LightValue* list) {
    if (!result) return;
    dv_null(result);
    if (!list) { dv_float(result, 0.0); return; }
    list = dv_deref(list);
    if (list->type != 4 || list->list_size < 2) { dv_float(result, 0.0); return; }
    double s = 0.0;
    int64_t i;
    for (i = 0; i < list->list_size; i++) {
        LightValue* el = list->list_data[i];
        if (el) s += dv_stat_to_double(el);
    }
    double mean = s / (double)list->list_size;
    double ss = 0.0;
    for (i = 0; i < list->list_size; i++) {
        LightValue* el = list->list_data[i];
        if (el) {
            double d = dv_stat_to_double(el) - mean;
            ss += d * d;
        }
    }
    dv_float(result, sqrt(ss / (double)(list->list_size - 1)));
}

/* 最小值。 */
void dv_stat_min(LightValue* result, LightValue* list) {
    if (!result) return;
    dv_null(result);
    if (!list) { dv_float(result, 0.0); return; }
    list = dv_deref(list);
    if (list->type != 4 || list->list_size == 0) { dv_float(result, 0.0); return; }
    double m = 0.0;
    int first = 1;
    int64_t i;
    for (i = 0; i < list->list_size; i++) {
        LightValue* el = list->list_data[i];
        if (el) {
            double v = dv_stat_to_double(el);
            if (first) { m = v; first = 0; }
            else if (v < m) m = v;
        }
    }
    dv_float(result, m);
}

/* 最大值。 */
void dv_stat_max(LightValue* result, LightValue* list) {
    if (!result) return;
    dv_null(result);
    if (!list) { dv_float(result, 0.0); return; }
    list = dv_deref(list);
    if (list->type != 4 || list->list_size == 0) { dv_float(result, 0.0); return; }
    double m = 0.0;
    int first = 1;
    int64_t i;
    for (i = 0; i < list->list_size; i++) {
        LightValue* el = list->list_data[i];
        if (el) {
            double v = dv_stat_to_double(el);
            if (first) { m = v; first = 0; }
            else if (v > m) m = v;
        }
    }
    dv_float(result, m);
}

/* 中位数。 */
void dv_stat_median(LightValue* result, LightValue* list) {
    if (!result) return;
    dv_null(result);
    if (!list) { dv_float(result, 0.0); return; }
    list = dv_deref(list);
    if (list->type != 4 || list->list_size == 0) { dv_float(result, 0.0); return; }
    double* arr = (double*)malloc(sizeof(double) * (size_t)list->list_size);
    if (!arr) { dv_float(result, 0.0); return; }
    int64_t i;
    int n = 0;
    for (i = 0; i < list->list_size; i++) {
        LightValue* el = list->list_data[i];
        if (el) arr[n++] = dv_stat_to_double(el);
    }
    if (n == 0) { free(arr); dv_float(result, 0.0); return; }
    qsort(arr, (size_t)n, sizeof(double), dv_stat_cmp_double);
    double med;
    if (n % 2 == 1) {
        med = arr[n / 2];
    } else {
        med = (arr[n / 2 - 1] + arr[n / 2]) / 2.0;
    }
    free(arr);
    dv_float(result, med);
}

/* ================================================================
 * R151-D3：XML 解析/生成（最小子集）
 *
 * 对齐 stdlib/JSON.py 的 JSON转XML/JSON转换XML 等函数。
 * 最小子集：只解析标签/文本/属性，不处理 DTD/CDATA/注释。
 * 输出为扁平字符串表示（简化 DOM）。
 * ================================================================ */

/* 简单 XML 解析：提取根标签名和文本内容。
 * 输入：XML 字符串
 * 输出：{标签名: 文本内容} 的简化表示（字符串）
 * 这是一个最小实现，仅用于支持 JSON转XML 等基本功能。 */
void dv_xml_parse(LightValue* result, LightValue* xml_str) {
    if (!result) return;
    dv_null(result);
    if (!xml_str) { dv_str(result, ""); return; }
    xml_str = dv_deref(xml_str);
    if (xml_str->type != 3 || !xml_str->str) { dv_str(result, ""); return; }
    const char* s = xml_str->str;
    /* 找第一个 < 标签 */
    const char* open = strchr(s, '<');
    if (!open) { dv_str(result, ""); return; }
    open++;
    /* 跳过可能的声明 <?...> */
    if (*open == '?') {
        const char* close = strchr(open, '?');
        if (!close) { dv_str(result, ""); return; }
        close++;
        open = strchr(close, '<');
        if (!open) { dv_str(result, ""); return; }
        open++;
    }
    /* 跳过可能的注释 <!--...--> */
    if (strncmp(open, "!--", 3) == 0) {
        const char* close = strstr(open, "-->");
        if (!close) { dv_str(result, ""); return; }
        close += 3;
        open = strchr(close, '<');
        if (!open) { dv_str(result, ""); return; }
        open++;
    }
    /* 提取标签名 */
    char tag[256] = {0};
    int ti = 0;
    const char* p = open;
    while (*p && *p != '>' && *p != ' ' && *p != '\t' && *p != '\n' && *p != '\r' && ti < 255) {
        if (*p == '/' || *p == '!' || *p == '?') { p++; continue; }
        tag[ti++] = *p++;
    }
    tag[ti] = '\0';
    /* 找文本内容（标签后到 </tag> 前） */
    const char* close_tag = strstr(p, ">");
    if (!close_tag) { dv_str(result, ""); return; }
    const char* text_start = close_tag + 1;
    char end_tag[256];
    snprintf(end_tag, sizeof(end_tag), "</%s>", tag);
    const char* text_end = strstr(text_start, end_tag);
    char text[1024] = {0};
    if (text_end) {
        size_t len = (size_t)(text_end - text_start);
        if (len > 1023) len = 1023;
        strncpy(text, text_start, len);
        text[len] = '\0';
    } else {
        /* 自闭合标签 */
        text[0] = '\0';
    }
    /* 返回 {标签:文本} 格式字符串 */
    char out[2048];
    snprintf(out, sizeof(out), "%s:%s", tag, text);
    dv_str(result, out);
}

/* 简单 XML 生成：从 {标签:文本} 格式生成 XML。 */
void dv_xml_emit(LightValue* result, LightValue* data) {
    if (!result) return;
    dv_null(result);
    if (!data) { dv_str(result, ""); return; }
    data = dv_deref(data);
    if (data->type != 3 || !data->str) { dv_str(result, ""); return; }
    const char* s = data->str;
    /* 格式：标签:文本 */
    const char* colon = strchr(s, ':');
    if (!colon) { dv_str(result, ""); return; }
    char tag[256] = {0};
    size_t tag_len = (size_t)(colon - s);
    if (tag_len > 255) tag_len = 255;
    strncpy(tag, s, tag_len);
    tag[tag_len] = '\0';
    const char* text = colon + 1;
    char out[2048];
    snprintf(out, sizeof(out), "<%s>%s</%s>", tag, text, tag);
    dv_str(result, out);
}

/* ================================================================
 * R151-D3 / R161-D（E-7 业主裁定选项乙）：高精度 Decimal（纯十进制算术）
 *
 * 对齐 stdlib/builtins.py 的 十进制加/减/乘/除/比较 语义。
 * R161-D 重写：引入 LV_TYPE_DECIMAL(=26)，内部用整数字符串算术，
 * 彻底替换 R151 的 atof→double→%.10f 降级实现——不再有二进制浮点截断
 * （0.1 + 0.2 == "0.3"，而非 "0.3000000000"）。
 *   - dv_decimal_add/sub/mul/div：纯十进制加减乘除
 *   - dv_decimal_compare：精确比较
 * 输出归一化（去尾零）；除法定长截断到 DV_DEC_DIGITS 位小数（四舍五入）。
 * ================================================================ */

#define DV_DEC_DIGITS 30    /* 除法结果最大小数位 */
#define DV_DEC_MAXDIG 200   /* 单值最大数字位数（防爆） */

/* 归一化十进制值：neg 符号 + scale 小数位数 + d 纯数字串（无小数点）。
 * 例：-123.450 → neg=1, scale=2, d="12345"；100.00 → neg=0, scale=0, d="100"。 */
typedef struct {
    int neg;
    int scale;
    char d[DV_DEC_MAXDIG + 1];
} DvDec;

/* 归一化：去小数尾随零并下调 scale；全零记 neg=0, d="0", scale=0。 */
static void dv_dec_norm(DvDec* x) {
    int n = (int)strlen(x->d);
    while (x->scale > 0 && n > 0 && x->d[n - 1] == '0') {
        x->d[--n] = 0;
        x->scale--;
    }
    if (n == 0) {
        x->d[0] = '0'; x->d[1] = 0;
        x->scale = 0; x->neg = 0;
        return;
    }
    /* 去整数前导零（保留一位 0） */
    int s = 0;
    while (x->d[s] == '0' && x->d[s + 1]) s++;
    if (s > 0) memmove(x->d, x->d + s, n - s + 1);
}

/* 解析十进制文本（可选符号 + 数字[.数字]）。失败按 0 处理。 */
static int dv_dec_parse(const char* s, DvDec* out) {
    out->neg = 0; out->scale = 0; out->d[0] = 0;
    if (!s) return -1;
    while (*s == ' ' || *s == '\t') s++;
    if (*s == '+' || *s == '-') { out->neg = (*s == '-'); s++; }
    int di = 0, seen_dot = 0, frac = 0;
    for (; *s; s++) {
        char c = *s;
        if (c == '.') { if (seen_dot) break; seen_dot = 1; continue; }
        if (c < '0' || c > '9') break;
        if (di < DV_DEC_MAXDIG) out->d[di++] = c;
        if (seen_dot) frac++;
    }
    out->d[di] = 0;
    out->scale = seen_dot ? frac : 0;
    dv_dec_norm(out);
    return 0;
}

/* 比较两个数字符串（无符号）：先去前导零，再按长度/字典比。
 * a<b→-1 a==b→0 a>b→1。 */
static int dv_dec_cmpstr(const char* a, const char* b) {
    while (a[0] == '0' && a[1]) a++;
    while (b[0] == '0' && b[1]) b++;
    int la = (int)strlen(a), lb = (int)strlen(b);
    if (la != lb) return la < lb ? -1 : 1;
    return strcmp(a, b);
}

/* 比较绝对值（忽略 neg）：补零对齐 scale 后逐位比。 */
static int dv_dec_cmp_abs(const DvDec* a, const DvDec* b) {
    char ba[DV_DEC_MAXDIG + 8], bb[DV_DEC_MAXDIG + 8];
    int k = a->scale > b->scale ? a->scale : b->scale;
    snprintf(ba, sizeof ba, "%s", a->d);
    snprintf(bb, sizeof bb, "%s", b->d);
    for (int i = 0; i < k - a->scale; i++) strcat(ba, "0");
    for (int i = 0; i < k - b->scale; i++) strcat(bb, "0");
    return dv_dec_cmpstr(ba, bb);
}

/* out = |a| + |b|（无符号加），结果 scale 对齐到 max。 */
static void dv_dec_add_abs(const DvDec* a, const DvDec* b, DvDec* out) {
    int k = a->scale > b->scale ? a->scale : b->scale;
    char sa[DV_DEC_MAXDIG + 8], sb[DV_DEC_MAXDIG + 8];
    snprintf(sa, sizeof sa, "%s", a->d);
    snprintf(sb, sizeof sb, "%s", b->d);
    for (int i = 0; i < k - a->scale; i++) strcat(sa, "0");
    for (int i = 0; i < k - b->scale; i++) strcat(sb, "0");
    int la = (int)strlen(sa), lb = (int)strlen(sb);
    int L = la > lb ? la : lb;
    char res[DV_DEC_MAXDIG + 16];
    int carry = 0, ri = 0;
    for (int i = 0; i < L; i++) {
        int da = i < la ? sa[la - 1 - i] - '0' : 0;
        int db = i < lb ? sb[lb - 1 - i] - '0' : 0;
        int s = da + db + carry;
        res[ri++] = (char)('0' + s % 10);
        carry = s / 10;
    }
    if (carry) res[ri++] = '1';
    for (int i = 0; i < ri / 2; i++) {
        char t = res[i]; res[i] = res[ri - 1 - i]; res[ri - 1 - i] = t;
    }
    res[ri] = 0;
    snprintf(out->d, sizeof out->d, "%s", res);
    out->scale = k; out->neg = 0;
    dv_dec_norm(out);
}

/* out = |a| - |b|（调用方须保证 |a|>=|b|）。 */
static void dv_dec_sub_abs(const DvDec* a, const DvDec* b, DvDec* out) {
    int k = a->scale > b->scale ? a->scale : b->scale;
    char sa[DV_DEC_MAXDIG + 8], sb[DV_DEC_MAXDIG + 8];
    snprintf(sa, sizeof sa, "%s", a->d);
    snprintf(sb, sizeof sb, "%s", b->d);
    for (int i = 0; i < k - a->scale; i++) strcat(sa, "0");
    for (int i = 0; i < k - b->scale; i++) strcat(sb, "0");
    int la = (int)strlen(sa), lb = (int)strlen(sb);
    int L = la > lb ? la : lb;
    char res[DV_DEC_MAXDIG + 16];
    int borrow = 0, ri = 0;
    for (int i = 0; i < L; i++) {
        int da = i < la ? sa[la - 1 - i] - '0' : 0;
        int db = i < lb ? sb[lb - 1 - i] - '0' : 0;
        int s = da - db - borrow;
        if (s < 0) { s += 10; borrow = 1; } else borrow = 0;
        res[ri++] = (char)('0' + s);
    }
    for (int i = 0; i < ri / 2; i++) {
        char t = res[i]; res[i] = res[ri - 1 - i]; res[ri - 1 - i] = t;
    }
    res[ri] = 0;
    snprintf(out->d, sizeof out->d, "%s", res);
    out->scale = k; out->neg = 0;
    dv_dec_norm(out);
}

/* out = a * b（含符号）。 */
static void dv_dec_mul(const DvDec* a, const DvDec* b, DvDec* out) {
    int la = (int)strlen(a->d), lb = (int)strlen(b->d);
    long acc[DV_DEC_MAXDIG * 2 + 4];
    memset(acc, 0, sizeof acc);
    for (int i = 0; i < la; i++)
        for (int j = 0; j < lb; j++)
            acc[i + j] += (long)(a->d[la - 1 - i] - '0') * (b->d[lb - 1 - j] - '0');
    long carry = 0;
    int R = la + lb;
    for (int k = 0; k < R; k++) {
        long v = acc[k] + carry;
        acc[k] = v % 10;
        carry = v / 10;
    }
    int start = R - 1;
    while (start > 0 && acc[start] == 0) start--;
    char s[DV_DEC_MAXDIG * 2 + 4];
    int si = 0;
    for (int i = start; i >= 0; i--) s[si++] = (char)('0' + acc[i]);
    s[si] = 0;
    snprintf(out->d, sizeof out->d, "%s", s);
    out->scale = a->scale + b->scale;
    out->neg = a->neg ^ b->neg;
    dv_dec_norm(out);
}

/* 整数字符串就地减（cur -= sub，均非负，调用方保证 cur>=sub）。 */
static void dv_dec_isub(char* cur, const char* sub) {
    int lc = (int)strlen(cur), ls = (int)strlen(sub);
    int borrow = 0;
    for (int i = 0; i < lc; i++) {
        int dc = cur[lc - 1 - i] - '0';
        int ds = i < ls ? sub[ls - 1 - i] - '0' : 0;
        int s = dc - ds - borrow;
        if (s < 0) { s += 10; borrow = 1; } else borrow = 0;
        cur[lc - 1 - i] = (char)('0' + s);
    }
    /* 去前导零 */
    int t = 0;
    while (cur[t] == '0' && cur[t + 1]) t++;
    if (t > 0) memmove(cur, cur + t, strlen(cur + t) + 1);
}

/* out = a / b（含符号），商保留 DV_DEC_DIGITS 位小数（末位四舍五入）。b != 0。 */
static void dv_dec_div_op(const DvDec* a, const DvDec* b, DvDec* out) {
    /* a = A/10^sa, b = B/10^sb ⇒ a/b = (A*10^(sb-sa))/B */
    char sa[DV_DEC_MAXDIG + 8], sb[DV_DEC_MAXDIG + 8];
    snprintf(sa, sizeof sa, "%s", a->d);
    snprintf(sb, sizeof sb, "%s", b->d);
    int pad = b->scale - a->scale;
    if (pad >= 0) { for (int i = 0; i < pad; i++) strcat(sa, "0"); }
    else { for (int i = 0; i < -pad; i++) strcat(sb, "0"); }

    /* 整数部分长除 */
    char cur[DV_DEC_MAXDIG + 24];
    cur[0] = 0;
    char Qi[DV_DEC_MAXDIG + 8];
    int ii = 0;
    int na = (int)strlen(sa);
    for (int i = 0; i < na; i++) {
        int cl = (int)strlen(cur);
        cur[cl++] = sa[i]; cur[cl] = 0;
        int qd = 0;
        while (dv_dec_cmpstr(cur, sb) >= 0 && qd < 9) { dv_dec_isub(cur, sb); qd++; }
        Qi[ii++] = (char)('0' + qd);
    }
    Qi[ii] = 0;
    /* 去整数位前导零（至少留 1 位） */
    while (ii > 1 && Qi[0] == '0') { memmove(Qi, Qi + 1, ii); ii--; }

    /* 小数部分：补 DV_DEC_DIGITS+1 个零（末位作四舍五入） */
    char Qf[DV_DEC_DIGITS + 8];
    int fi = 0;
    for (int k = 0; k < DV_DEC_DIGITS + 1; k++) {
        int cl = (int)strlen(cur);
        cur[cl++] = '0'; cur[cl] = 0;
        int qd = 0;
        while (dv_dec_cmpstr(cur, sb) >= 0 && qd < 9) { dv_dec_isub(cur, sb); qd++; }
        Qf[fi++] = (char)('0' + qd);
    }
    /* 四舍五入末位 */
    if (Qf[fi - 1] >= '5') {
        int c = 1;
        for (int i = fi - 2; i >= 0 && c; i--) {
            int v = Qf[i] - '0' + c;
            Qf[i] = (char)('0' + v % 10);
            c = v / 10;
        }
    }
    fi--;  /* 去掉舍入位 */
    Qf[fi] = 0;

    out->neg = a->neg ^ b->neg;
    out->scale = fi;
    snprintf(out->d, sizeof out->d, "%.*s%s", ii, Qi, Qf);
    dv_dec_norm(out);
}

/* 把 DvDec 写入 out 缓冲（归一化十进制文本，如 "-123.45" / "0.3" / "100"）。 */
static void dv_dec_format(const DvDec* x, char* out, size_t out_len) {
    out[0] = 0;
    int pos = 0;
    if (x->neg) { out[pos++] = '-'; }
    int n = (int)strlen(x->d);
    if (x->scale == 0) {
        snprintf(out + pos, out_len - pos, "%s", x->d);
    } else if (x->scale < n) {
        int ip = n - x->scale;
        snprintf(out + pos, out_len - pos, "%.*s.%s", ip, x->d, x->d + ip);
    } else {
        snprintf(out + pos, out_len - pos, "0.");
        pos = (int)strlen(out);
        for (int i = 0; i < x->scale - n; i++) out[pos++] = '0';
        snprintf(out + pos, out_len - pos, "%s", x->d);
    }
}

/* 从 LightValue 取十进制文本：DECIMAL(26)/STR(3) 取 str；INT(1) 取 i64。 */
static void dv_dec_input(LightValue* v, char* buf, size_t buf_len) {
    v = dv_deref(v);
    if ((v->type == LV_TYPE_DECIMAL || v->type == 3) && v->str) {
        snprintf(buf, buf_len, "%s", v->str);
    } else if (v->type == 1) {
        snprintf(buf, buf_len, "%lld", (long long)v->i64);
    } else {
        snprintf(buf, buf_len, "0");
    }
}

/* 把归一化值写入 result（type=LV_TYPE_DECIMAL，str 为 malloc 文本）。 */
static void dv_dec_result(LightValue* result, const DvDec* x) {
    char buf[DV_DEC_MAXDIG + 16];
    dv_dec_format(x, buf, sizeof buf);
    result->type = LV_TYPE_DECIMAL;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = dv_strdup(buf);
    result->boolean = 0;
    result->list_size = 0;
    result->list_capacity = 0;
    result->list_data = NULL;
}

void dv_decimal_add(LightValue* result, LightValue* a, LightValue* b) {
    if (!result) return;
    dv_null(result);
    if (!a || !b) { dv_str(result, "0"); return; }
    char sa[DV_DEC_MAXDIG + 8], sb[DV_DEC_MAXDIG + 8];
    dv_dec_input(a, sa, sizeof sa);
    dv_dec_input(b, sb, sizeof sb);
    DvDec da, db, dr;
    dv_dec_parse(sa, &da);
    dv_dec_parse(sb, &db);
    if (da.neg == db.neg) {
        dv_dec_add_abs(&da, &db, &dr);
        dr.neg = da.neg;
    } else {
        if (dv_dec_cmp_abs(&da, &db) >= 0) {
            dv_dec_sub_abs(&da, &db, &dr);
            dr.neg = da.neg;
        } else {
            dv_dec_sub_abs(&db, &da, &dr);
            dr.neg = db.neg;
        }
    }
    dv_dec_result(result, &dr);
}

void dv_decimal_sub(LightValue* result, LightValue* a, LightValue* b) {
    if (!result) return;
    dv_null(result);
    if (!a || !b) { dv_str(result, "0"); return; }
    char sa[DV_DEC_MAXDIG + 8], sb[DV_DEC_MAXDIG + 8];
    dv_dec_input(a, sa, sizeof sa);
    dv_dec_input(b, sb, sizeof sb);
    DvDec da, db, dr;
    dv_dec_parse(sa, &da);
    dv_dec_parse(sb, &db);
    /* a - b = a + (-b) */
    db.neg = !db.neg;
    if (da.neg == db.neg) {
        dv_dec_add_abs(&da, &db, &dr);
        dr.neg = da.neg;
    } else {
        if (dv_dec_cmp_abs(&da, &db) >= 0) {
            dv_dec_sub_abs(&da, &db, &dr);
            dr.neg = da.neg;
        } else {
            dv_dec_sub_abs(&db, &da, &dr);
            dr.neg = db.neg;
        }
    }
    dv_dec_result(result, &dr);
}

void dv_decimal_mul(LightValue* result, LightValue* a, LightValue* b) {
    if (!result) return;
    dv_null(result);
    if (!a || !b) { dv_str(result, "0"); return; }
    char sa[DV_DEC_MAXDIG + 8], sb[DV_DEC_MAXDIG + 8];
    dv_dec_input(a, sa, sizeof sa);
    dv_dec_input(b, sb, sizeof sb);
    DvDec da, db, dr;
    dv_dec_parse(sa, &da);
    dv_dec_parse(sb, &db);
    dv_dec_mul(&da, &db, &dr);
    dv_dec_result(result, &dr);
}

void dv_decimal_div(LightValue* result, LightValue* a, LightValue* b) {
    if (!result) return;
    dv_null(result);
    if (!a || !b) { dv_str(result, "0"); return; }
    char sa[DV_DEC_MAXDIG + 8], sb[DV_DEC_MAXDIG + 8];
    dv_dec_input(a, sa, sizeof sa);
    dv_dec_input(b, sb, sizeof sb);
    DvDec da, db, dr;
    dv_dec_parse(sa, &da);
    dv_dec_parse(sb, &db);
    /* 除零保护 */
    if (strcmp(db.d, "0") == 0) {
        dv_str(result, "0");
        return;
    }
    dv_dec_div_op(&da, &db, &dr);
    dv_dec_result(result, &dr);
}

void dv_decimal_compare(LightValue* result, LightValue* a, LightValue* b) {
    if (!result) return;
    dv_null(result);
    if (!a || !b) { dv_int(result, 0); return; }
    char sa[DV_DEC_MAXDIG + 8], sb[DV_DEC_MAXDIG + 8];
    dv_dec_input(a, sa, sizeof sa);
    dv_dec_input(b, sb, sizeof sb);
    DvDec da, db;
    dv_dec_parse(sa, &da);
    dv_dec_parse(sb, &db);
    int cmp;
    if (da.neg != db.neg) {
        cmp = da.neg ? -1 : 1;
        /* 双零视为相等 */
        if (strcmp(da.d, "0") == 0 && strcmp(db.d, "0") == 0) cmp = 0;
    } else {
        cmp = dv_dec_cmp_abs(&da, &db);
        if (da.neg) cmp = -cmp;
    }
    dv_int(result, cmp);
}

/* os.path.realpath：解析符号链接 + 规范化。
 * POSIX：realpath()；不存在/不可达时回退 cwd 基线 + normpath
 * （对齐 os.path.realpath strict=False 的尽力解析语义）。
 * Windows：GetFullPathNameA + normpath——不解析 symlink/junction，
 * 已知边界（登记缺陷账），与 .py 在 Windows 上的 full resolve 有差距。 */
void dv_realpath(LightValue* result, LightValue* path) {
    if (!result) return;
    dv_null(result);
    if (!path) return;
    path = dv_deref(path);
    if (path->type != 3 || !path->str) { dv_str(result, ""); return; }
    const char* s = path->str;
#ifdef _WIN32
    char buf[MAX_PATH];
    DWORD n = GetFullPathNameA(s, MAX_PATH, buf, NULL);
    if (n > 0 && n < MAX_PATH) {
        char norm[16384];
        dv_normpath(norm, sizeof(norm), buf);
        dv_str(result, norm);
        return;
    }
    dv_str(result, s);
    return;
#else
    char resolved[4096];
    if (realpath(s, resolved) != NULL) {
        dv_str(result, resolved);
        return;
    }
    /* realpath 失败（路径不存在等）：规范化到 cwd 基线 */
    char cwd[4096];
    char joined[8192];
    if (s[0] == '/') {
        snprintf(joined, sizeof(joined), "%s", s);
    } else if (getcwd(cwd, sizeof(cwd)) != NULL) {
        snprintf(joined, sizeof(joined), "%s/%s", cwd, s);
    } else {
        dv_str(result, s);
        return;
    }
    char norm[16384];
    dv_normpath(norm, sizeof(norm), joined);
    dv_str(result, norm);
    return;
#endif
}

/* 读二进制文件：全文 → 整数列表（bytes=int list 口径，见节首注释）。
 * 与 builtins.py:读二进制文件 的返回差异（bytes vs int list）属原生腿
 * 无 bytes 类型的既有表示边界（同 dv_random_bytes），.light 层以
 * 长()/索引/遍历 两腿一致的方式消费。 */
void dv_read_bytes(LightValue* result, const char* path) {
    dv_list_new(result);
    if (!path) return;
    FILE* f = fopen(path, "rb");
    if (!f) return;
    unsigned char buf[8192];
    size_t n;
    while ((n = fread(buf, 1, sizeof(buf), f)) > 0) {
        for (size_t i = 0; i < n; i++) {
            LightValue b;
            dv_int(&b, (int64_t)buf[i]);
            dv_list_append(result, result, &b);
            dv_free(&b);
        }
    }
    fclose(f);
}

/* 写二进制文件：data 为整数列表（逐字节）或字符串（UTF-8 字节）。
 * 自动建父目录（对齐 builtins.py:写入二进制文件）。返回写入字节数，
 * 失败 -1。 */
int dv_write_bytes(const char* path, LightValue* data) {
    if (!path || !*path) return -1;
    /* 自动建父目录 */
    char* dircopy = dv_strdup(path);
    if (dircopy) {
        char* last = NULL;
        for (char* p = dircopy; *p; p++) {
            if (*p == '/' || *p == '\\') last = p;
        }
        if (last && last != dircopy) {
            /* 保留盘符根 "X:/"（last 落在盘符后第一个分隔符时不截断） */
            char save = *last;
            *last = '\0';
            int is_drive_root = (dircopy[0] && dircopy[1] == ':' && dircopy[2] == '\0');
            if (!is_drive_root && *dircopy) dv_makedirs(dircopy);
            *last = save;
        }
        dv_buf_free_raw(dircopy);   /* R161-B：dircopy 来自 dv_strdup（带 header） */
    }
    FILE* f = fopen(path, "wb");
    if (!f) return -1;
    long written = 0;
    if (data) {
        data = dv_deref(data);
        if (data->type == 4 && data->list_data) {
            /* 整数列表 → 连续缓冲一次写出（避免逐字节 fwrite 的开销） */
            int64_t n = data->list_size;
            if (n > 0) {
                unsigned char* out = (unsigned char*)malloc((size_t)n);
                if (out) {
                    for (int64_t i = 0; i < n; i++) {
                        LightValue* e = data->list_data[i];
                        out[i] = (unsigned char)(e ? (dv_to_i64(e) & 0xFF) : 0);
                    }
                    written = (long)fwrite(out, 1, (size_t)n, f);
                    free(out);
                }
            }
        } else if (data->type == 3 && data->str) {
            written = (long)fwrite(data->str, 1, strlen(data->str), f);
        }
    }
    fclose(f);
    return (int)written;
}

/* 环境枚举：[[名, 值], ...]（对齐 builtins.py:环境枚举 = os.environ.items()）。
 * R131 os 族漏登收口项（src 腿 builtin_map:551 已登记，原生腿补绑定）。 */
#ifdef _WIN32
/* MSVC：_environ 由 <stdlib.h> 声明 */
#else
extern char** environ;
#endif

void dv_env_list(LightValue* result) {
    dv_list_new(result);
#ifdef _WIN32
    char** env = _environ;
#else
    char** env = environ;
#endif
    if (!env) return;
    for (char** e = env; *e; e++) {
        const char* eq = strchr(*e, '=');
        if (!eq) continue;
        size_t nlen = (size_t)(eq - *e);
        char* name = (char*)malloc(nlen + 1);
        if (!name) continue;
        memcpy(name, *e, nlen);
        name[nlen] = '\0';
        LightValue pair, k, v;
        dv_list_new(&pair);
        dv_str(&k, name);
        dv_str(&v, eq + 1);
        dv_list_append(&pair, &pair, &k);
        dv_list_append(&pair, &pair, &v);
        dv_list_append(result, result, &pair);
        dv_free(&k);
        dv_free(&v);
        dv_free(&pair);
        free(name);
    }
#ifdef _WIN32
    /* 补上空值变量（_putenv_s("") 已把它们从 _environ 删除，但语义上仍存在）。 */
    for (int i = 0; i < dv_env_empty_count; i++) {
        if (!dv_env_empty_names[i]) continue;
        if (getenv(dv_env_empty_names[i]) != NULL) continue;
        LightValue pair, k, v;
        dv_list_new(&pair);
        dv_str(&k, dv_env_empty_names[i]);
        dv_str(&v, "");
        dv_list_append(&pair, &pair, &k);
        dv_list_append(&pair, &pair, &v);
        dv_list_append(result, result, &pair);
        dv_free(&k);
        dv_free(&v);
        dv_free(&pair);
    }
#endif
}

/* R147-A 二阶段：文件句柄随机访问原语（f.seek / f.tell）。
 * 句柄 = LV_TYPE_FILE(22)，str 字段存 FILE*（与 dv_file_open 一致）。
 * whence 口径对齐 Python file.seek：0=开头(SEEK_SET)/1=当前位置(SEEK_CUR)/
 * 2=末尾(SEEK_END)。返回值 = 移动后的绝对位置（int），与 Python 一致；
 * 句柄无效/已关闭 → 返 -1（与 seek 失败的可观测形态区分由 .light 层负责）。 */
void dv_file_seek(LightValue* result, LightValue* handle, int64_t offset, int64_t whence) {
    if (!result) return;
    dv_null(result);
    if (!handle || handle->type != LV_TYPE_FILE || !handle->str) {
        result->type = 1;
        result->i64 = -1;
        return;
    }
    FILE* fp = (FILE*)handle->str;
    int origin = (whence == 1) ? SEEK_CUR : (whence == 2) ? SEEK_END : SEEK_SET;
    if (fseek(fp, (long)offset, origin) != 0) {
        result->type = 1;
        result->i64 = -1;
        return;
    }
    long pos = ftell(fp);
    result->type = 1;
    result->i64 = (int64_t)pos;
}

void dv_file_tell(LightValue* result, LightValue* handle) {
    if (!result) return;
    dv_null(result);
    if (!handle || handle->type != LV_TYPE_FILE || !handle->str) {
        result->type = 1;
        result->i64 = -1;
        return;
    }
    long pos = ftell((FILE*)handle->str);
    result->type = 1;
    result->i64 = (int64_t)pos;
}

/* ================================================================
 * B2-4: 原生 TLS —— Windows Schannel 客户端
 *
 * 设计口径（与 dv_socket_* 对齐 + 能和 dv_coro_await_io 协作）：
 *
 *   dv_tls_wrap(fd, host)   包一个已 connect 的 fd，不自己发起连接
 *   dv_tls_handshake(t)     可重入的握手状态机，返回
 *                           0=完成 / 1=WANT_READ / 2=WANT_WRITE / -1=错误
 *   dv_tls_want_event(t)    把 WANT_* 翻成 DV_POLL_READ/DV_POLL_WRITE，
 *                           调用方直接喂给 dv_coro_await_io，**不阻塞事件循环**
 *   dv_tls_send / dv_tls_recv / dv_tls_free
 *
 * 为什么选 Schannel 而不是 OpenSSL/mbedTLS：Schannel 是系统自带，
 * 不引入第三方依赖、不改分发形态，与本项目「不装库」的口径一致。
 *
 * 证书校验**默认开启**（g_tls_verify_default=1）。
 *   - 默认信任锚 = 系统根存储
 *   - dv_tls_add_trusted_cert_file(path) 追加显式信任锚（curl --cacert 语义），
 *     一旦设置就用「独占根」引擎，只认这一批根 —— 比系统根更严
 *   - dv_tls_set_verify(t, 0) 才关校验，且每次调用都往 stderr 打醒目告警
 * ================================================================ */

#define DV_TLS_OK          0
#define DV_TLS_WANT_READ   1
#define DV_TLS_WANT_WRITE  2
#define DV_TLS_ERROR      (-1)
#define DV_TLS_CLOSED     (-2)

static char g_tls_error[512] = {0};
static int g_tls_verify_default = 1;   /* 校验默认开启 —— 安全红线 */

const char* dv_tls_last_error(void) {
    return g_tls_error;
}

#ifdef _WIN32

#define SECURITY_WIN32
#include <sspi.h>
#include <schannel.h>
#include <wincrypt.h>
#pragma comment(lib, "secur32.lib")
#pragma comment(lib, "crypt32.lib")

/* 显式信任锚（--cacert 语义）：非 NULL 时作为独占根 */
static HCERTSTORE g_tls_extra_roots = NULL;
static HCERTCHAINENGINE g_tls_chain_engine = NULL;

typedef struct LightTLS {
    int fd;
    char host[256];
    CredHandle cred;
    CtxtHandle ctx;
    int cred_ok;
    int ctx_ok;
    int verify;                 /* 1=校验证书 */
    int handshake_done;
    int hs_started;
    int need_more_input;
    int peer_closed;
    int recv_status;            /* 最近一次 dv_tls_recv 的状态：DV_TLS_OK/WANT_READ/CLOSED/ERROR */

    char* enc;                  /* 已收到但未解密的密文 */
    int enc_len;
    int enc_cap;

    char* plain;                /* 已解密未取走的明文 */
    int plain_len;
    int plain_off;
    int plain_cap;

    char* out_pending;          /* 尚未写完的密文（非阻塞 socket 用） */
    int out_len;
    int out_off;
    int out_cap;

    SecPkgContext_StreamSizes sizes;
} LightTLS;

static int dv_tls_would_block(void) {
    int e = WSAGetLastError();
    return (e == WSAEWOULDBLOCK || e == WSAEINPROGRESS);
}

static int dv_tls_buf_reserve(char** buf, int* cap, int need) {
    if (*cap >= need) return 0;
    int c = *cap ? *cap : 4096;
    while (c < need) c *= 2;
    char* nb = (char*)realloc(*buf, (size_t)c);
    if (!nb) {
        snprintf(g_tls_error, sizeof(g_tls_error), "TLS 缓冲扩容失败（目标 %d 字节）", c);
        return -1;
    }
    *buf = nb;
    *cap = c;
    return 0;
}

/* 把 out_pending 里剩下的字节写出去。0=写完 / DV_TLS_WANT_WRITE / DV_TLS_ERROR */
static int dv_tls_flush(LightTLS* t) {
    while (t->out_off < t->out_len) {
        int n = send(t->fd, t->out_pending + t->out_off, t->out_len - t->out_off, 0);
        if (n > 0) {
            t->out_off += n;
            continue;
        }
        if (n < 0 && dv_tls_would_block()) return DV_TLS_WANT_WRITE;
        snprintf(g_tls_error, sizeof(g_tls_error), "TLS 写 socket 失败: errno %d", WSAGetLastError());
        return DV_TLS_ERROR;
    }
    t->out_off = 0;
    t->out_len = 0;
    return DV_TLS_OK;
}

static int dv_tls_queue_out(LightTLS* t, const char* data, int len) {
    if (len <= 0) return DV_TLS_OK;
    /* 先把已排队的压实 */
    if (t->out_off > 0 && t->out_off == t->out_len) { t->out_off = 0; t->out_len = 0; }
    if (dv_tls_buf_reserve(&t->out_pending, &t->out_cap, t->out_len + len) != 0) return DV_TLS_ERROR;
    memcpy(t->out_pending + t->out_len, data, (size_t)len);
    t->out_len += len;
    return dv_tls_flush(t);
}

/* 从 socket 读一批密文。>0=读到字节数 / DV_TLS_WANT_READ / 0=对端关闭 / DV_TLS_ERROR */
static int dv_tls_fill(LightTLS* t) {
    const int chunk = 8192;
    if (dv_tls_buf_reserve(&t->enc, &t->enc_cap, t->enc_len + chunk) != 0) return DV_TLS_ERROR;
    int n = recv(t->fd, t->enc + t->enc_len, chunk, 0);
    if (n > 0) {
        t->enc_len += n;
        return n;
    }
    if (n == 0) {
        t->peer_closed = 1;
        return 0;
    }
    if (dv_tls_would_block()) return DV_TLS_WANT_READ;
    snprintf(g_tls_error, sizeof(g_tls_error), "TLS 读 socket 失败: errno %d", WSAGetLastError());
    return DV_TLS_ERROR;
}

static int dv_tls_acquire_cred(LightTLS* t) {
    SCHANNEL_CRED sc;
    memset(&sc, 0, sizeof(sc));
    sc.dwVersion = SCHANNEL_CRED_VERSION;
    /* 手动校验：证书链由我们自己按 g_tls_extra_roots / 系统根判定，
       这样「显式信任锚」和「关校验」两条路径都走同一段可审计的代码 */
    sc.dwFlags = SCH_CRED_NO_DEFAULT_CREDS | SCH_CRED_MANUAL_CRED_VALIDATION;
    SECURITY_STATUS ss = AcquireCredentialsHandleA(NULL, (char*)UNISP_NAME_A, SECPKG_CRED_OUTBOUND,
                                                  NULL, &sc, NULL, NULL, &t->cred, NULL);
    if (ss != SEC_E_OK) {
        snprintf(g_tls_error, sizeof(g_tls_error), "AcquireCredentialsHandle 失败: 0x%lx", (unsigned long)ss);
        return -1;
    }
    t->cred_ok = 1;
    return 0;
}

/* 证书链校验：主机名 + 有效期 + 信任锚。0=通过 / -1=不通过（写 g_tls_error） */
static int dv_tls_verify_peer(LightTLS* t) {
    PCCERT_CONTEXT peer = NULL;
    SECURITY_STATUS ss = QueryContextAttributesA(&t->ctx, SECPKG_ATTR_REMOTE_CERT_CONTEXT, &peer);
    if (ss != SEC_E_OK || !peer) {
        snprintf(g_tls_error, sizeof(g_tls_error), "取对端证书失败: 0x%lx", (unsigned long)ss);
        return -1;
    }

    CERT_CHAIN_PARA para;
    memset(&para, 0, sizeof(para));
    para.cbSize = sizeof(para);
    LPCSTR usage[] = { szOID_PKIX_KP_SERVER_AUTH };
    para.RequestedUsage.dwType = USAGE_MATCH_TYPE_AND;
    para.RequestedUsage.Usage.cUsageIdentifier = 1;
    para.RequestedUsage.Usage.rgpszUsageIdentifier = (LPSTR*)usage;

    PCCERT_CHAIN_CONTEXT chain = NULL;
    HCERTCHAINENGINE engine = g_tls_chain_engine ? g_tls_chain_engine : HCCE_CURRENT_USER;
    if (!CertGetCertificateChain(engine, peer, NULL, peer->hCertStore, &para, 0, NULL, &chain)) {
        snprintf(g_tls_error, sizeof(g_tls_error), "构建证书链失败: 0x%lx", (unsigned long)GetLastError());
        CertFreeCertificateContext(peer);
        return -1;
    }

    /* 主机名 + SSL 策略 */
    wchar_t whost[256];
    int wn = MultiByteToWideChar(CP_UTF8, 0, t->host, -1, whost, 255);
    if (wn <= 0) whost[0] = L'\0';

    SSL_EXTRA_CERT_CHAIN_POLICY_PARA sslpara;
    memset(&sslpara, 0, sizeof(sslpara));
    sslpara.cbSize = sizeof(sslpara);
    sslpara.dwAuthType = AUTHTYPE_SERVER;
    sslpara.pwszServerName = whost;

    CERT_CHAIN_POLICY_PARA polpara;
    memset(&polpara, 0, sizeof(polpara));
    polpara.cbSize = sizeof(polpara);
    polpara.pvExtraPolicyPara = &sslpara;

    CERT_CHAIN_POLICY_STATUS polstatus;
    memset(&polstatus, 0, sizeof(polstatus));
    polstatus.cbSize = sizeof(polstatus);

    int ok = 0;
    if (!CertVerifyCertificateChainPolicy(CERT_CHAIN_POLICY_SSL, chain, &polpara, &polstatus)) {
        snprintf(g_tls_error, sizeof(g_tls_error), "证书策略校验调用失败: 0x%lx",
                 (unsigned long)GetLastError());
    } else if (polstatus.dwError != 0) {
        snprintf(g_tls_error, sizeof(g_tls_error),
                 "证书校验不通过: 0x%lx（链错误 0x%lx）",
                 (unsigned long)polstatus.dwError,
                 (unsigned long)chain->TrustStatus.dwErrorStatus);
    } else if (chain->TrustStatus.dwErrorStatus != 0) {
        snprintf(g_tls_error, sizeof(g_tls_error),
                 "证书链不可信: 0x%lx", (unsigned long)chain->TrustStatus.dwErrorStatus);
    } else {
        ok = 1;
    }

    CertFreeCertificateChain(chain);
    CertFreeCertificateContext(peer);
    return ok ? 0 : -1;
}

LightTLS* dv_tls_wrap(int fd, const char* host) {
    if (fd < 0) {
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_wrap: 非法 fd %d", fd);
        return NULL;
    }
    LightTLS* t = (LightTLS*)calloc(1, sizeof(LightTLS));
    if (!t) {
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_wrap: 内存不足");
        return NULL;
    }
    t->fd = fd;
    t->verify = g_tls_verify_default;
    if (host && host[0]) {
        strncpy(t->host, host, sizeof(t->host) - 1);
    } else {
        /* 没有主机名就无法做主机名校验 —— 明确拒绝而不是静默降级 */
        snprintf(g_tls_error, sizeof(g_tls_error),
                 "dv_tls_wrap: 必须给主机名（SNI + 主机名校验都要它），拒绝无名包装");
        free(t);
        return NULL;
    }
    return t;
}

int dv_tls_set_verify(LightTLS* t, int enable) {
    if (!t) return -1;
    t->verify = enable ? 1 : 0;
    if (!enable) {
        fprintf(stderr,
                "\n***** 【安全告警】TLS 证书校验已被显式关闭（host=%s）*****\n"
                "***** 该连接可被中间人劫持，仅允许在受控测试中使用    *****\n\n",
                t->host);
        fflush(stderr);
    }
    return 0;
}

int dv_tls_add_trusted_cert_file(const char* path) {
    if (!path || !path[0]) {
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_add_trusted_cert_file: 路径为空");
        return -1;
    }
    FILE* f = fopen(path, "rb");
    if (!f) {
        snprintf(g_tls_error, sizeof(g_tls_error), "打开信任锚文件失败: %s", path);
        return -1;
    }
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz <= 0 || sz > 4 * 1024 * 1024) {
        fclose(f);
        snprintf(g_tls_error, sizeof(g_tls_error), "信任锚文件大小异常: %ld", sz);
        return -1;
    }
    unsigned char* raw = (unsigned char*)malloc((size_t)sz + 1);
    if (!raw) { fclose(f); return -1; }
    size_t got = fread(raw, 1, (size_t)sz, f);
    fclose(f);
    raw[got] = 0;

    /* PEM → DER；不是 PEM 就按 DER 直接用 */
    unsigned char* der = NULL;
    DWORD der_len = 0;
    int der_owned = 0;
    if (strstr((char*)raw, "-----BEGIN")) {
        if (!CryptStringToBinaryA((LPCSTR)raw, (DWORD)got, CRYPT_STRING_BASE64HEADER,
                                  NULL, &der_len, NULL, NULL)) {
            free(raw);
            snprintf(g_tls_error, sizeof(g_tls_error), "PEM 解码长度探测失败: 0x%lx",
                     (unsigned long)GetLastError());
            return -1;
        }
        der = (unsigned char*)malloc(der_len);
        if (!der) { free(raw); return -1; }
        if (!CryptStringToBinaryA((LPCSTR)raw, (DWORD)got, CRYPT_STRING_BASE64HEADER,
                                  der, &der_len, NULL, NULL)) {
            free(der);
            free(raw);
            snprintf(g_tls_error, sizeof(g_tls_error), "PEM 解码失败: 0x%lx",
                     (unsigned long)GetLastError());
            return -1;
        }
        der_owned = 1;
    } else {
        der = raw;
        der_len = (DWORD)got;
    }

    if (!g_tls_extra_roots) {
        g_tls_extra_roots = CertOpenStore(CERT_STORE_PROV_MEMORY, 0, 0,
                                         CERT_STORE_CREATE_NEW_FLAG, NULL);
        if (!g_tls_extra_roots) {
            if (der_owned) free(der);
            free(raw);
            snprintf(g_tls_error, sizeof(g_tls_error), "创建信任锚存储失败");
            return -1;
        }
    }

    BOOL added = CertAddEncodedCertificateToStore(g_tls_extra_roots, X509_ASN_ENCODING,
                                                  der, der_len, CERT_STORE_ADD_ALWAYS, NULL);
    if (der_owned) free(der);
    free(raw);
    if (!added) {
        snprintf(g_tls_error, sizeof(g_tls_error), "加入信任锚失败: 0x%lx",
                 (unsigned long)GetLastError());
        return -1;
    }

    /* 用「独占根」引擎：只认显式给的这批根，比系统根更严 */
    if (g_tls_chain_engine) {
        CertFreeCertificateChainEngine(g_tls_chain_engine);
        g_tls_chain_engine = NULL;
    }
    CERT_CHAIN_ENGINE_CONFIG cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.cbSize = sizeof(cfg);
    cfg.hExclusiveRoot = g_tls_extra_roots;
    if (!CertCreateCertificateChainEngine(&cfg, &g_tls_chain_engine)) {
        g_tls_chain_engine = NULL;
        snprintf(g_tls_error, sizeof(g_tls_error), "创建独占根链引擎失败: 0x%lx",
                 (unsigned long)GetLastError());
        return -1;
    }
    return 0;
}

int dv_tls_handshake(LightTLS* t) {
    if (!t) {
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_handshake: 句柄为空");
        return DV_TLS_ERROR;
    }
    if (t->handshake_done) return DV_TLS_OK;

    /* 上一轮没写完的先写完 */
    int fr = dv_tls_flush(t);
    if (fr != DV_TLS_OK) return fr;

    if (!t->cred_ok && dv_tls_acquire_cred(t) != 0) return DV_TLS_ERROR;

    DWORD req = ISC_REQ_SEQUENCE_DETECT | ISC_REQ_REPLAY_DETECT | ISC_REQ_CONFIDENTIALITY |
                ISC_RET_EXTENDED_ERROR | ISC_REQ_ALLOCATE_MEMORY | ISC_REQ_STREAM;

    if (!t->hs_started) {
        SecBuffer outb;
        outb.pvBuffer = NULL; outb.BufferType = SECBUFFER_TOKEN; outb.cbBuffer = 0;
        SecBufferDesc outd;
        outd.ulVersion = SECBUFFER_VERSION; outd.cBuffers = 1; outd.pBuffers = &outb;
        DWORD outflags = 0;
        SECURITY_STATUS ss = InitializeSecurityContextA(&t->cred, NULL, t->host, req, 0, 0,
                                                       NULL, 0, &t->ctx, &outd, &outflags, NULL);
        if (ss != SEC_I_CONTINUE_NEEDED) {
            snprintf(g_tls_error, sizeof(g_tls_error),
                     "InitializeSecurityContext(首轮) 失败: 0x%lx", (unsigned long)ss);
            return DV_TLS_ERROR;
        }
        t->ctx_ok = 1;
        t->hs_started = 1;
        int qr = DV_TLS_OK;
        if (outb.cbBuffer && outb.pvBuffer) {
            qr = dv_tls_queue_out(t, (const char*)outb.pvBuffer, (int)outb.cbBuffer);
            FreeContextBuffer(outb.pvBuffer);
        }
        if (qr != DV_TLS_OK) return qr;
        t->need_more_input = 1;
    }

    for (;;) {
        if (t->need_more_input || t->enc_len == 0) {
            int r = dv_tls_fill(t);
            if (r == DV_TLS_WANT_READ) return DV_TLS_WANT_READ;
            if (r == DV_TLS_ERROR) return DV_TLS_ERROR;
            if (r == 0) {
                snprintf(g_tls_error, sizeof(g_tls_error), "握手中对端关闭连接");
                return DV_TLS_ERROR;
            }
            t->need_more_input = 0;
        }

        SecBuffer inb[2];
        inb[0].pvBuffer = t->enc; inb[0].cbBuffer = (unsigned long)t->enc_len;
        inb[0].BufferType = SECBUFFER_TOKEN;
        inb[1].pvBuffer = NULL; inb[1].cbBuffer = 0; inb[1].BufferType = SECBUFFER_EMPTY;
        SecBufferDesc ind;
        ind.ulVersion = SECBUFFER_VERSION; ind.cBuffers = 2; ind.pBuffers = inb;

        SecBuffer outb[2];
        outb[0].pvBuffer = NULL; outb[0].cbBuffer = 0; outb[0].BufferType = SECBUFFER_TOKEN;
        outb[1].pvBuffer = NULL; outb[1].cbBuffer = 0; outb[1].BufferType = SECBUFFER_ALERT;
        SecBufferDesc outd;
        outd.ulVersion = SECBUFFER_VERSION; outd.cBuffers = 2; outd.pBuffers = outb;

        DWORD outflags = 0;
        SECURITY_STATUS ss = InitializeSecurityContextA(&t->cred, &t->ctx, t->host, req, 0, 0,
                                                       &ind, 0, NULL, &outd, &outflags, NULL);

        if (ss == SEC_E_INCOMPLETE_MESSAGE) {
            t->need_more_input = 1;
            continue;
        }

        int qr = DV_TLS_OK;
        if (outb[0].cbBuffer && outb[0].pvBuffer) {
            qr = dv_tls_queue_out(t, (const char*)outb[0].pvBuffer, (int)outb[0].cbBuffer);
        }
        if (outb[0].pvBuffer) FreeContextBuffer(outb[0].pvBuffer);
        if (outb[1].pvBuffer) FreeContextBuffer(outb[1].pvBuffer);

        /* 处理未消费的尾巴 */
        if (inb[1].BufferType == SECBUFFER_EXTRA && inb[1].cbBuffer > 0) {
            int extra = (int)inb[1].cbBuffer;
            memmove(t->enc, t->enc + (t->enc_len - extra), (size_t)extra);
            t->enc_len = extra;
        } else if (ss != SEC_E_INCOMPLETE_MESSAGE) {
            t->enc_len = 0;
        }

        if (qr == DV_TLS_ERROR) return DV_TLS_ERROR;

        if (ss == SEC_I_CONTINUE_NEEDED) {
            if (qr == DV_TLS_WANT_WRITE) return DV_TLS_WANT_WRITE;
            t->need_more_input = (t->enc_len == 0);
            continue;
        }
        if (ss == SEC_E_OK) {
            if (qr == DV_TLS_WANT_WRITE) return DV_TLS_WANT_WRITE;
            if (t->verify) {
                if (dv_tls_verify_peer(t) != 0) return DV_TLS_ERROR;
            } else {
                fprintf(stderr, "[光明·TLS] 警告：host=%s 的证书校验被跳过\n", t->host);
            }
            SECURITY_STATUS qs = QueryContextAttributesA(&t->ctx, SECPKG_ATTR_STREAM_SIZES, &t->sizes);
            if (qs != SEC_E_OK) {
                snprintf(g_tls_error, sizeof(g_tls_error), "取 StreamSizes 失败: 0x%lx",
                         (unsigned long)qs);
                return DV_TLS_ERROR;
            }
            t->handshake_done = 1;
            return DV_TLS_OK;
        }
        if (ss == SEC_I_INCOMPLETE_CREDENTIALS) {
            snprintf(g_tls_error, sizeof(g_tls_error), "对端要求客户端证书，本实现不支持");
            return DV_TLS_ERROR;
        }
        snprintf(g_tls_error, sizeof(g_tls_error), "TLS 握手失败: 0x%lx", (unsigned long)ss);
        return DV_TLS_ERROR;
    }
}

int dv_tls_want_event(LightTLS* t) {
    if (!t) return DV_POLL_READ;
    if (t->out_off < t->out_len) return DV_POLL_WRITE;
    return DV_POLL_READ;
}

int dv_tls_is_ready(LightTLS* t) {
    return (t && t->handshake_done) ? 1 : 0;
}

/* 带长度的发送：可以处理含 NUL 字节的二进制数据（如 WebSocket 二进制帧）。
 * 返回已发送的明文字节数；WANT_WRITE 时返回已排队部分；ERROR 返回 -1。 */
int dv_tls_send_n(LightTLS* t, const char* data, int len) {
    if (!t || !t->handshake_done) {
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_send: 握手未完成");
        return DV_TLS_ERROR;
    }
    int fr = dv_tls_flush(t);
    if (fr != DV_TLS_OK) return fr;
    if (!data || len <= 0) return 0;
    int sent = 0;
    while (sent < len) {
        int chunk = len - sent;
        if (chunk > (int)t->sizes.cbMaximumMessage) chunk = (int)t->sizes.cbMaximumMessage;
        unsigned long need = t->sizes.cbHeader + (unsigned long)chunk + t->sizes.cbTrailer;
        char* rec = (char*)malloc(need);
        if (!rec) {
            snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_send: 记录缓冲分配失败");
            return DV_TLS_ERROR;
        }
        memcpy(rec + t->sizes.cbHeader, data + sent, (size_t)chunk);

        SecBuffer b[4];
        b[0].pvBuffer = rec; b[0].cbBuffer = t->sizes.cbHeader; b[0].BufferType = SECBUFFER_STREAM_HEADER;
        b[1].pvBuffer = rec + t->sizes.cbHeader; b[1].cbBuffer = (unsigned long)chunk;
        b[1].BufferType = SECBUFFER_DATA;
        b[2].pvBuffer = rec + t->sizes.cbHeader + chunk; b[2].cbBuffer = t->sizes.cbTrailer;
        b[2].BufferType = SECBUFFER_STREAM_TRAILER;
        b[3].pvBuffer = NULL; b[3].cbBuffer = 0; b[3].BufferType = SECBUFFER_EMPTY;
        SecBufferDesc d;
        d.ulVersion = SECBUFFER_VERSION; d.cBuffers = 4; d.pBuffers = b;

        SECURITY_STATUS ss = EncryptMessage(&t->ctx, 0, &d, 0);
        if (ss != SEC_E_OK) {
            free(rec);
            snprintf(g_tls_error, sizeof(g_tls_error), "EncryptMessage 失败: 0x%lx", (unsigned long)ss);
            return DV_TLS_ERROR;
        }
        int reclen = (int)(b[0].cbBuffer + b[1].cbBuffer + b[2].cbBuffer);
        int qr = dv_tls_queue_out(t, rec, reclen);
        free(rec);
        if (qr == DV_TLS_ERROR) return DV_TLS_ERROR;
        sent += chunk;
        if (qr == DV_TLS_WANT_WRITE) {
            /* 已排队但没写完：明文层面算已接收，调用方等可写后调 dv_tls_flush_public */
            return sent;
        }
    }
    return sent;
}

/* 旧 ABI：用 strlen 限制，不能发含 NUL 的二进制数据。等价于 dv_tls_send_n(t, data, strlen(data))。 */
int dv_tls_send(LightTLS* t, const char* data) {
    return dv_tls_send_n(t, data, data ? (int)strlen(data) : 0);
}

int dv_tls_flush_public(LightTLS* t) {
    if (!t) return DV_TLS_ERROR;
    return dv_tls_flush(t);
}

/* 解密一轮：把 enc 里能解的搬到 plain。0=有进展 / WANT_READ / CLOSED / ERROR */
static int dv_tls_decrypt_step(LightTLS* t) {
    for (;;) {
        if (t->enc_len == 0) {
            int r = dv_tls_fill(t);
            if (r == DV_TLS_WANT_READ) return DV_TLS_WANT_READ;
            if (r == DV_TLS_ERROR) return DV_TLS_ERROR;
            if (r == 0) return DV_TLS_CLOSED;
        }

        SecBuffer b[4];
        b[0].pvBuffer = t->enc; b[0].cbBuffer = (unsigned long)t->enc_len;
        b[0].BufferType = SECBUFFER_DATA;
        for (int i = 1; i < 4; i++) {
            b[i].pvBuffer = NULL; b[i].cbBuffer = 0; b[i].BufferType = SECBUFFER_EMPTY;
        }
        SecBufferDesc d;
        d.ulVersion = SECBUFFER_VERSION; d.cBuffers = 4; d.pBuffers = b;

        SECURITY_STATUS ss = DecryptMessage(&t->ctx, &d, 0, NULL);
        if (ss == SEC_E_INCOMPLETE_MESSAGE) {
            int r = dv_tls_fill(t);
            if (r == DV_TLS_WANT_READ) return DV_TLS_WANT_READ;
            if (r == DV_TLS_ERROR) return DV_TLS_ERROR;
            if (r == 0) return DV_TLS_CLOSED;
            continue;
        }
        if (ss == SEC_I_CONTEXT_EXPIRED) {
            t->peer_closed = 1;
            t->enc_len = 0;
            return DV_TLS_CLOSED;
        }
        if (ss != SEC_E_OK) {
            snprintf(g_tls_error, sizeof(g_tls_error), "DecryptMessage 失败: 0x%lx", (unsigned long)ss);
            return DV_TLS_ERROR;
        }

        SecBuffer* data = NULL;
        SecBuffer* extra = NULL;
        for (int i = 0; i < 4; i++) {
            if (!data && b[i].BufferType == SECBUFFER_DATA) data = &b[i];
            else if (!extra && b[i].BufferType == SECBUFFER_EXTRA) extra = &b[i];
        }
        if (data && data->cbBuffer > 0) {
            /* 压实 plain 后追加 */
            if (t->plain_off > 0) {
                memmove(t->plain, t->plain + t->plain_off, (size_t)(t->plain_len - t->plain_off));
                t->plain_len -= t->plain_off;
                t->plain_off = 0;
            }
            if (dv_tls_buf_reserve(&t->plain, &t->plain_cap, t->plain_len + (int)data->cbBuffer) != 0)
                return DV_TLS_ERROR;
            memcpy(t->plain + t->plain_len, data->pvBuffer, data->cbBuffer);
            t->plain_len += (int)data->cbBuffer;
        }
        if (extra && extra->cbBuffer > 0) {
            memmove(t->enc, extra->pvBuffer, extra->cbBuffer);
            t->enc_len = (int)extra->cbBuffer;
        } else {
            t->enc_len = 0;
        }
        return DV_TLS_OK;
    }
}

void dv_tls_recv(LightValue* result, LightTLS* t, int max_bytes) {
    if (!result) return;
    if (!t || !t->handshake_done) {
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_recv: 握手未完成");
        if (t) t->recv_status = DV_TLS_ERROR;
        dv_str(result, "");
        return;
    }
    if (max_bytes <= 0) max_bytes = 4096;

    if (t->plain_off >= t->plain_len) {
        int r = dv_tls_decrypt_step(t);
        if (r != DV_TLS_OK) {
            /* 记录状态让调用方可查：WANT_READ / CLOSED / ERROR 不再混在一起 */
            t->recv_status = r;
            dv_str(result, "");
            return;
        }
    }
    int avail = t->plain_len - t->plain_off;
    if (avail <= 0) {
        t->recv_status = DV_TLS_WANT_READ;
        dv_str(result, "");
        return;
    }
    int n = avail < max_bytes ? avail : max_bytes;
    char* tmp = (char*)malloc((size_t)n + 1);
    if (!tmp) {
        t->recv_status = DV_TLS_ERROR;
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_recv: 临时缓冲分配失败");
        dv_str(result, "");
        return;
    }
    memcpy(tmp, t->plain + t->plain_off, (size_t)n);
    tmp[n] = '\0';
    t->plain_off += n;
    t->recv_status = DV_TLS_OK;
    dv_str(result, tmp);
    free(tmp);
}

/* 查询最近一次 dv_tls_recv 的状态：
 * DV_TLS_OK=有数据 / DV_TLS_WANT_READ=需要更多输入 / DV_TLS_CLOSED=对端关闭 / DV_TLS_ERROR=错误 */
int dv_tls_recv_status(LightTLS* t) {
    return t ? t->recv_status : DV_TLS_ERROR;
}

void dv_tls_free(LightTLS* t) {
    if (!t) return;
    if (t->ctx_ok) DeleteSecurityContext(&t->ctx);
    if (t->cred_ok) FreeCredentialsHandle(&t->cred);
    free(t->enc);
    free(t->plain);
    free(t->out_pending);
    free(t);
}

const char* dv_tls_backend(void) { return "Schannel"; }

#else  /* 非 Windows —— POSIX 原生 TLS */

/* ================================================================
 * B2-4（POSIX 补充，Task T7）：原生 TLS —— mbedTLS 客户端
 *
 * 为什么选 mbedTLS 而不是 OpenSSL：
 *   1) 原 stub 的错误文本就点名「POSIX 待补 mbedTLS」，方向既定；
 *   2) 与 Schannel 注释里「不装库 / 不改分发形态」的口径最接近：mbedTLS 体积小、
 *      可静态捆绑、无运行时依赖；OpenSSL 在 Linux 上虽普遍但 ABI 版本漂移大
 *      （1.1 vs 3.0），许可约束也比 Apache-2.0 的 mbedTLS 紧；
 *   3) mbedTLS 的 MBEDTLS_ERR_SSL_WANT_READ/WANT_WRITE 非阻塞语义与
 *      dv_tls_handshake 的可重入状态机天然对齐。
 *
 * 依赖：编译需 libmbedtls-dev（Ubuntu: apt install libmbedtls-dev），
 *       链接 -lmbedtls -lmbedx509 -lmbedcrypto。
 * 开/关：定义 LIGHT_TLS_MBEDTLS 启用真实现；未定义则保留下方 stub（保证
 *       未装 mbedTLS 的 POSIX 构建不破——「勿破坏原生腿其它部分」）。
 *
 * 行为对齐 Windows Schannel 分支（reverse-run 判据）：
 *   - 证书校验默认开启（g_tls_verify_default=1）；
 *   - dv_tls_add_trusted_cert_file 追加「独占根」信任锚（curl --cacert 语义）：
 *     一旦设置只认显式给的这批根，比系统根更严（对应 Windows hExclusiveRoot）；
 *   - 未设显式信任锚时默认信任锚 = 系统 CA 包（/etc/ssl/certs/ca-certificates.crt
 *     等，对应 Windows 系统根存储）；
 *   - 发送侧用「队列式 BIO」：mbedTLS 加密产物先进 out_pending 队列，由
 *     dv_tls_flush / dv_tls_want_event 负责非阻塞冲刷——与 Windows out_pending
 *     同构，半包写不完不阻塞事件循环。
 * ================================================================ */

#if defined(LIGHT_TLS_MBEDTLS)

#include <mbedtls/ssl.h>
#include <mbedtls/x509_crt.h>
#include <mbedtls/error.h>
#include <mbedtls/ctr_drbg.h>
#include <mbedtls/entropy.h>

typedef struct LightTLS {
    int fd;
    char host[256];
    int verify;                 /* 1=校验证书 */
    int handshake_done;
    int hs_started;             /* ssl/conf 已初始化 */
    int peer_closed;
    int recv_status;            /* 最近一次 dv_tls_recv 的状态 */

    mbedtls_ssl_context ssl;
    mbedtls_ssl_config conf;
    mbedtls_ctr_drbg_context ctr_drbg;   /* 握手随机源（mbedTLS 必须配置 RNG） */
    mbedtls_entropy_context entropy;

    char* out_pending;          /* 尚未写完的密文（非阻塞 socket，与 Windows 同构） */
    int out_len;
    int out_off;
    int out_cap;
} LightTLS;

/* ── 全局信任锚状态 ─────────────────────────────────────────── */
static mbedtls_x509_crt g_tls_ca_explicit;   /* 显式信任锚（独占根） */
static int g_tls_ca_explicit_ready = 0;
static int g_tls_roots_explicit = 0;         /* 已 add_trusted_cert_file */
static mbedtls_x509_crt g_tls_ca_default;    /* 系统默认 CA 包（懒加载） */
static int g_tls_ca_default_ready = 0;
static int g_tls_ca_default_loaded = 0;

static int dv_tls_posix_buf_reserve(char** buf, int* cap, int need) {
    if (*cap >= need) return 0;
    int c = *cap ? *cap : 4096;
    while (c < need) c *= 2;
    char* nb = (char*)realloc(*buf, (size_t)c);
    if (!nb) {
        snprintf(g_tls_error, sizeof(g_tls_error), "TLS 缓冲扩容失败（目标 %d 字节）", c);
        return -1;
    }
    *buf = nb;
    *cap = c;
    return 0;
}

/* 取当前连接应使用的 CA 链：显式信任锚（独占根）优先，否则系统默认 CA 包。 */
static mbedtls_x509_crt* dv_tls_get_ca_chain(void) {
    if (g_tls_roots_explicit) return &g_tls_ca_explicit;
    if (g_tls_ca_default_loaded) return &g_tls_ca_default;
    g_tls_ca_default_loaded = 1;
    if (!g_tls_ca_default_ready) {
        mbedtls_x509_crt_init(&g_tls_ca_default);
        g_tls_ca_default_ready = 1;
    }
    const char* envp = getenv("SSL_CERT_FILE");
    const char* std_paths[] = {
        "/etc/ssl/certs/ca-certificates.crt",        /* Debian / Ubuntu */
        "/etc/pki/tls/certs/ca-bundle.crt",          /* RHEL / Fedora */
        "/etc/ssl/ca-bundle.pem",                    /* SUSE */
        "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
        "/usr/local/share/certs/ca-root-nss.crt",    /* FreeBSD */
        "/etc/ssl/cert.pem",                         /* macOS / 部分 BSD */
        NULL
    };
    const char* cands[8];
    int np = 0;
    if (envp && envp[0]) cands[np++] = envp;
    for (int i = 0; std_paths[i] && np < 8; i++) cands[np++] = std_paths[i];
    for (int i = 0; i < np; i++) {
        if (mbedtls_x509_crt_parse_file(&g_tls_ca_default, cands[i]) == 0)
            return &g_tls_ca_default;
        mbedtls_x509_crt_free(&g_tls_ca_default);
        mbedtls_x509_crt_init(&g_tls_ca_default);
    }
    snprintf(g_tls_error, sizeof(g_tls_error),
             "未找到可用的系统 CA 包（已试 %d 个候选，安装 ca-certificates 或设 SSL_CERT_FILE）", np);
    return &g_tls_ca_default;   /* 空链：verify=1 时握手必然失败（fail closed） */
}

/* 发送 BIO：把 mbedTLS 加密产物追加进 out_pending 队列（不直接写 socket）。
   返回 len=全部接收；队列积压超限返回 WANT_WRITE 施加背压。
   前置声明：dv_tls_flush 定义在本函数之后，clang 19（FreeBSD 15）把隐式声明
   当 error，缺前置声明则 POSIX 构建编译不过。 */
static int dv_tls_flush(LightTLS* t);

static int dv_tls_bio_send(void* ctx, const unsigned char* buf, size_t len) {
    LightTLS* t = (LightTLS*)ctx;
    if (t->out_len - t->out_off > 8 * 1024 * 1024)
        return MBEDTLS_ERR_SSL_WANT_WRITE;   /* 背压：先冲刷再续 */
    if (t->out_off > 0 && t->out_off == t->out_len) { t->out_off = 0; t->out_len = 0; }
    if (dv_tls_posix_buf_reserve(&t->out_pending, &t->out_cap, t->out_len + (int)len) != 0)
        return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
    memcpy(t->out_pending + t->out_len, buf, len);
    t->out_len += (int)len;
    return (int)len;
}

static int dv_tls_bio_recv(void* ctx, unsigned char* buf, size_t len) {
    LightTLS* t = (LightTLS*)ctx;
    /* 关键修复（R13B）：bio_send 只把数据放入 out_pending 队列不直接发送。
       在阻塞读之前必须先冲刷，否则 ClientHello 永远不上线，服务器不响应
       → recv 永远阻塞（握手自锁）。Schannel 是纯状态机故 Windows 正常。 */
    int fr = dv_tls_flush(t);
    if (fr == DV_TLS_WANT_WRITE) return MBEDTLS_ERR_SSL_WANT_READ;
    if (fr != DV_TLS_OK) return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
    ssize_t n = recv(t->fd, buf, len, 0);
    if (n > 0) return (int)n;
    if (n == 0) return 0;
    if (errno == EAGAIN || errno == EWOULDBLOCK) return MBEDTLS_ERR_SSL_WANT_READ;
    snprintf(g_tls_error, sizeof(g_tls_error), "TLS 读 socket 失败: errno %d", errno);
    return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
}

/* 把 out_pending 里剩下的字节写出去。0=写完 / DV_TLS_WANT_WRITE / DV_TLS_ERROR */
static int dv_tls_flush(LightTLS* t) {
    while (t->out_off < t->out_len) {
        ssize_t n = send(t->fd, t->out_pending + t->out_off,
                         (size_t)(t->out_len - t->out_off), 0);
        if (n > 0) { t->out_off += (int)n; continue; }
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return DV_TLS_WANT_WRITE;
        snprintf(g_tls_error, sizeof(g_tls_error), "TLS 写 socket 失败: errno %d", errno);
        return DV_TLS_ERROR;
    }
    t->out_off = 0;
    t->out_len = 0;
    return DV_TLS_OK;
}

LightTLS* dv_tls_wrap(int fd, const char* host) {
    if (fd < 0) {
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_wrap: 非法 fd %d", fd);
        return NULL;
    }
    LightTLS* t = (LightTLS*)calloc(1, sizeof(LightTLS));
    if (!t) {
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_wrap: 内存不足");
        return NULL;
    }
    t->fd = fd;
    t->verify = g_tls_verify_default;
    if (host && host[0]) {
        strncpy(t->host, host, sizeof(t->host) - 1);
    } else {
        snprintf(g_tls_error, sizeof(g_tls_error),
                 "dv_tls_wrap: 必须给主机名（SNI + 主机名校验都要它），拒绝无名包装");
        free(t);
        return NULL;
    }
    return t;
}

int dv_tls_set_verify(LightTLS* t, int enable) {
    if (!t) return -1;
    t->verify = enable ? 1 : 0;
    if (!enable) {
        fprintf(stderr,
                "\n***** 【安全告警】TLS 证书校验已被显式关闭（host=%s）*****\n"
                "***** 该连接可被中间人劫持，仅允许在受控测试中使用    *****\n\n",
                t->host);
        fflush(stderr);
    }
    return 0;
}

int dv_tls_add_trusted_cert_file(const char* path) {
    if (!path || !path[0]) {
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_add_trusted_cert_file: 路径为空");
        return -1;
    }
    if (!g_tls_ca_explicit_ready) {
        mbedtls_x509_crt_init(&g_tls_ca_explicit);
        g_tls_ca_explicit_ready = 1;
    }
    /* PEM / DER 自动识别（对应 Windows CryptStringToBinary 语义） */
    int r = mbedtls_x509_crt_parse_file(&g_tls_ca_explicit, path);
    if (r != 0) {
        char ebuf[128];
        mbedtls_strerror(r, ebuf, sizeof(ebuf));
        snprintf(g_tls_error, sizeof(g_tls_error), "加入信任锚失败: %s（%s, -0x%04X）",
                 path, ebuf, (unsigned)(-r));
        return -1;
    }
    /* 一旦设置显式信任锚，即切换「独占根」：只认这一批根，比系统根更严 */
    g_tls_roots_explicit = 1;
    return 0;
}

int dv_tls_handshake(LightTLS* t) {
    if (!t) {
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_handshake: 句柄为空");
        return DV_TLS_ERROR;
    }
    if (t->handshake_done) return DV_TLS_OK;

    /* 上一轮没写完的先写完 */
    int fr = dv_tls_flush(t);
    if (fr != DV_TLS_OK) return fr;

    if (!t->hs_started) {
        mbedtls_ssl_init(&t->ssl);
        mbedtls_ssl_config_init(&t->conf);
        mbedtls_entropy_init(&t->entropy);
        mbedtls_ctr_drbg_init(&t->ctr_drbg);
        /* mbedTLS 硬性要求：不配 RNG 握手直接 -0x7400（No RNG provided） */
        int rs = mbedtls_ctr_drbg_seed(&t->ctr_drbg, mbedtls_entropy_func,
                                       &t->entropy, (const unsigned char*)"light-tls", 9);
        if (rs != 0) {
            char ebuf[128]; mbedtls_strerror(rs, ebuf, sizeof(ebuf));
            snprintf(g_tls_error, sizeof(g_tls_error), "mbedtls_ctr_drbg_seed 失败: %s", ebuf);
            return DV_TLS_ERROR;
        }
        int r0 = mbedtls_ssl_config_defaults(&t->conf, MBEDTLS_SSL_IS_CLIENT,
                                             MBEDTLS_SSL_TRANSPORT_STREAM,
                                             MBEDTLS_SSL_PRESET_DEFAULT);
        if (r0 != 0) {
            char ebuf[128]; mbedtls_strerror(r0, ebuf, sizeof(ebuf));
            snprintf(g_tls_error, sizeof(g_tls_error), "mbedtls_ssl_config_defaults 失败: %s", ebuf);
            return DV_TLS_ERROR;
        }
        mbedtls_ssl_conf_rng(&t->conf, mbedtls_ctr_drbg_random, &t->ctr_drbg);
        /* 校验默认开：verify=1 → REQUIRED（链 + 主机名）；verify=0 → NONE（全关，含主机名） */
        mbedtls_ssl_conf_authmode(&t->conf,
                                  t->verify ? MBEDTLS_SSL_VERIFY_REQUIRED : MBEDTLS_SSL_VERIFY_NONE);
        mbedtls_x509_crt* ca = dv_tls_get_ca_chain();
        if (ca) mbedtls_ssl_conf_ca_chain(&t->conf, ca, NULL);

        int r1 = mbedtls_ssl_setup(&t->ssl, &t->conf);
        if (r1 != 0) {
            char ebuf[128]; mbedtls_strerror(r1, ebuf, sizeof(ebuf));
            snprintf(g_tls_error, sizeof(g_tls_error), "mbedtls_ssl_setup 失败: %s", ebuf);
            return DV_TLS_ERROR;
        }
        /* 主机名：SNI + 主机名校验（verify=NONE 时该校验一并关闭） */
        int r2 = mbedtls_ssl_set_hostname(&t->ssl, t->host);
        if (r2 != 0) {
            char ebuf[128]; mbedtls_strerror(r2, ebuf, sizeof(ebuf));
            snprintf(g_tls_error, sizeof(g_tls_error), "mbedtls_ssl_set_hostname 失败: %s", ebuf);
            return DV_TLS_ERROR;
        }
        /* 队列式 BIO：发送走 out_pending（不阻塞事件循环），接收直读 socket */
        mbedtls_ssl_set_bio(&t->ssl, t, dv_tls_bio_send, dv_tls_bio_recv, NULL);
        t->hs_started = 1;
    }

    int r = mbedtls_ssl_handshake(&t->ssl);
    if (r == 0) {
        /* VERIFY_REQUIRED 下校验失败会让 handshake 返回负码；此处双保险确认 */
        if (t->verify) {
            uint32_t vr = mbedtls_ssl_get_verify_result(&t->ssl);
            if (vr != 0) {
                snprintf(g_tls_error, sizeof(g_tls_error),
                         "证书校验不通过: flags 0x%08X", (unsigned)vr);
                return DV_TLS_ERROR;
            }
        }
        t->handshake_done = 1;
        return DV_TLS_OK;
    }
    if (r == MBEDTLS_ERR_SSL_WANT_READ) return DV_TLS_WANT_READ;
    if (r == MBEDTLS_ERR_SSL_WANT_WRITE) return DV_TLS_WANT_WRITE;
    {
        char ebuf[128];
        mbedtls_strerror(r, ebuf, sizeof(ebuf));
        /* ADR-3C2（T-1867）：校验失败时追加上 mbedTLS 的具体原因位
           （过期 / 主机名不匹配 / 非受信 CA 等），避免只有笼统 X509 错误。 */
        uint32_t vr = (t->verify && t->hs_started) ? mbedtls_ssl_get_verify_result(&t->ssl) : 0;
        if (vr != 0) {
            char vinfo[320];
            vinfo[0] = '\0';
            mbedtls_x509_crt_verify_info(vinfo, sizeof(vinfo), "", vr);
            for (char* q = vinfo; *q; ++q) {
                if (*q == '\n' || *q == '\r') *q = ' ';
            }
            snprintf(g_tls_error, sizeof(g_tls_error),
                     "TLS 握手失败（证书校验不通过，host=%s）: %s | flags=0x%08X | %s (-0x%04X)",
                     t->host, ebuf, (unsigned)vr, vinfo, (unsigned)(-r));
        } else {
            snprintf(g_tls_error, sizeof(g_tls_error),
                     "TLS 握手失败（host=%s）: %s (-0x%04X)",
                     t->host, ebuf, (unsigned)(-r));
        }
    }
    return DV_TLS_ERROR;
}

int dv_tls_want_event(LightTLS* t) {
    if (!t) return DV_POLL_READ;
    if (t->out_off < t->out_len) return DV_POLL_WRITE;
    return DV_POLL_READ;
}

int dv_tls_is_ready(LightTLS* t) {
    return (t && t->handshake_done) ? 1 : 0;
}

/* 带长度的发送：返回已交给 mbedTLS 的明文字节数（全部或部分）；错误返回 -1。
 * 与 Windows 同口径：密文进 out_pending 队列，调用方等可写后调 dv_tls_flush_public。 */
int dv_tls_send_n(LightTLS* t, const char* data, int len) {
    if (!t || !t->handshake_done) {
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_send: 握手未完成");
        return DV_TLS_ERROR;
    }
    int fr = dv_tls_flush(t);
    if (fr != DV_TLS_OK) return fr;
    if (!data || len <= 0) return 0;
    int sent = 0;
    while (sent < len) {
        int n = mbedtls_ssl_write(&t->ssl, (const unsigned char*)(data + sent),
                                  (size_t)(len - sent));
        if (n > 0) { sent += n; continue; }
        if (n == MBEDTLS_ERR_SSL_WANT_WRITE || n == MBEDTLS_ERR_SSL_WANT_READ) {
            /* 背压 / 需要读输入（重协商）：已接受部分先返回，剩余靠 flush_public 续写 */
            (void)dv_tls_flush(t);
            return sent;
        }
        {
            char ebuf[128];
            mbedtls_strerror(n, ebuf, sizeof(ebuf));
            snprintf(g_tls_error, sizeof(g_tls_error), "TLS 发送失败: %s (-0x%04X)", ebuf, (unsigned)(-n));
        }
        return DV_TLS_ERROR;
    }
    (void)dv_tls_flush(t);
    return sent;
}

/* 旧 ABI：用 strlen 限制，不能发含 NUL 的二进制数据。等价于 dv_tls_send_n(t, data, strlen(data))。 */
int dv_tls_send(LightTLS* t, const char* data) {
    return dv_tls_send_n(t, data, data ? (int)strlen(data) : 0);
}

int dv_tls_flush_public(LightTLS* t) {
    if (!t) return DV_TLS_ERROR;
    return dv_tls_flush(t);
}

void dv_tls_recv(LightValue* result, LightTLS* t, int max_bytes) {
    if (!result) return;
    if (!t || !t->handshake_done) {
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_recv: 握手未完成");
        if (t) t->recv_status = DV_TLS_ERROR;
        dv_str(result, "");
        return;
    }
    if (max_bytes <= 0) max_bytes = 4096;
    if (max_bytes > 64 * 1024) max_bytes = 64 * 1024;
    unsigned char* tmp = (unsigned char*)malloc((size_t)max_bytes + 1);
    if (!tmp) {
        t->recv_status = DV_TLS_ERROR;
        snprintf(g_tls_error, sizeof(g_tls_error), "dv_tls_recv: 临时缓冲分配失败");
        dv_str(result, "");
        return;
    }
    int n = mbedtls_ssl_read(&t->ssl, tmp, (size_t)max_bytes);
    if (n > 0) {
        tmp[n] = '\0';
        t->recv_status = DV_TLS_OK;
        dv_str(result, (const char*)tmp);
        free(tmp);
        return;
    }
    if (n == 0 || n == MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY
#ifdef MBEDTLS_ERR_SSL_CONN_EOF
        || n == MBEDTLS_ERR_SSL_CONN_EOF
#endif
       ) {
        t->peer_closed = 1;
        t->recv_status = DV_TLS_CLOSED;
        dv_str(result, "");
        free(tmp);
        return;
    }
    if (n == MBEDTLS_ERR_SSL_WANT_READ) {
        t->recv_status = DV_TLS_WANT_READ;
        dv_str(result, "");
        free(tmp);
        return;
    }
    if (n == MBEDTLS_ERR_SSL_WANT_WRITE) {
        /* 重协商需要发数据：尽力刷出队列 */
        (void)dv_tls_flush(t);
        t->recv_status = DV_TLS_WANT_READ;
        dv_str(result, "");
        free(tmp);
        return;
    }
    {
        char ebuf[128];
        mbedtls_strerror(n, ebuf, sizeof(ebuf));
        snprintf(g_tls_error, sizeof(g_tls_error), "TLS 读取失败: %s (-0x%04X)", ebuf, (unsigned)(-n));
    }
    t->recv_status = DV_TLS_ERROR;
    dv_str(result, "");
    free(tmp);
}

int dv_tls_recv_status(LightTLS* t) {
    return t ? t->recv_status : DV_TLS_ERROR;
}

void dv_tls_free(LightTLS* t) {
    if (!t) return;
    if (t->hs_started) {
        mbedtls_ssl_free(&t->ssl);
        mbedtls_ssl_config_free(&t->conf);
        mbedtls_ctr_drbg_free(&t->ctr_drbg);
        mbedtls_entropy_free(&t->entropy);
    }
    free(t->out_pending);
    free(t);
}

const char* dv_tls_backend(void) { return "mbedTLS"; }

#else  /* 未定义 LIGHT_TLS_MBEDTLS：保留 stub，保证无 mbedTLS 的 POSIX 构建不破 */

typedef struct LightTLS { int fd; } LightTLS;

static void dv_tls_unsupported(void) {
    snprintf(g_tls_error, sizeof(g_tls_error),
             "本平台未启用原生 TLS：需定义 LIGHT_TLS_MBEDTLS 并链接 mbedTLS"
             "（Ubuntu: apt install libmbedtls-dev）");
}

LightTLS* dv_tls_wrap(int fd, const char* host) {
    (void)fd; (void)host;
    dv_tls_unsupported();
    return NULL;
}
int dv_tls_handshake(LightTLS* t) { (void)t; dv_tls_unsupported(); return DV_TLS_ERROR; }
int dv_tls_send(LightTLS* t, const char* data) { (void)t; (void)data; dv_tls_unsupported(); return DV_TLS_ERROR; }
int dv_tls_send_n(LightTLS* t, const char* data, int len) { (void)t; (void)data; (void)len; dv_tls_unsupported(); return DV_TLS_ERROR; }
void dv_tls_recv(LightValue* result, LightTLS* t, int max_bytes) {
    (void)t; (void)max_bytes;
    dv_tls_unsupported();
    if (result) dv_str(result, "");
}
int dv_tls_recv_status(LightTLS* t) { (void)t; return DV_TLS_ERROR; }
void dv_tls_free(LightTLS* t) { free(t); }
int dv_tls_set_verify(LightTLS* t, int enable) { (void)t; (void)enable; dv_tls_unsupported(); return -1; }
int dv_tls_add_trusted_cert_file(const char* path) { (void)path; dv_tls_unsupported(); return -1; }
int dv_tls_want_event(LightTLS* t) { (void)t; return DV_POLL_READ; }
int dv_tls_is_ready(LightTLS* t) { (void)t; return 0; }
int dv_tls_flush_public(LightTLS* t) { (void)t; return DV_TLS_ERROR; }
const char* dv_tls_backend(void) { return "none"; }

#endif /* LIGHT_TLS_MBEDTLS */

#endif /* _WIN32 */

/* ================================================================
 * 元组运行时函数（type=23, LV_TYPE_TUPLE）
 * 复用 list_data/list_size/list_capacity 字段，与 LIST 结构一致。
 * 创建模式：dv_tuple_new 建空元组 → dv_tuple_append 逐元素追加（仅构造期）。
 * 读取：dv_tuple_get 按 i64 索引取元素克隆（含 REF deref）。
 * 长度：dv_tuple_len 返回 list_size（dv_len 也已适配 type=23）。
 * ================================================================ */

void dv_tuple_new(LightValue* result) {
    result->type = LV_TYPE_TUPLE;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = NULL;
    result->boolean = 0;
    result->list_size = 0;
    result->list_capacity = 4;
    result->list_data = (struct LightValue**)calloc(result->list_capacity, sizeof(LightValue*));
}

void dv_tuple_append(LightValue* result, LightValue* tuple, LightValue* elem) {
    LightValue* target = (result == tuple) ? result : tuple;

    if (target->type != LV_TYPE_TUPLE) {
        dv_tuple_new(result);
        target = result;
    }

    /* 跟随 REF，避免将 REF 存入元组（对齐 dv_dict_set 的教训） */
    elem = dv_deref(elem);

    /* 容量不足时扩容 */
    if (target->list_size >= target->list_capacity) {
        int new_cap = target->list_capacity * 2;
        struct LightValue** new_data = (struct LightValue**)calloc(new_cap, sizeof(LightValue*));
        if (target->list_data) {
            memcpy(new_data, target->list_data, target->list_size * sizeof(LightValue*));
            free(target->list_data);
        }
        target->list_data = new_data;
        target->list_capacity = new_cap;
    }

    /* 克隆元素并存入 */
    LightValue* stored = (LightValue*)malloc(sizeof(LightValue));
    dv_clone(stored, elem);
    target->list_data[target->list_size] = stored;
    target->list_size++;

    if (result != tuple) {
        dv_clone(result, target);
    }
}

void dv_tuple_get(LightValue* result, LightValue* tuple, int64_t index) {
    tuple = dv_deref(tuple);
    if (tuple->type != LV_TYPE_TUPLE || !tuple->list_data) {
        dv_null(result);
        return;
    }
    if (index < 0 || index >= tuple->list_size) {
        dv_null(result);
        return;
    }
    LightValue* elem = tuple->list_data[index];
    if (!elem) {
        dv_null(result);
        return;
    }
    dv_clone(result, elem);
}

int64_t dv_tuple_len(LightValue* v) {
    v = dv_deref(v);
    if (v->type != LV_TYPE_TUPLE) return 0;
    return v->list_size;
}

/* ── R10-11a 追加：字符串 rfind / rstrip ─────────────────── */

int64_t dv_str_rfind(LightValue* str, LightValue* sub) {
    str = dv_deref(str);
    sub = dv_deref(sub);
    if (str->type != 3 || sub->type != 3 || !str->str || !sub->str) return -1;
    const char* s = str->str;
    const char* sub_s = sub->str;
    size_t slen = strlen(s);
    size_t sublen = strlen(sub_s);
    if (sublen == 0) return (int64_t)dv_utf8_char_count(s);
    if (sublen > slen) return -1;
    /* 从右往左找最后一个匹配（字节级，UTF-8 自同步保证安全） */
    size_t found_byte = (size_t)-1;
    for (size_t i = slen - sublen + 1; i > 0; i--) {
        if (strncmp(s + i - 1, sub_s, sublen) == 0) {
            found_byte = i - 1;
            break;
        }
    }
    if (found_byte == (size_t)-1) return -1;
    /* 字节偏移 -> 字符偏移（对齐 dv_substr 的字符语义） */
    const unsigned char* p = (const unsigned char*)s;
    size_t off = 0;
    int64_t char_off = 0;
    while (off < found_byte) {
        off += dv_utf8_seq_len(p + off);
        char_off++;
    }
    return char_off;
}

void dv_str_rstrip(LightValue* result, LightValue* str, LightValue* chars) {
    str = dv_deref(str);
    if (str->type != 3 || !str->str) {
        dv_str(result, "");
        return;
    }
    const char* s = str->str;
    int len = (int)strlen(s);
    /* chars 为空或非字符串时，剥空白（对齐 Python str.rstrip()） */
    const char* strip_chars = NULL;
    if (chars && chars->type == 3 && chars->str) {
        strip_chars = chars->str;
    }
    int end = len;
    while (end > 0) {
        char c = s[end - 1];
        if (strip_chars) {
            /* 剥指定字符集 */
            if (strchr(strip_chars, c) == NULL) break;
        } else {
            /* 剥空白 */
            if (!isspace((unsigned char)c)) break;
        }
        end--;
    }
    int new_len = end;
    char* out = dv_tmp_alloc(new_len + 1);   /* R161-B（L-217）：临时值走临时表 */
    if (out) {
        memcpy(out, s, new_len);
        out[new_len] = '\0';
    }
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->str = out;
    result->boolean = 0;
}

/* ════════════════════════════════════════════════════════════════════
 * T5C 追加：确定性随机数运行时（MT19937，对齐 CPython random 模块）
 * 独立函数区 —— 位于 TLS 段（B2-4，T7 所属）之后、文件末尾，
 * 与上方 dv_str_rfind / dv_str_rstrip 追加方式一致，未触碰 TLS 段。
 *
 * 设计说明（为什么是 MT19937 而非 LCG）：
 *   任务书写「确定性 LCG 伪随机」；但反跑判据要求「固定种子随机输出与
 *   Python random.seed(同种子) 对拍一致」。Python random 的确定性核心是
 *   MT19937（CPython Modules/_randommodule.c），LCG 无法与之逐位对齐。
 *   为实现可位级对拍，这里实现 MT19937（确定性、可复现），并在报告标注
 *   算法偏离（LCG → MT19937）。
 *
 * 对齐口径（与 CPython 3.14 逐位一致，本机实测）：
 *   dv_random_seed(s)  —— 取 |s|，按小端字节切 32 位字数组，
 *                          一律 init_by_array（本机 CPython 3.14.7 对
 *                          所有整数种子都走 init_by_array，实测确认；
 *                          老版本 CPython 对小种子走 init_genrand，
 *                          对拍以本机 3.14 为准，见 known_issues）。
 *   dv_random()        —— genrand_res53（random.random() 的逐位实现）。
 *   dv_random_bits(k)  —— getrandbits(k)，0<=k<=63 逐位对齐；k<=0 返回 0；
 *                          k>63 按 63 截断（原生腿 i64 上限，见 known_issues）。
 *   未初始化（未调用过 播种随机种子）时按当前时间自动播种，
 *   对齐 CPython Random() 构造时的系统熵自动播种（非确定）。
 * ════════════════════════════════════════════════════════════════════ */

#define LIGHT_RAND_N 624
#define LIGHT_RAND_M 397
#define LIGHT_RAND_MATRIX_A 0x9908b0dfU
#define LIGHT_RAND_UPPER_MASK 0x80000000U
#define LIGHT_RAND_LOWER_MASK 0x7fffffffU

static uint32_t dv_rand_mt[LIGHT_RAND_N];
static int dv_rand_mti = LIGHT_RAND_N + 1; /* N+1 = 未初始化标记 */

/* 前向声明（dv_rand_genrand 未初始化分支中调用） */
void dv_random_seed(int64_t seed);

/* init_genrand —— MT19937 经典单值播种（init_by_array 内部使用） */
static void dv_rand_init_genrand(uint32_t s) {
    int mti;
    dv_rand_mt[0] = s;
    for (mti = 1; mti < LIGHT_RAND_N; mti++) {
        dv_rand_mt[mti] =
            (1812433253U * (dv_rand_mt[mti - 1] ^ (dv_rand_mt[mti - 1] >> 30)) + (uint32_t)mti);
    }
    dv_rand_mti = mti;
}

/* init_by_array —— 对齐 CPython（小端 32 位字数组） */
static void dv_rand_init_by_array(uint32_t init_key[], int key_length) {
    int i, j, k;
    dv_rand_init_genrand(19650218U);
    i = 1;
    j = 0;
    k = (LIGHT_RAND_N > key_length) ? LIGHT_RAND_N : key_length;
    for (; k; k--) {
        dv_rand_mt[i] = (dv_rand_mt[i] ^
            ((dv_rand_mt[i - 1] ^ (dv_rand_mt[i - 1] >> 30)) * 1664525U))
            + init_key[j] + (uint32_t)j;
        i++;
        j++;
        if (i >= LIGHT_RAND_N) {
            dv_rand_mt[0] = dv_rand_mt[LIGHT_RAND_N - 1];
            i = 1;
        }
        if (j >= key_length) j = 0;
    }
    for (k = LIGHT_RAND_N - 1; k; k--) {
        dv_rand_mt[i] = (dv_rand_mt[i] ^
            ((dv_rand_mt[i - 1] ^ (dv_rand_mt[i - 1] >> 30)) * 1566083941U))
            - (uint32_t)i;
        i++;
        if (i >= LIGHT_RAND_N) {
            dv_rand_mt[0] = dv_rand_mt[LIGHT_RAND_N - 1];
            i = 1;
        }
    }
    dv_rand_mt[0] = 0x80000000U;
}

/* genrand_uint32 —— 对齐 CPython genrand_uint32（标准 MT19937 扭结） */
static uint32_t dv_rand_genrand(void) {
    uint32_t y;
    static const uint32_t mag01[2] = {0x0U, LIGHT_RAND_MATRIX_A};
    uint32_t *mt = dv_rand_mt;

    if (dv_rand_mti >= LIGHT_RAND_N) {
        int kk;
        if (dv_rand_mti == LIGHT_RAND_N + 1) {
            /* 未初始化：按当前时间自动播种（对齐 CPython 构造时自动播种） */
            dv_random_seed((int64_t)(dv_timestamp() * 1000.0));
        }
        for (kk = 0; kk < LIGHT_RAND_N - LIGHT_RAND_M; kk++) {
            y = (mt[kk] & LIGHT_RAND_UPPER_MASK) | (mt[kk + 1] & LIGHT_RAND_LOWER_MASK);
            mt[kk] = mt[kk + LIGHT_RAND_M] ^ (y >> 1) ^ mag01[y & 0x1U];
        }
        for (; kk < LIGHT_RAND_N - 1; kk++) {
            y = (mt[kk] & LIGHT_RAND_UPPER_MASK) | (mt[kk + 1] & LIGHT_RAND_LOWER_MASK);
            mt[kk] = mt[kk + (LIGHT_RAND_M - LIGHT_RAND_N)] ^ (y >> 1) ^ mag01[y & 0x1U];
        }
        y = (mt[LIGHT_RAND_N - 1] & LIGHT_RAND_UPPER_MASK) | (mt[0] & LIGHT_RAND_LOWER_MASK);
        mt[LIGHT_RAND_N - 1] = mt[LIGHT_RAND_M - 1] ^ (y >> 1) ^ mag01[y & 0x1U];
        dv_rand_mti = 0;
    }

    y = mt[dv_rand_mti++];
    y ^= (y >> 11);
    y ^= (y << 7) & 0x9d2c5680U;
    y ^= (y << 15) & 0xefc60000U;
    y ^= (y >> 18);
    return y;
}

/* 播种 —— 对齐 CPython 3.14 random.seed(整数)：
 *   负种子取绝对值；一律按小端 32 位字切分后 init_by_array
 *   （本机 CPython 3.14.7 实测：所有整数种子均走 init_by_array）。 */
void dv_random_seed(int64_t seed) {
    uint64_t u = (seed < 0) ? (uint64_t)(-(seed + 1)) + 1 : (uint64_t)seed;
    uint32_t words[4];
    int n = 0;
    while (u > 0 && n < 4) {
        words[n++] = (uint32_t)(u & 0xFFFFFFFFULL);
        u >>= 32;
    }
    if (n == 0) {
        words[n++] = 0; /* seed 0 → 键 [0]（CPython 一致） */
    }
    dv_rand_init_by_array(words, n);
}

/* 随机0到1 —— genrand_res53，与 Python random.random() 逐位一致 */
double dv_random(void) {
    uint32_t a = dv_rand_genrand() >> 5;
    uint32_t b = dv_rand_genrand() >> 6;
    return (a * 67108864.0 + b) / 9007199254740992.0;
}

/* 随机位 —— getrandbits(k)，k<=63 逐位对齐 CPython；k<=0 返回 0；k>63 按 63 截断 */
int64_t dv_random_bits(int64_t k) {
    int64_t kk = k;
    if (kk <= 0) return 0;
    if (kk > 63) kk = 63;
    int words = (int)((kk - 1) / 32 + 1);
    uint32_t w0 = dv_rand_genrand();
    uint32_t w1 = (words > 1) ? dv_rand_genrand() : 0;
    if (words == 1) {
        /* 单个字：右移保留高 kk 位（CPython: wordarray[words-1] >>= (32 - k%32)%32） */
        w0 >>= (32 - (int)(kk % 32)) % 32;
    } else {
        w1 >>= (32 - (int)(kk % 32)) % 32;
    }
    return (int64_t)w0 | ((int64_t)w1 << 32);
}

/* T-0957：`随机整数(最小, 最大值)` —— 闭区间 [lo, hi]，对齐 Python random.randint。
 * 基于既有 MT19937 dv_random_bits 做拒绝采样（无偏）；参数区间非法抛 ValueError。 */
int64_t dv_random_int(int64_t lo, int64_t hi) {
    if (hi < lo) {
        LightValue exc;
        dv_create_exception_with_cause(&exc, "ValueError", "随机整数: 最小值不能大于最大值", NULL);
        dv_throw_exception(&exc);
        return 0;
    }
    uint64_t span = (uint64_t)hi - (uint64_t)lo + 1ULL;
    if (span == 1ULL) return lo;
    int bits = 0;
    uint64_t tmp = span - 1ULL;
    while (tmp > 0) { bits++; tmp >>= 1; }
    if (bits > 63) bits = 63;
    uint64_t r;
    do {
        r = (uint64_t)dv_random_bits(bits);
    } while (r >= span);
    return (int64_t)((uint64_t)lo + r);
}

/* ════════════════════════════════════════════════════════════════════
 * T6B 追加：时间/系统内建 runtime（dv_sleep / dv_clock）
 * 独立函数区 —— 位于文件末尾，未触碰上方 TLS 段（B2-4，T7 所属）。
 *
 * 设计说明：
 *   dv_sleep(sec)  —— 秒级睡眠（double），对齐 Python time.sleep()。
 *                      已有 dv_platform_sleep(int ms) 是事件循环内部毫秒级，
 *                      在 B2-4 区；本函数独立实现、供 time.light 暴露秒级睡眠。
 *   dv_clock()     —— 单调高分辨率时钟秒（double），对齐 Python
 *                      time.perf_counter() / time.monotonic() 的语义
 *                      （单调、不受系统时间调整影响）。
 * ════════════════════════════════════════════════════════════════════ */

void dv_sleep(double sec) {
    if (sec <= 0) return;
#ifdef _WIN32
    Sleep((DWORD)(sec * 1000.0 + 0.5));
#else
    struct timespec ts;
    ts.tv_sec = (time_t)sec;
    ts.tv_nsec = (long)((sec - (double)ts.tv_sec) * 1000000000.0);
    if (ts.tv_nsec < 0) ts.tv_nsec = 0;
    if (ts.tv_nsec >= 1000000000L) { ts.tv_sec += 1; ts.tv_nsec -= 1000000000L; }
    nanosleep(&ts, NULL);
#endif
}

double dv_clock(void) {
#ifdef _WIN32
    static LARGE_INTEGER freq = {0};
    if (freq.QuadPart == 0) QueryPerformanceFrequency(&freq);
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    return (double)now.QuadPart / (double)freq.QuadPart;
#else
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1000000000.0;
#endif
}

/* ════════════════════════════════════════════════════════════════════
 * R117-B 桶②：Python 直通名运行时支撑（独立函数区，位于文件末尾）
 *
 * 语义口径一律对齐 stdlib/builtins.py（158 函数真源）与
 * src/code_generator.py 的转译腿映射表；凡与 CPython 不一致之处都在
 * docs/原生腿能力边界.md §5 逐条登记（禁止静默降级）。
 * ════════════════════════════════════════════════════════════════════ */

/* 对象字符串里是否存在 field_name（与 dv_class_get_member 同一套
   "名\x1F值\x1F" 编码，但只判存在性——get_member 缺失时返回空串，
   无法与「存在且值为空串」区分）。 */
static int dv_r117_obj_has_member(LightValue* obj, const char* field_name) {
    if (!obj || obj->type != 3 || !obj->str) return 0;
    if (strncmp(obj->str, OBJ_PREFIX, strlen(OBJ_PREFIX)) != 0) return 0;
    if (!field_name || !field_name[0]) return 0;
    /* T-1341：按字段边界匹配（否则「列表」会被「表」误命中） */
    return dv_obj_find_field_value(obj->str + strlen(OBJ_PREFIX), field_name) != NULL;
}

/* callable(值) —— 对齐 stdlib/builtins.py:是函数（Python callable）。
 *
 * ⚠️ 已知差异（已在能力边界登记）：原生腿 LightValue **没有一等函数值类型**
 * （桶③「函数值调用」本轮砍线），所以「段名 / 类 / lambda」在原生腿里都无法
 * 成为值，callable 一律为假。唯一成立的可调用形态是「对象所属类（含继承链）
 * 注册了中文 dunder `__调用__`」——这才是本函数真正的判定通路。
 */
int dv_is_callable(LightValue* v) {
    if (!v) return 0;
    v = dv_deref(v);
    if (v->type == 6 || (v->type == 3 && v->str && strncmp(v->str, OBJ_PREFIX, 4) == 0)) {
        char cls[MAX_CLASS_NAME_LEN];
        cls[0] = '\0';
        dv_get_class_name(v, cls, sizeof(cls));
        if (cls[0] && dv_find_method(cls, "__调用__")) return 1;
    }
    return 0;
}

/* 是函数(值) —— 对齐 stdlib/builtins.py:是函数（但与英文 callable 语义不同）。
 *
 * 中文「是函数」在原生腿判定的是 value 是否为**函数类型**（LightValue.type ==
 * LV_TYPE_FUNCTION == 25），即 R118-A 引入的一等函数值（段名封成的 LV_TYPE_FUNCTION）。
 * 这与英文 `callable`（dv_is_callable，仅对注册了 `__调用__` dunder 的对象为真）是
 * 两条不同的判型通路：原生腿「是函数」只认一等函数值，不认「可调用对象」。
 * 差异已在 docs/原生腿能力边界.md §11.2 登记。
 * 反例（非函数值）返回 0（假），不抛异常——与 Python `callable` 同口径。
 */
int dv_is_function(LightValue* v) {
    if (!v) return 0;
    v = dv_deref(v);
    return (v->type == LV_TYPE_FUNCTION) ? 1 : 0;
}

/* issubclass(子类, 父类) —— 对齐 Python issubclass（stdlib/builtins.py 语义）。
 *
 * 两个入参都是类名字符串；沿 super_name 继承链上溯判定 子类 是否为 父类 的
 * 子类（含自身相等）。非类/未知类一律为假。深度受 MAX_INHERIT_DEPTH 保护。
 */
int dv_is_sub_class(const char* sub_class_name, const char* class_name) {
    if (!sub_class_name || !sub_class_name[0] || !class_name || !class_name[0]) return 0;
    if (strcmp(sub_class_name, class_name) == 0) return 1;
    LightClassInfo* cls = dv_find_class(sub_class_name);
    if (!cls) return 0;
    int depth = 0;
    while (cls->super_name[0] != '\0' && depth < MAX_INHERIT_DEPTH) {
        if (strcmp(cls->super_name, class_name) == 0) return 1;
        cls = dv_find_class(cls->super_name);
        if (!cls) return 0;
        depth++;
    }
    return 0;
}

/* issubclass 的值形态：首参可以是「对象」或「类名字符串」，次参是类名字符串。
 *   - 对象（type==3 + OBJ_PREFIX）→ 取所属类名（dv_get_class_name）；
 *   - 纯字符串（type==3 无前缀）→ 内容即类名；
 *   - 其它类型 → 非类，为假（与 Python 对非类首参 TypeError 不同，已登记）。
 * 解析出子类名后再调 dv_is_sub_class 走继承链。
 */
int dv_is_sub_class_from_value(LightValue* sub_val, const char* class_name) {
    if (!sub_val || !class_name || !class_name[0]) return 0;
    sub_val = dv_deref(sub_val);
    char sub_cn[MAX_CLASS_NAME_LEN];
    sub_cn[0] = '\0';
    if (sub_val->type == 3 && sub_val->str
        && strncmp(sub_val->str, OBJ_PREFIX, strlen(OBJ_PREFIX)) == 0) {
        dv_get_class_name(sub_val, sub_cn, sizeof(sub_cn));      /* 对象 → 类 */
    } else if (sub_val->type == 3 && sub_val->str) {
        strncpy(sub_cn, sub_val->str, MAX_CLASS_NAME_LEN - 1);   /* 字符串 → 类名 */
        sub_cn[MAX_CLASS_NAME_LEN - 1] = '\0';
    } else {
        return 0;
    }
    if (!sub_cn[0]) return 0;
    return dv_is_sub_class(sub_cn, class_name);
}

/* hasattr(对象, "属性名") —— 对齐 Python hasattr。
 * 判定路径（R128-H 修假阴性）：
 *   ① 先搜实例字段 blob（dv_r117_obj_has_member：对象 str 内搜 "名\x1F"）；
 *   ② 若未命中且对象是类实例，再查类方法表（dv_find_method，沿继承链上溯）。
 * 非对象一律为假。修复前 ② 缺失 → hasattr(实例,"方法名") 恒假的跨腿分叉。
 */
int dv_has_attr(LightValue* obj, const char* field_name) {
    if (!obj || !field_name || !field_name[0]) return 0;
    obj = dv_deref(obj);
    /* ① 实例字段 blob */
    if (dv_r117_obj_has_member(obj, field_name)) return 1;
    /* ② 类实例 → 查类方法表（含继承链） */
    if (obj->type == 3 && obj->str
        && strncmp(obj->str, OBJ_PREFIX, strlen(OBJ_PREFIX)) == 0) {
        char cls[MAX_CLASS_NAME_LEN];
        cls[0] = '\0';
        dv_get_class_name(obj, cls, sizeof(cls));
        if (cls[0] && dv_find_method(cls, field_name)) return 1;
    }
    return 0;
}

/* ================================================================
 * 函数值一等类型（R118-A）
 *
 * 原生腿此前没有一等函数值：段名只能被直接调用（按名查 @_seg_<safe>），
 * 不能「存进变量、当参数传递、随后调用」。事件总线.处理器 / 内置核心列表.谓词·变换
 * 正是这个用法 → 此前一律 明确拒绝。现引入 LV_TYPE_FUNCTION：
 *   - dv_make_function_value：把段入口指针 + 捕获环境封进 DvClosure（str 存 DvClosure*）。
 *   - dv_call_value：运行期查类型，是函数则从 DvClosure 解出 fn_ptr 跳入口；
 *     不是则抛 NotImplementedError（文案含类型名）。
 *   - dv_throw_not_callable：反例路径，由 codegen 在类型!=FUNCTION 分支调用。
 * 不允许静默降级：非函数值被当函数调用必须响亮报错，与转译腿 Python 语义一致。
 *
 * R129-E（闭包地基 Step 1）：新增 env 参数承载捕获环境。env=NULL 表示普通段函数，
 * 行为与 E 线之前完全一致（向后兼容）；段函数签名本轮不变（env 只存着，R130 才透传）。
 * ================================================================ */

void dv_make_function_value(LightValue* result, void* fn_ptr, LightValue* env) {
    if (!result) return;
    dv_null(result);
    DvClosure* clo = (DvClosure*)malloc(sizeof(DvClosure));
    if (!clo) {
        /* malloc 失败：置为 NULL 类型并返回，避免未定义行为（极端路径） */
        result->type = 0;
        result->str = NULL;
        return;
    }
    clo->fn_ptr = fn_ptr;
    clo->env = env;
    result->type = LV_TYPE_FUNCTION;
    result->str = (char*)clo;
}

void dv_throw_not_callable(LightValue* fv) {
    fv = dv_deref(fv);   /* 字典/列表索引取值是 REF，先解引用看真实类型 */
    char tn[64];
    tn[0] = '\0';
    dv_get_type_name(fv, tn, sizeof(tn));
    char buf[256];
    snprintf(buf, sizeof(buf),
             "变量持有 %s 类型的值，不能作为函数调用（需要函数/段）", tn);
    LightValue exc;
    dv_create_exception_with_cause(&exc, "NotImplementedError", buf, NULL);
    dv_throw_exception(&exc);
}

/* T-0956：一等类值（LV_TYPE_CLASS）。类名字符串驻留：一次分配、永不释放，
 * 值拷贝/容器存放/跨帧传递都只复制指针，无析构/双 free 风险。 */
static char* g_class_value_intern[512];
static int g_class_value_intern_n = 0;

static const char* dv_intern_class_name(const char* name) {
    if (!name) name = "";
    for (int i = 0; i < g_class_value_intern_n; i++) {
        if (strcmp(g_class_value_intern[i], name) == 0) return g_class_value_intern[i];
    }
    if (g_class_value_intern_n >= 512) return name;  /* 极端超出：只读常量兜底 */
    char* dup = dv_strdup(name);
    if (!dup) return name;
    g_class_value_intern[g_class_value_intern_n++] = dup;
    return dup;
}

void dv_new_class_value(LightValue* result, const char* class_name) {
    if (!result) return;
    dv_null(result);
    result->type = LV_TYPE_CLASS;
    result->str = (char*)dv_intern_class_name(class_name ? class_name : "");
}

/* 动态类构造：与 codegen `_gen_typed_class_instantiation` 同口径——
 * dv_class_new_named 建实例 → 探测构造方法（构造/初始化/构/类名）→
 * dv_call_method 调构造并回写实例（构造可能改写/回填字段）。 */
static void dv_instantiate_class_dynamic(LightValue* result, const char* class_name,
                                         LightValue* args, int num_args) {
    if (!result) return;
    if (!class_name || !class_name[0]) { dv_null(result); return; }
    dv_class_new_named(result, class_name);

    const char* ctor = NULL;
    static const char* kCtorNames[] = { "构造", "初始化", "构" };
    for (int i = 0; i < 3; i++) {
        if (dv_find_method(class_name, kCtorNames[i])) { ctor = kCtorNames[i]; break; }
    }
    if (!ctor && dv_find_method(class_name, class_name)) ctor = class_name;
    if (!ctor) return;

    LightValue obj_slot;
    dv_null(&obj_slot);
    dv_clone(&obj_slot, result);
    LightValue ctor_res;
    dv_null(&ctor_res);
    dv_call_method(&ctor_res, &obj_slot, ctor, args, num_args);
    dv_free(result);
    dv_clone(result, &obj_slot);
    dv_free(&obj_slot);
    dv_free(&ctor_res);
}

void dv_call_value(LightValue* result, LightValue* fv, LightValue* args, int num_args) {
    if (!result) return;
    dv_null(result);
    fv = dv_deref(fv);   /* REF 解引用（codegen 已解引用，这里兜底） */
    if (fv && fv->type == LV_TYPE_CLASS && fv->str) {
        dv_instantiate_class_dynamic(result, fv->str, args, num_args);
        return;
    }
    if (!fv || fv->type != LV_TYPE_FUNCTION) {
        /* 防御：理论上 codegen 已在类型检查分支拦截，这里兜底抛错 */
        dv_throw_not_callable(fv);
        return;
    }
    /* R129-E：从 DvClosure 取出 fn_ptr（env 本轮暂不透传，R130 才用） */
    DvClosure* clo = (DvClosure*)(fv->str);
    DvSegFunc fn = (DvSegFunc)(clo->fn_ptr);
    /* R130-A：把 DvClosure.env 作为第 4 参透传给段入口。
     * 普通顶层段 env==NULL（dv_make_function_value 时未捕获），入口跳过解包，
     * 行为与 R129-E 之前完全一致（向后兼容）。 */
    fn(result, args, num_args, clo->env);
}

/* getattr(对象, "名", 默认) —— 三参带默认值形态。
 * 取不到成员返回 默认 而不是报错（对标 CPython getattr 三参）。
 * def 为 NULL 表示两参形态：缺失时返回 空（CPython 是抛 AttributeError，
 * 差异已登记）。 */
void dv_getattr_default(LightValue* result, LightValue* obj, const char* name, LightValue* def) {
    if (!result) return;
    obj = dv_deref(obj);
    if (obj && name && dv_r117_obj_has_member(obj, name)) {
        dv_class_get_member(result, obj, name);
        return;
    }
    if (def) dv_clone(result, dv_deref(def));
    else dv_null(result);
}

/* T-1072：取可选(容器, 键[, 默认]) —— 对齐 stdlib/builtins.py:2179：
 *   dict → get(键, 默认)；其它 → getattr(容器, 键, 默认)；任何失败路径回落默认。
 *
 * 键按「类型 + 值」匹配（字符串键只匹配字符串键、整数键只匹配整数键），
 * 避免把 {"0": v} 的字符串键与整数键 0 混为一谈（Python 语义）。
 * 非字符串键访问对象成员按「取不到」处理（Python getattr 对非 str 键抛 TypeError
 * → 被 取可选 的 except 吞掉返回默认），不崩溃。
 * 返回值 / 默认值均按原类型返回（假/0/空 等假值不会被替换成默认）。
 * def 传 NULL 或 type==0 时缺省返回 空，对齐 Python 默认参数 默认=None。 */
static int64_t dv_take_optional_dict_find(LightValue* dict, LightValue* key) {
    if (!dict || dict->type != 7 || !dict->list_data || !key) return -1;
    key = dv_deref(key);
    if (!key) return -1;
    if (key->type == 3) {
        const char* ks = key->str ? key->str : "";
        for (int64_t i = 0; i < dict->list_size; i++) {
            LightValue* sk = dict->list_data[2 * i];
            if (!sk) continue;
            sk = dv_deref(sk);
            if (!sk || sk->type != 3) continue;
            const char* ss = sk->str ? sk->str : "";
            if (strcmp(ss, ks) == 0) return i;
        }
    } else if (key->type == 1) {
        for (int64_t i = 0; i < dict->list_size; i++) {
            LightValue* sk = dict->list_data[2 * i];
            if (!sk) continue;
            sk = dv_deref(sk);
            if (sk && sk->type == 1 && sk->i64 == key->i64) return i;
        }
    }
    return -1;
}

void dv_take_optional(LightValue* result, LightValue* container, LightValue* key, LightValue* def) {
    if (!result) return;
    LightValue* defv = def ? dv_deref(def) : NULL;
    container = container ? dv_deref(container) : NULL;
    key = key ? dv_deref(key) : NULL;

    /* 字典/映射：键存在即返回对应值（值本身为 假/0/空 也照原样返回，不回落默认） */
    if (container && container->type == 7 && key) {
        int64_t idx = dv_take_optional_dict_find(container, key);
        if (idx >= 0) {
            LightValue* stored_val = container->list_data[2 * idx + 1];
            if (stored_val) {
                /* 与 dv_dict_get 一致：返回指向内部存储值的 REF，保留可写回语义 */
                result->type = 8;
                result->i64 = 0;
                result->f64 = 0.0;
                result->str = (char*)stored_val;
                result->boolean = 0;
                result->list_size = 0;
                result->list_capacity = 0;
                result->list_data = NULL;
                return;
            }
        }
    } else if (container && key && key->type == 3 && key->str &&
               dv_r117_obj_has_member(container, key->str)) {
        /* 非字典对象（类实例）：成员存在则返回成员值；字符串/列表/整数等无该成员 */
        dv_class_get_member(result, container, key->str);
        return;
    }

    /* 缺键 / 取不到 / 类型不符：原样返回默认值（不转字符串） */
    if (defv && defv->type != 0) {
        dv_clone(result, defv);
    } else {
        dv_null(result);
    }
}

/* 随机字节(n) —— 对齐 stdlib/builtins.py:随机字节（os.urandom）。
 * 原生腿没有一等 bytes 类型，字节序列用「元素为 0..255 整数的列表」表示
 * （与 stdlib/内置核心系统.light 随机UUID 的 `字节组[i]` 用法同口径）。
 *
 * ⚠️ 已知差异（已登记）：熵源是 MT19937（dv_rand_genrand），**不是密码学安全**
 * 的 os.urandom。用于 UUID / nonce 时强度低于转译腿。 */
void dv_random_bytes(LightValue* result, int64_t n) {
    if (!result) return;
    dv_list_new(result);
    if (n <= 0) return;
    if (n > 1048576) n = 1048576;   /* 防御：避免误传巨大 n 拖死进程 */
    for (int64_t i = 0; i < n; i++) {
        LightValue b;
        dv_int(&b, (int64_t)(dv_rand_genrand() & 0xFFu));
        dv_list_append(result, result, &b);
        dv_free(&b);
    }
}

/* 字符串(值[, 编码]) —— 对齐转译腿 code_generator.py:426 `'字符串': 'str'`。
 * 两参形态在 CPython 是 bytes.decode(编码)：原生腿无 bytes 类型，字节序列用
 * 「整数列表」表示，故两参且实参是列表时按 UTF-8 逐字节解码成字符串。
 * 其余（含一参）走 dv_to_string，与 `转文本` 同口径。 */
void dv_decode_str(LightValue* result, LightValue* v, const char* enc) {
    if (!result) return;
    if (!v) { dv_str(result, ""); return; }
    v = dv_deref(v);
    (void)enc;  /* 原生腿内部一律 UTF-8 字节流，编码名目前只做接受不做转换 */
    /* T-0609：bytes → str（UTF-8 字节流原样搬；内嵌 NUL 仍按 C 串截断，已登记边界）。 */
    if (v->type == LV_TYPE_BYTES && v->str) {
        dv_str(result, v->str);
        return;
    }
    if (v->type == 4 && v->list_data && v->list_size > 0) {
        size_t n = (size_t)v->list_size;
        char* buf = (char*)malloc(n + 1);
        if (!buf) { dv_str(result, ""); return; }
        for (int64_t i = 0; i < v->list_size; i++) {
            LightValue* e = v->list_data[i];
            int64_t b = e ? dv_to_i64(e) : 0;
            buf[i] = (char)(b & 0xFF);
        }
        buf[n] = '\0';
        dv_str(result, buf);
        free(buf);
        return;
    }
    if (v->type == 4) { dv_str(result, ""); return; }
    char* s = dv_to_string(v);
    dv_str(result, s ? s : "");
    if (s) dv_buf_free_raw(s);
}

/* 副本(x) / 浅拷贝(x) —— 对齐 stdlib/内置核心列表.light:副本：
 *   dict → 新字典，键值照搬；list → 新列表，元素照搬；其它 → 原样返回。
 *
 * ⚠️ 不能直接复用 dv_clone：它的 DICT 分支**共享 list_data 指针**（为的是让
 * 字典值可被原地修改），副本与原字典会互相污染，正是 副本 要避免的行为。
 * 故字典在此另走一遍「新建 + 逐键 dv_dict_set」。 */
void dv_shallow_copy(LightValue* result, LightValue* v) {
    if (!result) return;
    if (!v) { dv_null(result); return; }
    v = dv_deref(v);
    if (v->type == 7 && v->list_data) {
        dv_dict_new(result);
        for (int64_t i = 0; i < v->list_size; i++) {
            LightValue* k = v->list_data[2 * i];
            LightValue* val = v->list_data[2 * i + 1];
            if (!k) continue;
            if (!val) { LightValue nul; dv_null(&nul); dv_dict_set(result, result, k, &nul); dv_free(&nul); continue; }
            dv_dict_set(result, result, k, val);
        }
        return;
    }
    dv_clone(result, v);
}
/* ================================================================
 * R148-A：JSON 内部级联解耦 —— C 层 JSON 解析/序列化原语
 * 语义严格对齐 stdlib/JSON核心.light（纯光明递归下降实现），
 * 供 codegen_typed.py 注册 解析JSON / 序列化JSON / 美化JSON 三内置。
 * ================================================================ */

/* ---- 内部：可增长字符串缓冲（仅本次 JSON 使用，非公共 API） ---- */
typedef struct {
    char*  data;
    size_t len;
    size_t cap;
} DvStrBuf;

static void dv_sb_init(DvStrBuf* sb) {
    sb->cap = 64;
    sb->len = 0;
    sb->data = (char*)malloc(sb->cap + 1);
    if (sb->data) sb->data[0] = '\0';
}

static void dv_sb_reserve(DvStrBuf* sb, size_t extra) {
    if (!sb->data) { dv_sb_init(sb); }
    if (sb->len + extra + 1 > sb->cap) {
        while (sb->len + extra + 1 > sb->cap) sb->cap *= 2;
        char* nd = (char*)realloc(sb->data, sb->cap + 1);
        if (nd) sb->data = nd;
    }
}

static void dv_sb_putc(DvStrBuf* sb, char c) {
    dv_sb_reserve(sb, 1);
    sb->data[sb->len++] = c;
    sb->data[sb->len] = '\0';
}

static void dv_sb_puts(DvStrBuf* sb, const char* s) {
    if (!s) return;
    size_t n = strlen(s);
    dv_sb_reserve(sb, n);
    memcpy(sb->data + sb->len, s, n);
    sb->len += n;
    sb->data[sb->len] = '\0';
}

static void dv_sb_putn(DvStrBuf* sb, const char* s, size_t n) {
    dv_sb_reserve(sb, n);
    memcpy(sb->data + sb->len, s, n);
    sb->len += n;
    sb->data[sb->len] = '\0';
}

static void dv_sb_free(DvStrBuf* sb) {
    if (sb->data) { free(sb->data); sb->data = NULL; }
    sb->len = sb->cap = 0;
}

/* ---- 内部：JSON 序列化（indent < 0 = 紧凑；>= 0 = 换行缩进） ---- */
/* strict=1：不可序列化类型抛 运行时错误（序列化JSON 的语义，对齐 JSON核心.light）；
   strict=0：不可序列化类型回落 dv_to_string（转字符串 的语义 —— src 腿 容器发JSON
   在 except 里退回 str(值)，转字符串 出现在日志/错误消息拼接上，不能因容器里混了
   个对象就抛错把原始故障盖掉）。 */
static void dv_json_serialize_value(DvStrBuf* sb, LightValue* v, int indent, int level,
                                    int strict);

/* 转义字符串并加双引号（对齐 JSON核心.light 编码字符串 + json.dumps ensure_ascii=False） */
static void dv_json_escape_str(DvStrBuf* sb, const char* s) {
    static const char hex[] = "0123456789abcdef";
    dv_sb_putc(sb, '"');
    if (s) {
        const unsigned char* p = (const unsigned char*)s;
        while (*p) {
            unsigned char c = *p++;
            switch (c) {
                case '"':  dv_sb_puts(sb, "\\\""); break;
                case '\\': dv_sb_puts(sb, "\\\\"); break;
                case '\n': dv_sb_puts(sb, "\\n"); break;
                case '\r': dv_sb_puts(sb, "\\r"); break;
                case '\t': dv_sb_puts(sb, "\\t"); break;
                case 8:    dv_sb_puts(sb, "\\b"); break;
                case 12:   dv_sb_puts(sb, "\\f"); break;
                default:
                    if (c < 0x20) {
                        /* 其余控制符发 \u00xx（对齐 json.dumps ensure_ascii=False） */
                        dv_sb_puts(sb, "\\u00");
                        dv_sb_putc(sb, hex[(c >> 4) & 0xF]);
                        dv_sb_putc(sb, hex[c & 0xF]);
                    } else {
                        dv_sb_putc(sb, (char)c);
                    }
            }
        }
    }
    dv_sb_putc(sb, '"');
}

/* 浮点表示（对齐 JSON核心.light 编码浮点：NaN / Infinity / -Infinity / str） */
static void dv_json_float_repr(DvStrBuf* sb, double x) {
    if (x != x) { dv_sb_puts(sb, "NaN"); return; }
    if (x == HUGE_VAL) { dv_sb_puts(sb, "Infinity"); return; }
    if (x == -HUGE_VAL) { dv_sb_puts(sb, "-Infinity"); return; }
    char buf[64];
    /* Python repr / json.dumps 用最短往返表示；C 无内建算法，用递进精度逼近：
       %.15g 通常够（IEEE double 保证 15 位往返），不够再升 16/17 位，strtod 回读验证。 */
    int prec;
    int chosen = 0;
    for (prec = 15; prec <= 17; prec++) {
        snprintf(buf, sizeof(buf), "%.*g", prec, x);
        if (strtod(buf, NULL) == x) { chosen = 1; break; }
    }
    if (!chosen) snprintf(buf, sizeof(buf), "%.17g", x);
    /* 整数值浮点（-1250.0）补 .0，对齐 Python repr；非科学计数、非特殊值才补。 */
    if (!strchr(buf, '.') && !strchr(buf, 'e') && !strchr(buf, 'E') &&
        !strchr(buf, 'n') && !strchr(buf, 'N')) {
        strncat(buf, ".0", sizeof(buf) - strlen(buf) - 1);
    }
    dv_sb_puts(sb, buf);
}

/* 字典键转文本（对齐 JSON核心.light 键转文本：str 原样、int/float/bool/null 转字面量） */
static void dv_json_key_text(DvStrBuf* sb, LightValue* k) {
    if (!k) { dv_sb_puts(sb, "null"); return; }
    k = dv_deref(k);
    switch (k->type) {
        case 0:  dv_sb_puts(sb, "null"); return;
        case 1: { char buf[32]; snprintf(buf, sizeof(buf), "%lld", (long long)k->i64); dv_sb_puts(sb, buf); return; }
        case 2:  dv_json_float_repr(sb, k->f64); return;
        case 5:  dv_sb_puts(sb, k->boolean ? "true" : "false"); return;
        case 3:  dv_sb_puts(sb, k->str ? k->str : ""); return;
        default: dv_sb_puts(sb, k->str ? k->str : ""); return;
    }
}

/* 重复 indent*count 个空格（缩进用） */
static void dv_json_repeat_spaces(DvStrBuf* sb, int count) {
    if (count <= 0) return;
    if (count > 1000) count = 1000;   /* 防御极端缩进 */
    for (int i = 0; i < count; i++) dv_sb_putc(sb, ' ');
}

/* 递归序列化一个值 */
static void dv_json_serialize_value(DvStrBuf* sb, LightValue* v, int indent, int level,
                                    int strict) {
    if (!v) { dv_sb_puts(sb, "null"); return; }
    v = dv_deref(v);
    switch (v->type) {
        case 0:  dv_sb_puts(sb, "null"); break;
        case 5:  dv_sb_puts(sb, v->boolean ? "true" : "false"); break;
        case 1: { char buf[32]; snprintf(buf, sizeof(buf), "%lld", (long long)v->i64); dv_sb_puts(sb, buf); break; }
        case 2:  dv_json_float_repr(sb, v->f64); break;
        case 3:  dv_json_escape_str(sb, v->str ? v->str : ""); break;
        case 23: /* tuple 当数组（对齐 JSON核心.light type()==tuple） */
        case 4: {
            int n = v->list_size;
            if (n == 0) { dv_sb_puts(sb, "[]"); break; }
            dv_sb_putc(sb, '[');
            for (int i = 0; i < n; i++) {
                if (i > 0) {
                    if (indent >= 0) { dv_sb_putc(sb, ','); }
                    else { dv_sb_puts(sb, ", "); }
                }
                if (indent >= 0) {
                    dv_sb_putc(sb, '\n');
                    dv_json_repeat_spaces(sb, indent * (level + 1));
                }
                LightValue* item = v->list_data ? v->list_data[i] : NULL;
                dv_json_serialize_value(sb, item, indent, level + 1, strict);
            }
            if (indent >= 0) {
                dv_sb_putc(sb, '\n');
                dv_json_repeat_spaces(sb, indent * level);
            }
            dv_sb_putc(sb, ']');
            break;
        }
        case 7: {
            int n = v->list_size;
            if (n == 0) { dv_sb_puts(sb, "{}"); break; }
            dv_sb_putc(sb, '{');
            for (int i = 0; i < n; i++) {
                if (i > 0) {
                    if (indent >= 0) { dv_sb_putc(sb, ','); }
                    else { dv_sb_puts(sb, ", "); }
                }
                if (indent >= 0) {
                    dv_sb_putc(sb, '\n');
                    dv_json_repeat_spaces(sb, indent * (level + 1));
                }
                LightValue* k = v->list_data ? v->list_data[2 * i] : NULL;
                LightValue* val = v->list_data ? v->list_data[2 * i + 1] : NULL;
                /* 键先按 json 口径转文本，再统一转义为字符串 */
                DvStrBuf kb; dv_sb_init(&kb);
                dv_json_key_text(&kb, k);
                dv_json_escape_str(sb, kb.data ? kb.data : "");
                dv_sb_free(&kb);
                dv_sb_puts(sb, ": ");
                dv_json_serialize_value(sb, val, indent, level + 1, strict);
            }
            if (indent >= 0) {
                dv_sb_putc(sb, '\n');
                dv_json_repeat_spaces(sb, indent * level);
            }
            dv_sb_putc(sb, '}');
            break;
        }
        default: {
            /* 宽松模式（转字符串 走这条）：不可 JSON 化的值（类实例 / 函数等）回落
             * dv_to_string，与 src 腿 `容器发JSON` 的 except 兜底同义 —— 只是不整段
             * 退化（同容器里其它可序列化元素仍按 JSON 口径输出）。 */
            if (!strict) {
                char* txt = dv_to_string_depth(v, level + 1);
                if (txt) { dv_sb_puts(sb, txt); dv_buf_free_raw(txt); }
                else { dv_sb_puts(sb, "null"); }
                break;
            }
            /* 非容器类型：抛 运行时错误（对齐 JSON核心.light 编码值默认分支）。
             * dv_class_set_member 签名 (obj, const char* field_name, LightValue* value)；
             * dv_throw_exception 实际 longjmp，调用后的 IR 不真正执行。 */
            LightValue ex; dv_null(&ex);
            dv_class_new_named(&ex, "运行时错误");
            const char* msg = "JSON 序列化失败: 无法序列化的类型";
            LightValue mv; memset(&mv, 0, sizeof(mv)); mv.type = 3; mv.str = dv_strdup(msg);
            dv_class_set_member(&ex, "消息", &mv);
            dv_free(&mv);
            dv_throw_exception(&ex);
            dv_sb_puts(sb, "null");
            break;
        }
    }
}


/* ---- 内部：JSON 递归下降解析器 ---- */
typedef struct {
    const char* text;
    size_t      pos;
    size_t      len;
} DvJsonParser;

/* 抛 运行时错误（对齐 JSON核心.light：运行时错误("JSON 解析失败: …")） */
static void dv_json_parse_error(DvJsonParser* p, const char* why) {
    (void)p;
    LightValue ex; dv_null(&ex);
    dv_class_new_named(&ex, "运行时错误");
    char msg[512];
    snprintf(msg, sizeof(msg), "JSON 解析失败: %s", why ? why : "未知错误");
    LightValue mv; memset(&mv, 0, sizeof(mv)); mv.type = 3; mv.str = dv_strdup(msg);
    dv_class_set_member(&ex, "消息", &mv);
    dv_free(&mv);
    dv_throw_exception(&ex);
}

static void dv_json_p_skip_ws(DvJsonParser* p) {
    while (p->pos < p->len) {
        char c = p->text[p->pos];
        if (c == ' ' || c == '\n' || c == '\r' || c == '\t') p->pos++;
        else break;
    }
}

static int dv_json_p_cur(DvJsonParser* p) {
    if (p->pos >= p->len) return -1;
    return (unsigned char)p->text[p->pos];
}

/* 将 Unicode 码点编码为 UTF-8 追加到 DvStrBuf（0..0x10FFFF 合法范围） */
static void dv_json_utf8_append(DvStrBuf* sb, uint32_t cp) {
    if (cp < 0x80) {
        dv_sb_putc(sb, (char)cp);
    } else if (cp < 0x800) {
        dv_sb_putc(sb, (char)(0xC0 | (cp >> 6)));
        dv_sb_putc(sb, (char)(0x80 | (cp & 0x3F)));
    } else if (cp < 0x10000) {
        dv_sb_putc(sb, (char)(0xE0 | (cp >> 12)));
        dv_sb_putc(sb, (char)(0x80 | ((cp >> 6) & 0x3F)));
        dv_sb_putc(sb, (char)(0x80 | (cp & 0x3F)));
    } else {
        dv_sb_putc(sb, (char)(0xF0 | (cp >> 18)));
        dv_sb_putc(sb, (char)(0x80 | ((cp >> 12) & 0x3F)));
        dv_sb_putc(sb, (char)(0x80 | ((cp >> 6) & 0x3F)));
        dv_sb_putc(sb, (char)(0x80 | (cp & 0x3F)));
    }
}

/* 读 4 位十六进制（\uXXXX）；失败返回 -1 */
static int dv_json_p_hex4(DvJsonParser* p) {
    if (p->pos + 4 > p->len) return -1;
    int val = 0;
    for (int i = 0; i < 4; i++) {
        char c = p->text[p->pos + i];
        int v;
        if (c >= '0' && c <= '9') v = c - '0';
        else if (c >= 'a' && c <= 'f') v = c - 'a' + 10;
        else if (c >= 'A' && c <= 'F') v = c - 'A' + 10;
        else return -1;
        val = val * 16 + v;
    }
    p->pos += 4;
    return val;
}

/* 期望字面量（true/false/null） */
static int dv_json_p_expect_word(DvJsonParser* p, const char* word) {
    size_t n = strlen(word);
    if (p->pos + n > p->len) return 0;
    if (strncmp(p->text + p->pos, word, n) != 0) return 0;
    p->pos += n;
    return 1;
}

/* 解析字符串：返回 LightValue（str），失败抛异常 */
static LightValue dv_json_p_string(DvJsonParser* p) {
    LightValue out; memset(&out, 0, sizeof(out)); out.type = 0;
    if (dv_json_p_cur(p) != '"') { dv_json_parse_error(p, "期望字符串起始双引号"); return out; }
    p->pos++;   /* 越过 " */
    DvStrBuf sb; dv_sb_init(&sb);
    while (1) {
        if (p->pos >= p->len) { dv_sb_free(&sb); dv_json_parse_error(p, "字符串未闭合"); return out; }
        unsigned char c = (unsigned char)p->text[p->pos];
        if (c == '"') { p->pos++; break; }
        if (c < 0x20) { dv_sb_free(&sb); dv_json_parse_error(p, "字符串内禁裸控制符"); return out; }
        if (c == '\\') {
            p->pos++;
            if (p->pos >= p->len) { dv_sb_free(&sb); dv_json_parse_error(p, "转义序列未闭合"); return out; }
            char e = p->text[p->pos];
            p->pos++;
            switch (e) {
                case '"':  dv_sb_putc(&sb, '"'); break;
                case '\\': dv_sb_putc(&sb, '\\'); break;
                case '/':  dv_sb_putc(&sb, '/'); break;
                case 'b':  dv_sb_putc(&sb, '\b'); break;
                case 'f':  dv_sb_putc(&sb, '\f'); break;
                case 'n':  dv_sb_putc(&sb, '\n'); break;
                case 'r':  dv_sb_putc(&sb, '\r'); break;
                case 't':  dv_sb_putc(&sb, '\t'); break;
                case 'u': {
                    int cp = dv_json_p_hex4(p);
                    if (cp < 0) { dv_sb_free(&sb); dv_json_parse_error(p, "非法 \\u 转义"); return out; }
                    if (cp >= 0xD800 && cp <= 0xDBFF) {
                        /* 高位代理：必须紧跟 \uDC00..\uDFFF 低位 */
                        if (p->pos + 1 < p->len && p->text[p->pos] == '\\' && p->text[p->pos+1] == 'u') {
                            p->pos += 2;
                            int lo = dv_json_p_hex4(p);
                            if (lo < 0 || lo < 0xDC00 || lo > 0xDFFF) {
                                dv_sb_free(&sb); dv_json_parse_error(p, "非法代理对"); return out;
                            }
                            cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                        } else {
                            dv_sb_free(&sb); dv_json_parse_error(p, "非法代理对"); return out;
                        }
                    } else if (cp >= 0xDC00 && cp <= 0xDFFF) {
                        dv_sb_free(&sb); dv_json_parse_error(p, "孤立低位代理"); return out;
                    }
                    dv_json_utf8_append(&sb, (uint32_t)cp);
                    break;
                }
                default:
                    dv_sb_free(&sb); dv_json_parse_error(p, "非法转义符"); return out;
            }
        } else {
            dv_sb_putc(&sb, (char)c);
            p->pos++;
        }
    }
    memset(&out, 0, sizeof(out));
    out.type = 3;
    /* R162-A（L-217 收口）：DvStrBuf 是裸 malloc 的**内部**缓冲，不能直接当
     * LightValue.str 逃逸 —— 逃逸值必须带头，否则 dv_free → dv_buf_free 读
     * `s-24` 的 magic 就是越界读（Linux/glibc 实测 SIGSEGV：解析响应后的
     * 中文字段一释放就崩）。故复制进带头缓冲，原缓冲按 sb_free 归还。 */
    {
        const char* src = sb.data ? sb.data : "";
        size_t n = strlen(src) + 1;
        out.str = dv_owned_alloc(n);
        if (out.str) memcpy(out.str, src, n);
        dv_sb_free(&sb);
    }
    return out;
}

/* 解析数字：严格 JSON（禁前导零、需至少一位数字）；返回 LightValue */
static LightValue dv_json_p_number(DvJsonParser* p) {
    LightValue out; memset(&out, 0, sizeof(out)); out.type = 0;
    size_t start = p->pos;
    int is_float = 0;
    if (p->pos < p->len && p->text[p->pos] == '-') p->pos++;
    if (p->pos >= p->len) { dv_json_parse_error(p, "数字不完整"); return out; }
    /* 整数部分：禁前导零（除非就是 0） */
    if (p->text[p->pos] == '0') {
        p->pos++;
    } else if (p->text[p->pos] >= '1' && p->text[p->pos] <= '9') {
        while (p->pos < p->len && p->text[p->pos] >= '0' && p->text[p->pos] <= '9') p->pos++;
    } else {
        dv_json_parse_error(p, "非法数字起始"); return out;
    }
    /* 小数部分 */
    if (p->pos < p->len && p->text[p->pos] == '.') {
        is_float = 1;
        p->pos++;
        if (p->pos >= p->len || p->text[p->pos] < '0' || p->text[p->pos] > '9') {
            dv_json_parse_error(p, "小数部分缺少数字"); return out;
        }
        while (p->pos < p->len && p->text[p->pos] >= '0' && p->text[p->pos] <= '9') p->pos++;
    }
    /* 指数部分 */
    if (p->pos < p->len && (p->text[p->pos] == 'e' || p->text[p->pos] == 'E')) {
        is_float = 1;
        p->pos++;
        if (p->pos < p->len && (p->text[p->pos] == '+' || p->text[p->pos] == '-')) p->pos++;
        if (p->pos >= p->len || p->text[p->pos] < '0' || p->text[p->pos] > '9') {
            dv_json_parse_error(p, "指数部分缺少数字"); return out;
        }
        while (p->pos < p->len && p->text[p->pos] >= '0' && p->text[p->pos] <= '9') p->pos++;
    }
    size_t end = p->pos;
    if (end == start) { dv_json_parse_error(p, "空数字"); return out; }
    char buf[128];
    size_t n = end - start;
    if (n >= sizeof(buf)) n = sizeof(buf) - 1;
    memcpy(buf, p->text + start, n);
    buf[n] = '\0';
    if (is_float) {
        dv_float(&out, strtod(buf, NULL));
    } else {
        dv_int(&out, strtoll(buf, NULL, 10));
    }
    return out;
}

static LightValue dv_json_p_value(DvJsonParser* p);

/* 解析对象 { "k": v, ... } */
static LightValue dv_json_p_object(DvJsonParser* p) {
    LightValue out; memset(&out, 0, sizeof(out));
    dv_dict_new(&out);
    p->pos++;   /* 越过 { */
    dv_json_p_skip_ws(p);
    if (dv_json_p_cur(p) == '}') { p->pos++; return out; }
    while (1) {
        dv_json_p_skip_ws(p);
        if (dv_json_p_cur(p) != '"') {
            dv_free(&out); dv_json_parse_error(p, "对象键必须是双引号字符串"); return out;
        }
        LightValue key = dv_json_p_string(p);
        dv_json_p_skip_ws(p);
        if (dv_json_p_cur(p) != ':') {
            dv_free(&key); dv_free(&out); dv_json_parse_error(p, "对象缺少冒号"); return out;
        }
        p->pos++;   /* 越过 : */
        dv_json_p_skip_ws(p);
        LightValue val = dv_json_p_value(p);
        dv_dict_set(&out, &out, &key, &val);
        dv_free(&key); dv_free(&val);
        dv_json_p_skip_ws(p);
        int c = dv_json_p_cur(p);
        if (c == ',') { p->pos++; continue; }
        if (c == '}') { p->pos++; break; }
        dv_free(&out); dv_json_parse_error(p, "对象键值对未正确结束"); return out;
    }
    return out;
}

/* 解析数组 [ v, ... ] */
static LightValue dv_json_p_array(DvJsonParser* p) {
    LightValue out; memset(&out, 0, sizeof(out));
    dv_list_new(&out);
    p->pos++;   /* 越过 [ */
    dv_json_p_skip_ws(p);
    if (dv_json_p_cur(p) == ']') { p->pos++; return out; }
    while (1) {
        dv_json_p_skip_ws(p);
        LightValue val = dv_json_p_value(p);
        dv_list_append(&out, &out, &val);
        /* dv_list_append 内部 dv_clone 对容器浅拷贝，共享 list_data；
           此处不可 dv_free(&val)，否则 list 内元素 list_data 悬空。 */
        dv_json_p_skip_ws(p);
        int c = dv_json_p_cur(p);
        if (c == ',') { p->pos++; continue; }
        if (c == ']') { p->pos++; break; }
        dv_free(&out); dv_json_parse_error(p, "数组元素未正确结束"); return out;
    }
    return out;
}

/* 解析一个值（递归下降入口） */
static LightValue dv_json_p_value(DvJsonParser* p) {
    LightValue out; memset(&out, 0, sizeof(out)); out.type = 0;
    dv_json_p_skip_ws(p);
    int c = dv_json_p_cur(p);
    if (c == '{') return dv_json_p_object(p);
    if (c == '[') return dv_json_p_array(p);
    if (c == '"') return dv_json_p_string(p);
    if (c == 't') { if (dv_json_p_expect_word(p, "true")) { dv_bool(&out, 1); return out; } dv_json_parse_error(p, "非法字面量"); return out; }
    if (c == 'f') { if (dv_json_p_expect_word(p, "false")) { dv_bool(&out, 0); return out; } dv_json_parse_error(p, "非法字面量"); return out; }
    if (c == 'n') { if (dv_json_p_expect_word(p, "null")) { dv_null(&out); return out; } dv_json_parse_error(p, "非法字面量"); return out; }
    if (c == '-' || (c >= '0' && c <= '9')) return dv_json_p_number(p);
    {
        char why[32];
        if (c >= 0x20 && c < 0x7F) snprintf(why, sizeof(why), "非法字符 '%c'", (char)c);
        else snprintf(why, sizeof(why), "非法字符 0x%02X", (c & 0xFF));
        dv_json_parse_error(p, why);
    }
    return out;
}

/* ================================================================
 * 公开 API：dv_json_parse / dv_json_serialize / dv_json_serialize_pretty
 * 供 codegen_typed.py 注册 解析JSON / 序列化JSON / 美化JSON。
 * ================================================================ */

/* 解析 JSON 字符串为光明值（严格 JSON；失败抛 运行时错误） */
void dv_json_parse(LightValue* result, LightValue* text) {
    if (!result) return;
    if (!text) { dv_null(result); return; }
    text = dv_deref(text);
    if (text->type != 3) { dv_null(result); dv_json_parse_error(NULL, "入参必须是字符串"); return; }
    const char* s = text->str ? text->str : "";
    DvJsonParser p;
    p.text = s;
    p.pos = 0;
    p.len = strlen(s);
    dv_json_p_skip_ws(&p);
    if (p.pos >= p.len) { dv_null(result); dv_json_parse_error(&p, "空输入"); return; }
    LightValue val = dv_json_p_value(&p);
    dv_json_p_skip_ws(&p);
    if (p.pos < p.len) {
        dv_free(&val);
        dv_json_parse_error(&p, "尾部多余内容");
        return;
    }
    if (result != &val) dv_deep_clone(result, &val);
    dv_free(&val);
}

/* 紧凑序列化（对齐 JSON核心.light 序列化；缩进 < 0） */
void dv_json_serialize(LightValue* result, LightValue* value) {
    if (!result) return;
    DvStrBuf sb; dv_sb_init(&sb);
    dv_json_serialize_value(&sb, value, -1, 0, 1);
    /* R161-B（L-217，P4 路径）：序列化结果是**临时值** → 临时表（不走 dv_str——
     * dv_str 的分配还被 JSON 解析/容器插入等**需长期存活**的路径共用）。 */
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->boolean = 0;
    result->str = dv_tmp_strdup(sb.data ? sb.data : "");
    dv_sb_free(&sb);
}

/* 转字符串 的容器口径（L-072 / dual-leg parity）：与 dv_json_serialize 同一套 JSON
 * 规则（双引号 / 中文不转义 / 紧凑），区别只在 strict=0：不可 JSON 化的元素回落
 * dv_to_string，不抛错。src 腿 `内置核心转换.转字符串` 对 dict/list 走
 * `JSON核心.序列化(值, 0)`，两腿据此逐字一致。 */
void dv_json_serialize_safe(LightValue* result, LightValue* value) {
    if (!result) return;
    DvStrBuf sb; dv_sb_init(&sb);
    dv_json_serialize_value(&sb, value, -1, 0, 0);
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->boolean = 0;
    result->str = dv_tmp_strdup(sb.data ? sb.data : "");
    dv_sb_free(&sb);
}

/* T-1341：转字符串 的容器/标量分派入口（codegen 由 IR 分支改为直呼本函数）。
 * type4(list)/type7(dict) 走 dv_json_serialize_safe（strict=0），其余走 dv_value_to_string。
 * 缘由：原 IR 分支在 Apple clang 14 (LLVM 14) -O1/-O2 下会被误折成恒 true，
 * 使 `转字符串(方法返回字符串)` 被 JSON 序列化（多一层引号），-O0 正常。 */
void dv_tostring_auto(LightValue* result, LightValue* value) {
    int t = value ? value->type : 0;
    if (t == 4 || t == 7) dv_json_serialize_safe(result, value);
    else dv_value_to_string(result, value);
}

/* 美化序列化（对齐 JSON核心.light 序列化缩进；缩进 >= 0 换行缩进） */
void dv_json_serialize_pretty(LightValue* result, LightValue* value, int64_t indent) {
    if (!result) return;
    int ind = (int)indent;
    if (ind < 0) ind = 0;
    DvStrBuf sb; dv_sb_init(&sb);
    dv_json_serialize_value(&sb, value, ind, 0, 1);
    result->type = 3;
    result->i64 = 0;
    result->f64 = 0.0;
    result->boolean = 0;
    result->str = dv_tmp_strdup(sb.data ? sb.data : "");
    dv_sb_free(&sb);
}

/* ================================================================
 * T-1054：原生进程 / 管道 / 流句柄
 *
 * 语言层仍用 read/write/close/readline 方法名；dv_file_* 入口按
 * LightValue.type 分派：LV_TYPE_FILE 走 FILE*，DV_LV_STREAM 走下面的
 * 管道实现。进程句柄承载真实 OS 进程标识，可 wait(超时)/poll/terminate。
 *
 * 句柄对象一经创建登记在全局表，进程生命周期内不回收本体（避免 LightValue
 * 值拷贝/临时槽释放造成悬空）；close 只关闭底层 OS 句柄并置位。
 * ================================================================ */
#ifndef _WIN32
#include <poll.h>
#include <signal.h>
#include <sys/wait.h>
#endif

#define DV_NP_MAX_HANDLES 4096

typedef struct DvNativeStream {
    int closed;
    int eof;
    int pending_cr;
    int writable;
#ifdef _WIN32
    HANDLE h;
#else
    int fd;
#endif
} DvNativeStream;

typedef struct DvNativeProcess {
#ifdef _WIN32
    HANDLE h_process;
#else
    pid_t pid;
    int reaped;
#endif
    int exited;
    int64_t exit_code;
    DvNativeStream* stdin_s;
    DvNativeStream* stdout_s;
    DvNativeStream* stderr_s;
} DvNativeProcess;

static DvNativeStream* g_dv_np_streams[DV_NP_MAX_HANDLES];
static int g_dv_np_stream_count = 0;
static DvNativeProcess* g_dv_np_procs[DV_NP_MAX_HANDLES];
static int g_dv_np_proc_count = 0;

static DvNativeStream* dv_np_stream_register(DvNativeStream* s) {
    if (!s) return NULL;
    if (g_dv_np_stream_count < DV_NP_MAX_HANDLES) {
        g_dv_np_streams[g_dv_np_stream_count++] = s;
    }
    return s;
}

static DvNativeProcess* dv_np_proc_register(DvNativeProcess* p) {
    if (!p) return NULL;
    if (g_dv_np_proc_count < DV_NP_MAX_HANDLES) {
        g_dv_np_procs[g_dv_np_proc_count++] = p;
    }
    return p;
}

static DvNativeStream* dv_np_as_stream(LightValue* v) {
    v = dv_deref(v);
    if (!v || v->type != DV_LV_STREAM || !v->str) return NULL;
    return (DvNativeStream*)v->str;
}

static DvNativeProcess* dv_np_as_proc(LightValue* v) {
    v = dv_deref(v);
    if (!v || v->type != DV_LV_PROCESS || !v->str) return NULL;
    return (DvNativeProcess*)v->str;
}

static void dv_np_result_handle(LightValue* result, int type, void* obj) {
    if (!result) return;
    dv_null(result);
    result->type = type;
    result->str = (char*)obj;
}

static void dv_np_result_bool(LightValue* result, int truth) {
    if (!result) return;
    dv_null(result);
    result->type = 5;
    result->boolean = truth ? 1 : 0;
}

static void dv_np_result_int(LightValue* result, int64_t n) {
    if (!result) return;
    dv_null(result);
    result->type = 1;
    result->i64 = n;
}

static void dv_np_result_bytes(LightValue* result, const char* p, size_t n) {
    if (!result) return;
    dv_null(result);
    char* out = (char*)dv_tmp_alloc(n + 1);
    if (!out) return;
    if (n > 0 && p) memcpy(out, p, n);
    out[n] = '\0';
    result->type = 3;
    result->str = out;
}

static int64_t dv_np_lv_i64(LightValue* v, int64_t dflt) {
    v = dv_deref(v);
    if (!v) return dflt;
    if (v->type == 1) return v->i64;
    if (v->type == 5) return v->boolean ? 1 : 0;
    if (v->type == 2) return (int64_t)v->f64;
    return dflt;
}

static const char* dv_np_lv_str(LightValue* v) {
    v = dv_deref(v);
    if (!v || (v->type != 3 && v->type != LV_TYPE_BYTES)) return NULL;
    return v->str;
}

/* 文本模式 universal newline：CRLF/CR -> LF；跨读取保留半个 CR。 */
static void dv_np_norm_append(DvStrBuf* sb, DvNativeStream* s,
                              const char* p, size_t n) {
    for (size_t i = 0; i < n; i++) {
        char ch = p[i];
        if (s->pending_cr) {
            s->pending_cr = 0;
            dv_sb_putc(sb, '\n');
            if (ch == '\n') continue;
        }
        if (ch == '\r') {
            s->pending_cr = 1;
            continue;
        }
        dv_sb_putc(sb, ch);
    }
}

static void dv_np_close_stream(DvNativeStream* s) {
    if (!s || s->closed) return;
#ifdef _WIN32
    if (s->h && s->h != INVALID_HANDLE_VALUE) CloseHandle(s->h);
    s->h = NULL;
#else
    if (s->fd >= 0) close(s->fd);
    s->fd = -1;
#endif
    s->closed = 1;
    s->eof = 1;
}

/* 读取至多 want 字节的「当前可用」数据，绝不阻塞等待新数据。 */
static void dv_np_read_avail(DvNativeStream* s, char* buf, size_t cap,
                             size_t want, size_t* got) {
    *got = 0;
    if (!s || s->closed || s->eof || cap == 0 || want == 0) return;
#ifdef _WIN32
    DWORD avail = 0;
    if (!s->h || s->h == INVALID_HANDLE_VALUE) { s->eof = 1; return; }
    if (!PeekNamedPipe(s->h, NULL, 0, NULL, &avail, NULL)) { s->eof = 1; return; }
    if (avail == 0) return;
    DWORD ask = (DWORD)(avail < want ? avail : want);
    if (ask > cap) ask = (DWORD)cap;
    DWORD rd = 0;
    if (!ReadFile(s->h, buf, ask, &rd, NULL) || rd == 0) { s->eof = 1; return; }
    *got = (size_t)rd;
#else
    if (s->fd < 0) { s->eof = 1; return; }
    size_t ask = want < cap ? want : cap;
    ssize_t rd = read(s->fd, buf, ask);
    if (rd > 0) {
        *got = (size_t)rd;
    } else if (rd == 0) {
        s->eof = 1;
    } else if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
        s->eof = 1;
    }
#endif
}

/* 活管道读取：最多等 timeout_ms 毫秒等第一批数据/EOF。
 * 不看这段就只在「读取瞬间恰好已到达」时才有数据，构造后立刻 readline
 * 恒空，无法支撑 MCP stdio / LSP 交互。 */
static void dv_np_wait_data(DvNativeStream* s, int timeout_ms) {
    if (!s || s->closed || s->eof || timeout_ms < 0) return;
#ifdef _WIN32
    DWORD deadline = GetTickCount() + (DWORD)timeout_ms;
    for (;;) {
        DWORD avail = 0;
        if (!s->h || s->h == INVALID_HANDLE_VALUE ||
            !PeekNamedPipe(s->h, NULL, 0, NULL, &avail, NULL)) { s->eof = 1; return; }
        if (avail > 0) return;
        if (GetTickCount() >= deadline) return;
        Sleep(2);
    }
#else
    if (s->fd < 0) { s->eof = 1; return; }
    struct pollfd pfd;
    pfd.fd = s->fd;
    pfd.events = POLLIN;
    pfd.revents = 0;
    poll(&pfd, 1, timeout_ms);
#endif
}

static int dv_np_read_one(DvNativeStream* s, char* ch) {
    size_t got = 0;
    dv_np_read_avail(s, ch, 1, 1, &got);
    return got == 1;
}

static int dv_np_write_all(DvNativeStream* s, const char* data, size_t n) {
    if (!s || s->closed || !s->writable || !data) return 0;
    size_t done = 0;
    while (done < n) {
#ifdef _WIN32
        DWORD written = 0;
        if (!s->h || s->h == INVALID_HANDLE_VALUE ||
            !WriteFile(s->h, data + done, (DWORD)(n - done), &written, NULL) || !written) {
            return done > 0 ? 1 : 0;
        }
        done += written;
#else
        ssize_t written = write(s->fd, data + done, n - done);
        if (written <= 0) {
            if (written < 0 && errno == EINTR) continue;
            return done > 0 ? 1 : 0;
        }
        done += (size_t)written;
#endif
    }
    return 1;
}

static void dv_np_stream_write_impl(LightValue* result, LightValue* handle, LightValue* text) {
    DvNativeStream* s = dv_np_as_stream(handle);
    const char* p = dv_np_lv_str(text);
    int64_t n = 0;
    if (!result) return;
    dv_null(result);
    if (!s || !p) return;
    if (text->type == LV_TYPE_BYTES && text->i64 > 0) n = text->i64;
    else n = (int64_t)strlen(p);
    if (!dv_np_write_all(s, p, (size_t)n)) return;
#ifdef _WIN32
    FlushFileBuffers(s->h);
#endif
    dv_np_result_int(result, n);
}

static void dv_np_stream_read_impl(LightValue* result, LightValue* handle, LightValue* count) {
    DvNativeStream* s = dv_np_as_stream(handle);
    DvStrBuf sb;
    char buf[4096];
    size_t want;
    if (!result) return;
    dv_null(result);
    if (!s) return;
    want = (count && (count->type == 1 || count->type == 2 || count->type == 5))
        ? (size_t)dv_np_lv_i64(count, 0) : 0;
    if (want == 0) want = 1 << 20; /* 读尽当前可用 */
    dv_np_wait_data(s, 5000);
    dv_sb_init(&sb);
    while (sb.len < want && !s->eof) {
        size_t got = 0;
        size_t ask = want - sb.len;
        if (ask > sizeof(buf)) ask = sizeof(buf);
        dv_np_read_avail(s, buf, sizeof(buf), ask, &got);
        if (!got) break;
        dv_np_norm_append(&sb, s, buf, got);
    }
    if (s->eof && s->pending_cr) { s->pending_cr = 0; dv_sb_putc(&sb, '\n'); }
    dv_np_result_bytes(result, sb.data ? sb.data : "", sb.len);
    dv_sb_free(&sb);
}

static void dv_np_stream_readline_impl(LightValue* result, LightValue* handle) {
    DvNativeStream* s = dv_np_as_stream(handle);
    DvStrBuf sb;
    char ch;
    int done = 0;
    if (!result) return;
    dv_null(result);
    if (!s) return;
    dv_sb_init(&sb);
    while (!done && !s->eof) {
        if (!dv_np_read_one(s, &ch)) {
            dv_np_wait_data(s, 5000);
            if (!dv_np_read_one(s, &ch)) break;
        }
        if (s->pending_cr) {
            s->pending_cr = 0;
            dv_sb_putc(&sb, '\n');
            if (ch == '\n') { done = 1; break; }
        }
        if (ch == '\r') {
            s->pending_cr = 1;
            continue;
        }
        dv_sb_putc(&sb, ch);
        if (ch == '\n') done = 1;
    }
    if (s->eof && s->pending_cr) { s->pending_cr = 0; dv_sb_putc(&sb, '\n'); }
    dv_np_result_bytes(result, sb.data ? sb.data : "", sb.len);
    dv_sb_free(&sb);
}

static void dv_np_stream_close_impl(LightValue* result, LightValue* handle) {
    DvNativeStream* s = dv_np_as_stream(handle);
    dv_np_close_stream(s);
    dv_np_result_bool(result, s ? 1 : 0);
}

/* ---- 公共内建（codegen 声明见 codegen_typed.py） ---- */

void dv_stream_write(LightValue* result, LightValue* handle, LightValue* text) {
    dv_np_stream_write_impl(result, handle, text);
}

void dv_stream_read(LightValue* result, LightValue* handle, LightValue* count) {
    dv_np_stream_read_impl(result, handle, count);
}

void dv_stream_readline(LightValue* result, LightValue* handle) {
    dv_np_stream_readline_impl(result, handle);
}

void dv_stream_close(LightValue* result, LightValue* handle) {
    dv_np_stream_close_impl(result, handle);
}

void dv_stream_flush(LightValue* result, LightValue* handle) {
    DvNativeStream* s = dv_np_as_stream(handle);
#ifdef _WIN32
    if (s && s->h && s->h != INVALID_HANDLE_VALUE) FlushFileBuffers(s->h);
#endif
    dv_np_result_bool(result, s != NULL);
}

void dv_stream_eof(LightValue* result, LightValue* handle) {
    DvNativeStream* s = dv_np_as_stream(handle);
    dv_np_result_bool(result, s && s->eof);
}

static void dv_np_pipe_pair(LightValue* result, int want_write) {
    DvNativeStream* r = (DvNativeStream*)calloc(1, sizeof(DvNativeStream));
    DvNativeStream* w = (DvNativeStream*)calloc(1, sizeof(DvNativeStream));
    if (!result) return;
    dv_null(result);
    if (!r || !w) { free(r); free(w); return; }
#ifdef _WIN32
    SECURITY_ATTRIBUTES sa;
    ZeroMemory(&sa, sizeof(sa));
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    HANDLE hread = NULL, hwrite = NULL;
    if (!CreatePipe(&hread, &hwrite, &sa, 0)) {
        free(r); free(w); return;
    }
    SetHandleInformation(hread, HANDLE_FLAG_INHERIT, 0);
    SetHandleInformation(hwrite, HANDLE_FLAG_INHERIT, 0);
    r->h = hread;
    w->h = hwrite;
#else
    int fds[2];
    if (pipe(fds) != 0) { free(r); free(w); return; }
    r->fd = fds[0];
    w->fd = fds[1];
    fcntl(r->fd, F_SETFL, fcntl(r->fd, F_GETFL, 0) | O_NONBLOCK);
#endif
    r->writable = 0;
    w->writable = 1;
    dv_np_stream_register(r);
    dv_np_stream_register(w);
    if (want_write) {
        dv_list_new(result);
        LightValue rv, wv;
        dv_null(&rv); dv_null(&wv);
        dv_np_result_handle(&rv, DV_LV_STREAM, r);
        dv_np_result_handle(&wv, DV_LV_STREAM, w);
        dv_list_append(result, result, &rv);
        dv_list_append(result, result, &wv);
        dv_free(&rv); dv_free(&wv);
    } else {
        dv_np_result_handle(result, DV_LV_STREAM, r);
    }
}

void dv_pipe_create(LightValue* result) {
    dv_np_pipe_pair(result, 1);
}

#ifdef _WIN32
static WCHAR* dv_np_to_wide(const char* utf8) {
    if (!utf8) return NULL;
    int n = MultiByteToWideChar(CP_UTF8, 0, utf8, -1, NULL, 0);
    if (n <= 0) return NULL;
    WCHAR* w = (WCHAR*)malloc((size_t)n * sizeof(WCHAR));
    if (!w) return NULL;
    if (MultiByteToWideChar(CP_UTF8, 0, utf8, -1, w, n) <= 0) { free(w); return NULL; }
    return w;
}

/* argv -> CreateProcess 命令行（MS C 规则：含空白/引号的参数加双引号）。 */
static char* dv_np_command_line(LightValue* argv) {
    DvStrBuf sb;
    dv_sb_init(&sb);
    if (!argv || argv->type != 4 || argv->list_size <= 0) { dv_sb_free(&sb); return NULL; }
    for (int i = 0; i < argv->list_size; i++) {
        const char* a = dv_np_lv_str(argv->list_data[i]);
        if (!a) a = "";
        int quote = 0;
        for (const char* p = a; *p; p++) {
            if (*p == ' ' || *p == '\t' || *p == '"') { quote = 1; break; }
        }
        if (i) dv_sb_putc(&sb, ' ');
        if (!quote) { dv_sb_puts(&sb, a); continue; }
        dv_sb_putc(&sb, '"');
        int backslashes = 0;
        for (const char* p = a; *p; p++) {
            if (*p == '\\') { backslashes++; continue; }
            if (*p == '"') {
                for (int k = 0; k < backslashes * 2 + 1; k++) dv_sb_putc(&sb, '\\');
                dv_sb_putc(&sb, '"');
            } else {
                for (int k = 0; k < backslashes; k++) dv_sb_putc(&sb, '\\');
                dv_sb_putc(&sb, *p);
            }
            backslashes = 0;
        }
        for (int k = 0; k < backslashes * 2; k++) dv_sb_putc(&sb, '\\');
        dv_sb_putc(&sb, '"');
    }
    char* out = (char*)malloc(sb.len + 1);
    if (out) { memcpy(out, sb.data ? sb.data : "", sb.len + 1); }
    dv_sb_free(&sb);
    return out;
}

/* env (dict 或 [[k,v],...]) -> CreateProcessW 的双 NUL 宽字符环境块。 */
static WCHAR* dv_np_env_block(LightValue* env) {
    if (!env) return NULL;
    DvStrBuf sb;
    dv_sb_init(&sb);
    int n = 0;
    if (env->type == 7 && env->list_data) {
        n = env->list_size * 2;
    } else if (env->type == 4 && env->list_data) {
        n = env->list_size;
    }
    for (int i = 0; i < n; i++) {
        LightValue* item = env->list_data[i];
        const char* k = NULL; const char* v = "";
        if (env->type == 7) {
            k = dv_np_lv_str(item);
            if (i + 1 < n) v = dv_np_lv_str(env->list_data[i + 1]);
            i++;
        } else if (item && item->type == 4 && item->list_size >= 2 && item->list_data) {
            k = dv_np_lv_str(item->list_data[0]);
            v = dv_np_lv_str(item->list_data[1]);
        }
        if (!k) continue;
        dv_sb_puts(&sb, k);
        dv_sb_putc(&sb, '=');
        dv_sb_puts(&sb, v ? v : "");
        dv_sb_putc(&sb, '\0');
    }
    dv_sb_putc(&sb, '\0');
    size_t bytes = sb.len;
    int wchars = MultiByteToWideChar(CP_UTF8, 0, sb.data, (int)bytes, NULL, 0);
    WCHAR* out = NULL;
    if (wchars > 0) {
        out = (WCHAR*)malloc(((size_t)wchars + 1) * sizeof(WCHAR));
        if (out) {
            MultiByteToWideChar(CP_UTF8, 0, sb.data, (int)bytes, out, wchars);
            out[wchars] = 0;
        }
    }
    dv_sb_free(&sb);
    return out;
}
#endif

void dv_process_spawn(LightValue* result, LightValue* argv,
                      LightValue* stdin_mode, LightValue* stdout_mode,
                      LightValue* stderr_mode, LightValue* cwd,
                      LightValue* env, LightValue* text_mode) {
    if (!result) return;
    dv_null(result);
    /* T-1139：门面/类构造把形参再传进来时可能是 REF（type=8）。
     * argv/env 的类型判断与 cwd 取值都必须先解引用，否则 env/cwd 被静默丢掉。 */
    argv = dv_deref(argv);
    stdin_mode = dv_deref(stdin_mode);
    stdout_mode = dv_deref(stdout_mode);
    stderr_mode = dv_deref(stderr_mode);
    cwd = dv_deref(cwd);
    env = dv_deref(env);
    if (!argv || argv->type != 4 || argv->list_size <= 0) return;
    int in_pipe = (dv_np_lv_i64(stdin_mode, 0) == 1);
    int out_pipe = (dv_np_lv_i64(stdout_mode, 0) == 1);
    int err_pipe = (dv_np_lv_i64(stderr_mode, 0) == 1);
    int err_to_out = (dv_np_lv_i64(stderr_mode, 0) == 2);
    (void)text_mode; /* 管道统一 UTF-8 字节；换行在读取侧归一 */

    DvNativeProcess* proc = (DvNativeProcess*)calloc(1, sizeof(DvNativeProcess));
    if (!proc) return;
    DvNativeStream *in_s = NULL, *out_s = NULL, *err_s = NULL;

#ifdef _WIN32
    char* cmdline = dv_np_command_line(argv);
    WCHAR* wcmd = cmdline ? dv_np_to_wide(cmdline) : NULL;
    WCHAR* wcwd = dv_np_lv_str(cwd) ? dv_np_to_wide(dv_np_lv_str(cwd)) : NULL;
    WCHAR* wenv = env ? dv_np_env_block(env) : NULL;
    SECURITY_ATTRIBUTES sa;
    ZeroMemory(&sa, sizeof(sa));
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    HANDLE in_r = NULL, in_w = NULL, out_r = NULL, out_w = NULL, err_r = NULL, err_w = NULL;
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    ZeroMemory(&pi, sizeof(pi));
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    si.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    si.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    int ok = 1;
    if (in_pipe) {
        if (!CreatePipe(&in_r, &in_w, &sa, 0)) ok = 0;
        else { SetHandleInformation(in_w, HANDLE_FLAG_INHERIT, 0); si.hStdInput = in_r; }
    }
    if (out_pipe || err_to_out) {
        if (!CreatePipe(&out_r, &out_w, &sa, 0)) ok = 0;
        else { SetHandleInformation(out_r, HANDLE_FLAG_INHERIT, 0); si.hStdOutput = out_w; }
    }
    if (err_pipe) {
        if (!CreatePipe(&err_r, &err_w, &sa, 0)) ok = 0;
        else { SetHandleInformation(err_r, HANDLE_FLAG_INHERIT, 0); si.hStdError = err_w; }
    } else if (err_to_out) {
        si.hStdError = out_w;
    }
    if (!ok || !wcmd ||
        !CreateProcessW(NULL, wcmd, NULL, NULL, TRUE,
                        /* 宽字符环境块必须带 CREATE_UNICODE_ENVIRONMENT，
                         * 否则 CreateProcessW 以 ERROR_INVALID_PARAMETER(87) 失败。 */
                        wenv ? CREATE_UNICODE_ENVIRONMENT : 0,
                        wenv, wcwd, &si, &pi)) {
        DWORD err = GetLastError();
        if (in_r) CloseHandle(in_r);
        if (in_w) CloseHandle(in_w);
        if (out_r) CloseHandle(out_r);
        if (out_w) CloseHandle(out_w);
        if (err_r) CloseHandle(err_r);
        if (err_w) CloseHandle(err_w);
        free(cmdline); free(wcmd); free(wcwd); free(wenv);
        (void)err;
        /* 命令不存在/启动失败：保留进程句柄语义，wait/poll 立即返回 127，
         * 门面侧才能像 POSIX fork 后 exec 失败一样拿到非零退出码而不是
         * 对裸整数取句柄后误报“等待子进程超时”。 */
        proc->exited = 1;
        proc->exit_code = 127;
        dv_np_proc_register(proc);
        dv_np_result_handle(result, DV_LV_PROCESS, proc);
        return;
    }
    free(cmdline); free(wcmd); free(wcwd); free(wenv);
    if (pi.hThread) CloseHandle(pi.hThread);
    proc->h_process = pi.hProcess;
    if (in_r) { CloseHandle(in_r); in_s = dv_np_stream_register((DvNativeStream*)calloc(1, sizeof(DvNativeStream))); if (in_s) { in_s->h = in_w; in_s->writable = 1; } }
    if (out_w) { CloseHandle(out_w); out_s = dv_np_stream_register((DvNativeStream*)calloc(1, sizeof(DvNativeStream))); if (out_s) out_s->h = out_r; }
    if (err_w) { CloseHandle(err_w); err_s = dv_np_stream_register((DvNativeStream*)calloc(1, sizeof(DvNativeStream))); if (err_s) err_s->h = err_r; }
    if (err_to_out) err_s = out_s;
#else
    int in_fd[2] = {-1,-1}, out_fd[2] = {-1,-1}, err_fd[2] = {-1,-1};
    /* 管道必须在 fork 之前建：否则子进程里写的 fd 数组不会回写父进程，
     * 父进程拿到的仍是 -1，读端等于关闭 → 子进程写管道直接 SIGPIPE。 */
    if (in_pipe && pipe(in_fd) != 0) { free(proc); return; }
    if ((out_pipe || err_to_out) && pipe(out_fd) != 0) { free(proc); return; }
    if (err_pipe && pipe(err_fd) != 0) { free(proc); return; }
    pid_t pid = fork();
    if (pid < 0) { free(proc); return; }
    if (pid == 0) {
        /* 子进程：dup2、exec */
        if (in_pipe) { dup2(in_fd[0], STDIN_FILENO); close(in_fd[0]); close(in_fd[1]); }
        if (out_pipe || err_to_out) { dup2(out_fd[1], STDOUT_FILENO); close(out_fd[0]); close(out_fd[1]); }
        if (err_pipe) { dup2(err_fd[1], STDERR_FILENO); close(err_fd[0]); close(err_fd[1]); }
        else if (err_to_out) { dup2(out_fd[1], STDERR_FILENO); }
        const char* path = dv_np_lv_str(argv->list_data[0]);
        char** av = (char**)calloc((size_t)argv->list_size + 1, sizeof(char*));
        if (!av) _exit(127);
        for (int i = 0; i < argv->list_size; i++) {
            av[i] = (char*)dv_np_lv_str(argv->list_data[i]);
            if (!av[i]) av[i] = (char*)"";
        }
        if (dv_np_lv_str(cwd) && chdir(dv_np_lv_str(cwd)) != 0) _exit(127);
        if (env && env->type == 7 && env->list_data) {
            size_t cnt = (size_t)env->list_size;
            char** ep = (char**)calloc(cnt + 1, sizeof(char*));
            for (size_t i = 0; i < cnt; i++) {
                const char* k = dv_np_lv_str(env->list_data[2*i]);
                const char* v = (2*i+1 < (size_t)env->list_size * 2) ? dv_np_lv_str(env->list_data[2*i+1]) : "";
                size_t kl = k ? strlen(k) : 0, vl = v ? strlen(v) : 0;
                char* item = (char*)malloc(kl + vl + 2);
                if (item) { sprintf(item, "%s=%s", k ? k : "", v ? v : ""); ep[i] = item; }
            }
            execve(path, av, ep);
        } else {
            execvp(path, av);
        }
        _exit(127);
    }
    proc->pid = pid;
    if (in_pipe) {
        close(in_fd[0]);
        in_s = dv_np_stream_register((DvNativeStream*)calloc(1, sizeof(DvNativeStream)));
        if (in_s) { in_s->fd = in_fd[1]; in_s->writable = 1; }
    }
    if (out_pipe || err_to_out) {
        close(out_fd[1]);
        out_s = dv_np_stream_register((DvNativeStream*)calloc(1, sizeof(DvNativeStream)));
        if (out_s) {
            out_s->fd = out_fd[0];
            fcntl(out_s->fd, F_SETFL, fcntl(out_s->fd, F_GETFL, 0) | O_NONBLOCK);
        }
        if (err_to_out) err_s = out_s;
    }
    if (err_pipe) {
        close(err_fd[1]);
        err_s = dv_np_stream_register((DvNativeStream*)calloc(1, sizeof(DvNativeStream)));
        if (err_s) {
            err_s->fd = err_fd[0];
            fcntl(err_s->fd, F_SETFL, fcntl(err_s->fd, F_GETFL, 0) | O_NONBLOCK);
        }
    }
#endif
    proc->stdin_s = in_s;
    proc->stdout_s = out_s;
    proc->stderr_s = err_s;
    dv_np_proc_register(proc);
    dv_np_result_handle(result, DV_LV_PROCESS, proc);
}

void dv_process_stream(LightValue* result, LightValue* proc, int64_t which) {
    DvNativeProcess* p = dv_np_as_proc(proc);
    DvNativeStream* s = NULL;
    if (!result) return;
    dv_null(result);
    if (!p) return;
    if (which == 0) s = p->stdin_s;
    else if (which == 1) s = p->stdout_s;
    else if (which == 2) s = p->stderr_s;
    if (s) dv_np_result_handle(result, DV_LV_STREAM, s);
}

void dv_process_pid(LightValue* result, LightValue* proc) {
    DvNativeProcess* p = dv_np_as_proc(proc);
    if (!result) return;
    dv_null(result);
    if (!p) return;
#ifdef _WIN32
    dv_np_result_int(result, p->h_process ? (int64_t)GetProcessId(p->h_process) : -1);
#else
    dv_np_result_int(result, (int64_t)p->pid);
#endif
}

static void dv_np_reap(DvNativeProcess* p, int wait_ms) {
    if (!p || p->exited) return;
#ifdef _WIN32
    DWORD wait = (wait_ms < 0) ? INFINITE : (DWORD)wait_ms;
    if (p->h_process && WaitForSingleObject(p->h_process, wait) == WAIT_OBJECT_0) {
        DWORD code = 0;
        GetExitCodeProcess(p->h_process, &code);
        p->exit_code = (int64_t)(int32_t)code;
        p->exited = 1;
    }
#else
    for (;;) {
        int status = 0;
        pid_t r = waitpid(p->pid, &status, WNOHANG);
        if (r == p->pid) {
            if (WIFEXITED(status)) p->exit_code = WEXITSTATUS(status);
            else if (WIFSIGNALED(status)) p->exit_code = -WTERMSIG(status);
            else p->exit_code = -1;
            p->exited = 1;
            p->reaped = 1;
            return;
        }
        if (wait_ms == 0 || r < 0) return;
        if (wait_ms > 0 && wait_ms <= 5) {
            struct timespec ts = {0, 1000000};
            nanosleep(&ts, NULL);
            wait_ms -= 1;
            continue;
        }
        if (wait_ms > 0) wait_ms -= 5;
        struct timespec ts = {0, 5000000};
        nanosleep(&ts, NULL);
    }
#endif
}

void dv_process_wait(LightValue* result, LightValue* proc, LightValue* timeout_ms) {
    DvNativeProcess* p = dv_np_as_proc(proc);
    int wait_ms = -1;
    if (!result) return;
    dv_null(result);
    if (!p) return;
    if (timeout_ms && (timeout_ms->type == 1 || timeout_ms->type == 2)) {
        wait_ms = (int)dv_np_lv_i64(timeout_ms, -1);
    }
    dv_np_reap(p, wait_ms);
    if (p->exited) dv_np_result_int(result, p->exit_code);
    /* 超时保持 null —— 门面据此抛超时错误，不伪造退出码。 */
}

void dv_process_poll(LightValue* result, LightValue* proc) {
    DvNativeProcess* p = dv_np_as_proc(proc);
    if (!result) return;
    dv_null(result);
    if (!p) return;
    dv_np_reap(p, 0);
    if (p->exited) dv_np_result_int(result, p->exit_code);
}

void dv_process_terminate(LightValue* result, LightValue* proc) {
    DvNativeProcess* p = dv_np_as_proc(proc);
    int ok = 0;
    if (!result) return;
    dv_null(result);
    if (!p) return;
#ifdef _WIN32
    if (p->h_process) ok = TerminateProcess(p->h_process, 1) ? 1 : 0;
#else
    ok = (kill(p->pid, SIGKILL) == 0);
#endif
    dv_np_reap(p, 500);
    dv_np_result_bool(result, ok);
}

/* ================================================================
 * T-1082：原生内建补齐五件套（深拷贝/主目录/删目录树/句柄状态/排序列表）。
 * 语义对齐 stdlib/builtins.py 同名函数与 stdlib/内置核心*.light 纯光明真身。
 * ================================================================ */

/* 深拷贝(原)：递归复制所有嵌套 dict/list，结果与原彻底脱钩；标量按值返回。
 * 复用 dv_deep_clone（对 LIST/DICT/TUPLE 递归、STRING/BYTES/FUNCTION 深拷，
 * 其余标量按值），先解 REF 再克隆。 */
void dv_deep_copy(LightValue* result, LightValue* v) {
    if (!result) return;
    dv_null(result);
    if (!v) return;
    v = dv_deref(v);
    dv_deep_clone(result, v);
}

/* 主目录()：对齐 stdlib/内置核心系统.light:10（builtins.py:2190 真身）——
 * 先取 USERPROFILE，空则回落 HOME（两平台同口径，与纯光明实现逐字一致）。
 * 两者皆缺返回 null（对齐 环境变量 的缺键语义）。 */
void dv_home_dir(LightValue* result) {
    if (!result) return;
    const char* v = getenv("USERPROFILE");
    if (!v || !*v) v = getenv("HOME");
    if (!v || !*v) { dv_null(result); return; }
    dv_str(result, v);
}

/* 删目录树：递归删除目录树（文件+子目录），不跟随符号链接（删链接本身），
 * 不存在/权限失败抛 运行时错误（不静默忽略）；路径为文件时抛错（对齐
 * shutil.rmtree 的 NotADirectoryError 口径）。 */
static int dv_rmtree_rec(const char* path) {
    if (!path || !*path) return -1;
#ifdef _WIN32
    {   /* Windows：FindFirstFile 枚举，子目录递归、其余 DeleteFile；
         * 重解析点（符号链接/junction）按链接本身删，不跟随。 */
        char pattern[4096];
        snprintf(pattern, sizeof(pattern), "%s\\*", path);
        WIN32_FIND_DATAA fd;
        HANDLE h = FindFirstFileA(pattern, &fd);
        if (h == INVALID_HANDLE_VALUE) {
            return (GetLastError() == ERROR_FILE_NOT_FOUND) ? 0 : -1;
        }
        int rc = 0;
        do {
            if (strcmp(fd.cFileName, ".") == 0 || strcmp(fd.cFileName, "..") == 0) continue;
            char child[4096];
            snprintf(child, sizeof(child), "%s\\%s", path, fd.cFileName);
            if (fd.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) {
                int ok = (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)
                       ? RemoveDirectoryA(child) : DeleteFileA(child);
                if (!ok) rc = -1;
            } else if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) {
                if (dv_rmtree_rec(child) != 0) rc = -1;
            } else {
                if (!DeleteFileA(child)) rc = -1;
            }
        } while (FindNextFileA(h, &fd));
        FindClose(h);
        if (rc != 0) return -1;
        return RemoveDirectoryA(path) ? 0 : -1;
    }
#else
    {   /* POSIX：lstat 不跟随符号链接；链接/文件 unlink，子目录递归后 rmdir。 */
        struct stat st;
        if (lstat(path, &st) != 0) return -1;
        if (S_ISLNK(st.st_mode) || !S_ISDIR(st.st_mode)) return unlink(path);
        DIR* d = opendir(path);
        if (!d) return -1;
        struct dirent* e;
        int rc = 0;
        while ((e = readdir(d)) != NULL) {
            if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0) continue;
            char child[4096];
            snprintf(child, sizeof(child), "%s/%s", path, e->d_name);
            if (dv_rmtree_rec(child) != 0) rc = -1;  /* 尽力删完，但仍记失败 */
        }
        closedir(d);
        if (rc != 0) return -1;
        return rmdir(path);
    }
#endif
}

static void dv_rmtree_throw(const char* path, const char* why) {
    LightValue ex; dv_null(&ex);
    char msg[512];
    snprintf(msg, sizeof(msg), "删目录树失败: %s (%s)",
             why ? why : "未知错误", path ? path : "");
    dv_create_exception_with_cause(&ex, "运行时错误", msg, NULL);
    dv_throw_exception(&ex);
    dv_free(&ex);
}

void dv_remove_tree(LightValue* result, LightValue* path) {
    if (!result) return;
    dv_null(result);
    path = path ? dv_deref(path) : NULL;
    if (!path || path->type != 3 || !path->str || !*path->str) {
        dv_rmtree_throw(NULL, "路径非法");
        return;
    }
    struct stat st;
    if (stat(path->str, &st) != 0) { dv_rmtree_throw(path->str, "不存在"); return; }
    /* T-1082 补丁：MSVC/UCRT 头不定义 S_ISDIR（llvm-mingw 才有），Windows 下只有这行
     * 在 #ifdef 之外。改用 S_IFDIR 位判断，与本文件 dv_is_dir 同口径（MSVC 也定义 S_IFDIR）。 */
    if (!(st.st_mode & S_IFDIR)) { dv_rmtree_throw(path->str, "不是目录"); return; }
    if (dv_rmtree_rec(path->str) != 0) { dv_rmtree_throw(path->str, "删除失败"); return; }
}

/* 句柄状态：从已打开句柄取元数据 dict（键集与 dv_file_stat 完全一致）。
 * 接受整数 fd（type 1，低级打开/os.open 口径）与 LV_TYPE_FILE（FILE* → fileno），
 * 失败/非法句柄返回 null，不抛（对齐 builtins.py:1849 的 try/except → None）。 */
static void dv_stat_dict_from_stat(LightValue* result, const struct stat* st) {
    dv_dict_new(result);
    LightValue k, v;
#define DV_HSTAT_SET_INT(KEY, VAL) \
    do { dv_str(&k, KEY); dv_int(&v, (int64_t)(VAL)); \
         dv_dict_set(result, result, &k, &v); dv_free(&k); dv_free(&v); } while (0)
#define DV_HSTAT_SET_FLOAT(KEY, VAL) \
    do { dv_str(&k, KEY); dv_float(&v, (double)(VAL)); \
         dv_dict_set(result, result, &k, &v); dv_free(&k); dv_free(&v); } while (0)
#define DV_HSTAT_SET_STR(KEY, VAL) \
    do { dv_str(&k, KEY); dv_str(&v, (VAL)); \
         dv_dict_set(result, result, &k, &v); dv_free(&k); dv_free(&v); } while (0)
    DV_HSTAT_SET_INT("st_size", st->st_size);
    DV_HSTAT_SET_FLOAT("st_mtime", (double)st->st_mtime);
    DV_HSTAT_SET_FLOAT("st_atime", (double)st->st_atime);
    DV_HSTAT_SET_FLOAT("st_ctime", (double)st->st_ctime);
    DV_HSTAT_SET_INT("st_mode", st->st_mode);
    DV_HSTAT_SET_INT("st_ino", st->st_ino);
    DV_HSTAT_SET_INT("st_nlink", st->st_nlink);
    DV_HSTAT_SET_INT("st_uid", st->st_uid);
    DV_HSTAT_SET_INT("st_gid", st->st_gid);
    DV_HSTAT_SET_INT("st_dev", st->st_dev);
    {
        char un[256] = {0}, gn[256] = {0};
#ifndef _WIN32
        struct passwd* pw = getpwuid(st->st_uid);
        if (pw && pw->pw_name) snprintf(un, sizeof(un), "%s", pw->pw_name);
        struct group* gr = getgrgid(st->st_gid);
        if (gr && gr->gr_name) snprintf(gn, sizeof(gn), "%s", gr->gr_name);
#endif
        DV_HSTAT_SET_STR("st_user", un);
        DV_HSTAT_SET_STR("st_group", gn);
    }
#undef DV_HSTAT_SET_STR
#undef DV_HSTAT_SET_INT
#undef DV_HSTAT_SET_FLOAT
}

void dv_handle_stat(LightValue* result, LightValue* handle) {
    if (!result) return;
    dv_null(result);
    handle = handle ? dv_deref(handle) : NULL;
    if (!handle) return;
    int fd = -1;
    if (handle->type == 1) {                       /* 整数 fd（低级打开口径） */
        fd = (int)handle->i64;
    } else if (handle->type == LV_TYPE_FILE && handle->str) { /* 打开文件句柄 */
        FILE* fp = (FILE*)handle->str;
        fflush(fp);
#ifdef _WIN32
        fd = _fileno(fp);
#else
        fd = fileno(fp);
#endif
    } else {
        return;                                     /* 非法句柄 → null */
    }
    if (fd < 0) return;
    struct stat st;
    if (fstat(fd, &st) != 0) return;                /* 失败 → null，不抛 */
    dv_stat_dict_from_stat(result, &st);
}

/* ---------- T-1093：8 个打开标志常量（对齐 Python 腿 stdlib/builtins.py 的 os.O_*） ----------
 * 0=只读 1=只写 2=新建(O_CREAT) 3=截断(O_TRUNC) 4=追加(O_APPEND)
 * 5=独占(O_EXCL) 6=二进制(O_BINARY，仅 Windows) 7=不跟随符号链接(O_NOFOLLOW，仅 POSIX)
 * 用本平台 <fcntl.h> 宏而不是写死数字：Linux/FreeBSD/macOS 的 O_CREAT/O_TRUNC/...
 * 取值各不相同，宏口径才能与 CPython os.O_* 逐值一致。 */
int64_t dv_open_flag(int64_t which) {
    switch (which) {
        case 0: return (int64_t)O_RDONLY;
        case 1: return (int64_t)O_WRONLY;
#ifdef _WIN32
        case 2: return (int64_t)_O_CREAT;
        case 3: return (int64_t)_O_TRUNC;
        case 4: return (int64_t)_O_APPEND;
        case 5: return (int64_t)_O_EXCL;
        case 6: return (int64_t)_O_BINARY;
        case 7: return 0;
#else
        case 2: return (int64_t)O_CREAT;
        case 3: return (int64_t)O_TRUNC;
        case 4: return (int64_t)O_APPEND;
        case 5: return (int64_t)O_EXCL;
        case 6: return 0;
#ifdef O_NOFOLLOW
        case 7: return (int64_t)O_NOFOLLOW;
#else
        case 7: return 0;
#endif
#endif
        default: return 0;
    }
}

/* ---------- T-1102：低级文件 I/O 族（对齐 stdlib/builtins.py:1860-1877） ----------
 * 低级打开(路径, 标志位, 模式) -> 整数句柄；低级读(句柄, 字节数) -> bytes；
 * 低级写(句柄, 字节) -> 实际写入字节数；低级关闭(句柄) -> null。
 * 失败（非法路径/非法句柄/负长度/非整数句柄）一律抛 IOException，绝不返回假句柄。
 * Windows 走 _open/_read/_write/_close（flags 由调用方按 二进制() 加 _O_BINARY）；
 * POSIX 走 open/read/write/close。低级写接受 bytes 或字符串（原生腿 str 即 UTF-8
 * 字节流；Python 腿 os.write 只收 bytes，此处字符串支为原生边界内的便利扩展）。 */
static void dv_low_io_throw(const char* what, const char* detail, int err) {
    char msg[1024];
    snprintf(msg, sizeof(msg), "%s: %s (errno=%d: %s)",
             what, detail ? detail : "", err, strerror(err));
    LightValue exc;
    dv_null(&exc);
    dv_create_exception_with_cause(&exc, "IOException", msg, NULL);
    dv_throw_exception(&exc);
    dv_free(&exc);
}

#ifdef _WIN32
/* UCRT 的 _close/_read/_write 对越界/已关闭的 fd 会触发 invalid-parameter
 * fail-fast（实测 _close(999999) 直接 0xC0000409 终止，而不是返回 EBADF）。
 * 为了让「非法句柄抛异常」在 Windows 上可恢复，登记经 dv_low_open 打开的
 * 句柄；只有登记过的（或标准 0/1/2）才交给 CRT，其余直接按 EBADF 抛错。 */
#define DV_LOW_MAX_FDS 256
static int dv_low_fd_table[DV_LOW_MAX_FDS] = {0};

static int dv_low_fd_valid(int fd) {
    int i;
    if (fd == 0 || fd == 1 || fd == 2) return 1;
    if (fd < 0) return 0;
    for (i = 0; i < DV_LOW_MAX_FDS; i++) {
        if (dv_low_fd_table[i] == fd) return 1;
    }
    return 0;
}

static void dv_low_fd_add(int fd) {
    int i;
    for (i = 0; i < DV_LOW_MAX_FDS; i++) {
        if (dv_low_fd_table[i] == 0) { dv_low_fd_table[i] = fd; return; }
    }
}

static void dv_low_fd_remove(int fd) {
    int i;
    for (i = 0; i < DV_LOW_MAX_FDS; i++) {
        if (dv_low_fd_table[i] == fd) dv_low_fd_table[i] = 0;
    }
}
#endif

int64_t dv_low_open(const char* path, int64_t flags, int64_t mode) {
    int fd;
    if (!path) {
        dv_low_io_throw("低级打开失败", "(路径为空)", EINVAL);
        return -1;
    }
    errno = 0;
#ifdef _WIN32
    fd = _open(path, (int)flags, (int)mode);
    if (fd >= 0) dv_low_fd_add(fd);
#else
    fd = open(path, (int)flags, (mode_t)mode);
#endif
    if (fd < 0) {
        int err = errno;
        dv_low_io_throw("低级打开失败", path, err ? err : ENOENT);
        return -1;
    }
    return (int64_t)fd;
}

void dv_low_read(LightValue* result, LightValue* handle, int64_t count) {
    int fd;
    char* buf;
    int64_t got;
    if (!result) return;
    dv_null(result);
    handle = handle ? dv_deref(handle) : NULL;
    if (!handle || handle->type != 1) {
        dv_low_io_throw("低级读失败", "句柄必须是整数", EINVAL);
        return;
    }
    fd = (int)handle->i64;
    if (fd < 0) {
        dv_low_io_throw("低级读失败", "非法句柄", EBADF);
        return;
    }
#ifdef _WIN32
    if (!dv_low_fd_valid(fd)) {
        dv_low_io_throw("低级读失败", "非法句柄", EBADF);
        return;
    }
#endif
    if (count < 0) {
        dv_low_io_throw("低级读失败", "读取长度不能为负", EINVAL);
        return;
    }
    if (count > 1073741824LL) count = 1073741824LL;
    buf = dv_tmp_alloc((size_t)count + 1);
    if (!buf) {
        dv_bytes_assign(result, "", 0);
        return;
    }
#ifdef _WIN32
    got = (int64_t)_read(fd, buf, (unsigned int)count);
#else
    got = (int64_t)read(fd, buf, (size_t)count);
#endif
    if (got < 0) {
        int err = errno;
        dv_low_io_throw("低级读失败", "读取句柄失败", err);
        return;
    }
    buf[got] = '\0';
    result->type = LV_TYPE_BYTES;
    result->i64 = got;
    result->f64 = 0.0;
    result->str = buf;
    result->boolean = 0;
    result->list_size = 0;
    result->list_capacity = 0;
    result->list_data = NULL;
}

void dv_low_write(LightValue* result, LightValue* handle, LightValue* data) {
    int fd;
    const char* buf = NULL;
    int64_t len = 0;
    int64_t wrote;
    if (!result) return;
    dv_null(result);
    handle = handle ? dv_deref(handle) : NULL;
    if (!handle || handle->type != 1) {
        dv_low_io_throw("低级写失败", "句柄必须是整数", EINVAL);
        return;
    }
    fd = (int)handle->i64;
    if (fd < 0) {
        dv_low_io_throw("低级写失败", "非法句柄", EBADF);
        return;
    }
#ifdef _WIN32
    if (!dv_low_fd_valid(fd)) {
        dv_low_io_throw("低级写失败", "非法句柄", EBADF);
        return;
    }
#endif
    data = data ? dv_deref(data) : NULL;
    if (data && data->type == LV_TYPE_BYTES && data->str) {
        buf = data->str;
        len = data->i64 > 0 ? data->i64 : 0;
    } else if (data && data->type == 3 && data->str) {
        buf = data->str;
        len = (int64_t)strlen(data->str);
    } else {
        dv_low_io_throw("低级写失败", "数据必须是 bytes 或字符串", EINVAL);
        return;
    }
#ifdef _WIN32
    wrote = (int64_t)_write(fd, buf, (unsigned int)len);
#else
    wrote = (int64_t)write(fd, buf, (size_t)len);
#endif
    if (wrote < 0) {
        int err = errno;
        dv_low_io_throw("低级写失败", "写入句柄失败", err);
        return;
    }
    result->type = 1;
    result->i64 = wrote;
}

void dv_low_close(LightValue* result, LightValue* handle) {
    int fd;
    int rc;
    if (!result) return;
    dv_null(result);
    handle = handle ? dv_deref(handle) : NULL;
    if (!handle || handle->type != 1) {
        dv_low_io_throw("低级关闭失败", "句柄必须是整数", EINVAL);
        return;
    }
    fd = (int)handle->i64;
    if (fd < 0) {
        dv_low_io_throw("低级关闭失败", "非法句柄", EBADF);
        return;
    }
#ifdef _WIN32
    if (!dv_low_fd_valid(fd)) {
        dv_low_io_throw("低级关闭失败", "非法句柄", EBADF);
        return;
    }
    errno = 0;
    rc = _close(fd);
    dv_low_fd_remove(fd);
#else
    errno = 0;
    rc = close(fd);
#endif
    if (rc != 0) {
        int err = errno;
        dv_low_io_throw("低级关闭失败", "关闭句柄失败", err ? err : EBADF);
        return;
    }
}

/* ---------- 排序列表(序列, 反向=False, 键=None) ---------- */
/* 键比较分类：0=NULL/不可比，1=数值(含 bool/decimal)，2=字符串，3=其它。 */
static int dv_sort_key_class(LightValue* v) {
    v = dv_deref(v);
    if (!v) return 0;
    switch (v->type) {
        case 1: case 2: case 5: case LV_TYPE_DECIMAL: return 1;
        case 3: return 2;
        default: return 3;
    }
}

static double dv_sort_num(LightValue* v) {
    v = dv_deref(v);
    if (!v) return 0.0;
    if (v->type == LV_TYPE_DECIMAL && v->str) return atof(v->str);
    return dv_to_f64(v);
}

/* 同类键比较（调用前已确认两类同 class）：-1/0/1。 */
static int dv_sort_cmp_same(LightValue* a, LightValue* b, int cls) {
    a = dv_deref(a); b = dv_deref(b);
    if (cls == 1) {
        double fa = dv_sort_num(a), fb = dv_sort_num(b);
        return fa < fb ? -1 : (fa > fb ? 1 : 0);
    }
    if (cls == 2) {
        const char* sa = (a && a->str) ? a->str : "";
        const char* sb = (b && b->str) ? b->str : "";
        return strcmp(sa, sb);
    }
    char* sa = dv_to_string(a); char* sb = dv_to_string(b);
    int c = strcmp(sa ? sa : "", sb ? sb : "");
    dv_buf_free_raw(sa); dv_buf_free_raw(sb);
    return c;
}

typedef struct { LightValue* elem; LightValue* key; int idx; } DvSortItem;

/* 稳定归并排序：相等键保持原序（reverse 亦然，对齐 Python sorted 的稳定性）。 */
static void dv_sort_items_merge(DvSortItem* a, DvSortItem* tmp, int lo, int mid, int hi, int cls, int rev) {
    int i = lo, j = mid, k = lo;
    while (i < mid && j < hi) {
        int c = dv_sort_cmp_same(a[i].key, a[j].key, cls);
        if (rev) c = -c;
        /* c<=0 取左侧 → 相等时保序（稳定） */
        tmp[k++] = (c <= 0) ? a[i++] : a[j++];
    }
    while (i < mid) tmp[k++] = a[i++];
    while (j < hi) tmp[k++] = a[j++];
    for (i = lo; i < hi; i++) a[i] = tmp[i];
}
static void dv_sort_items_msort(DvSortItem* a, DvSortItem* tmp, int lo, int hi, int cls, int rev) {
    if (hi - lo <= 1) return;
    int mid = lo + (hi - lo) / 2;
    dv_sort_items_msort(a, tmp, lo, mid, cls, rev);
    dv_sort_items_msort(a, tmp, mid, hi, cls, rev);
    dv_sort_items_merge(a, tmp, lo, mid, hi, cls, rev);
}

static void dv_sort_type_error(void) {
    LightValue ex; dv_null(&ex);
    dv_create_exception_with_cause(&ex, "运行时错误",
        "排序列表: 不可比较的类型（数值与字符串等混合类型不可排序）", NULL);
    dv_throw_exception(&ex);
    dv_free(&ex);
}

void dv_sort_list_ex(LightValue* result, LightValue* seq, LightValue* reverse, LightValue* key) {
    if (!result) return;
    dv_list_new(result);
    seq = seq ? dv_deref(seq) : NULL;
    if (!seq || (seq->type != 4 && seq->type != LV_TYPE_TUPLE)) {
        if (seq && seq->type != 0) dv_clone(result, seq);  /* 非序列：按值返回 */
        return;
    }
    int n = seq->list_size;
    if (n <= 0) return;                              /* 空/单元素无需比较 */
    if (n == 1) {
        LightValue* c = (LightValue*)malloc(sizeof(LightValue));
        dv_deep_clone(c, dv_deref(seq->list_data[0]));
        dv_list_add_internal(result, c);
        return;
    }
    int rev = reverse ? dv_to_bool(dv_deref(reverse)) : 0;
    LightValue* keyfn = key ? dv_deref(key) : NULL;
    int has_key = keyfn && keyfn->type == LV_TYPE_FUNCTION;

    DvSortItem* items = (DvSortItem*)malloc((size_t)n * sizeof(DvSortItem));
    DvSortItem* tmp = (DvSortItem*)malloc((size_t)n * sizeof(DvSortItem));
    if (!items || !tmp) { free(items); free(tmp); return; }

    int cls = -1;
    for (int i = 0; i < n; i++) {
        LightValue* e = dv_deref(seq->list_data[i]);
        items[i].elem = (LightValue*)malloc(sizeof(LightValue));
        dv_deep_clone(items[i].elem, e);
        items[i].idx = i;
        if (has_key) {
            /* 键函数只读元素：直接传元素本体（struct 拷贝、不转移所有权），
             * 绝不 dv_clone+dv_free——dv_clone 对 DICT 是浅拷贝（共享 list_data），
             * dv_free 会释放共享存储，令键函数返回的 REF 悬空、排序键被破坏。
             * 结果再 dv_deep_clone 到独立槽，彻底脱离临时/REF 生命周期。 */
            LightValue argv[1]; argv[0] = *e;
            LightValue kres; dv_null(&kres);
            dv_call_value(&kres, keyfn, argv, 1);
            items[i].key = (LightValue*)malloc(sizeof(LightValue));
            dv_deep_clone(items[i].key, dv_deref(&kres));
            dv_free(&kres);
        } else {
            items[i].key = items[i].elem;            /* 无键：按元素自身比较 */
        }
        int c = dv_sort_key_class(items[i].key);
        if (cls < 0) cls = c;
        else if (cls != c) { free(items); free(tmp); dv_sort_type_error(); return; }
    }
    if (cls == 0 || cls == 3) { free(items); free(tmp); dv_sort_type_error(); return; }

    dv_sort_items_msort(items, tmp, 0, n, cls, rev);

    dv_list_new(result);
    for (int i = 0; i < n; i++) {
        LightValue* c = (LightValue*)malloc(sizeof(LightValue));
        dv_clone(c, items[i].elem);                  /* 新列表持有独立副本 */
        dv_list_add_internal(result, c);
    }
    free(items);
    free(tmp);
}

/* ================================================================
 * T-1123：复制目录 / 查找目录列表 原生原语
 * ================================================================ */

static void dv_find_push_str(LightValue* result, const char* s) {
    LightValue* e = (LightValue*)malloc(sizeof(LightValue));
    if (!e) return;
    dv_str(e, s);
    dv_list_add_internal(result, e);
}

static int dv_copy_dir_impl(const char* src, const char* dst) {
#ifdef _WIN32
    char search[1024];
    snprintf(search, sizeof(search), "%s\\*", src);
    WIN32_FIND_DATAA fd;
    HANDLE h = FindFirstFileA(search, &fd);
    if (h == INVALID_HANDLE_VALUE) return -1;
    int rc = 0;
    do {
        if (strcmp(fd.cFileName, ".") == 0 || strcmp(fd.cFileName, "..") == 0) continue;
        char sc[1024], dc[1024];
        snprintf(sc, sizeof(sc), "%s\\%s", src, fd.cFileName);
        snprintf(dc, sizeof(dc), "%s\\%s", dst, fd.cFileName);
        if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) {
            if (dv_makedirs(dc) != 0 || dv_copy_dir_impl(sc, dc) != 0) rc = -1;
        } else {
            if (dv_copy_file(sc, dc) != 0) rc = -1;
        }
    } while (FindNextFileA(h, &fd));
    FindClose(h);
    return rc;
#else
    DIR* d = opendir(src);
    if (!d) return -1;
    int rc = 0;
    struct dirent* e;
    while ((e = readdir(d)) != NULL) {
        if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0) continue;
        char sc[1024], dc[1024];
        snprintf(sc, sizeof(sc), "%s/%s", src, e->d_name);
        snprintf(dc, sizeof(dc), "%s/%s", dst, e->d_name);
        if (dv_is_dir(sc)) {
            if (dv_makedirs(dc) != 0 || dv_copy_dir_impl(sc, dc) != 0) rc = -1;
        } else {
            if (dv_copy_file(sc, dc) != 0) rc = -1;
        }
    }
    closedir(d);
    return rc;
#endif
}

int dv_copy_dir(const char* src, const char* dst) {
    if (!src || !dst || !*src || !*dst) return -1;
    if (!dv_is_dir(src)) return -1;
    if (dv_makedirs(dst) != 0 && !dv_is_dir(dst)) return -1;
    return dv_copy_dir_impl(src, dst);
}

static void dv_find_dir_walk(const char* dir, const char* pattern, LightValue* result) {
#ifdef _WIN32
    char search[1024];
    snprintf(search, sizeof(search), "%s\\*", dir);
    WIN32_FIND_DATAA fd;
    HANDLE h = FindFirstFileA(search, &fd);
    if (h == INVALID_HANDLE_VALUE) return;
    do {
        if (strcmp(fd.cFileName, ".") == 0 || strcmp(fd.cFileName, "..") == 0) continue;
        char full[1024];
        snprintf(full, sizeof(full), "%s\\%s", dir, fd.cFileName);
        if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) {
            dv_find_dir_walk(full, pattern, result);
        } else if (dv_glob_match_impl(pattern, fd.cFileName)) {
            dv_find_push_str(result, full);
        }
    } while (FindNextFileA(h, &fd));
    FindClose(h);
#else
    DIR* d = opendir(dir);
    if (!d) return;
    struct dirent* e;
    while ((e = readdir(d)) != NULL) {
        if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0) continue;
        char full[1024];
        snprintf(full, sizeof(full), "%s/%s", dir, e->d_name);
        if (dv_is_dir(full)) {
            dv_find_dir_walk(full, pattern, result);
        } else if (dv_is_file(full) && dv_glob_match_impl(pattern, e->d_name)) {
            dv_find_push_str(result, full);
        }
    }
    closedir(d);
#endif
}

static void dv_find_dir_top(const char* dir, const char* pattern, LightValue* result) {
#ifdef _WIN32
    char search[1024];
    snprintf(search, sizeof(search), "%s\\*", dir);
    WIN32_FIND_DATAA fd;
    HANDLE h = FindFirstFileA(search, &fd);
    if (h == INVALID_HANDLE_VALUE) return;
    do {
        if (strcmp(fd.cFileName, ".") == 0 || strcmp(fd.cFileName, "..") == 0) continue;
        if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) continue;
        if (!dv_glob_match_impl(pattern, fd.cFileName)) continue;
        char full[1024];
        snprintf(full, sizeof(full), "%s\\%s", dir, fd.cFileName);
        dv_find_push_str(result, full);
    } while (FindNextFileA(h, &fd));
    FindClose(h);
#else
    DIR* d = opendir(dir);
    if (!d) return;
    struct dirent* e;
    while ((e = readdir(d)) != NULL) {
        if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0) continue;
        if (!dv_glob_match_impl(pattern, e->d_name)) continue;
        char full[1024];
        snprintf(full, sizeof(full), "%s/%s", dir, e->d_name);
        if (!dv_is_file(full)) continue;
        dv_find_push_str(result, full);
    }
    closedir(d);
#endif
}

void dv_find_dir_list(LightValue* result, const char* path, LightValue* pattern, int64_t recursive) {
    if (!result) return;
    dv_list_new(result);
    if (!path || !*path) return;
    LightValue* pv = pattern ? dv_deref(pattern) : NULL;
    if (!pv || pv->type != 3 || !pv->str) {
        dv_free(result);
        dv_list_dir(result, path);
        return;
    }
    if (recursive) dv_find_dir_walk(path, pv->str, result);
    else dv_find_dir_top(path, pv->str, result);
}

/* ================================================================
 * UTF8增量解码器（T-1813）
 * 有状态增量 UTF-8 解码器：src 后端映射到 codecs.getincrementaldecoder("utf-8")("replace")，
 * 原生腿复用上方 dv_utf8_decode_cp / dv_utf8_seq_len 同一套 UTF-8 内核，
 * 非法序列按 U+FFFD（errors="replace" 同口径）处理，不完整尾部留待下一块拼接。
 * 类实例字段：残尾（pending 字节的十六进制串）、已替换（是否出现过非法序列替换）。
 * ================================================================ */
#define DV_UTF8_DEC_CLASS "UTF8增量解码器"

static int dv_utf8_hexval(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static void dv_utf8_hex_encode(const unsigned char* p, size_t n, char* out) {
    static const char H[] = "0123456789abcdef";
    for (size_t i = 0; i < n; i++) {
        out[2 * i] = H[(p[i] >> 4) & 0xF];
        out[2 * i + 1] = H[p[i] & 0xF];
    }
    out[2 * n] = '\0';
}

static size_t dv_utf8_hex_decode(const char* s, unsigned char* out, size_t cap) {
    if (!s) return 0;
    size_t n = strlen(s);
    size_t bytes = n / 2;
    if (bytes > cap) bytes = cap;
    for (size_t i = 0; i < bytes; i++) {
        int hi = dv_utf8_hexval(s[2 * i]);
        int lo = dv_utf8_hexval(s[2 * i + 1]);
        if (hi < 0 || lo < 0) return i;
        out[i] = (unsigned char)((hi << 4) | lo);
    }
    return bytes;
}

static void dv_utf8_dec_load_tail(LightValue* self, unsigned char* out, size_t* len) {
    *len = 0;
    LightValue v;
    dv_null(&v);
    dv_class_get_member(&v, self, "残尾");
    if (v.type == 3 && v.str) {
        *len = dv_utf8_hex_decode(v.str, out, 16);
    }
    dv_free(&v);
}

static void dv_utf8_dec_store_tail(LightValue* self, const unsigned char* p, size_t n) {
    char hex[40];
    if (n == 0 || !p) hex[0] = '\0';
    else dv_utf8_hex_encode(p, n > 16 ? 16 : n, hex);
    LightValue v;
    dv_str(&v, hex);
    dv_class_set_member(self, "残尾", &v);
    dv_free(&v);
}

static int dv_utf8_dec_get_replaced(LightValue* self) {
    LightValue v;
    dv_null(&v);
    dv_class_get_member(&v, self, "已替换");
    int r = 0;
    if (v.type == 1) r = v.i64 ? 1 : 0;
    else if (v.type == 5) r = v.boolean ? 1 : 0;
    else if (v.type == 3 && v.str) r = (strcmp(v.str, "1") == 0) ? 1 : 0;
    dv_free(&v);
    return r;
}

static void dv_utf8_dec_set_replaced(LightValue* self, int r) {
    LightValue v;
    dv_bool(&v, r ? 1 : 0);
    dv_class_set_member(self, "已替换", &v);
}

typedef struct {
    unsigned char* data;
    size_t len;
    size_t cap;
} DvU8Out;

static int dv_u8out_put(DvU8Out* o, const unsigned char* p, size_t n) {
    if (!o || !p || n == 0) return 1;
    if (o->len + n + 1 > o->cap) {
        size_t nc = o->cap ? o->cap * 2 : 64;
        while (nc < o->len + n + 1) nc *= 2;
        unsigned char* nd = (unsigned char*)realloc(o->data, nc);
        if (!nd) return 0;
        o->data = nd;
        o->cap = nc;
    }
    memcpy(o->data + o->len, p, n);
    o->len += n;
    o->data[o->len] = '\0';
    return 1;
}

static void dv_utf8_dec_method_decode(LightValue* result, LightValue* self,
                                      LightValue* args, int num_args) {
    if (result) dv_null(result);
    if (!self) return;
    const unsigned char* in = NULL;
    size_t inlen = 0;
    if (args && num_args >= 1) {
        LightValue* a = dv_deref(&args[0]);
        if (a && a->type == LV_TYPE_BYTES) {
            in = (const unsigned char*)a->str;
            inlen = a->i64 > 0 ? (size_t)a->i64 : 0;
        } else if (a && a->type == 3 && a->str) {
            in = (const unsigned char*)a->str;
            inlen = strlen(a->str);
        }
    }
    int final_flag = 0;
    if (args && num_args >= 2) {
        LightValue* f = dv_deref(&args[1]);
        if (f) {
            if (f->type == 5) final_flag = f->boolean ? 1 : 0;
            else if (f->type == 1) final_flag = f->i64 ? 1 : 0;
            else if (f->type == 3 && f->str && f->str[0]) {
                final_flag = (strcmp(f->str, "假") != 0 && strcmp(f->str, "false") != 0
                              && strcmp(f->str, "0") != 0);
            }
        }
    }
    unsigned char pend[16];
    size_t pend_len = 0;
    dv_utf8_dec_load_tail(self, pend, &pend_len);
    size_t total = pend_len + inlen;
    unsigned char* buf = (unsigned char*)malloc(total ? total : 1);
    if (!buf) {
        if (result) dv_str(result, "");
        return;
    }
    if (pend_len) memcpy(buf, pend, pend_len);
    if (inlen && in) memcpy(buf + pend_len, in, inlen);

    DvU8Out out;
    out.data = NULL;
    out.len = 0;
    out.cap = 0;
    int replaced = 0;
    static const unsigned char REPL[3] = {0xEF, 0xBF, 0xBD};
    size_t i = 0;
    size_t keep_from = total;
    while (i < total) {
        unsigned char c = buf[i];
        if (c < 0x80) {
            dv_u8out_put(&out, &c, 1);
            i++;
            continue;
        }
        int need = 0;
        unsigned char second_lo = 0x80, second_hi = 0xBF;
        if (c >= 0xC2 && c <= 0xDF) {
            need = 2;
        } else if (c >= 0xE0 && c <= 0xEF) {
            need = 3;
            if (c == 0xE0) second_lo = 0xA0;   /* 禁止过长编码 */
            if (c == 0xED) second_hi = 0x9F;   /* 禁止 UTF-16 代理区 */
        } else if (c >= 0xF0 && c <= 0xF4) {
            need = 4;
            if (c == 0xF0) second_lo = 0x90;   /* 禁止过长编码 */
            if (c == 0xF4) second_hi = 0x8F;   /* <= U+10FFFF */
        } else {
            dv_u8out_put(&out, REPL, 3);
            replaced = 1;
            i++;
            continue;
        }
        size_t avail = total - i;
        int bad = 0;
        size_t j = 1;
        size_t limit = (avail < (size_t)need) ? avail : (size_t)need;
        for (; j < limit; j++) {
            unsigned char b = buf[i + j];
            int ok = (b >= 0x80 && b <= 0xBF);
            if (j == 1 && (b < second_lo || b > second_hi)) ok = 0;
            if (!ok) { bad = 1; break; }
        }
        if (bad) {
            /* 非法 continuation：只替换已确认的最大合法前缀（j 字节）为 1 个 U+FFFD，
               随后从出错字节重新解码（与 Python errors="replace" 同口径）。 */
            dv_u8out_put(&out, REPL, 3);
            replaced = 1;
            i += j;
            continue;
        }
        if (avail < (size_t)need) {
            if (final_flag) {
                dv_u8out_put(&out, REPL, 3);
                replaced = 1;
                i = total;
                keep_from = total;
                break;
            }
            keep_from = i;
            break;
        }
        /* 完整且合法的 UTF-8 序列：原样输出字节 */
        dv_u8out_put(&out, buf + i, (size_t)need);
        i += need;
    }
    if (final_flag) keep_from = total;
    dv_utf8_dec_store_tail(self, keep_from < total ? buf + keep_from : NULL,
                           keep_from < total ? total - keep_from : 0);
    if (replaced) dv_utf8_dec_set_replaced(self, 1);

    if (out.data && out.len > 0) {
        dv_str(result, (const char*)out.data);
    } else {
        dv_str(result, "");
    }
    free(out.data);
    free(buf);
}

static void dv_utf8_dec_method_tail_len(LightValue* result, LightValue* self,
                                        LightValue* args, int num_args) {
    (void)args; (void)num_args;
    if (result) dv_int(result, 0);
    if (!self) return;
    unsigned char tmp[16];
    size_t n = 0;
    dv_utf8_dec_load_tail(self, tmp, &n);
    if (result) dv_int(result, (int64_t)n);
}

static void dv_utf8_dec_method_has_replaced(LightValue* result, LightValue* self,
                                            LightValue* args, int num_args) {
    (void)args; (void)num_args;
    if (!result) return;
    dv_bool(result, self ? dv_utf8_dec_get_replaced(self) : 0);
}

static void dv_utf8_decoder_register(void) {
    if (dv_find_class(DV_UTF8_DEC_CLASS)) return;
    dv_register_class(DV_UTF8_DEC_CLASS, "");
    dv_register_attr(DV_UTF8_DEC_CLASS, "残尾");
    dv_register_attr(DV_UTF8_DEC_CLASS, "已替换");
    dv_register_method(DV_UTF8_DEC_CLASS, "增量解码", (void*)dv_utf8_dec_method_decode);
    dv_register_method(DV_UTF8_DEC_CLASS, "取残尾长度", (void*)dv_utf8_dec_method_tail_len);
    dv_register_method(DV_UTF8_DEC_CLASS, "有替换", (void*)dv_utf8_dec_method_has_replaced);
}
