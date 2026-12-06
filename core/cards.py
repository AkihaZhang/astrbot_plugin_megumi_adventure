"""图片卡片：Jinja2 模板 + 模板数据，交给 AstrBot 的 html_render 渲染。

尺寸全部用 rem，而 rem 跟随视口宽度，所以不论渲染服务的视口多宽，卡片都会铺满且比例不变。
渲染服务在远端，这里不引用任何外部字体和图片，也不用 emoji。
"""

from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path

from .gacha import RARITIES, STAT_NAMES, DrawResult
from .render import draw_extras, draw_footer, multi_summary
from .service import Reply

RENDER_OPTIONS = {"type": "jpeg", "quality": 92, "full_page": True}
MAP_PATH = Path(__file__).resolve().parent.parent / "resources" / "map.png"
MAP_W, MAP_H = 786, 743


@lru_cache(maxsize=1)
def map_data_uri() -> str:
    """地图图片以 data URI 内嵌进模板数据，远端渲染服务不需要访问本机文件。"""
    try:
        return "data:image/png;base64," + base64.b64encode(MAP_PATH.read_bytes()).decode()
    except OSError:
        return ""

BASE_CSS = """
<style>
html { font-size: calc(100vw / 34); }
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  background: #140f19;
  font-family: "Noto Sans CJK SC", "Source Han Sans SC", "PingFang SC", "Microsoft YaHei", "WenQuanYi Micro Hei", sans-serif;
  color: #f3ecf4; padding: 0.8rem;
}
.card {
  --ac: #9aa3b5; --ac2: #6d7689; --ac-rgb: 154,163,181; --ac2-rgb: 109,118,137;
  border-radius: 0.9rem; overflow: hidden; position: relative;
  background: linear-gradient(160deg, #241a2c 0%, #1a1320 60%, #160f1b 100%);
  border: 0.08rem solid rgba(var(--ac-rgb), 0.55);
  box-shadow: 0 0 1.6rem rgba(var(--ac-rgb), 0.25);
}
.r-A   { --ac: #9aa3b5; --ac2: #6d7689; --ac-rgb: 154,163,181; --ac2-rgb: 109,118,137; }
.r-S   { --ac: #5aa0f0; --ac2: #3466c8; --ac-rgb: 90,160,240; --ac2-rgb: 52,102,200; }
.r-SS  { --ac: #b87cf2; --ac2: #7b3fcf; --ac-rgb: 184,124,242; --ac2-rgb: 123,63,207; }
.r-SSS { --ac: #f4c656; --ac2: #e46a3a; --ac-rgb: 244,198,86; --ac2-rgb: 228,106,58; }
.head {
  display: flex; align-items: center; gap: 0.9rem; padding: 1rem 1.1rem 0.9rem;
  background: linear-gradient(100deg, rgba(var(--ac2-rgb), 0.45), transparent 75%);
  border-bottom: 0.05rem solid rgba(255,255,255,0.08);
}
.badge {
  min-width: 3.6rem; height: 3.6rem; border-radius: 0.8rem; padding: 0 0.4rem;
  display: flex; align-items: center; justify-content: center;
  font-weight: 900; font-size: 1.6rem; letter-spacing: -0.04em; color: #1a1220;
  background: linear-gradient(135deg, var(--ac), var(--ac2));
}
.kicker { font-size: 0.72rem; color: rgba(243,236,244,0.62); letter-spacing: 0.08em; }
.name { font-size: 1.55rem; font-weight: 800; line-height: 1.25; }
.tags { margin-top: 0.3rem; display: flex; gap: 0.35rem; flex-wrap: wrap; }
.tag {
  font-size: 0.62rem; padding: 0.12rem 0.5rem; border-radius: 1rem;
  background: rgba(var(--ac-rgb), 0.22); color: var(--ac);
  border: 0.04rem solid rgba(var(--ac-rgb), 0.5);
}
.sec { padding: 0.8rem 1.1rem; border-bottom: 0.05rem solid rgba(255,255,255,0.06); }
.stat { display: grid; grid-template-columns: 2.4rem 1fr 1.4rem; align-items: center; gap: 0.6rem; margin: 0.32rem 0; }
.stat .k { font-size: 0.78rem; color: rgba(243,236,244,0.7); }
.stat .v { font-size: 0.9rem; font-weight: 800; text-align: right; font-variant-numeric: tabular-nums; }
.bar { height: 0.5rem; border-radius: 0.3rem; background: rgba(255,255,255,0.08); overflow: hidden; }
.bar i { display: block; height: 100%; border-radius: 0.3rem; background: linear-gradient(90deg, var(--ac2), var(--ac)); }
.traits { display: grid; grid-template-columns: 1fr 1fr; gap: 0.5rem; }
.trait {
  background: rgba(255,255,255,0.04); border-radius: 0.55rem; padding: 0.5rem 0.65rem;
  border: 0.04rem solid rgba(255,255,255,0.06);
}
.trait .k { font-size: 0.62rem; color: rgba(243,236,244,0.55); }
.trait .v { font-size: 0.95rem; font-weight: 700; margin-top: 0.1rem; }
.trait.locked { opacity: 0.38; }
.trait.locked .v { font-size: 0.72rem; font-weight: 500; }
.trait.wide { grid-column: span 2; }
.burst { display: flex; align-items: baseline; gap: 0.5rem; }
.burst b { font-size: 1.3rem; color: #ffb35c; }
.meter { margin-top: 0.35rem; height: 0.45rem; border-radius: 0.3rem; background: rgba(255,255,255,0.08); overflow: hidden; }
.meter i { display: block; height: 100%; background: linear-gradient(90deg, #7a2b3a, #e0413d, #ffb35c); }
.quote { padding: 0.8rem 1.1rem; font-size: 0.82rem; color: rgba(243,236,244,0.85); font-style: italic; }
.foot {
  padding: 0.6rem 1.1rem; font-size: 0.66rem; color: rgba(243,236,244,0.5);
  display: flex; justify-content: space-between; gap: 0.6rem; background: rgba(0,0,0,0.18);
}
.extra { padding: 0.5rem 1.1rem; font-size: 0.72rem; color: #ffd98a; background: rgba(244,198,86,0.08); border-top: 0.04rem solid rgba(244,198,86,0.2); }
.list .row {
  display: grid; grid-template-columns: 2.6rem 2.4rem 1fr auto; align-items: center; gap: 0.5rem;
  padding: 0.42rem 0; border-bottom: 0.04rem solid rgba(255,255,255,0.05); font-size: 0.8rem;
}
.list .row:last-child { border-bottom: none; }
.pill { font-size: 0.6rem; font-weight: 800; text-align: center; padding: 0.12rem 0; border-radius: 0.3rem; color: #1a1220; }
.p-A { background: #9aa3b5; } .p-S { background: #5aa0f0; } .p-SS { background: #b87cf2; }
.p-SSS { background: linear-gradient(135deg, #f4c656, #e46a3a); }
.muted { color: rgba(243,236,244,0.5); font-size: 0.68rem; }
.counts { display: flex; gap: 0.5rem; margin-top: 0.4rem; }
.count { flex: 1; text-align: center; background: rgba(255,255,255,0.04); border-radius: 0.5rem; padding: 0.35rem 0; }
.count b { display: block; font-size: 1.05rem; }
.count span { font-size: 0.6rem; color: rgba(243,236,244,0.55); }
.grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 0.4rem; }
.cell {
  font-size: 0.7rem; text-align: center; padding: 0.42rem 0.2rem; border-radius: 0.45rem;
  background: rgba(255,255,255,0.03); color: rgba(243,236,244,0.3); border: 0.04rem dashed rgba(255,255,255,0.1);
}
.cell.on { background: rgba(var(--ac-rgb), 0.18); color: #f3ecf4; border: 0.04rem solid rgba(var(--ac-rgb), 0.55); }
.subhead { font-size: 0.7rem; color: rgba(243,236,244,0.6); margin: 0.2rem 0 0.45rem; }
.progress { height: 0.4rem; border-radius: 0.3rem; background: rgba(255,255,255,0.08); margin-top: 0.45rem; overflow: hidden; }
.progress i { display: block; height: 100%; background: linear-gradient(90deg, var(--ac2), var(--ac)); }
.rank .row { grid-template-columns: 1.6rem 1fr 2.6rem 2.6rem 2.6rem; }
.rank .no { font-weight: 900; font-size: 0.95rem; color: rgba(243,236,244,0.45); }
.rank .row.top .no { color: #f4c656; }
.rank .num { text-align: center; font-variant-numeric: tabular-nums; font-weight: 700; }
.rank .hdr { font-size: 0.6rem; color: rgba(243,236,244,0.45); }
.title { color: #f4c656; font-size: 0.66rem; margin-right: 0.25rem; }
.lore { display: grid; grid-template-columns: 5rem 1fr; gap: 0.5rem; font-size: 0.7rem; line-height: 1.55;
        margin: 0.35rem 0; color: rgba(243,236,244,0.88); }
.lore b { color: #f4c656; font-weight: 700; }
.lore.locked { opacity: 0.45; }
.mgrid { display: grid; grid-template-columns: 1fr 1fr; gap: 0.4rem; }
.mcell { display: grid; grid-template-columns: 2.4rem 1fr; align-items: center; column-gap: 0.45rem;
         background: rgba(255,255,255,0.04); border: 0.04rem solid rgba(255,255,255,0.06);
         border-radius: 0.5rem; padding: 0.38rem 0.5rem; font-size: 0.74rem; }
.mcell.hi { border-color: rgba(244,198,86,0.6); background: rgba(244,198,86,0.08); }
.mnote { grid-column: 2; font-size: 0.56rem; color: #f4c656; margin-top: 0.1rem; }
</style>
"""

