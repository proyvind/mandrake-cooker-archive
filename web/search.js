"use strict";
const input = document.querySelector("#q");
const form = document.querySelector("form");
const results = document.querySelector("#results");
const statusLine = document.querySelector("#status");
const more = document.querySelector("#more");
let hits = [], position = 0, generation = 0;
const cache = new Map();
function bucket(word) {
  let h = 2166136261;
  for (const byte of new TextEncoder().encode(word)) h = Math.imul(h ^ byte, 16777619) >>> 0;
  return h % 512;
}
async function readIndex(name) {
  if (!cache.has(name)) {
    const pending = (async () => {
      const response = await fetch("idx/" + name + ".json.gz");
      if (!response.ok) throw new Error("Missing index");
      const data = new Uint8Array(await response.arrayBuffer());
      if (data[0] !== 31 || data[1] !== 139) return JSON.parse(new TextDecoder().decode(data));
      const stream = new Blob([data]).stream().pipeThrough(new DecompressionStream("gzip"));
      return new Response(stream).json();
    })().catch(err => { cache.delete(name); throw err; });
    if (cache.size > 100) cache.delete(cache.keys().next().value);
    cache.set(name, pending);
  }
  return cache.get(name);
}
function decodePostings(encoded) {
  const bytes = atob(encoded), ids = [];
  let current = 0, delta = 0, factor = 1;
  for (let i = 0; i < bytes.length; i++) {
    const byte = bytes.charCodeAt(i);
    delta += (byte & 127) * factor;
    if (byte < 128) {
      current += delta; ids.push(current); delta = 0; factor = 1;
    } else factor *= 128;
  }
  return ids;
}
function intersect(left, right) {
  const common = [];
  let i = 0, j = 0;
  while (i < left.length && j < right.length) {
    if (left[i] === right[j]) { common.push(left[i]); i++; j++; }
    else if (left[i] < right[j]) i++;
    else j++;
  }
  return common;
}
async function showPage(ticket) {
  more.disabled = true;
  const ids = hits.slice(position, position + 50);
  const rows = await Promise.all(ids.map(async id => (await readIndex("d" + Math.floor(id / 256)))[id % 256]));
  if (ticket !== generation) return;
  for (const [slug, date, subject, author] of rows) {
    const li = document.createElement("li"), a = document.createElement("a"), meta = document.createElement("small");
    a.textContent = subject; a.href = "m/" + slug.slice(0, 2) + "/" + slug + ".html";
    meta.textContent = author + (date ? " · " + date + " UTC" : "");
    li.append(a, meta); results.append(li);
  }
  position += rows.length;
  statusLine.textContent = hits.length ? hits.length.toLocaleString() + " matching messages · Showing " + position.toLocaleString() : "No matching messages.";
  more.hidden = position >= hits.length; more.disabled = false;
}
async function search(query) {
  const ticket = ++generation;
  results.replaceChildren(); hits = []; position = 0; more.hidden = true;
  const words = [...new Set(query.normalize("NFKC").toLowerCase().match(/[\p{L}\p{N}]+/gu) || [])];
  if (!words.length) { statusLine.textContent = "Enter a word to search."; return; }
  statusLine.textContent = "Searching…";
  try {
    const lists = await Promise.all(words.map(async word => {
      const map = await readIndex("t" + bucket(word));
      return Object.hasOwn(map, word) ? decodePostings(map[word]) : [];
    }));
    if (ticket !== generation) return;
    lists.sort((a, b) => a.length - b.length);
    hits = lists.reduce(intersect).reverse();
    await showPage(ticket);
  } catch {
    if (ticket === generation) statusLine.textContent = "The index could not be loaded. Please try again.";
  }
}
form.addEventListener("submit", event => {
  event.preventDefault();
  const u = new URL(location.href); u.searchParams.set("q", input.value); history.pushState({}, "", u); search(input.value);
});
more.addEventListener("click", () => showPage(generation).catch(() => { more.disabled = false; statusLine.textContent = "Could not load more results. Please retry."; }));
function restore() {
  input.value = new URLSearchParams(location.search).get("q") || "";
  if (input.value) search(input.value);
  else { generation++; hits = []; position = 0; statusLine.textContent = ""; results.replaceChildren(); more.hidden = true; }
}
window.addEventListener("popstate", restore);
restore();
