// node tests/mic_fbs_test.js  - synthetic howl / speech through MicFbs
const MicFbs = require('../static/mic_fbs.js');
let fails = 0;
const ok = (c, m) => { console.log((c ? '  ok  ' : '  FAIL ') + m); if (!c) fails++; };
const BIN = 48000 / 8192, N = 4096;
function spec(peaks, floor = -80) { const s = new Float32Array(N).fill(floor); for (const [hz, db] of peaks) { const i = Math.round(hz / BIN); s[i] = db; s[i - 1] = db - 8; s[i + 1] = db - 8; } return s; }

console.log('steady howl at 2.5 kHz');
let f = new MicFbs(), r, t = 0;
for (let i = 0; i < 3; i++, t += 50) r = f.step(spec([[2500, -20]]), BIN, t);
ok(r.notches.length === 1 && Math.abs(r.notches[0].hz - 2500) < 10, 'notch placed near 2500 Hz: ' + JSON.stringify(r.notches));
ok(r.dip_db > 0, 'mic dipped right away');
for (let i = 0; i < 3; i++, t += 50) r = f.step(spec([[2502, -25]]), BIN, t);
ok(r.notches.length === 1 && r.notches[0].db === -18, 'same howl again deepens the notch to -18: ' + r.notches[0].db);
t += 2000; r = f.step(spec([]), BIN, t);
ok(r.dip_db === 0, 'dip released after it stays quiet');

console.log('speech: harmonics that move every tick');
f = new MicFbs(); t = 0;
for (let i = 0; i < 100; i++, t += 50) { const f0 = 120 + (i % 7) * 15; r = f.step(spec([[f0 * 3, -25], [f0 * 5, -30]]), BIN, t); }
ok(r.notches.length === 0, 'no notches for moving speech peaks');

console.log('held vowel: steady harmonics of similar strength');
f = new MicFbs(); t = 0;
for (let i = 0; i < 40; i++, t += 50) r = f.step(spec([[220, -24], [440, -22], [660, -26], [880, -28], [1100, -30]]), BIN, t);
ok(r.notches.length === 0, 'no notch on a held vowel');

console.log('howl while talking');
f = new MicFbs(); t = 0;
for (let i = 0; i < 4; i++, t += 50) r = f.step(spec([[220, -30], [440, -32], [3150, -12]]), BIN, t);
ok(r.notches.length === 1 && Math.abs(r.notches[0].hz - 3150) < 10, 'caught the howl over the voice');

console.log('quiet room: no peaks');
f = new MicFbs(); for (let i = 0; i < 40; i++) r = f.step(spec([[1000, -70]]), BIN, i * 50);
ok(r.notches.length === 0, 'a faint steady hum below the level floor is left alone');

console.log('many howls');
f = new MicFbs(); t = 0;
for (const hz of [300, 600, 900, 1500, 2100, 2800, 3600, 4500, 6000, 7200]) for (let i = 0; i < 3; i++, t += 50) r = f.step(spec([[hz, -20]]), BIN, t);
ok(r.notches.length === MicFbs.MAX, 'capped at ' + MicFbs.MAX + ' notches');
ok(r.notches.some(n => Math.abs(n.hz - 7200) < 10), 'newest howl got a notch');
process.exit(fails ? 1 : 0);
