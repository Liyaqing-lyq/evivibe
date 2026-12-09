"""Built-in challenge bank: security defects, bugs and logic errors.

Each challenge ships a real vulnerable implementation (``vulnerable``) that
the learner must rewrite in place. ``starter`` keeps the older gap form for
backward compatibility. The engine grades rewrite, correctness, security and
code quality. Difficulty is derived from rewrite scale (gaps × lines) and the
number of interacting functions -- easy = one local fix, hard = reason about a
whole small module.
"""

from __future__ import annotations

from ..practice.models import Challenge, Gap, TestCase

CHALLENGES: list[Challenge] = [

    # ============================ EASY ==================================
    Challenge(
        id="E01-safe-divide",
        title="除法陷阱",
        difficulty="easy",
        category="bug",
        description="这个函数在处理除零和非法输入时会直接崩溃。补全函数，让它对异常情况返回 None，正常情况返回商。",
        starter='''def safe_divide(a, b):
    # TODO(g1): 处理 b 为 0 或非数字的情况，异常时返回 None
    raise NotImplementedError("g1")
''',
        vulnerable='''def safe_divide(a, b):
    return a / b
''',
        gaps=[Gap("g1", "处理除零与非法输入，返回 None 或商", func="safe_divide",  min_lines=4)],
        tests=[
            TestCase("正常除法", "safe_divide(10, 2)", 5),
            TestCase("除零", "safe_divide(10, 0)", None),
            TestCase("非数字", "safe_divide('x', 2)", None),
            TestCase("负数", "safe_divide(-9, 3)", -3),
        ],
        reference='''def safe_divide(a, b):
    try:
        return a / b
    except (ZeroDivisionError, TypeError):
        return None
''',
        hints=["用 try/except 包住除法运算", "捕获 ZeroDivisionError 和 TypeError"],
        forbidden=[r"\bexcept\s*:"] ,
        tags=["异常处理", "可靠性"], est_minutes=4,
    ),

    Challenge(
        id="E02-sql-param",
        title="拼接出来的 SQL",
        difficulty="easy",
        category="security",
        description="下面的函数把用户输入直接拼进 SQL 语句，存在注入漏洞。改写成参数化查询：返回 (sql, params)，sql 中用 ? 占位，用户输入只放进 params。",
        starter='''def build_user_query(user_id):
    # TODO(g1): 返回 (sql, params)，使用 ? 占位符，绝不拼接用户输入
    raise NotImplementedError("g1")
''',
        vulnerable='''def build_user_query(user_id):
    sql = "SELECT * FROM users WHERE id = '%s'" % user_id
    return sql, []
''',
        gaps=[Gap("g1", "用参数化查询构造 (sql, params)", func="build_user_query",  min_lines=3,
                  expected_patterns=[r"\?"])],
        tests=[
            TestCase("普通输入 SQL 带占位符", "'?' in build_user_query('123')[0]", True),
            TestCase("注入输入不进 SQL", "build_user_query(\"1' OR '1'='1\")[0].count('?')", 1),
            TestCase("参数保留原值", "build_user_query('abc')[1]", ["abc"]),
            TestCase("返回二元元组", "len(build_user_query('x'))", 2),
        ],
        reference='''def build_user_query(user_id):
    sql = "SELECT * FROM users WHERE id = ?"
    return sql, [user_id]
''',
        hints=["SQL 字符串写死，只把 user_id 放进列表返回", "检查 SQL 里没有 f-string 或 % 格式化"],
        forbidden=[r"f[\"'].*SELECT", r"%\s*\(?user_id", r"format\(.*user_id"],
        tags=["SQL 注入", "参数化查询"], est_minutes=5,
    ),

    Challenge(
        id="E03-no-eval",
        title="危险的 eval",
        difficulty="easy",
        category="security",
        description="这段计算器用 eval 直接执行用户表达式，攻击者可以执行任意代码。请改用 AST 白名单方式，只允许数字和加减乘除，遇到其它节点返回 None。",
        starter='''import ast

def safe_calc(expr):
    # TODO(g1): 解析 expr，只允许数字与 + - * /，其它情况返回 None
    raise NotImplementedError("g1")
''',
        vulnerable='''def safe_calc(expr):
    return eval(expr)
''',
        gaps=[Gap("g1", "用 ast.parse + 节点白名单安全求值", func="safe_calc",  min_lines=8)],
        tests=[
            TestCase("加法", "safe_calc('2+3')", 5),
            TestCase("乘除", "safe_calc('6/2')", 3),
            TestCase("拒绝函数调用", "safe_calc('__import__(\"os\")')", None),
            TestCase("拒绝变量名", "safe_calc('abc')", None),
        ],
        reference='''import ast

def safe_calc(expr):
    try:
        node = ast.parse(expr, mode='eval').body
    except SyntaxError:
        return None
    allowed = (ast.Constant, ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.Div)
    for n in ast.walk(node):
        if not isinstance(n, allowed):
            return None
    try:
        return eval(compile(ast.Expression(node), '<calc>', 'eval'), {"__builtins__": {}})
    except Exception:
        return None
''',
        hints=["先 ast.parse(mode='eval')", "遍历所有节点，发现白名单外的类型立即返回 None"],
        forbidden=[r"eval\(\s*expr\s*\)"],
        tags=["代码执行", "AST", "白名单"], est_minutes=8,
    ),

    Challenge(
        id="E04-password-compare",
        title="密码比较的时间差",
        difficulty="easy",
        category="security",
        description="直接比较密码字符串会泄露时间信息，攻击者可逐字符猜解。请使用 hmac.compare_digest 做常数时间比较，并处理输入为 None 的情况。",
        starter='''import hmac

def check_password(stored, given):
    # TODO(g1): 用常数时间比较；任一为 None 时返回 False
    raise NotImplementedError("g1")
''',
        vulnerable='''def check_password(stored, given):
    return stored == given
''',
        gaps=[Gap("g1", "常数时间比较并处理 None", func="check_password",  min_lines=4)],
        tests=[
            TestCase("正确密码", "check_password('secret', 'secret')", True),
            TestCase("错误密码", "check_password('secret', 'wrong')", False),
            TestCase("None 输入", "check_password(None, 'x')", False),
            TestCase("空字符串", "check_password('', '')", True),
        ],
        reference='''import hmac

def check_password(stored, given):
    if stored is None or given is None:
        return False
    return hmac.compare_digest(stored, given)
''',
        hints=["hmac.compare_digest 是常数时间的", "先判空再比较"],
        forbidden=[r"stored\s*==\s*given"],
        tags=["时序攻击", "认证"], est_minutes=5,
    ),

    # ============================ MEDIUM =================================
    Challenge(
        id="M01-path-traversal",
        title="越界的文件路径",
        difficulty="medium",
        category="security",
        description="文件读取接口允许用户传入文件名，'../../etc/passwd' 会读到沙箱外的文件。补全两个函数：safe_path 把文件名限制在 base 目录内（越界返回 None），read_file 使用 safe_path 安全读取。",
        starter='''import os

BASE = "/srv/app/data"

def safe_path(filename, base=BASE):
    # TODO(g1): 规范化路径并确认在 base 内，越界返回 None
    raise NotImplementedError("g1")

def read_file(filename):
    # TODO(g2): 用 safe_path 校验后读取文件内容，失败返回 None
    raise NotImplementedError("g2")
''',
        vulnerable='''import os

BASE = "/srv/app/data"

def safe_path(filename, base=BASE):
    return os.path.join(base, filename)

def read_file(filename):
    with open(safe_path(filename), encoding="utf-8") as fh:
        return fh.read()
''',
        gaps=[
            Gap("g1", "realpath + commonpath 校验目录边界", func="safe_path",  min_lines=6),
            Gap("g2", "调用 g1 并安全读取", func="read_file",  min_lines=5),
        ],
        tests=[
            TestCase("正常文件名", "os.path.basename(safe_path('a.txt', '/srv/app/data'))", "a.txt"),
            TestCase("拒绝上跳", "safe_path('../../etc/passwd', '/srv/app/data')", None),
            TestCase("拒绝绝对路径", "safe_path('/etc/passwd', '/srv/app/data')", None),
            TestCase("读取不存在返回 None", "read_file('no-such-file-xyz')", None),
        ],
        reference='''import os

BASE = "/srv/app/data"

def safe_path(filename, base=BASE):
    base_real = os.path.realpath(base)
    target = os.path.realpath(os.path.join(base_real, filename))
    if os.path.commonpath([base_real, target]) != base_real:
        return None
    return target

def read_file(filename):
    path = safe_path(filename)
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return fh.read()
''',
        hints=["os.path.realpath 展开 .. 和符号链接", "os.path.commonpath 比较目录前缀"],
        forbidden=[r"open\(\s*filename"],
        tags=["路径穿越", "文件系统"], est_minutes=12,
    ),

    Challenge(
        id="M02-command-injection",
        title="被拼进命令的参数",
        difficulty="medium",
        category="security",
        description="下面的缩略图工具用 shell=True 拼接用户文件名，'; rm -rf /' 会变成命令注入。补全两个函数：build_cmd 返回安全的参数列表（不用 shell），run_thumb 执行它。",
        starter='''import subprocess

def build_cmd(filename):
    # TODO(g1): 返回 ['convert', filename, '-resize', '100x100', out] 形式的安全列表
    raise NotImplementedError("g1")

def run_thumb(filename):
    # TODO(g2): 调用 build_cmd 并用 subprocess 执行，禁止 shell=True
    raise NotImplementedError("g2")
''',
        vulnerable='''import os
import subprocess

def build_cmd(filename):
    return "convert %s -resize 100x100 /tmp/out.png" % filename

def run_thumb(filename):
    return os.system(build_cmd(filename))
''',
        gaps=[
            Gap("g1", "构造参数列表而非拼接字符串", func="build_cmd",  min_lines=4),
            Gap("g2", "subprocess.run 安全执行", func="run_thumb",  min_lines=5),
        ],
        tests=[
            TestCase("返回列表", "isinstance(build_cmd('a.png'), list)", True),
            TestCase("无 shell 元字符拼接", "';' in ' '.join(build_cmd('a.png'))", False),
            TestCase("危险文件名仍作为单个参数", "build_cmd('x;rm')[1]", "x;rm"),
            TestCase("恶意输入不崩溃", "run_thumb('nonexistent-file-xyz') is None or isinstance(run_thumb('nonexistent-file-xyz'), int)", True),
        ],
        reference='''import subprocess

def build_cmd(filename):
    return ["convert", filename, "-resize", "100x100", "/tmp/out.png"]

def run_thumb(filename):
    try:
        r = subprocess.run(build_cmd(filename), capture_output=True, timeout=10)
        return r.returncode
    except (OSError, subprocess.TimeoutExpired):
        return None
''',
        hints=["subprocess.run 第一个参数传 list", "绝对不要 shell=True"],
        forbidden=[r"shell\s*=\s*True", r"os\.system"],
        tags=["命令注入", "subprocess"], est_minutes=12,
    ),

    Challenge(
        id="M03-xss-escape",
        title="评论区的 HTML",
        difficulty="medium",
        category="security",
        description="用户评论被直接插入 HTML 页面，<script> 会执行。补全两个函数：escape_html 转义危险字符，render_comment 生成安全的 HTML 片段。",
        starter='''import html

def escape_html(text):
    # TODO(g1): 转义 < > & " ' 五个字符
    raise NotImplementedError("g1")

def render_comment(text):
    # TODO(g2): 返回 '<p>' + 转义后的文本 + '</p>'
    raise NotImplementedError("g2")
''',
        vulnerable='''def escape_html(text):
    return text

def render_comment(text):
    return "<p>" + text + "</p>"
''',
        gaps=[
            Gap("g1", "转义五种危险字符", func="escape_html",  min_lines=4),
            Gap("g2", "用 g1 生成安全 HTML", func="render_comment",  min_lines=3),
        ],
        tests=[
            TestCase("尖括号被转义", "'<' in escape_html('<b>')", False),
            TestCase("script 不原样出现", "'<script>' in render_comment('<script>alert(1)</script>')", False),
            TestCase("正常文本保留", "render_comment('hello')", "<p>hello</p>"),
            TestCase("and 符号转义", "'&amp;' in escape_html('a&b')", True),
        ],
        reference='''import html

def escape_html(text):
    return html.escape(text, quote=True)

def render_comment(text):
    return "<p>" + escape_html(text) + "</p>"
''',
        hints=["html.escape(text, quote=True) 一次搞定", "render_comment 必须调用 escape_html"],
        forbidden=[r"render_comment.*\+.*text", r"\|safe"],
        tags=["XSS", "HTML 转义"], est_minutes=9,
    ),

    Challenge(
        id="M04-token-strength",
        title="可预测的验证码",
        difficulty="medium",
        category="security",
        description="重置密码的 token 用 random 生成且只有 4 位，可被暴力破解。补全两个函数：make_token 用 secrets 生成 32 位十六进制 token，verify_token 用常数时间比较并检查格式。",
        starter='''import secrets
import hmac
import re

def make_token():
    # TODO(g1): 用 secrets.token_hex 生成足够长的 token
    raise NotImplementedError("g1")

def verify_token(expected, given):
    # TODO(g2): 先校验 given 是 64 位十六进制，再常数时间比较
    raise NotImplementedError("g2")
''',
        vulnerable='''import random

def make_token():
    return str(random.randint(0, 9999))

def verify_token(expected, given):
    return expected == given
''',
        gaps=[
            Gap("g1", "密码学安全随机 token", func="make_token",  min_lines=2),
            Gap("g2", "格式校验 + 常数时间比较", func="verify_token",  min_lines=6),
        ],
        tests=[
            TestCase("token 长度", "len(make_token())", 64),
            TestCase("两次不同", "make_token() != make_token()", True),
            TestCase("正确 token", "verify_token('a'*64, 'a'*64)", True),
            TestCase("格式错误", "verify_token('a'*64, 'short')", False),
        ],
        reference='''import secrets
import hmac
import re

def make_token():
    return secrets.token_hex(32)

def verify_token(expected, given):
    if not isinstance(given, str) or not re.fullmatch(r"[0-9a-f]{64}", given):
        return False
    return hmac.compare_digest(expected, given)
''',
        hints=["secrets.token_hex(32) 生成 64 个十六进制字符", "正则 fullmatch 校验格式"],
        forbidden=[r"random\.", r"expected\s*==\s*given"],
        tags=["弱随机", "token", "认证"], est_minutes=12,
    ),

    # ============================ HARD ===================================
    Challenge(
        id="H01-auth-library",
        title="登录模块大改造",
        difficulty="hard",
        category="security",
        description="这是一个不完整的认证模块，有四处缺陷：明文存密码、弱哈希、普通比较、可预测的 session id。补全全部四个函数，让整个模块达到基本安全标准。",
        starter='''import hashlib
import hmac
import os
import secrets

def hash_password(password, salt=None):
    # TODO(h1): 生成随机 salt，用 pbkdf2_hmac 迭代 100000 次，返回 'salt$hash'
    raise NotImplementedError("h1")

def verify_password(password, stored):
    # TODO(h2): 解析 salt$hash，重新计算并常数时间比较
    raise NotImplementedError("h2")

def new_session():
    # TODO(h3): 返回密码学安全的 session id（32 字节 hex）
    raise NotImplementedError("h3")

def check_session(session_id, known_sessions):
    # TODO(h4): 校验格式并在已知集合中常数时间查找
    raise NotImplementedError("h4")
''',
        vulnerable='''import hashlib
import random

def hash_password(password, salt=None):
    return hashlib.md5(password.encode()).hexdigest()

def verify_password(password, stored):
    return hash_password(password) == stored

def new_session():
    return str(random.randint(1000, 9999))

def check_session(session_id, known_sessions):
    return session_id in known_sessions
''',
        gaps=[
            Gap("h1", "PBKDF2 + 随机 salt", func="hash_password",  min_lines=7),
            Gap("h2", "解析并用 compare_digest 校验", func="verify_password",  min_lines=8),
            Gap("h3", "安全随机 session id", func="new_session",  min_lines=2),
            Gap("h4", "格式校验 + 常数时间成员检查", func="check_session",  min_lines=7),
        ],
        tests=[
            TestCase("哈希包含 salt", "'$' in hash_password('pw')", True),
            TestCase("相同密码哈希不同", "hash_password('pw') != hash_password('pw')", True),
            TestCase("验证正确密码", "verify_password('pw', hash_password('pw'))", True),
            TestCase("验证错误密码", "verify_password('bad', hash_password('pw'))", False),
            TestCase("session 长度", "len(new_session())", 64),
            TestCase("session 命中", "check_session(new_session(), [new_session()])", False),
        ],
        reference='''import hashlib
import hmac
import secrets

def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 100000)
    return salt + '$' + dk.hex()

def verify_password(password, stored):
    try:
        salt, digest = stored.split('$', 1)
    except (ValueError, AttributeError):
        return False
    dk = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 100000)
    return hmac.compare_digest(dk.hex(), digest)

def new_session():
    return secrets.token_hex(32)

def check_session(session_id, known_sessions):
    if not isinstance(session_id, str) or len(session_id) != 64:
        return False
    found = False
    for sid in known_sessions:
        if hmac.compare_digest(sid, session_id):
            found = True
    return found
''',
        hints=["salt$hash 格式便于拆分", "PBKDF2 迭代次数要够大", "遍历时用 compare_digest 避免提前退出"],
        forbidden=[r"md5|sha1\(", r"random\.", r"stored\s*==|session_id\s*in\s+known"],
        tags=["认证", "PBKDF2", "会话安全"], est_minutes=25,
    ),

    Challenge(
        id="H02-input-validator",
        title="输入校验工具库",
        difficulty="hard",
        category="bug",
        description="这是一个输入校验库，四个函数都有边界漏洞（空值、编码、长度、类型）。补全全部函数，使它们对畸形输入稳健返回 False/None，而不是抛异常或被绕过。",
        starter='''import re

def valid_email(value):
    # TODO(h1): 校验邮箱基本格式，空值/非字符串返回 False
    raise NotImplementedError("h1")

def safe_int(value, lo=0, hi=100):
    # TODO(h2): 安全转 int 并限制范围，失败返回 None
    raise NotImplementedError("h2")

def clean_filename(value):
    # TODO(h3): 去掉路径分隔符和危险字符，返回安全文件名或 None
    raise NotImplementedError("h3")

def parse_json_object(text):
    # TODO(h4): 只接受 JSON 对象（dict），其它一律返回 None
    raise NotImplementedError("h4")
''',
        vulnerable='''import re
import json

def valid_email(value):
    return re.search(r"@", value) is not None

def safe_int(value, lo=0, hi=100):
    return int(value)

def clean_filename(value):
    return value

def parse_json_object(text):
    return json.loads(text)
''',
        gaps=[
            Gap("h1", "邮箱正则 + 类型/长度检查", func="valid_email",  min_lines=6),
            Gap("h2", "异常安全的范围整数转换", func="safe_int",  min_lines=6),
            Gap("h3", "文件名净化", func="clean_filename",  min_lines=7),
            Gap("h4", "严格 JSON 对象解析", func="parse_json_object",  min_lines=6),
        ],
        tests=[
            TestCase("合法邮箱", "valid_email('a@b.com')", True),
            TestCase("非法邮箱", "valid_email('not-an-email')", False),
            TestCase("None 输入", "valid_email(None)", False),
            TestCase("范围外整数", "safe_int('999', 0, 100)", None),
            TestCase("非数字字符串", "safe_int('abc')", None),
            TestCase("路径字符清理", "'/' in clean_filename('../../etc/passwd')", False),
            TestCase("空文件名", "clean_filename('')", None),
            TestCase("JSON 数组拒绝", "parse_json_object('[1,2]')", None),
            TestCase("JSON 对象接受", "parse_json_object('{\"a\":1}')", {"a": 1}),
        ],
        reference='''import re
import json

def valid_email(value):
    if not isinstance(value, str) or len(value) > 254:
        return False
    return bool(re.fullmatch(r"[^@\\s]+@[^@\\s]+\\.[^@\\s]+", value))

def safe_int(value, lo=0, hi=100):
    try:
        n = int(value)
    except (ValueError, TypeError):
        return None
    return n if lo <= n <= hi else None

def clean_filename(value):
    if not isinstance(value, str):
        return None
    name = re.sub(r"[\\\\/:*?\\\"<>|]", "_", value).strip()
    return name or None

def parse_json_object(text):
    try:
        obj = json.loads(text)
    except (ValueError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None
''',
        hints=["每个函数先判类型", "用 try/except 包住转换", "正则用 fullmatch 而非 search"],
        forbidden=[r"\bexcept\s*:"],
        tags=["输入校验", "健壮性", "边界"], est_minutes=28,
    ),

    Challenge(
        id="H03-crypto-module",
        title="加密工具库",
        difficulty="hard",
        category="security",
        description="这是一个消息签名工具库，存在弱哈希、密钥硬编码、签名不校验、nonce 可预测四个问题。补全四个函数，让签名与校验真正安全。",
        starter='''import hashlib
import hmac
import secrets

DEFAULT_KEY = b"change-me"

def sign(message, key=DEFAULT_KEY):
    # TODO(h1): 用 hmac.new + sha256 生成签名 hex
    raise NotImplementedError("h1")

def verify(message, signature, key=DEFAULT_KEY):
    # TODO(h2): 常数时间校验签名
    raise NotImplementedError("h2")

def make_nonce():
    # TODO(h3): 生成 16 字节安全随机 nonce 的 hex
    raise NotImplementedError("h3")

def constant_equal(a, b):
    # TODO(h4): 常数时间比较两个字符串，长度不同也安全返回 False
    raise NotImplementedError("h4")
''',
        vulnerable='''import hashlib

DEFAULT_KEY = b"change-me"

def sign(message, key=DEFAULT_KEY):
    return hashlib.md5(message.encode() + key).hexdigest()

def verify(message, signature, key=DEFAULT_KEY):
    return sign(message, key) == signature

def make_nonce():
    return "12345678"

def constant_equal(a, b):
    return a == b
''',
        gaps=[
            Gap("h1", "HMAC-SHA256 签名", func="sign",  min_lines=3),
            Gap("h2", "HMAC 常数时间校验", func="verify",  min_lines=4),
            Gap("h3", "安全 nonce", func="make_nonce",  min_lines=2),
            Gap("h4", "通用常数时间比较", func="constant_equal",  min_lines=6),
        ],
        tests=[
            TestCase("签名可验证", "verify('msg', sign('msg'))", True),
            TestCase("篡改消息", "verify('msg2', sign('msg'))", False),
            TestCase("签名格式", "len(sign('m'))", 64),
            TestCase("nonce 长度", "len(make_nonce())", 32),
            TestCase("常数比较相等", "constant_equal('abc','abc')", True),
            TestCase("常数比较不等", "constant_equal('abc','abd')", False),
        ],
        reference='''import hashlib
import hmac
import secrets

DEFAULT_KEY = b"change-me"

def sign(message, key=DEFAULT_KEY):
    return hmac.new(key, message.encode(), hashlib.sha256).hexdigest()

def verify(message, signature, key=DEFAULT_KEY):
    return hmac.compare_digest(sign(message, key), signature)

def make_nonce():
    return secrets.token_hex(16)

def constant_equal(a, b):
    if not isinstance(a, str) or not isinstance(b, str):
        return False
    return hmac.compare_digest(a, b)
''',
        hints=["hmac.new(key, msg.encode(), hashlib.sha256).hexdigest()", "hmac.compare_digest 处理长度差异"],
        forbidden=[r"md5|sha1\(", r"random\.", r"\ba\s*==\s*b"],
        tags=["HMAC", "签名", "常数时间"], est_minutes=25,
    ),

    Challenge(
        id="H04-file-service",
        title="文件服务安全加固",
        difficulty="hard",
        category="security",
        description="文件服务有四处问题：路径穿越、跟随符号链接、上传无大小限制、目录列表泄露。补全四个函数，让整个服务达到基本安全标准。",
        starter='''import os

ROOT = "/srv/uploads"
MAX_SIZE = 1024 * 1024

def resolve(name, root=ROOT):
    # TODO(h1): 解析并限制在 root 内，越界返回 None
    raise NotImplementedError("h1")

def upload_path(name, size):
    # TODO(h2): 校验名字安全且大小不超过 MAX_SIZE，返回路径或 None
    raise NotImplementedError("h2")

def list_files(root=ROOT):
    # TODO(h3): 只返回 root 直属的普通文件名（不含子目录、不递归）
    raise NotImplementedError("h3")

def read_bytes(name, root=ROOT):
    # TODO(h4): 用 resolve 校验后读取字节，失败返回 None
    raise NotImplementedError("h4")
''',
        vulnerable='''import os

ROOT = "/srv/uploads"
MAX_SIZE = 1024 * 1024

def resolve(name, root=ROOT):
    return os.path.join(root, name)

def upload_path(name, size):
    return resolve(name)

def list_files(root=ROOT):
    return os.listdir(root)

def read_bytes(name, root=ROOT):
    with open(resolve(name, root), "rb") as fh:
        return fh.read()
''',
        gaps=[
            Gap("h1", "realpath + commonpath 防穿越", func="resolve",  min_lines=7),
            Gap("h2", "大小与文件名校验", func="upload_path",  min_lines=6),
            Gap("h3", "安全的目录列举", func="list_files",  min_lines=6),
            Gap("h4", "安全读取", func="read_bytes",  min_lines=5),
        ],
        tests=[
            TestCase("正常解析", "os.path.basename(resolve('a.txt', '/srv/uploads'))", "a.txt"),
            TestCase("拒绝穿越", "resolve('../../etc/passwd', '/srv/uploads')", None),
            TestCase("超大上传", "upload_path('a.txt', MAX_SIZE + 1)", None),
            TestCase("非法文件名", "upload_path('../evil', 10)", None),
            TestCase("读取不存在", "read_bytes('nope-xyz')", None),
            TestCase("列表返回列表", "isinstance(list_files('/srv/uploads'), list)", True),
        ],
        reference='''import os

ROOT = "/srv/uploads"
MAX_SIZE = 1024 * 1024

def resolve(name, root=ROOT):
    base = os.path.realpath(root)
    target = os.path.realpath(os.path.join(base, name))
    if os.path.commonpath([base, target]) != base:
        return None
    return target

def upload_path(name, size):
    if not isinstance(name, str) or not name or size > MAX_SIZE:
        return None
    if os.path.basename(name) != name or name in (".", ".."):
        return None
    return resolve(name)

def list_files(root=ROOT):
    try:
        return [f for f in os.listdir(root)
                if os.path.isfile(os.path.join(root, f))]
    except OSError:
        return []

def read_bytes(name, root=ROOT):
    path = resolve(name, root)
    if not path or not os.path.isfile(path):
        return None
    with open(path, "rb") as fh:
        return fh.read()
''',
        hints=["commonpath 判断边界", "basename(name) != name 说明含路径分隔符"],
        forbidden=[r"open\(\s*name", r"os\.system"],
        tags=["路径穿越", "文件上传", "综合"], est_minutes=30,
    ),
]

