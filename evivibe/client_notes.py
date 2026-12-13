"""Client-facing reading aid for EviVibe evaluation reports.

The evaluation report itself is written for engineers: English defect
titles, dimension keys, evidence ids and gate jargon.  This module adds a
*purely additive* explanation layer for reviewers who do not program.

Design rules (deliberate, do not relax):

* Nothing in the original report is rewritten, re-scored or removed.  This
  module never constructs a score and never edits a finding.  It only reads
  an ``EvaluationReport`` and produces supplementary prose.
* Every machine result gets three plain-language parts: what it says
  (explain), what it means in practice (impact) and what to do (action).
* All text is deterministic and rule based, so a report rendered twice is
  identical and the module works fully offline (no LLM, no network).
* Terminology is kept at everyday level; where a technical word is
  unavoidable it is followed by a short example.

``render_addendum_html`` returns a self-contained fragment (its own
``<style>`` block + ``<section>``) that can be appended *after* the original
report.  ``render_addendum_md`` returns the same content as Markdown.
"""

from __future__ import annotations

import html
import json
from typing import Dict, List, Optional, Sequence

_DIM_LABELS = {
    "functionality": "功能完备",
    "ux": "交互易用",
    "visual": "视觉表现",
    "reliability": "鲁棒性",
    "security": "安全",
    "maintainability": "可维护",
    "innovation": "创新性",
    "collaboration": "人机协作",
}

_GATE_LABELS = {
    "boot": "启动",
    "core_tasks": "核心任务",
    "security": "高危安全",
    "persistence": "数据持久化",
}

_SEV_LABEL = {"critical": "阻断", "major": "严重", "minor": "轻微"}

_EVIDENCE_KIND = {
    "metric": "体检数据（代码规模、重复度、注释比例等）",
    "static_scan": "静态检查（不运行程序、直接看代码里有没有常见风险写法）",
    "task_log": "操作记录（实际点过哪些按钮、结果成不成功）",
    "build_log": "启动记录（作品能不能打开）",
    "prompt_trace": "人机对话记录（人和 AI 来回沟通的过程）",
    "screenshot": "页面截图",
    "runtime_log": "程序运行日志（程序内部实际发生了什么）",
    "dom": "页面结构检查（元素有没有排好、图片有没有说明）",
    "review": "评审意见",
}

# ---------------------------------------------------------------------------
# Per-dimension plain-language dictionaries.  Each band has
# (explain, impact, action).  Bands: high >= 85, mid >= 60, low < 60.
# ---------------------------------------------------------------------------

_DIM_TEXT: Dict[str, Dict[str, tuple]] = {
    "functionality": {
        "high": ("作品该做的事情，常用的几个操作都实际跑通了，并且留下了可以核对的记录。",
                 "使用时不太会遇到「按了没反应」的情况。",
                 "保持现状即可；以后每次改动，再把这几个常用操作重新走一遍，确认没有弄坏。"),
        "mid": ("大部分常用操作能用，但有少数操作没有被验证到。",
                "个别按钮或流程可能没被检查过，用的时候需要多留意。",
                "把没验证到的那几个操作从头到尾实际做一遍并留下记录；同时把「这个作品到底要实现什么」写清楚。"),
        "low": ("有一部分最常用的操作，系统找不到「确实做过一遍」的记录，因此无法确认它们能不能用。",
                "就像买回一台机器，说明书说有五个按钮，但只有两个当场按过，剩下三个不知道按下去有没有反应。这不代表按钮一定坏了，但没人能保证它好用。",
                "请提交方把每个常用功能实际操作一遍并录屏或导出运行记录；并补齐一句清楚的功能说明（目前需求描述还是模板占位文字，评分时缺少对照标准）。"),
    },
    "ux": {
        "high": ("页面用起来顺手，提示清楚，出错时也能看懂该怎么做。",
                 "第一次用的人不容易卡住。",
                 "保持现状；可以再找一位没用过的人试一遍，看有没有看不懂的地方。"),
        "mid": ("基本能用，但有些地方提示不够清楚，或者步骤偏多。",
                "新用户可能要多试几次，或者在某个界面停下来想一下。",
                "给关键按钮补一句说明文字；把最常用的一步放在最显眼的位置；出错时用大白话告诉用户怎么补救。"),
        "low": ("操作路径不够清楚，用户容易迷路或误操作。",
                "就像去办事窗口，指示牌太少，得来回问人。",
                "请一位完全没用过的人按说明书走一遍，把他卡住的地方逐条记下来改掉；每个页面只放一个最主要的操作。"),
    },
    "visual": {
        "high": ("页面看起来完整、协调，不同屏幕尺寸下也没有明显跑版。",
                 "观感舒服，分享给别人时不容易「掉价」。",
                 "保持现状；换一台手机或换一个浏览器再看一眼即可。"),
        "mid": ("整体观感可以，但缺少可直接查看的页面画面，部分细节没法核对。",
                "评审时只能凭描述判断，容易和实际效果有出入。",
                "补几张关键页面的截图（首页、主要操作后的样子、手机上的样子），附在交付材料里。"),
        "low": ("没有留下页面画面，好不好看、排版有没有问题都无法判断。",
                "就像只看菜谱、没见过成品照片，无法评价摆盘。",
                "补交 3–5 张真实页面截图，包含电脑和手机两种尺寸。"),
    },
    "reliability": {
        "high": ("遇到空内容、连点两次、奇怪字符这类「不按常理出牌」的情况，作品也能稳稳处理。",
                 "用户手快或输错了，也不会冒出奇怪结果。",
                 "保持现状；把这些特殊情况的检查清单留着，以后改动后重跑一遍。"),
        "mid": ("大部分情况稳定，但有一两种特殊情况没有验证到。",
                "少数用户可能碰到重复记录、空白内容被保存之类的小麻烦。",
                "把「什么都不填直接提交」「连点两次提交」「输入特殊符号」各试一遍，确认结果；发现重复就加一个「提交中请稍候」的提示。"),
        "low": ("遇到异常输入时怎么处理，没有留下检查记录，无法确认。",
                "举个最常见的例子：手快连点两下「添加」，可能会生成两条一模一样的记录；或者什么都没填也能保存出一条空内容。",
                "按上面三个例子逐一实际操作并留下结果；让开发在提交按钮上加一个「点过一次就暂时变灰」的保护。"),
    },
    "security": {
        "high": ("没有发现明显会伤到用户资料的风险写法。",
                 "正常使用下，个人内容不太会被意外泄露。",
                 "保持现状；不要在页面里写死密码、密钥一类的内容。"),
        "mid": ("没扫到明显的风险写法，但这次检查只覆盖了常见模式。",
                 "常见风险基本排除，但不能等同于「做过完整安全体检」。",
                 "如果作品会收集或保存用户填写的内容，请额外确认这些内容存在哪里、谁能看到；不要在代码里放真实密码或密钥。"),
        "low": ("发现了需要立刻处理的安全相关写法。",
                "可能让不该看到的人看到用户填的内容，或者被人利用来冒充操作。",
                "先暂停对外使用，把这一条交给开发处理并复测；确认修好前不要收集真实用户信息。"),
    },
    "maintainability": {
        "high": ("代码写得整齐，说明齐全，别人接手也比较容易看懂。",
                 "以后要改需求、换人维护，成本比较低。",
                 "保持现状；每次大改动顺手更新一下说明文件。"),
        "mid": ("整体能看懂，但说明文字偏少，或者有一小部分内容重复写了好几遍。",
                "就像一本菜谱同一页把同一句话抄了三遍：改的时候容易漏改其中一处，改完出现前后不一致。",
                "给每个主要文件补两三句「这个文件是干什么的」；把明显重复的内容合并成一处；再加一份最简单的「怎么运行」说明。"),
        "low": ("缺少说明和自动检查，后续改动容易改错或改漏。",
                "换个人接手时，可能要花很多时间才敢动第一行。",
                "先补一份说明文件，写清这个作品做什么、怎么打开、怎么运行；再列一张「每次改完要点的几个按钮」清单。"),
    },
    "innovation": {
        "high": ("作品有自己独特的想法或呈现方式，不是照搬模板。",
                 "展示时容易让人记住。",
                 "把最特别的一两个点写进介绍材料，评审时重点演示。"),
        "mid": ("有自己的设计，但独特性不算突出。",
                 "能正常使用，展示时记忆点一般。",
                 "挑一个最能代表作品特点的地方做深一点，并在介绍里用一句话说清「和常见做法有什么不同」。"),
        "low": ("整体偏向常规做法，独特之处不明显。",
                "评审时不容易和其他作品区分开。",
                "想清楚一句「别人没有、我有」的话，并围绕它补一个可演示的功能或效果。"),
    },
    "collaboration": {
        "high": ("人和 AI 来回沟通、修改、确认的过程有完整记录。",
                 "能看出作品是怎么一步步做出来的，出问题也容易追溯。",
                 "保持记录习惯；把关键几次「为什么这么改」也顺手记一句。"),
        "mid": ("留下了部分沟通记录，但不够连贯。",
                "能大致看出过程，个别决定说不清来由。",
                "把每次让 AI 改什么、改完自己检查了什么，各留一条简短记录即可。"),
        "low": ("没有留下人与 AI 的对话过程，因此这一项无法评估。",
                "就像只交了成品、没交草稿：看不出哪些是人的判断、哪些是 AI 生成的，出了问题也不好查。",
                "把和 AI 的主要对话导出一份（挑关键的 5–10 轮就够），随作品一起提交；每次 AI 改完，自己记一句「我检查了什么」。"),
    },
}

