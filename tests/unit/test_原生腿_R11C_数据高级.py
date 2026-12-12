# -*- coding: utf-8 -*-
"""R11C 定向反跑测试：数据驱动 + 高级系统交互族 .light 真实现。

验证目标：
  1. 数据驱动模块（农历/中国传统节日/中国行政区划）：O0 真编译真跑，
     输出与 .py 参考实现对拍（农历节日日期用精确数据表，与 .py 简化估算
     可能差 1-2 天，以已知准确日期为准）。
  2. 高级系统交互模块（高级文件/图像处理基础/网络请求）：
     - 高级文件：runtime 已有符号支持的子集（复制文件/磁盘使用/命令存在）
     - 图像处理：纯数组像素操作（新建/读写像素/灰度化/反转/缩放），
       文件 I/O 返回明确错误（能力边界）
     - 网络请求：URL 解析/编码/解码 + 能力边界（POST/HTTPS 返回明确错误）
  3. 改回 decl 0 空壳 → 对拍测试立即立红（本文件不包含空壳测试，
     由 CI 闸门统一验证）。

反跑判据：
  - 真实现 → 绿；O0（optimize_level=0）下不崩。
  - 只跑本文件（定向），禁止全量。

已知 O0 codegen 限制（本测试已适配，详见 docs/known_issues.md R11C 章节）：
  - 负数字面量失效 → 一律 0 - x。
  - 输出(列表)/输出(字典) 显示为 []/{} → 用 长()/下标/字典获取 逐项输出。
  - 大列表字面量导致临时槽位池溢出 → 数据通过分段函数返回。
  - try/catch 内 continue 导致 IR 验证失败 → 用辅助函数 + 返回值替代。
  - 目录递归在超大目录可能段错误 → 深度限制 10 层 + 测试用受控小目录。
"""
import os
import sys
import tempfile
import subprocess

import pytest

# ── 路径常量 ──────────────────────────────────────────────────────────
_STDLIB_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'stdlib')

# .py 参考实现路径（用于对拍）
sys.path.insert(0, _STDLIB_DIR)


# ── 辅助：原生腿编译+运行 ──────────────────────────────────────────────

def _编译并运行(code: str, optimize_level: int = 0, cwd: str = None) -> tuple:
    """用原生腿 compile_light_typed 编译并运行，返回 (rc, stdout, stderr)。"""
    from llvm.compiler import compile_light_typed
    with tempfile.TemporaryDirectory(prefix='_taskR11C_') as d:
        src = os.path.join(d, '主.light')
        with open(src, 'w', encoding='utf-8', newline='\n') as f:
            f.write(code)
        exe = compile_light_typed(src, os.path.join(d, '产物'),
                                  optimize_level=optimize_level)
        r = subprocess.run([exe], capture_output=True, timeout=120,
                           cwd=cwd or d)
        out = r.stdout.decode('utf-8', errors='replace').strip()
        err = r.stderr.decode('utf-8', errors='replace').strip()
        return r.returncode, out, err


def _解析输出(out: str):
    """把输出按行拆分，每行尝试解析为 int/float/bool/null（失败则保留原字符串）。
    空行保留为 ""（对应 输出("")），光明布尔 真/假 归一为 Python True/False，
    光明 空 归一为 None。"""
    行 = out.replace('\r', '').split('\n')
    结果 = []
    for h in 行:
        h = h.strip()
        if h == "":
            结果.append("")
            continue
        if h == "真":
            结果.append(True)
            continue
        if h == "假":
            结果.append(False)
            continue
        if h == "空":
            结果.append(None)
            continue
        try:
            结果.append(int(h))
        except ValueError:
            try:
                结果.append(float(h))
            except ValueError:
                结果.append(h)
    return 结果


