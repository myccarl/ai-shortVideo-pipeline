// The language choice is shared with the live demo, which lives on the same site.
const KEY = "ui_locale";
const known = (v) => (v === "zh" || v === "en" ? v : null);
let saved = null;
try { saved = known(localStorage.getItem(KEY)); } catch { /* private browsing */ }
const asked = known(new URLSearchParams(location.search).get("lang"));
const lang = asked || saved || (/^zh/i.test(navigator.language) ? "zh" : "en");
const en = lang === "en";
const keep = (v) => { try { localStorage.setItem(KEY, v); } catch { /* applies to this visit only */ } };
if (asked) keep(asked);

if (en) {
  document.documentElement.lang = "en";
  document.title = "myAiVideos · Open-source AI video studio";
  document.querySelector('meta[name="description"]').content = "Animate a photo with 24 effect templates or direct an entire film on the canvas. Reuse characters, reshoot individual shots and create product videos.";
  for (const el of document.querySelectorAll("[data-en]")) el.innerHTML = el.dataset.en;
  for (const el of document.querySelectorAll("[data-en-href]")) el.href = el.dataset.enHref;
  for (const el of document.querySelectorAll("[data-en-src]")) { el.src = el.dataset.enSrc; el.alt = el.dataset.enAlt; }
  document.querySelector(".product video").setAttribute("aria-label", "Closing price card");
}
for (const b of document.querySelectorAll("[data-lang]")) {
  b.setAttribute("aria-pressed", String(b.dataset.lang === lang));
  b.onclick = () => {
    keep(b.dataset.lang);
    const url = new URL(location.href);
    url.searchParams.set("lang", b.dataset.lang);
    location.replace(url);
  };
}

// Keep the English YouTube links and the no-script MP4 links usable as-is.
// For Chinese, load the file only on demand and reuse one player for every seek.
if (!en) {
  const cover = document.querySelector(".tour-cover");
  const chapters = [...document.querySelectorAll(".chapters a")];
  const at = link => Number(link.hash.slice("#t=".length));
  let player;
  for (const link of [cover, ...chapters]) {
    link.addEventListener("click", event => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
      event.preventDefault();
      if (!player) {
        player = document.createElement("video");
        Object.assign(player, { controls: true, playsInline: true, src: cover.href, poster: cover.querySelector("img").src });
        player.setAttribute("aria-label", "华美小酒馆工作台实录");
        player.addEventListener("timeupdate", () => {
          const current = chapters.filter(a => at(a) <= player.currentTime).pop();
          for (const a of chapters) {
            if (a === current) a.setAttribute("aria-current", "time");
            else a.removeAttribute("aria-current");
          }
        });
        cover.replaceWith(player);
      }
      if (link !== cover) player.currentTime = at(link);
      if (link === cover || event.detail === 0) player.focus({ preventScroll: true });
      player.play().catch(() => {}); // Native play controls remain available.
      const bounds = player.getBoundingClientRect();
      if (bounds.top < 66 || bounds.bottom > innerHeight) player.scrollIntoView({ block: "center" });
    });
  }
}

// The same template IDs are used for the video, its poster and the demo link.
const featured = [
  ["orbit", "环绕主角", "Orbit"],
  ["neon", "霓虹夜色", "Neon night"],
  ["burn", "燃烧转场", "Burn through", true],
  ["light_sweep", "流光扫过", "Light sweep"],
  ["dolly_zoom", "希区柯克变焦", "Dolly zoom"],
  ["first_snow", "初雪", "First snow"],
  ["whip_pan", "甩镜切换", "Whip pan", true],
  ["splash", "水花飞溅", "Splash"],
];
const motion = matchMedia("(prefers-reduced-motion: reduce)");
let paused = motion.matches;
const visible = new Set();
const motionButtons = document.querySelectorAll(".motion");

function syncPreviews() {
  for (const button of motionButtons) {
    button.textContent = paused ? (en ? "Play previews" : "播放预览") : (en ? "Pause previews" : "暂停预览");
    button.classList.toggle("paused", paused);
  }
  for (const video of visible) {
    if (paused || document.hidden) video.pause();
    else video.play().catch(() => {}); // Keep the poster if autoplay is blocked.
  }
}
for (const button of motionButtons) {
  button.onclick = () => {
    paused = !paused;
    syncPreviews();
  };
}
motion.addEventListener("change", () => {
  paused = motion.matches;
  syncPreviews();
});
document.addEventListener("visibilitychange", syncPreviews);
syncPreviews();

const watch = new IntersectionObserver(entries => {
  for (const entry of entries) {
    if (entry.intersectionRatio >= 0.15) visible.add(entry.target);
    else {
      visible.delete(entry.target);
      entry.target.pause();
    }
  }
  syncPreviews();
}, { threshold: 0.15 });

function preview(id) {
  const v = document.createElement("video");
  const base = "media/effects/" + id;
  Object.assign(v, { src: base + ".mp4", poster: base + ".webp", muted: true, loop: true, playsInline: true, preload: "none" });
  v.setAttribute("aria-hidden", "true");
  watch.observe(v);
  return v;
}
for (const id of ["splash", "neon", "golden_hour"]) {
  const panel = document.createElement("span");
  panel.append(preview(id));
  document.getElementById("reel").append(panel);
}
for (const [id, zhName, enName, two] of featured) {
  const card = document.createElement("a");
  card.href = "demo/#/effects?use=" + id;
  const name = document.createElement("strong");
  name.textContent = en ? enName : zhName;
  card.append(preview(id), name);
  if (two) {
    const badge = document.createElement("small");
    badge.textContent = en ? "2 photos" : "双图";
    card.append(badge);
  }
  document.getElementById("gallery").append(card);
}

// Finished films have sound and native playback controls. Never autoplay these.
const wall = document.getElementById("wall");
fetch("media/showcase.json").then(r => r.json()).then(items => {
  for (const it of items) {
    const tile = document.createElement("figure");
    const video = document.createElement("video");
    Object.assign(video, { src: it.src, poster: it.poster, controls: true, playsInline: true, preload: "none" });
    const cap = document.createElement("figcaption");
    const tag = document.createElement("small");
    tag.textContent = en ? it.tag_en : it.tag;
    const title = en ? it.title_en : it.title;
    cap.append(tag, title);
    video.setAttribute("aria-label", title);
    tile.append(video, cap);
    wall.append(tile);
  }
}).catch(() => {
  wall.textContent = en ? "Film samples are temporarily unavailable." : "成片样例暂时无法加载。";
});