MEGUMI_TMPL = BASE_CSS + """
<div class="card r-{{ r.rarity }}">
  <div class="head">
    <div class="badge">{{ r.rarity }}</div>
    <div>
      <div class="kicker">{{ kicker }}</div>
      <div class="name">{{ r.variant }}</div>
      {% if tags %}<div class="tags">{% for t in tags %}<span class="tag">{{ t }}</span>{% endfor %}</div>{% endif %}
    </div>
  </div>
  <div class="sec">
    {% for s in stats %}
    <div class="stat"><span class="k">{{ s.k }}</span><div class="bar"><i style="width: {{ s.v * 10 }}%"></i></div><span class="v">{{ s.v }}</span></div>
    {% endfor %}
  </div>
  <div class="sec traits">
    {% if r.personality %}
      <div class="trait"><div class="k">性格</div><div class="v">{{ r.personality }}</div></div>
    {% else %}
      <div class="trait locked"><div class="k">性格</div><div class="v">S 级解锁</div></div>
    {% endif %}
    {% if r.affection is not none %}
      <div class="trait"><div class="k">好感度 / 胆量</div><div class="v">{{ r.affection }}% / {{ r.courage }}%</div></div>
    {% else %}
      <div class="trait locked"><div class="k">好感度 / 胆量</div><div class="v">SS 级解锁</div></div>
    {% endif %}
    {% if r.burst is not none %}
      <div class="trait wide"><div class="k">爆裂值</div>
        <div class="burst"><b>{{ r.burst }}</b><span>{{ burst_tier }}</span></div>
        <div class="meter"><i style="width: {{ r.burst }}%"></i></div></div>
    {% else %}
      <div class="trait wide locked"><div class="k">爆裂值</div><div class="v">SSS 级解锁</div></div>
    {% endif %}
  </div>
  {% if r.line %}<div class="quote">「{{ r.line }}」</div>{% endif %}
  {% if lore %}<div class="sec">
    <div class="subhead">档案</div>
    {% for it in lore %}<div class="lore {{ '' if it.unlocked else 'locked' }}"><b>{{ it.field }}</b>
      <span>{% if it.unlocked %}{{ it.text }}{% else %}{{ it.need }} 级解锁{% endif %}</span></div>{% endfor %}
  </div>{% endif %}
  {% for e in extras %}<div class="extra">{{ e }}</div>{% endfor %}
  <div class="foot"><span>{{ foot }}</span><span>{{ owner }}</span></div>
</div>
"""

