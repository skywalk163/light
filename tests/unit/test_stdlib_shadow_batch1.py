# -*- coding: utf-8 -*-
"""T-1783 影子清零第 1 批回归测试。

覆盖 7 个模块：CSV / CSV读写器 / JSON / XML / 配置 / 装饰器 / 测试。
判据：全部经 _light_import_hook 解析到 .light（纯光明实现），同名 .py 已删除，
代表性导出可调用且输出与迁移前 .py 行为一致（期望值为迁移前实测记录）。
"""
from __future__ import annotations

import importlib
import os
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STDLIB_DIR = os.path.join(REPO_ROOT, "stdlib")


@pytest.fixture(scope="module", autouse=True)
def _hook():
    if os.path.join(REPO_ROOT, "src") not in sys.path:
        sys.path.insert(0, os.path.join(REPO_ROOT, "src"))
    if STDLIB_DIR not in sys.path:
        sys.path.insert(0, STDLIB_DIR)
    import _light_import_hook as hook
    hook.install([STDLIB_DIR])
    yield


MODULES = ["CSV", "CSV读写器", "JSON", "XML", "配置", "装饰器", "测试"]


@pytest.mark.parametrize("modname", MODULES)
def test_module_resolves_to_pure_light(modname):
    # 同名 .py 影子必须已删除；.light 首两行必须带「纯光明实现」魔数
    assert not os.path.exists(os.path.join(STDLIB_DIR, modname + ".py")), modname
    light_path = os.path.join(STDLIB_DIR, modname + ".light")
    assert os.path.isfile(light_path), modname
    with open(light_path, "r", encoding="utf-8-sig") as fh:
        head = fh.readline() + fh.readline()
    assert "纯光明实现" in head, modname
    mod = importlib.import_module(modname)
    assert str(getattr(mod, "__file__", "")).replace("\\", "/").endswith(modname + ".light")


# ---------------- CSV ----------------
def test_csv_behavior():
    import CSV
    rows = [{"name": "Alice", "age": 25}, {"name": "Bob", "age": 30}]
    assert CSV.CSV转字符串(rows) == "name,age\nAlice,25\nBob,30"
    assert CSV.字符串转CSV("name,age\nAlice,25") == [{"name": "Alice", "age": "25"}]
    assert CSV.CSV读取 is not None and callable(CSV.CSV读取)
    # 引号字段与转义
    assert CSV.字符串转CSV('name,note\nA,"x,y"') == [{"name": "A", "note": "x,y"}]


def test_csv_read_write_roundtrip(tmp_path):
    import CSV
    p = str(tmp_path / "a.csv")
    data = [{"name": "Alice", "age": 25}, {"name": "Bob", "age": 30}]
    CSV.CSV写入(p, data)
    assert CSV.CSV读取(p) == [{"name": "Alice", "age": "25"}, {"name": "Bob", "age": "30"}]
    assert CSV.CSV读取列表(p) == [["name", "age"], ["Alice", "25"], ["Bob", "30"]]
    assert CSV.CSV获取表头(p) == ["name", "age"]
    assert CSV.CSV行数(p) == 2
    assert CSV.CSV列数(p) == 2
    CSV.CSV添加行(p, {"name": "Cara", "age": 40})
    assert len(CSV.CSV读取(p)) == 3
    assert list(CSV.CSV流式读取(p))[1]["name"] == "Bob"
    assert CSV.CSV排序(p, "age", False)[0]["name"] == "Cara"
    assert CSV.CSV筛选(p, lambda r: r["name"] == "Bob")[0]["age"] == "30"
    assert CSV.CSV验证(p) is True
    assert CSV.CSV验证(str(tmp_path / "nope.csv")) is False
    # 流式写入器
    p2 = str(tmp_path / "b.csv")
    w = CSV.CSV流式写入(p2, ["name", "age"])
    w.写入行({"name": "X", "age": 1})
    w.关闭()
    assert CSV.CSV读取(p2) == [{"name": "X", "age": "1"}]