_GATE_TEXT = {
    "boot": {
        "explain": "作品能不能正常打开、跑起来。",
        "pass_impact": "可以正常打开使用。",
        "fail_impact": "打不开会让功能相关的分数明显偏低，并标为需优先确认的风险。",
        "action": "先确认按照说明文件里的步骤能打开；把打开成功时的画面或日志留一份。",
    },
    "core_tasks": {
        "explain": "最常用的那几个操作，是不是真的做成功了。",
        "pass_impact": "主要操作都实测通过。",
        "fail_impact": "核心操作没通过会直接拉低功能维度分，并单列为需优先修复的风险；页面做得好也不会把这条问题抹掉。",
        "action": "把最常用的三到四个操作逐个做一遍，留下成功/失败的记录；失败的地方先修好再重新提交。",
    },
    "security": {
        "explain": "有没有明显会伤到用户资料的高风险问题。",
        "pass_impact": "没有发现需要单独提醒的高风险问题。",
        "fail_impact": "存在高风险问题，安全维度分会被明显扣低并单列提醒；对外使用前应先修好。",
        "action": "把报告中标注为安全相关的条目逐条处理并复测；确认前不要收集真实用户信息。",
    },
    "persistence": {
        "explain": "关掉页面再打开，之前填的内容还在不在。",
        "pass_impact": "内容能保存下来。",
        "fail_impact": "用户填的东西一刷新就没了，可靠性维度会被扣分并单列提醒。",
        "action": "实际做一次「填内容 → 关掉 → 重新打开」，确认内容还在，并留下记录。",
    },
}

