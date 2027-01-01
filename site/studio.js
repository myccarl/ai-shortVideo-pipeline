// The language choice is shared with the live demo, which lives on the same site.
const KEY = "ui_locale";
const known = (v) => (v === "zh" || v === "en" || v === "ru" ? v : null);
let saved = null;
try { saved = known(localStorage.getItem(KEY)); } catch { /* private browsing */ }
const asked = known(new URLSearchParams(location.search).get("lang"));
const lang = asked || saved || known(navigator.language.split("-")[0].toLowerCase()) || "en";
const ru = lang === "ru";
const zh = lang === "zh";
const keep = (v) => { try { localStorage.setItem(KEY, v); } catch { /* applies to this visit only */ } };
if (asked) keep(asked);

if (!zh) {
  document.documentElement.lang = lang;
  document.title = ru ? "myAiVideos · ИИ-видеостудия с открытым кодом" : "myAiVideos · Open-source AI video studio";
  document.querySelector('meta[name="description"]').content = ru
    ? "Оживите фото с помощью 24 эффектов или создайте фильм на холсте. Используйте своих героев, переснимайте отдельные кадры и создавайте рекламу товаров."
    : "Animate a photo with 24 effect templates or direct an entire film on the canvas. Reuse characters, reshoot individual shots and create product videos.";
  for (const el of document.querySelectorAll("[data-en]")) el.innerHTML = el.dataset[lang];
  // The walkthrough and chapter links share the English recording outside Chinese.
  for (const attr of ["href", "src", "alt"]) {
    for (const el of document.querySelectorAll(`[data-en-${attr}]`)) {
      el.setAttribute(attr, el.getAttribute(`data-${lang}-${attr}`) || el.getAttribute(`data-en-${attr}`));
    }
  }
  document.querySelector(".product video").setAttribute("aria-label", ru ? "Карточка с ценой" : "Closing price card");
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

// Keep direct MP4 links usable without JS. Download only the selected cut on play.
function inlineVideo(cover, label) {
  const player = document.createElement("video");
  Object.assign(player, { controls: true, playsInline: true, src: cover.href, poster: cover.querySelector("img").src });
  player.setAttribute("aria-label", label);
  cover.replaceWith(player);
  return player;
}

const promo = document.querySelector(".promo .tour-cover");
promo.addEventListener("click", event => {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
  event.preventDefault();
  const player = inlineVideo(promo, document.querySelector(".promo figcaption span").textContent);
  player.focus({ preventScroll: true });
  player.play().catch(() => {}); // Keep native controls if playback is blocked.
});

// Keep the English YouTube links and the no-script MP4 links usable as-is.
// For Chinese, load the file only on demand and reuse one player for every seek.
if (zh) {
  const cover = document.querySelector(".tour .tour-cover");
  const chapters = [...document.querySelectorAll(".chapters a")];
  const at = link => Number(link.hash.slice("#t=".length));
  let player;
  for (const link of [cover, ...chapters]) {
    link.addEventListener("click", event => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
      event.preventDefault();
      if (!player) {
        player = inlineVideo(cover, "华美小酒馆工作台实录");
        player.addEventListener("timeupdate", () => {
          const current = chapters.filter(a => at(a) <= player.currentTime).pop();
          for (const a of chapters) {
            if (a === current) a.setAttribute("aria-current", "time");
            else a.removeAttribute("aria-current");
          }
        });
      }
      if (link !== cover) player.currentTime = at(link);
      if (link === cover || event.detail === 0) player.focus({ preventScroll: true });
      player.play().catch(() => {}); // Native play controls remain available.
      const bounds = player.getBoundingClientRect();
      if (bounds.top < 66 || bounds.bottom > innerHeight) player.scrollIntoView({ block: "center" });
    });
  }
}

// Like the workbench film curtain, reveal colour on hover. Fetch only hovered clips.
if (matchMedia("(hover: hover) and (prefers-reduced-motion: no-preference)").matches) {
  for (const strip of document.querySelectorAll(".curtain span")) {
    const clip = strip.querySelector("video");
    strip.onmouseenter = () => clip.play().catch(() => {});
    strip.onmouseleave = () => clip.pause();
  }
}

// The same template IDs are used for the video, its poster and the demo link.
const featured = [
  ["orbit", "环绕主角", "Orbit", "Облёт"],
  ["neon", "霓虹夜色", "Neon night", "Неоновая ночь"],
  ["burn", "燃烧转场", "Burn through", "Прожиг", true],
  ["light_sweep", "流光扫过", "Light sweep", "Блик"],
  ["dolly_zoom", "希区柯克变焦", "Dolly zoom", "Транстрав"],
  ["first_snow", "初雪", "First snow", "Первый снег"],
  ["whip_pan", "甩镜切换", "Whip pan", "Резкая панорама", true],
  ["splash", "水花飞溅", "Splash", "Брызги"],
];
const motion = matchMedia("(prefers-reduced-motion: reduce)");
let paused = motion.matches;
const visible = new Set();
const motionButton = document.querySelector(".motion");
const pauseLabel = motionButton.textContent;
const playLabel = ru ? "Воспроизвести" : zh ? "播放预览" : "Play previews";

function syncPreviews() {
  motionButton.textContent = paused ? playLabel : pauseLabel;
  motionButton.classList.toggle("paused", paused);
  for (const video of visible) {
    if (paused || document.hidden) video.pause();
    else video.play().catch(() => {}); // Keep the poster if autoplay is blocked.
  }
}
motionButton.onclick = () => {
  paused = !paused;
  syncPreviews();
};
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
for (const [id, zhName, enName, ruName, two] of featured) {
  const card = document.createElement("a");
  card.href = "demo/#/effects?use=" + id;
  const name = document.createElement("strong");
  name.textContent = zh ? zhName : ru ? ruName : enName;
  card.append(preview(id), name);
  if (two) {
    const badge = document.createElement("small");
    badge.textContent = ru ? "2 фото" : !zh ? "2 photos" : "双图";
    card.append(badge);
  }
  document.getElementById("gallery").append(card);
}

// Finished films have sound and native playback controls. Never autoplay these.
const wall = document.getElementById("wall");
fetch("media/showcase.json?v=3").then(r => r.json()).then(items => {
  for (const it of items) {
    const tile = document.createElement("figure");
    const video = document.createElement("video");
    Object.assign(video, { src: it.src, poster: it.poster, controls: true, playsInline: true, preload: "none" });
    const cap = document.createElement("figcaption");
    const tag = document.createElement("small");
    tag.textContent = zh ? it.tag : it["tag_" + lang];
    const title = zh ? it.title : it["title_" + lang];
    cap.append(tag, title);
    video.setAttribute("aria-label", title);
    tile.append(video, cap);
    wall.append(tile);
  }
}).catch(() => {
  wall.textContent = ru ? "Примеры фильмов временно недоступны." : !zh ? "Film samples are temporarily unavailable." : "成片样例暂时无法加载。";
});