# ---------------- CSV读写器 ----------------
def test_csv_reader_behavior(tmp_path):
    import CSV读写器 as C
    p = str(tmp_path / "c.csv")
    with open(p, "w", encoding="utf-8") as fh:
        fh.write("name,age,city\nAlice,25,Beijing\nBob,30,Shanghai\n")
    data = C.读取CSV(p)
    assert len(data) == 2 and data[0]["name"] == "Alice"
    assert C.CSV转字典("name,age\nAlice,25") == [{"name": "Alice", "age": "25"}]
    assert "name,age" in C.字典转CSV([{"name": "Alice", "age": 25}])
    assert C.CSV转列表("name,age\nAlice,25") == [["name", "age"], ["Alice", "25"]]
    assert "name,age" in C.列表转CSV([["name", "age"], ["Alice", "25"]])
    assert C.获取CSV表头(p) == ["name", "age", "city"]
    assert C.获取CSV行数(p) == 3
    assert C.获取CSV列数(p) == 3
    assert "<table>" in C.CSV转HTML表格(p)
    assert "|name|age|city|" in C.CSV转Markdown表格(p)
    assert C.CSV分组(p, "city")["Beijing"][0]["age"] == "25"
    assert C.CSV聚合(p, "city", "age", lambda xs: sum(xs)) == {"Beijing": 25.0, "Shanghai": 30.0}
    assert C.CSV验证(p) is True
    j = C.CSV转JSON(p)
    assert '"name": "Alice"' in j


# ---------------- JSON ----------------
def test_json_behavior():
    import JSON
    s = JSON.序列化JSON({"name": "光明", "n": [1, 2]})
    assert s == '{"name": "光明", "n": [1, 2]}'
    assert JSON.解析JSON('{"a": 1}') == {"a": 1}
    assert JSON.验证JSON(s) is True
    assert JSON.验证JSON("{bad") is False
    assert JSON.美化JSON({"a": 1}) == '{\n  "a": 1\n}'


# ---------------- XML ----------------
def test_xml_behavior():
    import XML
    r = XML.XML解析('<root b="2" a="1"><item>hi</item><item>yo</item></root>')
    assert r.tag == "root"
    assert r.attrib == {"b": "2", "a": "1"}
    assert r.text is None
    assert [c.tag for c in r.子们] == ["item", "item"]
    assert len(r.findall("item")) == 2
    assert XML.XML转字符串(r) == (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<root b="2" a="1">\n  <item>hi</item>\n  <item>yo</item>\n</root>\n'
    )
    assert XML.XML美化("<root><item>hi</item></root>") == (
        '<?xml version="1.0" ?>\n<root>\n  <item>hi</item>\n</root>\n'
    )
    assert XML.XML转字典(r) == {
        "@attributes": {"b": "2", "a": "1"},
        "item": [{"#text": "hi"}, {"#text": "yo"}],
    }
    e = XML.XML生成("root", {"a": "1"}, "txt")
    assert XML.XML转字符串(e) == '<?xml version="1.0" encoding="utf-8"?>\n<root a="1">txt</root>\n'
    sub = XML.XML子元素(e, "c", {"x": "y"}, "ct")
    assert XML.XML获取标签(sub) == "c"
    assert XML.XML获取属性(sub, "x") == "y"
    assert XML.XML获取所有属性(sub) == {"x": "y"}
    assert XML.XML获取文本(sub) == "ct"
    assert XML.XML查找(r, "item")[0].text == "hi"
    assert XML.XML查找单个(r, "item").tag == "item"
    d = XML.字典转XML({"root": {"item": ["a", "b"], "@attributes": {"k": "v"}}})
    assert XML.XML转字符串(d) == (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<root>\n  <root k="v">\n    <item>\n      <item>a</item>\n      <item>b</item>\n    </item>\n  </root>\n</root>\n'
    )
    with pytest.raises(RuntimeError):
        XML.XML解析("<a><b></a>")


def test_xml_roundtrip_file(tmp_path):
    import XML
    p = str(tmp_path / "x.xml")
    e = XML.XML生成("root", {"a": "1"}, "txt")
    XML.XML写入文件(e, p)
    r = XML.XML解析文件(p)
    assert r.tag == "root" and r.attrib == {"a": "1"} and r.text == "txt"


