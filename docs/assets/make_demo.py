"""Generate docs/assets/demo.svg: three session panes replaying the walkthrough in docs/walkthrough.md.

Run from the repository root: python docs/assets/make_demo.py docs/assets/demo.svg
"""

import sys
from html import escape

OUT = sys.argv[1]
LOOP = 22.0  # seconds
W, H = 1280, 660
PANE_W, PANE_H, PANE_Y, GAP, LEFT = 396, 476, 120, 24, 30
LINE = 21
FONT = 13.5

# (pane, appear_at, text, style, hide_at)
# pane 0 orchestrator, 1 worker api, 2 worker tests. hide_at None means until the loop ends.
COMPACT = 15.2
STILL = 6.6  # the frame shown when the viewer asks for reduced motion
events: list[tuple[int, float, str, str, float | None]] = []


def say(pane, t, lines, hide=None):
    for i, (text, style) in enumerate(lines):
        events.append((pane, t + i * 0.18, text, style, hide))


O, A, T = 0, 1, 2
say(O, 0.6, [("› lane_start api   (feat/user-endpoint)", "cmd"), ("✓ lane api active", "ok")], COMPACT)
say(O, 1.5, [("› lane_start tests (test/user-fixtures)", "cmd"), ("✓ lane tests active", "ok")], COMPACT)
say(A, 2.6, [("› claim tests/fixtures/user.json", "cmd"), ('  reason "add the email field"', "dim"), ("✓ changed: true", "ok")])
say(T, 3.7, [("› claim tests/fixtures/user.json", "cmd"), ('  reason "regenerate fixtures"', "dim"), ("✓ changed: true", "ok")])
say(O, 5.2, [("› next()", "cmd")], COMPACT)
say(O, 5.8, [("⚠ claim_overlap", "warn"), ("  lanes   api, tests", "body"), ("  glob    tests/fixtures/user.json", "body"),
             ("  →  Coordinate the lane claims", "dim")], COMPACT)
say(O, 7.9, [('› decide "api owns user.json;', "cmd"), ('          tests waits for it"', "cmd"), ("✓ decision dec_01a2…", "ok")], COMPACT)
say(T, 9.4, [("› release tests/fixtures/user.json", "cmd"), ("✓ changed: true", "ok")])
say(O, 10.4, [("› next()", "cmd"), ("✓ cursor 8, nothing open", "ok")], COMPACT)
say(O, 11.5, [("› wait(cursor=8)", "cmd"), ("  waiting for a change…", "dim")], COMPACT)
say(T, 12.6, [("› lane_update waiting_on=orchestrator", "cmd"), ("✓ lane tests waiting", "ok")])
say(O, 13.3, [("↳ lane_waiting  tests", "info"), ("  →  Reply to the worker", "dim")], COMPACT)
say(A, 13.6, [("  …working on src/api/users.py", "dim")])
say(O, COMPACT + 1.3, [("› snapshot(lane=\"tests\")", "cmd"), ("  waiting_on  orchestrator", "body"),
                       ("  branch      test/user-fixtures", "body")])
say(O, COMPACT + 2.7, [("› decisions()", "cmd"), ('  "api owns user.json; tests waits for it"', "quote"),
                       ("  maintainer, in chat, governs #13", "dim")])

STYLE = {
    "cmd": "#d6dcea", "ok": "#6fcf97", "dim": "#949db6", "warn": "#f5b041",
    "body": "#c9d1e3", "info": "#8fa8ff", "quote": "#e8ecf5",
}
PANES = [("Orchestrator", "Claude Code", "#e8875b"), ("Worker api", "Claude Code", "#e8875b"),
         ("Worker tests", "Codex", "#4fd1c5")]


def pct(t):
    return f"{100 * t / LOOP:.3f}%"