# Ordered by priority: first matching pattern wins.
_FINDING_RULES: List[tuple] = [
    (("编译后的程序包", "未找到可评审源码"), {
        "plain": "这是一个编译后的程序包，没有源码可以逐行评审",
        "explain": "包里只有可执行文件、运行库和随包附带的示例与数据；"
                   "系统不会把示例作品里的问题算到这个作品头上。",
        "impact": "本次能核验的证据很少，分数按「未观测保守值」给出，"
                  "只能说明证据支持到什么程度，不能当作对程序质量的结论。",
        "example": "像只交来一台封装好的机器，没法看到里面每个零件是怎么装的。",
        "action": "要正式评测，请提交源码包；重新评测后系统会给出基于源码的证据与分数。",
    }),
    (("no dependency manifest", "依赖清单"), {
        "plain": "没写清楚这个程序依赖哪些外部组件",
        "explain": "源码里没有找到依赖清单（如 requirements.txt、package.json），"
                   "换一台机器部署时无法一键还原运行环境。",
        "impact": "程序和现在这台机器上能用，但别人拿去装环境时容易漏装组件、卡在启动阶段。",
        "example": "像给了菜谱却不写需要哪些调料，别人照着做第一步就卡住。",
        "action": "补一份依赖清单并写清安装步骤，在干净环境里按清单装一次验证。",
    }),
    (("乱码", "编码未识别", "mojibake", "替换符"), {
        "plain": "中文论文导进去，正文会变成看不懂的乱码",
        "explain": "系统没有只看说明书，而是把一段中文论文样本做成几种常见编码的真实字节，"
                   "再交给作品源码里那几处「把字节变成文字」的代码实际跑了一遍。"
                   "跑出来的是一串问号、方块和拼不起来的偏旁，"
                   "说明代码默认按一种编码硬解，既没先判断文件用的是哪种，也没有解错时的兜底。",
        "impact": "用户上传正常排版的中文论文后，正文可能变成看不懂的乱码，"
                   "后面的检索、问答、引用都会跟着出错；这是最影响实际使用的一类问题。",
        "example": "就像把一封用繁体写的信硬按简体字规则去读，字还在，意思全变了。",
        "action": "开发在读取文件/网络流时先做编码探测（或明确声明 charset），"
                   "对 GBK、UTF-8-BOM、双重编码各加一组中文样本用例；"
                   "PDF 中文抽取还要确认字符映射资源齐全。修完重新评测，"
                   "系统会把这段样本再跑一遍验证是否还出现乱码。",
    }),
    (("cmap", "字符映射资源"), {
        "plain": "中文 PDF 抽文字时少了必需的字符对照表",
        "explain": "作品要读取 PDF 里的中文正文，但源码里没有配置字符映射资源；"
                   "中文嵌入字体没有对照表就无法还原成文字。",
        "impact": "中文论文打开后可能显示正常，但复制、检索、提问用到的文字层是乱码。",
        "example": "像看得见字的外文说明书，却没有词典，只能照着形状猜。",
        "action": "补齐 PDF 字符映射资源并用一份中文 PDF 实际抽取一次，"
                   "把抽取出的中文原文和预期做逐字比对。",
    }),
    (("标准任务清单与作品类型不匹配", "改用运行实测探针"), {
        "plain": "这次没有拿不合适的任务清单硬扣分",
        "explain": "系统原来的标准任务清单是给「待办清单」类应用写的；"
                   "识别到这个作品不是那一类后，改用针对它自身功能的运行实测探针，"
                   "由实测结果给出证据。",
        "impact": "分数更能反映程序本身的真实表现，而不是作者有没有交齐说明材料。",
        "example": "换成按这个程序自己的功能去出题，而不是拿另一类应用的题目去套。",
        "action": "无需处理；这是评测方式的说明，可在报告的评测范围里看到具体试了哪些。",
    }),
    (("core task failed", "no recorded trace for this task"), {
        "plain": "某个常用操作没有留下「确实做过」的记录",
        "explain": "系统要求把最常用的操作实际跑一遍并留记录，用来证明这个功能真的能用。这一条表示没有找到对应记录。",
        "impact": "这不等于功能一定坏了，但等于「无法证明它好用」。评审时只能按未验证处理，功能得分因此被压低。",
        "example": "就像交作业时只交了成品、没交过程记录，老师无法确认是不是你自己做出来的。",
        "action": "把这个操作从头到尾做一遍并录屏或导出运行记录，随作品一起提交；同时确认作品说明里写清楚了它该做什么。",
    }),
    (("extension task failed", "mobile-viewport", "mobile width"), {
        "plain": "手机上的显示效果没有验证",
        "explain": "除了电脑，系统还会看窄屏幕（手机）下页面会不会挤成一团、按钮会不会点不到。这一次没有留下验证记录。",
        "impact": "用手机打开的人可能看不清或点不准，但电脑上使用不受影响。",
        "example": "同一张表格，在电脑上很整齐，在手机上可能要左右拖来拖去才能看全。",
        "action": "用手机（或浏览器的手机模式）打开一次，截一张图；如果内容被挤出屏幕，让开发把布局改成随屏幕宽度自动换行。",
    }),
    (("robustness tasks failed", "abnormal-input", "duplicate-submit",
      "empty-input", "illegal-chars", "empty data", "duplicate submits"), {
        "plain": "遇到「不按常理出牌」的输入时，没有留下验证记录",
        "explain": "系统会专门试几种容易出错的情况：什么都不填就提交、连点两次提交、输入特殊字符。这一条表示这些检查没有通过或没有记录。",
        "impact": "普通使用可能没问题，但用户手快或输错时，容易出现重复记录、空白内容被保存等小麻烦。",
        "example": "最典型的是手快连点两下「添加」，结果列表中出现两条一模一样的内容。",
        "action": "把这三种情况各试一遍并留下结果；让开发在提交按钮上加一个「点过一次就暂时变灰、处理完再恢复」的保护，并对空白内容给出一句提示。",
    }),
    (("no screenshots captured", "screenshot"), {
        "plain": "没有提交页面截图，观感无法核对",
        "explain": "视觉和排版好不好，需要看真实画面；这一条表示没有拿到截图。",
        "impact": "评审只能依据文字描述判断，容易和实际效果有出入；视觉相关的分数会偏低。",
        "example": "只看菜谱、没见过成品照片，很难评价摆盘好不好。",
        "action": "补 3–5 张截图：首页、主要操作完成后的样子、手机尺寸下的样子。",
    }),
    (("code duplication", "duplicated lines", "duplication"), {
        "plain": "代码里有一部分是重复写的",
        "explain": "同一段逻辑在多个地方抄了好几遍。系统量出重复比例后记为一条提示。",
        "impact": "以后要改一个规则，得同时改好几个地方；漏改一处就会出现前后不一致，属于「以后维护会更费劲」，不是现在不能用。",
        "example": "菜谱同一页把「加盐」写了三遍，改菜时只改了其中两处，味道就不对了。",
        "action": "让开发把明显重复的内容合并成一处；改动后把相关功能重新点一遍，确认没有改坏。",
    }),
    (("comment ratio", "documentation", "comment"), {
        "plain": "代码里几乎没有说明文字",
        "explain": "系统统计了「说明文字占代码的比例」，这里接近 0。",
        "impact": "现在能正常运行，不影响使用；但换人接手或过几个月回来改，会多花很多时间才敢动手。",
        "example": "像搬进一间没有贴标签的仓库，东西都在，但找起来全靠猜。",
        "action": "给每个主要文件开头补两三句「这个文件负责什么」；再写一份最简单的说明文件（做什么、怎么打开）。",
    }),
    (("no automated tests", "has_tests=no", "automated test"), {
        "plain": "没有附上自动检查清单",
        "explain": "作品里没有一份可以一键重跑的检查清单，用来确认改动后老功能没被弄坏。",
        "impact": "每次改动都只能靠人工一个个点，容易漏；短期不影响使用。",
        "example": "像每次出门都靠记忆检查门窗，而不是有一张贴在门口的清单。",
        "action": "先列一张人工清单（最常点的 5 个按钮、改完必须各点一次）；有条件再让开发把它做成一键自动检查。",
    }),
    (("prompt trajectory", "collaboration dimension cannot be assessed",
      "human-ai dialogue", "user prompts"), {
        "plain": "没有留下人与 AI 的对话过程",
        "explain": "系统要看人和 AI 是怎么一轮轮沟通、修改、确认的；没有记录就没法评估这一项。",
        "impact": "看不出哪些是人的判断、哪些是 AI 生成；将来出问题也不好追溯。人机协作这一项因此被扣分。",
        "example": "只交了成品、没交草稿，别人无法了解这个决定是怎么来的。",
        "action": "把和 AI 的关键对话导出一份（挑 5–10 轮即可），随作品提交；每次 AI 改完，自己记一句「我检查了什么」。",
    }),
    (("boot failed", "boot fail", "replay:boot", "build failed"), {
        "plain": "作品没能正常启动",
        "explain": "按记录尝试打开作品时失败了。",
        "impact": "打不开就没法验证后面的功能，功能维度会明显偏低，并单独标为需优先确认的风险；总分照常给出。",
        "example": "像拿到一个打不开的盒子，里面再好也看不到。",
        "action": "按说明文件重新安装依赖并启动一次；把成功画面或日志留下。若仍失败，把报错原文交给开发。",
    }),
    (("security", "injection", "secret", "credential", "pattern-based"), {
        "plain": "发现需要留意的安全相关写法",
        "explain": "系统在代码里查到了可能带来风险的模式，或安全相关的检查未通过。",
        "impact": "可能让不该看到的人看到用户填的内容；若被标为「高危」，安全维度会明显扣分并单列风险。",
        "example": "像把钥匙放在门垫下面，平时没事，被人发现就麻烦了。",
        "action": "把这一条交给开发确认并修好，修完重新评测；确认前不要收集真实用户信息，也不要在代码里写真实密码或密钥。",
    }),
    (("persist", "data persists", "reload"), {
        "plain": "刷新或重新打开后，内容能不能保住没有确认",
        "explain": "系统要求验证「关掉再回来，之前填的东西还在不在」。",
        "impact": "如果保不住，用户填的内容一刷新就消失，属于会明显影响使用的问题。",
        "example": "像填了半天的表单，接个电话回来页面一刷新全空了。",
        "action": "实际做一次「填内容 → 关掉 → 重新打开」，确认内容还在并留下记录。",
    }),
]

_FINDING_FALLBACK = {
    "plain": "有一条需要留意的地方",
    "explain": "系统在作品的材料里发现了一个需要核对的点，原文已完整保留在上方。",
    "impact": "可能影响使用体验或后续维护，具体程度请看上方的等级标注。",
    "example": "",
    "action": "把这一条的原文交给开发确认；确认影响范围后再安排修改，改完重新评测一次。",
}

_SEV_TEXT = {
    "critical": ("必须先解决", "这一条不处理，作品不应交付使用；它已在对应维度扣分里体现，并会单独标为风险。",
                 "优先安排，修好并复测通过后再对外展示或交付。"),
    "major": ("建议尽快处理", "会在部分使用情形下带来明显麻烦，虽然不一定导致完全不能用。",
              "排进本轮修改清单，改完重新评测一次。"),
    "minor": ("可以排期改进", "短期不影响正常使用，主要影响以后维护、展示效果或评审完整性。",
              "记录进待办，按节奏补上即可，不必卡住交付。"),
}


