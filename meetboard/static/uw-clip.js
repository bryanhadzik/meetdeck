/* Underwater dive clip: after each start the server sends {url, start, end, rate, label} once the clip of the
   swimmers entering the water is ready. It plays full screen over the board, muted, from `start` to `end`
   at `rate` (0.5 = half speed), then fades away and the board is back.

     mbUwClip(socket)          ?nouwclip on a page's URL turns it off there
*/
window.mbUwClip = function (socket) {
  if (new URLSearchParams(location.search).has('nouwclip')) return;
  var css = document.createElement('style');
  css.textContent = [
    '.uwc{position:fixed;inset:0;z-index:2147483600;background:#000;opacity:0;transition:opacity .25s ease;pointer-events:none}',
    '.uwc.on{opacity:1}',
    '.uwc video{width:100%;height:100%;object-fit:contain;display:block}',
    '.uwc-tag{position:absolute;left:3vw;top:3vh;padding:.5vh 1.2vw;border-radius:.6vh;background:rgba(0,0,0,.55);',
    '  color:#fff;font:600 3.2vh "Segoe UI","Helvetica Neue",Arial,sans-serif;letter-spacing:.04em;text-transform:uppercase}'
  ].join('\n');
  document.head.appendChild(css);

  var box = null, timer = null, cur = 0;

  function close(id) {
    if (id !== cur || !box) return;
    var b = box; box = null;
    clearTimeout(timer);
    b.classList.remove('on');
    setTimeout(function () {
      var v = b.querySelector('video');
      try { v.pause(); v.removeAttribute('src'); v.load(); } catch (e) {}
      b.remove();
    }, 400);
  }

  socket.on('uw_clip', function (d) {
    if (!d || !d.url) return;
    if (box) { clearTimeout(timer); box.remove(); box = null; }      // a newer start: drop the old clip
    var id = ++cur, start = +d.start || 0, end = +d.end || start + 2, rate = +d.rate || 0.5;
    var b = document.createElement('div');
    b.className = 'uwc';
    var v = document.createElement('video');
    v.muted = true; v.playsInline = true; v.preload = 'auto';
    v.setAttribute('muted', ''); v.setAttribute('playsinline', '');
    var tag = document.createElement('div');
    tag.className = 'uwc-tag';
    tag.textContent = 'Underwater' + (rate < 1 ? ' · slow motion' : '');
    b.appendChild(v); b.appendChild(tag);
    document.body.appendChild(b);
    box = b;
    var shown = false;
    // never stuck on screen: give up if it won't play, and always close after the clip's length
    timer = setTimeout(function () { close(id); }, 8000);
    v.addEventListener('loadedmetadata', function () {
      try { v.currentTime = start; } catch (e) {}
    });
    v.addEventListener('seeked', function () {
      if (shown || id !== cur) return;
      shown = true;
      v.playbackRate = rate;
      var p = v.play();
      if (p && p.catch) p.catch(function () { close(id); });
      b.classList.add('on');
      clearTimeout(timer);
      timer = setTimeout(function () { close(id); }, ((end - start) / rate) * 1000 + 1500);
    });
    v.addEventListener('timeupdate', function () { if (shown && v.currentTime >= end) close(id); });
    v.addEventListener('ended', function () { close(id); });
    v.addEventListener('error', function () { close(id); });
    v.src = d.url;
  });
};
