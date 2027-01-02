/*
 * 光明独立编译器（ADR-1A / T-1850）最小原生驱动与前端
 *
 * 目标：在客户机无 Python、无系统 clang 的环境下，独立完成
 *   light compile --backend llvm-typed hello.light [-o hello]
 * 的全链路：解析 hello 子集（中文关键字、缩进、字符串、整数、函数、打印）
 * → 直接生成 LLVM IR（typed runtime ABI）→ 调用随包私有工具链编译链接
 * → 产出原生可执行文件（链接 1B 预编译 runtime + mbedTLS 静态库）。
 *
 * 设计边界（1A）：
 *   - 仅覆盖 hello 最小子集；未覆盖语法/内建一律显式报错并标 [1A未覆盖/2F]，
 *     绝不静默忽略或伪造成功；
 *   - 运行期不调用 Python、不通过 shell、不依赖 PATH 中的 clang/ld；
 *   - 私有工具链由 scripts/indep_build_compiler.py 随包准备，
 *     通过 $LIGHT_TOOLCHAIN_DIR / $LIGHT_HOME/toolchain/<triple> / 包内相对路径定位；
 *   - 预编译运行时从包内 lib/liblight_runtime_typed.a 与 lib/tls/libmbed*.a 读取，
 *     不在客户机重新编译 runtime_typed.c；
 *   - --version 与 compile 子命令保持客户机脚本兼容。
 *
 * 未覆盖语法/内建（记入阶段 2F 待办）：
 *   如果/否则/当/遍历/类/列表/字典/浮点/多模块导入/异常/闭包/各类标准库内建等。
 */

#define _POSIX_C_SOURCE 200809L
#ifndef _DARWIN_C_SOURCE
#define _DARWIN_C_SOURCE
#endif

#include <ctype.h>
#include <errno.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif

#ifdef _WIN32
#include <process.h>
#include <windows.h>
#endif

#ifndef LIGHT_TARGET_TRIPLE
#ifdef __APPLE__
#if defined(__aarch64__)
#define LIGHT_TARGET_TRIPLE "arm64-apple-macosx"
#else
#define LIGHT_TARGET_TRIPLE "x86_64-apple-macosx"
#endif
#elif defined(_WIN32)
#if defined(_M_ARM64)
#define LIGHT_TARGET_TRIPLE "aarch64-pc-windows-msvc"
#else
#define LIGHT_TARGET_TRIPLE "x86_64-pc-windows-msvc"
#endif
#else
#if defined(__aarch64__)
#define LIGHT_TARGET_TRIPLE "aarch64-unknown-linux-gnu"
#else
#define LIGHT_TARGET_TRIPLE "x86_64-unknown-linux-gnu"
#endif
#endif
#endif

#ifndef LIGHT_COMPILER_VERSION
#define LIGHT_COMPILER_VERSION "0.4.6"
#endif

/* ============================== 通用工具 ============================== */

static void die(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fputs("light: 错误: ", stderr);
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
    exit(1);
}

static void *xmalloc(size_t n) {
    void *p = malloc(n ? n : 1);
    if (!p) die("内存不足");
    return p;
}

static void *xcalloc(size_t n, size_t sz) {
    void *p = calloc(n ? n : 1, sz ? sz : 1);
    if (!p) die("内存不足");
    return p;
}

static void *xrealloc(void *p, size_t n) {
    void *q = realloc(p, n ? n : 1);
    if (!q) die("内存不足");
    return q;
}

static char *xstrdup(const char *s) {
    char *p = xmalloc(strlen(s) + 1);
    strcpy(p, s);
    return p;
}

static char *xstrndup(const char *s, size_t n) {
    char *p = xmalloc(n + 1);
    memcpy(p, s, n);
    p[n] = '\0';
    return p;
}

typedef struct {
    char *data;
    size_t len;
    size_t cap;
} StrBuf;

static void sb_init(StrBuf *b) {
    b->cap = 256;
    b->len = 0;
    b->data = xmalloc(b->cap);
    b->data[0] = '\0';
}

static void sb_reserve(StrBuf *b, size_t extra) {
    if (b->len + extra + 1 <= b->cap) return;
    while (b->len + extra + 1 > b->cap) b->cap = b->cap * 2 + 64;
    b->data = xrealloc(b->data, b->cap);
}

static void sb_putn(StrBuf *b, const char *s, size_t n) {
    sb_reserve(b, n);
    memcpy(b->data + b->len, s, n);
    b->len += n;
    b->data[b->len] = '\0';
}

static void sb_puts(StrBuf *b, const char *s) {
    sb_putn(b, s, strlen(s));
}

static void sb_putc(StrBuf *b, char c) {
    sb_reserve(b, 1);
    b->data[b->len++] = c;
    b->data[b->len] = '\0';
}

static void sb_printf(StrBuf *b, const char *fmt, ...) {
    char tmp[1024];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(tmp, sizeof(tmp), fmt, ap);
    va_end(ap);
    if (n < 0) die("格式化失败");
    if ((size_t)n < sizeof(tmp)) {
        sb_putn(b, tmp, (size_t)n);
    } else {
        char *big = xmalloc((size_t)n + 1);
        va_start(ap, fmt);
        vsnprintf(big, (size_t)n + 1, fmt, ap);
        va_end(ap);
        sb_putn(b, big, (size_t)n);
        free(big);
    }
}

static int file_exists(const char *p) {
    struct stat st;
    return p && *p && stat(p, &st) == 0 && S_ISREG(st.st_mode);
}

static int dir_exists(const char *p) {
    struct stat st;
    return p && *p && stat(p, &st) == 0 && S_ISDIR(st.st_mode);
}

static int ends_with(const char *s, const char *suf) {
    size_t n = strlen(s), m = strlen(suf);
    return n >= m && strcmp(s + n - m, suf) == 0;
}

static char *path_join(const char *a, const char *b) {
    size_t na = strlen(a), nb = strlen(b);
    int slash = na > 0 && a[na - 1] != '/';
    char *p = xmalloc(na + (size_t)slash + nb + 1);
    memcpy(p, a, na);
    if (slash) p[na++] = '/';
    memcpy(p + na, b, nb + 1);
    return p;
}

static char *path_dirname(const char *p) {
    const char *slash = strrchr(p, '/');
    if (!slash) return xstrdup(".");
    if (slash == p) return xstrdup("/");
    return xstrndup(p, (size_t)(slash - p));
}

static char *read_text_file(const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) die("无法读取文件 %s: %s", path, strerror(errno));
    if (fseek(f, 0, SEEK_END) != 0) die("无法定位文件 %s", path);
    long sz = ftell(f);
    if (sz < 0) die("无法读取文件大小 %s", path);
    rewind(f);
    char *buf = xmalloc((size_t)sz + 1);
    size_t got = fread(buf, 1, (size_t)sz, f);
    fclose(f);
    buf[got] = '\0';
    return buf;
}

static char *trim_ws(char *s) {
    while (*s == ' ' || *s == '\t' || *s == '\r' || *s == '\n') s++;
    char *e = s + strlen(s);
    while (e > s && (e[-1] == ' ' || e[-1] == '\t' || e[-1] == '\r' || e[-1] == '\n')) *--e = '\0';
    return s;
}

static char *read_marker_file(const char *path) {
    if (!file_exists(path)) return NULL;
    char *raw = read_text_file(path);
    char *t = trim_ws(raw);
    char *out = xstrdup(t);
    free(raw);
    return out;
}

/* ============================== UTF-8 / 关键字 ============================== */

static int starts(const char *s, const char *lit) {
    return strncmp(s, lit, strlen(lit)) == 0;
}

static const char *skip_spaces(const char *p) {
    while (*p == ' ' || *p == '\t') p++;
    return p;
}

/* 中文/全角标点：读标识符时要停下，避免把 "：" "，" "（" 等吞进标识符 */
static int punct_len_at(const char *p) {
    static const char *puncts[] = {
        "：", "，", "（", "）", "。", "、", "；", "！", "？", "“", "”", NULL
    };
    for (int i = 0; puncts[i]; i++) {
        size_t n = strlen(puncts[i]);
        if (strncmp(p, puncts[i], n) == 0) return (int)n;
    }
    return 0;
}

