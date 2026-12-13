"""Self-contained HTML report renderer.

Produces a single .html file with no external dependencies (pure inline
SVG + CSS), so it can be opened offline in any browser. This is the
human-facing visualisation layer of EviVibe: radar chart for the eight
quality dimensions, gate status strip, defect list bound to evidence,
and the full evidence pool.

The renderer consumes the same report JSON as ``report.py``; nothing
here re-computes scores — it is a pure presentation layer.
"""

from __future__ import annotations

import html
import json
import math
from typing import Dict, List, Optional, Sequence

from .schema import EvaluationReport
from .client_notes import build_notes, render_addendum_html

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

_SEV_STYLE = {
    "critical": ("#d2443b", "rgba(210,68,59,.1)", "阻断"),
    "major": ("#9a6b12", "rgba(154,107,18,.1)", "严重"),
    "minor": ("#0071e3", "rgba(0,113,227,.1)", "轻微"),
}


def render_html(report: EvaluationReport,
                disputes: Optional[Sequence] = None,
                client_notes: bool = True,
                background: str = "",
                scope_note: str = "") -> str:
    """Render an EvaluationReport to a standalone HTML string.

    ``disputes`` are user challenges joined at presentation time; the report
    itself remains a deterministic snapshot of the evaluation.

    ``client_notes`` appends a plain-language reading aid for non-technical
    reviewers.  It is strictly additive: it is rendered *after* the original
    report and never edits a score, a finding or a conclusion.  Pass
    ``client_notes=False`` to obtain byte-identical legacy output.
    """
    # dimension_scores: Dict[str, DimensionScore] -> flat Dict[str, float]
    dims = {k: v.score for k, v in report.dimension_scores.items()}
    covered = {k for k, v in report.dimension_scores.items()
               if getattr(v, "score_kind", "measured") != "baseline"}
    radar = _radar_svg(dims, covered)
    gates = _gates_html(report)
    by_finding = _dispute_index(disputes)
    findings = _findings_html(report, by_finding)
    contest_section = _contest_section(disputes)
    evidence = _evidence_html(report)
    addendum = (render_addendum_html(
        build_notes(report, background=background, scope_note=scope_note))
        if client_notes else "")

    score_color = "#1d8a5e" if report.status == "accepted" else "#d2443b"
    status_label = {"accepted": "通过评测", "flagged": "有需优先处理的风险",
                    "gated": "早期评分报告",
                    "error": "评测异常"}.get(report.status, report.status)
    status_color = {"accepted": "#1d8a5e", "flagged": "#b07a12",
                    "gated": "#d2443b",
                    "error": "#9a6b12"}.get(report.status, "#6e6e73")

    return _TEMPLATE.format(
        work_id=html.escape(report.work_id),
        title=html.escape(report.config.get("title", report.work_id)),
        created_at=_fmt_time(report.created_at),
        score=f"{report.weighted_score:.1f}",
        score_color=score_color,
        status_label=status_label,
        status_color=status_color,
        radar=radar,
        dim_rows=_dim_rows_html(dims, report),
        validity=_validity_html(report),
        gates=gates,
        findings=findings,
        findings_count=len(report.findings),
        contest_section=contest_section,
        evidence=evidence,
        evidence_count=len(report.evidence),
        reviewers=_reviewers_html(report),
        client_addendum=addendum,
    )


