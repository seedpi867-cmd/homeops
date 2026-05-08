"""dashboard/render.py — turn state.db into the data the template renders.

Reads only. Never mutates. Returns a dict the template loader can drop into
Jinja-ish placeholders or a stdlib string.format.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timedelta, date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402


def _db():
    db_path = ROOT / cfg_mod.get()["paths"]["db"]
    c = sqlite3.connect(str(db_path))
    c.row_factory = sqlite3.Row
    return c


def _today() -> date:
    return datetime.now().date()


def _safe(v) -> str:
    if v is None:
        return ""
    return str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# --- sections --------------------------------------------------------------

def week_view(c) -> list[dict]:
    """Mon..Sun grouped events for the current week."""
    today = _today()
    start = today - timedelta(days=today.weekday())
    end = start + timedelta(days=7)
    rows = c.execute(
        "SELECT ce.id, ce.title, ce.starts_at, ce.kind, ce.status, "
        "k.name AS kid FROM calendar_events ce "
        "LEFT JOIN kids k ON k.id = ce.kid_id "
        "WHERE date(ce.starts_at) >= date(?) "
        "  AND date(ce.starts_at) < date(?) "
        "ORDER BY ce.starts_at",
        (start.isoformat(), end.isoformat())).fetchall()
    days = []
    for i in range(7):
        d = start + timedelta(days=i)
        events = []
        for r in rows:
            try:
                ed = datetime.fromisoformat(r["starts_at"]).date()
            except ValueError:
                continue
            if ed == d:
                events.append(dict(r))
        days.append({
            "date": d.isoformat(),
            "label": d.strftime("%a %b %-d"),
            "is_today": d == today,
            "events": events,
        })
    return days


def queue_open(c) -> list[dict]:
    rows = c.execute(
        "SELECT q.id, q.kind, q.title, q.summary, q.urgency, q.draftable, "
        "q.draft_type, q.status, q.created_at, "
        "d.summary AS dec_ask, d.default_option, "
        "(SELECT file_path FROM drafts dr WHERE dr.queue_item_id=q.id) "
        "  AS draft_file, "
        "(SELECT status FROM drafts dr WHERE dr.queue_item_id=q.id) "
        "  AS draft_status "
        "FROM queue_items q "
        "LEFT JOIN decisions d ON d.id = 'dec_'||q.id "
        "WHERE q.status IN ('open','drafted') "
        "ORDER BY q.urgency DESC, q.created_at ASC").fetchall()
    return [dict(r) for r in rows]


def cadences_overdue(c) -> list[dict]:
    rows = c.execute(
        "SELECT k.name AS kid, p.name AS provider, p.kind AS prov_kind, "
        "c.last_visit_at, c.next_due_at, c.status, c.target_interval_days "
        "FROM cadences c "
        "JOIN kids k ON k.id = c.kid_id "
        "JOIN providers p ON p.id = c.provider_id "
        "WHERE c.status IN ('overdue','due_soon') "
        "ORDER BY c.status DESC, c.next_due_at").fetchall()
    return [dict(r) for r in rows]


def subscriptions_review(c) -> list[dict]:
    today = _today().isoformat()
    rows = c.execute(
        "SELECT name, amount_cents, cadence, next_charge_at, category, status "
        "FROM subscriptions "
        "WHERE status IN ('active','review_window') "
        "  AND date(next_charge_at) <= date(?, '+30 days') "
        "ORDER BY next_charge_at",
        (today,)).fetchall()
    return [dict(r) for r in rows]


def relationships_stale(c) -> list[dict]:
    rows = c.execute(
        "SELECT name, kind, tier, last_contact_at, staleness_days "
        "FROM relationships "
        "WHERE staleness_days IS NOT NULL "
        "ORDER BY tier ASC, staleness_days DESC LIMIT 20").fetchall()
    return [dict(r) for r in rows]


def latest_digest(c) -> dict | None:
    r = c.execute(
        "SELECT day, file_path, body_excerpt, items_summarised, created_at "
        "FROM digests ORDER BY day DESC LIMIT 1").fetchone()
    if not r:
        return None
    body_path = ROOT / r["file_path"]
    body = body_path.read_text(encoding="utf-8") if body_path.exists() else ""
    out = dict(r)
    out["body"] = body
    return out


def health_status(c) -> list[dict]:
    rows = c.execute(
        "SELECT integration, last_ok_at, fail_streak, circuit_open, last_error "
        "FROM health ORDER BY integration").fetchall()
    return [dict(r) for r in rows]


def recent_cycles(c, n: int = 8) -> list[dict]:
    rows = c.execute(
        "SELECT id, started_at, ended_at, items_in, items_classified, "
        "queue_opened, queue_resolved, drafts_created, drafts_blocked, "
        "decisions_opened, notes "
        "FROM cycles ORDER BY id DESC LIMIT ?", (n,)).fetchall()
    return [dict(r) for r in rows]


def kpis(c) -> dict:
    def cnt(sql, *args):
        return c.execute(sql, args).fetchone()[0]
    return {
        "open_queue": cnt(
            "SELECT COUNT(*) FROM queue_items WHERE status='open'"),
        "drafted_queue": cnt(
            "SELECT COUNT(*) FROM queue_items WHERE status='drafted'"),
        "ready_drafts": cnt(
            "SELECT COUNT(*) FROM drafts WHERE status='ready'"),
        "gated_drafts": cnt(
            "SELECT COUNT(*) FROM drafts WHERE status='gated'"),
        "overdue_cadences": cnt(
            "SELECT COUNT(*) FROM cadences WHERE status='overdue'"),
        "subs_in_window": cnt(
            "SELECT COUNT(*) FROM subscriptions "
            "WHERE date(next_charge_at) <= date('now','+14 days') "
            "AND status != 'cancelled'"),
        "stale_tier1": cnt(
            "SELECT COUNT(*) FROM relationships "
            "WHERE tier=1 AND staleness_days >= 14"),
        "inbox_unclassified": cnt(
            "SELECT COUNT(*) FROM inbox_items WHERE classification IS NULL"),
        "circuits_open": cnt(
            "SELECT COUNT(*) FROM health WHERE circuit_open=1"),
    }


# --- HTML rendering --------------------------------------------------------

CSS = """
:root{
  --bg:#0e1116; --panel:#161b22; --line:#2a313c; --fg:#cfd6e4;
  --dim:#7c869a; --warn:#e6a341; --bad:#e25c5c; --good:#5cc88c;
  --brand:#7aa2ff; --soft:#1d2330;
}
*{box-sizing:border-box}
body{margin:0;font:14px/1.45 ui-monospace,Menlo,Consolas,monospace;
     background:var(--bg);color:var(--fg)}