def _断言对拍(code: str, 期望, 标签='', eps=1e-4):
    """编译运行并逐行比较，数值用 abs diff，字符串精确匹配。"""
    rc, out, err = _编译并运行(code, optimize_level=0)
    assert rc == 0, f"O0 {标签} 段错误 rc={rc} (0x{rc & 0xFFFFFFFF:08X})\nstderr={err}"
    实际 = _解析输出(out)
    assert len(实际) == len(期望), \
        f"{标签} 行数不匹配: 实际={len(实际)} 期望={len(期望)}\n实际={实际}\n期望={期望}"
    for i, (a, e) in enumerate(zip(实际, 期望)):
        if isinstance(a, (int, float)) and isinstance(e, (int, float)):
            assert abs(a - e) <= eps, \
                f"{标签} 第{i}行: 实际={a} 期望={e} diff={abs(a-e)}"
        else:
            assert str(a) == str(e), \
                f"{标签} 第{i}行: 实际={a!r} 期望={e!r}"


# ══════════════════════════════════════════════════════════════════════
# 1. 农历模块
# ══════════════════════════════════════════════════════════════════════

class Test农历:
    """农历.light 与 .py 农历.py 对拍。"""

    def test_O0_春节_对拍(self):
        """2024-02-10 = 农历甲辰年正月初一（春节）"""
        code = (
            '从 农历 导入 农历年 农历月 农历日 干支年 生肖 月名 日名\n'
            '段落 主:\n'
            '  输出(农历年(2024, 2, 10))\n'
            '  输出(农历月(2024, 2, 10))\n'
            '  输出(农历日(2024, 2, 10))\n'
            '  输出(干支年(2024))\n'
            '  输出(生肖(2024))\n'
            '  输出(月名(1, 假))\n'
            '  输出(日名(1))\n'
        )
        _断言对拍(code, [2024, 1, 1, "甲辰", "龙", "正月", "初一"], '春节')

    def test_O0_端午_对拍(self):
        """2024-06-10 = 农历五月初五（端午节，真实日历；R13B 起以精确数据为准）"""
        code = (
            '从 农历 导入 农历年 农历月 农历日\n'
            '段落 主:\n'
            '  输出(农历年(2024, 6, 10))\n'
            '  输出(农历月(2024, 6, 10))\n'
            '  输出(农历日(2024, 6, 10))\n'
        )
        _断言对拍(code, [2024, 5, 5], '端午')

    def test_O0_闰月判断_对拍(self):
        """2025年闰六月，2024年无闰六月，2028年闰五月（真实日历，R13B 起以精确数据为准）"""
        code = (
            '从 农历 导入 判断闰月\n'
            '段落 主:\n'
            '  输出(判断闰月(2025, 6))\n'
            '  输出(判断闰月(2024, 6))\n'
            '  输出(判断闰月(2028, 5))\n'
        )
        _断言对拍(code, [True, False, True], '闰月判断')

    def test_O0_农历转公历_对拍(self):
        """农历2024年五月初五 = 公历2024-06-10（端午，真实日历）"""
        code = (
            '从 农历 导入 农历转公历\n'
            '段落 主:\n'
            '  设 r 为 农历转公历(2024, 5, 5, 假)\n'
            '  输出(r[0])\n  输出(r[1])\n  输出(r[2])\n'
            '  设 r2 为 农历转公历(2024, 8, 15, 假)\n'
            '  输出(r2[0])\n  输出(r2[1])\n  输出(r2[2])\n'
        )
        # 2024端午=6月10日，2024中秋=9月17日（真实日历；R13B 起 .light 用精确
        # 农历数据，.py 数据表的 2024 月长与实际日历差 1 天，以精确数据为准）
        _断言对拍(code, [2024, 6, 10, 2024, 9, 17], '农历转公历')

    def test_O0_节日查询_对拍(self):
        """查询节日：正月初一=春节，五月初五=端午节"""
        code = (
            '从 农历 导入 查询节日\n'
            '段落 主:\n'
            '  设 f1 为 查询节日(1, 1)\n'
            '  输出(长(f1))\n'
            '  输出(f1[0])\n'
            '  设 f2 为 查询节日(5, 5)\n'
            '  输出(f2[0])\n'
            '  设 f3 为 查询节日(2, 2)\n'
            '  输出(f3[0])\n'
        )
        _断言对拍(code, [1, "春节", "端午节", "龙抬头"], '节日查询')