def _fmt_time(epoch: float) -> str:
    import datetime
    return datetime.datetime.fromtimestamp(
        epoch, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _radar_svg(dims: Dict[str, float], covered: set | None = None) -> str:
    """Eight-axis radar chart (no JS). Only observed axes carry a data point.

    An unobserved axis is drawn as an empty ring at the outer edge: showing a
    value there would invent evidence the review never collected.
    """
    labels = list(_DIM_LABELS.keys())
    covered = covered if covered is not None else set(labels)
    n = len(labels)
    cx, cy, R = 190, 190, 130

    def pt(i: int, val: float) -> str:
        ang = -math.pi / 2 + i * 2 * math.pi / n
        r = R * max(0.0, min(val, 100.0)) / 100.0
        return f"{cx + r * math.cos(ang):.1f},{cy + r * math.sin(ang):.1f}"

    # grid rings
    rings = "".join(
        f'<polygon points="{" ".join(pt(i, v) for i in range(n))}" '
        f'fill="none" stroke="#d2d2d7" stroke-width="0.5"/>'
        for v in (25, 50, 75, 100))

    spokes = "".join(
        f'<line x1="{cx}" y1="{cy}" x2="{pt(i, 100).split(",")[0]}" '
        f'y2="{pt(i, 100).split(",")[1]}" stroke="#d2d2d7" '
        f'stroke-width="0.5"/>' for i in range(n))

    observed = [i for i, l in enumerate(labels) if l in covered]
    if len(observed) >= 2:
        poly = " ".join(pt(i, dims.get(labels[i], 0)) for i in observed)
        data = (f'<polyline points="{poly}" fill="none" '
                f'stroke="#0071e3" stroke-width="2"/>')
        data += "".join(
            f'<circle cx="{pt(i, dims.get(labels[i], 0)).split(",")[0]}" '
            f'cy="{pt(i, dims.get(labels[i], 0)).split(",")[1]}" r="3" '
            f'fill="#0071e3"/>' for i in observed)
    elif observed:
        x, y = pt(observed[0], dims.get(labels[observed[0]], 0)).split(",")
        data = f'<circle cx="{x}" cy="{y}" r="3" fill="#0071e3"/>'
    else:
        data = ""
    empty_rings = "".join(
        f'<circle cx="{pt(i, 100).split(",")[0]}" '
        f'cy="{pt(i, 100).split(",")[1]}" r="4" fill="none" '
        f'stroke="#9b9ba1" stroke-width="1"/>'
        for i, l in enumerate(labels) if l not in covered)

    labs = ""
    for i, key in enumerate(labels):
        ang = -math.pi / 2 + i * 2 * math.pi / n
        lx = cx + (R + 26) * math.cos(ang)
        ly = cy + (R + 26) * math.sin(ang)
        anchor = "middle"
        if math.cos(ang) > 0.3:
            anchor = "start"
        elif math.cos(ang) < -0.3:
            anchor = "end"
        shown = f'{dims.get(key, 0):.0f}' if key in covered else "—"
        labs += (f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}" '
                 f'font-size="12" fill="#1d1d1f" dominant-baseline="central">'
                 f'{_DIM_LABELS[key]} <tspan fill="#6e6e73">{shown}</tspan></text>')

    return (f'<svg viewBox="0 0 380 380" width="380" height="380" '
            f'role="img" aria-label="八维质量雷达图，仅连接已观测维度，'
            f'未覆盖维度以空心圈标示">{rings}{spokes}{data}{empty_rings}{labs}</svg>')


def _dim_rows_html(dims: Dict[str, float], report) -> str:
    rows = []
    for key, label in _DIM_LABELS.items():
        v = dims.get(key, 0.0)
        ds = (report.dimension_scores or {}).get(key)
        kind = getattr(ds, "score_kind", "measured") if ds else "baseline"
        if kind == "baseline":
            color, tag = "#9b9ba1", '<span class="uncov">未覆盖</span>'
            shown, width = "—", 0.0
        elif kind == "material":
            color = ("#1d8a5e" if v >= 75 else "#9a6b12" if v >= 50
                     else "#d2443b")
            tag = '<span class="mat">材料证据</span>'
            shown, width = f"{v:.1f}", v
        else:
            color = ("#1d8a5e" if v >= 75 else "#9a6b12" if v >= 50
                     else "#d2443b")
            tag = '<span class="meas">实测</span>'
            shown, width = f"{v:.1f}", v
        rows.append(
            f'<tr><td class="dl">{label}{tag}</td>'
            f'<td class="dv" style="color:{color}">{shown}</td>'
            f'<td class="dbar"><div class="bar"><div class="bar-fill" '
            f'style="width:{width:.1f}%;background:{color}"></div></div></td></tr>')
    return "".join(rows)