def background_from_work(work_dir: str) -> str:
    """Read a plain-language project background from the submitted folder.

    Never invents facts: it only reports the title, the requirement field and
    the opening lines of the README shipped with the work.  If none of those
    exist it returns "" so ``build_notes`` falls back to its neutral text.
    """
    import os
    import re

    title, requirement = "", ""
    wj = os.path.join(work_dir, "work.json")
    if os.path.isfile(wj):
        try:
            with open(wj, "r", encoding="utf-8") as fh:
                d = json.load(fh)
            title = str(d.get("title", "") or "").strip()
            requirement = str(d.get("requirement", "") or "").strip()
        except (OSError, ValueError):
            pass
    if "请补充" in requirement or "请填写" in requirement:
        requirement = ""

    readme_lines: List[str] = []
    for name in ("README.md", "readme.md", "README.txt", "README"):
        rp = os.path.join(work_dir, name)
        if not os.path.isfile(rp):
            continue
        try:
            with open(rp, "r", encoding="utf-8", errors="ignore") as fh:
                raw = fh.read(6000)
        except OSError:
            break
        for ln in raw.splitlines():
            s = ln.strip()
            if not s or s.startswith(("#", "!", "<", "```", "---", "|")):
                continue
            if s.startswith(("http", "*", "-", ">", "[")):
                continue
            if "http://" in s or "https://" in s:
                continue
            if any(w in s for w in ("如何编辑", "如何开发", "前提条件",
                                    "克隆", "安装", "使用本地", "开始通过",
                                    "多种方式", "修改和参与", "<YOUR")):
                continue
            if re.match(r"^(git|npm|npx|pnpm|yarn|bun|cd|cp|mv|curl|wget)\b",
                        s, re.I):
                continue
            s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
            s = re.sub(r"[*_`>]", "", s).strip()
            if len(s) < 8:
                continue
            readme_lines.append(s)
            if len(readme_lines) >= 1:
                break
        break

    bits = []
    if title:
        bits.append(f"作品名称：{title}。")
    if requirement:
        bits.append(f"提交方填写的需求是：{requirement}")
    if readme_lines:
        desc = " ".join(readme_lines)
        if desc[-1] not in "。！？.!?":
            desc += "。"
        bits.append("随作品附带的说明里提到：" + desc)
    if not bits:
        return ""
    return "".join(bits)


def _get(obj, key, default=""):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _text(obj, key) -> str:
    return str(_get(obj, key, "") or "")


def _band(v: float) -> str:
    return "high" if v >= 85 else "mid" if v >= 60 else "low"


def _esc(s: str) -> str:
    return html.escape(str(s), quote=True)


def _match_finding(title: str, detail: str) -> dict:
    blob = (title + " " + detail).lower()
    for keys, rule in _FINDING_RULES:
        if any(k in blob for k in keys):
            return dict(rule)
    return dict(_FINDING_FALLBACK)


def _scope(report) -> dict:
    """Describe what was and was not checked, in plain words."""
    ev = list(report.evidence or [])
    kinds = {str(_get(e, "kind", "")) for e in ev}
    # Only real operation records, screenshots or *completed* probes count as
    # runtime evidence.  A skipped probe (no sources, no Node) proves nothing
    # and must not make a compiled archive look "actually exercised".
    probes = [e for e in ev if str(_get(e, "kind", "")) == "runtime_probe"]
    real_probe = [e for e in probes
                  if str(_get(e, "payload", {}).get("status", "")) != "skipped"
                  and str(_get(e, "payload", {}).get("probe", "")) not in
                  ("app_profile", "task_suite_fit", "work_fingerprint")
                  and "skipped" not in _text(e, "summary").lower()]
    has_run = bool(kinds & {"task_log", "screenshot", "runtime_log"}) or bool(real_probe)
    has_probe = bool(real_probe)
    probe_rows = [_text(e, "summary") for e in ev
                  if str(_get(e, "kind", "")) == "runtime_probe"]
    probes = [e for e in ev if str(_get(e, "kind", "")) == "runtime_probe"]
    replay_n = sum(1 for e in probes
                   if str(_get(e, "payload", {}).get("probe", "")) == "encoding_replay"
                   or "encoding replay" in _text(e, "summary").lower())
    boot_failed = any(
        str(_get(e, "kind", "")) == "build_log"
        and "failed" in _text(e, "summary").lower()
        for e in ev)
    # In probe-only mode the ReplayRunner emits an empty "boot FAILED" stub
    # just because runtime_trace.json is missing.  That is a harness artifact,
    # not a failed launch, so it must not become a user-facing claim.
    if has_probe and not (kinds & {"task_log", "screenshot", "runtime_log"}):
        boot_failed = any(
            str(_get(e, "kind", "")) == "build_log"
            and "failed" in _text(e, "summary").lower()
            and str(_get(e, "source", "")) != "replay:boot"
            for e in ev)
    prompt_rows = [_text(e, "summary") for e in ev
                   if str(_get(e, "kind", "")) == "prompt_trace"]
    has_prompt = any(s and "0 user prompts" not in s for s in prompt_rows)
    static_only = not has_run
    if static_only:
        mode = "静态体检（只看材料、没有实际操作记录）"
        covered = ("代码本身：规模、重复比例、说明文字、常见风险写法；"
                   "以及提交时附带的说明与过程材料。")
        missing = ("没有「按钮点了有没有反应」「手机上好不好看」这类实际操作记录，"
                   "因此无法验证；报告中多处「no recorded trace / 未留下记录」"
                   "都是这个意思，并不等于功能已经坏了。")
        caution = ("本次是静态体检，分数仅供参考；正式结论需要补交运行记录后重新评测。")
        if boot_failed:
            covered += " 另外，提交材料里有一条打开记录显示那一次没能成功打开。"
            missing += (" 这条记录只说明那一次没打开成功，不代表作品一定打不开，"
                        "但需要有成功打开的记录才能确认。")
    elif has_probe and not (kinds & {"task_log", "screenshot", "runtime_log"}):
        mode = "运行实测（源码级探针，不依赖说明书或截图）"
        covered = ("系统自己把程序的关键路径试了一遍：识别作品类型与声明的功能，"
                   "把中文论文样本做成 GBK、UTF-8、带 BOM、双重编码的真实字节，"
                   "交给源码里的解码逻辑实际重放（共 %d 次重放），"
                   "并核对了中文 PDF 抽取、导出、存储等能力的实现情况；"
                   "此外照常做了代码规模、重复比例与安全写法检查。" % replay_n)
        missing = ("源码级探针不等于真人点鼠标：真实浏览器交互、长期使用的稳定性、"
                   "多浏览器兼容与性能表现仍未覆盖；"
                   "标准任务清单与作品类型不匹配时，按作品自身功能实测。")
        caution = ("结论来自本次实际重放得到的证据，可在证据链里看到样本字节与输出；"
                   "改动之后需要重新评测。")
    else:
        mode = "完整评测（有实际操作记录）"
        covered = ("代码本身、启动情况、常用操作的实际运行结果、页面画面、"
                   "以及提交的过程材料。")
        if has_probe:
            covered += " 另外还有源码级运行实测探针（编码重放、能力核对）。"
        missing = "未覆盖的部分：真实用户长期使用、多浏览器兼容、压力与性能表现。"
        caution = "结论适用于本次提交的版本；改动之后需要重新评测。"
    if not has_prompt:
        missing += " 另外未收到人与 AI 的对话过程（记录显示 0 轮对话），人机协作一项无法评估。"
    return {
        "mode": mode,
        "covered": covered,
        "missing": missing,
        "caution": caution,
        "static_only": static_only,
        "probe_mode": has_probe,
        "boot_failed": boot_failed,
        "n_evidence": len(ev),
        "dimensions": len(_DIM_LABELS),
    }