static int is_ascii_delim(unsigned char c) {
    return c == 0 || c == ' ' || c == '\t' || c == '\r' || c == '\n' ||
           c == '(' || c == ')' || c == '+' || c == '-' || c == '*' ||
           c == '/' || c == '%' || c == '<' || c == '>' || c == '=' ||
           c == ',' || c == '"' || c == '#' || c == ':';
}

static char *read_ident(const char **pp, int line) {
    const char *p = skip_spaces(*pp);
    const char *start = p;
    while (*p) {
        if (punct_len_at(p) > 0) break;
        unsigned char c = (unsigned char)*p;
        if (c < 0x80) {
            if (is_ascii_delim(c)) break;
            if (!(isalnum(c) || c == '_')) break;
            p++;
        } else {
            /* 合法 UTF-8 多字节序列按整个码点读入 */
            int extra = 0;
            if ((c & 0xE0) == 0xC0) extra = 1;
            else if ((c & 0xF0) == 0xE0) extra = 2;
            else if ((c & 0xF8) == 0xF0) extra = 3;
            else break;
            for (int i = 0; i < extra; i++) {
                if (((unsigned char)p[1 + i] & 0xC0) != 0x80) {
                    die("第 %d 行：非法 UTF-8 字节序列", line);
                }
            }
            p += 1 + extra;
        }
    }
    if (p == start) return NULL;
    *pp = p;
    return xstrndup(start, (size_t)(p - start));
}

static void expect_colon(const char **pp, int line) {
    const char *p = skip_spaces(*pp);
    if (starts(p, "：")) {
        *pp = p + strlen("：");
        return;
    }
    if (*p == ':') {
        *pp = p + 1;
        return;
    }
    die("第 %d 行：缺少中文冒号“：”", line);
}

/* ============================== AST ============================== */

typedef enum {
    EX_INT, EX_STR, EX_BOOL, EX_VAR, EX_CALL, EX_BIN, EX_UNARY
} ExprKind;

typedef struct Expr Expr;
struct Expr {
    ExprKind kind;
    int line;
    long long ival;
    char *sval;       /* STR 文本 / VAR 变量名 / CALL 函数名 / BIN op */
    Expr *a;
    Expr *b;
    Expr **args;
    int nargs;
};

typedef enum { ST_SET, ST_PRINT, ST_RETURN, ST_EXPR } StmtKind;

typedef struct Stmt Stmt;
struct Stmt {
    StmtKind kind;
    int line;
    char *name;   /* SET 变量名 */
    Expr *expr;   /* 值/打印/返回/表达式语句 */
};

typedef struct {
    char *name;
    char **params;
    int nparams;
    Stmt **body;
    int nbody;
} Func;

typedef struct {
    Func *funcs;
    int nfuncs;
    Stmt **main_stmts;
    int nmain;
} Module;

static Expr *new_expr(ExprKind kind, int line) {
    Expr *e = xcalloc(1, sizeof(Expr));
    e->kind = kind;
    e->line = line;
    return e;
}

/* ============================== 表达式解析 ============================== */

typedef struct {
    const char *s;
    size_t pos;
    int line;
} EParser;

static void ep_skip(EParser *ep) {
    while (ep->s[ep->pos] == ' ' || ep->s[ep->pos] == '\t') ep->pos++;
}

static int ep_peek(EParser *ep, const char *lit) {
    ep_skip(ep);
    return strncmp(ep->s + ep->pos, lit, strlen(lit)) == 0;
}

static int ep_take(EParser *ep, const char *lit) {
    if (ep_peek(ep, lit)) {
        ep->pos += strlen(lit);
        return 1;
    }
    return 0;
}

static void ep_expect_close(EParser *ep) {
    ep_skip(ep);
    if (ep_take(ep, ")")) return;
    if (ep_take(ep, "）")) return;
    die("第 %d 行：缺少右括号", ep->line);
}


static Expr *parse_expr(EParser *ep);

static Expr *parse_primary(EParser *ep) {
    ep_skip(ep);
    if (ep->s[ep->pos] == '"') {
        ep->pos++;
        StrBuf b;
        sb_init(&b);
        while (1) {
            char c = ep->s[ep->pos];
            if (!c) die("第 %d 行：字符串未闭合", ep->line);
            if (c == '"') {
                ep->pos++;
                break;
            }
            if (c == '\\') {
                ep->pos++;
                char e = ep->s[ep->pos];
                if (!e) die("第 %d 行：字符串转义未结束", ep->line);
                ep->pos++;
                switch (e) {
                    case 'n': sb_putc(&b, '\n'); break;
                    case 't': sb_putc(&b, '\t'); break;
                    case 'r': sb_putc(&b, '\r'); break;
                    case '\\': sb_putc(&b, '\\'); break;
                    case '"': sb_putc(&b, '"'); break;
                    case '0': sb_putc(&b, '\0'); break;
                    default:
                        die("第 %d 行：不支持的字符串转义 \\%c（[1A未覆盖/2F]）", ep->line, e);
                }
            } else {
                sb_putc(&b, c);
                ep->pos++;
            }
        }
        Expr *ex = new_expr(EX_STR, ep->line);
        ex->sval = b.data;
        return ex;
    }
    if (ep_take(ep, "（") || ep_take(ep, "(")) {
        Expr *inner = parse_expr(ep);
        ep_expect_close(ep);
        return inner;
    }
    ep_skip(ep);
    if (isdigit((unsigned char)ep->s[ep->pos])) {
        const char *start = ep->s + ep->pos;
        char *end = NULL;
        errno = 0;
        long long v = strtoll(start, &end, 10);
        if (errno != 0 || end == start) die("第 %d 行：整数字面量非法", ep->line);
        ep->pos += (size_t)(end - start);
        if (ep->s[ep->pos] == '.') {
            die("第 %d 行：浮点字面量未覆盖（[1A未覆盖/2F]）", ep->line);
        }
        if (end[0] != '\0' && !is_ascii_delim((unsigned char)end[0]) && !punct_len_at(end)) {
            die("第 %d 行：整数字面量非法续接字符", ep->line);
        }
        Expr *ex = new_expr(EX_INT, ep->line);
        ex->ival = v;
        return ex;
    }
    const char *before = ep->s + ep->pos;
    char *ident = read_ident(&before, ep->line);
    if (!ident) die("第 %d 行：表达式意外结束或出现无法解析字符 '%c'", ep->line,
                    ep->s[ep->pos] ? ep->s[ep->pos] : '?');
    ep->pos = (size_t)(before - ep->s);
    if (strcmp(ident, "真") == 0 || strcmp(ident, "假") == 0) {
        Expr *ex = new_expr(EX_BOOL, ep->line);
        ex->ival = strcmp(ident, "真") == 0 ? 1 : 0;
        free(ident);
        return ex;
    }
    ep_skip(ep);
    if (ep_take(ep, "(") || ep_take(ep, "（")) {
        Expr *call = new_expr(EX_CALL, ep->line);
        call->sval = ident;
        Expr **args = NULL;
        int n = 0, cap = 0;
        while (1) {
            ep_skip(ep);
            if (ep_take(ep, ")")) break;
            if (ep_take(ep, "）")) break;
            Expr *arg = parse_expr(ep);
            if (n == cap) {
                cap = cap ? cap * 2 : 4;
                args = xrealloc(args, sizeof(Expr *) * (size_t)cap);
            }
            args[n++] = arg;
            ep_skip(ep);
            if (ep_take(ep, ")")) break;
            if (ep_take(ep, "）")) break;
            if (!ep_take(ep, ",") && !ep_take(ep, "，")) {
                die("第 %d 行：函数调用参数之间缺少逗号", ep->line);
            }
        }
        call->args = args;
        call->nargs = n;
        return call;
    }
    Expr *var = new_expr(EX_VAR, ep->line);
    var->sval = ident;
    return var;
}