def _validity_html(report) -> str:
    """Make the score's provenance explicit instead of pretending 8/8 were tested."""
    cov = float(getattr(report, "coverage", 0) or 0)
    detail = getattr(report, "coverage_detail", {}) or {}
    if not detail and cov == 0:
        return ('<div class="validity"><div class="vrow">'
                '本报告保留原始评测结果；源作品已不在，未按新版口径重新计算分数，'
                '因此不展示证据覆盖率。</div></div>')
    obs = float(getattr(report, "observed_score", 0) or 0)
    raw = float(getattr(report, "raw_weighted_score", 0) or 0)
    prior = detail.get("unknown_dimension_prior", 70)
    measured = detail.get("measured_dimensions", [])
    uncovered = detail.get("uncovered_dimensions", [])
    fmt = detail.get("score_formula",
                     f"{cov:.2f}×实测分 + {1 - cov:.2f}×保守先验 {prior:.0f}")
    profile = getattr(report, "submission_profile", {}) or {}
    lines = []
    if profile:
        lines.append('<div class="vrow"><b>本次评测口径</b> '
                     + html.escape(str(profile.get("review_scope", "")))
                     + f' · 可评审源码 {profile.get("n_in_scope_source_files", 0)} 个'
                     + ('' if profile.get("comparable", True)
                        else ' · 与源码目录口径不可直接横向比较')
                     + '</div>')
    lines += [
        f'<div class="vrow"><b>证据覆盖率</b> {cov * 100:.0f}% '
        f'（{len(measured)}/8 个维度有证据，'
        f'其中 {detail.get("behavioural_coverage", 0) * 100:.0f}% 的权重来自真实运行/交互证据）</div>',
        f'<div class="vrow"><b>实测维度分</b> {obs:.1f} · '
        f'<b>旧口径对照</b> {raw:.1f}（默认优秀填充，已弃用，非本次得分） · '
        f'<b>本次总分口径</b> {html.escape(str(fmt))}</div>',
    ]
    obs_map = detail.get("dimension_observation") or {}
    if obs_map:
        grouped: Dict[str, List[str]] = {}
        for d, mode in obs_map.items():
            grouped.setdefault(str(mode), []).append(_DIM_LABELS.get(d, d))
        parts = [html.escape(mode) + "：" + "、".join(html.escape(n) for n in names)
                 for mode, names in grouped.items()]
        lines.append('<div class="vrow"><b>维度观测方式</b> '
                     + "；".join(parts) + '</div>')
    if uncovered:
        lines.append('<div class="vrow"><b>未覆盖维度</b> '
                     + "、".join(html.escape(_DIM_LABELS.get(d, d)) for d in uncovered)
                     + f'：本次不单独给分，得分表显示为「—」；总分按「覆盖率×实测分 + '
                       f'(1−覆盖率)×保守先验 {prior:.0f}」收缩，'
                       f'{prior:.0f} 是先验参数，不是这些维度的得分。</div>')
        if detail.get("baseline_note"):
            lines.append('<div class="vrow"><b>维度分口径</b> '
                         + html.escape(str(detail["baseline_note"])) + '</div>')
        lines.append('<div class="vrow">本分数是证据受限条件下的保守下界，'
                     '不构成质量上限判断；补齐源码或运行记录后复测可更新结论。</div>')
    for e in (getattr(report, "gate_explanation", []) or []):
        lines.append(
            f'<div class="vexp"><b>风险说明 · {html.escape(str(e.get("label", "")))}</b>'
            f'<div>需要关注的是：{html.escape(str(e.get("what", "")))}</div>'
            f'<div>{html.escape(str(e.get("why_zero", "")))}'
            f' 旧口径对照分为 {html.escape(str(e.get("raw_score", "")))} 分。</div>'
            f'<div>怎么改：{html.escape(str(e.get("fix", "")))}</div></div>')
    return '<div class="validity">' + "".join(lines) + "</div>"


def _gates_html(report: EvaluationReport) -> str:
    cells = []
    for g in report.gates:
        label = _GATE_LABELS.get(g.name, g.name)
        if g.passed:
            cls, txt = "gate pass", "✓ 通过"
        else:
            cls, txt = "gate fail", "✗ 需关注"
        reason = html.escape(g.reason) if g.reason else ""
        cells.append(f'<div class="{cls}"><div class="gl">{label}</div>'
                     f'<div class="gs">{txt}</div>'
                     f'<div class="gr">{reason}</div></div>')
    return "".join(cells)


def _dget(d, key, default=""):
    if isinstance(d, dict):
        return d.get(key, default)
    return getattr(d, key, default)


def _dispute_index(disputes: Optional[Sequence]) -> Dict[str, object]:
    out: Dict[str, object] = {}
    for d in (disputes or []):
        out[_dget(d, "finding_id", "")] = d
    return out


_CONTEST_LABEL = {
    "open": "已质疑 · 待复核",
    "accepted": "质疑成立 · 已修正",
    "rejected": "质疑未采纳 · 已复核",
}


