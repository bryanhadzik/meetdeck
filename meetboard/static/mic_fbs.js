/* Feedback suppressor for the mic channel strip (Music page).
 *
 * Howl is one frequency that suddenly stands far above everything else and
 * stays at the same pitch, with nothing else near its level; speech has a row
 * of harmonics of similar strength that move around. Each tick (~50 ms) we
 * look at the mic spectrum; when one peak is FB_OVER dB above the band median
 * and holds the same pitch for HOLD_TICKS, we put a narrow notch on it
 * (-12 dB, Q 30 - about a quarter of a semitone wide, so voices barely change).
 * The same frequency howling again deepens that notch by 6 dB (to -30).
 * Up to MAX notches; when full, the shallowest one is moved. Each hit also asks
 * for a short dip of the whole mic (duck_db for DIP_MS) to break the loop at once.
 *
 * Pure logic, no Web Audio, so tests can feed it synthetic spectra.
 */
(function (root) {
  'use strict';
  var MAX = 8, FB_OVER = 28, FB_MIN_DB = -55, HOLD_TICKS = 3, NEAR = Math.pow(2, 1 / 24);   // a quarter tone
  var LONE = 10, FIRST = -12, STEP = -6, DEEPEST = -30, Q = 30, DIP_DB = 6, DIP_MS = 1200;

  function median(a) { var s = a.slice().sort(function (x, y) { return x - y; }); return s[Math.floor(s.length / 2)]; }

  function MicFbs() { this.reset(); }
  MicFbs.prototype.reset = function () { this.notches = []; this.bin = -1; this.count = 0; this.dipUntil = 0; this.hits = 0; };

  /* spec: Float32Array dB per bin; binHz: Hz per bin; now: ms.
     Returns {notches: [{hz, db, q}], dip_db, hit} - hit is the Hz just caught, or 0. */
  MicFbs.prototype.step = function (spec, binHz, now) {
    var hit = 0;
    if (spec && spec.length && binHz) {
      var lo = Math.max(2, Math.floor(150 / binHz)), hi = Math.min(spec.length - 2, Math.ceil(10000 / binHz));
      var maxV = -Infinity, maxI = -1, band = [];
      for (var i = lo; i <= hi; i += 1) { var v = spec[i]; if (i % 4 === 0) band.push(v); if (v > maxV) { maxV = v; maxI = i; } }
      var med = median(band), second = -Infinity;
      // a voice has many harmonics of similar strength; howl is one tone far above all the rest
      for (var j = lo; j <= hi; j++) if (Math.abs(j - maxI) > 3 && spec[j] > second) second = spec[j];
      if (maxV - med > FB_OVER && maxV > FB_MIN_DB && maxV - second > LONE) {
        if (Math.abs(maxI - this.bin) <= 2) this.count++; else { this.bin = maxI; this.count = 1; }
        if (this.count >= HOLD_TICKS) {
          // parabolic interpolation for the true pitch between bins
          var a = spec[maxI - 1], b = spec[maxI], c = spec[maxI + 1], d = (a - 2 * b + c) ? 0.5 * (a - c) / (a - 2 * b + c) : 0;
          hit = Math.round((maxI + Math.max(-0.5, Math.min(0.5, d))) * binHz);
          this.add(hit, now); this.count = 0; this.bin = -1;
        }
      } else { this.count = 0; this.bin = -1; }
    }
    return {notches: this.notches.slice(), dip_db: now < this.dipUntil ? DIP_DB : 0, hit: hit};
  };
  MicFbs.prototype.add = function (hz, now) {
    this.hits++; this.dipUntil = now + DIP_MS;
    for (var i = 0; i < this.notches.length; i++) {
      var n = this.notches[i];
      if (hz / n.hz < NEAR && n.hz / hz < NEAR) { n.db = Math.max(DEEPEST, n.db + STEP); n.at = now; return; }
    }
    if (this.notches.length >= MAX) {        // full: reuse the shallowest (oldest on a tie)
      var k = 0;
      for (var j = 1; j < this.notches.length; j++) {
        var x = this.notches[j], y = this.notches[k];
        if (x.db > y.db || (x.db === y.db && x.at < y.at)) k = j;
      }
      this.notches.splice(k, 1);
    }
    this.notches.push({hz: hz, db: FIRST, q: Q, at: now});
  };
  MicFbs.MAX = MAX;
  if (typeof module !== 'undefined' && module.exports) module.exports = MicFbs;
  else root.MicFbs = MicFbs;
})(this);