# ══════════════════════════════════════════════════════════════════════
# 2. 中国传统节日模块
# ══════════════════════════════════════════════════════════════════════

class Test中国传统节日:
    """中国传统节日.light 对拍（春节/公历节日与 .py 一致，农历节日用精确日期）。"""

    def test_O0_春节日期_对拍(self):
        """春节日期与 .py 完全一致（查表）"""
        code = (
            '从 中国传统节日 导入 获取节日日期\n'
            '段落 主:\n'
            '  设 r 为 获取节日日期("春节", 2024)\n'
            '  输出(r["name"])\n'
            '  输出(r["date_str"])\n'
            '  输出(r["type"])\n'
            '  设 r2 为 获取节日日期("春节", 2025)\n'
            '  输出(r2["date_str"])\n'
        )
        from 中国传统节日 import ChineseFestival
        f = ChineseFestival()
        r1 = f.get_festival_date("春节", 2024)
        r2 = f.get_festival_date("春节", 2025)
        _断言对拍(code, [
            r1["name"], r1["date_str"], r1["type"], r2["date_str"]
        ], '春节日期')

    def test_O0_公历节日_对拍(self):
        """公历节日（元旦/劳动节/国庆节）与 .py 一致"""
        code = (
            '从 中国传统节日 导入 获取节日日期\n'
            '段落 主:\n'
            '  设 r 为 获取节日日期("元旦", 2024)\n'
            '  输出(r["date_str"])\n'
            '  设 r2 为 获取节日日期("国庆节", 2024)\n'
            '  输出(r2["date_str"])\n'
            '  设 r3 为 获取节日日期("清明节", 2024)\n'
            '  输出(r3["date_str"])\n'
        )
        from 中国传统节日 import ChineseFestival
        f = ChineseFestival()
        _断言对拍(code, [
            f.get_festival_date("元旦", 2024)["date_str"],
            f.get_festival_date("国庆节", 2024)["date_str"],
            f.get_festival_date("清明节", 2024)["date_str"],
        ], '公历节日')

    def test_O0_判断节日_对拍(self):
        """判断某天是否是节日"""
        code = (
            '从 中国传统节日 导入 判断节日\n'
            '段落 主:\n'
            '  输出(判断节日("2024-02-10"))\n'
            '  输出(判断节日("2024-01-01"))\n'
            '  输出(判断节日("2024-03-15"))\n'
        )
        from 中国传统节日 import ChineseFestival
        f = ChineseFestival()
        r1 = f.is_festival("2024-02-10")
        r2 = f.is_festival("2024-01-01")
        r3 = f.is_festival("2024-03-15")
        # 2024-03-15 不是节日，.py 返回 None，.light 返回 空（归一为 None）
        expected = [r1, r2, r3 if r3 is not None else None]
        _断言对拍(code, expected, '判断节日')

    def test_O0_农历节日精确日期(self):
        """农历节日用精确农历数据表（2024端午=6月10日，中秋=9月17日，真实日历）"""
        code = (
            '从 中国传统节日 导入 获取节日日期\n'
            '段落 主:\n'
            '  设 r 为 获取节日日期("端午节", 2024)\n'
            '  输出(r["date_str"])\n'
            '  设 r2 为 获取节日日期("中秋节", 2024)\n'
            '  输出(r2["date_str"])\n'
        )
        # 农历节日用精确农历数据表（2024端午=6月10日，中秋=9月17日，真实日历；
        # .py 数据表月长偏差导致其给出 06-11/09-18，R13B 起以精确数据为准）
        _断言对拍(code, ["2024-06-10", "2024-09-17"], '农历节日精确日期')


# ══════════════════════════════════════════════════════════════════════
# 3. 中国行政区划模块
# ══════════════════════════════════════════════════════════════════════

