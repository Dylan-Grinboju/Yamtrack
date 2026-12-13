// Folio's Cascade transitions. Keep links, buttons and scroll rails in place:
// move the artwork and text, never require an animation to finish to use them.
(() => {
  const one = (selector, root = document) => root.querySelector(selector);
  const all = (selector, root = document) => [...root.querySelectorAll(selector)];
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const compact = matchMedia('(max-width: 740px), (max-height: 440px)');
  const ease = 'cubic-bezier(.18,1,.32,1)';
  const glide = 'cubic-bezier(.35,.03,.17,1)';
  const still = () => reduced.matches || !Element.prototype.animate;
  const bounds = el => el?.getBoundingClientRect();
  const visible = r => r?.width && r.height && r.bottom > 0 && r.top < innerHeight &&
    r.left < innerWidth && r.right > 0;

  function play(el, frames, duration, delay = 0, easing = ease) {
    if (!el || still()) return;
    return el.animate(frames, { duration, delay, easing, fill: 'backwards' });
  }

  function rise(el, delay = 0, duration = 340, distance = 10) {
    play(el, [
      { opacity: 0, transform: 'translateY(' + distance + 'px)' },
      { opacity: 1, transform: 'none' }
    ], duration, delay);
  }

  function reveal(el, delay = 0, duration = 480, horizontal = false) {
    play(el, [
      { clipPath: horizontal ? 'inset(0% 100% 0% 0%)' : 'inset(100% 0% 0% 0%)' },
      { clipPath: 'inset(0% 0% 0% 0%)' }
    ], duration, delay, glide);
  }

  function home() {
    // The intro belongs to the first Home visit in this tab, even across reloads.
    try {
      if (sessionStorage.getItem('folio:intro')) return;
      sessionStorage.setItem('folio:intro', '1');
    } catch { return; }
    if (still()) return;
    const heading = one('.f-cascade-title span');
    if (heading) {
      const words = heading.textContent.split(' ');
      heading.replaceChildren();
      words.forEach((word, i) => {
        const part = document.createElement('span');
        part.textContent = word;
        if (i) heading.append(' ');
        heading.append(part);
        rise(part, i * 70, 590, 30);
      });
      play(one('.f-cascade-title path'), [
        { strokeDashoffset: 1, opacity: 0 }, { strokeDashoffset: 0, opacity: 1, offset: .55 },
        { strokeDashoffset: 0, opacity: 1, offset: .76 }, { strokeDashoffset: -1, opacity: 0 }
      ], 1040, 290, 'ease-in-out');
    }
    const rows = all('.f-episode').slice(0, 4);
    const posters = all('.f-posters article').slice(0, 4);
    all('.f-shows h3').forEach((el, i) => reveal(el, 140 + i * 120, 515, true));
    rows.forEach((row, i) => {
      const delay = 180 + i * 120;
      reveal(one('img', row), delay, 550, true);
      rise(one('.f-title', row), delay + 80, 470);
      rise(one('.f-minutes', row), delay + 130);
      rise(one('.f-check svg', row), delay + 180);
    });
    posters.forEach((poster, i) => {
      const delay = 310 + i * 135;
      reveal(one('.f-print', poster), delay, 700);
      rise(one('strong', poster), delay + 150, 440);
      rise(one('.f-between', poster), delay + 210);
    });
    const below = rows.length || posters.length ? 760 : 90;
    rise(one('.f-reading > div:first-child'), below);
    rise(one('.f-reading > a'), below + 70);
    reveal(one('.f-reading .f-current img'), below + 75);
    rise(one('.f-reading .f-current .f-title'), below + 145);
    rise(one('.f-reading .f-actions'), below + 155, 320, 0);
    rise(one('.f-home .f-reading + .f-heading, .f-home .f-shows + .f-heading'), below + 180);
    all('.f-soon section').forEach((section, i) => rise(section, below + 235 + i * 55));
  }

  function dialog(panel) {
    if (panel.classList.contains('finder')) {
      if (compact.matches) {
        rise(one('.finder-head', panel), 0, 220, -9);
        play(one('.finder-body', panel), [
          { clipPath: 'inset(0 0 97% 0)' }, { clipPath: 'inset(0 0 0% 0)' }
        ], 345);
      } else {
        rise(panel, 0, 355, -17);
        play(panel, [
          { clipPath: 'inset(0 0 83% 0 round 18px)' },
          { clipPath: 'inset(0 0 0% 0 round 18px)' }
        ], 420);
      }
    } else {
      rise(panel, 0, 300, compact.matches ? 38 : -14);
      all('.f-members label', panel).slice(0, 5).forEach((el, i) => rise(el, i * 37, 250, 7));
    }
  }

  function matches(list, first) {
    all('.finder-hit', list).slice(0, 5).forEach((row, i) => {
      rise(row, first ? i * 43 : i * 10, first ? 335 : 155, first ? 12 : 4);
    });
  }

  function preview(panel, first) {
    if (compact.matches || still()) return;
    const img = one('img', panel);
    img.getAnimations().forEach(a => a.cancel());
    if (first) reveal(img, 60, 410);
    else play(img, [
      { opacity: .28, transform: 'translateY(6px) scale(.96)' },
      { opacity: 1, transform: 'none' }
    ], 195);
  }

  function stars(panel, score) {
    if (still() || !score) return;
    rise(one('[data-preview]', panel), 0, 210, 6);
    let last;
    for (const star of all('.filled svg', panel)) {
      const i = Number(star.parentElement.dataset.star);
      last = play(star, [
        { opacity: .35, transform: 'scale(.75)' },
        { opacity: 1, transform: 'translateY(-3px) scale(1.1)', offset: .48 },
        { transform: 'none' }
      ], 210, (i - 1) * 21, 'ease-out');
    }
    return last?.finished.catch(() => {});
  }

  function burst(anchor) {
    if (still() || !anchor) return;
    for (let i = 0; i < 10; i++) {
      const fleck = document.createElement('i');
      fleck.className = 'f-fleck';
      anchor.append(fleck);
      const angle = Math.PI * 2 * i / 10;
      const distance = i % 2 ? 34 : 24;
      const x = Math.cos(angle) * distance;
      const y = Math.sin(angle) * distance;
      const flight = play(fleck, [
        { opacity: 0, transform: 'scale(.25)' },
        { opacity: 1, offset: .23 },
        { opacity: 0, transform: 'translate(' + x + 'px,' + y + 'px) rotate(' + angle + 'rad)' }
      ], 570, 190);
      flight.onfinish = flight.oncancel = () => fleck.remove();
    }
  }

  function finished(box) {
    burst(one('strong', box));
    const next = one('a', box);
    if (next) {
      reveal(one('img', next), 360, 480);
      rise(one('span', next), 465, 385);
      rise(one('svg', next), 560);
    }
  }

  // Match source and destination rectangles without scaling any surrounding UI.
  function move(element, from, to, ms) {
    if (!from || !visible(to)) return;
    const transform = 'translate(' + (from.left - to.left) + 'px,' +
      (from.top - to.top) + 'px) scale(' + from.width / to.width + ',' +
      from.height / to.height + ')';
    play(element, [
      { transformOrigin: 'top left', transform },
      { transformOrigin: 'top left', transform: 'none' }
    ], ms, 0, glide);
  }

  // A normal link can cross document boundaries. Only store geometry for this
  // tab, and only consume it on an immediate visit to the exact detail page.
  const coverKey = 'folio:cover';
  document.addEventListener('click', e => {
    if (still() || e.defaultPrevented || e.button || e.ctrlKey || e.shiftKey || e.metaKey || e.altKey) return;
    const link = e.target.closest('a[href]');
    if (!link || link.target || link.origin !== location.origin || !link.pathname.includes('/details/')) return;
    const source = one('img', link) || link.closest(
      '.f-entry, .f-current, .f-episode, .finder-preview'
    )?.querySelector('img');
    const rect = bounds(source);
    if (!visible(rect)) return;
    try {
      sessionStorage.setItem(coverKey, JSON.stringify({ path: link.pathname, at: Date.now(), rect }));
    } catch { /* Storage is optional. */ }
  });

  function detail() {
    const img = one('[data-detail-cover]');
    if (!img) return;
    let from;
    try {
      const previous = JSON.parse(sessionStorage.getItem(coverKey));
      sessionStorage.removeItem(coverKey);
      if (previous?.path === location.pathname && Date.now() - previous.at < 8000) from = previous.rect;
    } catch { /* Fall back to a local reveal. */ }
    const arrive = () => {
      if (from && img.naturalWidth) move(img, from, bounds(img), 510);
      else reveal(img, 0, 390);
    };
    if (img.complete) arrive();
    else img.addEventListener('load', arrive, { once: true });
  }

  function shelf(before) {
    const entries = all('.f-entry[data-item], .f-current[data-item]');
    const cards = entries.map(el => {
      // Move and clip the bookmark with its cover in grid view.
      const art = one('.f-art, img', el);
      return { el, art, rect: bounds(art) };
    }).filter(card => visible(card.rect));
    cards.forEach(({ el, art, rect }, i) => {
      const previous = before.covers.get(el.dataset.item);
      if (previous) {
        move(art, previous, rect, 430);
        return;
      }
      const delay = Math.min(i, 5) * 46;
      reveal(art, delay, 375);
      play(art, [{ transform: 'scale(1.09)' }, { transform: 'none' }], 435, delay);
      rise(one('.f-title', el), Math.min(i, 5) * 30 + 65, 280, 7);
    });
  }

  function saveToList(message, before) {
    const { savedItem, savedList } = message.dataset;
    const mark = one('[data-item="' + savedItem + '"] .f-save svg');
    rise(mark, 200, 290, -7);
    if (!savedList || !before.list) return;
    const group = one('.f-lists [data-collection="' + savedList + '"]');
    const target = visible(bounds(group)) ? group : one('[data-open="folio-collections"]');
    const to = bounds(target);
    if (!visible(to)) return;
    const { rect, image } = before.list;
    const copy = image.cloneNode();
    copy.alt = '';
    copy.className = 'f-flight';
    Object.assign(copy.style, {
      left: rect.left + 'px', top: rect.top + 'px',
      width: rect.width + 'px', height: rect.height + 'px'
    });
    document.body.append(copy);
    const x = to.left + to.width / 2 - rect.left - rect.width / 2;
    const y = to.top + to.height / 2 - rect.top - rect.height / 2;
    const flight = play(copy, [
      { transform: 'none' },
      { transform: 'translate(' + x * .43 + 'px,' + (y * .54 - 50) + 'px) rotate(-7deg) scale(.75)', offset: .5 },
      { transform: 'translate(' + x + 'px,' + y + 'px) scale(.16)', opacity: 0 }
    ], 505, 0, glide);
    flight.onfinish = flight.oncancel = () => copy.remove();
    play(target, [{ backgroundColor: '#f5cd91' }, { backgroundColor: 'transparent' }], 535, 390);
  }

  function episodes() {
    const shows = new Map();
    for (const form of all('form[data-episode]')) {
      const row = form.closest('.f-episode, .f-posters article, .f-entry');
      if (row) shows.set(form.dataset.show, { row, id: form.dataset.episode, rect: bounds(row) });
    }
    return shows;
  }

  function tick(icon, delay = 0) {
    if (!icon) return;
    const path = one('path:last-child', icon);
    if (path) {
      path.setAttribute('pathLength', '1');
      play(path, [
        { strokeDasharray: '1', strokeDashoffset: 1 },
        { strokeDasharray: '1', strokeDashoffset: 0 }
      ], 320, delay);
    }
    play(icon, [
      { transform: 'scale(.8)' },
      { transform: 'scale(1.12)', offset: .53 },
      { transform: 'none' }
    ], 325, delay);
  }

  function advance(before) {
    const after = episodes();
    for (const [show, old] of before) {
      const next = after.get(show);
      if (old.id === next?.id) continue;
      if (visible(old.rect)) {
        // A visual copy only. Never duplicate an interactive form or its token.
        const ghost = old.row.cloneNode(true);
        ghost.querySelectorAll('form,button').forEach(el => el.remove());
        ghost.removeAttribute('data-item');
        ghost.inert = true;
        ghost.setAttribute('aria-hidden', 'true');
        ghost.classList.add('f-outgoing');
        Object.assign(ghost.style, {
          left: old.rect.left + 'px', top: old.rect.top + 'px',
          width: old.rect.width + 'px', height: old.rect.height + 'px'
        });
        one('.f-page').append(ghost);
        const exit = play(ghost, [
          { opacity: 1, transform: 'none' },
          { opacity: 0, transform: 'translateX(-36px)' }
        ], 200, 0, 'ease-in');
        exit.onfinish = exit.oncancel = () => ghost.remove();
      }
      if (next) {
        rise(next.row, 130, 360, 17);
        tick(one('.f-check svg', next.row), 195);
        const thumbnail = one('.f-episode img', next.row);
        play(thumbnail, [
          { opacity: .3, transform: 'translateX(-12%) scale(1.08)' },
          { opacity: 1, transform: 'none' }
        ], 420, 115);
      }
    }
    for (const [show, next] of after) {
      if (!before.has(show)) rise(next.row, 70);
    }
  }

  // HTMX keeps the document alive for filters and for the existing redirect_back
  // refresh after a successful form post. Pair geometry with the actual request.
  const outgoing = new WeakMap();
  document.addEventListener('htmx:historyRestore', () => {
    // HTMX can snapshot the page in the middle of a confirmation.
    all('.f-flight, .f-outgoing, #messages-list .toast-success')
      .forEach(el => el.remove());
    all('.f-dialog[open], .finder[open]').forEach(el => el.close());
    all('.f-slide-in').forEach(el => el.classList.remove('f-slide-in'));
  });
  document.addEventListener('htmx:beforeSwap', e => {
    const { target, xhr, shouldSwap } = e.detail;
    if (target !== document.body || !shouldSwap || !one('.f-page')) return;
    // Only animate changes within a shelf. Page navigation replaces it outright.
    if (e.detail.requestConfig.elt.closest('.f-mast, .f-pages')) return;
    const image = one('#folio-lists[open] .f-identity img');
    const covers = new Map();
    if (!still()) {
      for (const img of all('.f-cover img, .f-current > img')) {
        const rect = bounds(img);
        if (visible(rect)) covers.set(img.closest('[data-item]').dataset.item, rect);
      }
    }
    outgoing.set(xhr, {
      covers, shows: episodes(), active: bounds(one('.f-states [aria-current]')),
      list: image && { image, rect: bounds(image) },
      rail: one('.f-states')?.scrollLeft, posters: one('.f-posters')?.scrollLeft,
      scroll: one('.f-episodes')?.scrollTop
    });
  });

  document.addEventListener('htmx:afterSwap', e => {
    if (e.detail.target === document.body && one('.f-home')) home();
    const before = outgoing.get(e.detail.xhr);
    if (!before || e.detail.target !== document.body || !one('.f-page')) return;
    outgoing.delete(e.detail.xhr);
    const rail = one('.f-states');
    if (rail) rail.scrollLeft = before.rail || 0;
    const posters = one('.f-posters');
    if (posters) posters.scrollLeft = before.posters || 0;
    const rows = one('.f-episodes');
    if (rows) rows.scrollTop = before.scroll || 0;
    if (still()) return;
    tick(one('#messages-list .toast-success > svg'));
    const completed = one('#messages-list .f-finished');
    if (completed) {
      finished(completed);
      return;
    }
    const saved = one('#messages-list [data-saved-item]');
    if (saved) saveToList(saved, before);
    else if (one('#messages-list [data-undo]') || one('.f-home')) advance(before.shows);
    else if (rail) {
      const link = one('[aria-current]', rail);
      const from = before.active;
      if (link && from) {
        const rect = bounds(link);
        link.style.setProperty('--from-x', (from.left - rect.left) + 'px');
        link.style.setProperty('--from-scale', from.width / rect.width);
        link.classList.add('f-slide-in');
      }
      shelf(before);
    }
  });

  window.folioMotion = { dialog, matches, preview, stars };
  const completion = one('#messages-list .f-finished');
  if (!completion && one('.f-home')) home();
  if (still()) return;
  if (completion) {
    tick(one('#messages-list .toast-success > svg'));
    finished(completion);
  }
  else detail();
})();
