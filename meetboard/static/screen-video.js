/* Videos on the TVs: "Play" under Screens (Settings > Screens > Videos holds the files) sends {url, id, file};
   every meet board plays it full screen, over everything (go-black too), then fades back to the board.
   {stop: true} takes it down early. Sound plays where the TV's browser allows it, otherwise muted.

     mbScreenVideo(socket)          ?novideo on a page's URL turns it off there
*/
window.mbScreenVideo = function (socket) {
  if (new URLSearchParams(location.search).has('novideo')) return;
  var css = document.createElement('style');
  css.textContent = [
    '.scv{position:fixed;inset:0;z-index:2147483640;background:#000;opacity:0;transition:opacity .6s ease;pointer-events:none}',
    '.scv.on{opacity:1}',
    '.scv video{width:100%;height:100%;object-fit:contain;display:block}'
  ].join('\n');
  document.head.appendChild(css);

  var box = null, cur = 0, timer = null;

  function close(id, told) {
    if (!box || (id && id !== cur)) return;
    var b = box; box = null;
    clearTimeout(timer);
    b.classList.remove('on');
    if (told && cur) {
      try {
        fetch('/api/screen_video', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                    body: JSON.stringify({ended: cur})});
      } catch (e) {}
    }
    setTimeout(function () {
      var v = b.querySelector('video');
      try { v.pause(); v.removeAttribute('src'); v.load(); } catch (e) {}
      b.remove();
    }, 700);
  }

  socket.on('screen_video', function (d) {
    if (!d) return;
    if (d.stop) { close(0, false); return; }
    if (!d.url) return;
    if (box) { clearTimeout(timer); box.remove(); box = null; }
    var id = cur = d.id || Date.now();
    var b = document.createElement('div');
    b.className = 'scv';
    var v = document.createElement('video');
    v.playsInline = true; v.preload = 'auto';
    v.setAttribute('playsinline', '');
    b.appendChild(v);
    document.body.appendChild(b);
    box = b;
    // never stuck on screen: give up if it hasn't started in 20 s
    timer = setTimeout(function () { close(id, false); }, 20000);
    function started() {
      b.classList.add('on');
      clearTimeout(timer);
      var dur = isFinite(v.duration) && v.duration > 0 ? v.duration : 900;
      timer = setTimeout(function () { close(id, true); }, (dur + 5) * 1000);
    }
    v.addEventListener('canplay', function once() {
      v.removeEventListener('canplay', once);
      var p = v.play();
      if (p && p.then) {
        p.then(started, function () {          // no sound allowed here: play it muted
          v.muted = true; v.setAttribute('muted', '');
          var q = v.play();
          if (q && q.then) q.then(started, function () { close(id, false); }); else started();
        });
      } else started();
    });
    v.addEventListener('ended', function () { close(id, true); });
    v.addEventListener('error', function () { close(id, false); });
    v.src = d.url;
  });
};