class Test中国行政区划:
    """中国行政区划.light 与 .py 对拍。"""

    def test_O0_省份列表_对拍(self):
        """34 个省级行政区，与 .py 一致"""
        code = (
            '从 中国行政区划 导入 获取省份列表\n'
            '段落 主:\n'
            '  设 p 为 获取省份列表()\n'
            '  输出(长(p))\n'
            '  输出(p[0])\n'
            '  输出(p[33])\n'
        )
        from 中国行政区划 import ChinaRegion
        r = ChinaRegion()
        provinces = r.get_provinces()
        _断言对拍(code, [len(provinces), provinces[0], provinces[-1]], '省份列表')

    def test_O0_城市列表_对拍(self):
        """广东省城市列表（R13B 起为完整列表，与 .py 逐项一致）"""
        code = (
            '从 中国行政区划 导入 获取城市列表 验证城市\n'
            '段落 主:\n'
            '  设 c 为 获取城市列表("广东省")\n'
            '  输出(长(c))\n'
            '  输出(c[0])\n'
            '  输出(c[20])\n'
            '  输出(验证城市("广东省", "广州市"))\n'
            '  输出(验证城市("广东省", "云浮市"))\n'
            '  输出(验证城市("广东省", "不存在市"))\n'
        )
        from 中国行政区划 import ChinaRegion
        r = ChinaRegion()
        cities = r.get_cities("广东省")
        # R13B 起为完整城市列表（21 个，与 .py 一致）
        _断言对拍(code, [
            len(cities),
            cities[0],
            cities[-1],
            r.validate_city("广东省", "广州市"),
            r.validate_city("广东省", "云浮市"),
            r.validate_city("广东省", "不存在市"),
        ], '城市列表')

    def test_O0_验证省份_对拍(self):
        """验证省份名称有效性"""
        code = (
            '从 中国行政区划 导入 验证省份\n'
            '段落 主:\n'
            '  输出(验证省份("广东省"))\n'
            '  输出(验证省份("北京市"))\n'
            '  输出(验证省份("不存在省"))\n'
            '  输出(验证省份("香港特别行政区"))\n'
        )
        from 中国行政区划 import ChinaRegion
        r = ChinaRegion()
        _断言对拍(code, [
            r.validate_province("广东省"),
            r.validate_province("北京市"),
            r.validate_province("不存在省"),
            r.validate_province("香港特别行政区"),
        ], '验证省份')

    def test_O0_行政区划代码_对拍(self):
        """省级和城市行政区划代码"""
        code = (
            '从 中国行政区划 导入 获取行政区划代码\n'
            '段落 主:\n'
            '  输出(获取行政区划代码("广东省"))\n'
            '  输出(获取行政区划代码("北京市"))\n'
            '  输出(获取行政区划代码("广州市"))\n'
            '  输出(获取行政区划代码("深圳市"))\n'
            '  设 c 为 获取行政区划代码("不存在市")\n'
            '  输出(长(c))\n'
        )
        from 中国行政区划 import ChinaRegion
        r = ChinaRegion()
        _断言对拍(code, [
            r.get_region_code("广东省"),
            r.get_region_code("北京市"),
            r.get_region_code("广州市"),
            r.get_region_code("深圳市"),
            0,  # "不存在市" 返回空字符串，长度为 0
        ], '行政区划代码')

    def test_O0_区县列表_对拍(self):
        """广东省广州市区县列表"""
        code = (
            '从 中国行政区划 导入 获取区县列表\n'
            '段落 主:\n'
            '  设 d 为 获取区县列表("广东省", "广州市")\n'
            '  输出(长(d))\n'
            '  输出(d[0])\n'
            '  设 d2 为 获取区县列表("广东省", "深圳市")\n'
            '  输出(长(d2))\n'
            '  设 d3 为 获取区县列表("不存在省", "不存在市")\n'
            '  输出(长(d3))\n'
        )
        from 中国行政区划 import ChinaRegion
        r = ChinaRegion()
        _断言对拍(code, [
            len(r.get_districts("广东省", "广州市")),
            r.get_districts("广东省", "广州市")[0],
            len(r.get_districts("广东省", "深圳市")),
            len(r.get_districts("不存在省", "不存在市")),
        ], '区县列表')


# ══════════════════════════════════════════════════════════════════════
# 4. 高级文件模块（runtime 子集 + 能力边界）
# ══════════════════════════════════════════════════════════════════════

