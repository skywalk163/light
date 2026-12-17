"""T-0955：socket / selectors 对象式 API 原生回归测试。

判据一律「真编译 + 真运行产物」：用 `compile_light_typed` 编译最小 Light 程序，
执行编译产物并核对 stdout 行（不内嵌 CPython，不靠空壳返回冒充成功）。

覆盖：
  1. 模块常量：socket.AF_INET / SOCK_STREAM / SOL_SOCKET / SO_REUSEADDR /
     IPPROTO_TCP、selectors.EVENT_READ / EVENT_WRITE、errno.EAGAIN 非空且取值正确
  2. socket 对象式完整回环：构造函数 → setsockopt(SO_REUSEADDR) →
     bind(("127.0.0.1", 0)) → getsockname() 得真实端口 → listen(8) →
     setblocking(假) → 客户端 connect → accept() 返回 (新socket, (addr, port)) →
     getpeername / sendall / send / recv(bytes) → close
  3. 非阻塞 accept 抛 BlockingIOError，且 getattr(e, "errno", 空) 可读
  4. settimeout(秒) 生效：阻塞读超时抛 BlockingIOError（带 errno）
  5. shutdown(SHUT_WR) 真生效：对端 recv 读到 EOF（b""）
  6. selectors 对象式 API：DefaultSelector() → register(fileobj, events, data) →
     get_map() 计数 → select(超时秒) 超时返回 [] / 就绪返回 [(SelectorKey, events)]，
     key.fileobj/data 正确 → unregister → close
"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _native_helpers import 仓库根, skip_without_clang  # type: ignore[import]

if os.path.join(仓库根, 'src') not in sys.path:
    sys.path.insert(0, os.path.join(仓库根, 'src'))

子进程口径 = dict(capture_output=True, text=True, encoding='utf-8', errors='replace')


def 编译并运行(源码文本, 名字):
    """`compile_light_typed` 真编译 → 跑产物 → 返回 (退出码, 非空输出行)。"""
    from llvm.compiler import compile_light_typed  # type: ignore[import]

    with tempfile.TemporaryDirectory(prefix='_taskT0955_') as 临时目录:
        源文件 = os.path.join(临时目录, f'{名字}.light')
        with open(源文件, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(源码文本)
        产物基名 = os.path.join(临时目录, 名字)
        exe = compile_light_typed(源文件, 产物基名, optimize_level=0)
        assert os.path.exists(exe), f'编译产物不存在: {exe}'
        结果 = subprocess.run([exe], timeout=30, **子进程口径)
        assert 结果.returncode == 0, (
            f'运行返回码异常: {结果.returncode}\nstdout={结果.stdout[:500]}\nstderr={结果.stderr[:500]}'
        )
        return 结果.returncode, [行.strip() for 行 in 结果.stdout.splitlines() if 行.strip()]


常量源码 = '''导入 socket
导入 selectors
导入 errno

段落 主():
  打印("AF_INET=" + 转字符串(socket.AF_INET))
  打印("SOCK_STREAM=" + 转字符串(socket.SOCK_STREAM))
  打印("SOL_SOCKET=" + 转字符串(socket.SOL_SOCKET))
  打印("SO_REUSEADDR=" + 转字符串(socket.SO_REUSEADDR))
  打印("IPPROTO_TCP=" + 转字符串(socket.IPPROTO_TCP))
  打印("EVENT_READ=" + 转字符串(selectors.EVENT_READ))
  打印("EVENT_WRITE=" + 转字符串(selectors.EVENT_WRITE))
  打印("EAGAIN_OK=" + 转字符串(errno.EAGAIN > 0))
  返回 0
'''


@skip_without_clang
def test_模块常量_模块属性求值非空():
    """socket/selectors/errno 的模块级属性（零参取值段）现在可真实求值。"""
    _, 输出 = 编译并运行(常量源码, '模块常量')
    assert 输出 == [
        'AF_INET=2',
        'SOCK_STREAM=1',
        'SOL_SOCKET=65535',
        'SO_REUSEADDR=2',
        'IPPROTO_TCP=6',
        'EVENT_READ=1',
        'EVENT_WRITE=2',
        'EAGAIN_OK=真',
    ], f'输出不符: {输出}'


回环源码 = '''导入 socket

段落 主():
  设 srv 为 socket.socket(socket.AF_INET, socket.SOCK_STREAM)
  打印("FD_OK=" + 转字符串(srv > 0))
  srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
  srv.bind(("127.0.0.1", 0))
  设 地址 为 srv.getsockname()
  设 端口 为 地址[1]
  打印("PORT_OK=" + 转字符串(端口 > 0))
  srv.listen(8)
  srv.setblocking(假)
  设 cli 为 socket.socket(socket.AF_INET, socket.SOCK_STREAM)
  cli.settimeout(3.0)
  cli.connect(("127.0.0.1", 端口))
  设 对 为 srv.accept()
  设 conn 为 对[0]
  conn.setblocking(真)
  打印("ACCEPT_OK=" + 转字符串(conn > 0))
  打印("ACCEPT_ADDR_OK=" + 转字符串(对[1][1] > 0))
  尝试:
    设 c2 为 srv.accept()
    打印("NONBLOCK=BAD")
  捕获 BlockingIOError e:
    设 错误号 为 getattr(e, "errno", 空)
    打印("NONBLOCK=OK_ERRNO=" + 转字符串(错误号 != 空))
  设 本端 为 conn.getsockname()
  设 对端 为 conn.getpeername()
  设 客端 为 cli.getpeername()
  设 客本地 为 cli.getsockname()
  打印("PEER_OK=" + 转字符串(对端[1] == 客本地[1] 且 本端[1] == 端口 且 客端[1] == 端口))
  cli.sendall("hello")
  设 数据 为 conn.recv(16)
  打印("RECV_TYPE=" + 转字符串(数据 == b"hello"))
  设 已发 为 conn.send(b"world")
  打印("SEND_OK=" + 转字符串(已发 == 5))
  设 回复 为 cli.recv(16)
  打印("REPLY_OK=" + 转字符串(回复 == b"world"))
  conn.close()
  cli.close()
  srv.close()
  返回 0
'''


@skip_without_clang
def test_socket_对象式方法_完整回环():
    """构造函数/常量/setsockopt/bind/getsockname/listen/setblocking/connect/
    accept/getpeername/sendall/send/recv(bytes)/close 全链路真编真跑。"""
    _, 输出 = 编译并运行(回环源码, 'socket回环')
    assert 输出 == [
        'FD_OK=真',
        'PORT_OK=真',
        'ACCEPT_OK=真',
        'ACCEPT_ADDR_OK=真',
        'NONBLOCK=OK_ERRNO=真',
        'PEER_OK=真',
        'RECV_TYPE=真',
        'SEND_OK=真',
        'REPLY_OK=真',
    ], f'输出不符: {输出}'


超时源码 = '''导入 socket

段落 主():
  设 srv 为 socket.socket(socket.AF_INET, socket.SOCK_STREAM)
  srv.bind(("127.0.0.1", 0))
  设 端口 为 srv.getsockname()[1]
  srv.listen(4)
  设 cli 为 socket.socket(socket.AF_INET, socket.SOCK_STREAM)
  cli.connect(("127.0.0.1", 端口))
  设 对 为 srv.accept()
  设 conn 为 对[0]
  cli.settimeout(0.05)
  尝试:
    设 数据 为 cli.recv(16)
    打印("TIMEOUT=BAD")
  捕获 异常 e:
    打印("TIMEOUT_BLOCKING=" + 转字符串(getattr(e, "errno", 空) != 空))
  cli.settimeout(空)
  conn.send("z")
  设 值 为 cli.recv(4)
  打印("BLOCK_AGAIN=" + 转字符串(值 == b"z"))
  conn.close()
  cli.close()
  srv.close()
  返回 0
'''


@skip_without_clang
def test_settimeout_超时与非阻塞恢复():
    """settimeout(正数) 设真实收超时：无数据 recv 抛 BlockingIOError；恢复 None 后正常读。"""
    _, 输出 = 编译并运行(超时源码, 'socket超时')
    assert 输出 == ['TIMEOUT_BLOCKING=真', 'BLOCK_AGAIN=真'], f'输出不符: {输出}'


shutdown源码 = '''导入 socket

段落 主():
  设 srv 为 socket.socket(socket.AF_INET, socket.SOCK_STREAM)
  srv.bind(("127.0.0.1", 0))
  设 端口 为 srv.getsockname()[1]
  srv.listen(4)
  设 cli 为 socket.socket(socket.AF_INET, socket.SOCK_STREAM)
  cli.connect(("127.0.0.1", 端口))
  设 对 为 srv.accept()
  设 conn 为 对[0]
  conn.send("bye")
  conn.shutdown(1)
  设 数据 为 cli.recv(16)
  打印("GOT=" + 转字符串(数据))
  设 末尾 为 cli.recv(16)
  打印("EOF=" + 转字符串(长(末尾) == 0))
  打印("FILENO_OK=" + 转字符串(cli.fileno() > 0))
  conn.close()
  cli.close()
  srv.close()
  返回 0
'''


@skip_without_clang
def test_shutdown_对端读到EOF_及fileno():
    """shutdown(写) 真发 FIN：对端 recv 返回空 bytes；fileno() 返回真实描述符。"""
    _, 输出 = 编译并运行(shutdown源码, 'socket关闭')
    assert 输出 == ["GOT=b'bye'", 'EOF=真', 'FILENO_OK=真'], f'输出不符: {输出}'


选择器源码 = '''导入 socket
导入 selectors

段落 主():
  设 srv 为 socket.socket(socket.AF_INET, socket.SOCK_STREAM)
  srv.bind(("127.0.0.1", 0))
  设 端口 为 srv.getsockname()[1]
  srv.listen(4)
  设 cli 为 socket.socket(socket.AF_INET, socket.SOCK_STREAM)
  cli.connect(("127.0.0.1", 端口))
  设 对 为 srv.accept()
  设 conn 为 对[0]
  设 sel 为 selectors.DefaultSelector()
  sel.register(cli, selectors.EVENT_READ, 99)
  设 映射 为 sel.get_map()
  打印("MAP1=" + 转字符串(长(映射) == 1))
  设 空事件 为 sel.select(0.05)
  打印("EMPTY=" + 转字符串(长(空事件) == 0))
  conn.sendall("ping")
  设 事件们 为 sel.select(1.0)
  打印("READY=" + 转字符串(长(事件们) == 1))
  如果 长(事件们) > 0:
    设 项 为 事件们[0]
    打印("FILEOBJ=" + 转字符串(项[0].fileobj == cli))
    打印("EVENTS=" + 转字符串(项[1] == selectors.EVENT_READ))
    打印("DATA=" + 转字符串(项[0].data == 99))
  设 数据 为 cli.recv(16)
  打印("DATA_BYTES=" + 转字符串(数据 == b"ping"))
  sel.unregister(cli)
  设 映射2 为 sel.get_map()
  打印("MAP2=" + 转字符串(长(映射2) == 0))
  sel.register(cli, selectors.EVENT_WRITE)
  设 写事件 为 sel.select(0.5)
  打印("WRITE_READY=" + 转字符串(长(写事件) >= 1))
  sel.close()
  conn.close()
  cli.close()
  srv.close()
  返回 0
'''


@skip_without_clang
def test_selectors_对象式API_注册选择与清理():
    """DefaultSelector()/register/unregister/select/get_map/close 真编真跑，
    select 返回 [(SelectorKey(fileobj,data,events,fd), 就绪掩码)]。"""
    _, 输出 = 编译并运行(选择器源码, '选择器对象')
    assert 输出 == [
        'MAP1=真',
        'EMPTY=真',
        'READY=真',
        'FILEOBJ=真',
        'EVENTS=真',
        'DATA=真',
        'DATA_BYTES=真',
        'MAP2=真',
        'WRITE_READY=真',
    ], f'输出不符: {输出}'
