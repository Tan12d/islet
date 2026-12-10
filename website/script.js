const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// Tab groups: each [data-tabs] switches the .shot images inside its stage and updates the note below it
document.querySelectorAll("[data-tabs]").forEach(group => {
  const stage = document.getElementById(group.dataset.tabs);
  const shots = [...stage.querySelectorAll(".shot")];
  const tabs = [...group.querySelectorAll(".tab")];
  const note = group.nextElementSibling;
  let auto = "auto" in group.dataset;
  const show = target => {
    shots.forEach(s => s.classList.toggle("is-on", s.dataset.state === target));
    tabs.forEach(t => { const on = t.dataset.target === target; t.classList.toggle("is-on", on); t.setAttribute("aria-selected", on); if (on) note.innerHTML = t.dataset.note; });
  };
  tabs.forEach(t => t.addEventListener("click", () => { auto = false; show(t.dataset.target); }));
  if (auto && !reduce) {
    let i = 0;
    setInterval(() => { if (auto && !document.hidden) { i = (i + 1) % tabs.length; show(tabs[i].dataset.target); } }, 3200);
  }
});

// Carousel: dots and arrows follow the scroll position
const track = document.querySelector(".track");
if (track) {
  const slides = [...track.children];
  const dots = document.querySelector(".dots");
  const prev = document.querySelector(".arrows .prev"), next = document.querySelector(".arrows .next");
  slides.forEach((s, n) => {
    const b = document.createElement("button");
    b.setAttribute("aria-label", `Slide ${n + 1}`);
    b.addEventListener("click", () => go(n));
    dots.append(b);
  });
  const step = () => slides[1].offsetLeft - slides[0].offsetLeft;
  const current = () => Math.round(track.scrollLeft / step());
  const go = n => track.scrollTo({ left: n * step(), behavior: reduce ? "auto" : "smooth" });
  const sync = () => {
    const c = current(), end = track.scrollLeft >= track.scrollWidth - track.clientWidth - 4;
    [...dots.children].forEach((d, n) => d.classList.toggle("is-on", end ? n === slides.length - 1 : n === c));
    prev.disabled = track.scrollLeft <= 4; next.disabled = end;
  };
  prev.addEventListener("click", () => go(Math.max(0, current() - 1)));
  next.addEventListener("click", () => go(Math.min(slides.length - 1, current() + 1)));
  track.addEventListener("scroll", () => requestAnimationFrame(sync), { passive: true });
  sync();
}

// Scroll reveals, once each
const io = new IntersectionObserver(entries => entries.forEach(e => {
  if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); }
}), { threshold: 0.12 });
document.querySelectorAll(".reveal").forEach(el => io.observe(el));

// Floating download bar: shown after the hero, hidden again at the final call to action
const bar = document.querySelector(".dock-bar");
const seen = { hero: true, final: false };
const barIo = new IntersectionObserver(entries => {
  entries.forEach(e => seen[e.target.id === "top" ? "hero" : "final"] = e.isIntersecting);
  bar.classList.toggle("is-on", !seen.hero && !seen.final);
});
barIo.observe(document.querySelector(".hero-actions").closest("section"));
barIo.observe(document.getElementById("get"));

// Current section in the nav
const links = [...document.querySelectorAll(".nav-links a")];
const spy = new IntersectionObserver(entries => entries.forEach(e => {
  if (e.isIntersecting) links.forEach(a => a.classList.toggle("is-current", a.getAttribute("href") === "#" + e.target.id));
}), { rootMargin: "-45% 0px -50% 0px" });
links.forEach(a => { const t = document.querySelector(a.getAttribute("href")); if (t) spy.observe(t); });

// Mobile menu: full height panel, links arrive one after another
const toggle = document.querySelector(".menu-toggle");
const menu = document.getElementById("mobile-menu");
function setMenu(open) {
  toggle.setAttribute("aria-expanded", open);
  toggle.setAttribute("aria-label", open ? "Close menu" : "Open menu");
  document.body.style.overflow = open ? "hidden" : "";
  if (open) {
    menu.hidden = false;
    [...menu.querySelectorAll("li")].forEach((li, n) => li.style.transitionDelay = Math.min(n * 60, 340) + "ms");
    requestAnimationFrame(() => menu.classList.add("is-open"));
  } else {
    menu.classList.remove("is-open");
    setTimeout(() => { if (!menu.classList.contains("is-open")) menu.hidden = true; }, 300);
  }
}
toggle.addEventListener("click", () => setMenu(toggle.getAttribute("aria-expanded") !== "true"));
menu.addEventListener("click", e => { if (e.target.closest("a")) setMenu(false); });
document.addEventListener("keydown", e => { if (e.key === "Escape" && !menu.hidden) setMenu(false); });