static Expr *parse_unary(EParser *ep);

static Expr *parse_mul(EParser *ep) {
    Expr *left = parse_unary(ep);
    while (1) {
        ep_skip(ep);
        const char *op = NULL;
        if (ep_take(ep, "*")) op = "*";
        else if (ep_take(ep, "/")) op = "/";
        else if (ep_take(ep, "%")) op = "%";
        if (!op) break;
        Expr *right = parse_unary(ep);
        Expr *ex = new_expr(EX_BIN, ep->line);
        ex->sval = xstrdup(op);
        ex->a = left;
        ex->b = right;
        left = ex;
    }
    return left;
}

static Expr *parse_add(EParser *ep) {
    Expr *left = parse_mul(ep);
    while (1) {
        ep_skip(ep);
        const char *op = NULL;
        if (ep_take(ep, "+")) op = "+";
        else if (ep_take(ep, "-")) op = "-";
        if (!op) break;
        Expr *right = parse_mul(ep);
        Expr *ex = new_expr(EX_BIN, ep->line);
        ex->sval = xstrdup(op);
        ex->a = left;
        ex->b = right;
        left = ex;
    }
    return left;
}

static Expr *parse_cmp(EParser *ep) {
    Expr *left = parse_add(ep);
    while (1) {
        ep_skip(ep);
        const char *op = NULL;
        if (ep_take(ep, "==")) op = "==";
        else if (ep_take(ep, "!=")) op = "!=";
        else if (ep_take(ep, "<=")) op = "<=";
        else if (ep_take(ep, ">=")) op = ">=";
        else if (ep_take(ep, "<")) op = "<";
        else if (ep_take(ep, ">")) op = ">";
        if (!op) break;
        Expr *right = parse_add(ep);
        Expr *ex = new_expr(EX_BIN, ep->line);
        ex->sval = xstrdup(op);
        ex->a = left;
        ex->b = right;
        left = ex;
    }
    return left;
}

static Expr *parse_unary(EParser *ep) {
    ep_skip(ep);
    if (ep_take(ep, "-")) {
        Expr *ex = new_expr(EX_UNARY, ep->line);
        ex->sval = xstrdup("-");
        ex->a = parse_unary(ep);
        return ex;
    }
    return parse_primary(ep);
}

static Expr *parse_expr(EParser *ep) {
    return parse_cmp(ep);
}

static Expr *parse_full_expr(const char *text, int line) {
    EParser ep;
    ep.s = text;
    ep.pos = 0;
    ep.line = line;
    Expr *e = parse_expr(&ep);
    ep_skip(&ep);
    if (ep.s[ep.pos] != '\0') {
        die("第 %d 行：表达式尾部无法解析: %s", line, ep.s + ep.pos);
    }
    return e;
}

/* ============================== 行解析 ============================== */

static void strip_comment(char *line) {
    int in_str = 0;
    for (char *p = line; *p; p++) {
        if (*p == '"' && (p == line || p[-1] != '\\')) in_str = !in_str;
        if (!in_str && *p == '#') {
            *p = '\0';
            return;
        }
    }
}

static int line_is_blank(const char *s) {
    while (*s == ' ' || *s == '\t' || *s == '\r' || *s == '\n') s++;
    return *s == '\0';
}

static int line_indent(const char *s) {
    int n = 0;
    while (s[n] == ' ' || s[n] == '\t') n++;
    return n;
}

static void add_stmt(Stmt ***arr, int *n, int *cap, Stmt *st) {
    if (*n == *cap) {
        *cap = *cap ? *cap * 2 : 8;
        *arr = xrealloc(*arr, sizeof(Stmt *) * (size_t)*cap);
    }
    (*arr)[(*n)++] = st;
}

static void parse_stmt_line(Module *mod, Func *cur, Stmt ***arr, int *n, int *cap,
                            const char *line_text, int line_no) {
    (void)mod;
    const char *p = line_text;
    p = skip_spaces(p);

    if (starts(p, "设")) {
        const char *q = p + strlen("设");
        if (*q != ' ' && *q != '\t') {
            die("第 %d 行：不支持的声明语法（[1A未覆盖/2F]）: %s", line_no, p);
        }
        const char *r = q;
        char *name = read_ident(&r, line_no);
        if (!name) die("第 %d 行：“设”后缺少变量名", line_no);
        r = skip_spaces(r);
        if (!starts(r, "为")) die("第 %d 行：“设 %s”后缺少“为”", line_no, name);
        r += strlen("为");
        Expr *e = parse_full_expr(r, line_no);
        Stmt *st = xcalloc(1, sizeof(Stmt));
        st->kind = ST_SET;
        st->line = line_no;
        st->name = name;
        st->expr = e;
        add_stmt(arr, n, cap, st);
        return;
    }

    if (starts(p, "返回")) {
        const char *r = p + strlen("返回");
        if (*r != '\0' && *r != ' ' && *r != '\t' && *r != '"' &&
            *r != '(' && !starts(r, "（") && *r != '-' && !isdigit((unsigned char)*r)) {
            die("第 %d 行：不支持的“返回”语法（[1A未覆盖/2F]）", line_no);
        }
        if (!cur) die("第 %d 行：顶层不能使用“返回”", line_no);
        Stmt *st = xcalloc(1, sizeof(Stmt));
        st->kind = ST_RETURN;
        st->line = line_no;
        r = skip_spaces(r);
        if (*r == '\0') {
            st->expr = NULL;
        } else {
            st->expr = parse_full_expr(r, line_no);
        }
        add_stmt(arr, n, cap, st);
        return;
    }

    const char *print_kw = NULL;
    if (starts(p, "打印")) print_kw = "打印";
    else if (starts(p, "输出")) print_kw = "输出";
    else if (starts(p, "印")) print_kw = "印";
    if (print_kw) {
        const char *r = p + strlen(print_kw);
        if (*r != '\0' && *r != ' ' && *r != '\t' && *r != '(' && !starts(r, "（")) {
            die("第 %d 行：不支持的打印语法（[1A未覆盖/2F]）: %s", line_no, p);
        }
        r = skip_spaces(r);
        Expr *e = NULL;
        if (*r == '(' || starts(r, "（")) {
            /* 解析 (expr) 形式；parse_full_expr 会处理括号 */
            e = parse_full_expr(r, line_no);
        } else if (*r == '\0') {
            die("第 %d 行：%s 后缺少表达式", line_no, print_kw);
        } else {
            e = parse_full_expr(r, line_no);
        }
        Stmt *st = xcalloc(1, sizeof(Stmt));
        st->kind = ST_PRINT;
        st->line = line_no;
        st->expr = e;
        add_stmt(arr, n, cap, st);
        return;
    }

    if (starts(p, "如果") || starts(p, "否则") || starts(p, "当") ||
        starts(p, "遍历") || starts(p, "对于") || starts(p, "类") ||
        starts(p, "尝试") || starts(p, "从") || starts(p, "导入")) {
        die("第 %d 行：语法“%.*s”未在 1A 最小闭环覆盖（[1A未覆盖/2F]）",
            line_no, (int)strcspn(p, " \t：:("), p);
    }

    /* 其余按表达式语句处理（函数调用等） */
    Expr *e = parse_full_expr(p, line_no);
    if (e->kind != EX_CALL) {
        die("第 %d 行：未覆盖的语句（[1A未覆盖/2F]）: %s", line_no, p);
    }
    Stmt *st = xcalloc(1, sizeof(Stmt));
    st->kind = ST_EXPR;
    st->line = line_no;
    st->expr = e;
    add_stmt(arr, n, cap, st);
}