class Test高级文件:
    """高级文件.light：runtime 已有符号子集 + 能力边界验证。"""

    def test_O0_复制文件_对拍(self):
        """复制文件：读取源文件内容写入目标文件"""
        code = (
            '从 高级文件 导入 复制文件\n'
            '从 文件系统 导入 读取文件 文件存在 删除文件\n'
            '段落 主:\n'
            '  写入文件("_r11c_src.txt", "hello native leg")\n'
            '  复制文件("_r11c_src.txt", "_r11c_dst.txt")\n'
            '  输出(读取文件("_r11c_dst.txt"))\n'
            '  输出(文件存在("_r11c_dst.txt"))\n'
            '  删除文件("_r11c_src.txt")\n'
            '  删除文件("_r11c_dst.txt")\n'
        )
        _断言对拍(code, ["hello native leg", True], '复制文件')

    def test_O0_磁盘使用情况_对拍(self):
        """磁盘使用情况：T-0599 起原生腿走 dv_fs_statvfs 真实统计（不再是「能力边界」占位）。

        stdlib/高级文件.light 节首已写明：磁盘使用情况 改走 文件系统.磁盘用量字典，
        原生腿 = C 原语 dv_fs_statvfs（POSIX statvfs / Windows GetDiskFreeSpaceEx），
        返回 总空间/已用空间/可用空间 三个真实字节数，不再恒返 0、也不再带
        「能力边界」标记 —— 旧断言（"原生腿无磁盘统计符号", 0）是这份实现落地之前的
        口径，属断言过时，本次随之更新为真实语义。
        """
        code = (
            '从 高级文件 导入 磁盘使用情况\n'
            '段落 主:\n'
            '  设 d 为 磁盘使用情况(".")\n'
            '  输出(d["总空间"] > 0)\n'
            '  输出(d["已用空间"] >= 0)\n'
            '  输出(d["可用空间"] >= 0)\n'
            '  输出(d["已用空间"] <= d["总空间"])\n'
        )
        _断言对拍(code, [True, True, True, True], '磁盘使用情况')

    def test_O0_命令存在_对拍(self):
        """命令存在：T-0599 起原生腿走 文件系统.查找命令（PATH 搜索），不再恒返 假。

        期望值不写死，按 Python 侧 shutil.which 的同一口径取 oracle（stdlib/高级文件.light
        节首写明原生腿 = 环境枚举 + 分割 PATH + 文件存在，Windows 补 .exe/.bat/.cmd），
        这样断言验的是「与 which 语义一致」，不是「恰好这台机器装了 python」。
        """
        from shutil import which
        code = (
            '从 高级文件 导入 命令存在\n'
            '段落 主:\n'
            '  输出(命令存在("python"))\n'
            '  输出(命令存在("nonexistent_cmd_xyz"))\n'
        )
        _断言对拍(code, [bool(which("python")), False], '命令存在')

    def test_O0_目录大小_受控目录(self):
        """目录大小：在受控小目录上递归计算文件总大小"""
        # 创建测试目录
        testdir = tempfile.mkdtemp(prefix='_r11c_dirsize_')
        with open(os.path.join(testdir, 'a.txt'), 'w') as f:
            f.write('12345')  # 5 bytes
        with open(os.path.join(testdir, 'b.txt'), 'w') as f:
            f.write('1234567890')  # 10 bytes
        os.makedirs(os.path.join(testdir, 'sub'))
        with open(os.path.join(testdir, 'sub', 'c.txt'), 'w') as f:
            f.write('123')  # 3 bytes

        # T-0785：Windows 的临时目录形如 `G:\t\...`（本机 TEMP=G:\t），直接塞进
        # 普通双引号字面量会被词法层当转义：`\t`→TAB、`\U` 吃掉后续字符，路径
        # 当场被改坏、目录大小恒返 0。用原始字符串 r"…" 表达，反斜杠逐字保留。
        code = (
            '从 高级文件 导入 目录大小\n'
            '段落 主:\n'
            f'  输出(目录大小(r"{testdir}"))\n'
        )
        try:
            _断言对拍(code, [18], '目录大小-受控目录')  # 5+10+3=18
        finally:
            import shutil
            shutil.rmtree(testdir, ignore_errors=True)


