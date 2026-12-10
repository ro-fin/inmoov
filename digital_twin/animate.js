// Studio entrance motion (anime.js). Purely decorative: it never touches the robot, the twin or any control state.
// Reduced motion is tiered, not switched off: no movement, only a short fade so panels never pop in abruptly.
import anime from 'animejs';

const reduceQuery = matchMedia('(prefers-reduced-motion: reduce)');
let reduced = reduceQuery.matches || new URLSearchParams(location.search).get('reduce') === '1';
reduceQuery.addEventListener('change', e => { reduced = e.matches; });

const visibleSections = () => [...document.querySelectorAll('.panel [data-panel]:not([hidden]) .panel-section:not([hidden])')];

function reveal(targets, {distance = 12, stagger = 55, duration = 520} = {}) {
  if (!targets.length) return;
  anime.remove(targets);
  if (reduced) {
    anime({targets, opacity: [0, 1], duration: 150, easing: 'linear'});
    return;
  }
  anime({
    targets,
    opacity: [0, 1],
    translateY: [distance, 0],
    duration,
    delay: anime.stagger(stagger, {start: 40}),
    easing: 'cubicBezier(.22,1,.36,1)',
    // Leave no inline transform behind: it would create a containing block for fixed/sticky children.
    complete: () => targets.forEach(el => { el.style.transform = ''; }),
  });
}

// First paint: the top bar settles, then the open tab's sections rise in.
reveal([...document.querySelectorAll('.topbar > *')], {distance: -6, stagger: 70, duration: 600});
reveal(visibleSections().slice(0, 8));

// Tab change: app.js sets body[data-workspace]; only the first few sections animate so long panels stay quick.
new MutationObserver(() => reveal(visibleSections().slice(0, 8), {stagger: 45, duration: 440}))
  .observe(document.body, {attributes: true, attributeFilter: ['data-workspace']});
