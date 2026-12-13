// The tracker swaps page bodies with HTMX. Bind once, and remeasure new rails.
(() => {
  const one = (selector, root = document) => root.querySelector(selector);
  const all = (selector, root = document) => root.querySelectorAll(selector);

  const initialized = new WeakSet();
  function initRail(rail) {
    if (initialized.has(rail)) return;
    initialized.add(rail);
    const group = rail.parentElement;
    const update = () => {
      one('[data-slide="-1"]', group).hidden = rail.scrollLeft < 2;
      one('[data-slide="1"]', group).hidden = rail.scrollLeft >= rail.scrollWidth - rail.clientWidth - 2;
    };
    const reveal = (link) => {
      if (!link) return;
      const start = link.offsetLeft;
      const end = start + link.offsetWidth;
      if (start < rail.scrollLeft + 40) rail.scrollLeft = start - 44;
      if (end > rail.scrollLeft + rail.clientWidth - 40)
        rail.scrollLeft = end - rail.clientWidth + 44;
      update();
    };
    all('[data-slide]', group).forEach(btn => {
      btn.onclick = () => rail.scrollBy({
        left: Number(btn.dataset.slide) * Math.max(100, rail.clientWidth - 85),
        behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'
      });
    });
    rail.addEventListener('scroll', update, { passive: true });
    rail.addEventListener('keydown', (e) => {
      const links = [...rail.children];
      const index = links.indexOf(e.target);
      const target = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: links.length - 1 }[e.key];
      if (!links[target]) return;
      e.preventDefault();
      links[target].focus({ preventScroll: true });
      reveal(links[target]);
    });
    const measure = () => reveal(one('[aria-current]', rail));
    new ResizeObserver(measure).observe(rail);
    document.fonts.ready.then(measure);
  }

  function initPremieres(row) {
    if (initialized.has(row)) return;
    initialized.add(row);
    let start;
    let dragged = false;
    const measure = () => row.classList.toggle('can-drag', row.scrollWidth > row.clientWidth);
    new ResizeObserver(measure).observe(row);
    measure();

    row.addEventListener('pointerdown', e => {
      dragged = false;
      if (e.pointerType !== 'mouse' || e.button !== 0 || !row.classList.contains('can-drag')) return;
      // Leave the scrollbar itself and touch swipes to the browser.
      if (e.clientY >= row.getBoundingClientRect().top + row.clientHeight) return;
      start = { id: e.pointerId, x: e.clientX, y: e.clientY, left: row.scrollLeft };
      // Keep ordinary clicks on their original link or watch button.
      e.target.setPointerCapture(e.pointerId);
    });
    row.addEventListener('dragstart', e => {
      if (start) e.preventDefault();
    });
    row.addEventListener('pointermove', e => {
      if (start?.id !== e.pointerId) return;
      const dx = e.clientX - start.x;
      if (!dragged) {
        if (Math.hypot(dx, e.clientY - start.y) < 6) return;
        dragged = true;
        row.classList.add('dragging');
      }
      row.scrollLeft = start.left - dx;
    });
    const finish = e => {
      if (start?.id !== e.pointerId) return;
      start = null;
      row.classList.remove('dragging');
    };
    row.addEventListener('pointerup', finish);
    row.addEventListener('pointercancel', finish);
    row.addEventListener('lostpointercapture', finish);
    row.addEventListener('click', e => {
      if (!dragged || !e.detail) return;
      e.preventDefault();
      e.stopPropagation();
    }, true);
  }

  function openDialog(dialog) {
    one('.f-dialog[open]')?.close();
    dialog.showModal();
    window.folioMotion?.dialog(dialog);
  }

  function renderStars(panel, score) {
    one('[data-preview]', panel).textContent = score === '' ? '–' : score;
    all('[data-star]', panel).forEach(star => {
      star.classList.toggle('filled', Number(star.dataset.star) <= Number(score));
    });
  }

  function rating(button) {
    const panel = one('#folio-rating');
    const form = one('form', panel);
    if (form.hasAttribute('aria-busy')) return;
    const input = form.elements.score;
    const state = button.dataset;
    one('[data-name]', panel).textContent = state.title;
    one('img', panel).src = state.image;
    one('[role=alert]', panel).textContent = '';
    one('.f-exact', panel).hidden = true;
    one('[data-clear]', panel).disabled = state.score === '';
    input.value = state.score;
    renderStars(panel, state.score);
    const save = async (value) => {
      if (form.hasAttribute('aria-busy')) return;
      form.setAttribute('aria-busy', 'true');
      renderStars(panel, value);
      // Start the write immediately, then let the last star land before closing.
      const wave = window.folioMotion?.stars(panel, value);
      const body = new FormData(form);
      body.set('score', value);
      try {
        const response = await fetch(state.rate, { method: 'POST', body });
        if (!response.ok || !(await response.json()).success) throw new Error();
        forgetSnapshots();
        await wave;
        if (new URLSearchParams(location.search).get('unrated') ||
            one('[name="sort"][form="f-query"]')?.value === 'score') {
          location.reload();
          return;
        }
        all('[data-rate]').forEach(other => {
          if (other.dataset.rate !== state.rate) return;
          other.dataset.score = value;
          one('span', other).textContent = value;
        });
        panel.close();
      } catch {
        renderStars(panel, state.score);
        one('[role=alert]', panel).textContent = 'Could not save your rating. Please retry.';
      } finally {
        form.removeAttribute('aria-busy');
      }
    };
    all('[data-star]', panel).forEach(star => {
      star.onmouseenter = star.onfocus = () => {
        if (!form.hasAttribute('aria-busy')) renderStars(panel, star.dataset.star);
      };
      star.onclick = () => save(star.dataset.star);
    });
    one('.f-stars', panel).onmouseleave = () => {
      if (!form.hasAttribute('aria-busy')) renderStars(panel, state.score);
    };
    one('[data-clear]', panel).onclick = () => save('');
    one('[data-exact]', panel).onclick = () => {
      one('.f-exact', panel).hidden = false;
      input.focus();
    };
    form.onsubmit = e => {
      e.preventDefault();
      save(input.value);
    };
    openDialog(panel);
  }

  function statusMenu(button) {
    const panel = one('#folio-status');
    const form = one('form', panel);
    const state = button.dataset;
    form.action = state.url;
    one('[data-name]', panel).textContent = state.title;
    const picked = state.label === 'Next to read';
    all('[name=status]', form).forEach(option => {
      option.hidden = option.value === 'Next to read' && (picked || state.state !== 'Planning');
      if (state.kind === 'book' && option.value === 'In progress') {
        option.textContent = state.state === 'Completed' ? 'Read again' : 'Reading';
      }
      option.classList.toggle('chosen', option.value === state.state && !picked);
    });
    form.onsubmit = e => {
      const replace = form.elements.replace;
      if (state.kind === 'book' && e.submitter.value === 'In progress' && replace &&
          replace.value !== state.id && !confirm('Start ' + state.title + ' and move ' + form.dataset.current + ' to Paused?')) {
        e.preventDefault();
      }
    };
    one('[data-editor]', panel).onclick = () => {
      panel.close();
      const editor = one('#folio-editor');
      editor.replaceChildren();
      htmx.ajax('GET', state.track, {
        target: editor, swap: 'innerHTML',
        values: { instance_id: state.id, keep_page: '1', return_url: encodeURIComponent(location.pathname + location.search) }
      }).then(() => window.dispatchEvent(new Event('folio-edit')));
    };
    openDialog(panel);
  }

  document.addEventListener('click', e => {
    const button = e.target.closest('button');
    if (e.target.matches('dialog.f-dialog')) {
      const rect = e.target.getBoundingClientRect();
      if (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom) e.target.close();
    }
    if (!button) return;
    const d = button.dataset;
    if ('localSearch' in d) {
      const form = button.closest('form');
      form.classList.toggle('search-open');
      if (form.classList.contains('search-open')) one('input[type=search]', form).focus();
    }
    if ('close' in d) button.closest('dialog').close();
    if (d.open) openDialog(document.getElementById(d.open));
    if (d.rate) rating(button);
    if (d.state) statusMenu(button);
  });
  document.addEventListener('htmx:afterSwap', e => {
    if (e.detail.target.id === 'folio-lists-body') openDialog(one('#folio-lists'));
  });
  document.addEventListener('input', e => {
    if (!e.target.matches('[data-find-list]')) return;
    const needle = e.target.value.trim().toLowerCase();
    all('.f-members label').forEach(row => { row.hidden = !row.textContent.toLowerCase().includes(needle); });
  });
  // Confirm a list choice only when the reader changes it. Opening the dialog or
  // filtering rows must not replay the checkmark on saved memberships.
  document.addEventListener('change', e => {
    const box = e.target;
    if (!box.matches('.f-members input[type=checkbox]')) return;
    box.classList.remove('f-ticked');
    if (!box.checked) return;
    void box.offsetWidth;
    box.classList.add('f-ticked');
  });
  document.addEventListener('animationend', e => {
    if (e.target.matches?.('.f-members .f-ticked')) e.target.classList.remove('f-ticked');
  });

  // Saves answer with HX-Location. htmx always pushes that path and first
  // snapshots the page as it was before the save, so handle three cases here:
  // skip the redirect once the reader has moved on, refresh in place when the
  // save returns to the same page, and drop snapshots that predate the save.
  const origins = new WeakMap();
  let navigations = 0;
  const forgetSnapshots = () => {
    try { localStorage.removeItem('htmx-history-cache'); } catch { /* Storage is optional. */ }
  };
  const isWrite = detail => (detail.requestConfig?.verb || 'get') !== 'get';
  const succeeded = xhr => xhr.status >= 200 && xhr.status < 400;
  window.addEventListener('popstate', () => { navigations++; });
  // A save can outlive its form: after navigating away, the form is detached and
  // its events no longer reach the document, so listen on the form itself.
  const listening = new WeakSet();
  const follow = e => {
    const { xhr } = e.detail;
    const origin = origins.get(xhr);
    if (!origin || origin.done || !succeeded(xhr)) return;
    origin.done = true;
    forgetSnapshots();
    const header = xhr.getResponseHeader('HX-Location');
    if (!header) return;
    if (origin.navigations !== navigations || origin.href !== location.href) {
      // The write already succeeded. Leave the reader where they are now.
      e.preventDefault();
      return;
    }
    let spec = { path: header };
    if (header.startsWith('{')) {
      try { spec = JSON.parse(header); } catch { return; }
    }
    const destination = new URL(spec.path, location.href);
    if (destination.origin !== location.origin ||
        destination.pathname + destination.search !== location.pathname + location.search) return;
    // Same page: swap in the fresh copy without adding a history entry.
    e.preventDefault();
    htmx.ajax('GET', destination.pathname + destination.search, {
      target: spec.target || 'body', swap: spec.swap, headers: spec.headers,
      select: spec.select, values: spec.values
    });
  };
  document.addEventListener('htmx:beforeRequest', e => {
    const { xhr, requestConfig, boosted, target } = e.detail;
    if (isWrite(e.detail)) {
      origins.set(xhr, { href: location.href, navigations });
      const { elt } = e.detail;
      if (elt && !listening.has(elt)) {
        listening.add(elt);
        elt.addEventListener('htmx:beforeOnLoad', follow);
      }
    }
    else if (boosted || target === document.body || requestConfig?.target === document.body) {
      navigations++;
      // The follow-up GET can also arrive after another navigation.
      if (e.detail.elt === document.body) {
        const started = navigations;
        const ignoreLate = event => {
          if (event.detail.xhr === xhr && started !== navigations) event.preventDefault();
        };
        document.body.addEventListener('htmx:beforeOnLoad', ignoreLate);
        xhr.addEventListener('loadend', () => document.body.removeEventListener('htmx:beforeOnLoad', ignoreLate));
      }
    }
  });
  document.addEventListener('htmx:afterOnLoad', e => {
    // htmx may have just saved a pre-save snapshot while following HX-Location.
    if (origins.has(e.detail.xhr) && succeeded(e.detail.xhr)) forgetSnapshots();
  });
  // The status dialog sets its action when opened, after htmx has initialized.
  // Submit the current action through the same in-place path as a watch or save.
  document.addEventListener('submit', e => {
    const form = e.target;
    if (form.dataset.confirm && !confirm(form.dataset.confirm)) e.preventDefault();
    if (e.defaultPrevented || form.method !== 'post' || form.closest('[hx-boost="true"]')) return;
    // A button named "action" shadows the form.action property.
    const action = new URL(form.getAttribute('action') || '', location.href);
    if (action.origin !== location.origin || action.searchParams.get('keep_page') !== '1') return;
    e.preventDefault();
    if (form.hasAttribute('aria-busy')) return;
    form.setAttribute('aria-busy', 'true');
    const button = e.submitter;
    htmx.ajax('POST', action.href, {
      source: form, target: 'body', swap: 'none',
      values: button?.name ? { [button.name]: button.value } : {}
    }).finally(() => form.removeAttribute('aria-busy'));
  });
  const init = root => {
    all('.f-states', root).forEach(initRail);
    all('.f-posters', root).forEach(initPremieres);
  };
  init(document);
  document.addEventListener('htmx:historyRestore', () => init(document));
  document.addEventListener('htmx:afterSwap', e => {
    if (e.detail.target === document.body) init(document);
  });
})();
