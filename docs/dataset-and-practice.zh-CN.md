# EviVibe 新增能力：真实缺陷数据集与安全练习场

本文记录两项新增能力：(1) 用真实开源项目的 git 历史构建缺陷数据集并评测系统；(2) 面向人的安全代码补全练习场。

## 一、为什么要换评测数据来源

早期原型里的“专家评分”是合成数据，用于跑通流程。为了让评测结论可信，数据来源换成**真实人工项目的历史缺陷**：

- 从 GitHub 上挑选长期维护的经典开源项目（requests / flask / aiohttp / SQLAlchemy / pydantic / Django）。这些都是人工编写、经过大量真实用户检验的代码，与 vibe coding 作品无关。
- 用 GitHub API 找出 bug-fix commit。修复前的文件（父 commit）就是天然带缺陷的样本，commit 的 diff 精确告诉我们“哪些行被改了”——这就是 ground truth。
- 让 EviVibe 评测修复前的代码，看它能否把缺陷结论落到真实被改的行上。

这套方法有几个优点：数据免费、规模可无限扩展、ground truth 客观（由真实维护者的修复动作定义）、可复现（commit hash 固定）。

## 二、数据集工具用法

```powershell
# 采集（消耗 GitHub API 配额，匿名 60 次/小时；有 token 会快很多）
$env:GITHUB_TOKEN = "ghp_..."   # 可选
python -m evivibe.dataset.github --out data/gitbench --max-per-repo 3

# 跑基准评测
python -m evivibe.dataset.benchmark --dataset data/gitbench --out data/gitbench/benchmark.md
```

采集结果在 `data/gitbench/`：

```
index.json                        样本索引
items/<repo>-<sha>/work.json      修复前作品（符合 EviVibe 输入格式）
items/<repo>-<sha>/ground_truth.json   真实修复的 commit / 文件 / 行号
benchmark.md                      检出率报告
```

### 指标定义（严格版）

- **文件级检出**：系统给出的“缺陷结论”所引用的证据，是否落在真实被修改的文件上。只统计被 finding 引用的证据，泛泛的代码行数、文件计数不算——避免虚高。
- **行级召回**：真实被修复的行中，有多少被系统的证据定位到（容差 ±4 行）。
- 基准自动以静态体检模式运行（跳过启动/任务门槛），保证纯源码样本也能评测。

### 本次基线结果与发现

在 6 个真实样本上：文件级检出 66.7%，行级召回 0%，平均评测分 72.88。

两个发现：

1. 早期 100% 的文件级检出是假的。指标修正后回落到 66.7%，说明“证据里提到过这个文件”和“系统认为这个文件有缺陷”必须严格区分。
2. 行级召回 0%。这批样本的修复多为类型注解、解析边界等语义级问题，关键词扫描和代码度量无法定位。据此新增了 **AST 语义探针**（见下），并确认后续优化方向是为 LLM 评审器提供更精准的证据，而不是继续堆关键词规则。

## 三、AST 语义探针

新增 `evivibe/analyzers/semantic_defects.py`，作为第三个确定性探针接入流水线。它检测结构性的通用缺陷模式：

| 代码 | 说明 |
|---|---|
| `mutable-default` | 可变默认参数（`def f(x=[])`） |
| `bare-except` / `swallowed-exception` | 空 except 吞掉异常 |
| `none-comparison` / `bool-comparison` / `type-comparison` | 恒等/类型比较误用 |
| `runtime-assert` | 用 assert 做运行时校验 |
| `late-binding` | 闭包捕获循环变量 |
| `open-no-with` | 文件未用上下文管理 |

每条 finding 都带精确的 `file:line`，这是行级召回能生效的前提。可通过配置 `modalities.semantic = false` 关闭（消融实验用）。

## 四、安全练习场

面向人的代码补全训练，类似 LeetCode 的做题-评分-存档闭环。

### 启动

网页版（推荐）：启动评测台后点顶部 **“安全练习场”** 标签。命令行版：

```powershell
$EV = "C:\Users\85984\.workbuddy\binaries\python\envs\evivibe\Scripts\evivibe.exe"

& $EV practice list                        # 列出全部题目
& $EV practice list --difficulty easy      # 按难度筛选
& $EV practice show E02-sql-param          # 看题面和待补全代码
& $EV practice show E02-sql-param --hints  # 附带提示
& $EV practice submit E02-sql-param answer.py --archive   # 提交并存档
& $EV practice progress                    # 查看进度
```

### 题库

12 道题，按补齐规模和涉及函数数分三级：

| 难度 | 数量 | 特点 |
|---|---|---|
| 简单 | 4 | 单个函数、1 处补全，如除零处理、SQL 参数化、替换 eval |
| 中等 | 4 | 两个函数联动，如路径穿越防护、命令注入、XSS 转义、token 强度 |
| 困难 | 4 | 3–4 个函数的完整小模块，如登录认证库、输入校验库、加密库、文件服务 |

题库在 `evivibe/practice/challenges.py`，每道题包含：题面、`NotImplementedError` 缺口代码、隐藏测试用例、参考答案、提示、禁止出现的危险模式。

### 评分维度

| 维度 | 权重 | 判据 |
|---|---|---|
| 补全完整性 | 25% | 每个缺口已从 stub 改为真实代码 |
| 功能正确性 | 45% | 隐藏测试用例通过率（在隔离进程里运行，6 秒超时） |
| 安全性 | 20% | 危险模式正则 + EviVibe 自身的安全/语义探针 |
| 代码质量 | 10% | 语法、导入卫生 |

总分 ≥60 且测试通过率 ≥80% 判定通关。一个关键设计：**只写对功能、仍带着漏洞的答案不会通关**——例如 E02 的 SQL 注入版本功能测试能过，但安全维度被扣到 69.5 分。

补全规模（`min_lines`）只用于难度分级，不作为及格门槛——一行写对的好代码应当满分。

### 存档

每次提交自动写入 `data/practice/progress.json`（已加入 .gitignore，属个人学习数据）。网页端展示已通关数、各难度进度、最近提交；命令行 `practice progress` 输出同样内容。

## 五、测试

新增 22 个测试，覆盖语义探针、数据集解析与指标、题库自洽（所有参考答案满分）、评分边界（空白 stub、不安全答案、死循环超时）、存档统计。全量 **64 个测试通过**。

## 六、后续可做

- 扩大数据集：加 token 后采集更多项目、更多 commit，做统计显著的结论
- 用 LLM 评审器跑同一数据集，对比确定性探针的增益
- 练习场加入“错题本”、题目自定义导入、难度自适应推荐
