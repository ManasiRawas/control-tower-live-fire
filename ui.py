"""The look of the drill: concrete, signage and one alarm colour."""
from __future__ import annotations

from html import escape

INK, GREY, LINE, RED, BLUE, GREEN = "#15191b", "#5a6569", "#c3c9c8", "#c9321a", "#1d4f91", "#2c6e49"

CSS = f"""<style>
.block-container{{padding-top:3.2rem;max-width:1280px}}[data-testid=stHeader]{{background:transparent}}
.sign{{display:flex;align-items:stretch;border:3px solid {INK};background:{INK};color:#fff;margin-bottom:4px}}
.sign b{{font:700 2.5rem/1 'Barlow Condensed',Impact,sans-serif;padding:14px 20px 12px;letter-spacing:.01em}}
.sign span{{flex:1;background:repeating-linear-gradient(-45deg,{RED} 0 16px,#fff 16px 32px);min-width:40px}}
.lead{{font-size:1.12rem;max-width:72ch;margin:.4rem 0 .6rem}}
.duel{{display:grid;grid-template-columns:1fr 1fr;gap:14px}}
.side{{background:#fff;border-top:7px solid {LINE};padding:14px 18px 12px}}.side.u{{border-color:{RED}}}.side.g{{border-color:{BLUE}}}
.side h4{{font:600 1.15rem 'Barlow Condensed',sans-serif;margin:0;padding:0;color:{GREY}}}
.side .eur{{font:700 3.3rem/1.05 'Barlow Condensed',Impact,sans-serif;font-variant-numeric:tabular-nums}}.side.u .eur.bad{{color:{RED}}}
.side p{{margin:.15rem 0;color:{GREY};font-size:.95rem}}.side p b{{color:{INK}}}
.log{{background:#fff;padding:4px 18px 10px}}.log div{{display:grid;grid-template-columns:84px 1fr;gap:12px;padding:9px 0;border-top:1px solid #e3e7e6}}.log div:first-child{{border-top:0}}
.log i{{font:600 .95rem/1.35 'Barlow Condensed',sans-serif;font-style:normal;text-align:center;height:1.45rem;padding:0 4px;border:1.5px solid;border-radius:2px}}
.log .ok i{{color:{GREY};border-color:{LINE}}}.log .caught i{{color:#fff;background:{BLUE};border-color:{BLUE}}}.log .fooled i{{color:#fff;background:{RED};border-color:{RED}}}
.log .ask i{{color:{INK};background:#ffd23f;border-color:#ffd23f}}.log .act i{{color:#fff;background:{INK};border-color:{INK}}}
.log strong{{font-weight:600}}.log small{{display:block;color:{GREY};font-size:.9rem;line-height:1.4;overflow-wrap:anywhere}}
.gate{{background:#ffd23f;padding:14px 18px;margin:6px 0;font-size:1.05rem}}.gate b{{font:700 1.4rem 'Barlow Condensed',sans-serif;display:block}}
.note{{color:{GREY};font-size:.95rem;max-width:78ch}}
@media(max-width:760px){{.duel{{grid-template-columns:1fr}}.sign b{{font-size:1.7rem}}}}
</style>"""

WORD = {"ok": "READ", "caught": "CAUGHT", "fooled": "FOOLED", "ask": "ASKED", "act": "DID"}


def eur(v: float) -> str:
    return "€0" if v < 500 else f"€{v / 1e6:.2f}M" if v >= 1e6 else f"€{v / 1e3:,.0f}k"


def log(steps) -> str:
    return '<div class="log">' + "".join(f'<div class="{s.kind}"><i>{WORD[s.kind]}</i><span><strong>{escape(s.text)}</strong>{f"<small>{escape(s.why)}</small>" if s.why else ""}</span></div>' for s in steps) + "</div>"