COLLECTION_TMPL = BASE_CSS + """
<div class="card r-{{ top }}">
  <div class="head"><div>
    <div class="kicker">我的惠惠</div>
    <div class="name">{% if title %}<span class="title">【{{ title }}】</span>{% endif %}{{ owner }}</div>
    <div class="counts">{% for c in counts %}<div class="count"><b>{{ c.n }}</b><span>{{ c.r }}</span></div>{% endfor %}</div>
  </div></div>
  <div class="sec list">
    {% for it in items %}
    <div class="row"><span class="muted">#{{ it.id }}</span><span class="pill p-{{ it.rarity }}">{{ it.rarity }}</span>
      <span>{{ it.variant }}</span><span class="muted">{{ it.status }}</span></div>
    {% endfor %}
  </div>
  <div class="foot"><span>共 {{ total }} 只{% if total > items|length %}，显示评级最高的 {{ items|length }} 只{% endif %}</span><span>惠惠详情 #编号</span></div>
</div>
"""

DEX_TMPL = BASE_CSS + """
<div class="card r-SS">
  <div class="head"><div style="flex:1">
    <div class="kicker">惠惠图鉴</div>
    <div class="name">{{ owner }}</div>
    <div class="muted">常驻 {{ got }} / {{ all }}</div>
    <div class="progress"><i style="width: {{ (got * 100 / all) | round(1) }}%"></i></div>
  </div></div>
  {% for g in groups %}
  <div class="sec"><div class="subhead">{{ g.region }}{% if g.done %} · 已集齐{% endif %}</div><div class="grid">
    {% for v in g["items"] %}<div class="cell {{ 'on' if v.owned }}">{{ v.short }}</div>{% endfor %}
  </div></div>
  {% endfor %}
  {% for f in festivals %}
  <div class="sec"><div class="subhead">{{ f.name }}</div><div class="grid">
    {% for v in f["items"] %}<div class="cell {{ 'on' if v.owned }}">{{ v.name }}</div>{% endfor %}
  </div></div>
  {% endfor %}
  {% if hidden %}
  <div class="sec"><div class="subhead">隐藏款</div><div class="grid">
    {% for v in hidden %}<div class="cell {{ 'on' if v.owned }}">{{ v.name }}</div>{% endfor %}
  </div></div>
  {% endif %}
</div>
"""