def _contest_badge(d) -> str:
    if d is None:
        return ""
    status = _dget(d, "status", "open")
    label = _CONTEST_LABEL.get(status, status)
    parts = [f'<span class="cf-badge {html.escape(status)}">'
             f'{html.escape(label)}</span>',
             f'<div class="cf-reason">{html.escape(str(_dget(d, "reason", "")))}</div>']
    counter = _dget(d, "counter_evidence", "")
    if counter:
        parts.append(f'<div class="cf-reason">反证：{html.escape(str(counter))}</div>')
    resolution = _dget(d, "resolution", "")
    if resolution:
        parts.append(f'<div class="cf-reason">复核：{html.escape(str(resolution))}</div>')
    return "".join(parts)


def _contest_section(disputes: Optional[Sequence]) -> str:
    rows = []
    for d in (disputes or []):
        status = _dget(d, "status", "open")
        rows.append(
            f'<li><span class="cf-badge {html.escape(status)}">'
            f'{html.escape(_CONTEST_LABEL.get(status, status))}</span>'
            f'<div class="cf-target">{html.escape(str(_dget(d, "finding_title", "")))}'
            f' <span class="small mono">{html.escape(str(_dget(d, "finding_id", "")))}</span></div>'
            f'<div class="cf-reason">{html.escape(str(_dget(d, "reason", "")))}</div>'
            f'<div class="cf-reason">{html.escape(str(_dget(d, "counter_evidence", "")))}</div>'
            f'<div class="cf-reason">{html.escape(str(_dget(d, "resolution", "")))}</div></li>')
    if not rows:
        return ""
    return ('<h2>用户质疑 · %d 条</h2><p class="sub">'
            '以下质疑由作品作者提交，与原始证据一并保留；'
            '评审报告不因提交质疑而自动改分。</p>'
            '<ul class="clist">%s</ul>' % (len(rows), "".join(rows)))


def _findings_html(report: EvaluationReport,
                   by_finding: Optional[Dict[str, object]] = None) -> str:
    ev_index = {e.id: e for e in report.evidence}
    by_finding = by_finding or {}
    items = []
    for f in report.findings:
        color, bg, sev_label = _SEV_STYLE.get(
            f.severity, ("#444441", "#F1EFE8", f.severity))
        evs = []
        for eid in f.evidence_ids:
            ev = ev_index.get(eid)
            if ev:
                evs.append(f'<a href="#{eid}" class="evlink">`{eid}`</a>')
            else:
                evs.append(f'<span class="evlink bad">`{eid}` 未解析</span>')
        ev_html = "、".join(evs) if evs else '<span class="dim">（无证据引用）</span>'
        items.append(
            f'<li class="finding">'
            f'<div class="fh"><span class="sev" style="color:{color};'
            f'background:{bg}">{sev_label}</span>'
            f'<span class="dim-tag">{html.escape(f.dimension)}</span>'
            f'<span class="ft">{html.escape(f.title)}</span></div>'
            f'<div class="fd">{html.escape(f.detail)}</div>'
            f'<div class="fe">证据：{ev_html}</div>'
            f'{_contest_badge(by_finding.get(f.id))}</li>')
    if not items:
        return '<p class="dim">未发现缺陷。</p>'
    return '<ul class="flist">' + "".join(items) + "</ul>"


def _evidence_html(report: EvaluationReport) -> str:
    rows = []
    for e in report.evidence:
        rows.append(
            f'<tr id="{e.id}"><td class="mono">{e.id}</td>'
            f'<td>{html.escape(e.kind)}</td>'
            f'<td>{html.escape(e.source)}</td>'
            f'<td>{html.escape(e.summary)}</td>'
            f'<td class="mono small">{e.digest}</td></tr>')
    return "".join(rows)


def _reviewers_html(report: EvaluationReport) -> str:
    if not report.reviewers:
        return '<span class="dim">未记录评审器</span>'
    return " ".join(
        f'<span class="rvtag">{html.escape(str(r))}</span>'
        for r in report.reviewers)