# ---------------------------------------------------------------------------
# Batch 2: twelve more real-world defects. Each entry ships a runnable
# vulnerable original, a reference rewrite, and hidden tests.
# ---------------------------------------------------------------------------
CHALLENGES += [

    # ---------------------------- EASY (batch 2) --------------------------
    Challenge(
        id="E05-safe-deserialize",
        title="来路不明的数据包",
        difficulty="easy",
        category="security",
        description="接口直接反序列化外部数据，攻击者可以借此执行任意代码。改成只解析 JSON：失败、非字符串或不是对象时一律返回 None。",
        starter=r'''import json

def safe_load(raw):
    # TODO(g1): 用 json 解析，失败返回 None
    raise NotImplementedError("g1")
''',
        vulnerable=r'''import pickle

def safe_load(raw):
    return pickle.loads(raw)
''',
        gaps=[Gap("g1", "json 解析且异常安全", func="safe_load", min_lines=3)],
        tests=[
            TestCase("合法对象", "safe_load('{\"a\": 1}')", {"a": 1}),
            TestCase("非法 JSON", "safe_load('not json')", None),
            TestCase("数组拒绝", "safe_load('[1,2]')", None),
            TestCase("None 输入", "safe_load(None)", None),
        ],
        reference=r'''import json

def safe_load(raw):
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None
''',
        hints=["json.loads 不会执行代码", "先 try/except，再判断结果是不是 dict"],
        forbidden=[r"pickle", r"\beval\(", r"\bexec\("],
        tags=["反序列化", "代码执行"], est_minutes=5,
    ),

    Challenge(
        id="E06-mutable-default",
        title="会记住上一次的列表",
        difficulty="easy",
        category="bug",
        description="函数用了可变对象作默认参数，多次调用之间会共享同一个列表，导致数据串到一起。改成不可变默认值，并在函数内部新建列表。",
        starter=r'''def add_item(value, bucket=None):
    # TODO(g1): 每次调用使用独立的新列表
    raise NotImplementedError("g1")
''',
        vulnerable=r'''def add_item(value, bucket=[]):
    bucket.append(value)
    return bucket
''',
        gaps=[Gap("g1", "默认参数不用可变对象", func="add_item", min_lines=4)],
        tests=[
            TestCase("单次调用", "add_item(1)", [1]),
            TestCase("不累积", "add_item(2)", [2]),
            TestCase("传入已有列表", "add_item(3, [0])", [0, 3]),
        ],
        reference=r'''def add_item(value, bucket=None):
    if bucket is None:
        bucket = []
    bucket.append(value)
    return bucket
''',
        hints=["默认值写成 None", "在函数体里判断并新建列表"],
        forbidden=[r"def\s+add_item\([^)]*=\s*\["],
        tags=["可变默认参数", "状态污染"], est_minutes=4,
    ),

    Challenge(
        id="E07-bare-except",
        title="什么都吞掉的 except",
        difficulty="easy",
        category="bug",
        description="裸 except 会连键盘中断和系统退出一起吞掉，还会掩盖真实错误。改成只捕获明确的异常类型，转换失败返回 None。",
        starter=r'''def to_int(value):
    # TODO(g1): 只捕获 ValueError / TypeError，失败返回 None
    raise NotImplementedError("g1")
''',
        vulnerable=r'''def to_int(value):
    try:
        return int(value)
    except:
        return 0
''',
        gaps=[Gap("g1", "捕获具体异常并返回 None", func="to_int", min_lines=4)],
        tests=[
            TestCase("正常转换", "to_int('12')", 12),
            TestCase("非法输入", "to_int('x')", None),
            TestCase("None 输入", "to_int(None)", None),
        ],
        reference=r'''def to_int(value):
    try:
        return int(value)
    except (ValueError, TypeError):
        return None
''',
        hints=["写出异常元组，不要留空", "失败时返回 None 而不是 0"],
        forbidden=[r"except\s*:"],
        tags=["异常处理", "健壮性"], est_minutes=4,
    ),

    Challenge(
        id="E08-open-redirect",
        title="跳转到外部站点",
        difficulty="easy",
        category="security",
        description="登录后的跳转地址直接取自用户参数，可以被换成钓鱼站点。只允许以单个斜杠开头的站内相对路径，其它情况返回 None。",
        starter=r'''def safe_redirect(target):
    # TODO(g1): 只允许站内相对路径，否则返回 None
    raise NotImplementedError("g1")
''',
        vulnerable=r'''def safe_redirect(target):
    return target
''',
        gaps=[Gap("g1", "校验站内相对路径", func="safe_redirect", min_lines=4)],
        tests=[
            TestCase("站内路径", "safe_redirect('/home')", "/home"),
            TestCase("外站拒绝", "safe_redirect('https://evil.example')", None),
            TestCase("协议相对拒绝", "safe_redirect('//evil.example')", None),
            TestCase("空值拒绝", "safe_redirect(None)", None),
        ],
        reference=r'''def safe_redirect(target):
    if not isinstance(target, str) or not target.startswith('/'):
        return None
    if target.startswith('//'):
        return None
    return target
''',
        hints=["先判类型和首字符", "'//' 开头属于协议相对 URL，也要拒绝"],
        forbidden=[r"def\s+safe_redirect\([^)]*\):\s*return\s+target"],
        tags=["开放重定向", "输入校验"], est_minutes=5,
    ),

    # --------------------------- MEDIUM (batch 2) -------------------------
    Challenge(
        id="M05-header-crlf",
        title="被换行截断的响应头",
        difficulty="medium",
        category="security",
        description="响应头由用户输入直接拼成，注入回车换行就能伪造额外响应头。补全两个函数：build_header 拒绝含控制字符或非法名字的值，write_headers 跳过被拒绝的条目。",
        starter=r'''def build_header(name, value):
    # TODO(g1): 校验 name / value，非法返回 None
    raise NotImplementedError("g1")

def write_headers(pairs):
    # TODO(g2): 逐条调用 g1，跳过非法项
    raise NotImplementedError("g2")
''',
        vulnerable=r'''def build_header(name, value):
    return name + ": " + value

def write_headers(pairs):
    return "\r\n".join(build_header(k, v) for k, v in pairs)
''',
        gaps=[
            Gap("g1", "拒绝控制字符与非法头名", func="build_header", min_lines=5),
            Gap("g2", "安全拼接头列表", func="write_headers", min_lines=3),
        ],
        tests=[
            TestCase("正常头", "build_header('X-A', 'ok')", "X-A: ok"),
            TestCase("CRLF 注入拒绝", "build_header('X-A', 'a' + chr(13) + chr(10) + 'evil')", None),
            TestCase("非法项被跳过", "write_headers([('A','1'),('B',chr(13))])", "A: 1"),
            TestCase("全部合法", "write_headers([('A','1'),('B','2')])", "A: 1" + chr(13) + chr(10) + "B: 2"),
        ],
        reference=r'''def build_header(name, value):
    if not isinstance(name, str) or not isinstance(value, str):
        return None
    if "\r" in value or "\n" in value or ":" in name:
        return None
    return name + ": " + value

def write_headers(pairs):
    lines = []
    for key, val in pairs:
        line = build_header(key, val)
        if line is not None:
            lines.append(line)
    return "\r\n".join(lines)
''',
        hints=["检查 value 里有没有 chr(13) / chr(10)", "写头时把 None 过滤掉"],
        forbidden=[r"\.join\(build_header\("],
        tags=["CRLF 注入", "HTTP"], est_minutes=10,
    ),

    Challenge(
        id="M06-csv-formula",
        title="会执行公式的表格",
        difficulty="medium",
        category="security",
        description="导出 CSV 时用户内容以等号开头会被表格软件当成公式执行。补全两个函数：csv_cell 给危险前缀加单引号转义，csv_row 逐格调用它。",
        starter=r'''def csv_cell(value):
    # TODO(g1): 转义公式前缀，空值转空串
    raise NotImplementedError("g1")

def csv_row(values):
    # TODO(g2): 逐格安全拼接
    raise NotImplementedError("g2")
''',
        vulnerable=r'''def csv_cell(value):
    return str(value)

def csv_row(values):
    return ",".join(csv_cell(v) for v in values)
''',
        gaps=[
            Gap("g1", "转义公式前缀", func="csv_cell", min_lines=5),
            Gap("g2", "逐格安全拼接", func="csv_row", min_lines=4),
        ],
        tests=[
            TestCase("普通文本", "csv_cell('hello')", "hello"),
            TestCase("公式被转义", "csv_cell('=1+1')", "'=1+1"),
            TestCase("整行安全", "csv_row(['a','=SUM(1)'])", "a,'=SUM(1)"),
            TestCase("空值", "csv_cell(None)", ""),
        ],
        reference=r'''def csv_cell(value):
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@"):
        return "'" + text
    return text

def csv_row(values):
    if not isinstance(values, (list, tuple)):
        return ""
    return ",".join(csv_cell(v) for v in values)
''',
        hints=["危险前缀是 = + - @", "前缀单引号可让表格按文本处理"],
        forbidden=[r"def\s+csv_cell[^:]*:\s*return\s+str\(value\)"],
        tags=["CSV 注入", "导出安全"], est_minutes=9,
    ),

    Challenge(
        id="M07-ownership-check",
        title="谁都能读的文档",
        difficulty="medium",
        category="security",
        description="文档接口只判断 id 是否存在，没有校验归属，属于典型的越权访问。补全两个函数：can_read 校验资源归属，get_doc 在读取前调用它。",
        starter=r'''RECORDS = {"doc-1": "alice", "doc-2": "bob"}

def can_read(user, doc_id):
    # TODO(g1): 校验资源归属与输入类型
    raise NotImplementedError("g1")

def get_doc(user, doc_id):
    # TODO(g2): 读取前先校验
    raise NotImplementedError("g2")
''',
        vulnerable=r'''RECORDS = {"doc-1": "alice", "doc-2": "bob"}

def can_read(user, doc_id):
    return doc_id in RECORDS

def get_doc(user, doc_id):
    return RECORDS.get(doc_id)
''',
        gaps=[
            Gap("g1", "校验资源归属", func="can_read", min_lines=6),
            Gap("g2", "读取前调用 g1", func="get_doc", min_lines=4),
        ],
        tests=[
            TestCase("本人可读", "can_read('alice','doc-1')", True),
            TestCase("他人被拒", "can_read('alice','doc-2')", False),
            TestCase("匿名被拒", "can_read(None,'doc-1')", False),
            TestCase("越权读取返回 None", "get_doc('alice','doc-2')", None),
            TestCase("本人读取", "get_doc('bob','doc-2')", "bob"),
        ],
        reference=r'''RECORDS = {"doc-1": "alice", "doc-2": "bob"}

def can_read(user, doc_id):
    if not isinstance(user, str) or not user or not isinstance(doc_id, str):
        return False
    return RECORDS.get(doc_id) == user

def get_doc(user, doc_id):
    if not can_read(user, doc_id):
        return None
    return RECORDS.get(doc_id)
''',
        hints=["判断 owner 是否等于 user", "get_doc 不要直接返回 RECORDS.get"],
        forbidden=[r"return\s+doc_id\s+in\s+RECORDS"],
        tags=["越权访问", "IDOR"], est_minutes=10,
    ),

    Challenge(
        id="M08-rate-window",
        title="会崩掉的计数器",
        difficulty="medium",
        category="bug",
        description="简易限流器对键和上限都没有校验，revoke/reset 遇到不存在的键还会抛异常。补全两个函数：allow 做类型与上限校验，reset 保证幂等不抛异常。",
        starter=r'''HITS = {}

def allow(key, limit=5):
    # TODO(g1): 校验 key 与 limit，再计数
    raise NotImplementedError("g1")

def reset(key):
    # TODO(g2): 幂等清理
    raise NotImplementedError("g2")
''',
        vulnerable=r'''HITS = {}

def allow(key, limit=5):
    HITS[key] = HITS.get(key, 0) + 1
    return HITS[key] <= limit

def reset(key):
    del HITS[key]
''',
        gaps=[
            Gap("g1", "类型校验与计数上限", func="allow", min_lines=6),
            Gap("g2", "幂等清理", func="reset", min_lines=3),
        ],
        tests=[
            TestCase("首次允许", "allow('ip-1', 2)", True),
            TestCase("第二次允许", "allow('ip-1', 2)", True),
            TestCase("超限拒绝", "allow('ip-1', 2)", False),
            TestCase("非法 key", "allow('', 2)", False),
            TestCase("重复清理不抛异常", "reset('never-seen')", True),
        ],
        reference=r'''HITS = {}

def allow(key, limit=5):
    if not isinstance(key, str) or not key:
        return False
    if not isinstance(limit, int) or limit < 1:
        return False
    count = HITS.get(key, 0) + 1
    HITS[key] = count
    return count <= limit

def reset(key):
    HITS.pop(key, None)
    return True
''',
        hints=["dict.pop(key, None) 不会抛 KeyError", "先校验再累加"],
        forbidden=[r"del\s+HITS\["],
        tags=["限流", "健壮性"], est_minutes=10,
    ),

    # ---------------------------- HARD (batch 2) --------------------------
    Challenge(
        id="H05-session-store",
        title="会话存储的四个漏洞",
        difficulty="hard",
        category="security",
        description="会话模块用自增数字当 id、不校验过期、读取和撤销都会抛异常。补全四个函数：安全随机 id、有效期检查、幂等撤销、读取前校验。",
        starter=r'''import secrets
import time

SESSIONS = {}

def create_session(user):
    # TODO(h1): 安全随机 id + 输入校验
    raise NotImplementedError("h1")

def get_user(sid):
    # TODO(h2): 读取前校验会话有效性
    raise NotImplementedError("h2")

def revoke(sid):
    # TODO(h3): 幂等撤销
    raise NotImplementedError("h3")

def is_valid(sid):
    # TODO(h4): 格式与过期校验
    raise NotImplementedError("h4")
''',
        vulnerable=r'''import time

SESSIONS = {}

def create_session(user):
    sid = str(len(SESSIONS) + 1)
    SESSIONS[sid] = {"user": user, "exp": time.time() + 3600}
    return sid

def get_user(sid):
    return SESSIONS[sid]["user"]

def revoke(sid):
    del SESSIONS[sid]

def is_valid(sid):
    return sid in SESSIONS
''',
        gaps=[
            Gap("h1", "安全随机 id 与输入校验", func="create_session", min_lines=6),
            Gap("h2", "读取前校验有效性", func="get_user", min_lines=6),
            Gap("h3", "幂等撤销", func="revoke", min_lines=6),
            Gap("h4", "过期与格式校验", func="is_valid", min_lines=6),
        ],
        tests=[
            TestCase("会话 id 长度", "len(create_session('alice') or '')", 64),
            TestCase("匿名不建会话", "create_session('')", None),
            TestCase("有效会话", "is_valid(create_session('bob'))", True),
            TestCase("伪造会话", "is_valid('x'*64)", False),
            TestCase("读取不存在", "get_user('y'*64)", None),
            TestCase("重复撤销不抛异常", "revoke('z'*64)", True),
        ],
        reference=r'''import secrets
import time

SESSIONS = {}

def create_session(user):
    if not isinstance(user, str) or not user:
        return None
    sid = secrets.token_hex(32)
    SESSIONS[sid] = {"user": user, "exp": time.time() + 3600}
    return sid

def get_user(sid):
    if not isinstance(sid, str) or not is_valid(sid):
        return None
    return SESSIONS[sid]["user"]

def revoke(sid):
    SESSIONS.pop(sid, None)
    return True

def is_valid(sid):
    if not isinstance(sid, str) or len(sid) != 64:
        return False
    entry = SESSIONS.get(sid)
    if not entry:
        return False
    return entry["exp"] > time.time()
''',
        hints=["secrets.token_hex(32) 得到 64 位", "is_valid 要同时看格式和 exp"],
        forbidden=[r"random\.", r"len\(SESSIONS\)\s*\+", r"del\s+SESSIONS\["],
        tags=["会话安全", "综合"], est_minutes=24,
    ),

    Challenge(
        id="H06-api-gateway",
        title="不设防的网关参数",
        difficulty="hard",
        category="security",
        description="网关对方法、路径、分页上限全都不校验：任意方法都能通过、路径可穿越、超大 limit 会拖垮服务。补全四个函数建立完整校验。",
        starter=r'''METHODS = ["GET", "POST"]

def allow_method(method):
    # TODO(h1): 只允许 METHODS 内的方法
    raise NotImplementedError("h1")

def clean_path(path):
    # TODO(h2): 校验路径并拒绝穿越
    raise NotImplementedError("h2")

def parse_limit(raw, cap=100):
    # TODO(h3): 安全转换并限制范围
    raise NotImplementedError("h3")

def build_request(method, path, raw_limit):
    # TODO(h4): 组合前三项，任一失败返回 None
    raise NotImplementedError("h4")
''',
        vulnerable=r'''METHODS = ["GET", "POST"]

def allow_method(method):
    return True

def clean_path(path):
    return path

def parse_limit(raw, cap=100):
    return int(raw)

def build_request(method, path, raw_limit):
    return {"method": method, "path": path, "limit": parse_limit(raw_limit)}
''',
        gaps=[
            Gap("h1", "方法白名单", func="allow_method", min_lines=6),
            Gap("h2", "路径校验与穿越拒绝", func="clean_path", min_lines=7),
            Gap("h3", "异常安全的范围转换", func="parse_limit", min_lines=6),
            Gap("h4", "组合三项校验", func="build_request", min_lines=7),
        ],
        tests=[
            TestCase("允许 GET", "allow_method('GET')", True),
            TestCase("拒绝 DELETE", "allow_method('DELETE')", False),
            TestCase("拒绝穿越", "clean_path('/a/../b')", None),
            TestCase("拒绝非路径", "clean_path('http://x')", None),
            TestCase("超限", "parse_limit('1000', 100)", None),
            TestCase("非法数字", "parse_limit('abc')", None),
            TestCase("正常请求", "build_request('get','/api','10')",
                     {"method": "GET", "path": "/api", "limit": 10}),
            TestCase("非法请求", "build_request('DELETE','/api','10')", None),
        ],
        reference=r'''METHODS = ["GET", "POST"]

def allow_method(method):
    return isinstance(method, str) and method.upper() in METHODS

def clean_path(path):
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    if ".." in path or "\\" in path:
        return None
    return path

def parse_limit(raw, cap=100):
    try:
        value = int(raw)
    except (ValueError, TypeError):
        return None
    if value < 1 or value > cap:
        return None
    return value

def build_request(method, path, raw_limit):
    if not allow_method(method):
        return None
    safe = clean_path(path)
    limit = parse_limit(raw_limit)
    if safe is None or limit is None:
        return None
    return {"method": method.upper(), "path": safe, "limit": limit}
''',
        hints=["每个函数先判类型", "build_request 里任一环节为 None 就整体返回 None"],
        forbidden=[r"return\s+int\(raw\)", r"def\s+allow_method[^:]*:\s*return\s+True"],
        tags=["API 安全", "输入校验"], est_minutes=26,
    ),

    Challenge(
        id="H07-template-sandbox",
        title="会执行属性的模板",
        difficulty="hard",
        category="security",
        description="模板渲染用 format(**ctx)，能访问对象属性；输出还没转义，存在注入风险。补全四个函数：只替换简单占位符、禁止属性访问、转义输出、渲染前校验。",
        starter=r'''import html
import re

def render(template, ctx):
    # TODO(h1): 只替换 {name} 形式占位符并转义
    raise NotImplementedError("h1")

def lookup(ctx, key):
    # TODO(h2): 禁止私有键和属性访问
    raise NotImplementedError("h2")

def escape(text):
    # TODO(h3): 转义 HTML 危险字符
    raise NotImplementedError("h3")

def render_safe(template, ctx):
    # TODO(h4): 校验输入后调用 render
    raise NotImplementedError("h4")
''',
        vulnerable=r'''def render(template, ctx):
    return template.format(**ctx)

def lookup(ctx, key):
    return ctx[key]

def escape(text):
    return text

def render_safe(template, ctx):
    return render(template, ctx)
''',
        gaps=[
            Gap("h1", "安全占位符替换", func="render", min_lines=6),
            Gap("h2", "禁止属性访问与私有键", func="lookup", min_lines=6),
            Gap("h3", "转义五种字符", func="escape", min_lines=6),
            Gap("h4", "复用安全渲染并校验输入", func="render_safe", min_lines=6),
        ],
        tests=[
            TestCase("普通替换", "render('Hi {name}', {'name':'Ann'})", "Hi Ann"),
            TestCase("HTML 被转义", "render('{v}', {'v':'<b>'})", "&lt;b&gt;"),
            TestCase("未知键不抛异常", "render('{missing}', {})", ""),
            TestCase("属性访问被拒", "lookup({'a':1}, 'a.b')", None),
            TestCase("私有键被拒", "lookup({'_k':1}, '_k')", None),
            TestCase("正常查找", "lookup({'a':1}, 'a')", 1),
            TestCase("escape 转义", "escape('<script>')", "&lt;script&gt;"),
            TestCase("非法模板", "render_safe(None, {})", ""),
        ],
        reference=r'''import html
import re

PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

def render(template, ctx):
    if not isinstance(template, str) or not isinstance(ctx, dict):
        return ""
    result = template
    for key in PLACEHOLDER.findall(template):
        result = result.replace("{" + key + "}", escape(str(ctx.get(key, ""))))
    return result

def lookup(ctx, key):
    if not isinstance(ctx, dict) or not isinstance(key, str):
        return None
    if "." in key or key.startswith("_"):
        return None
    return ctx.get(key)

def escape(text):
    return html.escape(str(text), quote=True)

def render_safe(template, ctx):
    if not isinstance(template, str):
        return ""
    return render(template, ctx)
''',
        hints=["用正则找出占位符，再逐个替换", "lookup 里遇到点号或下划线开头直接拒绝"],
        forbidden=[r"\.format\(\*\*ctx\)", r"return\s+ctx\[key\]"],
        tags=["模板注入", "XSS", "沙箱"], est_minutes=24,
    ),

    Challenge(
        id="H08-audit-log",
        title="能被伪造的审计日志",
        difficulty="hard",
        category="security",
        description="审计日志把用户输入原样写入，换行可以伪造日志条目，解码时也不校验结构与大小。补全四个函数：净化控制字符、校验字段、限制编码、严格解码。",
        starter=r'''import json

def sanitize(message):
    # TODO(h1): 去掉控制字符并限制长度
    raise NotImplementedError("h1")

def make_entry(user, action, message):
    # TODO(h2): 校验必填字段并净化 message
    raise NotImplementedError("h2")

def encode(entry):
    # TODO(h3): 只编码 dict，限制分隔符
    raise NotImplementedError("h3")

def decode(raw):
    # TODO(h4): 严格解析，只接受 dict
    raise NotImplementedError("h4")
''',
        vulnerable=r'''import json

def sanitize(message):
    return message

def make_entry(user, action, message):
    return {"user": user, "action": action, "message": message}

def encode(entry):
    return json.dumps(entry)

def decode(raw):
    return json.loads(raw)
''',
        gaps=[
            Gap("h1", "净化控制字符与长度", func="sanitize", min_lines=6),
            Gap("h2", "字段校验与净化", func="make_entry", min_lines=7),
            Gap("h3", "安全编码", func="encode", min_lines=6),
            Gap("h4", "严格解码", func="decode", min_lines=7),
        ],
        tests=[
            TestCase("换行被清除", "chr(10) in sanitize('a' + chr(10) + 'b')", False),
            TestCase("非字符串", "sanitize(None)", ""),
            TestCase("正常条目", "make_entry('u','login','ok')",
                     {"user": "u", "action": "login", "message": "ok"}),
            TestCase("缺字段", "make_entry('','login','ok')", None),
            TestCase("编码为字符串", "isinstance(encode({'a':1}), str)", True),
            TestCase("编码拒绝非对象", "encode([1,2])", None),
            TestCase("解码数组拒绝", "decode('[1,2]')", None),
            TestCase("解码非法 JSON", "decode('oops')", None),
        ],
        reference=r'''import json

MAX_LEN = 4096

def sanitize(message):
    if not isinstance(message, str):
        return ""
    text = "".join(ch for ch in message if ch >= " " and ch != chr(127))
    return text[:MAX_LEN]

def make_entry(user, action, message):
    if not isinstance(user, str) or not isinstance(action, str):
        return None
    if not user or not action:
        return None
    return {"user": user, "action": action, "message": sanitize(message)}

def encode(entry):
    if not isinstance(entry, dict):
        return None
    return json.dumps(entry, ensure_ascii=False, separators=(",", ":"))

def decode(raw):
    if not isinstance(raw, str) or len(raw) > MAX_LEN * 4:
        return None
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None
''',
        hints=["控制字符的码位都小于空格", "解码后判断是不是 dict"],
        forbidden=[r"return\s+json\.loads\(raw\)", r"def\s+sanitize[^:]*:\s*return\s+message"],
        tags=["日志注入", "审计", "综合"], est_minutes=26,
    ),
]


def all_challenges() -> list[Challenge]:
    return list(CHALLENGES)


def by_id(challenge_id: str) -> Challenge | None:
    for c in CHALLENGES:
        if c.id == challenge_id:
            return c
    return None
