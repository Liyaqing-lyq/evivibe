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


def all_challenges() -> list[Challenge]:
    return list(CHALLENGES)


def by_id(challenge_id: str) -> Challenge | None:
    for c in CHALLENGES:
        if c.id == challenge_id:
            return c
    return None
