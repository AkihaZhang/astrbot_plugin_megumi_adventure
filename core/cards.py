"""图片卡片：Jinja2 模板 + 模板数据，交给 AstrBot 的 html_render 渲染。

尺寸全部用 rem，而 rem 跟随视口宽度，所以不论渲染服务的视口多宽，卡片都会铺满且比例不变。
渲染服务在远端，这里不引用任何外部字体和图片，也不用 emoji。
"""

from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path

from . import partners, portraits, radar
from .gacha import MAP_H, MAP_W, STAT_NAMES, TIERS, DrawResult
from .render import draw_extras, draw_footer, multi_note, multi_summary, tavern_foot
from .service import Reply

RENDER_OPTIONS = {"type": "jpeg", "quality": 92, "full_page": True}
MAP_PATH = Path(__file__).resolve().parent.parent / "resources" / "map.png"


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
.r-R   { --ac: #5aa0f0; --ac2: #3466c8; --ac-rgb: 90,160,240; --ac2-rgb: 52,102,200; }
.r-SR  { --ac: #b87cf2; --ac2: #7b3fcf; --ac-rgb: 184,124,242; --ac2-rgb: 123,63,207; }
.r-SSR { --ac: #f4c656; --ac2: #e46a3a; --ac-rgb: 244,198,86; --ac2-rgb: 228,106,58; }
.r-UR  { --ac: #ff78aa; --ac2: #825aff; --ac-rgb: 255,120,170; --ac2-rgb: 130,90,255; }
.head {
  display: flex; align-items: center; gap: 0.9rem; padding: 1rem 1.1rem 0.9rem;
  background: linear-gradient(100deg, rgba(var(--ac2-rgb), 0.45), transparent 75%),
              repeating-linear-gradient(117deg, transparent 0 .85rem, rgba(var(--ac-rgb), .07) .85rem .94rem);
  border-bottom: 0.05rem solid rgba(255,255,255,0.08);
}
.portrait { background:white; border:.1rem solid var(--ac); border-radius:.9rem; padding:.35rem;
            object-fit:contain; width:12rem; height:12rem; }
.head .portrait { width:3.6rem; height:3.6rem; padding:.1rem; margin-left:auto; border-radius:.42rem; }
.visual { display:flex; align-items:center; justify-content:space-between; }
.visual svg { width:16.5rem; }
.card.maxed { border:.15rem solid #f4c656; }
.maxed .seal { color:#f4c656; font-size:1.3rem; margin-left:auto; white-space:nowrap; }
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
.p-R { background: #5aa0f0; } .p-SR { background: #b87cf2; }
.p-SSR { background: linear-gradient(135deg, #f4c656, #e46a3a); }
.p-UR { background: linear-gradient(135deg, #ff78aa, #825aff); }
.lv { font-size: 0.62rem; color: var(--ac); margin-left: 0.35rem; }
.cell .t { font-size: 0.5rem; margin-left: 0.2rem; opacity: 0.8; }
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

SUMMARY_TMPL = BASE_CSS + """
<div class="card r-{{ top }}">
  <div class="head"><div style="flex:1;overflow-wrap:anywhere">
    <div class="kicker">{{ kicker }}</div>
    <div class="name">{{ name|e }}</div>
  </div>{% if portrait %}<img class="portrait" src="{{ portrait }}" alt="{{ portrait_name|e }}">{% endif %}</div>
  {% for n in news %}<div class="extra">{{ n|e }}</div>{% endfor %}
  <div class="sec">
    <div style="font-weight:700;font-size:0.86rem">{{ caption }}</div>
    <div class="bar" style="margin-top:0.55rem"><i style="width:{{ pct }}%"></i></div>
  </div>
  {% for title, rows in sections %}
    <div class="sec">
      <div style="font-weight:700;color:var(--ac);font-size:0.8rem">{{ title }}</div>
      {% if comparisons and title in comparisons %}
      <div style="display:grid;grid-template-columns:repeat(5,1fr);gap:.32rem;margin-top:.5rem;text-align:center">
        {% for stat, old, new in comparisons[title] %}
        <div style="background:#ffffff0c;border-radius:.4rem;padding:.42rem 0;font-size:.76rem">
          {{ stat }}<br>
          <b style="font-size:.99rem;color:{{ '#8ce5c2' if new > old else '#ff9e93' if new < old else '#dfd9e3' }}">
            {{ old }} → {{ new }}
          </b>
        </div>
        {% endfor %}
      </div>
      {% else %}
      {% for line in rows %}<div style="font-size:0.76rem;margin-top:0.35rem">{{ line|e }}</div>{% endfor %}
      {% endif %}
    </div>
  {% endfor %}
  <div class="foot">{{ foot }}</div>
</div>
"""

QUOTE_TMPL = BASE_CSS + """
<div class="card r-{{ top }}">
  <div class="head"><div><div class="kicker">惠惠语录</div><div class="name">{{ variant }}</div></div></div>
  <div class="quote">「{{ line }}」</div>
</div>
"""

MEGUMI_TMPL = BASE_CSS + """
<div class="card r-{{ r.tier }} {{ 'maxed' if maxed }}"{% if bonded %} style="border:0.23rem double #f4c656"{% endif %}>
  <div class="head">
    <div class="badge">{{ r.tier }}</div>
    <div>
      <div class="kicker">{{ kicker }}</div>
      <div class="name">{{ r.variant }}</div>
      {% if tags %}<div class="tags">{% for t in tags %}<span class="tag">{{ t }}</span>{% endfor %}</div>{% endif %}
    </div>
    {% if maxed %}<span class="seal">◆ ◆ ◆</span>{% endif %}
  </div>
  {% if portrait %}
  <div class="sec visual">
    <img class="portrait" src="{{ portrait }}" alt="{{ r.variant|e }}">
    <svg viewBox="-250 -200 500 400" role="img" aria-label="五维">
      {% for ring in radar.rings %}
      <polygon points="{% for x,y in ring %}{{ x }},{{ y }} {% endfor %}" fill="none" stroke="#ffffff38" stroke-width="2"/>
      {% endfor %}
      {% for x,y in radar.rings[-1] %}
      <line x1="0" y1="0" x2="{{ x }}" y2="{{ y }}" stroke="#ffffff38" stroke-width="2"/>
      {% endfor %}
      <polygon points="{% for x,y in radar.vertices %}{{ x }},{{ y }} {% endfor %}" style="fill:var(--ac);fill-opacity:.35;stroke:var(--ac);stroke-width:4"/>
      {% for x,y in radar.vertices %}
      <circle cx="{{ x }}" cy="{{ y }}" r="6" fill="white"/>
      {% endfor %}
      {% for x,y in radar.labels %}
      {% set stat=stats[loop.index0] %}
      <text x="{{ x }}" y="{{ y }}" text-anchor="middle" dominant-baseline="central" font-size="29" font-weight="bold" fill="{{ '#ffda78' if stat.v == 10 else '#f8f5fa' }}">{{ stat.k }} {{ stat.v }}</text>
      {% endfor %}
    </svg>
  </div>
  {% else %}
  <div class="sec">
    {% for s in stats %}
    <div class="stat"><span class="k">{{ s.k }}</span><div class="bar"><i style="width: {{ s.v * 10 }}%"></i></div><span class="v">{{ s.v }}</span></div>
    {% endfor %}
  </div>
  {% endif %}
  {% if detail %}
  <div class="sec" style="display:grid;grid-template-columns:1.3fr repeat(5,1fr);text-align:center;gap:.4rem;font-size:.77rem">
    <span></span>{% for k,t,s,c in abilities %}<span style="opacity:.7">{{ k }}</span>{% endfor %}
    <span>天赋</span>{% for k,t,s,c in abilities %}<b>{{ t }}</b>{% endfor %}
    <span>种族值</span>{% for k,t,s,c in abilities %}<b>{{ s }}</b>{% endfor %}
    <b style="color:var(--ac)">战斗值</b>{% for k,t,s,c in abilities %}<b style="color:var(--ac)">{{ c }}</b>{% endfor %}
  </div>
  {% endif %}
  <div class="sec traits">
    {% if r.personality %}
      <div class="trait"><div class="k">性格 · {{ nature }}</div><div class="v">{{ r.personality }}</div></div>
    {% else %}
      <div class="trait locked"><div class="k">性格</div><div class="v">中性</div></div>
    {% endif %}
    {% if r.affection is not none %}
      <div class="trait"><div class="k">好感度 / 胆量</div><div class="v">{{ r.affection }}% / {{ r.courage }}%</div></div>
    {% else %}
      <div class="trait locked"><div class="k">好感度 / 胆量</div><div class="v">Lv.20 解锁</div></div>
    {% endif %}
    {% if r.burst is not none %}
      <div class="trait wide"><div class="k">潜能值</div>
        <div class="burst"><b>{{ r.burst }}</b><span>{{ burst_tier }}</span></div>
        <div class="meter"><i style="width: {{ r.burst }}%"></i></div></div>
    {% else %}
      <div class="trait wide locked"><div class="k">潜能值</div><div class="v">Lv.50 解锁</div></div>
    {% endif %}
  </div>
  {% if r.line %}<div class="quote">「{{ r.line }}」</div>{% endif %}
  {% if lore %}<div class="sec">
    <div class="subhead">档案</div>
    {% for it in lore %}<div class="lore {{ '' if it.unlocked else 'locked' }}"><b>{{ it.field }}</b>
      <span>{% if it.unlocked %}{{ it.text }}{% else %}达到 {{ it.need }} 解锁{% endif %}</span></div>{% endfor %}
  </div>{% endif %}
  {% for e in extras %}<div class="extra">{{ e }}</div>{% endfor %}
  <div class="foot"><span>{{ foot }}</span><span>{{ owner|e }}</span></div>
</div>
"""

COLLECTION_TMPL = BASE_CSS + """
<style>
.roster .row {
  grid-template-columns: 2.85rem 2.25rem minmax(0,1fr) repeat(5,2.28rem);
  gap: .15rem .28rem; padding: .36rem 0; font-variant-numeric: tabular-nums;
}
.roster .labels { color: rgba(243,236,244,.68); font-size: .68rem; }
.roster .number { text-align: center; font-weight: 700; }
.roster .selected { color: #ffd98a; background: #f4c65619; border-radius: .25rem; }
.roster .maximum { color: #ffd98a; }
.roster .partner { display: flex; align-items: center; padding-left: .18rem; }
.roster .partner b { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-weight: 500; }
.roster .lv { flex: none; }
.roster .note { grid-column: 3/-1; padding-left: .18rem; color: rgba(243,236,244,.7); }
.roster .card-id { overflow-wrap: anywhere; }
</style>
<div class="card r-{{ top }}">
  <div class="head"><div style="flex:1">
    <div class="kicker">{{ heading }}</div>
    <div class="name">{% if title %}<span class="title">【{{ title }}】</span>{% endif %}{{ owner|e }}</div>
    <div class="counts">{% for c in counts %}<div class="count"><b>{{ c.n }}</b><span>{{ c.r }}</span></div>{% endfor %}</div>
  </div></div>
  <div class="sec list roster">
    <div class="row labels"><span>编号</span><span class="number">稀有度</span><span style="padding-left:.18rem">伙伴 / 等级</span>
      {% for k in stat_names %}<span class="number{{ ' selected' if k == sort_stat }}">{{ k }}</span>{% endfor %}
    </div>
    {% for it in items %}
    <div class="row"><span class="muted card-id">#{{ it.id }}</span><span class="pill p-{{ it.tier }}">{{ it.tier }}</span>
      <span class="partner"><b>{{ it.variant }}</b><span class="lv">{{ it.level }}</span></span>
      {% for k in stat_names %}
      <span class="number{{ ' selected' if k == sort_stat }}{{ ' maximum' if it.stats[k] == 10 }}">{{ it.stats[k] }}</span>
      {% endfor %}
      {% if it.marks or it.status %}<span class="muted note">{{ it.marks }}{% if it.marks and it.status %} · {% endif %}{{ it.status }}</span>{% endif %}
    </div>
    {% endfor %}
  </div>
  <div class="foot"><span>{{ page_info }}</span><span>{{ hint }}</span></div>
</div>
"""


DEX_TMPL = BASE_CSS + """
<div class="card r-SR">
  <div class="head"><div style="flex:1">
    <div class="kicker">惠惠图鉴</div>
    <div class="name">{{ owner|e }}</div>
    <div class="muted">常驻 {{ got }} / {{ all }} · {{ completion }}%</div>
    <div class="progress"><i style="width: {{ completion }}%"></i></div>
  </div></div>
  {% for g in groups %}
  <div class="sec"><div class="subhead">{{ g.region }}{% if g.done %} · 已集齐{% endif %}</div><div class="grid">
    {% for v in g["items"] %}<div class="cell {{ 'on' if v.owned }}">{{ v.short }}<span class="t">{{ v.tier }}</span></div>{% endfor %}
  </div></div>
  {% endfor %}
  {% for f in festivals %}
  <div class="sec"><div class="subhead">{{ f.name }}</div><div class="grid">
    {% for v in f["items"] %}<div class="cell {{ 'on' if v.owned }}">{{ v.name }}<span class="t">{{ v.tier }}</span></div>{% endfor %}
  </div></div>
  {% endfor %}
  {% if hidden %}
  <div class="sec"><div class="subhead">隐藏款</div><div class="grid">
    {% for v in hidden %}<div class="cell {{ 'on' if v.owned }}">{{ v.name }}</div>{% endfor %}
  </div></div>
  {% endif %}
</div>
"""

TAVERN_TMPL = BASE_CSS + """
<style>
.tv .row { grid-template-columns: 1.4rem 2.4rem 1fr auto; }
.tv .no { font-weight: 900; color: rgba(243,236,244,0.45); }
.tv .row.sold { opacity: 0.4; }
.tv .ex { font-size: 0.56rem; color: #f4c656; margin-left: 0.35rem; }
.tv .right { text-align: right; }
.tv .price { font-weight: 800; font-size: 0.78rem; }
.tv .note { font-size: 0.58rem; color: rgba(243,236,244,0.55); }
.tv .note.new { color: #f4c656; }
</style>
<div class="card r-{{ top }}">
  <div class="head"><div style="flex:1">
    <div class="kicker">{{ kicker }}</div>
    <div class="name">惠惠酒馆</div>
    <div class="tags">{% for t in tags %}<span class="tag">{{ t }}</span>{% endfor %}</div>
  </div></div>
  {% if headline %}<div class="extra">{{ headline }}</div>{% endif %}
  <div class="sec list tv">
    {% for it in items %}
    <div class="row {{ it.state }}"><span class="no">{{ it.no }}</span><span class="pill p-{{ it.tier }}">{{ it.tier }}</span>
      <span>{{ it.variant }}{% if it.exclusive %}<span class="ex">酒馆专属</span>{% endif %}</span>
      <span class="right"><div class="price">{{ '已招募' if it.state == 'sold' else it.price ~ ' 结晶' }}</div>
      <div class="note {{ 'new' if it.state == 'new' }}">{{ it.note if it.state != 'sold' else '' }}</div></span></div>
    {% endfor %}
  </div>
  <div class="sec lines">
    {% for l in lines %}<div class="muted">{{ l }}</div>{% endfor %}
  </div>
  <div class="foot"><span>惠惠招募 栏位号 · 惠惠酒馆刷新</span><span>{{ owner|e }}</span></div>
</div>
"""

RANK_TMPL = BASE_CSS + """
<div class="card r-SSR">
  <div class="head"><div><div class="kicker">本群排行</div><div class="name">惠惠大陆冒险榜</div></div></div>
  <div class="sec list rank">
    <div class="row hdr"><span></span><span></span><span class="num">SSR</span><span class="num">图鉴</span><span class="num">满级</span></div>
    {% for r in rows %}
    <div class="row {{ 'top' if loop.index <= 3 }}"><span class="no">{{ loop.index }}</span>
      <span>{% if r.title %}<span class="title">【{{ r.title }}】</span>{% endif %}{{ (r.name or r.user_id)|e }}</span>
      <span class="num">{{ r.ssr }}</span><span class="num">{{ r.kinds }}</span><span class="num">{{ r.maxed }}</span></div>
    {% endfor %}
  </div>
</div>
"""


MAP_TMPL = BASE_CSS + """
<style>
.map { position: relative; margin: 0.9rem 1.1rem; border-radius: 0.6rem; overflow: hidden; background: #fff; }
.map img { display: block; width: 100%; }
.pin {
  position:absolute; transform:translate(-50%, -50%); white-space:nowrap; text-align:center;
  font-size:.79rem; color:#fffdee; font-weight:bold; -webkit-text-stroke:.13rem #1f2835; paint-order:stroke fill;
  text-shadow:0 .06rem .08rem #1f2835;
}
.pin.lock { color:#dde5ec; }
.pin.event { color:#ffd97d; }
.pin .flags { position:absolute; width:max-content; top:100%; left:50%; transform:translateX(-50%); }
.pin .flags span { display:block; margin:.05rem auto; font-size:.52rem; width:max-content;
  padding:.02rem .32rem; border:.04rem solid white; border-radius:1rem; background:#1f2835; color:white;
  text-shadow:none; -webkit-text-stroke:0; }
.pin .flags .harvest { color:#1f2835; background:#ffd97d; }
.pin .flags .work { background:#2263a9; }
.pin .flags .ready { background:#c74921; }
.legend { display: grid; grid-template-columns: 1fr 1fr; gap: 0.35rem 0.8rem; }
.lg { font-size: 0.66rem; display: flex; justify-content: space-between; gap: 0.4rem;
      padding: 0.3rem 0.45rem; border-radius: 0.4rem; background: rgba(255,255,255,0.04); }
.lg.lock { opacity: 0.5; }
.lg b { font-weight: 700; }
</style>
<div class="card r-SSR">
  <div class="head"><div style="flex:1">
    <div class="kicker">惠惠大陆地图</div>
    <div class="name">{{ owner|e }}</div>
    <div class="muted">已探索 {{ open_count }} / {{ total }} · 累计派遣成功 {{ success }} 次</div>
    <div class="progress"><i style="width: {{ (open_count * 100 / total) | round(1) }}%"></i></div>
  </div></div>
  <div class="map">
    {% if map_uri %}<img src="{{ map_uri }}">{% endif %}
    {% for r in regions %}
    <div class="pin {{ 'open' if r.open else 'lock' }} {{ 'event' if r.event }}" style="left: {{ r.px }}%; top: {{ r.py }}%">
      {{ r.short }}
      <div class="flags">
        {% if not r.open %}<span>{{ r.unlock }} 次解锁</span>{% endif %}
        {% if r.event %}<span class="harvest">丰收日</span>{% endif %}
        {% if r.visitors %}<span class="work {{ 'ready' if r.ready }}">{{ '待收获' if r.ready else '派遣中' }} {% if r.ready and r.ready < r.visitors %}{{ r.ready }}/{% endif %}{{ r.visitors }}</span>{% endif %}
      </div>
    </div>
    {% endfor %}
  </div>
  {% for line in dispatches %}<div class="extra">{{ line|e }}</div>{% endfor %}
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
<div class="card r-{{ r.tier }} {{ 'maxed' if maxed }}">
  <div class="head">
    <div class="badge">{{ r.tier }}</div>
    <div>
      <div class="kicker">{{ kicker }}</div>
      <div class="name">{{ r.variant }}</div>
      {% if tags %}<div class="tags">{% for t in tags %}<span class="tag">{{ t }}</span>{% endfor %}</div>{% endif %}
    </div>
    {% if portrait %}<img class="portrait" src="{{ portrait }}" alt="{{ portrait_name|e }}">{% endif %}
  </div>
  <div class="sec"><div class="mgrid">
    {% for it in items %}
    <div class="mcell {{ 'hi' if it.hi }}"><span class="pill p-{{ it.tier }}">{{ it.tier }}</span>
      <span>{{ it.variant }}</span>{% if it.note %}<span class="mnote">{{ it.note }}</span>{% endif %}</div>
    {% endfor %}
  </div></div>
  <div class="sec"><div class="counts">{% for c in counts %}<div class="count"><b>{{ c.n }}</b><span>{{ c.r }}</span></div>{% endfor %}</div></div>
  {% for e in extras %}<div class="extra">{{ e }}</div>{% endfor %}
  <div class="foot"><span>{{ foot }}</span><span>{{ owner|e }}</span></div>
</div>
"""


DOMAIN_TMPL = BASE_CSS + """
<style>
.bstate { font-size: 0.58rem; font-weight: 800; text-align: center; padding: 0.12rem 0; border-radius: 0.3rem; }
.s-done { background: #f4c656; color: #1a1220; }
.s-current { background: rgba(244,198,86,0.22); color: #f4c656; border: 0.04rem solid rgba(244,198,86,0.6); }
.s-todo { background: rgba(255,255,255,0.06); color: rgba(243,236,244,0.45); }
.blist .row { grid-template-columns: 3.2rem 1fr auto; }
.blist .row.todo { opacity: 0.6; }
.cur b { font-size: 1.05rem; }
.cur .nums { display: flex; justify-content: space-between; font-size: 0.68rem; margin-top: 0.35rem; }
.lines div { font-size: 0.7rem; margin: 0.2rem 0; }
.dr .row { grid-template-columns: 1.6rem 1fr auto; }
.dr .no { font-weight: 900; color: rgba(243,236,244,0.45); }
.dr .row.top .no { color: #f4c656; }
</style>
<div class="card r-SSR">
  <div class="head"><div style="flex:1">
    <div class="kicker">{{ kicker }}</div>
    <div class="name">{{ name }}</div>
    <div class="tags">{% for t in tags %}<span class="tag">{{ t }}</span>{% endfor %}</div>
  </div></div>
  {% for n in news %}<div class="extra">{{ n }}</div>{% endfor %}
  {% if current %}<div class="sec cur">
    <div class="subhead">正在建造</div>
    <b>{{ current.title }}</b>
    <div class="progress"><i style="width: {{ current.pct }}%"></i></div>
    <div class="nums"><span>{{ current.progress }} / {{ current.cost }}（{{ current.pct }}%）</span><span class="muted">{{ eta }}</span></div>
    <div class="muted">建成后：{{ current.effect }}</div>
  </div>{% endif %}
  <div class="sec list blist">
    {% for b in buildings %}
    <div class="row {{ b.state }}"><span class="bstate s-{{ b.state }}">{{ state_label[b.state] }}</span>
      <span>{{ b.title }}</span><span class="muted">{{ b.effect }}</span></div>
    {% endfor %}
  </div>
  <div class="sec lines">
    {% for l in mine %}<div>{{ l }}</div>{% endfor %}
  </div>
  {% if rows %}<div class="sec list dr">
    <div class="subhead">贡献榜</div>
    {% for r in rows %}<div class="row {{ 'top' if loop.index <= 3 }}"><span class="no">{{ loop.index }}</span>
      <span>{{ r.name }}</span><span>{{ r.points }}</span></div>{% endfor %}
  </div>{% endif %}
  <div class="foot"><span>{{ foot }}</span><span>{{ owner|e }}</span></div>
</div>
"""

DOMAIN_STATE = {"done": "已建成", "current": "建造中", "todo": "未开工"}


def _domain_data(d: dict) -> dict:
    """领域卡：把 service 给的数据整理成卡片上的几块文字。"""
    tags = [f"已建成 {d['done']}/{d['total']}", f"建筑工 {d['workers']} 只", f"每小时 +{d['rate']:g}"]
    c = d["current"]
    eta = ""
    if c:
        eta = f"按当前速度约 {c['eta']}后建成" if c["eta"] else "还没有建筑工"
    mine = []
    if d["bonuses"]:
        mine.append("全群加成：" + " · ".join(d["bonuses"]))
    if d["slots"]:
        names = "  ".join(f"#{m['id']} {m['variant']}（每小时 +{m['rate']:g}）" for m in d["mine"]) or "无"
        mine.append(f"你的建筑工 {len(d['mine'])}/{d['slots']}：{names}")
    mine.append(d["prosperity"])
    activity = "共建" if c else "维护"
    mine.append(f"今日{activity}：{'已完成' if d['cobuilt'] else '还没做'} · 你累计贡献 {d['my_points']}")
    if d.get("upcoming"):
        mine.insert(0, "接下来：" + " → ".join(d["upcoming"]))
    news = [n.replace("🎉 ", "").replace("🎁 ", "").replace("🏰 ", "") for n in d.get("news") or []]
    return {
        "kicker": "本群惠惠领域" + (f" · 主基地 LV.{d['base'].split('LV.')[1].split()[0]}" if "LV." in d["base"] else ""),
        "name": d["base_name"] or "惠惠领域（施工中）", "tags": tags, "news": news,
        "current": c, "eta": eta, "buildings": d["buildings"], "state_label": DOMAIN_STATE,
        "mine": mine, "rows": d["rows"], "owner": d["owner"], "top": "SSR",
        "foot": "惠惠扩建 · 惠惠自动建造 · 惠惠周常" if c else "惠惠维护 · 惠惠周常 · 惠惠纪念馆",
    }


def _tavern_data(d: dict) -> dict:
    tiers = [it["tier"] for it in d["items"] if it["state"] != "sold"]
    top = max(tiers, key=TIERS.index, default="SR")
    lines = [tavern_foot(d), f"每个栏位：{d['rates']}"]
    if d.get("exclusive"):
        lines.append(f"酒馆专属：{d['exclusive']}")
    return dict(d, top=top, kicker=f"惠惠领域 · 惠惠酒馆 LV.{d['level']}", lines=lines,
                tags=[f"结晶 {d['crystals']}", f"{len(d['items'])} 个栏位",
                      f"免费刷新 {d['free_left']}/{d['free_total']}"])


def _multi_data(d: dict) -> dict:
    best = d["best"]["result"]
    data = _megumi_data(best)
    if d["best"].get("letter"):
        data["tags"][0] = "同款邀请函"
    items = []
    for it in d["items"]:
        notes = ["新图鉴" if it["first"] and it["outcome"] == "new" else multi_note(it)]
        for flag, label in (("hidden", "隐藏款"), ("wished", "心愿"), ("pity", "保底"),
                            ("fest_forced", "限定保底"), ("ten_guard", "十连保底"), ("gift", "收集器赠送")):
            if it.get(flag):
                notes.append(label)
        if it["festival"]:
            notes.append(it["festival"])
        items.append({"tier": it["tier"], "level": it["level"], "variant": it["variant"], "note": " · ".join(notes),
                      "hi": it["tier"] in ("SSR", "UR") or bool(it["festival"]) or it["hidden"]})
    summary = multi_summary(d)
    clean = lambda t: (t.replace("📜 ", "").replace("🏅 ", "").replace("💡 ", "").replace("✅ ", "")
                       .replace("🎉 ", "").replace("⭐", "★"))
    extras = [clean(x) for x in summary[1:] if x.startswith(("📜", "🏅", "💡", "✅", "🎉"))]
    extras.extend(clean(x) for x in d.get("news", []) if clean(x) not in extras)
    foot = next((x for x in summary[1:] if "距保底" in x or "今日剩余" in x), "")
    where = f" · {d['best']['region']}" if d["best"].get("region") else ""
    data.update(
        kicker=("十连最佳" if d["ten"] else f"{d['n']} 连最佳") + (f"（+{d['extra']} 赠送）" if d.get("extra") else "")
        + where,
        items=items, counts=tier_counts(d["counts"]),
        extras=extras, foot=foot, owner=d["owner"],
    )
    return data


def tier_counts(counts: dict) -> list[dict]:
    """UR/SSR/SR/R 各几只；UR 是 0 时不显示。"""
    return [{"r": t, "n": counts.get(t, 0)} for t in reversed(TIERS) if t != "UR" or counts.get(t)]


def _megumi_data(r: DrawResult) -> dict:
    tags = [f"{r.label} · {r.form}"]
    if r.hidden:
        tags.append("隐藏款")
    if r.festival:
        tags.append(r.festival)
    if r.wished:
        tags.append("心愿达成")
    if r.pity_triggered:
        tags.append("保底")
    species, combat = r.species, r.combat
    return {
        "nature": partners.nature_text(r.personality),
        "abilities": [(k, r.stats[k], species[k], combat[k]) for k in STAT_NAMES],
        "r": r.to_dict(), "burst_tier": (r.burst_tier or "").replace("⭐", "★"),
        "portrait_name": r.portrait, "radar": radar.geometry(r.stats), "maxed": r.maxed,
        "stats": [{"k": k, "v": r.stats.get(k, 0)} for k in STAT_NAMES], "tags": tags,
    }


def _build(reply: Reply) -> tuple[str, dict] | None:
    """返回 (模板, 数据)；不适合出图的返回 None，调用方改用文字。"""
    d = reply.data
    match reply.kind:
        case "profile" | "research" | "boss" | "voices" | "town":
            return SUMMARY_TMPL, d
        case "quote":
            return QUOTE_TMPL, d
        case "draw":
            if d.get("compact"):
                return None
            card = d["result"]
            if d["outcome"] == "letter":
                short = card.variant.removesuffix("惠惠")
                return SUMMARY_TMPL, dict(
                    name=f"{card.variant} · 邀请函 +1", top=card.tier, portrait_name=card.portrait,
                    kicker=f"{d.get('source', '惠惠大陆')} · {card.tier} · 重逢",
                    caption=f"已有伙伴 #{d['id']} {card.label} · {card.form}", pct=card.lv,
                    news=[line.lstrip("🏅🎁🎉✅💡 ") for line in draw_extras(d)],
                    sections=[("使用邀请函", [f"惠惠邀请 {short} · 招募一只独立的新伙伴",
                                             f"惠惠转化 {short} · 换取结晶"])], foot=draw_footer(d))
            data = _megumi_data(card)
            kicker = (f"你在{d['region']}" if d.get("region") else "你从惠惠大陆") + "抓到了"
            if d.get("source"):
                kicker = f"你在{d['source']}招募了"
            data.update(kicker=kicker, foot=draw_footer(d), owner=d["owner"],
                        extras=[e.replace("📖 ", "").replace("🏅 ", "").replace("💡 ", "").replace("📜 ", "").replace("✅ ", "").replace("🎉 ", "").replace("🎁 ", "").replace("⬆ ", "").replace("⭐", "★")
                                for e in draw_extras(d)])
            return MEGUMI_TMPL, data
        case "detail":
            data = _megumi_data(d["result"])
            extras = [d["headline"]] if d.get("headline") else []
            extras.extend(d.get("growth", []))
            data["bonded"] = d.get("bonded", False)
            data["detail"] = True
            extras += [f"解锁成就【{a['name']}】，奖励 {a['reward']} 结晶" for a in d.get("achievements") or []]
            kicker = f"#{d['id']}" + (f" · 故乡 {d['region']}" if d.get("region") else "")
            data.update(kicker=kicker, owner=f"主人：{d['owner']}", extras=extras, lore=d.get("lore") or [],
                        foot=d.get("status") or "")
            return MEGUMI_TMPL, data
        case "collection":
            if not d["total"]:
                return None
            top = next((t for t in reversed(TIERS) if d["counts"].get(t)), "R")
            counts = [{"r": t, "n": d["counts"].get(t, 0)} for t in reversed(TIERS)]
            return COLLECTION_TMPL, {**d, "counts": counts, "top": top}
        case "dex":
            return DEX_TMPL, dict(d, completion=round(100 * d["got"] / max(1, d["all"]), 1))
        case "multi":
            return MULTI_TMPL, _multi_data(d)
        case "ranking":
            if not d["rows"]:
                return None
            return RANK_TMPL, d
        case "domain":
            return DOMAIN_TMPL, _domain_data(d)
        case "tavern":
            return TAVERN_TMPL, _tavern_data(d)
        case "map":
            regions = [dict(r, short=r["name"].removeprefix("惠惠大陆").removeprefix("惠惠"),
                            px=round(r["x"] * 100 / MAP_W, 2), py=round(r["y"] * 100 / MAP_H, 2),
                            mult=f"{r['mult']:g}") for r in d["regions"]]
            return MAP_TMPL, dict(d, regions=regions, map_uri=map_data_uri(),
                                  regions_sorted=sorted(regions, key=lambda r: r["unlock"]))
    return None


def build(reply: Reply, *, include_art=True) -> tuple[str, dict] | None:
    built = _build(reply)
    if not built:
        return None
    template, data = built
    if name := data.get("portrait_name"):
        uri = portraits.bundled_uri(name) if include_art else ""
        data = dict(data, portrait=uri)
    return template, data