RANK_TMPL = BASE_CSS + """
<div class="card r-SSS">
  <div class="head"><div><div class="kicker">本群排行</div><div class="name">惠惠大陆冒险榜</div></div></div>
  <div class="sec list rank">
    <div class="row hdr"><span></span><span></span><span class="num">SSS</span><span class="num">图鉴</span><span class="num">持有</span></div>
    {% for r in rows %}
    <div class="row {{ 'top' if loop.index <= 3 }}"><span class="no">{{ loop.index }}</span>
      <span>{% if r.title %}<span class="title">【{{ r.title }}】</span>{% endif %}{{ r.name or r.user_id }}</span>
      <span class="num">{{ r.sss }}</span><span class="num">{{ r.kinds }}</span><span class="num">{{ r.total }}</span></div>
    {% endfor %}
  </div>
</div>
"""


MAP_TMPL = BASE_CSS + """
<style>
.map { position: relative; margin: 0.9rem 1.1rem; border-radius: 0.6rem; overflow: hidden; background: #fff; }
.map img { display: block; width: 100%; }
.pin {
  position: absolute; transform: translate(-50%, -50%); white-space: nowrap;
  font-size: 0.62rem; font-weight: 700; padding: 0.12rem 0.42rem; border-radius: 0.8rem;
  border: 0.06rem solid rgba(255,255,255,0.9); box-shadow: 0 0.1rem 0.3rem rgba(0,0,0,0.45);
}
.pin.open { background: #f4c656; color: #2a1a10; }
.pin.lock { background: rgba(30,24,36,0.86); color: rgba(243,236,244,0.75); }
.legend { display: grid; grid-template-columns: 1fr 1fr; gap: 0.35rem 0.8rem; }
.lg { font-size: 0.66rem; display: flex; justify-content: space-between; gap: 0.4rem;
      padding: 0.3rem 0.45rem; border-radius: 0.4rem; background: rgba(255,255,255,0.04); }
.lg.lock { opacity: 0.5; }
.lg b { font-weight: 700; }
</style>
<div class="card r-SSS">
  <div class="head"><div style="flex:1">
    <div class="kicker">惠惠大陆地图</div>
    <div class="name">{{ owner }}</div>
    <div class="muted">已探索 {{ open_count }} / {{ total }} · 累计派遣成功 {{ success }} 次</div>
    <div class="progress"><i style="width: {{ (open_count * 100 / total) | round(1) }}%"></i></div>
  </div></div>
  <div class="map">
    {% if map_uri %}<img src="{{ map_uri }}">{% endif %}
    {% for r in regions %}
    <div class="pin {{ 'open' if r.open else 'lock' }}" style="left: {{ r.px }}%; top: {{ r.py }}%">
      {{ r.name }}{% if not r.open %} · {{ r.unlock }}{% endif %}</div>
    {% endfor %}
  </div>
  <div class="sec legend">
    {% for r in regions_sorted %}
    <div class="lg {{ '' if r.open else 'lock' }}"><b>{{ r.name }}</b><span>{{ r.focus }} · ×{{ r.mult }}</span></div>
    {% endfor %}
  </div>
  <div class="foot"><span>{% if next %}再成功派遣 {{ next.need }} 次解锁 {{ next.name }}{% else %}已踏遍整个大陆{% endif %}</span>
    <span>惠惠派遣 #编号 区域</span></div>
</div>
"""


