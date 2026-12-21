"""Tiny dependency-free SVG chart helpers (no JavaScript, no CDN, works offline and on Vercel)."""
import math
from html import escape

from django.utils.safestring import mark_safe

PALETTE = ["#c8102e", "#1f6f50", "#e0a100", "#2f5d8a", "#7a5a9e", "#8a8a85"]
INK, MUT, GRID = "#1a1a1a", "#6b6b6b", "#ececE8"


def _nice(top):
    if top <= 0:
        return 1
    p = 10 ** math.floor(math.log10(top))
    for k in (1, 2, 2.5, 5, 10):
        if top <= k * p:
            return k * p
    return 10 * p


def _fmt(v):
    v = float(v)
    if abs(v) >= 1e7:
        return f"{v/1e7:.1f}Cr".replace(".0Cr", "Cr")
    if abs(v) >= 1e5:
        return f"{v/1e5:.1f}L".replace(".0L", "L")
    if abs(v) >= 1e3:
        return f"{v/1e3:.0f}k"
    return f"{v:.0f}"


def _empty(msg="No data yet"):
    return mark_safe(f'<div class="chart-empty">{escape(msg)}</div>')


def line_chart(labels, series, unit="", area=True, band=None, ymin=0, ymax=None, w=620, h=240):
    """series: [(name, [values], colour)]; band: (lo, hi) shaded reference range."""
    if not labels or not any(any(v for v in s[1]) for s in series):
        return _empty()
    L, R, T, B = 44, 12, 14, 30
    pw, ph = w - L - R, h - T - B
    top = ymax if ymax is not None else _nice(float(max(max(s[1]) for s in series if s[1])) * 1.05)
    n = len(labels)
    x = lambda i: L + (pw * i / (n - 1 if n > 1 else 1))
    y = lambda v: T + ph - ph * (float(v) - ymin) / (top - ymin)
    o = [f'<svg viewBox="0 0 {w} {h}" role="img" class="chart">']
    for k in range(5):
        v = ymin + (top - ymin) * k / 4
        o.append(f'<line x1="{L}" x2="{w-R}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="{GRID}"/>'
                 f'<text x="{L-6}" y="{y(v)+4:.1f}" text-anchor="end" font-size="10" fill="{MUT}">{_fmt(v)}</text>')
    if band:
        o.append(f'<rect x="{L}" y="{y(band[1]):.1f}" width="{pw}" height="{y(band[0])-y(band[1]):.1f}" fill="#1f6f50" opacity=".10"/>')
    step = max(1, n // 6)
    for i in range(0, n, step):
        o.append(f'<text x="{x(i):.1f}" y="{h-10}" text-anchor="middle" font-size="10" fill="{MUT}">{escape(str(labels[i]))}</text>')
    for si, (name, vals, col) in enumerate(series):
        pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(vals))
        if area and si == 0:
            o.append(f'<polygon points="{L},{T+ph} {pts} {x(n-1):.1f},{T+ph}" fill="{col}" opacity=".12"/>')
        o.append(f'<polyline points="{pts}" fill="none" stroke="{col}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>')
        for i, v in enumerate(vals):
            o.append(f'<circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="{3 if n <= 31 else 2.2}" fill="#fff" stroke="{col}" stroke-width="1.6">'
                     f'<title>{escape(name)} · {escape(str(labels[i]))}: {float(v):,.1f} {escape(unit)}</title></circle>')
    o.append("</svg>")
    return mark_safe("".join(o))


