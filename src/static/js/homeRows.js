/*
 * Home page: let each media-type group collapse to a single scrolling row.
 *
 * - The row uses the same card width as the full grid (same column count), so
 *   switching between them never resizes cards.
 * - The saved state is applied by yamtrackApplyRow() from an inline script while
 *   the page is still parsing, so collapsed groups never flash as a grid.
 * - Rows can be dragged with the mouse; touch devices keep native swiping.
 */
(function () {
  const MIN_CARD = 180; // matches .media-grid minmax(180px, 1fr)
  const GAP = 16; // gap-4
  const WIDE = window.matchMedia("(min-width: 30rem)"); // the xs breakpoint

  function columns(width) {
    if (!WIDE.matches) {
      return 2; // grid-cols-2 below xs
    }
    return Math.max(1, Math.floor((width + GAP) / (MIN_CARD + GAP)));
  }

  function sizeGroup(group) {
    group.style.setProperty("--row-cols", columns(group.clientWidth));
  }

  const resizer = new ResizeObserver((entries) => {
    entries.forEach((entry) => sizeGroup(entry.target));
  });

  window.yamtrackApplyRow = function (group, key) {
    sizeGroup(group);
    resizer.observe(group);
    if (localStorage.getItem(key) === "1") {
      group.classList.add("is-row");
    }
  };

  function nearestCardOffset(grid) {
    const cards = Array.from(grid.children);
    let best = 0;
    let bestDistance = Infinity;
    cards.forEach((card) => {
      const offset = card.offsetLeft; // grid is position: relative in row mode
      const distance = Math.abs(offset - grid.scrollLeft);
      if (distance < bestDistance) {
        bestDistance = distance;
        best = offset;
      }
    });
    return best;
  }

  function enableMouseDrag(grid, group) {
    let pointerDown = false;
    let dragging = false;
    let justDragged = false;
    let startX = 0;
    let startScroll = 0;

    grid.addEventListener("pointerdown", (event) => {
      if (event.pointerType !== "mouse" || event.button !== 0) return;
      if (!group.classList.contains("is-row")) return;
      pointerDown = true;
      startX = event.clientX;
      startScroll = grid.scrollLeft;
    });

    grid.addEventListener("pointermove", (event) => {
      if (!pointerDown) return;
      const dx = event.clientX - startX;
      if (!dragging && Math.abs(dx) > 5) {
        dragging = true;
        grid.setPointerCapture(event.pointerId);
        grid.classList.add("is-dragging");
      }
      if (dragging) {
        grid.scrollLeft = startScroll - dx;
      }
    });

    const finish = () => {
      if (!pointerDown) return;
      pointerDown = false;
      if (!dragging) return;
      dragging = false;
      justDragged = true;
      // Glide to the nearest card, then hand control back to scroll snapping.
      grid.scrollTo({ left: nearestCardOffset(grid), behavior: "smooth" });
      let restored = false;
      const restoreSnap = () => {
        if (restored) return;
        restored = true;
        grid.classList.remove("is-dragging");
      };
      grid.addEventListener("scrollend", restoreSnap, { once: true });
      setTimeout(restoreSnap, 600);
    };
    grid.addEventListener("pointerup", finish);
    grid.addEventListener("pointercancel", finish);

    // A drag must not open the card it started on.
    grid.addEventListener(
      "click",
      (event) => {
        if (justDragged) {
          event.preventDefault();
          event.stopPropagation();
          justDragged = false;
        }
      },
      true,
    );
    grid.addEventListener("dragstart", (event) => {
      if (group.classList.contains("is-row")) event.preventDefault();
    });
  }

  window.yamtrackHomeRow = function (key) {
    return {
      key,
      row: localStorage.getItem(key) === "1",
      overflowing: false,
      atStart: true,
      atEnd: false,
      init() {
        const grid = this.$refs.grid;
        enableMouseDrag(grid, this.$root);
        grid.addEventListener("scroll", () => this.update(), { passive: true });
        new ResizeObserver(() => this.update()).observe(grid);
        this.update();
      },
      update() {
        const grid = this.$refs.grid;
        this.overflowing = this.row && grid.scrollWidth > grid.clientWidth + 1;
        this.atStart = grid.scrollLeft <= 1;
        this.atEnd = grid.scrollLeft + grid.clientWidth >= grid.scrollWidth - 1;
      },
      toggle() {
        this.row = !this.row;
        localStorage.setItem(this.key, this.row ? "1" : "0");
        this.$root.classList.toggle("is-row", this.row);
        this.$refs.grid.scrollLeft = 0;
        this.$nextTick(() => this.update());
      },
      slide(direction) {
        const grid = this.$refs.grid;
        grid.scrollBy({ left: direction * grid.clientWidth, behavior: "smooth" });
      },
    };
  };
})();