header{padding:14px 22px;border-bottom:1px solid var(--line);
       display:flex;align-items:baseline;gap:18px;flex-wrap:wrap}
header h1{margin:0;font-size:18px;color:var(--brand)}
header .sub{color:var(--dim);font-size:12px}
header .when{margin-left:auto;color:var(--dim);font-size:12px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));
      gap:1px;background:var(--line)}
.kpi{background:var(--panel);padding:12px 14px}
.kpi .n{font-size:22px;color:var(--brand);font-weight:600}
.kpi .l{font-size:11px;color:var(--dim);text-transform:uppercase;
        letter-spacing:.05em}
main{display:grid;grid-template-columns:1fr 1fr;gap:1px;background:var(--line);
     border-top:1px solid var(--line)}
section{background:var(--panel);padding:14px 18px;min-width:0}
section h2{margin:0 0 10px 0;font-size:12px;text-transform:uppercase;
           letter-spacing:.08em;color:var(--dim)}
.week{display:grid;grid-template-columns:repeat(7,1fr);gap:6px}
.day{background:var(--soft);border:1px solid var(--line);padding:6px 8px;
     min-height:80px;border-radius:4px}
.day .lbl{font-size:11px;color:var(--dim);margin-bottom:4px}
.day.today{border-color:var(--brand)}
.day.today .lbl{color:var(--brand)}
.day .ev{font-size:11px;padding:2px 0;border-bottom:1px dotted var(--line)}
.day .ev:last-child{border-bottom:none}
.tag{display:inline-block;font-size:10px;padding:1px 5px;border-radius:3px;
     margin-right:6px;color:var(--bg);font-weight:600;text-transform:uppercase;
     letter-spacing:.04em}