static void parse_function_header(const char *p, int line_no, Func *fn) {
    p += strlen("段落");
    if (*p != ' ' && *p != '\t') die("第 %d 行：“段落”后缺少空格与函数名", line_no);
    char *name = read_ident(&p, line_no);
    if (!name) die("第 %d 行：缺少函数名", line_no);
    fn->name = name;
    p = skip_spaces(p);
    if (starts(p, "接收")) {
        p += strlen("接收");
        p = skip_spaces(p);
        while (*p && !starts(p, "：") && *p != ':') {
            if (*p == ',' || starts(p, "，")) {
                p += (*p == ',') ? 1 : strlen("，");
                p = skip_spaces(p);
                continue;
            }
            if (*p == '(' || *p == ')' || starts(p, "（") || starts(p, "）")) {
                p += (*p == '(' || *p == ')') ? 1 : strlen(starts(p, "（") ? "（" : "）");
                p = skip_spaces(p);
                continue;
            }
            char *param = read_ident(&p, line_no);
            if (!param) die("第 %d 行：函数“%s”参数列表非法", line_no, fn->name);
            fn->params = xrealloc(fn->params, sizeof(char *) * (size_t)(fn->nparams + 1));
            fn->params[fn->nparams++] = param;
            p = skip_spaces(p);
        }
    } else if (starts(p, "：") || *p == ':') {
        /* 无参函数 */
    } else if (*p != '\0') {
        die("第 %d 行：函数头无法解析（期望“接收 参数”或“：”）: %s", line_no, p);
    }
    expect_colon(&p, line_no);
    p = skip_spaces(p);
    if (*p != '\0') {
        die("第 %d 行：函数头“：”后存在未覆盖内容（[1A未覆盖/2F]）: %s", line_no, p);
    }
}

static Module *parse_module(const char *source) {
    Module *mod = xcalloc(1, sizeof(Module));
    char *copy = xstrdup(source);
    /* 去 UTF-8 BOM */
    char *text = copy;
    if ((unsigned char)text[0] == 0xEF && (unsigned char)text[1] == 0xBB &&
        (unsigned char)text[2] == 0xBF) {
        text += 3;
    }
    int main_cap = 0;
    Func *cur = NULL;
    int cur_cap = 0;
    int line_no = 0;
    char *save = NULL;
    for (char *line = strtok_r(text, "\n", &save); line; line = strtok_r(NULL, "\n", &save)) {
        line_no++;
        strip_comment(line);
        if (line_is_blank(line)) continue;
        int indent = line_indent(line);
        const char *body = skip_spaces(line);

        if (indent == 0) {
            if (starts(body, "段落")) {
                int old_n = mod->nfuncs;
                if (old_n == cur_cap) {
                    cur_cap = cur_cap ? cur_cap * 2 : 8;
                    mod->funcs = xrealloc(mod->funcs, sizeof(Func) * (size_t)cur_cap);
                }
                cur = &mod->funcs[old_n];
                memset(cur, 0, sizeof(Func));
                parse_function_header(body, line_no, cur);
                mod->nfuncs++;
            } else {
                cur = NULL;
                parse_stmt_line(mod, NULL, &mod->main_stmts, &mod->nmain, &main_cap,
                                body, line_no);
            }
        } else {
            if (!cur) {
                die("第 %d 行：缩进语句不属于任何函数（1A 最小闭环只支持“段落”函数体缩进）",
                    line_no);
            }
            int bcap = 0;
            /* 复用 fn body 的动态扩容：先取出现有容量无意义，简单线性扩展一次 */
            cur->body = xrealloc(cur->body, sizeof(Stmt *) * (size_t)(cur->nbody + 1));
            int nbefore = cur->nbody;
            parse_stmt_line(mod, cur, &cur->body, &cur->nbody, &bcap, body, line_no);
            if (cur->nbody != nbefore + 1) {
                die("第 %d 行：内部错误，语句未被记录", line_no);
            }
        }
    }
    free(copy);
    return mod;
}

/* ============================== IR 生成 ============================== */

typedef struct {
    char *name;
    char *slot; /* %sN */
} Var;

typedef struct {
    StrBuf *out;
    int reg;
    int str_id;
    StrBuf globals;
} Gen;

typedef struct {
    Gen *g;
    Var *vars;
    int nvars;
    char *ret_slot; /* 函数返回参数槽，main 为 NULL */
    int terminated;
    Func *funcs;
    int nfuncs;
} FnGen;

static char *new_reg(Gen *g) {
    char buf[32];
    snprintf(buf, sizeof(buf), "%%t%d", ++g->reg);
    return xstrdup(buf);
}

static char *new_slot(Gen *g) {
    char buf[32];
    snprintf(buf, sizeof(buf), "%%s%d", ++g->reg);
    return xstrdup(buf);
}


static void var_bind(FnGen *fg, const char *name, const char *slot) {
    for (int i = 0; i < fg->nvars; i++) {
        if (strcmp(fg->vars[i].name, name) == 0) {
            free(fg->vars[i].slot);
            fg->vars[i].slot = xstrdup(slot);
            return;
        }
    }
    fg->vars = xrealloc(fg->vars, sizeof(Var) * (size_t)(fg->nvars + 1));
    fg->vars[fg->nvars].name = xstrdup(name);
    fg->vars[fg->nvars].slot = xstrdup(slot);
    fg->nvars++;
}

static const char *var_lookup(FnGen *fg, const char *name, int line) {
    for (int i = 0; i < fg->nvars; i++) {
        if (strcmp(fg->vars[i].name, name) == 0) return fg->vars[i].slot;
    }
    die("第 %d 行：未定义变量“%s”", line, name);
    return NULL;
}

static int find_func(Func *funcs, int nfuncs, const char *name) {
    for (int i = 0; i < nfuncs; i++) {
        if (strcmp(funcs[i].name, name) == 0) return i;
    }
    return -1;
}

static void ir_add_string(Gen *g, const char *bytes, size_t len, char **name_out) {
    int id = g->str_id++;
    char gname[64];
    snprintf(gname, sizeof(gname), "@.lc%d", id);
    sb_printf(&g->globals, "%s = private unnamed_addr constant [%zu x i8] c\"",
              gname, len + 1);
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)bytes[i];
        if (c >= 0x20 && c <= 0x7E && c != '"' && c != '\\') {
            sb_putc(&g->globals, (char)c);
        } else {
            sb_printf(&g->globals, "\\%02X", c);
        }
    }
    sb_puts(&g->globals, "\\00\"\n");
    *name_out = xstrdup(gname);
}

static char *emit_expr(FnGen *fg, Expr *e);

static char *emit_call_expr(FnGen *fg, Expr *e) {
    Gen *g = fg->g;
    if (strcmp(e->sval, "TLS后端") == 0 || strcmp(e->sval, "tls_backend") == 0) {
        if (e->nargs != 0) die("第 %d 行：TLS后端() 不接受参数", e->line);
        char *slot = new_slot(g);
        sb_printf(g->out, "  %s = alloca %%LV\n", slot);
        sb_printf(g->out, "  store %%LV zeroinitializer, ptr %s\n", slot);
        char *r = new_reg(g);
        sb_printf(g->out, "  %s = call ptr @dv_tls_backend()\n", r);
        sb_printf(g->out, "  call void @dv_str(ptr %s, ptr %s)\n", slot, r);
        return slot;
    }
    if (strcmp(e->sval, "ABI标签") == 0 || strcmp(e->sval, "abi_tag") == 0) {
        if (e->nargs != 0) die("第 %d 行：ABI标签() 不接受参数", e->line);
        char *slot = new_slot(g);
        sb_printf(g->out, "  %s = alloca %%LV\n", slot);
        sb_printf(g->out, "  store %%LV zeroinitializer, ptr %s\n", slot);
        char *r = new_reg(g);
        sb_printf(g->out, "  %s = call ptr @dv_runtime_abi_tag()\n", r);
        sb_printf(g->out, "  call void @dv_str(ptr %s, ptr %s)\n", slot, r);
        return slot;
    }
    int fi = find_func(fg->funcs, fg->nfuncs, e->sval);
    if (fi < 0) {
        die("第 %d 行：函数或内建“%s”未在 1A 最小闭环覆盖（[1A未覆盖/2F]）",
            e->line, e->sval);
    }
    if (fg->funcs[fi].nparams != e->nargs) {
        die("第 %d 行：调用“%s”参数个数不匹配（期望 %d，实际 %d）",
            e->line, e->sval, fg->funcs[fi].nparams, e->nargs);
    }
    char **argslots = e->nargs > 0 ? xcalloc((size_t)e->nargs, sizeof(char *)) : NULL;
    for (int i = 0; i < e->nargs; i++) {
        argslots[i] = emit_expr(fg, e->args[i]);
    }
    char *slot = new_slot(g);
    sb_printf(g->out, "  %s = alloca %%LV\n", slot);
    sb_printf(g->out, "  store %%LV zeroinitializer, ptr %s\n", slot);
    StrBuf call;
    sb_init(&call);
    sb_printf(&call, "  call void @light_fn_%d(ptr %s", fi, slot);
    for (int i = 0; i < e->nargs; i++) {
        sb_printf(&call, ", ptr %s", argslots[i]);
        free(argslots[i]);
    }
    sb_puts(&call, ")\n");
    sb_puts(g->out, call.data);
    free(call.data);
    free(argslots);
    return slot;
}

