#!/usr/bin/env node
/* Regenerate the README screenshots.

   Everything on the page is synthetic: the answer comes from a fake cached-answer
   route, the follow-up from a fake stream endpoint, and the favicons from a tiny
   SVG generator. The plugin's real card markup and browser code are used -- the
   same `cardHtml` helper the test suites build against -- so the screenshots
   cannot drift away from what ships. No SearXNG or LLM endpoint is contacted. */

import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import puppeteer from 'puppeteer';
import { cardHtml } from '../tests/parts.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const OUT_DIR = path.join(ROOT, 'docs');
const QUERY = 'capital of france';

const SOURCES = [
    {
        u: 'https://en.wikipedia.org/wiki/Paris',
        t: 'Paris - Wikipedia',
        s: 'Paris is the capital and largest city of France, with an estimated city population of 2.04 million.',
        f: '/favicon_proxy?authority=en.wikipedia.org&h=wikipedia',
    },
    {
        u: 'https://www.france.fr/en/paris',
        t: 'Paris | France.fr',
        s: 'The capital of France, Paris is known for its museums, monuments, café culture, and fashion.',
        f: '/favicon_proxy?authority=france.fr&h=france',
    },
    {
        u: 'https://www.britannica.com/place/Paris',
        t: 'Paris | Definition, Map, Population, Facts, & History | Britannica',
        s: 'Paris, city and capital of France, is located along the Seine River in the north-central part of the country.',
        f: '/favicon_proxy?authority=britannica.com&h=britannica',
    },
];
const URLS = SOURCES.map((s) => s.u);

const ORIGINAL_CONTEXT =
    'France is a country in Western Europe. Its capital is Paris, its largest city. ' +
    'Paris is located on the Seine and has been the seat of government since the 10th century.';

const INITIAL_ANSWER = `France's capital is **Paris**, the country's political, economic, and cultural centre on the Seine [1][2]. It has been the seat of government since the 10th century.

- Largest city: about 2.1 million residents
- Seat of government since the 10th century
- Home to the presidency and Parliament
- Earlier capitals: Tournai and Versailles
- Known for the Louvre and Notre-Dame
- A hub for art, fashion, and cuisine

Paris remains the symbolic and administrative heart of France, with most national institutions based in the city [1][3].`;

const FOLLOW_UP = 'What else is Paris known for?';
const FOLLOW_UP_REPLY = `Paris is also known for the **Louvre**, the **Musée d'Orsay**, and the Eiffel Tower, plus its café terraces, fashion houses, and historic districts such as Montmartre and Le Marais [1][2].`;