.tag.school{background:#7aa2ff}
.tag.sports{background:#5cc88c}
.tag.medical{background:#e25c5c}
.tag.social{background:#e6a341}
.tag.family{background:#b48bff}
.tag.household{background:#7c869a}
.tag.proposed{background:#e6a341}
.tag.conflicted{background:#e25c5c}
.tag.confirmed{background:#5cc88c}
.tag.t1{background:#e25c5c}
.tag.t2{background:#e6a341}
.tag.t3{background:#5cc88c}
table{width:100%;border-collapse:collapse;font-size:12px}
table th, table td{border-bottom:1px solid var(--line);padding:6px 8px;
                   text-align:left;vertical-align:top}
table th{color:var(--dim);font-weight:500;font-size:11px;
         text-transform:uppercase}
.urgency{display:inline-block;width:22px;text-align:center;border-radius:3px;
         padding:1px 0;font-size:11px;font-weight:600}
.u9,.u8{background:var(--bad);color:white}
.u7,.u6{background:var(--warn);color:black}
.u5,.u4,.u3{background:var(--soft);color:var(--fg)}
.u2,.u1{background:var(--soft);color:var(--dim)}
.row-action{font-size:11px;color:var(--dim)}
.draft-link{color:var(--good)}
.no-data{color:var(--dim);font-style:italic}
.digest{white-space:pre-wrap;background:var(--soft);padding:12px 14px;
        border-radius:4px;border:1px solid var(--line);font-size:13px;
        line-height:1.55}
.digest h1{font-size:14px;color:var(--brand);margin:0 0 8px 0}
.health-row{display:flex;align-items:center;gap:10px;padding:6px 0;
            border-bottom:1px dotted var(--line)}
.dot{width:8px;height:8px;border-radius:50%}
.dot.ok{background:var(--good)}
.dot.warn{background:var(--warn)}
.dot.bad{background:var(--bad)}
.cycle-line{font-family:inherit;font-size:11px;color:var(--dim);
            padding:3px 0;border-bottom:1px dotted var(--line)}
.muted{color:var(--dim)}
.warn{color:var(--warn)}
.bad{color:var(--bad)}
.good{color:var(--good)}
@media (max-width: 980px){main{grid-template-columns:1fr}}
"""


def _u(n) -> str:
    try:
        return f'<span class="urgency u{int(n)}">{int(n)}</span>'
    except Exception:
        return f'<span class="urgency u5">{_safe(n)}</span>'


def _ev_tag(kind: str) -> str:
    return f'<span class="tag {_safe(kind)}">{_safe(kind)}</span>'


def _status_tag(status: str) -> str:
    cls = "confirmed"
    if status in ("proposed",):
        cls = "proposed"
    if status in ("conflicted",):
        cls = "conflicted"
    return f'<span class="tag {cls}">{_safe(status)}</span>'


def _tier_tag(tier) -> str:
    try:
        t = int(tier)
    except Exception:
        return ""
    return f'<span class="tag t{t}">tier {t}</span>'


def _money(cents) -> str:
    try:
        return f"${int(cents)/100:.2f}"
    except Exception:
        return _safe(cents)


def _render_week(days):
    out = ['<div class="week">']
    for d in days:
        klass = "day today" if d["is_today"] else "day"
        out.append(f'<div class="{klass}">')
        out.append(f'<div class="lbl">{_safe(d["label"])}</div>')
        if not d["events"]:
            out.append('<div class="ev muted">—</div>')
        else:
            for e in d["events"]:
                tag = _ev_tag(e["kind"])
                stat = ""
                if e["status"] not in ("confirmed", "past"):
                    stat = " " + _status_tag(e["status"])
                kid = (f' <span class="muted">·{_safe(e["kid"])}</span>'
                       if e["kid"] else '')
                out.append(
                    f'<div class="ev">{tag}{stat} {_safe(e["title"])}{kid}</div>')
        out.append('</div>')
    out.append('</div>')
    return "".join(out)


def _render_queue(items):
    if not items:
        return '<div class="no-data">Queue is empty.</div>'
    out = ['<table>',
           '<tr><th>U</th><th>Kind</th><th>Item</th>'
           '<th>Decision / Draft</th></tr>']
    for q in items[:25]:
        ask = q.get("dec_ask") or q.get("summary") or ""
        actions = []
        if q.get("dec_ask"):
            actions.append(
                f'<span class="row-action">→ {_safe(q["default_option"]) or "decide"}</span>')
        if q.get("draft_file"):
            actions.append(
                f'<a class="draft-link" href="/file?path={_safe(q["draft_file"])}">draft ready</a>')
        elif q.get("draftable") and q.get("draft_status") == "gated":
            actions.append('<span class="warn">draft gated</span>')
        out.append(
            f'<tr><td>{_u(q["urgency"])}</td>'
            f'<td>{_safe(q["kind"])}</td>'
            f'<td>{_safe(q["title"])}<br>'
            f'<span class="muted">{_safe(ask[:140])}</span></td>'
            f'<td>{" ".join(actions) or "—"}</td></tr>')
    out.append('</table>')
    if len(items) > 25:
        out.append(
            f'<div class="muted" style="margin-top:6px">… {len(items)-25} '
            f'more open</div>')
    return "".join(out)


def _render_cadences(rows):
    if not rows:
        return '<div class="no-data">All cadences current.</div>'
    out = ['<table>',
           '<tr><th>Kid</th><th>Provider</th><th>Last visit</th>'
           '<th>Next due</th><th>Status</th></tr>']
    for r in rows:
        cls = "bad" if r["status"] == "overdue" else "warn"
        out.append(
            f'<tr><td>{_safe(r["kid"])}</td>'
            f'<td>{_safe(r["provider"])} <span class="muted">'
            f'({_safe(r["prov_kind"])})</span></td>'
            f'<td>{_safe(r["last_visit_at"]) or "—"}</td>'
            f'<td>{_safe(r["next_due_at"]) or "—"}</td>'
            f'<td class="{cls}">{_safe(r["status"])}</td></tr>')
    out.append('</table>')
    return "".join(out)


def _render_subs(rows):
    if not rows:
        return '<div class="no-data">No subscriptions in review window.</div>'
    out = ['<table>',
           '<tr><th>Service</th><th>Amount</th><th>Cadence</th>'
           '<th>Next charge</th></tr>']
    for r in rows:
        out.append(
            f'<tr><td>{_safe(r["name"])}'
            f'<span class="muted"> · {_safe(r["category"])}</span></td>'
            f'<td>{_money(r["amount_cents"])}</td>'
            f'<td>{_safe(r["cadence"])}</td>'
            f'<td>{_safe(r["next_charge_at"])}</td></tr>')
    out.append('</table>')
    return "".join(out)


def _render_relationships(rows):
    if not rows:
        return '<div class="no-data">All relationships current.</div>'
    out = ['<table>',
           '<tr><th>Person</th><th>Tier</th><th>Last contact</th>'
           '<th>Days stale</th></tr>']
    for r in rows:
        days = r["staleness_days"] or 0
        cls = "bad" if (r["tier"] == 1 and days >= 14) else (
            "warn" if days >= 30 else "muted")
        out.append(
            f'<tr><td>{_safe(r["name"])}'
            f'<span class="muted"> · {_safe(r["kind"])}</span></td>'
            f'<td>{_tier_tag(r["tier"])}</td>'
            f'<td>{_safe(r["last_contact_at"]) or "—"}</td>'
            f'<td class="{cls}">{days}d</td></tr>')
    out.append('</table>')
    return "".join(out)


def _render_digest(d):
    if not d:
        return '<div class="no-data">No digest yet — run a cycle.</div>'
    body = _safe(d.get("body") or d.get("body_excerpt") or "")
    return (f'<div class="digest"><h1>{_safe(d["day"])} · '
            f'{int(d.get("items_summarised") or 0)} items</h1>{body}</div>')


def _render_health(rows, cycles):
    if not rows:
        return '<div class="no-data">No integration health recorded.</div>'
    out = []
    for r in rows:
        if r["circuit_open"]:
            cls, label = "bad", "circuit open"
        elif (r["fail_streak"] or 0) > 0:
            cls, label = "warn", f'failing ({r["fail_streak"]})'
        else:
            cls, label = "ok", "ok"
        last = _safe(r["last_ok_at"]) or "never"
        err = _safe((r["last_error"] or "")[:140])
        out.append(
            f'<div class="health-row"><span class="dot {cls}"></span>'
            f'<strong>{_safe(r["integration"])}</strong> '
            f'<span class="muted">last ok: {last}</span> '
            f'<span class="{cls}" style="margin-left:auto">{label}</span></div>'
            + (f'<div class="muted" style="font-size:11px;'
               f'padding-left:18px">{err}</div>' if err else ""))
    out.append('<div style="margin-top:10px"></div>')
    out.append('<div class="muted" style="font-size:11px;'
               'text-transform:uppercase;letter-spacing:.06em;'
               'margin-bottom:4px">Recent cycles</div>')
    for cy in cycles:
        notes = _safe((cy.get("notes") or "")[:60])
        end = _safe(cy.get("ended_at") or "running")
        out.append(
            f'<div class="cycle-line">#{cy["id"]} '
            f'{_safe(cy.get("started_at"))} → {end} · '
            f'in={cy.get("items_in") or 0} '
            f'cls={cy.get("items_classified") or 0} '
            f'q+={cy.get("queue_opened") or 0} '
            f'q-={cy.get("queue_resolved") or 0} '
            f'd={cy.get("drafts_created") or 0} '
            f'b={cy.get("drafts_blocked") or 0} '
            f'· {notes}</div>')
    return "".join(out)


# --- main ------------------------------------------------------------------

def render_html() -> str:
    c = _db()
    try:
        k = kpis(c)
        days = week_view(c)
        items = queue_open(c)
        cad = cadences_overdue(c)
        subs = subscriptions_review(c)
        rels = relationships_stale(c)
        digest = latest_digest(c)
        health = health_status(c)
        cycles = recent_cycles(c)
    finally:
        c.close()

    cfg = cfg_mod.get()
    parent = cfg.get("identity", {}).get("primary_parent", "Sarah")
    household = cfg.get("identity", {}).get("household_label",
                                            "the household")
    refresh = int(cfg.get("dashboard", {}).get("refresh_seconds", 30))
    now = datetime.now().strftime("%a %b %-d %H:%M")

    kpi_html = "".join(
        f'<div class="kpi"><div class="n">{v}</div>'
        f'<div class="l">{label}</div></div>'
        for label, v in [
            ("open queue", k["open_queue"]),
            ("drafts ready", k["ready_drafts"]),
            ("drafts gated", k["gated_drafts"]),
            ("overdue cadences", k["overdue_cadences"]),
            ("subs ≤ 14d", k["subs_in_window"]),
            ("stale tier-1", k["stale_tier1"]),
            ("circuits open", k["circuits_open"]),
        ])

    body = f"""<!doctype html>
<html><head><meta charset="utf-8">
<title>homeops · {parent}</title>
<meta http-equiv="refresh" content="{refresh}">
<style>{CSS}</style>
</head>
<body>
<header>
  <h1>homeops</h1>
  <div class="sub">{_safe(household)} · running for {_safe(parent)}</div>
  <div class="when">{now} · refresh {refresh}s</div>
</header>
<div class="kpis">{kpi_html}</div>
<main>
  <section><h2>This week</h2>{_render_week(days)}</section>
  <section><h2>Today's digest</h2>{_render_digest(digest)}</section>
  <section><h2>Decision queue</h2>{_render_queue(items)}</section>
  <section><h2>Cadences overdue / due soon</h2>{_render_cadences(cad)}</section>
  <section><h2>Subscriptions in review window</h2>{_render_subs(subs)}</section>
  <section><h2>Relationships needing a reply</h2>{_render_relationships(rels)}</section>
  <section style="grid-column:1/-1"><h2>Health · cycles</h2>{_render_health(health, cycles)}</section>
</main>
</body></html>
"""
    return body


if __name__ == "__main__":
    sys.stdout.write(render_html())