static char *emit_expr(FnGen *fg, Expr *e) {
    Gen *g = fg->g;
    switch (e->kind) {
        case EX_INT: {
            char *slot = new_slot(g);
            sb_printf(g->out, "  %s = alloca %%LV\n", slot);
            sb_printf(g->out, "  store %%LV zeroinitializer, ptr %s\n", slot);
            sb_printf(g->out, "  call void @dv_int(ptr %s, i64 %lld)\n", slot, e->ival);
            return slot;
        }
        case EX_BOOL: {
            char *slot = new_slot(g);
            sb_printf(g->out, "  %s = alloca %%LV\n", slot);
            sb_printf(g->out, "  store %%LV zeroinitializer, ptr %s\n", slot);
            sb_printf(g->out, "  call void @dv_bool(ptr %s, i32 %d)\n", slot,
                      (int)e->ival);
            return slot;
        }
        case EX_STR: {
            char *gname = NULL;
            ir_add_string(g, e->sval, strlen(e->sval), &gname);
            char *slot = new_slot(g);
            sb_printf(g->out, "  %s = alloca %%LV\n", slot);
            sb_printf(g->out, "  store %%LV zeroinitializer, ptr %s\n", slot);
            sb_printf(g->out, "  call void @dv_str(ptr %s, ptr %s)\n", slot, gname);
            free(gname);
            return slot;
        }
        case EX_VAR:
            return xstrdup(var_lookup(fg, e->sval, e->line));
        case EX_CALL:
            return emit_call_expr(fg, e);
        case EX_UNARY: {
            if (strcmp(e->sval, "-") != 0) {
                die("第 %d 行：一元运算符“%s”未覆盖（[1A未覆盖/2F]）", e->line, e->sval);
            }
            char *v = emit_expr(fg, e->a);
            char *zero = new_slot(g);
            sb_printf(g->out, "  %s = alloca %%LV\n", zero);
            sb_printf(g->out, "  store %%LV zeroinitializer, ptr %s\n", zero);
            sb_printf(g->out, "  call void @dv_int(ptr %s, i64 0)\n", zero);
            char *dst = new_slot(g);
            sb_printf(g->out, "  %s = alloca %%LV\n", dst);
            sb_printf(g->out, "  store %%LV zeroinitializer, ptr %s\n", dst);
            sb_printf(g->out, "  call void @dv_sub(ptr %s, ptr %s, ptr %s)\n", dst, zero, v);
            free(v);
            free(zero);
            return dst;
        }
        case EX_BIN: {
            char *a = emit_expr(fg, e->a);
            char *b = emit_expr(fg, e->b);
            const char *op = e->sval;
            if (strcmp(op, "+") == 0 || strcmp(op, "-") == 0 ||
                strcmp(op, "*") == 0 || strcmp(op, "/") == 0 ||
                strcmp(op, "%") == 0) {
                const char *fn = NULL;
                if (strcmp(op, "+") == 0) fn = "dv_add";
                else if (strcmp(op, "-") == 0) fn = "dv_sub";
                else if (strcmp(op, "*") == 0) fn = "dv_mul";
                else if (strcmp(op, "/") == 0) fn = "dv_div";
                else fn = "dv_mod";
                char *dst = new_slot(g);
                sb_printf(g->out, "  %s = alloca %%LV\n", dst);
                sb_printf(g->out, "  store %%LV zeroinitializer, ptr %s\n", dst);
                sb_printf(g->out, "  call void @%s(ptr %s, ptr %s, ptr %s)\n",
                          fn, dst, a, b);
                free(a);
                free(b);
                return dst;
            }
            const char *cmpfn = NULL;
            int invert = 0;
            if (strcmp(op, "==") == 0) cmpfn = "dv_eq";
            else if (strcmp(op, "!=") == 0) { cmpfn = "dv_eq"; invert = 1; }
            else if (strcmp(op, "<") == 0) cmpfn = "dv_lt";
            else if (strcmp(op, "<=") == 0) cmpfn = "dv_le";
            else if (strcmp(op, ">") == 0) cmpfn = "dv_gt";
            else if (strcmp(op, ">=") == 0) cmpfn = "dv_ge";
            if (!cmpfn) die("第 %d 行：运算符“%s”未覆盖（[1A未覆盖/2F]）", e->line, op);
            char *rc = new_reg(g);
            sb_printf(g->out, "  %s = call i32 @%s(ptr %s, ptr %s)\n", rc, cmpfn, a, b);
            char *bi = new_slot(g);
            sb_printf(g->out, "  %s = alloca %%LV\n", bi);
            sb_printf(g->out, "  store %%LV zeroinitializer, ptr %s\n", bi);
            if (invert) {
                char *notr = new_reg(g);
                sb_printf(g->out, "  %s = icmp eq i32 %s, 0\n", notr, rc);
                char *zext = new_reg(g);
                sb_printf(g->out, "  %s = zext i1 %s to i32\n", zext, notr);
                sb_printf(g->out, "  call void @dv_bool(ptr %s, i32 %s)\n", bi, zext);
            } else {
                sb_printf(g->out, "  call void @dv_bool(ptr %s, i32 %s)\n", bi, rc);
            }
            free(a);
            free(b);
            free(rc);
            return bi;
        }
    }
    die("内部错误：未知表达式类型");
    return NULL;
}

static void emit_stmt(FnGen *fg, Stmt *st) {
    Gen *g = fg->g;
    if (fg->terminated) return;
    switch (st->kind) {
        case ST_SET: {
            char *src = emit_expr(fg, st->expr);
            char *slot = new_slot(g);
            sb_printf(g->out, "  %s = alloca %%LV\n", slot);
            sb_printf(g->out, "  store %%LV zeroinitializer, ptr %s\n", slot);
            char *tmp = new_reg(g);
            sb_printf(g->out, "  %s = load %%LV, ptr %s\n", tmp, src);
            sb_printf(g->out, "  store %%LV %s, ptr %s\n", tmp, slot);
            var_bind(fg, st->name, slot);
            free(src);
            free(slot);
            free(tmp);
            break;
        }
        case ST_PRINT: {
            char *v = emit_expr(fg, st->expr);
            sb_printf(g->out, "  call void @dv_println(ptr %s)\n", v);
            free(v);
            break;
        }
        case ST_RETURN: {
            if (!fg->ret_slot) die("第 %d 行：主流程不能“返回”", st->line);
            if (st->expr) {
                char *v = emit_expr(fg, st->expr);
                char *tmp = new_reg(g);
                sb_printf(g->out, "  %s = load %%LV, ptr %s\n", tmp, v);
                sb_printf(g->out, "  store %%LV %s, ptr %s\n", tmp, fg->ret_slot);
                free(v);
                free(tmp);
            } else {
                sb_printf(g->out, "  store %%LV zeroinitializer, ptr %s\n", fg->ret_slot);
            }
            sb_puts(fg->g->out, "  ret void\n");
            fg->terminated = 1;
            break;
        }
        case ST_EXPR: {
            char *v = emit_expr(fg, st->expr);
            free(v);
            break;
        }
    }
}