# ---------------- 配置 ----------------
def test_config_behavior(tmp_path):
    import 配置 as C
    j = str(tmp_path / "c.json")
    C.写入JSON(j, {"a": 1, "b": {"c": "x"}})
    assert C.读取JSON(j) == {"a": 1, "b": {"c": "x"}}
    assert C.读取配置(j) == {"a": 1, "b": {"c": "x"}}
    i = str(tmp_path / "c.ini")
    C.写入INI(i, {"s": {"K": "v", "k2": "v2"}})
    assert C.读取INI(i) == {"s": {"k": "v", "k2": "v2"}}
    assert C.读取配置(i) == {"s": {"k": "v", "k2": "v2"}}
    y = str(tmp_path / "c.yaml")
    data = {"name": "test", "n": 3, "ok": True, "sub": {"x": 1}, "items": [1, 2]}
    C.写入YAML(y, data)
    assert C.读取YAML(y) == data
    assert C.读取配置(y) == data
    assert C.配置获取({"a": {"b": 2}}, "a.b") == 2
    assert C.配置获取({}, "a.b", 9) == 9
    d = {"a": {}}
    C.配置设置(d, "a.b.c", 5)
    assert d == {"a": {"b": {"c": 5}}}
    assert C.配置合并({"a": {"x": 1}}, {"a": {"y": 2}}) == {"a": {"x": 1, "y": 2}}


# ---------------- 装饰器 ----------------
def test_decorators_behavior():
    import 装饰器 as D

    @D.缓存(最大缓存数=10)
    def add(a, b):
        return a + b
    assert add(1, 2) == 3 and add(1, 2) == 3
    info = add.获取缓存信息()
    assert info["命中次数"] == 1 and info["未命中次数"] == 1 and info["大小"] == 1
    add.清除缓存()
    assert add.获取缓存信息()["大小"] == 0

    calls = {"n": 0}

    @D.重试(最大次数=3, 间隔秒数=0.001)
    def flaky():
        calls["n"] += 1
        if calls["n"] < 2:
            raise ValueError("x")
        return "ok"
    assert flaky() == "ok" and calls["n"] == 2

    logs = []

    @D.计时(日志函数=lambda m: logs.append(m))
    def add2(a, b):
        return a + b
    assert add2(1, 2) == 3 and logs and "执行时间" in logs[0]

    @D.异常处理(返回值=-1)
    def bad():
        raise ValueError("bad")
    assert bad() == -1

    @D.类型检查(int)
    def typed(x):
        return x
    assert typed(1) == 1
    with pytest.raises(TypeError):
        typed("x")

    @D.权限检查(lambda u: u == "admin", 未授权返回值="deny")
    def secret(u):
        return "secret"
    assert secret("admin") == "secret" and secret("guest") == "deny"

    @D.限流(最大调用次数=2, 时间窗口秒数=60)
    def limited():
        return 1
    assert limited() == 1 and limited() == 1
    assert limited.获取调用次数() == 2
    with pytest.raises(ValueError):
        limited()
    limited.重置限制()
    assert limited.获取调用次数() == 0

    @D.延迟(延迟秒数=0.001)
    def delayed():
        return 7
    assert delayed() == 7

    @D.统计()
    def stat(a):
        return a
    assert stat(1) == 1 and stat.获取统计数据()["调用次数"] == 1

    count = {"n": 0}

    @D.预热(预热次数=2)
    def prew():
        count["n"] += 1
    assert count["n"] == 2 and prew() is None

    @D.单例
    class S:
        def __init__(self):
            self.v = 1
    assert S() is S() and S().v == 1


# ---------------- 测试 ----------------
def test_testing_framework_behavior():
    import 测试 as T
    T.断言相等(1, 1)
    T.断言真(True)
    with pytest.raises(AssertionError):
        T.断言相等(1, 2)
    err = T.断言异常(ValueError, lambda: (_ for _ in ()).throw(ValueError("x")))
    assert isinstance(err, ValueError)
    with pytest.raises(AssertionError):
        T.断言异常(ValueError, lambda: 1)
    assert T.断言命中("abc", "b", "子串") is True
    assert T.断言命中("abc", "a.c", "正则") is True
    with pytest.raises(AssertionError):
        T.断言命中("abc", "z", "精确")

    class MyCase(T.测试用例):
        def 设置(self):
            self.x = 1

        def 清理(self):
            self.x = 0

        def 测试_ok(self):
            self.断言相等(self.x, 1)

        def 测试_bad(self):
            self.断言相等(1, 2)

    r = T.运行测试(MyCase, False)
    assert r == {"通过": 1, "失败": 1, "错误": 0, "总计": 2}
