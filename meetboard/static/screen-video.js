/* Videos on the TVs: "Play" under Screens (Settings > Screens > Videos holds the files) sends {url, id, file};
   a slideshow comes as {show, id, file, loop, stop_in}: it loops, and fades back to the board after stop_in seconds
   (5 minutes before the meet starts; a board that reloads meanwhile is sent it again and joins in).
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
    '.scv{position:fixed;inset:0;z-index:2147483647;background:#000;display:none}',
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
    (b._timers || []).forEach(clearTimeout);
    b.classList.remove('on');
    if (told && cur) post({ended: cur});
    setTimeout(function () {
      var v = b.querySelector('video');
      if (v) try { v.pause(); v.removeAttribute('src'); v.load(); } catch (e) {}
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

  // ---- slideshows: plain HTML pictures with CSS zooms and crossfades (nothing for the TV to decode as video)
  //  show.json: {xf: crossfade s, banner: text, slides: [{img, dur, kind: card|kb|focus, zoom: in|out,
  //              rect: [x, y, w] (focus: the view to ease in on, fractions of the picture)}]}
  css.textContent += [
    '.scs{position:absolute;inset:0;overflow:hidden;opacity:0}',
    '.scs img{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;transform-origin:0 0;will-change:transform}',
    '.scs.kb img{transform-origin:50% 50%}',
    '.scb{position:absolute;left:0;right:0;bottom:0;height:9.26vh;background:rgba(12,28,64,.88);border-top:.37vh solid #e8be50;' +
      'color:#fff;font:bold 4.6vh/9vh "DejaVu Serif",Georgia,serif;text-align:center;opacity:0;transition:opacity .8s}',
    '.scb.on{opacity:1}',
    '.scf{position:absolute;inset:0;background:#000;pointer-events:none;transition:opacity 1s}'
  ].join('\n');

  function runShow(d) {
    var id = cur = d.id || Date.now();
    hist = [];
    var base = d.show;
    var b = document.createElement('div');
    b.className = 'scv on';
    box = b;
    document.body.appendChild(b);
    report(id, 'got', null, {page: location.pathname});
    var loop = !!d.loop, until = d.stop_in > 0 ? Date.now() + d.stop_in * 1000 : 0;
    fetch(base + 'show.json', {cache: 'no-store'}).then(function (r) { return r.json(); }).then(function (show) {
      if (box !== b) return;
      var slides = show.slides || [], xf = show.xf || 2, timers = [];
      b._timers = timers;
      var starts = [], t = 0;
      slides.forEach(function (s, i) { starts.push(t); t += s.dur - (i < slides.length - 1 ? xf : 0); });
      var total = t;
      var ban = document.createElement('div'); ban.className = 'scb'; ban.textContent = show.banner || '';
      var fade = document.createElement('div'); fade.className = 'scf';
      b.appendChild(ban); b.appendChild(fade);
      function later(fn, ms) { var h = setTimeout(fn, Math.max(0, ms)); timers.push(h); }
      if (until) {          // the meet starts soon: fade out and back to the board (the server says stop too)
        later(function () { fade.style.transition = 'opacity 1.5s'; fade.style.opacity = '1'; ban.classList.remove('on'); },
              until - Date.now() - 1500);
        later(function () { report(id, 'stopped', null, {err: 'stop time (meet start)'}); close(id, true); }, until - Date.now());
      }
      var pass = 0;
      function run() {                                   // one time through the slides
        if (box !== b) return;
        pass++;
        Array.prototype.slice.call(b.querySelectorAll('.scs')).forEach(function (L) { L.remove(); });
        var layers = {}, pre = {}, waited = {}, top = -1;
        function preload(i) {
          if (i >= slides.length || pre[i]) return;
          var im = new Image(); im.src = base + encodeURIComponent(slides[i].img); pre[i] = im;
        }
        function show_i(i) {
          if (box !== b) return;
          var s = slides[i];
          var L = document.createElement('div');
          L.className = 'scs' + (s.kind === 'kb' ? ' kb' : '');
          var im = pre[i] || new Image();
          if (!pre[i]) im.src = base + encodeURIComponent(s.img);
          im.alt = '';
          // a picture still loading would fade in as black: keep the last slide up until it's ready
          if (!(im.complete && im.naturalWidth) && !waited[i]) {
            waited[i] = true;
            var go = function () { im.onload = im.onerror = null; clearTimeout(gt); show_i(i); };
            var gt = setTimeout(go, 15000);
            im.onload = go; im.onerror = go;
            pre[i] = im;
            report(id, 'waiting', null, {t: Math.round(starts[i]), err: 'picture still loading: ' + s.img});
            return;
          }
          if (i < top) return;            // a later slide is already up (this one loaded too late)
          top = i;
          var from = 'none', to = 'none', delay = 0, dur = s.dur, ease = 'linear';
          if (s.kind === 'kb') {
            var a = 'scale(1)', z = 'scale(' + (1 + (s.amt || 0.05)) + ')';
            from = s.zoom === 'out' ? z : a; to = s.zoom === 'out' ? a : z;
          } else if (s.kind === 'focus' && s.rect) {
            var k = 1 / s.rect[2];
            from = 'scale(1) translate(0%,0%)';
            to = 'scale(' + k + ') translate(' + (-s.rect[0] * 100) + '%,' + (-s.rect[1] * 100) + '%)';
            delay = 0.12 * s.dur; dur = 0.68 * s.dur; ease = 'ease-in-out';
          }
          im.style.transform = from;
          L.appendChild(im);
          b.insertBefore(L, ban);
          layers[i] = L;
          L.getBoundingClientRect();                   // commit the start state before transitions
          requestAnimationFrame(function () {
            requestAnimationFrame(function () {
              L.style.transition = 'opacity ' + (i ? xf : 0.01) + 's linear';
              L.style.opacity = '1';
              if (to !== 'none') {
                im.style.transition = 'transform ' + dur + 's ' + ease + ' ' + delay + 's';
                im.style.transform = to;
              }
            });
          });
          preload(i + 1); preload(i + 2); preload(i + 3);
          // drop slides that are fully covered now
          later(function () {
            Object.keys(layers).forEach(function (j) {
              if (+j < i) { layers[j].remove(); delete layers[j]; delete pre[j]; }
            });
          }, xf * 1000 + 300);
          report(id, i === 0 ? (pass > 1 ? 'loop' : 'playing') : 'slide', null, {t: Math.round(starts[i]), dur: Math.round(total),
                 pass: pass, vw: im.naturalWidth || 0, err: im.complete && !im.naturalWidth ? 'picture not loaded: ' + s.img : undefined});
        }
        preload(0); preload(1); preload(2);
        var t0 = performance.now() + 400;               // a moment for the first pictures
        slides.forEach(function (s, i) { later(function () { show_i(i); }, t0 - performance.now() + starts[i] * 1000); });
        later(function () { fade.style.opacity = '0'; }, 400);
        if (show.banner && slides.length > 2) {
          later(function () { ban.classList.add('on'); }, 400 + (starts[1] + 0.5) * 1000);
          later(function () { ban.classList.remove('on'); }, 400 + (starts[slides.length - 1] - 0.5) * 1000);
        }
        later(function () { fade.style.transition = 'opacity 1.5s'; fade.style.opacity = '1'; }, 400 + (total - 1.5) * 1000);
        later(function () {
          if (loop && (!until || Date.now() < until - 5000)) { run(); return; }
          report(id, 'ended', null, {t: Math.round(total)}); close(id, true);
        }, 400 + total * 1000 + 200);
      }
      run();
    }).catch(function (e) {
      report(id, 'failed', null, {err: 'show.json: ' + e});
      close(id, false);
    });
  }

  socket.on('screen_video', function (d) {
    if (!d) return;
    if (d.stop) {
      close(0, false);
      if (native) { try { window.fully.stopVideo(); } catch (e) {} native = false; }
      return;
    }
    if (d.show) { if (box) { clearTimeout(timer); clearInterval(tick); box.remove(); box = null; } runShow(d); return; }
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