def _overall(report) -> dict:
    score = float(_get(report, "weighted_score", 0) or 0)
    status = str(_get(report, "status", "") or "")
    if status == "gated":
        explain = "这份报告由早期评分口径生成，重新评测一次即可得到当前口径的结果。"
        impact = "报告中的结论按当时的口径给出。"
        action = "重新评测这份作品。"
        status_explain = "早期评分报告。"
    elif status == "flagged":
        exps = list(_get(report, "gate_explanation", []) or [])
        names = "、".join(str(e.get("label", "")) for e in exps) or "风险检查项"
        whats = "；".join(str(e.get("what", "")) for e in exps)
        fixes = "；".join(str(e.get("fix", "")) for e in exps)
        explain = (f"综合得分 {score:.1f} 分（满分 100）；另有「{names}」"
                   "这类需要优先处理的风险。")
        impact = f"分数按各维度证据算出；需要关注的是：{whats or '详见风险检查项'}。"
        action = fixes or "先看下方「风险检查项」，把标注的问题修好再重新评测。"
        status_explain = "有需优先处理的风险项。"
    elif status == "error":
        explain = "这次评测过程本身出了异常，没能正常算出结果。"
        impact = "当前分数不能作为结论使用。"
        action = "检查提交的材料是否完整，然后重新评测一次。"
        status_explain = "评测异常：结果不可用。"
    elif score >= 85:
        explain = f"综合得分 {score:.1f} 分（满分 100），属于表现较好的一档。"
        impact = "整体可用，剩下的问题多为改进项，不影响正常使用。"
        action = "按下方「轻微」类建议排期优化即可；改动后重新评测。"
        status_explain = "通过评测，没有需单独提醒的风险项。"
    elif score >= 70:
        explain = f"综合得分 {score:.1f} 分（满分 100），属于中等偏上。"
        has_probe = any(str(_get(e, "kind", "")) == "runtime_probe"
                        for e in (report.evidence or []))
        if has_probe:
            impact = ("主体可用；这次分数主要来自系统实际重放程序后发现的客观问题"
                      "（例如中文编码乱码）。")
            action = "优先处理缺陷清单里实测复现出的条目，修完重新评测，系统会再跑一次同一组样本验证。"
        else:
            impact = "主体能用，但有若干地方缺少验证记录或说明材料，因此分数被压低。"
            action = "优先补齐「没有留下记录」的几项（见缺陷清单），再重新评测，通常分数会明显回升。"
        status_explain = "通过评测，没有需单独提醒的风险项。"
    elif score >= 60:
        explain = f"综合得分 {score:.1f} 分（满分 100），刚过及格线。"
        impact = "能用，但存在需要尽快处理的短板。"
        action = "先处理「阻断 / 严重」级别的条目，改完重新评测。"
        status_explain = "通过评测，没有需单独提醒的风险项。"
    else:
        explain = f"综合得分 {score:.1f} 分（满分 100），偏低。"
        impact = "有较明显的短板，直接交付风险较高。"
        action = "按「主要发现」逐条补齐材料并修复，再重新评测。"
        status_explain = "未通过：需要较大幅度补正。"
    cov = float(_get(report, "coverage", 0) or 0)
    if status == "accepted" and 0 < cov < 0.5:
        impact += (f" 注意：本次只有 {cov * 100:.0f}% 的评分权重有实际证据，"
                   "其余维度没有证据、不单独给分，总分按保守先验收缩，"
                   "因此这个分数可信度有限；补上真实运行记录后重新评测会更准确。")
    return {
        # Keep 4 decimals: rounding to 2 first would turn 76.0515 into
        # 76.05, which formats as "76.0" and contradicts the report's "76.1".
        "score": round(score, 4),
        "status": status,
        "status_explain": status_explain,
        "explain": explain,
        "impact": impact,
        "action": action,
        "note": "分数按有证据的维度加权，再按证据覆盖率向保守先验收缩；"
                "没有证据的维度不单独给分。它衡量的是「现有证据能支持到什么程度」"
                "，不是对全部方面的完整打分。",
        "coverage": round(float(_get(report, "coverage", 0) or 0), 4),
        "observed_score": round(float(_get(report, "observed_score", 0) or 0), 2),
        "raw_weighted_score": round(float(_get(report, "raw_weighted_score", 0) or 0), 2),
        "sample_kind": str(_get(report, "sample_kind", "submitted") or ""),
    }