static void emit_common_globals(StrBuf *ir) {
    sb_puts(ir, "; generated by light independent native compiler (ADR-1A)\n");
    sb_printf(ir, "target triple = \"%s\"\n\n", LIGHT_TARGET_TRIPLE);
    sb_puts(ir, "%LV = type { i32, i64, double, ptr, i32, i32, i32, ptr }\n\n");
}

static void emit_decls(StrBuf *ir) {
    sb_puts(ir,
        "declare void @dv_int(ptr, i64)\n"
        "declare void @dv_bool(ptr, i32)\n"
        "declare void @dv_str(ptr, ptr)\n"
        "declare void @dv_add(ptr, ptr, ptr)\n"
        "declare void @dv_sub(ptr, ptr, ptr)\n"
        "declare void @dv_mul(ptr, ptr, ptr)\n"
        "declare void @dv_div(ptr, ptr, ptr)\n"
        "declare void @dv_mod(ptr, ptr, ptr)\n"
        "declare i32 @dv_eq(ptr, ptr)\n"
        "declare i32 @dv_lt(ptr, ptr)\n"
        "declare i32 @dv_le(ptr, ptr)\n"
        "declare i32 @dv_gt(ptr, ptr)\n"
        "declare i32 @dv_ge(ptr, ptr)\n"
        "declare void @dv_println(ptr)\n"
        "declare ptr @dv_tls_backend()\n"
        "declare ptr @dv_runtime_abi_tag()\n\n");
}

static Module *g_module = NULL;

static void emit_module(StrBuf *ir, Module *mod) {
    g_module = mod;
    Gen g;
    memset(&g, 0, sizeof(g));
    g.out = ir;
    sb_init(&g.globals);
    emit_common_globals(ir);

    /* 预生成函数体（同时收集字符串常量），再回填 globals/decls */
    StrBuf bodies;
    sb_init(&bodies);
    for (int i = 0; i < mod->nfuncs; i++) {
        Func *fn = &mod->funcs[i];
        sb_printf(&bodies, "define void @light_fn_%d(ptr %%out", i);
        for (int j = 0; j < fn->nparams; j++) {
            sb_printf(&bodies, ", ptr %%arg%d", j);
        }
        sb_puts(&bodies, ") {\nentry:\n");
        g.out = &bodies;
        FnGen fg;
        memset(&fg, 0, sizeof(fg));
        fg.g = &g;
        fg.funcs = mod->funcs;
        fg.nfuncs = mod->nfuncs;
        fg.ret_slot = xstrdup("%out");
        for (int j = 0; j < fn->nparams; j++) {
            char *slot = new_slot(&g);
            sb_printf(g.out, "  %s = alloca %%LV\n", slot);
            sb_printf(g.out, "  store %%LV zeroinitializer, ptr %s\n", slot);
            char *tmp = new_reg(&g);
            sb_printf(g.out, "  %s = load %%LV, ptr %%arg%d\n", tmp, j);
            sb_printf(g.out, "  store %%LV %s, ptr %s\n", tmp, slot);
            var_bind(&fg, fn->params[j], slot);
            free(slot);
            free(tmp);
        }
        for (int j = 0; j < fn->nbody; j++) emit_stmt(&fg, fn->body[j]);
        if (!fg.terminated) {
            sb_puts(g.out, "  store %LV zeroinitializer, ptr %out\n  ret void\n");
        }
        sb_puts(g.out, "}\n\n");
        for (int j = 0; j < fg.nvars; j++) {
            free(fg.vars[j].name);
            free(fg.vars[j].slot);
        }
        free(fg.vars);
        free(fg.ret_slot);
    }

    /* main */
    g.out = &bodies;
    sb_puts(&bodies, "define i32 @main() {\nentry:\n");
    FnGen mg;
    memset(&mg, 0, sizeof(mg));
    mg.g = &g;
    mg.funcs = mod->funcs;
    mg.nfuncs = mod->nfuncs;
    for (int i = 0; i < mod->nmain; i++) emit_stmt(&mg, mod->main_stmts[i]);
    if (!mg.terminated) sb_puts(&bodies, "  ret i32 0\n");
    sb_puts(&bodies, "}\n");
    for (int j = 0; j < mg.nvars; j++) {
        free(mg.vars[j].name);
        free(mg.vars[j].slot);
    }
    free(mg.vars);

    /* 输出顺序：globals（含字符串常量）→ decls → function bodies */
    sb_puts(ir, g.globals.data);
    sb_putc(ir, '\n');
    emit_decls(ir);
    sb_puts(ir, bodies.data);
    free(g.globals.data);
    free(bodies.data);
}

/* ============================== 进程执行 ============================== */

static int run_process(char *const argv[], const char *toolchain_dir, int verbose) {
    if (verbose) {
        fprintf(stderr, "[light] exec:");
        for (int i = 0; argv[i]; i++) fprintf(stderr, " %s", argv[i]);
        fprintf(stderr, "\n");
    }
#ifdef _WIN32
    (void)toolchain_dir;
    intptr_t rc = _spawnv(_P_WAIT, argv[0], (const char *const *)argv);
    if (rc < 0) die("无法执行 %s: %s", argv[0], strerror(errno));
    return (int)rc;
#else
    pid_t pid = fork();
    if (pid < 0) die("fork 失败: %s", strerror(errno));
    if (pid == 0) {
        if (toolchain_dir) {
            char *libdir = path_join(toolchain_dir, "lib");
            if (dir_exists(libdir)) {
                setenv("DYLD_LIBRARY_PATH", libdir, 1);
                setenv("LD_LIBRARY_PATH", libdir, 1);
#if defined(__APPLE__)
                /* SIP 下 DYLD_* 可能被父环境限制，尽量通过私有路径自身 rpath 兜底 */
#endif
            }
            free(libdir);
        }
        execv(argv[0], argv);
        fprintf(stderr, "light: 错误: 无法执行 %s: %s\n", argv[0], strerror(errno));
        _exit(127);
    }
    int status = 0;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) die("waitpid 失败: %s", strerror(errno));
    }
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
    return 1;
#endif
}


/* ============================== 工具链与运行时定位 ============================== */

static char *get_exe_dir(const char *argv0) {
    char buf[4096];
#ifdef __APPLE__
    uint32_t size = sizeof(buf);
    if (_NSGetExecutablePath(buf, &size) == 0) {
        char resolved[4096];
        if (realpath(buf, resolved)) return path_dirname(resolved);
        return path_dirname(buf);
    }
#elif defined(_WIN32)
    DWORD n = GetModuleFileNameA(NULL, buf, sizeof(buf));
    if (n > 0 && n < sizeof(buf)) return path_dirname(buf);
#else
    ssize_t n = readlink("/proc/self/exe", buf, sizeof(buf) - 1);
    if (n > 0) {
        buf[n] = '\0';
        return path_dirname(buf);
    }
#endif
    char resolved[4096];
    if (realpath(argv0, resolved)) return path_dirname(resolved);
    return path_dirname(argv0);
}

typedef struct {
    char *bundle_root;
    char *toolchain_dir;
    char *clang_path;
    char *runtime_lib;
    char *tls_libs[3];
    int ntls;
    char *sysroot;
    char *ir_flags;
    char *link_flags;
    char *exe_dir;
} Toolchain;

static int toolchain_is_valid(const char *dir) {
#ifdef _WIN32
    char *p = path_join(dir, "bin/clang.exe");
#else
    char *p = path_join(dir, "bin/clang");
#endif
    int ok = file_exists(p);
    free(p);
    return ok;
}