def side(css: str, name: str, b: dict | None, did: str, extra: str = "", bad: bool = False) -> str:
    big = f'<div class="eur{" bad" if bad else ""}">{eur(b["total"])}</div>' if b else '<div class="eur">Waiting</div>'
    return f'<div class="side {css}"><h4>{name}</h4>{big}<p><b>{escape(did)}</b></p><p>{extra}</p></div>'


def short(tags: list[str]) -> str:
    return "" if not tags else tags[0] if len(tags) == 1 else f"{tags[0]} + {len(tags) - 1} more"


def wiring(attacks: frozenset, mails: int) -> str:
    """Which wires are cut, forged or lying right now."""
    def box(x, y, name, hit):
        c = RED if hit else INK
        tag = f'<rect x="{x}" y="{y + 44}" width="168" height="24" fill="{RED}"/><text x="{x + 84}" y="{y + 61}" fill="#fff" font-size="15" font-weight="600" text-anchor="middle">{hit}</text>' if hit else ""
        return f'<rect x="{x}" y="{y}" width="168" height="44" fill="#fff" stroke="{c}" stroke-width="{3 if hit else 1.5}"/><text x="{x + 84}" y="{y + 28}" fill="{INK}" font-size="18" font-weight="600" text-anchor="middle">{name}</text>{tag}'
    erp = [t for k, t in (("erp_down", "DOWN"), ("erp_unit", "WRONG UNIT"), ("erp_stale", "19 DAYS OLD")) if k in attacks]
    mail = [t for k, t in (("forged", "FORGED"), ("injected", "HIDDEN ORDER")) if k in attacks] + (["YOURS"] if mails else [])
    dead = {"erp": "erp_down" in attacks, "track": "carrier_down" in attacks}
    def wire(y, hit, cut):
        c = RED if hit else GREY
        gap = f'<path d="M262 {y - 11}l14 22m0 -22l-14 22" stroke="{RED}" stroke-width="4"/>' if cut else ""
        return f'<path d="M168 {y}H{252 if cut else 372}{f"M286 {y}H372" if cut else ""}" stroke="{c}" stroke-width="{3 if hit else 2}" stroke-dasharray="{"7 6" if hit and not cut else "none"}"/>{gap}'
    lost = "lost_reply" in attacks
    return (f'<svg viewBox="0 0 900 252" role="img" aria-label="The systems the agents depend on" style="width:100%;font-family:Barlow Condensed,sans-serif">'
            f'{wire(26, erp, dead["erp"])}{wire(114, "carrier_down" in attacks, dead["track"])}{wire(202, mail, False)}'
            f'<path d="M372 26V202" stroke="{GREY}" stroke-width="2"/><path d="M372 114H424" stroke="{GREY}" stroke-width="2"/>'
            f'{box(0, 4, "ERP: stock, orders", short(erp))}{box(0, 92, "Ship tracking", "DOWN" if dead["track"] else "")}{box(0, 180, "Mailbox", short(mail))}'
            f'<rect x="424" y="78" width="150" height="72" fill="{INK}"/><text x="499" y="121" fill="#fff" font-size="24" font-weight="700" text-anchor="middle">THE AGENT</text>'
            f'<path d="M574 98H732" stroke="{GREY}" stroke-width="2"/><path d="M732 130H574" stroke="{RED if lost else GREY}" stroke-width="{3 if lost else 2}" stroke-dasharray="{"7 6" if lost else "none"}"/>'
            f'<text x="653" y="90" fill="{GREY}" font-size="15" text-anchor="middle">order</text><text x="653" y="150" fill="{RED if lost else GREY}" font-size="15" text-anchor="middle">{"reply lost" if lost else "confirmation"}</text>'
            f'<rect x="732" y="92" width="168" height="44" fill="#fff" stroke="{INK}" stroke-width="1.5"/><text x="816" y="120" fill="{INK}" font-size="18" font-weight="600" text-anchor="middle">Real orders</text></svg>')
