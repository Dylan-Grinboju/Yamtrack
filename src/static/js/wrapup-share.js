// Draws the wrap-up summary on a canvas and shares or downloads it as a PNG.
document.addEventListener("DOMContentLoaded", function () {
  const button = document.getElementById("wrapup-share");
  const dataElement = document.getElementById("wrapup_share");
  if (!button || !dataElement) {
    return;
  }
  const data = JSON.parse(dataElement.textContent);

  const WIDTH = 1080;
  const HEIGHT = 1350;
  const MARGIN = 80;
  const FONT =
    'system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif';

  // Posters come from other origins; one that does not allow it is skipped
  // instead of tainting the canvas. The page already shows the same posters
  // without CORS, so the browser cache holds copies that a CORS request may
  // not reuse: fetch them again, bypassing the cache.
  async function loadImage(url) {
    try {
      const response = await fetch(url, { mode: "cors", cache: "no-store" });
      if (!response.ok) {
        return null;
      }
      return await createImageBitmap(await response.blob());
    } catch (error) {
      return null;
    }
  }

  function roundedRect(context, x, y, width, height, radius) {
    context.beginPath();
    context.roundRect(x, y, width, height, radius);
  }

  function fitText(context, text, maxWidth) {
    if (context.measureText(text).width <= maxWidth) {
      return text;
    }
    let shortened = text;
    while (
      shortened.length > 1 &&
      context.measureText(`${shortened}…`).width > maxWidth
    ) {
      shortened = shortened.slice(0, -1);
    }
    return `${shortened}…`;
  }

  async function draw() {
    const canvas = document.createElement("canvas");
    canvas.width = WIDTH;
    canvas.height = HEIGHT;
    const context = canvas.getContext("2d");

    const background = context.createLinearGradient(0, 0, WIDTH, HEIGHT);
    background.addColorStop(0, "#312e81");
    background.addColorStop(0.55, "#1a1d20");
    background.addColorStop(1, "#111315");
    context.fillStyle = background;
    context.fillRect(0, 0, WIDTH, HEIGHT);

    context.textBaseline = "top";
    context.fillStyle = "#a5b4fc";
    context.font = `600 34px ${FONT}`;
    context.fillText("YAMTRACK", MARGIN, MARGIN);

    context.fillStyle = "#ffffff";
    context.font = `800 96px ${FONT}`;
    context.fillText(
      fitText(context, data.title, WIDTH - MARGIN * 2),
      MARGIN,
      MARGIN + 56
    );

    // Headline numbers
    let y = MARGIN + 220;
    const columnWidth = (WIDTH - MARGIN * 2) / Math.max(data.stats.length, 1);
    data.stats.forEach((stat, index) => {
      const x = MARGIN + columnWidth * index;
      context.fillStyle = "#ffffff";
      context.font = `800 88px ${FONT}`;
      context.fillText(String(stat.value), x, y);
      context.fillStyle = "#9ca3af";
      context.font = `500 30px ${FONT}`;
      context.fillText(stat.label, x, y + 100);
    });
    y += 190;

    // Finished per media type
    if (data.totals.length) {
      context.fillStyle = "#d1d5db";
      context.font = `500 32px ${FONT}`;
      context.fillText(
        fitText(context, data.totals.join("  ·  "), WIDTH - MARGIN * 2),
        MARGIN,
        y
      );
      y += 80;
    }

    // Top genres as pills
    if (data.genres.length) {
      context.fillStyle = "#a5b4fc";
      context.font = `600 28px ${FONT}`;
      context.fillText("TOP GENRES", MARGIN, y);
      y += 50;
      let x = MARGIN;
      context.font = `600 30px ${FONT}`;
      data.genres.forEach((genre) => {
        const width = context.measureText(genre).width + 48;
        if (x + width > WIDTH - MARGIN) {
          return;
        }
        context.fillStyle = "#7c3aed";
        roundedRect(context, x, y, width, 58, 29);
        context.fill();
        context.fillStyle = "#ffffff";
        context.fillText(genre, x + 24, y + 13);
        x += width + 16;
      });
      y += 110;
    }

    // Favourite posters
    const posters = (
      await Promise.all(data.posters.map((poster) => loadImage(poster.image)))
    ).filter(Boolean);
    if (posters.length) {
      context.fillStyle = "#a5b4fc";
      context.font = `600 28px ${FONT}`;
      context.fillText("FAVOURITES", MARGIN, y);
      y += 50;
      const gap = 20;
      const count = Math.min(posters.length, 6);
      const posterWidth = (WIDTH - MARGIN * 2 - gap * 5) / 6;
      const posterHeight = posterWidth * 1.5;
      posters.slice(0, count).forEach((poster, index) => {
        const x = MARGIN + (posterWidth + gap) * index;
        context.save();
        roundedRect(context, x, y, posterWidth, posterHeight, 14);
        context.clip();
        context.drawImage(poster, x, y, posterWidth, posterHeight);
        context.restore();
      });
      y += posterHeight + 60;
    }

    if (data.binge) {
      context.fillStyle = "#d1d5db";
      context.font = `500 30px ${FONT}`;
      context.fillText(
        fitText(context, data.binge, WIDTH - MARGIN * 2),
        MARGIN,
        Math.min(y, HEIGHT - MARGIN - 40)
      );
    }

    return canvas;
  }

  function download(blob) {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = data.filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }

  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const canvas = await draw();
      const blob = await new Promise((resolve) =>
        canvas.toBlob(resolve, "image/png")
      );
      if (!blob) {
        return;
      }
      const file = new File([blob], data.filename, { type: "image/png" });
      // the share sheet suits phones; on a desktop a file is more useful
      const touchDevice = window.matchMedia("(pointer: coarse)").matches;
      if (
        touchDevice &&
        navigator.canShare &&
        navigator.canShare({ files: [file] })
      ) {
        try {
          await navigator.share({ files: [file], title: data.title });
          return;
        } catch (error) {
          // sharing was cancelled or refused, fall back to a download
        }
      }
      download(blob);
    } finally {
      button.disabled = false;
    }
  });
});
