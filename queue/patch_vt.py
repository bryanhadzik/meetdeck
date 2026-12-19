base = '/home/bryan/claude/swimmeet/meetboard/'

def patch(fn, pairs):
    p = base + fn
    s = open(p).read()
    for old, new in pairs:
        assert s.count(old) == 1, (fn, old[:90])
        s = s.replace(old, new)
    open(p, 'w').write(s)

patch('video_timing.py', [
# 1) analysis: real seconds per clip second from the recording's own start/stop
('''                r = video_detect.detect(ff, os.path.join(self.clips_dir, rel), geom, refs, guess, c.get('start_fixed'))''',
 '''                r = video_detect.detect(ff, os.path.join(self.clips_dir, rel), geom, refs, guess, c.get('start_fixed'),
                                        wall_scale=self._wall_scale(c))'''),
('''    def clip_path(self, rel):''',
 '''    def _wall_scale(self, c):
        """Real seconds per clip second: how long the recording really ran over how long the clip plays. A clip
        joined from buffer pieces lost a little time at every join (about 1.6%), so its clock runs short."""
        if c.get('rate_fixed'):                 # recorded after the joins were fixed: the clip keeps real time
            return 1.0
        try:
            import re as _re
            o = subprocess.run([self.ffmpeg(), '-hide_banner', '-i', os.path.join(self.clips_dir, c['file'])],
                               capture_output=True, text=True, creationflags=_NOWIN).stderr
            mm = _re.search(r'Duration: (\\d+):(\\d+):([\\d.]+)', o)
            dur = int(mm.group(1)) * 3600 + int(mm.group(2)) * 60 + float(mm.group(3)) if mm else 0
            real = float(c.get('rec_end') or 0) - float(c.get('rec_start') or 0)
            if dur > 10 and real > 10 and 0.9 < real / dur < 1.1:
                return real / dur
        except Exception:
            pass
        return None

    def clip_path(self, rel):'''),
# 2) the video times MeetDeck pulls: your marks in real seconds too
('''                if s0 is not None:
                    lanes[str(l)] = {'t': round(m['clip_t'] - s0, 2), 'src': 'mark'}''',
 '''                if s0 is not None:
                    lanes[str(l)] = {'t': round((m['clip_t'] - s0) * float(d.get('scale') or 1.0), 2), 'src': 'mark'}'''),
# 3) recorder: join the pieces at their real lengths, so new clips keep real time
('''                for x in picks:
                    f.write("file '%s'\\n" % x[0].replace('\\\\', '/').replace("'", "'\\\\''"))''',
 '''                for x in picks:
                    f.write("file '%s'\\n" % x[0].replace('\\\\', '/').replace("'", "'\\\\''"))
                    if x[2] > x[1]:             # the piece's real length (else the join drops the gap between pieces)
                        f.write("duration %.3f\\n" % (x[2] - x[1]))'''),
('''        cur['from_ring'] = True''',
 '''        cur['from_ring'] = True
        cur['rate_fixed'] = True'''),
])

patch('templates/video.html', [
('''  const hasB = !!(D.board || I.board), mk = I.marks || {}, s0 = D.start_in_clip || 0;''',
 '''  const hasB = !!(D.board || I.board), mk = I.marks || {}, s0 = D.start_in_clip || 0, sc = D.scale || 1;'''),
('''data-tjump="${(s0 + times[k]).toFixed(3)}"''', '''data-tjump="${(s0 + times[k] / sc).toFixed(3)}"'''),
('''title="Jump to your mark">${tfmt(mk[l].clip_t - s0)}</a> <span style="color:${r.clip_t != null && Math.abs(r.clip_t - mk[l].clip_t) > 0.1 ? "#c0392b" : "#1f8a4c"}" title="the video's guess minus your mark">${r.clip_t != null ? ((r.clip_t - mk[l].clip_t) >= 0 ? "+" : "−") + Math.abs(r.clip_t - mk[l].clip_t).toFixed(2) : ""}</span>''',
 '''title="Jump to your mark">${tfmt((mk[l].clip_t - s0) * sc)}</a> <span style="color:${r.clip_t != null && Math.abs(r.clip_t - mk[l].clip_t) * sc > 0.1 ? "#c0392b" : "#1f8a4c"}" title="the video's guess minus your mark">${r.clip_t != null ? ((r.clip_t - mk[l].clip_t) >= 0 ? "+" : "−") + (Math.abs(r.clip_t - mk[l].clip_t) * sc).toFixed(2) : ""}</span>'''),
('''  $("#ckClock").textContent = s0 != null ? tfmt(t - s0) : "–";''',
 '''  $("#ckClock").textContent = s0 != null ? tfmt((t - s0) * (D.scale || 1)) : "–";'''),
])
print('ok')