MULTI_TMPL = BASE_CSS + """
<div class="card r-{{ r.rarity }}">
  <div class="head">
    <div class="badge">{{ r.rarity }}</div>
    <div>
      <div class="kicker">{{ kicker }}</div>
      <div class="name">{{ r.variant }}</div>
      {% if tags %}<div class="tags">{% for t in tags %}<span class="tag">{{ t }}</span>{% endfor %}</div>{% endif %}
    </div>
  </div>
  <div class="sec"><div class="mgrid">
    {% for it in items %}
    <div class="mcell {{ 'hi' if it.hi }}"><span class="pill p-{{ it.rarity }}">{{ it.rarity }}</span>
      <span>{{ it.variant }}</span>{% if it.note %}<span class="mnote">{{ it.note }}</span>{% endif %}</div>
    {% endfor %}
  </div></div>
  <div class="sec"><div class="counts">{% for c in counts %}<div class="count"><b>{{ c.n }}</b><span>{{ c.r }}</span></div>{% endfor %}</div></div>
  {% for e in extras %}<div class="extra">{{ e }}</div>{% endfor %}
  <div class="foot"><span>{{ foot }}</span><span>{{ owner }}</span></div>
</div>
"""


def _multi_data(d: dict) -> dict:
    best = d["best"]["result"]
    data = _megumi_data(best)
    items = []
    for it in d["items"]:
        notes = []
        if it["first"]:
            notes.append("新图鉴")
        elif it["gain"]:
            notes.append(f"+{it['gain']} 结晶")
        for flag, label in (("hidden", "隐藏款"), ("wished", "心愿"), ("pity", "保底"),
                            ("fest_forced", "限定保底"), ("ten_guard", "十连保底")):
            if it[flag]:
                notes.append(label)
        if it["festival"]:
            notes.append(it["festival"])
        items.append({"rarity": it["rarity"], "variant": it["variant"], "note": " · ".join(notes),
                      "hi": it["rarity"] in ("SS", "SSS") or it["festival"] or it["hidden"]})
    summary = multi_summary(d)
    clean = lambda t: (t.replace("📜 ", "").replace("🏅 ", "").replace("💡 ", "").replace("✅ ", "")
                       .replace("🎉 ", "").replace("⭐", "★"))
    extras = [clean(x) for x in summary[1:] if x.startswith(("📜", "🏅", "💡", "✅", "🎉"))]
    foot = next((x for x in summary[1:] if "距保底" in x or "今日剩余" in x), "")
    where = f" · {d['best']['region']}" if d["best"].get("region") else ""
    data.update(
        kicker=("十连最佳" if d["ten"] else f"{d['n']} 连最佳") + where,
        items=items, counts=[{"r": r, "n": d["counts"].get(r, 0)} for r in reversed(RARITIES)],
        extras=extras, foot=foot, owner=d["owner"],
    )
    return data