_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>EviVibe 评测报告 — {work_id}</title>
<script>
var q=new URLSearchParams(location.search).get('theme');
var t=q||(window.matchMedia&&window.matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light');
if(t==='dark')document.documentElement.setAttribute('data-theme','dark');
</script>
<style>
:root{{--fg:#1d1d1f;--mut:#86868b;--bd:rgba(0,0,0,.09);--bg:#ffffff;--soft:#f5f5f7;--brand:#007aff;--ok:#2f7d5b;--bad:#b3493f;--warn:#8a6d3b;}}
html[data-theme="dark"]{{--fg:#f5f5f7;--mut:#8e8e96;--bd:rgba(255,255,255,.09);--bg:#16161a;--soft:#0b0b0e;--brand:#0a84ff;--ok:#4ade9b;--bad:#ff7a6e;--warn:#e2bd6b;}}
html[data-theme="dark"] .wrap{{box-shadow:0 2px 24px rgba(0,0,0,.4)}}
html[data-theme="dark"] .gate.pass{{border-color:rgba(74,222,155,.22);background:rgba(74,222,155,.08)}}
html[data-theme="dark"] .gate.fail{{border-color:rgba(255,122,110,.22);background:rgba(255,122,110,.08)}}
html[data-theme="dark"] .cf-badge{{background:rgba(226,189,107,.12);border-color:rgba(226,189,107,.22)}}
html[data-theme="dark"] .cf-badge.accepted{{background:rgba(255,122,110,.12);border-color:rgba(255,122,110,.22)}}
*{{box-sizing:border-box}}
html{{-webkit-font-smoothing:antialiased}}
body{{margin:0;padding:24px;font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Microsoft YaHei",sans-serif;color:var(--fg);background:var(--soft)}}
.wrap{{max-width:960px;margin:0 auto;background:var(--bg);border:1px solid var(--bd);border-radius:22px;padding:40px;box-shadow:0 1px 2px rgba(0,0,0,.04),0 16px 48px rgba(0,0,0,.05)}}
h1{{font-size:22px;margin:0 0 4px;font-weight:600;letter-spacing:-.02em}}
h2{{font-size:15px;margin:40px 0 14px;font-weight:600;letter-spacing:-.01em}}
.sub{{color:var(--mut);font-size:12px}}
.hero{{display:flex;gap:32px;align-items:flex-start;flex-wrap:wrap;margin-top:28px}}
.score{{text-align:center;min-width:140px}}
.score .num{{font-size:60px;font-weight:600;line-height:1;letter-spacing:-.05em;font-variant-numeric:tabular-nums}}
.score .lbl{{color:var(--mut);font-size:12px;margin-top:8px}}
.status{{display:inline-block;margin-top:12px;padding:5px 14px;border-radius:980px;font-size:11.5px;font-weight:500}}
table{{border-collapse:collapse;width:100%;font-size:13px}}
td,th{{padding:9px 10px;border-bottom:1px solid var(--bd);text-align:left;vertical-align:top}}
th{{color:var(--mut);font-weight:500;font-size:12px}}
.dl{{white-space:nowrap}}
.dv{{text-align:right;font-weight:600;width:56px;font-variant-numeric:tabular-nums}}
.dbar{{width:100%}}
.bar{{height:6px;background:rgba(118,118,128,.14);border-radius:3px;overflow:hidden}}
.bar-fill{{height:100%;border-radius:3px}}
.gates{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px}}
.gate{{border:1px solid var(--bd);border-radius:14px;padding:14px;font-size:13px;background:var(--soft)}}
.gate.pass{{border-color:rgba(29,138,94,.22);background:rgba(29,138,94,.08)}}
.gate.fail{{border-color:rgba(210,68,59,.22);background:rgba(210,68,59,.08)}}
.gl{{color:var(--mut);font-size:12px}}
.gs{{font-weight:600;margin:4px 0}}
.gate.pass .gs{{color:var(--ok)}}
.gate.fail .gs{{color:var(--bad)}}
.gr{{color:var(--mut);font-size:12px}}
.validity{{margin-top:26px;border:1px solid var(--bd);border-radius:16px;padding:16px 18px;background:var(--soft);font-size:12.5px;line-height:1.7}}
.vrow{{color:var(--fg);margin:2px 0}}
.vrow b{{color:var(--mut);font-weight:500;margin-right:4px}}
.vrow.warn{{color:#9a6b12;margin-top:8px}}
.vexp{{margin-top:10px;padding-top:10px;border-top:1px solid var(--bd);color:var(--fg)}}
.uncov,.mat,.meas{{font-size:10px;margin-left:6px;padding:1px 6px;border-radius:980px;border:1px solid var(--bd);color:var(--mut);font-weight:400}}
.meas{{color:var(--ok);border-color:rgba(29,138,94,.3)}}
html[data-theme="dark"] .meas{{color:#4ade9b}}
html[data-theme="dark"] .meas{{border-color:rgba(74,222,155,.3)}}
.flist{{list-style:none;padding:0;margin:0;display:flex;flex-direction:column;gap:10px}}
.finding{{border:1px solid var(--bd);border-radius:14px;padding:16px 18px;background:var(--soft)}}
.fh{{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:8px}}
.sev{{font-size:11px;font-weight:500;padding:3px 10px;border-radius:980px}}
.dim-tag{{font-size:11px;color:var(--mut);border:1px solid var(--bd);border-radius:980px;padding:3px 10px;background:var(--bg)}}
.ft{{font-weight:600;font-size:13px}}
.fd{{color:var(--fg);font-size:13px;line-height:1.65;margin-bottom:8px}}
.fe{{font-size:12px;color:var(--mut)}}
.evlink{{font-family:ui-monospace,Consolas,monospace;font-size:11px;color:var(--brand);text-decoration:none}}
.evlink.bad{{color:var(--bad)}}
.mono{{font-family:ui-monospace,Consolas,monospace;font-size:11px}}
.small{{font-size:10px;color:var(--mut)}}
.dim{{color:var(--mut)}}
.rvtag{{display:inline-block;background:var(--soft);border:1px solid var(--bd);border-radius:980px;padding:5px 12px;font-size:12px;color:var(--mut);margin:0 8px 8px 0}}
.cf-badge{{display:inline-block;font-size:11px;font-weight:500;padding:3px 10px;border-radius:980px;background:rgba(154,107,18,.1);color:var(--warn);border:1px solid rgba(154,107,18,.2)}}
.cf-badge.accepted{{background:rgba(210,68,59,.1);color:var(--bad);border-color:rgba(210,68,59,.22)}}
.cf-badge.rejected{{background:var(--soft);color:var(--mut);border-color:var(--bd)}}
.cf-reason{{font-size:12px;color:var(--mut);line-height:1.6;margin-top:4px}}
.cf-target{{font-size:13px;font-weight:500;margin:6px 0 2px}}
.clist{{list-style:none;padding:0;margin:0;display:flex;flex-direction:column;gap:10px}}
.clist li{{border:1px solid var(--bd);border-radius:14px;padding:14px 16px;background:var(--soft)}}
footer{{margin-top:40px;padding-top:18px;border-top:1px solid var(--bd);color:var(--mut);font-size:12px;text-align:center}}
</style></head>
<body><div class="wrap">
<h1>EviVibe 评测报告 · {work_id}</h1>
<div class="sub">{title} · 生成时间 {created_at}</div>

<div class="hero">
<div class="score">
<div class="num" style="color:{score_color}">{score}</div>
<div class="lbl">加权总分 / 100</div>
<span class="status" style="background:{status_color}1A;color:{status_color}">{status_label}</span>
</div>
<div>{radar}</div>
<div style="flex:1;min-width:260px">
<table>
<thead><tr><th>维度</th><th style="text-align:right">得分</th><th></th></tr></thead>
<tbody>{dim_rows}</tbody>
</table>
</div>
</div>

{validity}
<h2>风险检查项</h2>
<div class="gates">{gates}</div>

<h2>缺陷清单 · {findings_count} 项</h2>
{findings}
{contest_section}

<h2>评审器</h2>
<div>{reviewers}</div>

<h2>证据池 · {evidence_count} 条</h2>
<table>
<thead><tr><th>ID</th><th>类型</th><th>来源</th><th>摘要</th><th>证据指纹</th></tr></thead>
<tbody>{evidence}</tbody>
</table>

<footer>由 EviVibe 生成 — 面向 Vibe Coding 作品的证据绑定评测框架 ·
本报告完全离线，不加载任何外部资源</footer>
{client_addendum}</div></body></html>"""


def write_html(report: EvaluationReport, path: str,
               disputes: Optional[Sequence] = None,
               client_notes: bool = True,
               background: str = "",
               scope_note: str = "",
               work_dir: str = "") -> str:
    """Render and write the HTML report, returning the path."""
    if not background and work_dir:
        from .client_notes import background_from_work
        background = background_from_work(work_dir)
    html_str = render_html(report, disputes,
                           client_notes=client_notes,
                           background=background,
                           scope_note=scope_note)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(html_str)
    return path