def build_notes(report, background: str = "", scope_note: str = "") -> dict:
    """Build the full plain-language supplement for one report.

    ``background`` optionally supplies a project description supplied by the
    submitter; when empty a neutral, non-speculative description is used.
    """
    dims = []
    for key, label in _DIM_LABELS.items():
        ds = (_get(report, "dimension_scores", {}) or {}).get(key)
        v = float(_get(ds, "score", 0) or 0) if ds else 0.0
        covered = bool(ds) and str(
            _get(ds, "score_kind", "measured")) != "baseline"
        if covered:
            explain, impact, action = _DIM_TEXT[key][_band(v)]
            dims.append({"key": key, "label": label, "score": round(v, 1),
                        "score_text": f"{v:.1f} 分", "band": _band(v),
                        "covered": True, "explain": explain,
                        "impact": impact, "action": action})
        else:
            # No evidence means no verdict.  Using the high-band text here
            # would praise a dimension that was never observed.
            dims.append({"key": key, "label": label, "score": None,
                        "score_text": "未覆盖", "band": "uncovered",
                        "covered": False,
                        "explain": "本次没有拿到能评价这一方面的证据，因此不给分，也不下结论。",
                        "impact": "这一方面好不好目前无法判断；总分里它按保守先验处理，不代表已经测过。",
                        "action": "补齐这一方面的运行记录、截图或源码后重新评测，才能给出分数。"})

    gates = []
    exp_by_gate = {str(e.get("gate", "")): e
                   for e in (_get(report, "gate_explanation", []) or [])}
    for g in (report.gates or []):
        name = str(_get(g, "name", ""))
        ge = exp_by_gate.get(name, {})
        passed = bool(_get(g, "passed", False))
        t = _GATE_TEXT.get(name, {
            "explain": "一项必须满足的基本要求。",
            "pass_impact": "这一项通过。",
            "fail_impact": "这一项未通过，会扣低对应维度分并单列为风险项。",
            "action": "按报告中对应条目补齐材料并重新评测。",
        })
        reason = _text(g, "reason")
        unobserved = passed and "未观测" in reason
        gates.append({
            "name": name,
            "label": _GATE_LABELS.get(name, name),
            "passed": passed,
            "reason": reason,
            "explain": t["explain"],
            "impact": ("这一次没有拿到能核验的运行记录，按「未观测」处理："
                       "不拦，也不当成好评。" if unobserved
                       else (t["pass_impact"] if passed else t["fail_impact"])),
            "action": ("想让这一项给出确定结论，补一份真实运行记录后重新评测即可。"
                       if unobserved
                       else ("保持现状即可。" if passed
                             else str(ge.get("fix") or t["action"]))),
            "what": str(ge.get("what", "")),
            "raw_score": str(ge.get("raw_score", "")),
        })

    findings = []
    for f in (report.findings or []):
        title, detail = _text(f, "title"), _text(f, "detail")
        sev = str(_get(f, "severity", "") or "")
        rule = _match_finding(title, detail)
        s_explain, s_impact, s_action = _SEV_TEXT.get(
            sev, _SEV_TEXT["minor"])
        findings.append({
            "id": _text(f, "id"),
            "severity": sev,
            "severity_label": _SEV_LABEL.get(sev, sev),
            "dimension": str(_get(f, "dimension", "") or ""),
            "dimension_label": _DIM_LABELS.get(str(_get(f, "dimension", "")), ""),
            "title": title,
            "detail": detail,
            "plain": rule["plain"],
            "explain": rule["explain"],
            "impact": rule["impact"],
            "example": rule.get("example", ""),
            "action": rule["action"],
            "level": s_explain,
            "level_impact": s_impact,
            "level_action": s_action,
        })

    counts = {k: sum(1 for f in findings if f["severity"] == k)
              for k in ("critical", "major", "minor")}
    scope = _scope(report)
    overall = _overall(report)

    # Main findings: derived only from THIS report's own findings.  A
    # canned story about another work's Chinese-paper import must never be
    # told about the work currently under review.
    probe_mode = bool(scope.get("probe_mode"))
    key_issues = [f["plain"] for f in findings
                  if f["severity"] in ("critical", "major")]
    has_encoding = any("乱码" in f["title"] or "编码未识别" in f["title"]
                       for f in findings)
    main = []
    if probe_mode:
        main.append("这次系统自己把程序的关键路径试了一遍："
                    + (("实测复现出：" + "；".join(key_issues[:2]) + "。")
                       if key_issues else "编码重放与能力核对没有发现可复现的问题。"))
    if scope["static_only"]:
        main.append("这次没有拿到可核验的运行或重放证据，多条问题写的是「没有留下记录」，"
                    "表示这些操作还没被验证；补齐源码或运行记录最有效。")
    if scope["boot_failed"]:
        main.append("提交材料里有一条「打开记录」显示那一次没能成功打开；"
                    "这不代表作品一定打不开，但需要补一次成功打开的记录才能确认。")
    if counts["critical"]:
        low_dims = [d for d in dims if d["band"] == "low"]
        if low_dims:
            main.append("「" + low_dims[0]["label"] + "」得分最低（"
                        + f'{low_dims[0]["score"]:.1f}' + " 分），是拉低总分的主要原因："
                        + low_dims[0]["explain"])
    if any(f["severity"] == "major" for f in findings):
        majors = [f["plain"] for f in findings if f["severity"] == "major"]
        main.append("有 " + str(counts["major"]) + " 条「严重」级问题：" +
                    "；".join(majors[:2]) + "。")
    if not any(f["severity"] in ("critical", "major") for f in findings):
        main.append("没有「阻断 / 严重」级问题，剩余条目都属于可以排期改进的提示。")
    if probe_mode:
        main.append("分数主要来自实际重放得到的证据；"
                    "修好实测复现的问题后重新评测即可。")
    else:
        main.append("分数是「证据充分程度」的反映：补上可被核验的源码与运行记录，"
                    "同样的作品通常能拿到更接近真实水平的分数。")

    impact_lines = []
    if scope["static_only"]:
        impact_lines.append("对评审的影响：目前无法替作品担保「按钮真的能用」，"
                            "因此功能相关分数偏低，结论只能作为参考。")
    if counts["critical"]:
        impact_lines.append("对交付的影响：存在 " + str(counts["critical"])
                            + " 条「阻断」级条目，已在对应维度扣分，需要优先处理。")
    if has_encoding:
        impact_lines.append("对使用者的实际影响：实测证据显示内容导入后可能出现乱码，"
                            "正文相关的检索、问答与引用会跟着出错；其余普通操作大多不受影响。")
    else:
        impact_lines.append("对使用者的实际影响：本次证据里没有出现影响主要操作的"
                            "实测缺陷；剩余条目多为维护与评审完整性方面的改进项。")
    impact_lines.append("对后续维护的影响：见下方逐条解释，按等级排期处理即可；"
                        "没有证据支持的推测不会写进结论。")

    if overall["status"] == "gated":
        conclusion = "这份报告由早期评分口径生成；重新评测一次即可得到当前口径的结果。"
    elif overall["status"] == "flagged":
        conclusion = ("分数已按各维度证据算出，另有需优先处理的风险项"
                      + ("：" + "；".join(key_issues[:2]) if key_issues else "")
                      + "；修好后复测即可。")
    elif scope["static_only"]:
        conclusion = ("本次为静态体检，分数按未观测的保守口径给出；它只说明"
                       "「现有证据支持到什么程度」，不代表功能已全部验证。"
                       "补齐源码或运行记录后重新评测，再据此做正式结论。")
    elif probe_mode and (counts["critical"] or counts["major"]):
        conclusion = ("主体可用，但实测复现出会影响真实使用的问题"
                      + ("：" + "；".join(key_issues[:2]) if key_issues else "")
                      + "；建议先修好这几条并复测，同一组样本会再跑一遍验证。")
    elif counts["critical"] or counts["major"]:
        conclusion = ("可以使用，但建议先把「阻断 / 严重」级条目处理完并复测；"
                      "其余「轻微」条目排期改进即可。")
    else:
        conclusion = ("整体可用，没有阻断性或严重问题；"
                      "按「轻微」条目的建议逐步完善即可。")

    bg = background.strip() or (
        "提交方没有填写作品说明，系统的需求栏目前还是模板占位文字。"
        "因此本次只能依据代码材料和提交的运行记录来判断，"
        "无法对照「原本想做什么」来核对功能是否做齐。")
    return {
        "work_id": str(_get(report, "work_id", "") or ""),
        "title": str((_get(report, "config", {}) or {}).get(
            "title", _get(report, "work_id", ""))),
        "background": bg,
        "scope": scope,
        "scope_note": scope_note.strip(),
        "overall": overall,
        "dimensions": dims,
        "gates": gates,
        "findings": findings,
        "counts": counts,
        "severity_legend": [
            {"label": "阻断", "meaning": "必须先解决，否则不应交付使用",
             "count": counts["critical"]},
            {"label": "严重", "meaning": "建议尽快处理，会影响部分使用情形",
             "count": counts["major"]},
            {"label": "轻微", "meaning": "可以排期改进，短期不影响使用",
             "count": counts["minor"]},
        ],
        "evidence": {
            "n": scope["n_evidence"],
            "explain": "上方「证据池」就是这次打分用到的全部材料，每一行是一份材料的编号、来源和摘要。",
            "impact": "材料越齐，能确认的事情越多；缺哪一类，对应的方面就只能按「未验证」处理。",
            "action": "对照下方类型表补齐缺少的材料类型，然后重新评测。编号（如 ev-…）只是材料档案号，用来核对，不需要理解。",
            "kinds": [
                {"kind": k, "plain": v,
                 "present": any(str(_get(e, "kind", "")) == k
                                for e in (report.evidence or []))}
                for k, v in _EVIDENCE_KIND.items()
            ],
        },
        "main_findings": main,
        "impact_summary": impact_lines,
        "conclusion": conclusion,
        "dispute_tip": ("如果作品方认为某一条结论与事实不符，可以在评测台里对该条"
                        "「提出质疑」并附上说明或反证。质疑会被记录并与原始证据一起保留，"
                        "系统不会因此自动改分，需由评审人员复核后确认。"),
    }


# ---------------------------------------------------------------------------
# HTML rendering (additive fragment only)
# ---------------------------------------------------------------------------