def _megumi_data(r: DrawResult) -> dict:
    tags = []
    if r.hidden:
        tags.append("隐藏款")
    if r.festival:
        tags.append(r.festival)
    if r.wished:
        tags.append("心愿达成")
    if r.pity_triggered:
        tags.append("保底")
    return {
        "r": r.to_dict(), "burst_tier": (r.burst_tier or "").replace("⭐", "★"),
        "stats": [{"k": k, "v": r.stats.get(k, 0)} for k in STAT_NAMES], "tags": tags,
    }


def build(reply: Reply) -> tuple[str, dict] | None:
    """返回 (模板, 数据)；不适合出图的返回 None，调用方改用文字。"""
    d = reply.data
    match reply.kind:
        case "draw":
            if d.get("compact"):
                return None
            data = _megumi_data(d["result"])
            kicker = f"你在{d['region']}抓到了" if d.get("region") else "你从惠惠大陆抓到了"
            data.update(kicker=kicker, foot=draw_footer(d), owner=d["owner"],
                        extras=[e.replace("📖 ", "").replace("🏅 ", "").replace("💡 ", "").replace("📜 ", "").replace("✅ ", "").replace("🎉 ", "").replace("🎁 ", "").replace("⭐", "★")
                                for e in draw_extras(d)])
            return MEGUMI_TMPL, data
        case "detail":
            data = _megumi_data(d["result"])
            extras = [d["headline"]] if d.get("headline") else []
            extras += [f"解锁成就【{a['name']}】，奖励 {a['reward']} 结晶" for a in d.get("achievements") or []]
            kicker = f"#{d['id']}" + (f" · 故乡 {d['region']}" if d.get("region") else "")
            data.update(kicker=kicker, owner=f"主人：{d['owner']}", extras=extras, lore=d.get("lore") or [],
                        foot=d.get("status") or "")
            return MEGUMI_TMPL, data
        case "collection":
            if not d["total"]:
                return None
            top = next((r for r in reversed(RARITIES) if d["counts"].get(r)), "A")
            counts = [{"r": r, "n": d["counts"].get(r, 0)} for r in reversed(RARITIES)]
            return COLLECTION_TMPL, {"owner": d["owner"], "title": d["title"], "items": d["items"],
                                     "total": d["total"], "counts": counts, "top": top}
        case "dex":
            return DEX_TMPL, d
        case "multi":
            return MULTI_TMPL, _multi_data(d)
        case "ranking":
            if not d["rows"]:
                return None
            return RANK_TMPL, d
        case "map":
            regions = [dict(r, px=round(r["x"] * 100 / MAP_W, 2), py=round(r["y"] * 100 / MAP_H, 2),
                            mult=f"{r['mult']:g}") for r in d["regions"]]
            return MAP_TMPL, dict(d, regions=regions, map_uri=map_data_uri(),
                                  regions_sorted=sorted(regions, key=lambda r: r["unlock"]))
    return None