css, body = [], []
rows = [0, 0, 0]
for n, (pane, t, text, style, hide) in enumerate(events):
    if pane == O and hide is None:
        # after the compaction the orchestrator pane starts again from the top
        row = rows[O] - sum(1 for e in events if e[0] == O and e[4] == COMPACT)
    else:
        row = rows[pane]
    rows[pane] += 1
    x = LEFT + pane * (PANE_W + GAP) + 22
    y = PANE_Y + 64 + row * LINE
    end = hide if hide is not None else LOOP - 0.6
    key = f"l{n}"
    css.append(
        f"@keyframes {key} {{ 0%, {pct(t)} {{ opacity: 0; transform: translateY(4px); }} "
        f"{pct(t + 0.25)}, {pct(end)} {{ opacity: 1; transform: none; }} "
        f"{pct(end + 0.35)}, 100% {{ opacity: 0; }} }}"
        f" .{key} {{ animation: {key} {LOOP}s linear infinite; }}"
    )
    # Without motion, freeze on the moment the overlap is caught.
    still = 1 if t <= STILL < (hide if hide is not None else LOOP) else 0
    weight = ' font-weight="700"' if style == "warn" else ""
    italic = ' font-style="italic"' if style == "quote" else ""
    body.append(
        f'<text x="{x}" y="{y}" class="mono line {key}" xml:space="preserve" fill="{STYLE[style]}" opacity="{still}"'
        f'{weight}{italic}>{escape(text)}</text>'
    )

# overlap highlight box behind the claim_overlap block in the orchestrator pane
ov_row = next(i for i, e in enumerate([e for e in events if e[0] == O]) if e[2].startswith("⚠"))
ox, oy = LEFT + 12, PANE_Y + 64 + ov_row * LINE - 16
css.append(
    f"@keyframes hl {{ 0%, {pct(5.8)} {{ opacity: 0; }} {pct(6.0)} {{ opacity: 1; }} "
    f"{pct(7.0)} {{ opacity: .45; }} {pct(7.6)} {{ opacity: 1; }} {pct(COMPACT)} {{ opacity: 1; }} "
    f"{pct(COMPACT + 0.35)}, 100% {{ opacity: 0; }} }} .hl {{ animation: hl {LOOP}s linear infinite; }}"
)
# the compaction banner across the orchestrator pane
css.append(
    f"@keyframes cp {{ 0%, {pct(COMPACT - 0.1)} {{ opacity: 0; }} {pct(COMPACT + 0.2)}, {pct(COMPACT + 1.0)} "
    f"{{ opacity: 1; }} {pct(COMPACT + 1.3)}, 100% {{ opacity: 0; }} }} .cp {{ animation: cp {LOOP}s linear infinite; }}"
)
# the step caption under the panes
CAPTIONS = [
    (0.0, 2.5, "The orchestrator starts a lane for each worker."),
    (2.5, 5.2, "Both workers claim the same fixture."),
    (5.2, 9.4, "Plotroom flags the overlap before either PR exists."),
    (9.4, 12.6, "You decide. Your words are kept, and the overlap clears."),
    (12.6, COMPACT, "The tests worker asks a question, and the orchestrator's wait wakes."),
    (COMPACT, LOOP, "The orchestrator's chat compacts. The ledger still has everything."),
]
caps = []
for i, (a, b, text) in enumerate(CAPTIONS):
    key = f"c{i}"
    css.append(
        f"@keyframes {key} {{ 0%, {pct(a)} {{ opacity: 0; }} {pct(a + 0.3)}, {pct(b - 0.2)} {{ opacity: 1; }} "
        f"{pct(b)}, 100% {{ opacity: 0; }} }} .{key} {{ animation: {key} {LOOP}s linear infinite; }}"
    )
    still = 1 if i == 2 else 0
    caps.append(f'<text x="{W / 2}" y="{PANE_Y + PANE_H + 34}" text-anchor="middle" class="sans {key}" '
                f'font-size="17" fill="#e8ecf5" opacity="{still}">{escape(text)}</text>')

