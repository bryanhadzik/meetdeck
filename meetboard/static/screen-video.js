/* Videos on the TVs: "Play" under Screens (Settings > Screens > Videos holds the files) sends {url, id, file};
   every meet board plays it full screen, over everything (go-black too), then fades back to the board.
   {stop: true} takes it down early. Sound plays where the TV's browser allows it, otherwise muted.
   If the page's browser won't play it (a TV browser that wants a tap first), Fully Kiosk's own player
   takes over where Fully's JavaScript interface is on. Each board reports how it went (GET /api/screen_video).

     mbScreenVideo(socket)          ?novideo on a page's URL turns it off there
*/
window.mbScreenVideo = function (socket) {
  if (new URLSearchParams(location.search).has('novideo')) return;
  var css = document.createElement('style');
  css.textContent = [
    '.scv{position:fixed;inset:0;z-index:2147483640;background:#000;display:none}',
    '.scv.on{display:block}',
    '.scv video{width:100%;height:100%;object-fit:contain;display:block;background:#000}'
  ].join('\n');
  document.head.appendChild(css);

  var box = null, cur = 0, timer = null, tick = null, hist = [], native = false;
  var hasFully = function () { return !!(window.fully && typeof window.fully.playVideo === 'function'); };

  function post(body) {
    try {
      fetch('/api/screen_video', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                  body: JSON.stringify(body)});
    } catch (e) {}
  }
  function report(id, stage, v, extra) {
    hist.push(stage);
    var r = {id: id, stage: stage, hist: hist.slice(-12).join(' '), fully: hasFully(),
             ua: navigator.userAgent, page: location.pathname};
    if (v) {
      r.t = Math.round(v.currentTime * 10) / 10; r.rs = v.readyState; r.ns = v.networkState;
      r.vw = v.videoWidth; r.vh = v.videoHeight; r.muted = v.muted;
      r.dur = isFinite(v.duration) ? Math.round(v.duration) : 0;
      try { r.buf = v.buffered.length ? Math.round(v.buffered.end(v.buffered.length - 1)) : 0; } catch (e) {}
      if (v.error) r.err = 'media error ' + v.error.code + (v.error.message ? ': ' + v.error.message : '');
    }
    for (var k in (extra || {})) r[k] = extra[k];
    post({report: r});
  }

  function close(id, told) {
    if (!box || (id && id !== cur)) return;
    var b = box; box = null;
    clearTimeout(timer); clearInterval(tick);
    b.classList.remove('on');
    if (told && cur) post({ended: cur});
    setTimeout(function () {
      var v = b.querySelector('video');
      try { v.pause(); v.removeAttribute('src'); v.load(); } catch (e) {}
      b.remove();
    }, 100);
  }

  // the page's own player wouldn't: Fully Kiosk's player, full screen, back to the board when it ends
  function viaFully(id, url, why, v) {
    close(id, false);
    if (!hasFully()) { report(id, 'failed', v, {err: why}); return; }
    try {
      window.fully.playVideo(new URL(url, location.href).href, false, false, false, true);
      native = true;
      report(id, 'fully-player', null, {err: why});
    } catch (e) { report(id, 'failed', v, {err: why + '; Fully player: ' + e}); }
  }

  socket.on('screen_video', function (d) {
    if (!d) return;
    if (d.stop) {
      close(0, false);
      if (native) { try { window.fully.stopVideo(); } catch (e) {} native = false; }
      return;
    }
    if (!d.url) return;
    if (box) { clearTimeout(timer); clearInterval(tick); box.remove(); box = null; }
    var id = cur = d.id || Date.now();
    hist = [];
    var b = document.createElement('div');
    b.className = 'scv';
    var v = document.createElement('video');
    v.playsInline = true; v.preload = 'auto'; v.autoplay = false;
    v.setAttribute('playsinline', ''); v.setAttribute('webkit-playsinline', '');
    b.appendChild(v);
    document.body.appendChild(b);
    box = b;
    report(id, 'got', null);
    // never stuck on screen: give up on the page's player if it hasn't started in 30 s
    timer = setTimeout(function () { viaFully(id, d.url, 'did not start in 30 s', v); }, 30000);
    function started() {
      if (cur !== id || box !== b) return;
      b.classList.add('on');
      clearTimeout(timer);
      report(id, 'playing', v);
      var dur = isFinite(v.duration) && v.duration > 0 ? v.duration : 900;
      timer = setTimeout(function () { close(id, true); }, (dur + 5) * 1000);
      var last = -1;
      tick = setInterval(function () {            // still moving? (a stall reads as the same t twice)
        if (box !== b) return;
        report(id, v.currentTime === last ? 'stalled' : 'progress', v);
        last = v.currentTime;
      }, 15000);
    }
    v.addEventListener('loadedmetadata', function () { report(id, 'metadata', v); });
    v.addEventListener('canplay', function once() {
      v.removeEventListener('canplay', once);
      report(id, 'canplay', v);
      var p = v.play();
      if (p && p.then) {
        p.then(started, function (e1) {          // no sound allowed here: play it muted
          report(id, 'muted-retry', v, {err: String(e1 && (e1.name || e1)).slice(0, 120)});
          v.muted = true; v.setAttribute('muted', '');
          var q = v.play();
          if (q && q.then) q.then(started, function (e2) {
            viaFully(id, d.url, 'browser refused to play: ' + String(e2 && (e2.name || e2)).slice(0, 120), v);
          }); else started();
        });
      } else started();
    });
    v.addEventListener('ended', function () { report(id, 'ended', v); close(id, true); });
    v.addEventListener('error', function () {
      viaFully(id, d.url, v.error ? 'media error ' + v.error.code : 'media error', v);
    });
    v.src = d.url;
    try { v.load(); } catch (e) {}
  });
};