_CV_CSS = """
<style>
.cv{margin-top:44px;padding-top:26px;border-top:2px dashed var(--bd)}
.cv *{box-sizing:border-box}
.cv-h{font-size:19px;font-weight:600;letter-spacing:-.02em;margin:0 0 6px}
.cv-lead{color:var(--mut);font-size:12.5px;line-height:1.7;margin:0 0 22px}
.cv-sec{margin:26px 0 0}
.cv-t{font-size:14px;font-weight:600;margin:0 0 10px;display:flex;align-items:center;gap:8px}
.cv-n{display:inline-block;min-width:20px;height:20px;line-height:20px;text-align:center;border-radius:6px;background:var(--brand);color:#fff;font-size:11px;font-weight:600}
.cv-p{font-size:13px;line-height:1.8;margin:0 0 10px}
.cv-card{border:1px solid var(--bd);border-radius:14px;padding:16px 18px;background:var(--soft);margin:0 0 10px}
.cv-row{display:flex;gap:12px;flex-wrap:wrap;align-items:baseline;margin-bottom:8px}
.cv-name{font-weight:600;font-size:13.5px;min-width:82px}
.cv-score{font-size:13px;font-weight:600;font-variant-numeric:tabular-nums}
.cv-tag{font-size:11px;color:var(--mut);border:1px solid var(--bd);border-radius:980px;padding:2px 9px;background:var(--bg)}
.cv-l{font-size:12.5px;line-height:1.75;margin:5px 0;display:flex;gap:8px}
.cv-k{flex:0 0 62px;color:var(--mut);font-size:11.5px;padding-top:1px}
.cv-v{flex:1;min-width:180px}
.cv-eg{font-size:12px;line-height:1.7;color:var(--mut);background:var(--bg);border-left:3px solid var(--brand);border-radius:0 8px 8px 0;padding:8px 12px;margin:6px 0}
.cv-raw{font-family:ui-monospace,Consolas,monospace;font-size:11.5px;color:var(--mut);background:var(--bg);border:1px solid var(--bd);border-radius:8px;padding:8px 10px;margin:0 0 8px;word-break:break-word}
.cv-bad{color:var(--bad);font-weight:600}
.cv-ok{color:var(--ok);font-weight:600}
.cv-warn{color:var(--warn);font-weight:600}
.cv-table{width:100%;border-collapse:collapse;font-size:12.5px}
.cv-table td,.cv-table th{padding:9px 10px;border-bottom:1px solid var(--bd);text-align:left;vertical-align:top}
.cv-table th{color:var(--mut);font-weight:500;font-size:11.5px}
.cv-ul{margin:0;padding-left:18px;font-size:13px;line-height:1.85}
.cv-ul li{margin:4px 0}
.cv-note{font-size:12px;color:var(--mut);line-height:1.7;background:var(--bg);border-radius:10px;padding:12px 14px;margin-top:14px}
@media(max-width:640px){.cv-name{min-width:100%}.cv-k{flex-basis:100%}.cv-l{display:block}}
</style>
"""


def _kv(k: str, v: str) -> str:
    return f'<div class="cv-l"><div class="cv-k">{_esc(k)}</div>' \
           f'<div class="cv-v">{v}</div></div>'


def _card(name: str, score: str, tag: str, explain: str,
          impact: str, action: str, example: str = "",
          raw: str = "", extra: str = "") -> str:
    p = [f'<div class="cv-card">',
         f'<div class="cv-row"><span class="cv-name">{_esc(name)}</span>',
         (f'<span class="cv-score">{_esc(score)}</span>' if score else ''),
         (f'<span class="cv-tag">{_esc(tag)}</span>' if tag else ''),
         '</div>']
    if raw:
        p.append(f'<div class="cv-raw">原文：{_esc(raw)}</div>')
    p.append(_kv("这是说", _esc(explain)))
    if impact:
        p.append(_kv("实际影响", _esc(impact)))
    if example:
        p.append(f'<div class="cv-eg">举例：{_esc(example)}</div>')
    p.append(_kv("建议", _esc(action)))
    if extra:
        p.append(extra)
    p.append('</div>')
    return "".join(p)


def render_addendum_html(notes: dict) -> str:
    """Return a self-contained fragment to append after the original report."""
    p = [_CV_CSS, '<section class="cv" id="client-notes">',
         '<h2 class="cv-h">给非技术评审人员的补充说明</h2>',
         '<p class="cv-lead">本页上半部分是系统自动生成的原始评测结果，'
         '分数、问题列表和结论均<b>原样保留、未作任何改动</b>。'
         '以下内容只是把上面的结果用大白话再讲一遍，并说明会造成什么影响、'
         '下一步具体该做什么。看不懂英文或编号时，直接看这里即可。</p>']

    # 1 background
    p.append('<div class="cv-sec"><div class="cv-t">'
             '<span class="cv-n">1</span>项目背景</div>'
             f'<div class="cv-p">{_esc(notes["background"])}</div>')
    if notes["scope_note"]:
        p.append(f'<div class="cv-p">{_esc(notes["scope_note"])}</div>')
    p.append('</div>')

    # 2 scope
    s = notes["scope"]
    p.append('<div class="cv-sec"><div class="cv-t">'
             '<span class="cv-n">2</span>评测范围</div><div class="cv-card">')
    p.append(_kv("评测方式", _esc(s["mode"])))
    p.append(_kv("看了什么", _esc(s["covered"])))
    p.append(_kv("没看什么", _esc(s["missing"])))
    p.append(_kv("请注意", _esc(s["caution"])))
    p.append('</div></div>')

    # 3 overall
    o = notes["overall"]
    p.append('<div class="cv-sec"><div class="cv-t">'
             '<span class="cv-n">3</span>总分与状态怎么理解</div>')
    p.append(_card("加权总分", f'{o["score"]:.1f} / 100',
                   o["status_explain"].split("：")[0],
                   o["explain"], o["impact"], o["action"]))
    p.append(f'<div class="cv-note">{_esc(o["status_explain"])} '
             f'{_esc(o["note"])}</div></div>')

    # 4 dimensions
    p.append('<div class="cv-sec"><div class="cv-t">'
             '<span class="cv-n">4</span>八个方面逐项说明</div>')
    p.append('<p class="cv-lead" style="margin-bottom:12px">'
             '上半部分的雷达图和得分表，说的就是下面这八件事。'
             '有证据的维度才给分；标为「未覆盖」的维度不下结论。</p>')
    for d in notes["dimensions"]:
        p.append(_card(d["label"], d["score_text"],
                        {"high": "表现较好", "mid": "尚有不足",
                         "low": "需要优先处理",
                         "uncovered": "没有证据"}[d["band"]],
                        d["explain"], d["impact"], d["action"]))
    p.append('</div>')

    # 5 gates
    p.append('<div class="cv-sec"><div class="cv-t">'
             '<span class="cv-n">5</span>风险检查项</div>')
    p.append('<p class="cv-lead" style="margin-bottom:12px">'
             '这几项是需要优先确认的风险检查：任何一条不满足，都会在对应维度里'
             '扣分并单独标出。本次结果如下。</p>')
    for g in notes["gates"]:
        mark = "✓ 通过" if g["passed"] else "✗ 未通过"
        detail = f'{mark} — {g["impact"]}'
        if g.get("what") and not g["passed"]:
            detail += (f'<br>需要关注的是：{_esc(g["what"])}'
                       f'（旧口径对照分 {_esc(g["raw_score"])} 分）')
        p.append(_card(g["label"], "", "", g["explain"], detail, g["action"]))
    p.append('</div>')

    # 6 findings
    p.append('<div class="cv-sec"><div class="cv-t">'
             '<span class="cv-n">6</span>问题等级与逐条白话解释</div>')
    p.append('<p class="cv-lead" style="margin-bottom:12px">'
             '上半部分「缺陷清单」的每一条，下面都按<b>原顺序、原等级、原内容</b>'
             '再解释一次。灰色小字是系统原文，一字未改；后面才是补充说明。</p>')
    p.append('<div class="cv-card"><div class="cv-t" style="font-size:13px">'
             '问题等级</div><table class="cv-table"><thead><tr>'
             '<th>等级</th><th>什么意思</th><th>本次条数</th></tr></thead><tbody>')
    for x in notes["severity_legend"]:
        p.append(f'<tr><td><b>{_esc(x["label"])}</b></td>'
                 f'<td>{_esc(x["meaning"])}</td><td>{x["count"]}</td></tr>')
    p.append('</tbody></table></div>')
    for i, f in enumerate(notes["findings"], 1):
        head = f'第 {i} 条 · {f["severity_label"]}'
        raw = f["title"] + ((" — " + f["detail"]) if f["detail"] else "")
        extra = (f'<div class="cv-l"><div class="cv-k">处理优先级</div>'
                 f'<div class="cv-v">{_esc(f["level"])} — '
                 f'{_esc(f["level_impact"])} {_esc(f["level_action"])}</div></div>')
        p.append(_card(head, "", f["plain"], f["explain"], f["impact"],
                       f["action"], f["example"], raw, extra))
    p.append('</div>')

    # 7 main findings + impact + conclusion
    p.append('<div class="cv-sec"><div class="cv-t">'
             '<span class="cv-n">7</span>主要发现、影响说明与结论</div>')
    p.append('<div class="cv-card"><div class="cv-t" style="font-size:13px">'
             '主要发现</div><ul class="cv-ul">')
    for x in notes["main_findings"]:
        p.append(f'<li>{_esc(x)}</li>')
    p.append('</ul></div>')
    p.append('<div class="cv-card"><div class="cv-t" style="font-size:13px">'
             '影响说明</div><ul class="cv-ul">')
    for x in notes["impact_summary"]:
        p.append(f'<li>{_esc(x)}</li>')
    p.append('</ul></div>')
    p.append('<div class="cv-card" style="border-color:var(--brand)">'
             '<div class="cv-t" style="font-size:13px">结论</div>'
             f'<div class="cv-p" style="margin:0">{_esc(notes["conclusion"])}</div>'
             '</div>')
    p.append('</div>')

    # 8 evidence + dispute
    ev = notes["evidence"]
    p.append('<div class="cv-sec"><div class="cv-t">'
             '<span class="cv-n">8</span>证据池怎么看、有异议怎么办</div>')
    p.append('<div class="cv-card">')
    p.append(_kv("这是说", _esc(ev["explain"])))
    p.append(_kv("实际影响", _esc(ev["impact"])))
    p.append(_kv("建议", _esc(ev["action"])))
    p.append('</div><table class="cv-table"><thead><tr>'
             '<th>材料类型</th><th>通俗说法</th><th>本次是否收到</th>'
             '</tr></thead><tbody>')
    for k in ev["kinds"]:
        mark = ('<span class="cv-ok">已收到</span>' if k["present"]
                else '<span class="cv-warn">未收到</span>')
        p.append(f'<tr><td class="mono">{_esc(k["kind"])}</td>'
                 f'<td>{_esc(k["plain"])}</td><td>{mark}</td></tr>')
    p.append('</tbody></table>')
    p.append(f'<div class="cv-note">{_esc(notes["dispute_tip"])}</div>')
    p.append('</div>')
    p.append('</section>')
    return "".join(p)


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------