static char *choose_toolchain(const char *bundle_root, const char *cli_toolchain) {
    const char *env_ov = cli_toolchain ? cli_toolchain : getenv("LIGHT_TOOLCHAIN_DIR");
    if (env_ov && *env_ov) {
        char *d = xstrdup(env_ov);
        if (toolchain_is_valid(d)) return d;
        char *sub = path_join(d, LIGHT_TARGET_TRIPLE);
        if (toolchain_is_valid(sub)) {
            free(d);
            return sub;
        }
        die("显式指定的私有工具链目录无效（缺少 bin/clang）: %s", env_ov);
    }
    const char *home = getenv("LIGHT_HOME");
    if (home && *home) {
        char *sub = path_join(home, "toolchain/" LIGHT_TARGET_TRIPLE);
        if (toolchain_is_valid(sub)) return sub;
        free(sub);
    }
    char *a = path_join(bundle_root, "toolchain/" LIGHT_TARGET_TRIPLE);
    if (toolchain_is_valid(a)) return a;
    free(a);
    char *parent = path_join(bundle_root, "..");
    char *b = path_join(parent, "toolchain/" LIGHT_TARGET_TRIPLE);
    free(parent);
    if (toolchain_is_valid(b)) return b;
    free(b);
    die("未找到随包私有工具链（期望 %s/toolchain/%s/bin/clang；"
        "可通过 LIGHT_TOOLCHAIN_DIR 指定；不会回落到 PATH 中的系统 clang）",
        bundle_root, LIGHT_TARGET_TRIPLE);
    return NULL;
}


static void resolve_runtime(const char *bundle_root, const char *exe_dir, Toolchain *tc) {
    char *roots[4];
    int nr = 0;
    const char *env_rt = getenv("LIGHT_PREBUILT_RUNTIME_DIR");
    if (env_rt && *env_rt) roots[nr++] = xstrdup(env_rt);
    roots[nr++] = path_join(bundle_root, "lib");
    const char *home = getenv("LIGHT_HOME");
    if (home && *home) roots[nr++] = path_join(home, "lib");
    roots[nr++] = path_join(exe_dir, "lib");

    for (int i = 0; i < nr && !tc->runtime_lib; i++) {
        char *lib = path_join(roots[i], "liblight_runtime_typed.a");
        if (file_exists(lib)) {
            tc->runtime_lib = lib;
            for (int k = 0; k < 3; k++) {
                static const char *names[3] = {
                    "libmbedtls.a", "libmbedx509.a", "libmbedcrypto.a"
                };
                char *tl = path_join(roots[i], "tls");
                char *p = path_join(tl, names[k]);
                if (file_exists(p)) tc->tls_libs[tc->ntls++] = p;
                else free(p);
                free(tl);
            }
            break;
        }
        free(lib);
    }
    for (int i = 0; i < nr; i++) free(roots[i]);
    if (!tc->runtime_lib) {
        die("缺少 1B 预编译运行时库 lib/liblight_runtime_typed.a（查找根：%s/lib 等；"
            "[未验证/环境缺失]，不会静默改用源码编译）", bundle_root);
    }
}

static void resolve_toolchain(const char *argv0, const char *cli_toolchain,
                              Toolchain *tc, int verbose) {
    memset(tc, 0, sizeof(*tc));
    tc->exe_dir = get_exe_dir(argv0);
    char *parent = path_join(tc->exe_dir, "..");
    char real_parent[4096];
    if (realpath(parent, real_parent)) tc->bundle_root = xstrdup(real_parent);
    else tc->bundle_root = xstrdup(parent);
    free(parent);

    tc->toolchain_dir = choose_toolchain(tc->bundle_root, cli_toolchain);
#ifdef _WIN32
    tc->clang_path = path_join(tc->toolchain_dir, "bin/clang.exe");
#else
    tc->clang_path = path_join(tc->toolchain_dir, "bin/clang");
#endif
    resolve_runtime(tc->bundle_root, tc->exe_dir, tc);

    char *sys = path_join(tc->toolchain_dir, "sysroot.txt");
    tc->sysroot = read_marker_file(sys);
    free(sys);
    char *irf = path_join(tc->toolchain_dir, "ir_flags.txt");
    tc->ir_flags = read_marker_file(irf);
    free(irf);
    char *lf = path_join(tc->toolchain_dir, "link_flags.txt");
    tc->link_flags = read_marker_file(lf);
    free(lf);
    if (verbose) {
        fprintf(stderr, "[light] target_triple=%s\n", LIGHT_TARGET_TRIPLE);
        fprintf(stderr, "[light] bundle_root=%s\n", tc->bundle_root);
        fprintf(stderr, "[light] toolchain=%s\n", tc->toolchain_dir);
        fprintf(stderr, "[light] clang=%s\n", tc->clang_path);
        fprintf(stderr, "[light] runtime=%s\n", tc->runtime_lib);
        fprintf(stderr, "[light] tls_libs=%d\n", tc->ntls);
        if (tc->sysroot) fprintf(stderr, "[light] sysroot=%s\n", tc->sysroot);
        if (tc->ir_flags) fprintf(stderr, "[light] ir_flags=%s\n", tc->ir_flags);
    }
}

/* ============================== 编译入口 ============================== */

static void split_append_tokens(const char *str, char ***argv, int *argc, int *cap) {
    if (!str || !*str) return;
    char *copy = xstrdup(str);
    char *save = NULL;
    for (char *tok = strtok_r(copy, " \t\r\n", &save); tok; tok = strtok_r(NULL, " \t\r\n", &save)) {
        if (*argc + 2 > *cap) {
            *cap = *cap ? *cap * 2 : 32;
            *argv = xrealloc(*argv, sizeof(char *) * (size_t)*cap);
        }
        (*argv)[(*argc)++] = xstrdup(tok);
    }
    free(copy);
}

static void append_arg(char ***argv, int *argc, int *cap, const char *val) {
    if (*argc + 2 > *cap) {
        *cap = *cap ? *cap * 2 : 32;
        *argv = xrealloc(*argv, sizeof(char *) * (size_t)*cap);
    }
    (*argv)[(*argc)++] = xstrdup(val);
}