const DEVICES = {
    desktop: { width: 1280, height: 1000, deviceScaleFactor: 1.5 },
    mobile: { width: 390, height: 960, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
};

const SHOTS = [
    { file: 'desktop-collapsed.png', device: 'desktop', expanded: false },
    { file: 'desktop-expanded.png', device: 'desktop', expanded: true },
    { file: 'mobile-collapsed.png', device: 'mobile', expanded: false },
    { file: 'mobile-expanded.png', device: 'mobile', expanded: true },
];

/* ---- tiny inline icons ------------------------------------------------------- */

const icon = (body, extra = '') => `<svg viewBox="0 0 24 24" aria-hidden="true" ${extra}>${body}</svg>`;
const STROKE = 'fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"';
const CATEGORY_ICONS = {
    general: icon(`<circle cx="10.5" cy="10.5" r="6.5" ${STROKE}/><path d="m15.5 15.5 4.5 4.5" ${STROKE}/>`),
    images: icon(`<rect x="3" y="4" width="18" height="16" rx="2" ${STROKE}/><circle cx="8" cy="9" r="1.5" ${STROKE}/><path d="m4 17 5-5 3.5 3.5L16 12l4 4" ${STROKE}/>`),
    videos: icon(`<path d="M7 5v14l12-7Z" ${STROKE}/>`),
    news: icon(`<path d="M5 5h12a2 2 0 0 1 2 2v12H7a2 2 0 0 1-2-2Z" ${STROKE}/><path d="M5 9H3v8a2 2 0 0 0 2 2M8 8h8M8 12h8M8 16h5" ${STROKE}/>`),
    map: icon(`<path d="M12 21s7-5.5 7-11a7 7 0 1 0-14 0c0 5.5 7 11 7 11Z" ${STROKE}/><circle cx="12" cy="10" r="2.5" ${STROKE}/>`),
    music: icon(`<path d="M9 18V6l10-2v12M9 18a3 3 0 1 1-3-3 3 3 0 0 1 3 3ZM19 16V4M19 16a3 3 0 1 1-3-3 3 3 0 0 1 3 3Z" ${STROKE}/>`),
    it: icon(`<path d="m12 3 9 4.5-9 4.5-9-4.5L12 3ZM3 12l9 4.5 9-4.5M3 16.5 12 21l9-4.5" ${STROKE}/>`),
    science: icon(`<path d="M9 3h6M10 3v6l-5 9a2 2 0 0 0 1.8 3h10.4a2 2 0 0 0 1.8-3l-5-9V3M8 15h8" ${STROKE}/>`),
    files: icon(`<path d="M3 6a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" ${STROKE}/>`),
    social: icon(`<circle cx="9" cy="8" r="3" ${STROKE}/><path d="M3 20c0-3.2 2.7-5 6-5s6 1.8 6 5M16 10a3 3 0 1 0 0-6M16 15c2.7 0 5 1.4 5 4" ${STROKE}/>`),
};
const CATEGORIES = [
    ['general', 'General'], ['images', 'Images'], ['videos', 'Videos'],
    ['news', 'News'], ['map', 'Map'], ['music', 'Music'],
    ['it', 'IT'], ['science', 'Science'], ['files', 'Files'], ['social', 'Social Media'],
];

const LOGO_SVG = `<svg viewBox="0 0 92 92" aria-hidden="true"><circle cx="42" cy="42" r="27" fill="none" stroke="#3050ff" stroke-width="10"/><path d="M62 62 84 84" fill="none" stroke="#3050ff" stroke-width="10" stroke-linecap="round"/></svg>`;
const ABOUT_SVG = icon(`<circle cx="12" cy="12" r="9" ${STROKE}/><path d="M12 11v6M12 7.5v.5" ${STROKE}/>`);
const PREFERENCES_SVG = icon(`<path d="M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Z" ${STROKE}/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06-2.83 2.83-.06-.06A1.7 1.7 0 0 0 15 19.4a1.7 1.7 0 0 0-1 1.55V21h-4v-.09A1.7 1.7 0 0 0 9 19.35a1.7 1.7 0 0 0-1.87.34l-.06.06-2.83-2.83.06-.06A1.7 1.7 0 0 0 4.6 15a1.7 1.7 0 0 0-1.55-1H3V10h.09A1.7 1.7 0 0 0 4.65 9a1.7 1.7 0 0 0-.34-1.87l-.06-.06 2.83-2.83.06.06A1.7 1.7 0 0 0 9 4.6a1.7 1.7 0 0 0 1-1.55V3h4v.09A1.7 1.7 0 0 0 15 4.65a1.7 1.7 0 0 0 1.87-.34l.06-.06 2.83 2.83-.06.06A1.7 1.7 0 0 0 19.4 9a1.7 1.7 0 0 0 1.55 1H21v4h-.09A1.7 1.7 0 0 0 19.4 15Z" ${STROKE}/>`);
const CLEAR_SVG = icon(`<path d="m6 6 12 12M18 6 6 18" ${STROKE}/>`);
const SEARCH_SVG = icon(`<circle cx="10.5" cy="10.5" r="6.5" ${STROKE}/><path d="m15.5 15.5 4.5 4.5" ${STROKE}/>`);

const ORGANIC_RESULTS = [
    {
        url: 'https://en.wikipedia.org/wiki/Paris',
        display: 'https://en.wikipedia.org › wiki › Paris',
        title: 'Paris - Wikipedia',
        snippet: 'Paris is the <strong>capital</strong> and largest city <strong>of France</strong>, with an estimated city population of 2.04 million in an area of 105.4 km2 (40.7 sq mi).',
        engines: ['google cse', 'mwmbl', 'yahoo', 'bing'],
        favicon: 'W',
        color: '#222',
    },
    {
        url: 'https://en.wikipedia.org/wiki/List_of_capitals_of_France',
        display: 'https://en.wikipedia.org › wiki › List_of_capitals_of_France',
        title: 'List of capitals of France - Wikipedia',
        snippet: 'Learn about the historical and current <strong>capitals of France</strong>, from Tournai to Paris. See the chronology of changes, the reasons for relocations, and the provisional seats of the government.',
        engines: ['mwmbl', 'yahoo', 'bing'],
        favicon: 'W',
        color: '#222',
    },
    {
        url: 'https://www.britannica.com/place/Paris',
        display: 'https://www.britannica.com › place › Paris',
        title: 'Paris | Definition, Map, Population, Facts, & History | Britannica',
        snippet: '4 days ago · Paris, city and <strong>capital of France</strong>, located along the Seine River, in the north-central part of the country.',
        engines: ['yahoo', 'bing'],
        favicon: 'B',
        color: '#134f5c',
    },
    {
        url: 'https://www.france.fr/en/paris',
        display: 'https://www.france.fr › en › paris',
        title: 'Paris - France.fr',
        snippet: 'The <strong>capital of France</strong> is a city of art, fashion, gastronomy, and iconic monuments, from the Eiffel Tower to Montmartre.',
        engines: ['bing'],
        favicon: 'F',
        color: '#3050ff',
    },
];

const faviconLetter = (letter, color) => `<svg viewBox="0 0 20 20" aria-hidden="true"><rect x=".5" y=".5" width="19" height="19" rx="3" fill="#fff" stroke="#bbb"/><text x="10" y="14.5" text-anchor="middle" font-family="Georgia, serif" font-size="13" fill="${color}">${letter}</text></svg>`;

const organicHtml = (r) => `
<article class="result result-default category-general">
  <div class="result_inner">
    <a href="${r.url}" class="url_header" rel="noreferrer">
      <span class="favicon">${faviconLetter(r.favicon, r.color)}</span>
      <span class="url">${r.display}</span>
    </a>
    <h3><a href="${r.url}">${r.title}</a></h3>
    <p class="content">${r.snippet}</p>
    <div class="engines">${r.engines.map((e) => `<span>${e}</span>`).join('')}<span class="sep">⋮</span><span class="cached">cached</span></div>
    <div class="break"></div>
  </div>
</article>`;

const pageHtml = (card) => `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${QUERY} - SearXNG</title>
<style>
:root {
  --color-base-font: #444;
  --color-base-font-rgb: 68, 68, 68;
  --color-base-background: #fff;
  --color-base-background-mobile: #f2f5f8;
  --color-url-font: #334999;
  --color-header-background: #fdfbff;
  --color-header-border: #ddd;
  --color-sidebar-border: #ddd;
  --color-sidebar-font: #222;
  --color-result-border: #ddd;
  --color-result-link-font: #000bbb;
  --color-answer-background: #fff;
  --color-answer-font: #444;
  --color-search-background: #fff;
  --color-search-font: #444;
  --color-search-shadow: 0 2px 6px rgba(0, 0, 0, .12);
  --color-btn-background: #3050ff;
  --color-btn-font: #fff;
  --color-categories-item-selected-font: #3050ff;
  --color-categories-item-border-selected: #3050ff;
}
* { box-sizing: border-box; }
html {
  margin: 0; padding: 0; color: var(--color-base-font);
  background-color: var(--color-base-background);
  font-family: sans-serif; font-size: .9em; line-height: 1.15;
  scrollbar-width: none;
}
html::-webkit-scrollbar { display: none; }
body { margin: 0; }
button, input, select, textarea { font-family: inherit; }
#main_results { min-height: 100vh; }
#links_on_top {
  position: absolute; top: 2.7rem; right: 1rem; z-index: 20;
  display: flex; align-items: center; text-align: right; font-size: 1em;
}
#links_on_top a {
  display: flex; align-items: center; margin-left: 1em;
  color: var(--color-search-font); text-decoration: none;
}
#links_on_top svg { width: 1.2em; height: 1.2em; margin-right: .125em; }
#search_header {
  display: grid;
  grid-template-columns: 3rem 1fr;
  grid-template-areas: "logo search" "spacer categories";
  gap: 1rem 1.2rem;
  padding: 1.5em 2em 0 7rem;
  background: var(--color-header-background);
  border-bottom: 1px solid var(--color-header-border);
}
#search_logo {
  grid-area: logo; display: flex; justify-content: center; align-items: center;
  padding: .5rem 10px 0;
}
#search_logo svg { width: 30px; height: 30px; margin: .5rem 0 auto; }
#search_view { grid-area: search; padding: .5rem 2.8rem 0 0; }
.search_box {
  display: flex; align-items: center; width: 100%; max-width: 44rem;
  border-radius: .8rem; background: var(--color-search-background);
  box-shadow: var(--color-search-shadow); white-space: nowrap;
}
#q {
  flex: 1; min-width: 0; width: 100%; height: 3.1rem;
  border: 0; outline: none; margin: 0; padding: .8rem 0 .8rem 1rem;
  border-radius: .8rem 0 0 .8rem; background: transparent;
  color: var(--color-search-font); font-size: 1.1rem;
}
#clear_search, #send_search {
  display: flex; align-items: center; justify-content: center;
  border: 0; outline: none; margin: 0; padding: .8rem .2rem;
  background: transparent; color: var(--color-search-font); cursor: default;
}
#clear_search { width: 1.8rem; }
#send_search { padding: .8rem; border-radius: 0 .8rem .8rem 0; }
#clear_search svg, #send_search svg { width: 1.4rem; height: 1.4rem; }
#categories { grid-area: categories; font-size: 90%; width: 100%; overflow: hidden; }
#categories_container { display: flex; width: max-content; }
button.category_button {
  display: inline-flex; align-items: center; background: transparent;
  color: var(--color-base-font); cursor: default; text-transform: capitalize;
  border: none; border-bottom: 2px solid transparent; border-radius: 0;
  padding: .2rem 0; margin: 0 1rem 0 0; font-size: .9em;
}
button.category_button svg { width: 1.15em; height: 1.15em; margin-right: .4rem; flex: 0 0 auto; }
button.category_button.selected { color: var(--color-categories-item-selected-font); border-bottom-color: var(--color-categories-item-border-selected); }
button.category_button.selected svg { color: var(--color-categories-item-selected-font); }
.search_filters {
  display: flex; margin: .6rem 0 0 10.6rem;
  overflow-x: auto; overscroll-behavior-inline: contain; scrollbar-width: none;
}
.search_filters::-webkit-scrollbar { display: none; }
.search_filters select {
  height: 2.4rem; margin: 0 1rem 0 0; padding: .2rem 2.6rem .2rem .6rem;
  color: var(--color-search-font); background-color: transparent;
  border: 0; outline: none; appearance: none; -webkit-appearance: none;
  font-size: .9rem; cursor: default;
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 512 512'%3E%3Cpolygon points='128,192 256,320 384,192' fill='%23444'/%3E%3C/svg%3E");
  background-repeat: no-repeat; background-position: right .5rem center; background-size: 1.4rem;
}
#results {
  display: grid;
  grid-template-areas: "answers sidebar" "urls sidebar";
  grid-template-columns: 45rem 25rem;
  gap: 0 5rem;
  margin: 1rem 2rem 0 10rem;
}
#answers {
  grid-area: answers; background: var(--color-answer-background);
  color: var(--color-answer-font); border-radius: 10px;
  margin: 0 0 1rem; padding: 1rem;
}
#answers h4 { display: none; }
#answers span { overflow-wrap: anywhere; }
#answers .answer { display: flex; flex-direction: column; }
#sidebar { grid-area: sidebar; color: var(--color-sidebar-font); overflow-wrap: break-word; padding-top: 1rem; }
.sidebar-collapsible { border-top: 1px solid var(--color-sidebar-border); padding-bottom: .5em; }
.sidebar-collapsible summary { cursor: pointer; padding: 1rem 0; font-size: 1rem; color: var(--color-sidebar-font); }
.sidebar-collapsible summary::marker { color: #444; }
#urls { grid-area: urls; padding: 0; }
.result {
  box-sizing: border-box; width: 100%; margin: .125rem 0; padding: 1rem;
  border-left: .2rem solid transparent;
}
.result .result_inner { display: block; }
.result .url_header { display: flex; align-items: center; gap: .5rem; color: #4d5156; text-decoration: none; font-size: .86rem; }
.result .favicon { width: 20px; height: 20px; flex: 0 0 auto; display: inline-flex; }
.result .favicon svg { width: 20px; height: 20px; }
.result .url { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.result h3 { margin: .4rem 0; padding: 0; font-size: 1.2rem; font-weight: 400; overflow-wrap: break-word; }
.result h3 a { color: var(--color-result-link-font); font-size: 1.1em; font-weight: 400; text-decoration: none; }
.result .content { margin: 0; padding: 0; max-width: 54em; font-size: .9em; line-height: 1.24; color: #4d5156; overflow-wrap: break-word; }
.result .content strong { font-weight: 700; color: #202124; }
.result .engines { display: flex; justify-content: flex-end; flex-wrap: wrap; gap: .35rem; padding: 3px 0 0; font-size: .78rem; color: #6b7280; }
.result .engines .cached { color: #3050ff; }
#sidebar-end-collapsible { border-bottom: 1px solid var(--color-sidebar-border); width: 100%; }
@media (max-width: 768px) {
  html { background-color: var(--color-base-background-mobile); }
  #search_header {
    grid-template-columns: 3rem 1fr;
    grid-template-areas: "logo search" "categories categories";
    gap: 0; width: 100%; margin: 0; padding: .1rem 0 0;
  }
  #search_logo { padding: .5rem 10px 0; }
  #search_view { padding: .5rem 2.8rem 0 0; }
  #links_on_top { top: 1.4rem; right: 10px; }
  #links_on_top .link_on_top_about { display: none; }
  #links_on_top span { display: none; }
  #links_on_top a { margin-left: .2rem; }
  #categories { font-size: 90%; overflow-x: auto; scrollbar-width: none; }
  #categories::-webkit-scrollbar { display: none; }
  button.category_button { margin: 0; padding: 1rem; font-size: .9em; border-radius: 0; }
  .search_filters { margin: 0 10px; padding: .5rem 0; }
  .search_filters select { margin-right: 1rem; }
  #results {
    grid-template-areas: "answers" "sidebar" "urls";
    grid-template-columns: 100%;
    gap: 0; margin: 0 auto;
  }
  #answers { margin: 0 0 1rem; padding: 1rem; border-radius: 0; }
  #sidebar { margin: 0 .5rem .125rem; padding: 0; }
  #urls { padding: 0; }
  .result {
    width: 96%; margin: 1rem 2%; padding: 1rem;
    background: #fff; border: 1px solid #fff; border-left: .2rem solid #fff;
    border-radius: 10px;
  }
}
</style>
</head>
<body class="results_endpoint">
<main id="main_results">
  <nav id="links_on_top">
    <a href="/info/en/about" class="link_on_top_about">${ABOUT_SVG}<span>About</span></a>
    <a href="/preferences" class="link_on_top_preferences">${PREFERENCES_SVG}<span>Preferences</span></a>
  </nav>
  <form id="search" method="GET" action="/search" role="search">
    <div id="search_header">
      <a id="search_logo" href="/" title="Display the front page"><span hidden>SearXNG</span>${LOGO_SVG}</a>
      <div id="search_view">
        <div class="search_box">
          <input id="q" name="q" type="text" placeholder="Search for..." value="${QUERY}" autocomplete="off" spellcheck="false" autocapitalize="none" autocorrect="off" dir="auto">
          <button id="clear_search" type="reset" aria-label="clear">${CLEAR_SVG}</button>
          <button id="send_search" type="submit" name="category_general" aria-label="search">${SEARCH_SVG}</button>
        </div>
      </div>
      <div id="categories" class="search_categories">
        <div id="categories_container">
          ${CATEGORIES.map(([key, label]) => `<button type="submit" name="category_${key}" class="category category_button${key === 'general' ? ' selected' : ''}">${CATEGORY_ICONS[key]}<span class="category_name">${label}</span></button>`).join('\n          ')}
        </div>
      </div>
    </div>
    <div class="search_filters">
      <select aria-label="Search language"><option selected>Auto-detect (en-US)</option><option>Default language [all]</option></select>
      <select aria-label="Time range"><option selected>Anytime</option><option>Last day</option><option>Last week</option><option>Last month</option><option>Last year</option></select>
      <select aria-label="SafeSearch"><option selected>SafeSearch: None</option><option>SafeSearch: Moderate</option><option>SafeSearch: Strict</option></select>
    </div>
  </form>
  <div id="results" class="only_template_default">
    <div id="answers" role="complementary" aria-labelledby="answers-title">
      <h4 class="title" id="answers-title">Answers : </h4>
      <div class="answer"><span>
        ${card}
      </span></div>
    </div>
    <div id="sidebar">
      <div id="suggestions" role="complementary" aria-labelledby="suggestions-title">
        <details class="sidebar-collapsible"><summary class="title" id="suggestions-title">Suggestions</summary></details>
      </div>
      <div class="response-time" role="complementary">
        <details class="sidebar-collapsible"><summary class="title">Response time: 0.7 seconds</summary></details>
      </div>
      <div id="apis" role="complementary" aria-labelledby="apis-title">
        <details class="sidebar-collapsible"><summary class="title" id="apis-title">Download results</summary></details>
      </div>
      <div id="sidebar-end-collapsible"></div>
    </div>
    <div id="urls" role="main">
      ${ORGANIC_RESULTS.map(organicHtml).join('\n')}
    </div>
  </div>
</main>
</body>
</html>`;

/* ---- local fake endpoints ---------------------------------------------------- */

const CARD = cardHtml({
    collapsed: true,
    context: ORIGINAL_CONTEXT,
    q: QUERY,
    tk: 'screenshot-token',
    root: '',
    urls: URLS,
    sources: SOURCES,
});

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const requestBody = (req) => new Promise((resolve) => {
    let body = '';
    req.on('data', (c) => { body += c; });
    req.on('end', () => resolve(body));
});

const faviconSvg = (authority) => {
    const letter = (authority.split('.').filter(Boolean).slice(-2, -1)[0] || authority || '?').slice(0, 1).toUpperCase();
    const colors = { 'wikipedia': '#222', 'france': '#3050ff', 'britannica': '#134f5c' };
    const color = colors[letter.toLowerCase() === 'w' ? 'wikipedia' : letter.toLowerCase() === 'f' ? 'france' : 'britannica'];
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><rect x=".5" y=".5" width="19" height="19" rx="3" fill="#fff" stroke="#bbb"/><text x="10" y="14.5" text-anchor="middle" font-family="Georgia, serif" font-size="13" fill="${color}">${letter}</text></svg>`;
};

const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, `http://${req.headers.host || '127.0.0.1'}`);
    if (url.pathname === '/') {
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
        res.end(pageHtml(CARD));
        return;
    }
    if (url.pathname === '/super-ai-overview/cached-answer') {
        res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
        res.end(JSON.stringify({ answer: INITIAL_ANSWER }));
        return;
    }
    if (url.pathname === '/super-ai-overview/auxiliary-search') {
        await requestBody(req);
        res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
        res.end('{}');
        return;
    }
    if (url.pathname === '/super-ai-overview/stream') {
        await requestBody(req);
        res.writeHead(200, { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no' });
        const words = FOLLOW_UP_REPLY.split(/(\s+)/);
        for (let i = 0; i < words.length; i += 4) {
            res.write(words.slice(i, i + 4).join(''));
            await sleep(6);
        }
        res.end();
        return;
    }
    if (url.pathname === '/favicon_proxy' || url.pathname === '/favicon.ico') {
        const authority = url.searchParams.get('authority') || 'example.com';
        res.writeHead(200, { 'Content-Type': 'image/svg+xml; charset=utf-8', 'Cache-Control': 'max-age=86400' });
        res.end(faviconSvg(authority));
        return;
    }
    res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('not found');
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const { port } = server.address();
const origin = `http://127.0.0.1:${port}`;

fs.mkdirSync(OUT_DIR, { recursive: true });
const browser = await puppeteer.launch({ headless: true });

const waitForCard = (page, expanded) => page.waitForFunction((expanded) => {
    const box = document.getElementById('sxng-stream-box');
    const wrap = document.getElementById('sxng-answer-wrap');
    const footer = document.getElementById('sxng-footer');
    const data = document.getElementById('sxng-stream-data');
    if (!box || !wrap || !footer || !data) return false;
    if (box.style.display === 'none' || !data.textContent.includes('administrative heart')) return false;
    if (expanded) {
        return !wrap.classList.contains('sxng-collapsed')
            && footer.style.display === 'flex'
            && !data.classList.contains('sxng-busy')
            && document.querySelectorAll('.sxng-user-msg-row').length === 1
            && data.textContent.includes('Montmartre and Le Marais');
    }
    return wrap.classList.contains('sxng-collapsed')
        && wrap.classList.contains('sxng-is-overflowing')
        && getComputedStyle(document.querySelector('.sxng-show-more-wrap')).display === 'flex'
        && footer.style.display === 'flex';
}, { timeout: 15000 }, expanded);

try {
    for (const shot of SHOTS) {
        const page = await browser.newPage();
        await page.setViewport(DEVICES[shot.device]);
        await page.emulateMediaFeatures([{ name: 'prefers-reduced-motion', value: 'reduce' }]);
        const errors = [];
        page.on('pageerror', (err) => errors.push(err.stack || err.message));
        // Chrome reports a streaming fetch consumed through ReadableStream as
        // ERR_ABORTED even after the body was read to completion; the card has no
        // other way to stream. Ignore that one expected failure.
        page.on('requestfailed', (req) => {
            const failure = req.failure()?.errorText || 'unknown';
            if (req.url().endsWith('/super-ai-overview/stream') && failure === 'net::ERR_ABORTED') return;
            errors.push(`request failed: ${req.url()} (${failure})`);
        });
        await page.goto(origin + '/', { waitUntil: 'domcontentloaded' });
        await page.addStyleTag({ content: '*, *::before, *::after { animation: none !important; transition: none !important; caret-color: transparent !important; }' });

        // Wait until the cached answer has rendered and the initial collapse state
        // is settled (footer revealed, overflow measured).
        await page.waitForFunction(() => {
            const box = document.getElementById('sxng-stream-box');
            const data = document.getElementById('sxng-stream-data');
            return box && box.style.display !== 'none' && data
                && data.textContent.includes('administrative heart')
                && document.getElementById('sxng-footer').style.display === 'flex';
        }, { timeout: 10000 });

        if (shot.expanded) {
            await page.evaluate(() => {
                const btn = document.querySelector('.sxng-show-more-btn');
                if (!btn) throw new Error('show-more button missing');
                btn.click();
            });
            await page.waitForFunction(() => !document.getElementById('sxng-answer-wrap').classList.contains('sxng-collapsed'));

            await page.type('#sxng-action-input', FOLLOW_UP);
            await page.click('#btn-action');
            await waitForCard(page, true);
        } else {
            await waitForCard(page, false);
        }

        const viewport = DEVICES[shot.device];
        const state = await page.evaluate(() => {
            const wrap = document.getElementById('sxng-answer-wrap');
            const showMore = document.querySelector('.sxng-show-more-wrap');
            const btn = document.querySelector('.sxng-show-more-btn');
            const footer = document.getElementById('sxng-footer');
            return {
                width: document.documentElement.scrollWidth,
                height: document.documentElement.scrollHeight,
                bubble: document.querySelectorAll('.sxng-user-msg-row').length,
                collapsed: wrap.classList.contains('sxng-collapsed'),
                overflowing: wrap.classList.contains('sxng-is-overflowing'),
                showMoreDisplay: getComputedStyle(showMore).display,
                showMoreTop: Math.round(btn.getBoundingClientRect().top + window.scrollY),
                showMoreBottom: Math.round(btn.getBoundingClientRect().bottom + window.scrollY),
                footerBottom: Math.round(footer.getBoundingClientRect().bottom + window.scrollY),
            };
        });
        if (state.width > viewport.width) throw new Error(`${shot.file}: horizontal overflow (${state.width} > ${viewport.width})`);
        if (shot.expanded) {
            if (state.collapsed || state.bubble !== 1) throw new Error(`${shot.file}: expected expanded thread with one user bubble`);
            if (state.footerBottom > viewport.height) throw new Error(`${shot.file}: composer is clipped by the viewport (${state.footerBottom} > ${viewport.height})`);
        } else {
            if (!state.collapsed || !state.overflowing) throw new Error(`${shot.file}: expected a collapsed overflowing answer`);
            if (state.showMoreDisplay !== 'flex') throw new Error(`${shot.file}: Show more row is not visible`);
            if (state.showMoreTop < 0 || state.showMoreBottom > viewport.height) throw new Error(`${shot.file}: Show more button is outside the viewport`);
        }
        if (errors.length) throw new Error(`${shot.file}: page errors: ${errors.join(' | ')}`);

        await page.evaluate(async () => {
            await document.fonts.ready;
            await Promise.all(Array.from(document.images, (img) => (
                img.complete ? Promise.resolve() : new Promise((resolve) => {
                    img.addEventListener('load', resolve, { once: true });
                    img.addEventListener('error', resolve, { once: true });
                })
            )));
            await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        });

        const out = path.join(OUT_DIR, shot.file);
        await page.screenshot({ path: out, type: 'png' });
        console.log(`${shot.file}: ${viewport.width}x${viewport.height} CSS at ${viewport.deviceScaleFactor}x, bubbles=${state.bubble}, collapsed=${state.collapsed}, composerBottom=${state.footerBottom}`);
        await page.close();
    }
} finally {
    await browser.close();
    server.close();
}