panes = []
for i, (role, client, dot) in enumerate(PANES):
    x = LEFT + i * (PANE_W + GAP)
    tag_w = 88 if client == "Claude Code" else 60
    panes.append(f'''
  <g transform="translate({x} {PANE_Y})">
    <rect width="{PANE_W}" height="{PANE_H}" rx="14" fill="#0e1424" stroke="#263052"/>
    <path d="M0 14 a14 14 0 0 1 14 -14 h{PANE_W - 28} a14 14 0 0 1 14 14 v26 h-{PANE_W} z" fill="#151c30"/>
    <circle cx="20" cy="20" r="5" fill="#3a4466"/><circle cx="36" cy="20" r="5" fill="#3a4466"/><circle cx="52" cy="20" r="5" fill="#3a4466"/>
    <circle cx="78" cy="20" r="4.5" fill="{dot}"/>
    <text x="90" y="25" class="sans" font-size="14" font-weight="700" fill="#e8ecf5">{escape(role)}</text>
    <rect x="{PANE_W - tag_w - 14}" y="9" width="{tag_w}" height="22" rx="11" fill="#1d2640" stroke="#2f3a60"/>
    <text x="{PANE_W - 14 - tag_w / 2}" y="24" text-anchor="middle" class="sans" font-size="11.5" fill="#aab3cc">{client}</text>
  </g>''')

svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-labelledby="title desc">
  <title id="title">Plotroom replaying a session: a file collision caught, decided and recovered after compaction</title>
  <desc id="desc">Three panes for an orchestrator in Claude Code, a worker in Claude Code and a worker in Codex. The orchestrator starts two lanes. Both workers claim tests/fixtures/user.json, and the orchestrator's next call returns a claim_overlap item. The orchestrator records the human's decision, the tests worker releases the file, and the overlap clears. The tests worker then waits on the orchestrator, and the orchestrator's wait wakes with lane_waiting. After the orchestrator's chat compacts, snapshot and decisions recover the lane and the exact words. Every call and result comes from a run against a local Plotroom daemon.</desc>
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#0b1020"/><stop offset="1" stop-color="#121a33"/>
    </linearGradient>
    <pattern id="dots" width="22" height="22" patternUnits="userSpaceOnUse">
      <circle cx="2" cy="2" r="1" fill="#ffffff" fill-opacity="0.045"/>
    </pattern>
    <style>
      .sans {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; }}
      .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace; }}
      .line {{ font-size: {FONT}px; white-space: pre; }}
      {chr(10).join("      " + c for c in css).strip()}
      @media (prefers-reduced-motion: reduce) {{ * {{ animation: none !important; }} }}
    </style>
  </defs>
  <rect width="{W}" height="{H}" rx="24" fill="url(#bg)"/>
  <rect width="{W}" height="{H}" rx="24" fill="url(#dots)"/>
  <text x="{LEFT}" y="62" class="sans" font-size="22" font-weight="800" fill="#ffffff">Three sessions, one ledger</text>
  <text x="{LEFT}" y="90" class="sans" font-size="14" fill="#949db6">Replayed from a run against a local Plotroom daemon. Every call and result is real, shortened to fit.</text>
  {"".join(panes)}
  <rect x="{ox}" y="{oy}" width="{PANE_W - 24}" height="{4 * LINE + 2}" rx="8" fill="#f5b041" fill-opacity="0.08" stroke="#f5b041" stroke-width="1.5" class="hl" opacity="1"/>
  <g class="cp" opacity="0">
    <rect x="{LEFT + 12}" y="{PANE_Y + 230}" width="{PANE_W - 24}" height="54" rx="10" fill="#1d2640" stroke="#8fa8ff"/>
    <text x="{LEFT + PANE_W / 2}" y="{PANE_Y + 263}" text-anchor="middle" class="sans" font-size="15" font-weight="700" fill="#e8ecf5">context compacted</text>
  </g>
  {chr(10).join("  " + b for b in body)}
  {chr(10).join("  " + c for c in caps)}
</svg>
'''
with open(OUT, "w", encoding="utf-8") as output:
    output.write(svg)
print("rows", rows)