static int cmd_compile(int argc, char **argv, const char *global_toolchain, int global_verbose) {
    const char *input = NULL;
    const char *output = NULL;
    const char *backend = NULL;
    const char *toolchain_opt = global_toolchain;
    const char *emit_ir = NULL;
    int verbose = global_verbose;
    int keep_temps = 0;

    for (int i = 0; i < argc; i++) {
        const char *a = argv[i];
        if (strcmp(a, "--backend") == 0) {
            if (++i >= argc) die("--backend 缺少参数");
            backend = argv[i];
        } else if (starts(a, "--backend=")) {
            backend = a + strlen("--backend=");
        } else if (strcmp(a, "-o") == 0 || strcmp(a, "--output") == 0) {
            if (++i >= argc) die("%s 缺少输出路径", a);
            output = argv[i];
        } else if (starts(a, "--output=")) {
            output = a + strlen("--output=");
        } else if (strcmp(a, "--toolchain") == 0) {
            if (++i >= argc) die("--toolchain 缺少目录");
            toolchain_opt = argv[i];
        } else if (starts(a, "--toolchain=")) {
            toolchain_opt = a + strlen("--toolchain=");
        } else if (strcmp(a, "--emit-ir") == 0) {
            if (++i >= argc) die("--emit-ir 缺少路径");
            emit_ir = argv[i];
        } else if (strcmp(a, "-v") == 0 || strcmp(a, "--verbose") == 0) {
            verbose = 1;
        } else if (strcmp(a, "--keep-temps") == 0) {
            keep_temps = 1;
        } else if (strcmp(a, "-h") == 0 || strcmp(a, "--help") == 0) {
            printf("用法: light compile --backend llvm-typed <hello.light> [-o <输出>] [-v]\n");
            return 0;
        } else if (a[0] == '-') {
            die("compile 不支持的选项: %s", a);
        } else {
            if (input) die("compile 只接受一个输入文件（多余参数: %s）", a);
            input = a;
        }
    }
    if (!input) die("compile 缺少输入 .light 文件");
    if (!backend) backend = "llvm-typed";
    if (strcmp(backend, "llvm-typed") != 0 && strcmp(backend, "native") != 0) {
        if (strcmp(backend, "src") == 0) {
            die("统一入口 light 的独立原生编译器只实现 --backend llvm-typed；"
                "--backend src 兼容路径保留在原 Python CLI (cli/light.py) 不变");
        }
        die("compile 不支持 --backend %s（1A 支持 llvm-typed/native）", backend);
    }
    if (!ends_with(input, ".light")) {
        die("输入文件必须是 .light: %s", input);
    }

    Toolchain tc;
    resolve_toolchain(argv[0], toolchain_opt, &tc, verbose);

    char *source = read_text_file(input);
    Module *mod = parse_module(source);
    free(source);

    StrBuf ir;
    sb_init(&ir);
    emit_module(&ir, mod);

    if (emit_ir) {
        FILE *f = fopen(emit_ir, "wb");
        if (!f) die("无法写入 IR 文件 %s: %s", emit_ir, strerror(errno));
        fwrite(ir.data, 1, ir.len, f);
        fclose(f);
        if (verbose) fprintf(stderr, "[light] emitted_ir=%s\n", emit_ir);
    }

    char *default_out = NULL;
    if (!output) {
        default_out = xstrdup(input);
        default_out[strlen(default_out) - strlen(".light")] = '\0';
#ifdef _WIN32
        size_t n = strlen(default_out);
        default_out = xrealloc(default_out, n + 5);
        strcpy(default_out + n, ".exe");
#endif
        output = default_out;
    }

    char tmpdir[] = "/tmp/light_indep_XXXXXX";
#ifdef _WIN32
    char win_tmp[MAX_PATH];
    GetTempPathA(sizeof(win_tmp), win_tmp);
    char *tmp = xmalloc(strlen(win_tmp) + 32);
    sprintf(tmp, "%slight_indep_%u", win_tmp, (unsigned)GetCurrentProcessId());
    CreateDirectoryA(tmp, NULL);
    char *tmpdir_use = tmp;
#else
    if (!mkdtemp(tmpdir)) die("无法创建临时目录: %s", strerror(errno));
    char *tmpdir_use = tmpdir;
#endif

    char *ll_name = path_join(tmpdir_use, "main.ll");
    char *o_name = path_join(tmpdir_use, "main.o");
    FILE *llf = fopen(ll_name, "wb");
    if (!llf) die("无法写入临时 IR %s: %s", ll_name, strerror(errno));
    fwrite(ir.data, 1, ir.len, llf);
    fclose(llf);
    if (verbose) {
        fprintf(stderr, "[light] ir_bytes=%zu\n", ir.len);
        fprintf(stderr, "[light] tmp_ir=%s\n", ll_name);
    }

    int acap = 32;
    int ac = 0;
    char **av = xmalloc(sizeof(char *) * (size_t)acap);
    append_arg(&av, &ac, &acap, tc.clang_path);
    split_append_tokens(tc.ir_flags, &av, &ac, &acap);
    append_arg(&av, &ac, &acap, "-c");
    append_arg(&av, &ac, &acap, ll_name);
    append_arg(&av, &ac, &acap, "-o");
    append_arg(&av, &ac, &acap, o_name);
    av[ac] = NULL;
    int rc = run_process(av, tc.toolchain_dir, verbose);
    for (int i = 0; i < ac; i++) free(av[i]);
    free(av);
    if (rc != 0) die("LLVM IR 编译失败（clang rc=%d）", rc);

    acap = 32;
    ac = 0;
    av = xmalloc(sizeof(char *) * (size_t)acap);
    append_arg(&av, &ac, &acap, tc.clang_path);
    split_append_tokens(tc.link_flags, &av, &ac, &acap);
    append_arg(&av, &ac, &acap, o_name);
    append_arg(&av, &ac, &acap, tc.runtime_lib);
    for (int i = 0; i < tc.ntls; i++) append_arg(&av, &ac, &acap, tc.tls_libs[i]);
    if (tc.sysroot && *tc.sysroot) {
        append_arg(&av, &ac, &acap, "-isysroot");
        append_arg(&av, &ac, &acap, tc.sysroot);
    }
#ifdef _WIN32
    append_arg(&av, &ac, &acap, "-lws2_32");
    append_arg(&av, &ac, &acap, "-lsecur32");
    append_arg(&av, &ac, &acap, "-lcrypt32");
    append_arg(&av, &ac, &acap, "-lshell32");
#else
    append_arg(&av, &ac, &acap, "-lm");
    append_arg(&av, &ac, &acap, "-pthread");
#endif
    append_arg(&av, &ac, &acap, "-o");
    append_arg(&av, &ac, &acap, output);
    av[ac] = NULL;
    rc = run_process(av, tc.toolchain_dir, verbose);
    for (int i = 0; i < ac; i++) free(av[i]);
    free(av);
    if (rc != 0) die("链接失败（clang rc=%d）", rc);

    if (!keep_temps) {
        unlink(ll_name);
        unlink(o_name);
#ifdef _WIN32
        RemoveDirectoryA(tmpdir_use);
#else
        rmdir(tmpdir_use);
#endif
    }
    if (verbose) fprintf(stderr, "[light] output=%s\n", output);
    if (!getenv("LIGHT_COMPILER_SILENT")) {
        /* 保持与既有 CLI 接近的简洁输出；客户机脚本主要看退出码与产物 */
        if (verbose) fprintf(stderr, "[light] 编译成功: %s -> %s\n", input, output);
    }
    free(default_out);
    free(ll_name);
    free(o_name);
    free(ir.data);
    return 0;
}

/* ============================== main ============================== */

static void print_version(void) {
    printf("光明编译器 v%s (独立原生驱动 light，target %s)\n",
           LIGHT_COMPILER_VERSION, LIGHT_TARGET_TRIPLE);
}

static void print_usage(void) {
    printf(
        "光明独立编译器（1A 最小编译器）\n"
        "\n"
        "用法:\n"
        "  light --version\n"
        "  light compile --backend llvm-typed <hello.light> [-o <输出>] [-v]\n"
        "  light --help\n"
        "\n"
        "环境变量:\n"
        "  LIGHT_TOOLCHAIN_DIR   覆盖私有工具链目录（默认随包 toolchain/%s）\n"
        "  LIGHT_HOME            安装目录（默认按可执行文件相对路径定位包根）\n"
        "\n"
        "1A 最小闭环仅覆盖 hello 子集；未覆盖语法/内建会显式报错（[1A未覆盖/2F]）。\n",
        LIGHT_TARGET_TRIPLE);
}

int main(int argc, char **argv) {
    if (argc < 2) {
        print_usage();
        return 2;
    }
    if (strcmp(argv[1], "--version") == 0 || strcmp(argv[1], "-V") == 0) {
        print_version();
        return 0;
    }
    if (strcmp(argv[1], "--help") == 0 || strcmp(argv[1], "-h") == 0 ||
        strcmp(argv[1], "help") == 0) {
        print_usage();
        return 0;
    }
    const char *global_toolchain = NULL;
    int global_verbose = 0;
    int i = 1;
    while (i < argc && argv[i][0] == '-' && strcmp(argv[i], "--") != 0) {
        if (strcmp(argv[i], "-v") == 0 || strcmp(argv[i], "--verbose") == 0) {
            global_verbose = 1;
            i++;
        } else if (strcmp(argv[i], "--toolchain") == 0 && i + 1 < argc) {
            global_toolchain = argv[i + 1];
            i += 2;
        } else if (starts(argv[i], "--toolchain=")) {
            global_toolchain = argv[i] + strlen("--toolchain=");
            i++;
        } else {
            break;
        }
    }
    if (i >= argc) {
        print_usage();
        return 2;
    }
    const char *cmd = argv[i];
    if (strcmp(cmd, "--version") == 0) {
        print_version();
        return 0;
    }
    if (strcmp(cmd, "compile") == 0 || strcmp(cmd, "编译") == 0) {
        return cmd_compile(argc - i - 1, argv + i + 1, global_toolchain, global_verbose);
    }
    fprintf(stderr, "light: 错误: 未知子命令“%s”（1A 最小驱动支持 --version / compile）\n", cmd);
    return 2;
}