def column_chart(labels, series, unit="", w=620, h=240):
    """Grouped vertical columns. series: [(name, [values], colour)]."""
    if not labels or not any(any(v for v in s[1]) for s in series):
        return _empty()
    L, R, T, B = 44, 12, 14, 30
    pw, ph = w - L - R, h - T - B
    top = _nice(float(max(max(s[1]) for s in series)) * 1.05)
    n, k = len(labels), len(series)
    slot = pw / n
    bw = min(34, slot * 0.7 / k)
    o = [f'<svg viewBox="0 0 {w} {h}" role="img" class="chart">']
    for g in range(5):
        v = top * g / 4
        yy = T + ph - ph * v / top
        o.append(f'<line x1="{L}" x2="{w-R}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="{GRID}"/>'
                 f'<text x="{L-6}" y="{yy+4:.1f}" text-anchor="end" font-size="10" fill="{MUT}">{_fmt(v)}</text>')
    for i, lab in enumerate(labels):
        cx = L + slot * (i + .5)
        for j, (name, vals, col) in enumerate(series):
            bh = ph * float(vals[i]) / top
            bx = cx - bw * k / 2 + j * bw
            o.append(f'<rect x="{bx:.1f}" y="{T+ph-bh:.1f}" width="{bw-2:.1f}" height="{bh:.1f}" rx="3" fill="{col}">'
                     f'<title>{escape(name)} · {escape(str(lab))}: {float(vals[i]):,.0f} {escape(unit)}</title></rect>')
        o.append(f'<text x="{cx:.1f}" y="{h-10}" text-anchor="middle" font-size="10" fill="{MUT}">{escape(str(lab))}</text>')
    o.append("</svg>")
    return mark_safe("".join(o))


def hbar_chart(items, unit="", colour="#c8102e", w=620, row=34):
    """items: [(label, value)] sorted by caller."""
    items = [(a, b) for a, b in items if b]
    if not items:
        return _empty()
    LBL, R = 150, 70
    h = row * len(items) + 8
    top = max(float(v) for _, v in items)
    o = [f'<svg viewBox="0 0 {w} {h}" role="img" class="chart">']
    for i, (lab, v) in enumerate(items):
        yy = 4 + i * row
        bw = (w - LBL - R) * float(v) / top
        o.append(f'<text x="{LBL-8}" y="{yy+row/2+1:.1f}" text-anchor="end" font-size="12" fill="{INK}">{escape(str(lab)[:22])}</text>'
                 f'<rect x="{LBL}" y="{yy+5}" width="{max(bw,2):.1f}" height="{row-12}" rx="4" fill="{colour}" opacity="{1 - i*0.07:.2f}"><title>{escape(str(lab))}: {float(v):,.0f} {escape(unit)}</title></rect>'
                 f'<text x="{LBL+bw+6:.1f}" y="{yy+row/2+1:.1f}" font-size="12" fill="{MUT}">{_fmt(v)}</text>')
    o.append("</svg>")
    return mark_safe("".join(o))


def donut(parts, unit="", centre=""):
    """parts: [(label, value, colour)]; renders ring plus a legend."""
    parts = [p for p in parts if p[1] and float(p[1]) > 0]
    total = sum(float(p[1]) for p in parts)
    if not total:
        return _empty()
    cx = cy = 90
    r, sw = 66, 26
    circ = 2 * math.pi * r
    o = [f'<div class="donut"><svg viewBox="0 0 180 180" class="chart" style="max-width:190px" role="img">']
    off = 0
    for lab, v, col in parts:
        ln = circ * float(v) / total
        o.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{col}" stroke-width="{sw}" stroke-dasharray="{ln:.2f} {circ-ln:.2f}" '
                 f'stroke-dashoffset="{-off:.2f}" transform="rotate(-90 {cx} {cy})"><title>{escape(lab)}: {float(v):,.0f} {escape(unit)} ({float(v)/total*100:.0f}%)</title></circle>')
        off += ln
    o.append(f'<text x="{cx}" y="{cy+2}" text-anchor="middle" font-size="20" font-weight="700" fill="{INK}">{escape(centre)}</text>'
             f'<text x="{cx}" y="{cy+18}" text-anchor="middle" font-size="10" fill="{MUT}">total</text></svg><ul>')
    for lab, v, col in parts:
        o.append(f'<li><i style="background:{col}"></i>{escape(lab)} <b>{float(v)/total*100:.0f}%</b><small>{float(v):,.0f} {escape(unit)}</small></li>')
    o.append("</ul></div>")
    return mark_safe("".join(o))
