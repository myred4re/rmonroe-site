(() => {
  "use strict";

  const TZ = "America/New_York";
  const $ = (id) => document.getElementById(id);

  function partsInZone(date, timeZone = TZ) {
    const numeric = new Intl.DateTimeFormat("en-US", {
      timeZone,
      year: "numeric",
      month: "numeric",
      day: "numeric",
    }).formatToParts(date);
    const pretty = new Intl.DateTimeFormat("en-US", {
      timeZone,
      weekday: "long",
      month: "long",
      day: "numeric",
      year: "numeric",
    }).formatToParts(date);
    const grab = (arr, type) => arr.find((p) => p.type === type)?.value;
    return {
      year: Number(grab(numeric, "year")),
      month: Number(grab(numeric, "month")),
      day: Number(grab(numeric, "day")),
      weekday: grab(pretty, "weekday"),
      monthName: grab(pretty, "month"),
    };
  }

  function formatLongDate(date = new Date(), timeZone = TZ) {
    return new Intl.DateTimeFormat("en-US", {
      timeZone,
      weekday: "long",
      month: "long",
      day: "numeric",
      year: "numeric",
    }).format(date);
  }

  function formatPhotoDate(isoDate) {
    if (!isoDate) return "";
    const d = isoDate.includes("T")
      ? new Date(isoDate)
      : new Date(`${isoDate}T12:00:00Z`);
    if (Number.isNaN(d.getTime())) return "";
    return new Intl.DateTimeFormat("en-US", {
      timeZone: TZ,
      month: "long",
      day: "numeric",
      year: "numeric",
    }).format(d);
  }

  function dayKey(date = new Date()) {
    const { year, month, day } = partsInZone(date);
    return `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
  }

  function hashString(text) {
    let h = 2166136261;
    for (let i = 0; i < text.length; i += 1) {
      h ^= text.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return h >>> 0;
  }

  function pickOfTheDay(photos, date = new Date()) {
    if (!photos.length) return null;
    const dated = photos.filter((p) => !p.isPreview);
    const pool = dated.length ? dated : photos;
    return pool[hashString(dayKey(date)) % pool.length];
  }

  function realPhotos(photos) {
    return photos.filter((p) => !p.isPreview);
  }

  let allPhotos = [];
  let lightboxIndex = 0;

  function setHero(photo) {
    const img = $("hero-image");
    const name = $("hero-name");
    const sub = $("hero-sub");
    const kicker = $("hero-kicker");
    $("hero-date").textContent = formatLongDate();
    if (!photo) {
      name.textContent = "Baci";
      return;
    }
    img.src = photo.src;
    img.alt = photo.alt || "Baci";
    if (photo.width && photo.height) {
      img.width = photo.width;
      img.height = photo.height;
    }
    name.textContent = "Baci";
    const taken = formatPhotoDate(photo.capture_date);
    if (photo.isPreview) {
      kicker.textContent = "Baci";
      sub.textContent = "A good dog, and a great face to start the morning with.";
    } else {
      kicker.textContent = "Baci of the day";
      sub.textContent = taken
        ? `Taken ${taken}. Tomorrow, another photograph from the album.`
        : "A photograph from the album, new each morning.";
    }
  }

  function renderGallery(photos) {
    const grid = $("gallery-grid");
    const empty = $("gallery-empty");
    const note = $("gallery-note");
    const usable = realPhotos(photos);
    const show = usable.length ? usable : [];
    grid.innerHTML = "";
    if (!show.length) {
      empty.hidden = false;
      note.textContent = "The full album will appear here once the photographs have been added.";
      return;
    }
    empty.hidden = true;
    const n = show.length;
    note.textContent =
      n === 1
        ? "One photograph in the album so far."
        : `${n} photographs, shown oldest to newest when a date is known.`;
    show.forEach((photo, index) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "gallery-item";
      btn.setAttribute("aria-label", photo.alt || "Photograph of Baci");
      const img = document.createElement("img");
      img.src = photo.thumb || photo.src;
      img.alt = "";
      img.loading = "lazy";
      img.width = 480;
      img.height = 480;
      btn.append(img);
      btn.addEventListener("click", () => openLightbox(index));
      grid.append(btn);
    });
  }

  const MILESTONES = {
    2017: {
      label: "April 2017",
      text: "About 12 weeks old, Baci flew from Poland to Germany, stayed overnight in a crate at the airport, then flew on to JFK, where the Monroes picked her up.",
    },
    2026: {
      label: "June 2026",
      text: "She suddenly fell ill and into a coma. The team at Red Bank Veterinary Hospital, with Dr. Eric Glass, treated her, and she was released two days later. She is still on medication and monthly cytosar injections, and it is like nothing ever happened.",
    },
  };

  function renderTimeline(photos) {
    const section = $("years");
    const root = $("timeline");
    const dated = realPhotos(photos).filter((p) => p.capture_date);
    const byYear = new Map();
    dated.forEach((p) => {
      const year = String(p.capture_date).slice(0, 4);
      if (!byYear.has(year)) byYear.set(year, []);
      byYear.get(year).push(p);
    });
    Object.keys(MILESTONES).forEach((year) => {
      if (!byYear.has(year)) byYear.set(year, []);
    });
    if (!byYear.size) {
      section.hidden = true;
      return;
    }
    const years = [...byYear.keys()].sort();
    root.innerHTML = "";
    years.forEach((year) => {
      const block = document.createElement("div");
      block.className = "timeline-year";
      const heading = document.createElement("h3");
      heading.textContent = year;
      block.append(heading);
      const milestone = MILESTONES[year];
      if (milestone) {
        const note = document.createElement("aside");
        note.className = "timeline-milestone";
        const kicker = document.createElement("p");
        kicker.className = "eyebrow";
        kicker.textContent = milestone.label;
        const body = document.createElement("p");
        body.textContent = milestone.text;
        note.append(kicker, body);
        block.append(note);
      }
      const yearPhotos = byYear.get(year);
      if (yearPhotos.length) {
        const row = document.createElement("div");
        row.className = "timeline-row";
        yearPhotos.forEach((photo) => {
          const index = realPhotos(photos).indexOf(photo);
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "gallery-item";
          btn.setAttribute("aria-label", photo.alt || `Baci, ${year}`);
          const img = document.createElement("img");
          img.src = photo.thumb || photo.src;
          img.alt = "";
          img.loading = "lazy";
          btn.append(img);
          btn.addEventListener("click", () => openLightbox(Math.max(0, index)));
          row.append(btn);
        });
        block.append(row);
      }
      root.append(block);
    });
    section.hidden = false;
  }

  function galleryList() {
    return realPhotos(allPhotos);
  }

  function openLightbox(index) {
    const list = galleryList();
    if (!list.length) return;
    lightboxIndex = (index + list.length) % list.length;
    const photo = list[lightboxIndex];
    const img = $("lightbox-image");
    img.src = photo.src;
    img.alt = photo.alt || "Baci";
    $("lightbox-caption").textContent = formatPhotoDate(photo.capture_date) || "Baci";
    const box = $("lightbox");
    box.hidden = false;
    document.body.classList.add("lightbox-open");
    $("lightbox-close").focus();
  }

  function closeLightbox() {
    $("lightbox").hidden = true;
    document.body.classList.remove("lightbox-open");
  }

  function stepLightbox(delta) {
    openLightbox(lightboxIndex + delta);
  }

  function bindLightbox() {
    $("lightbox-close").addEventListener("click", closeLightbox);
    $("lightbox-prev").addEventListener("click", () => stepLightbox(-1));
    $("lightbox-next").addEventListener("click", () => stepLightbox(1));
    $("lightbox").addEventListener("click", (event) => {
      if (event.target.id === "lightbox") closeLightbox();
    });
    document.addEventListener("keydown", (event) => {
      if ($("lightbox").hidden) return;
      if (event.key === "Escape") closeLightbox();
      if (event.key === "ArrowLeft") stepLightbox(-1);
      if (event.key === "ArrowRight") stepLightbox(1);
    });
  }

  async function init() {
    $("hero-date").textContent = formatLongDate();
    bindLightbox();
    let payload = { photos: [] };
    try {
      const res = await fetch("data/photos.json", { cache: "no-cache" });
      if (res.ok) payload = await res.json();
    } catch {
      // Keep the HTML fallback hero if the manifest cannot be loaded.
    }
    allPhotos = Array.isArray(payload.photos) ? payload.photos : [];
    const today = pickOfTheDay(allPhotos);
    if (today) setHero(today);
    renderGallery(allPhotos);
    renderTimeline(allPhotos);
  }

  init();
})();
