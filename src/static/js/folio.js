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
        values: { instance_id: state.id, return_url: location.pathname + location.search }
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
  document.addEventListener('submit', e => {
    if (e.target.dataset.confirm && !confirm(e.target.dataset.confirm)) e.preventDefault();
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
