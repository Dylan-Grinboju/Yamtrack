// Folio replaces page bodies during soft navigation. Bind to the current dialog
// only while it is open, so the shortcut also works after a navigation.
(() => {
  function openSearch() {
    const dialog = document.querySelector('dialog#site-search');
    if (!dialog || dialog.open) return;
    const one = selector => dialog.querySelector(selector);
    const form = one('form');
    const input = form.elements.q;
    const type = form.elements.media_type;
    const tabs = one('.finder-types');
    const list = one('#finder-matches');
    const results = one('.finder-results');
    const notice = one('.finder-notice');
    const preview = one('.finder-preview');
    const lifetime = new AbortController();
    const on = (target, name, handler, capture = false) =>
      target.addEventListener(name, handler, { signal: lifetime.signal, capture });
    let pending, timer, selected, usingKeys;
    let rows = [];
    let firstQuery = true;

    function syncFilters() {
      const label = type.selectedOptions[0].textContent;
      one('.finder-type [data-label]').textContent = label;
      const scope = type.value === 'all' ? 'everything' : type.value === 'tv' ? 'TV shows' : label.toLowerCase();
      input.placeholder = 'Search ' + scope + '…';
      for (const tab of tabs.children) {
        const active = tab.dataset.kind === type.value;
        tab.setAttribute('aria-pressed', active);
        if (active) tab.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      }
      for (const picker of dialog.querySelectorAll('[data-sources]')) {
        const select = picker.querySelector('select');
        picker.hidden = select.disabled = picker.dataset.sources !== type.value;
        picker.querySelector('[data-label]').textContent = select.selectedOptions[0].textContent;
      }
    }

    function highlight(index, keyboard = false, first = false) {
      usingKeys = keyboard;
      one('[data-enter]').textContent = keyboard ? 'Open' : 'All results';
      list.children[selected]?.setAttribute('aria-selected', 'false');
      selected = index;
      const row = rows[index];
      const option = list.children[index];
      option.setAttribute('aria-selected', 'true');
      input.setAttribute('aria-activedescendant', option.id);
      if (keyboard) option.scrollIntoView({ block: 'nearest' });
      preview.hidden = false;
      preview.querySelector('img').src = option.querySelector('img').src;
      preview.querySelector('[data-title]').textContent = row.title;
      preview.querySelector('[data-info]').textContent = [row.type, row.year].filter(Boolean).join(' · ');
      preview.querySelector('a').href = row.url;
      preview.querySelector('[data-open-label]').textContent = 'Open ' + (row.type === 'TV Show' ? 'show' : row.type.toLowerCase());
      window.folioMotion?.preview(preview, first);
    }

    function render(data) {
      rows = data.results;
      const fragment = document.createDocumentFragment();
      rows.forEach((row, index) => {
        const option = one('template').content.firstElementChild.cloneNode(true);
        option.id = 'finder-hit-' + index;
        option.href = row.url;
        option.title = row.title;
        option.querySelector('img').src = row.image;
        option.querySelector('[data-title]').textContent = row.title;
        option.querySelector('[data-info]').textContent = [row.author || row.type, row.year].filter(Boolean).join(' · ');
        option.setAttribute('aria-selected', 'false');
        fragment.append(option);
      });
      list.replaceChildren(fragment);
      results.scrollTop = 0;
      list.setAttribute('aria-busy', 'false');
      input.setAttribute('aria-expanded', Boolean(rows.length));
      if (rows.length) {
        notice.textContent = data.partial ? 'Some sources are unavailable.' : '';
        window.folioMotion?.matches(list, firstQuery);
        highlight(0, false, firstQuery);
        if (input.value.trim()) firstQuery = false;
      } else if (data.partial) {
        notice.textContent = 'Search is temporarily unavailable. Try another source or retry in a moment.';
      } else {
        notice.textContent = input.value.trim() ? 'No matches. Try a different title or media type.' : 'Start typing to find a title.';
      }
    }

    function cancel() {
      clearTimeout(timer);
      pending?.abort();
    }

    function closeSearch() {
      // A queued close event may arrive after a quick reopen.
      cancel();
      lifetime.abort();
      dialog.close();
    }

    function schedule(delay = 0) {
      cancel();
      rows = [];
      selected = -1;
      usingKeys = false;
      preview.hidden = true;
      list.replaceChildren();
      input.removeAttribute('aria-activedescendant');
      input.setAttribute('aria-expanded', 'false');
      list.setAttribute('aria-busy', 'true');
      const query = input.value.trim();
      one('[data-clear]').hidden = !input.value;
      one('.finder-heading').textContent = query ? 'Top matches' : 'Recently added';
      one('[data-enter]').textContent = 'All results';
      one('button[type=submit]').disabled = !query;
      one('.finder-body').classList.toggle('recent', !query);
      notice.textContent = query ? 'Searching…' : 'Loading your library…';
      timer = setTimeout(async () => {
        const params = new URLSearchParams(new FormData(form));
        params.set('q', query);
        pending = new AbortController();
        const { signal } = pending;
        try {
          const response = await fetch(dialog.dataset.suggestions + '?' + params, { signal });
          if (!response.ok || response.redirected) throw new Error('Search failed');
          const data = await response.json();
          if (!signal.aborted) render(data);
        } catch {
          if (!signal.aborted) render({ results: [], partial: true });
        }
      }, query ? delay : 0);
    }

    function changeScope() {
      firstQuery = true;
      syncFilters();
      schedule();
      input.focus({ preventScroll: true });
    }

    on(tabs, 'click', e => {
      const tab = e.target.closest('[data-kind]');
      if (!tab) return;
      type.value = tab.dataset.kind;
      changeScope();
    });
    on(form, 'change', e => {
      if (e.target.matches('select')) changeScope();
    });
    on(one('[data-clear]'), 'click', () => {
      firstQuery = true;
      input.value = '';
      input.focus();
      schedule();
    });
    on(input, 'input', e => {
      if (!e.isComposing) schedule(type.value === 'all' ? 400 : 260);
    });
    on(input, 'compositionend', () => schedule(260));
    on(input, 'keydown', e => {
      if (e.isComposing) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        closeSearch();
      } else if (rows.length && ['ArrowDown', 'ArrowUp'].includes(e.key)) {
        e.preventDefault();
        const step = e.key === 'ArrowDown' ? 1 : -1;
        highlight((selected + step + rows.length) % rows.length, true);
      } else if (e.key === 'Enter' && usingKeys && rows[selected]) {
        e.preventDefault();
        list.children[selected].click();
      }
    });
    on(form, 'submit', e => {
      if (!input.value.trim()) e.preventDefault();
      else input.value = input.value.trim();
    });
    on(list, 'pointermove', e => {
      const option = e.target.closest('.finder-hit');
      if (e.pointerType !== 'mouse' || !option || option === list.children[selected]) return;
      highlight(Array.prototype.indexOf.call(list.children, option));
    });
    on(dialog, 'error', e => {
      if (e.target.matches('img') && e.target.getAttribute('src') !== dialog.dataset.fallback) {
        e.target.src = dialog.dataset.fallback;
      }
    }, true);
    on(one('.finder-close'), 'click', closeSearch);
    on(dialog, 'click', e => {
      if (e.target === dialog) closeSearch();
    });
    on(dialog, 'cancel', closeSearch);
    // On phones the on-screen keyboard can cover part of the layout viewport.
    if (window.visualViewport) {
      const fit = () => dialog.style.setProperty('--finder-height', window.visualViewport.height + 'px');
      on(window.visualViewport, 'resize', fit);
      fit();
    }
    dialog.showModal();
    window.folioMotion?.dialog(dialog);
    syncFilters();
    input.focus({ preventScroll: true });
    input.select();
    schedule();
  }

  document.addEventListener('click', e => {
    if (e.target.closest('[data-search-toggle]')) openSearch();
  });
  document.addEventListener('keydown', e => {
    if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey || e.isComposing ||
        e.target.closest('input,select,textarea,[contenteditable],dialog') ||
        document.querySelector('dialog[open]')) return;
    e.preventDefault();
    openSearch();
  });
})();
