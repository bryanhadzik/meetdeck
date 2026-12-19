A = '/home/bryan/claude/swimmeet/app/'

def patch(fn, pairs):
    p = A + fn
    s = open(p).read()
    for old, new in pairs:
        assert s.count(old) == 1, (fn, old[:100])
        s = s.replace(old, new)
    open(p, 'w').write(s)

patch('main.py', [
('''"watch_ask": _meta(d).get("watch_ask") or [],''',
 '''"watch_ask": _meta(d).get("watch_ask") or [], "printed_docs": _meta(d).get("printed_docs") or {},'''),
])
patch('static/db.html', [
('''    out.push(`<button type="button" class="ghost small" data-recon>Reconnect console</button>`);''',
'''    { const pd = (typeof S !== "undefined" && S && S.printed_docs) || {}, nm = {heatsheet: "heat sheets", referee: "referee program", timer: "timer sheets", lanes: "lane assignments", relayslips: "relay cards"};
      const st = Object.keys(pd).filter(k => pd[k].stale).map(k => nm[k] || k);
      if (st.length) out.push(chip("Reprint", st.join(", "), "warn", "Changed after they were printed - print them again so the deck has the right heats and lanes"));
    }
    out.push(`<button type="button" class="ghost small" data-recon>Reconnect console</button>`);'''),
])
print('ok')
