/* Looping animations settle onto one slow, shared beat once they have run a while.
 *
 * A CSS animation that loops forever (a working indicator, a waiting pulse, a progress shimmer) changes the picture
 * on every screen refresh, so the browser, the graphics chip and any remote-desktop stream showing the page redraw
 * the whole window 60 times a second for as long as it is on screen: hours, for a session that works all day.  On a
 * laptop that is several watts of heat spent on a 28px icon.
 *
 * A looping animation glides as written for its first GRACE_MS, so a short-lived spinner or loader looks as it
 * always did.  After that it is held and moved forward by this file, every TICK_MS, to where it would be by now.
 * Its shape, length and beat stay the same; it is drawn in poses.  Every animation moves on the same tick, so ten
 * of them cost the same few redraws a second as one, and they stay in step with each other (positions are counted
 * from the document timeline's origin, the clock hairline-sync.js pins the working animations to).
 *
 * Loops shorter than SHORT_LOOP_MS (spinners) get a longer grace, SHORT_GRACE_MS: at a few poses a turn a spinner
 * looks rough, and it is normally gone long before then; one that has spun that long is settled like the rest.
 * The grace period is counted per animation name, not per element: the
 * session list redraws its rows often, and a row drawn anew must not glide for another GRACE_MS each time. */
(function () {
  'use strict';
  const GRACE_MS = 4000;
  const TICK_MS = 200;
  const SHORT_LOOP_MS = 1000;
  const SHORT_GRACE_MS = 20000;
  const SWEEP_MS = 1000;
  if (typeof document.getAnimations !== 'function' || !document.timeline) return;
  const runningSince = new Map();      // animation name -> when a loop of that name was first seen, with no gap since
  const held = new Set();

  function nameOf(a) { return a.animationName || a.id || ''; }

  function sweep() {
    if (document.hidden) return;
    const now = performance.now();
    const seen = new Set();
    for (const a of document.getAnimations()) {
      const effect = a.effect;
      if (!effect || typeof effect.getComputedTiming !== 'function') continue;
      let timing;
      try { timing = effect.getComputedTiming(); } catch (_) { continue; }
      if (timing.iterations !== Infinity) continue;
      const duration = Number(timing.duration) || 0;
      if (duration <= 0) continue;
      const name = nameOf(a);
      if (!name) continue;
      seen.add(name);
      if (held.has(a)) continue;
      if (!runningSince.has(name)) { runningSince.set(name, now); continue; }
      if (now - runningSince.get(name) < (duration < SHORT_LOOP_MS ? SHORT_GRACE_MS : GRACE_MS)) continue;
      if (a.playState !== 'running') continue;
      try { a.pause(); held.add(a); } catch (_) { /* leave it gliding */ }
    }
    for (const name of Array.from(runningSince.keys())) if (!seen.has(name)) runningSince.delete(name);
  }

  function tick() {
    const t = Number(document.timeline.currentTime) || 0;
    setTimeout(tick, TICK_MS - (t % TICK_MS) + 1);
    if (document.hidden || !held.size) return;
    const beat = Math.round(t / TICK_MS) * TICK_MS + 1;     // just past the beat, so a stepped keyframe on it applies
    for (const a of Array.from(held)) {
      if (a.playState === 'idle' || !a.effect) { held.delete(a); continue; }
      try { a.currentTime = beat; } catch (_) { held.delete(a); }
    }
  }
  setInterval(sweep, SWEEP_MS);
  tick();
})();