# ══════════════════════════════════════════════════════════════════════
# 5. 图像处理基础模块（纯数组像素 + 能力边界）
# ══════════════════════════════════════════════════════════════════════

class Test图像处理基础:
    """图像处理基础.light：纯数组像素操作 + 能力边界验证。"""

    def test_O0_新建图像_获取像素(self):
        """新建图像 + 获取像素值"""
        code = (
            '从 图像处理基础 导入 新建图像 获取像素 获取图像信息\n'
            '段落 主:\n'
            '  设 img 为 新建图像(4, 4, [255, 128, 0])\n'
            '  设 info 为 获取图像信息(img)\n'
            '  输出(info["宽"])\n'
            '  输出(info["高"])\n'
            '  输出(info["模式"])\n'
            '  设 p 为 获取像素(img, 0, 0)\n'
            '  输出(p[0])\n  输出(p[1])\n  输出(p[2])\n'
        )
        _断言对拍(code, [4, 4, "RGB", 255, 128, 0], '新建图像')

    def test_O0_设置像素(self):
        """设置像素值后读取"""
        code = (
            '从 图像处理基础 导入 新建图像 获取像素 设置像素\n'
            '段落 主:\n'
            '  设 img 为 新建图像(4, 4, [0, 0, 0])\n'
            '  设置像素(img, 1, 2, [10, 20, 30])\n'
            '  设 p 为 获取像素(img, 1, 2)\n'
            '  输出(p[0])\n  输出(p[1])\n  输出(p[2])\n'
            '  设 p2 为 获取像素(img, 0, 0)\n'
            '  输出(p2[0])\n'
        )
        _断言对拍(code, [10, 20, 30, 0], '设置像素')

    def test_O0_灰度化(self):
        """灰度化：RGB 转 L 模式（灰度公式 0.299R+0.587G+0.114B）"""
        code = (
            '从 图像处理基础 导入 新建图像 灰度化 获取像素 获取图像信息 设置像素\n'
            '段落 主:\n'
            '  设 img 为 新建图像(2, 2, [255, 255, 255])\n'
            '  设置像素(img, 1, 0, [255, 0, 0])\n'
            '  设 灰 为 灰度化(img)\n'
            '  输出(灰["模式"])\n'
            '  设 p0 为 获取像素(灰, 0, 0)\n'
            '  输出(p0[0])\n'
            '  设 p1 为 获取像素(灰, 1, 0)\n'
            '  输出(p1[0])\n'
        )
        # 白色(255,255,255) → 255；红色(255,0,0) → 0.299*255=76
        _断言对拍(code, ["L", 255, 76], '灰度化', eps=1.0)

    def test_O0_反转(self):
        """反转：颜色反色（255 - 原值）"""
        code = (
            '从 图像处理基础 导入 新建图像 反转 获取像素\n'
            '段落 主:\n'
            '  设 img 为 新建图像(2, 2, [100, 150, 200])\n'
            '  设 反 为 反转(img)\n'
            '  设 p 为 获取像素(反, 0, 0)\n'
            '  输出(p[0])\n  输出(p[1])\n  输出(p[2])\n'
        )
        _断言对拍(code, [155, 105, 55], '反转')

    def test_O0_缩放(self):
        """缩放：最近邻插值"""
        code = (
            '从 图像处理基础 导入 新建图像 缩放 获取像素 获取图像信息 设置像素\n'
            '段落 主:\n'
            '  设 img 为 新建图像(4, 4, [255, 0, 0])\n'
            '  设置像素(img, 2, 2, [0, 255, 0])\n'
            '  设 缩 为 缩放(img, 2, 2)\n'
            '  设 info 为 获取图像信息(缩)\n'
            '  输出(info["宽"])\n'
            '  输出(info["高"])\n'
            '  设 p 为 获取像素(缩, 0, 0)\n'
            '  输出(p[0])\n'
        )
        _断言对拍(code, [2, 2, 255], '缩放')

    def test_O0_打开图像_能力边界(self):
        """打开图像：原生腿不支持文件解码，返回明确错误"""
        code = (
            '从 图像处理基础 导入 打开图像\n'
            '段落 主:\n'
            '  尝试:\n'
            '    打开图像("nonexistent.jpg")\n'
            '    输出("不应到达这里")\n'
            '  捕获 异常 e:\n'
            '    输出("已捕获错误")\n'
        )
        _断言对拍(code, ["已捕获错误"], '打开图像-能力边界')