def render_addendum_md(notes: dict) -> str:
    L: List[str] = []
    A = L.append
    A('\n\n---\n\n## 给非技术评审人员的补充说明\n')
    A('> 上半部分是系统自动生成的原始评测结果，分数、问题列表和结论均'
      '**原样保留、未作任何改动**。以下内容只是把结果用大白话再讲一遍，'
      '说明会造成什么影响、下一步具体该做什么。\n')
    A('### 1. 项目背景\n')
    A(notes["background"] + "\n")
    if notes["scope_note"]:
        A("\n" + notes["scope_note"] + "\n")
    s = notes["scope"]
    A('\n### 2. 评测范围\n')
    A(f'- **评测方式**：{s["mode"]}\n'
      f'- **看了什么**：{s["covered"]}\n'
      f'- **没看什么**：{s["missing"]}\n'
      f'- **请注意**：{s["caution"]}\n')
    o = notes["overall"]
    A('\n### 3. 总分与状态怎么理解\n')
    A(f'- **加权总分 {o["score"]:.1f} / 100**：{o["explain"]}\n'
      f'  - 这是什么：{o["note"]}\n'
      f'  - 实际影响：{o["impact"]}\n'
      f'  - 建议：{o["action"]}\n'
      f'- **状态**：{o["status_explain"]}\n')
    A('\n### 4. 八个方面逐项说明\n')
    for d in notes["dimensions"]:
        band = {"high": "表现较好", "mid": "尚有不足",
                "low": "需要优先处理", "uncovered": "没有证据"}[d["band"]]
        A(f'\n**{d["label"]} {d["score_text"]}（{band}）**\n'
          f'- 这是说：{d["explain"]}\n'
          f'- 实际影响：{d["impact"]}\n'
          f'- 建议：{d["action"]}\n')
    A('\n### 5. 风险检查项\n')
    A('这几项是需要优先确认的风险检查，任何一条不满足，都会在对应维度里扣分'
      '并单独标出。\n')
    for g in notes["gates"]:
        A(f'\n**{g["label"]} — {"✓ 通过" if g["passed"] else "✗ 未通过"}**\n'
          f'- 这是说：{g["explain"]}\n'
          f'- 实际影响：{g["impact"]}\n'
          + (f'- 需要关注：{g["what"]}（旧口径对照分 {g["raw_score"]} 分）\n'
             if g.get("what") and not g["passed"] else "")
          + f'- 建议：{g["action"]}\n')
    A('\n### 6. 问题等级与问题清单逐条白话解释（原顺序、原等级、原文未改）\n')
    A('**问题等级**\n\n| 等级 | 什么意思 | 本次条数 |\n|---|---|---:|\n')
    for x in notes["severity_legend"]:
        A(f'| {x["label"]} | {x["meaning"]} | {x["count"]} |\n')
    for i, f in enumerate(notes["findings"], 1):
        A(f'\n**第 {i} 条 · {f["severity_label"]} · {f["plain"]}**\n')
        A(f'> 系统原文（未改动）：`{f["title"]}`'
          + (f' — {f["detail"]}' if f["detail"] else "") + "\n")
        A(f'- 这是说：{f["explain"]}\n'
          f'- 实际影响：{f["impact"]}\n')
        if f["example"]:
            A(f'- 举个简单例子：{f["example"]}\n')
        A(f'- 建议：{f["action"]}\n'
          f'- 处理优先级：{f["level"]} — {f["level_impact"]} {f["level_action"]}\n')
    A('\n### 7. 主要发现、影响说明与结论\n')
    A('**主要发现**\n')
    for x in notes["main_findings"]:
        A(f'- {x}\n')
    A('\n**影响说明**\n')
    for x in notes["impact_summary"]:
        A(f'- {x}\n')
    A(f'\n**结论**：{notes["conclusion"]}\n')
    ev = notes["evidence"]
    A('\n### 8. 证据池怎么看、有异议怎么办\n')
    A(f'- 这是说：{ev["explain"]}\n'
      f'- 实际影响：{ev["impact"]}\n'
      f'- 建议：{ev["action"]}\n')
    A('\n| 材料类型 | 通俗说法 | 本次是否收到 |\n|---|---|---|\n')
    for k in ev["kinds"]:
        A(f'| `{k["kind"]}` | {k["plain"]} | '
          f'{"已收到" if k["present"] else "未收到"} |\n')
    A(f'\n> {notes["dispute_tip"]}\n')
    return "".join(L)


def load_report_json(path: str):
    """Load a report JSON and wrap it in a lightweight attribute view.

    The report writer stores plain dicts; ``build_notes`` only needs
    attribute-style access to a handful of keys, so a thin adapter keeps the
    rest of the package untouched.
    """
    with open(path, "r", encoding="utf-8") as fh:
        return _DictReport(json.load(fh))


class _DictReport:
    """Minimal read-only view so build_notes can consume JSON or objects."""

    def __init__(self, d: dict):
        self._d = d
        self.work_id = d.get("work_id", "")
        self.status = d.get("status", "")
        self.weighted_score = d.get("weighted_score", 0)
        self.dimension_scores = d.get("dimension_scores", {})
        self.findings = d.get("findings", [])
        self.gates = d.get("gates", [])
        self.evidence = d.get("evidence", [])
        self.config = d.get("config", {})
        self.created_at = d.get("created_at", 0)

    def to_dict(self) -> dict:
        return self._d