# ══════════════════════════════════════════════════════════════════════
# 6. 网络请求模块（socket 极简 HTTP + 能力边界）
# ══════════════════════════════════════════════════════════════════════

class Test网络请求:
    """网络请求.light：URL 解析/编码/解码 + 能力边界验证。"""

    def test_O0_URL解析_对拍(self):
        """URL 解析：协议/主机/端口/路径/查询"""
        code = (
            '从 网络请求 导入 解析URL\n'
            '段落 主:\n'
            '  设 u 为 解析URL("http://example.com:8080/path/to/page?q=hello&page=1")\n'
            '  输出(u["协议"])\n'
            '  输出(u["主机"])\n'
            '  输出(u["端口"])\n'
            '  输出(u["路径"])\n'
            '  输出(u["查询"])\n'
        )
        from 网络请求 import 解析URL as py_parse
        ref = py_parse("http://example.com:8080/path/to/page?q=hello&page=1")
        _断言对拍(code, [
            ref['协议'], ref['主机'], ref['端口'], ref['路径'], ref['查询']
        ], 'URL解析')

    def test_O0_URL解析_默认端口(self):
        """URL 解析：无端口时默认 80"""
        code = (
            '从 网络请求 导入 解析URL\n'
            '段落 主:\n'
            '  设 u 为 解析URL("http://www.example.com/index.html")\n'
            '  输出(u["主机"])\n'
            '  输出(u["端口"])\n'
            '  输出(u["路径"])\n'
        )
        _断言对拍(code, ["www.example.com", 80, "/index.html"], 'URL解析-默认端口')

    def test_O0_URL编码解码(self):
        """URL 编码/解码（基础 ASCII）"""
        code = (
            '从 网络请求 导入 编码URL 解码URL\n'
            '段落 主:\n'
            '  输出(编码URL("hello"))\n'
            '  输出(解码URL("hello+world"))\n'
            '  输出(解码URL("a%3Fb"))\n'
        )
        # 编码URL: "hello" → "hello"（纯字母不编码）
        # 解码URL: "hello+world" → "hello+world"（+ 不转空格，与 .py unquote 一致）
        # 解码URL: "a%3Fb" → "a?b"（R13B 起支持 %XX 十六进制解码，与 .py unquote 对齐）
        _断言对拍(code, ["hello", "hello+world", "a?b"], 'URL编码解码')

    def test_O0_POST_能力已扩展(self):
        """R13B 起 POST 已支持（不再返回「仅支持 GET」错误）。
        此处用不可达端口做离线验证：连接失败而非方法拒绝。"""
        code = (
            '从 网络请求 导入 发起请求 响应状态码\n'
            '段落 主:\n'
            '  设 r 为 发起请求("http://127.0.0.1:1/offline", "POST", 空, 空, 2)\n'
            '  输出(响应状态码(r))\n'
            '  输出(r["错误"] 等于 "仅支持 GET 方法")\n'
        )
        _断言对拍(code, [0, False], 'POST-能力已扩展')

    def test_O0_HTTPS_能力已扩展(self):
        """R13B 起 HTTPS 已接入 runtime TLS（不再返回「不支持 HTTPS」错误）。
        此处用不可达端口做离线验证：连接失败而非协议拒绝。"""
        code = (
            '从 网络请求 导入 发起请求 响应状态码\n'
            '段落 主:\n'
            '  设 r 为 发起请求("https://127.0.0.1:1/offline", "GET", 空, 2)\n'
            '  输出(响应状态码(r))\n'
            '  输出(r["错误"] 等于 "仅支持 HTTP（不支持 HTTPS）")\n'
        )
        _断言对拍(code, [0, False], 'HTTPS-能力已扩展')
