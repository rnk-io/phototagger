const $ = (id) => document.getElementById(id);
const view = { name: "new", issue: "", search: "", page: 0, videos: false, sort: "date" };
const selected = new Map(); // file id -> file, kept while moving between pages and views
let copied = null; // { id, name, lat, lon, taken }. No id when it came from the map.
let note = ""; // result of the last action, shown until the next one
let shown = [];
let lastPicked = null;
let latest = null;
let request = 0;

// File and folder names are untrusted text, so everything goes in through textContent.
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(text, action, hint) {
  const node = el("button", "", text);
  node.dataset.hint = hint;
  node.type = "button";
  node.onclick = action;
  return node;
}

async function call(url, body) {
  const options = body === undefined ? {}
    : { method: "POST", headers: { "X-PhotoTagger": "1" }, body: JSON.stringify(body) };
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    throw new Error("PhotoTagger isn't running. Start it again, then reload this page.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `The server answered ${response.status}.`);
  return data;
}

const coordinates = (p) => `${p.lat.toFixed(5)}, ${p.lon.toFixed(5)}`;
const files = (n) => `${n.toLocaleString()} ${n === 1 ? "file" : "files"}`;

/* Hints: shown when the pointer rests on a button, or when it is reached with the keyboard */

const hints = { owner: null, timer: null };

function hideHint() {
  clearTimeout(hints.timer);
  hints.owner?.removeAttribute("aria-describedby");
  hints.owner = null;
  if ($("tip").matches(":popover-open")) $("tip").hidePopover();
}

function showHint(owner) {
  const tip = $("tip");
  if (!owner.isConnected || !owner.dataset.hint) return;
  tip.textContent = owner.dataset.hint;
  tip.showPopover(); // the top layer, so it also shows over an open dialog
  const at = owner.getBoundingClientRect(), size = tip.getBoundingClientRect(), gap = 8;
  const below = at.bottom + gap + size.height <= innerHeight;
  tip.style.left = `${Math.max(gap, Math.min(at.left, innerWidth - size.width - gap))}px`;
  tip.style.top = `${below ? at.bottom + gap : Math.max(gap, at.top - gap - size.height)}px`;
  owner.setAttribute("aria-describedby", "tip");
}

function hintFor(owner, wait) {
  if (owner === hints.owner) return;
  hideHint();
  hints.owner = owner;
  if (owner) hints.timer = setTimeout(() => showHint(owner), wait);
}

document.addEventListener("pointermove", (event) => {
  if (event.pointerType === "touch") return;
  // Disabled buttons don't get pointer events, but their hint says what to do first.
  const inside = (node) => {
    const { left, right, top, bottom } = node.getBoundingClientRect();
    return event.clientX >= left && event.clientX <= right && event.clientY >= top && event.clientY <= bottom;
  };
  hintFor(event.target.closest?.("[data-hint]") ?? [...event.target.querySelectorAll?.(":scope > button:disabled") ?? []].find(inside) ?? null, 500);
});
document.addEventListener("focusin", (event) => { if (event.target.matches("[data-hint]:focus-visible")) hintFor(event.target, 800); });
document.addEventListener("focusout", hideHint);
document.addEventListener("scroll", hideHint, true);
document.documentElement.addEventListener("pointerleave", hideHint);
document.addEventListener("pointerdown", () => {
  // Keep the owner, so the hint doesn't come back until the pointer has left the button.
  const { owner } = hints;
  hideHint();
  hints.owner = owner;
});
document.addEventListener("keydown", hideHint, true);

const FILTER_HINTS = {
  "": "Show every photo here that has at least one problem.",
  strong: "Show only photos whose suggestions are strong. They have good evidence, such as several photos taken at almost the same time or an exact time in the filename, so these are the safest to accept together. A quick look is still wise.",
  suggested: "Show every photo that has a suggested date or place, including fair and weak ones. Read the reason on each photo before you accept a weak one.",
  missing_date: "Show photos with no date inside the file. Other apps then sort them by when the file was copied, which is often wrong.",
  missing_place: "Show photos with no location inside the file, so they don't appear on a map.",
  odd_date: "Show photos whose date is written in an unusual way. This app can read it, but other apps may not.",
  after_sent: "Show photos dated later than the day in their WhatsApp, Signal or Telegram filename. A photo can't be taken after it was sent, so the date is wrong.",
  name_date: "Show photos whose stored date is different from the date in their filename. One of the two is wrong.",
  future_date: "Show photos dated in the future. The camera's clock was probably wrong.",
  far_from_phone: "Show photos whose place was set by hand and is more than 50 km from where your phone was at that time, according to your Google Timeline. The place or the date may be wrong. Or someone else took the photo while you were elsewhere.",
  folder_year: "Show photos whose year is different from the year in the folder's name. Either the date is wrong or the photo is in the wrong folder.",
  duplicate: "Show files with the same content as another file in this library. You can plan to move the extra copy out.",
  lookalike: "Show photos from WhatsApp, Signal or Telegram that look like a larger photo you already have.",
  unreadable: "Show files the app could not read. They may be damaged or only partly copied.",
  all: "Show every photo here, including those without problems. Useful to find a good photo to copy a date or place from.",
};

/* Status, filters and list */

function timeLeft(seconds) {
  return seconds < 60 ? "less than a minute left" : `about ${Math.round(seconds / 60)} min left`;
}

function statusText(s) {
  if (s.writing) return `Writing: ${s.written.toLocaleString()} files done. Keep PhotoTagger running.`;
  if (s.scanning) {
    if (s.stopping) return "Stopping after the files being read now…";
    const what = s.baseline ? "Scanning" : "First scan, recording what is already here";
    const { step, done, total, secondsLeft } = s.scan;
    if (step === "finding") return `${what}: looking for files, ${done.toLocaleString()} found so far`;
    if (step === "timeline") return "Reading your Google Timeline and renewing the suggestions…";
    if (step === "comparing") return `${what}: looking for chat copies, ${done.toLocaleString()} of ${files(total)}`;
    if (step === "finishing" || !total) return `${what}: checking dates and places`;
    const left = secondsLeft === undefined ? "" : ` · ${timeLeft(secondsLeft)}`;
    return `${what}: read ${done.toLocaleString()} of ${files(total)} (${Math.floor(100 * done / total)}%)${left}`;
  }
  if (s.error) return `Last scan failed: ${s.error}`;
  if (!s.library) return "Choose a folder to begin";
  if (s.stopped) {
    return s.baseline ? "Scan stopped. What it read is kept. Scan now picks up the rest."
      : "First scan stopped before it finished. Continue it before you add new photos, because everything it finds counts as existing.";
  }
  if (!s.lastScan) return "Not scanned yet";
  const parts = [`Last scan ${s.lastScan}`];
  const { added, changed, moved, gone, first_scan } = s.lastResult;
  const found = [[added, first_scan ? "recorded" : "new"], [changed, "changed"], [moved, "moved"], [gone, "gone"]]
    .filter(([count]) => count).map(([count, what]) => `${count.toLocaleString()} ${what}`);
  parts.push(found.join(", ") || "nothing new");
  if (s.lastResult.still_copying) parts.push(`${s.lastResult.still_copying} still copying, picked up next time`);
  if (s.lastResult.problems) parts.push(`${s.lastResult.problems} could not be opened`);
  return parts.join(" · ");
}

function drawFilters() {
  if (view.name === "all") {
    const sorts = { date: ["Newest first", "Show the newest photos first, grouped by month. Photos without a date come last."],
      folder: ["By folder", "Group the photos by folder, oldest first inside each folder."] };
    $("filters").replaceChildren(...Object.entries(sorts).map(([sort, [label, hint]]) => {
      const node = button(label, () => { view.sort = sort; view.page = 0; draw(); }, hint);
      node.setAttribute("aria-pressed", String(sort === view.sort));
      return node;
    }));
    return;
  }
  const counts = latest.counts[view.name];
  const options = counts
    ? [{ code: "", label: "All problems", count: counts.flagged }, ...(counts.suggested ? [{ code: "strong", label: "Strong suggestions", count: counts.strong },
         { code: "suggested", label: "All suggestions", count: counts.suggested }] : []), ...counts.issues,
       { code: "all", label: "Every file", count: counts.total }]
    : [];
  $("filters").replaceChildren(...options.map((option) => {
    const node = button(`${option.label} ${option.count.toLocaleString()}`,
      () => { view.issue = option.code; view.page = 0; draw(); }, FILTER_HINTS[option.code]);
    node.setAttribute("aria-pressed", String(option.code === view.issue));
    return node;
  }));
}

const thumbUrl = (file) => `api/thumb/${file.id}?v=${file.version}`;

function facts(file) {
  const place = file.lat === null ? null
    : `${coordinates(file)}${file.placeTrust === "recorded" ? "" : " (may be set by hand)"}`;
  return [file.kind === "video" ? "Video" : null, file.taken, place, file.camera].filter(Boolean).join(" · ");
}

function picture(file) {
  const image = el("img");
  image.loading = "lazy";
  image.alt = file.name;
  image.src = thumbUrl(file);
  return image;
}

// Small pictures of the photos a value comes from. Click one to see it large.
function sourceStrip(sources) {
  const strip = el("span", "sources");
  for (const source of sources) {
    const node = button("", () => enlarge(source), `The value comes from this photo: ${source.name} · ${facts(source)}. Click to see it large and check that it fits.`);
    node.className = "mini";
    node.setAttribute("aria-label", `View ${source.name}`);
    node.append(picture(source));
    strip.append(node);
  }
  return strip;
}

// What is planned, suggested or wrong for a file.
function situation(file) {
  const body = el("div");
  if (file.plan?.lat != null) {
    const box = el("p", "plan", `Planned place: ${coordinates(file.plan)}, from ${file.plan.placeFrom}`);
    box.append(sourceStrip(file.plan.placeSources));
    body.append(box);
  }
  if (file.plan?.taken) {
    const box = el("p", "plan", `Planned date: ${file.plan.taken}, from ${file.plan.takenFrom}`);
    if (file.plan.zone) {
      const from = { place: "from its place", computer: "this computer's", you: "your choice" }[file.plan.zoneFrom];
      box.append(` Time zone: ${file.plan.zone} (${from}). `, button("Change time zone…", () => chooseZone([file]), "Videos store their date in UTC, so the app must know the time zone where this one was taken. Change it here if the one shown is wrong."));
    }
    box.append(sourceStrip(file.plan.dateSources));
    body.append(box);
  }
  if (file.sidecar && (file.plan?.lat != null || file.plan?.taken))
    body.append(el("p", "facts", `This format can't be edited, so the values go into a small file beside it: ${file.name}.xmp`));
  if (file.copyOf) {
    const box = el("p", file.plan?.aside ? "plan" : "copy-of");
    box.append(el("strong", "", file.plan?.aside ? "Planned: move this copy out" : file.exact ? "Exact copy" : "Looks like a smaller copy"),
      file.plan?.aside ? "The photo that stays:" : "The other photo:", sourceStrip([file.copyOf]));
    if (!file.plan?.aside) box.append(button("Move this copy out", () => moveOut([file]), "Plan to move this copy out of your photo folder. The other photo stays where it is. It moves only when you press Apply under Planned, and Undo in History brings it back."));
    if (!file.exact) box.append(" ", button("Not a copy", () => change("api/not-a-copy", { targets: [file.id] }, () => "Noted. These two won't be matched again."), "Press this if these are two different photos that only look alike. The app remembers it and won't match them again. No file is changed."));
    body.append(box);
  }
  for (const [kind, hint] of Object.entries(file.hints)) {
    const value = kind === "place" ? coordinates(hint) : hint.taken;
    const box = el("p", "hint");
    box.append(el("strong", "", `Suggested ${kind} (${hint.level}): ${value}${kind === "date" && file.taken ? `, replacing ${file.taken}` : ""}`), hint.reason, sourceStrip(hint.sources));
    body.append(box);
  }
  if (file.near) body.append(nearest(file));
  const list = el("ul");
  for (const issue of file.issues) {
    const item = el("li");
    item.append(el("strong", "", issue.label), issue.detail);
    list.append(item);
  }
  if (file.issues.length) body.append(list);
  return [...body.childNodes];
}

function card(file) {
  const node = el("article");
  node.dataset.id = file.id;
  const thumb = el("div", "thumb");
  const image = el("img");
  image.loading = "lazy";
  image.alt = "";
  image.draggable = false;
  image.src = thumbUrl(file);
  image.onerror = () => thumb.replaceChildren(el("span", "", "No preview"));
  thumb.append(image);
  thumb.onclick = (event) => pick(file, !selected.has(file.id), event.shiftKey);

  const label = el("label", "pick");
  const box = el("input");
  box.type = "checkbox";
  box.setAttribute("aria-label", `Select ${file.name}`);
  box.onclick = (event) => pick(file, box.checked, event.shiftKey);
  label.append(box);

  const body = el("div", "body");
  body.append(el("p", "name", file.name));
  if (facts(file)) body.append(el("p", "facts", facts(file)));
  body.append(...situation(file));
  const tools = el("div", "card-tools");
  if (Object.keys(file.hints).length) tools.append(button("Use suggestion", () => useHints([file]), "Accept the suggested date or place shown on this photo. Read the reason and look at the small pictures first. Nothing is written yet: it goes to Planned, where you press Apply."));
  tools.append(button("Copy from…", () => openGallery([file]), "Fix this photo with the date or place of another one. A gallery opens with photos taken closest in time first. Nothing is written yet: the change goes to Planned."), button("Map…", () => openMap([file]), "Choose where this photo was taken on a map. The map opens near your closest matching photos. Nothing is written yet: the place goes to Planned."));
  if (copyable(file)) tools.append(button("Copy to others", () => copy(file), "Copy this photo's date and place, to give them to other photos. Next, select the photos that should get them and press Paste at the bottom."));
  if (file.lat === null) tools.append(askButton(file));
  tools.append(button("View and edit", () => browse(file), "See this photo large with all its metadata beside it. You can change its date or place there, and step to the next photo in this list."));
  body.append(tools);
  node.append(thumb, label, body);
  return node;
}

// No suggestion was safe enough, so show the photos taken just before and after and let the user judge.
function nearest(file) {
  const { files: found, km } = file.near;
  const box = el("div", "copy-of");
  box.append(el("strong", "", "No sure suggestion. The nearest photos with a place:"));
  for (const other of found) {
    const row = el("div", "near");
    row.append(sourceStrip([other]), el("span", "", `${other.side} · ${other.folder || "Top folder"}`),
      button("Use this place", () => change("api/plan", { targets: [file.id], place: { file: other.id } },
        () => "Planned the place for 1 file. Open Planned to review and write."),
      `Plan the place of ${other.name} (${coordinates(other)}) for this ${file.kind}. Click the small picture first to see if it fits. Nothing is written yet: it goes to Planned, where you press Apply.`));
    box.append(row);
  }
  if (km !== null) box.append(el("p", "", km < 1 ? "Both are from the same spot." : `These two places are ${km.toLocaleString()} km apart.`));
  return box;
}

/* Ask Google. The only thing here that sends a picture anywhere, and only when the button is pressed. */

const QUESTION = "Where was this picture taken?";

function askButton(file) {
  return button("Ask Google…", () => askGoogle(file),
    `Search the web with this picture to find out where it was taken. This sends a smaller copy of the picture to Google, without its name, date or place. A new tab opens with the results. The question "${QUESTION}" is copied for you, so click Google's search box there and press Ctrl+V.`);
}

async function askGoogle(file) {
  const asked = navigator.clipboard?.writeText(QUESTION).then(() => true, () => false);
  try {
    const image = new Image();
    image.src = `${thumbUrl(file)}&large=1`;
    await image.decode();
    // Drawing it again leaves out everything but the pixels, also when the server had to send the original.
    const scale = Math.min(1, 1200 / Math.max(image.naturalWidth, image.naturalHeight));
    const canvas = Object.assign(el("canvas"), { width: Math.round(image.naturalWidth * scale), height: Math.round(image.naturalHeight * scale) });
    canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((done) => canvas.toBlob(done, "image/jpeg", 0.88));
    const picked = new DataTransfer();
    picked.items.add(new File([blob], "photo.jpg", { type: "image/jpeg" }));
    const form = Object.assign(el("form"), { action: latest.lens, method: "post", enctype: "multipart/form-data", target: "_blank", rel: "noopener noreferrer", hidden: true });
    const input = Object.assign(el("input"), { type: "file", name: "encoded_image" });
    input.files = picked.files;
    form.append(input);
    document.body.append(form);
    form.submit();
    form.remove();
    note = await asked ? "Google opened in a new tab. Click its search box and press Ctrl+V to ask where the picture was taken."
      : `Google opened in a new tab. Type "${QUESTION}" in its search box.`;
  } catch {
    note = "This picture couldn't be prepared for Google.";
  }
  drawBar();
}

function enlarge(file) {
  $("photo-ask").replaceChildren(askButton(file));
  $("photo-large").removeAttribute("src");
  $("photo-large").src = `${thumbUrl(file)}&large=1`;
  $("photo-name").textContent = [`${file.folder ? `${file.folder}/` : ""}${file.name}`, facts(file)].filter(Boolean).join(" · ");
  $("photo-dialog").showModal();
}

function viewQuery() {
  const query = new URLSearchParams({ view: view.name, issue: view.issue, q: view.search });
  if (view.name === "all") query.set("sort", view.sort);
  if (view.videos && view.name !== "planned") query.set("videos", 1);
  return query;
}

async function draw() {
  if (!latest?.library) return;
  drawFilters();
  for (const node of document.querySelectorAll("nav [data-view]"))
    node.setAttribute("aria-pressed", String(node.dataset.view === view.name));
  const mine = ++request;
  drawBar();
  // Planned always lists everything that Apply would write.
  const filtered = ["new", "existing", "all", "map"].includes(view.name);
  $("day").hidden = view.name !== "day";
  $("videos").hidden = !filtered;
  $("collection").hidden = view.name !== "map";
  $("videos").setAttribute("aria-pressed", String(view.videos));
  drawApply();
  if (view.name === "history") return drawHistory(mine);
  if (view.name === "map") return drawCollection(mine);
  if (view.name === "day") return drawDay(mine);
  const query = viewQuery();
  query.set("page", view.page);
  let data;
  try {
    data = await call(`api/files?${query}`);
  } catch (error) {
    $("status").textContent = error.message;
    return;
  }
  if (mine !== request) return;
  if (!data.files.length && view.page > 0) { view.page = 0; return draw(); }
  shown = data.files;
  for (const file of shown) if (selected.has(file.id)) selected.set(file.id, file);

  const browsing = view.name === "all", monthly = browsing && view.sort === "date";
  const groups = new Map();
  for (const file of shown) {
    const key = monthly ? file.taken?.slice(0, 7) ?? "" : file.folder;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(file);
  }
  $("list").replaceChildren(...[...groups].flatMap(([key, group]) => {
    const head = el("div", "folder");
    head.append(el("h2", "", monthly ? monthName(key) : key || "Top folder"), button("Select these", () => toggleAll(group), "Select the photos under this heading that are shown on this page, so you can fix them together. Press it again to unselect them."));
    const grid = el("div", browsing ? "grid small" : "grid");
    grid.append(...group.map((file) => browsing ? tile(file, () => browse(file)) : card(file)));
    return [head, grid];
  }));
  $("empty").hidden = shown.length > 0 || !$("first").hidden;
  $("empty").textContent = view.search ? "Nothing matches that search here."
    : !latest.baseline ? "The first scan records every photo already in the folder. They show up under Existing when it finishes."
    : view.videos && view.name !== "planned" ? `No ${browsing ? "" : `${view.name} `}videos here. Turn off Videos only to see photos too.`
    : view.name === "new" ? "No new photos need attention. Photos you add to the folder from now on show up here."
    : view.name === "planned" ? "No planned changes. Select photos under New, then use a suggestion or copy from another photo."
    : "No problems found here.";
  $("pages").hidden = data.pages < 2;
  $("page").textContent = `Page ${data.page + 1} of ${data.pages}`;
  $("prev").disabled = data.page === 0;
  $("next").disabled = data.page + 1 >= data.pages;
  drawBar();
}

/* Apply and undo */

function drawApply() {
  const ready = latest.ready.length;
  $("apply-box").hidden = view.name !== "planned" || !latest.planned;
  $("apply-open").hidden = !ready;
  $("apply-text").textContent = `${files(ready)} ready.`;
  $("apply-open").textContent = `Apply to ${files(ready)}…`;
  $("apply-open").disabled = latest.writing || latest.scanning;

  const outcome = latest.outcome;
  $("outcome").hidden = !outcome || !["planned", "history"].includes(view.name);
  if (!outcome) return;
  const done = outcome.action === "undo" ? "Restored" : "Applied to";
  const list = el("ul");
  for (const file of outcome.skipped) {
    const item = el("li");
    item.append(el("strong", "", file.path), file.reason);
    list.append(item);
  }
  $("outcome").replaceChildren(
    el("p", "", outcome.error || `${done} ${files(outcome.written)}.${outcome.skipped.length ? " Some need your attention:" : ""}`), list);
}

function confirmThen(title, text, ok, action) {
  $("confirm-title").textContent = title;
  $("confirm-text").textContent = text;
  $("confirm-ok").textContent = ok;
  $("confirm-ok").onclick = async () => {
    $("confirm-dialog").close();
    try {
      await action();
    } catch (error) {
      $("status").textContent = error.message;
      return;
    }
    if (!$("status")) return; // it has quit
    await refresh();
    draw();
  };
  $("confirm-dialog").showModal();
}

$("confirm-cancel").onclick = () => $("confirm-dialog").close();
$("apply-open").onclick = () => {
  // Fixed now, so plans made in another tab aren't written without being seen.
  const ready = latest.ready;
  const out = latest.aside;
  const old = latest.readyExisting;
  confirmThen(`Apply to ${files(ready.length)}?`,
    (out ? `${files(out)} will be moved out of your photo folder, because you marked ${out === 1 ? "it as a copy" : "them as copies"}. ` : "")
    + (old ? `${files(old)} ${old === 1 ? "was" : "were"} here before the first scan. ` : "")
    + (latest.sidecars ? `${files(latest.sidecars)} can't be edited, so a small .xmp file is saved beside ${latest.sidecars === 1 ? "it" : "each"} instead. ` : "")
    + `This changes the files in ${latest.library}. If that folder syncs, the changes sync too. Each file is kept untouched in ${latest.data}/originals, so you can undo this from History${latest.portable ? " until you quit PhotoTagger" : ""}.`,
    `Apply to ${files(ready.length)}`,
    () => call("api/apply", { targets: ready }));
};

async function drawHistory(mine) {
  let batches;
  try {
    ({ batches } = await call("api/history"));
  } catch (error) {
    $("status").textContent = error.message;
    return;
  }
  if (mine !== request) return;
  shown = [];
  $("pages").hidden = true;
  $("empty").hidden = batches.length > 0;
  $("empty").textContent = "Nothing has been written to your photos yet.";
  $("list").replaceChildren(...batches.map((batch) => {
    const node = el("section", "batch");
    const head = el("header");
    const active = batch.files.filter((file) => file.state === "done").length;
    head.append(el("h2", "", `${batch.created} · ${files(batch.files.length)}${active ? "" : " · undone"}`));
    if (active) {
      const undo = button("Undo…", () => confirmThen(`Undo ${files(active)}?`,
        "This puts the untouched files back. Changed values return to Planned. Files that changed again since then are left alone.",
        `Undo ${files(active)}`, () => call("api/undo", { batch: batch.id })), "Put the untouched files from before this change back. You are asked to confirm first. The changed values return to Planned. Files that were edited again since then are left alone.");
      undo.disabled = latest.writing || latest.scanning;
      head.append(undo);
    }
    const more = el("details");
    const list = el("ul");
    for (const file of batch.files) {
      const item = el("li");
      const change = [];
      if (file.new.lat != null) change.push(`place ${file.old.lat != null ? coordinates(file.old) : "none"} → ${coordinates(file.new)}`);
      if (file.new.aside) change.push(`moved out, because it is a copy of ${file.new.aside_path}`);
      if (file.new.taken) change.push(`date ${file.old.taken || "none"} → ${file.new.taken}`);
      if (file.new.sidecar) change.push("saved in an .xmp file beside it");
      item.append(el("strong", "", file.path), change.join(", ") + (file.state === "undone" ? " (undone)" : ""));
      list.append(item);
    }
    more.append(el("summary", "", "Show files"), list);
    node.append(head, more);
    return node;
  }));
}

/* Select, copy and paste */

function pick(file, on, range) {
  let group = [file];
  if (range && lastPicked !== null) {
    const [from, to] = [lastPicked, file.id].map((id) => shown.findIndex((f) => f.id === id));
    if (from >= 0) group = shown.slice(Math.min(from, to), Math.max(from, to) + 1);
  }
  for (const each of group) on ? selected.set(each.id, each) : selected.delete(each.id);
  lastPicked = file.id;
  note = "";
  drawBar();
}

function toggleAll(group) {
  const on = !group.every((file) => selected.has(file.id));
  for (const file of group) on ? selected.set(file.id, file) : selected.delete(file.id);
  note = "";
  drawBar();
}

// A photo with problems is one to fix, not one to copy from.
const copyable = (file) => (file.lat !== null || file.taken) && !file.issues.length;

function copy(file) {
  copied = file;
  // The usual job is "take the photo that knows, fix the ones that don't".
  selected.delete(file.id);
  $("use-place").checked = file.lat !== null;
  $("use-date").checked = file.lat === null;
  note = "";
  drawBar();
}

const targets = () => [...selected.values()].filter((file) => file.id !== copied?.id);
function pasting() {
  return {
    place: Boolean(copied && copied.lat !== null && $("use-place").checked),
    date: Boolean(copied?.taken && $("use-date").checked),
  };
}

function drawBar() {
  // While looking around, the bar only gets in the way until there is something to do.
  $("bar").hidden = view.name === "history" || (["all", "map", "day"].includes(view.name) && !selected.size && !copied && !note);
  const chosen = targets();
  const what = pasting();
  const parts = [note];
  if (copied) {
    const has = [copied.lat !== null ? coordinates(copied) : null, copied.taken].filter(Boolean).join(" · ");
    parts.push(`Copied from ${copied.name}: ${has}.`);
  }
  if (chosen.length) parts.push(`${files(chosen.length)} selected.`);
  else if (copied) parts.push("Select the photos that should get it.");
  else parts.push("Click photos to select them. Shift-click selects a range.");
  const replaced = chosen.filter((f) => (what.place && f.lat !== null) || (what.date && f.taken)).length;
  if (replaced) parts.push(`${replaced} already ${replaced === 1 ? "has" : "have"} a value that would be replaced.`);
  $("bar-text").textContent = parts.filter(Boolean).join(" ");

  const only = selected.size === 1 ? [...selected.values()][0] : null;
  $("bar-photo").hidden = !copied?.id;
  if (copied?.id) $("bar-photo").src = thumbUrl(copied);
  $("gallery-open").hidden = Boolean(copied);
  $("gallery-open").disabled = !chosen.length;
  $("copy").hidden = $("copy").disabled = !only || !copyable(only);
  $("clear").disabled = !selected.size && !copied;
  $("all").disabled = !shown.length;
  $("use-hints").hidden = !chosen.some((file) => Object.keys(file.hints).length);
  $("aside").hidden = !chosen.some((file) => file.copyOf && !file.plan?.aside);
  $("unplan").hidden = !targets().some((file) => file.plan);
  $("paste-what").hidden = $("paste").hidden = !copied;
  $("with-place").hidden = !copied || copied.lat === null;
  $("with-date").hidden = !copied?.taken;
  $("paste").disabled = !chosen.length || !(what.place || what.date);
  $("paste").textContent = chosen.length ? `Paste to ${files(chosen.length)}` : "Paste";
  for (const node of document.querySelectorAll("article")) {
    const on = selected.has(Number(node.dataset.id));
    node.classList.toggle("selected", on);
    node.querySelector("input").checked = on;
  }
}

async function change(url, body, done) {
  try {
    const result = await call(url, body);
    note = done(result);
    await refresh();
    await draw();
  } catch (error) {
    note = error.message;
    drawBar();
  }
  // The same buttons also work inside the large view, where the bar can't be seen.
  if ($("viewer").open) {
    await showPhoto();
    $("viewer-note").textContent = note;
  }
}

function paste() {
  if ($("paste").disabled) return;
  const what = pasting();
  const body = { targets: targets().map((file) => file.id) };
  if (what.place) body.place = copied.id ? { file: copied.id } : { lat: copied.lat, lon: copied.lon };
  if (what.date) body.date = { file: copied.id };
  const names = [what.place && "place", what.date && "date"].filter(Boolean).join(" and ");
  return change("api/plan", body, (result) => `Planned the ${names} for ${files(result.planned)}. Open Planned to write ${result.planned === 1 ? "it" : "them"}.`);
}

function useHints(group) {
  const ids = group.filter((file) => Object.keys(file.hints).length).map((file) => file.id);
  return change("api/suggested", { targets: ids },
    (result) => `Planned the suggestions for ${files(result.planned)}. Open Planned to review and write them.`);
}

function moveOut(group) {
  return change("api/aside", { targets: group.filter((file) => file.copyOf).map((file) => file.id) },
    (result) => `Planned to move out ${files(result.planned)}. Open Planned to review and do it.`);
}

async function chooseZone(group) {
  $("zone-text").value = group[0].plan.zone;
  $("zone-use").onclick = () => {
    $("zone-dialog").close();
    change("api/zone", { targets: group.map((file) => file.id), zone: $("zone-text").value.trim() }, () => "Time zone changed.");
  };
  $("zone-dialog").showModal();
  $("zone-text").select();
  if (!$("zone-list").children.length) {
    const { zones } = await call("api/zones").catch(() => ({ zones: [] }));
    $("zone-list").replaceChildren(...zones.map((zone) => Object.assign(el("option"), { value: zone })));
  }
}
$("zone-cancel").onclick = () => $("zone-dialog").close();

/* Google Timeline */

function drawTimeline() {
  const { timeline } = latest;
  $("timeline-now").textContent = timeline ? `In use: ${timeline.count.toLocaleString()} locations from ${timeline.first} to ${timeline.last}.` : "Not added yet.";
  $("timeline-forget").hidden = !timeline;
  $("timeline-use").disabled = !$("timeline-file").files.length;
}

$("timeline").onclick = () => {
  $("timeline-note").textContent = "";
  $("timeline-file").value = "";
  drawTimeline();
  $("timeline-dialog").showModal();
};
$("timeline-close").onclick = () => $("timeline-dialog").close();
$("timeline-file").onchange = drawTimeline;

async function timelineAction(busy, action, done) {
  const nodes = ["timeline-use", "timeline-forget", "timeline-file"].map($);
  for (const node of nodes) node.disabled = true;
  $("timeline-note").textContent = busy;
  let text;
  try {
    text = done(await action());
    $("timeline-file").value = "";
  } catch (error) {
    text = error.message;
  }
  for (const node of nodes) node.disabled = false;
  await refresh();
  await draw();
  $("timeline-note").textContent = text;
  drawTimeline();
}

$("timeline-use").onclick = () => timelineAction("Reading the file. This can take a minute…", async () => {
  const before = latest.library && latest.baseline ? suggestedNow() : null;
  const response = await fetch("api/timeline", { method: "POST", headers: { "X-PhotoTagger": "1" }, body: $("timeline-file").files[0] });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `The server answered ${response.status}.`);
  await refresh();
  return { ...data, more: before === null ? 0 : suggestedNow() - before };
}, ({ count, more }) => `Added ${count.toLocaleString()} locations.${more > 0 ? ` ${more.toLocaleString()} more ${more === 1 ? "file has" : "files have"} a suggestion now.` : ""}`);
$("timeline-forget").onclick = () => timelineAction("Removing…", () => call("api/forget-timeline", {}), () => "Removed. Suggestions no longer use it.");
const suggestedNow = () => latest.counts.new.suggested + latest.counts.existing.suggested;

function clearAll() {
  selected.clear();
  copied = null;
  note = "";
  drawBar();
}

$("all").onclick = () => toggleAll(shown);
$("use-hints").onclick = () => useHints(targets());
$("aside").onclick = () => moveOut(targets());
$("clear").onclick = clearAll;
$("copy").onclick = () => copy([...selected.values()][0]);
$("paste").onclick = paste;
$("use-place").onchange = $("use-date").onchange = drawBar;
$("unplan").onclick = () => change("api/unplan", { targets: targets().map((file) => file.id) },
  (result) => `Removed the plan for ${files(result.removed)}.`);

document.addEventListener("keydown", (event) => {
  if (document.querySelector("dialog[open]") || $("work").hidden) return;
  if (event.target.matches("input:not([type=checkbox])")) return;
  const key = event.key.toLowerCase();
  if (key === "escape") clearAll();
  if (!(event.ctrlKey || event.metaKey) || event.shiftKey || event.altKey) return;
  if (key === "a" && shown.length) for (const file of shown) selected.set(file.id, file);
  else if (key === "c" && !$("copy").disabled && getSelection().isCollapsed) copy([...selected.values()][0]);
  else if (key === "v" && !$("paste").disabled) paste();
  else return;
  event.preventDefault();
  if (key === "a") { note = ""; drawBar(); }
});

/* Gallery: pick the photo to copy from */

const gallery = { targets: [], files: [], sort: "time", page: 0, chosen: null, request: 0, map: null, dot: null };

function openGallery(group) {
  Object.assign(gallery, { targets: group, sort: "time", chosen: null });
  $("gallery-search").value = "";
  const lacks = (value, planned) => group.some((file) => !file[value] && !file.plan?.[planned]);
  const place = lacks("lat", "lat"), date = lacks("taken", "taken");
  $("gallery-place").checked = place || !date;
  $("gallery-date").checked = date && !place; // copying an exact time is the rarer wish
  const more = group.length - 10;
  $("gallery-targets").replaceChildren(el("span", "", `For ${group.length === 1 ? group[0].name : files(group.length)}:`),
    ...group.slice(0, 10).map(picture), ...(more > 0 ? [el("span", "", `and ${more.toLocaleString()} more`)] : []));
  $("gallery-dialog").showModal();
  loadGallery();
}

async function loadGallery(more = false) {
  gallery.page = more ? gallery.page + 1 : 0;
  const mine = ++gallery.request;
  for (const node of [$("gallery-time"), $("gallery-folder")]) node.setAttribute("aria-pressed", String(node.dataset.sort === gallery.sort));
  let data;
  try {
    data = await call("api/candidates", {
      targets: gallery.targets.map((file) => file.id), place: $("gallery-place").checked, date: $("gallery-date").checked,
      sort: gallery.sort, q: $("gallery-search").value, page: gallery.page,
    });
  } catch (error) {
    if (mine === gallery.request) $("gallery-note").textContent = error.message;
    return;
  }
  if (mine !== gallery.request) return;
  gallery.files = more ? [...gallery.files, ...data.files] : data.files;
  if (!more && !gallery.files.some((file) => file.id === gallery.chosen?.id)) gallery.chosen = null;
  $("gallery-note").textContent = !data.total ? "No photo here has what you want to copy."
    : data.timed ? "" : "Nothing says when these were taken, so photos in the same folder come first.";
  const nodes = gallery.files.map((file) => {
    const node = button("", () => { gallery.chosen = file; drawGallery(); }, `${file.name} · ${facts(file)}. Click to pick this photo and see it larger, with its place on a map.`);
    node.dataset.id = file.id;
    node.append(picture(file), el("span", "apart", file.apart ?? (file.taken ? "" : "No date")),
      el("span", "", file.taken?.slice(0, 16) ?? ""), el("span", "", file.folder || "Top folder"));
    return node;
  });
  if (data.page + 1 < data.pages) {
    const node = button("Show more", () => { node.disabled = true; loadGallery(true); }, "Load more photos, further away in time or folder than the ones shown.");
    node.className = "more";
    nodes.push(node);
  }
  const top = more ? $("gallery-list").scrollTop : 0;
  $("gallery-list").replaceChildren(...nodes);
  $("gallery-list").scrollTop = top;
  drawGallery();
}

function drawGallery() {
  const { chosen, targets: group } = gallery;
  for (const node of $("gallery-list").querySelectorAll("[data-id]"))
    node.setAttribute("aria-pressed", String(Number(node.dataset.id) === chosen?.id));
  $("gallery-hint").hidden = Boolean(chosen);
  $("gallery-chosen").hidden = !chosen;
  const place = $("gallery-place").checked, date = $("gallery-date").checked;
  const what = [place && "place", date && "date"].filter(Boolean).join(" and ");
  $("gallery-use").disabled = !chosen || !what;
  $("gallery-use").textContent = what ? `Plan this ${what} for ${files(group.length)}` : "Tick Place or Date";
  if (!chosen) return;
  $("gallery-large").src = thumbUrl(chosen);
  const replaced = group.filter((file) => (place && file.lat !== null) || (date && file.taken)).length;
  $("gallery-facts").textContent = `${chosen.name} · ${facts(chosen)}.`
    + (replaced ? ` This would replace a value that ${files(replaced)} already ${replaced === 1 ? "has" : "have"}.` : "");
  $("gallery-map").hidden = chosen.lat === null;
  if (chosen.lat === null) return;
  const spot = [chosen.lat, chosen.lon];
  if (!gallery.map) {
    gallery.map = L.map("gallery-map").setView(spot, 11);
    background(gallery.map);
    gallery.dot = L.circleMarker(spot, { radius: 9, weight: 3, color: "#fff", fillColor: "#c2261a", fillOpacity: 1 }).addTo(gallery.map);
  }
  gallery.map.invalidateSize();
  gallery.map.setView(spot, gallery.map.getZoom(), { animate: false });
  gallery.dot.setLatLng(spot);
}

$("gallery-open").onclick = () => openGallery(targets());
$("gallery-cancel").onclick = () => $("gallery-dialog").close();
$("gallery-place").onchange = $("gallery-date").onchange = () => loadGallery();
for (const node of [$("gallery-time"), $("gallery-folder")]) node.onclick = () => { gallery.sort = node.dataset.sort; loadGallery(); };
$("gallery-search").oninput = () => {
  clearTimeout(gallery.timer);
  gallery.timer = setTimeout(() => loadGallery(), 250);
};
$("gallery-use").onclick = async () => {
  const source = { file: gallery.chosen.id };
  const body = { targets: gallery.targets.map((file) => file.id) };
  if ($("gallery-place").checked) body.place = source;
  if ($("gallery-date").checked) body.date = source;
  $("gallery-dialog").close();
  for (const file of gallery.targets) selected.delete(file.id);
  await change("api/plan", body, (result) => `Planned for ${files(result.planned)}. Open Planned to review and write.`);
};

/* Large view: one photo with its metadata, and stepping through the list it came from */

const viewer = { ids: [], at: 0, file: null, request: 0, map: null, pin: null, known: new Map() };

const monthName = (key) => key ? new Date(`${key}-15T12:00`).toLocaleDateString([], { month: "long", year: "numeric" }) : "No date";

// A small picture for browsing. The box selects it, the picture opens it.
function tile(file, open) {
  const node = el("article", "tile");
  node.dataset.id = file.id;
  const what = [file.kind === "video" && "Video", file.lat === null && "No place", !file.taken && "No date", file.plan && "Planned"].filter(Boolean);
  const main = button("", open, `Open ${file.name} large, with its metadata beside it. You can change its date or place there.`);
  main.setAttribute("aria-label", `Open ${file.name}`);
  const image = picture(file);
  image.alt = "";
  image.onerror = () => image.replaceWith(el("span", "missing", "No preview"));
  if (file.phone?.km != null && file.phone.km >= 1) what.push(`${Math.round(file.phone.km).toLocaleString()} km from phone`);
  main.append(image, el("span", "", file.taken?.slice(0, 16) ?? file.name), ...(what.length ? [el("span", file.phone?.far ? "far" : "badge", what.join(" · "))] : []));
  const label = el("label", "pick");
  const box = el("input");
  box.type = "checkbox";
  box.setAttribute("aria-label", `Select ${file.name}`);
  box.onclick = (event) => pick(file, box.checked, event.shiftKey);
  label.append(box);
  node.append(main, label);
  return node;
}

async function browse(file) {
  try {
    const { ids } = await call(`api/order?${viewQuery()}`);
    openViewer(ids, file.id);
  } catch (error) {
    note = error.message;
    drawBar();
  }
}

function openViewer(ids, id) {
  Object.assign(viewer, { ids: ids.includes(id) ? ids : [id], file: null });
  viewer.at = viewer.ids.indexOf(id);
  viewer.known.clear();
  $("viewer").showModal();
  showPhoto();
}

const typedPlace = () => parsePlace($("viewer-place").value);
const dateValue = (text) => text?.replace(" ", "T") ?? "";
// Browsers drop ":00" seconds, so compare the times and not the text.
const sameDate = (a, b) => a === b || (a && b && Date.parse(a) === Date.parse(b));

function edited() {
  if (!viewer.file) return { place: false, date: false };
  return { place: $("viewer-place").value.trim() !== viewer.place, date: $("viewer-date").validity.badInput || !sameDate($("viewer-date").value, viewer.date) };
}

function drawEdits() {
  const { place, date } = edited();
  $("viewer-save").disabled = $("viewer-discard").disabled = !(place || date);
  $("viewer-unplan").hidden = !viewer.file?.plan;
  const spot = typedPlace();
  if (!spot) {
    viewer.pin?.remove();
    viewer.pin = null;
    return;
  }
  viewer.pin ??= L.circleMarker(spot, { radius: 9, weight: 3, color: "#fff", fillColor: "#c2261a", fillOpacity: 1, interactive: false }).addTo(viewer.map);
  viewer.pin.setLatLng(spot);
}

function fillEdits() {
  const { file } = viewer;
  // A planned value is what the photo will have, so that is what you go on editing.
  const spot = file.plan?.lat != null ? file.plan : file.lat !== null ? file : null;
  viewer.place = spot ? coordinates(spot) : "";
  viewer.date = dateValue(file.plan?.taken ?? file.taken);
  $("viewer-place").value = viewer.place;
  $("viewer-date").value = viewer.date;
  if (!viewer.map) {
    viewer.map = L.map("viewer-map", { keyboard: false, worldCopyJump: true }).setView([20, 0], 1);
    background(viewer.map);
    viewer.map.on("click", (event) => {
      const { lat, lng } = event.latlng.wrap();
      $("viewer-place").value = coordinates({ lat, lon: lng });
      drawEdits();
    });
  }
  viewer.map.invalidateSize();
  const near = spot ?? file.hints.place ?? file.near?.files[0];
  viewer.path ??= L.layerGroup().addTo(viewer.map);
  if (near) viewer.map.setView([near.lat, near.lon], spot ? 13 : 10, { animate: false });
  else viewer.map.setView([20, 0], 1, { animate: false });
  drawEdits();
}

async function showPhoto() {
  const id = viewer.ids[viewer.at], mine = ++viewer.request;
  $("viewer-at").textContent = `${(viewer.at + 1).toLocaleString()} of ${viewer.ids.length.toLocaleString()}`;
  $("viewer-prev").disabled = viewer.at === 0;
  $("viewer-next").disabled = viewer.at + 1 >= viewer.ids.length;
  $("viewer-note").textContent = "";
  let file;
  try {
    ({ file } = await call(`api/file?id=${id}`));
  } catch {
    if (mine === viewer.request) $("viewer-note").textContent = "This photo can't be shown. It may have been moved or deleted since the last scan.";
    return;
  }
  if (mine !== viewer.request) return;
  const same = viewer.file?.id === file.id && viewer.file.version === file.version;
  viewer.file = file;
  showPhone(file, mine);
  if (!same) {
    $("viewer-missing").hidden = true;
    $("viewer-large").hidden = false;
    $("viewer-large").src = `${thumbUrl(file)}&large=1`;
    $("viewer-facts").replaceChildren(...rows([["Reading…", ""]]));
    $("viewer-tags").replaceChildren();
    clearTimeout(viewer.timer);
    viewer.timer = setTimeout(() => showTags(file, mine), 200); // not while someone holds the arrow key
    $("viewer-side").scrollTop = 0;
  }
  $("viewer-large").alt = file.name;
  $("viewer-name").textContent = file.name;
  $("viewer-folder").textContent = file.folder || "Top folder";
  fillEdits();
  $("viewer-state").replaceChildren(...situation(file));
  const tools = [];
  if (Object.keys(file.hints).length) tools.push(button("Use suggestion", () => useHints([file]), "Accept the suggested date or place shown below. Read the reason first. Nothing is written yet: it goes to Planned, where you press Apply."));
  tools.push(button("Bigger map…", () => openMap([file]), "Choose the place on a large map that also shows your closest matching photos. Nothing is written yet: the place goes to Planned."),
    button("Copy from…", () => openGallery([file]), "Give this photo the date or place of another one. Photos taken closest in time come first. Nothing is written yet: the change goes to Planned."));
  if (file.lat === null) tools.push(askButton(file));
  $("viewer-tools").replaceChildren(...tools);
  await showStrip(mine);
}

const clock = (text) => text.slice(11);
const phoneWords = (phone) => phone.visit ? "Your phone was staying at one place then" : `Your phone recorded a location ${phone.minutes ? `within ${phone.minutes} min of` : "in the same minute as"} this photo`;

// The phone's path on a small or large map. A click on a dot gives its place.
function drawPath(layer, { points, stays }, use) {
  const blue = "#1f6fd1";
  if (points.length > 1) L.polyline(points.map((each) => [each.lat, each.lon]), { color: blue, weight: 2, opacity: 0.6, interactive: false }).addTo(layer);
  const dot = (each, radius, words) => L.circleMarker([each.lat, each.lon], { radius, weight: 1, color: "#fff", fillColor: blue, fillOpacity: 0.9, bubblingMouseEvents: !use })
    .bindTooltip(el("span", "", words)).on("click", () => use?.(each)).addTo(layer);
  for (const each of points) dot(each, 5, `Your phone, ${each.at}`);
  for (const each of stays) dot(each, 9, `Your phone stayed here from ${each.from} to ${each.to}`);
}

async function showPhone(file, mine) {
  viewer.path?.clearLayers();
  $("viewer-phone").hidden = true;
  if (!latest.timeline || !(file.taken || file.plan?.taken)) return;
  const { around } = await call(`api/around?id=${file.id}`).catch(() => ({ around: null }));
  if (mine !== viewer.request || !around) return;
  const { phone } = around;
  $("viewer-phone").hidden = false;
  $("viewer-phone-use").hidden = !phone;
  $("viewer-phone-text").textContent = phone
    ? `${phoneWords(phone)}${phone.km === null ? "." : `, ${phone.km < 1 ? "less than 1" : Math.round(phone.km).toLocaleString()} km from the photo's place.`}${phone.far ? " The place or the date may be wrong, or someone else took it." : ""}`
    : around.whole ? "The exact time isn't certain, so this is where your phone was all that day." : "Your timeline has nothing close enough to this time.";
  $("viewer-stays").replaceChildren(...around.stays.slice(0, 8).map((each) => el("li", "", `${clock(each.from)} to ${clock(each.to)}: stayed at ${coordinates(each)}`)));
  drawPath(viewer.path, around, (each) => { $("viewer-place").value = coordinates(each); drawEdits(); });
  const seen = phone ?? around.stays[0] ?? around.points[0];
  if (!$("viewer-place").value && seen) viewer.map.setView([seen.lat, seen.lon], 12, { animate: false });
  else if (phone?.km >= 1) viewer.map.fitBounds([typedPlace() ?? [phone.lat, phone.lon], [phone.lat, phone.lon]], { maxZoom: 13, padding: [25, 25], animate: false });
}

function rows(pairs) {
  return pairs.flatMap(([name, value]) => [el("dt", "", name), el("dd", "", value)]);
}

async function showTags(file, mine) {
  let tags;
  try {
    ({ tags } = await call(`api/metadata?id=${file.id}`));
  } catch (error) {
    if (mine === viewer.request) $("viewer-facts").replaceChildren(...rows([["Not read", error.message]]));
    return;
  }
  if (viewer.file?.id !== file.id) return;
  const get = (...names) => names.map((name) => tags.find((tag) => tag.name === name)?.value).find(Boolean);
  const exposure = [get("ExposureTime") && `${get("ExposureTime")} s`, get("FNumber") && `f/${get("FNumber")}`, get("ISO") && `ISO ${get("ISO")}`,
    get("FocalLength")].filter(Boolean).join(" · ");
  const place = file.lat === null ? "None" : `${coordinates(file)}${file.placeTrust === "recorded" ? "" : " (may be set by hand)"}`;
  $("viewer-facts").replaceChildren(...rows([["Date", file.taken ?? "None"], ["Place", place], ["Camera", file.camera], ["Lens", get("LensModel", "LensID")],
    ["Exposure", exposure], ["Length", file.kind === "video" && get("Duration")], ["Size", [get("ImageSize"), get("FileSize")].filter(Boolean).join(" · ")],
    ["Title", get("Title", "ObjectName")], ["Description", get("ImageDescription", "Description", "Caption-Abstract")],
    ["Tags", get("TagsList", "HierarchicalSubject", "Subject", "Keywords")], ["Software", get("Software")]].filter(([, value]) => value)));
  $("viewer-tags").replaceChildren(...rows(tags.map((tag) => [`${tag.group}: ${tag.name}`, tag.value])));
}

// The photos around this one.
async function showStrip(mine) {
  const from = Math.max(0, Math.min(viewer.at - 6, viewer.ids.length - 13));
  const ids = viewer.ids.slice(from, from + 13);
  const missing = ids.filter((id) => !viewer.known.has(id));
  if (missing.length) {
    const { files: found } = await call("api/details", { ids: missing }).catch(() => ({ files: [] }));
    for (const file of found) viewer.known.set(file.id, file);
  }
  if (mine !== viewer.request) return;
  $("viewer-strip").replaceChildren(...ids.map((id, n) => {
    const file = viewer.known.get(id);
    const node = button("", () => go(from + n), file ? `Go to ${file.name} · ${facts(file)}` : "Go to this photo.");
    node.setAttribute("aria-pressed", String(from + n === viewer.at));
    if (file) node.append(picture(file));
    return node;
  }));
  const next = viewer.known.get(viewer.ids[viewer.at + 1]);
  if (next) new Image().src = `${thumbUrl(next)}&large=1`; // ready when you get there
}

// Typed values are never dropped or planned without a press.
function unsaved() {
  const { place, date } = edited();
  if (!place && !date) return false;
  $("viewer-note").textContent = `You changed the ${[date && "date", place && "place"].filter(Boolean).join(" and ")} of this photo. Press Save to plan or Discard first.`;
  return true;
}

function go(at) {
  if (at < 0 || at >= viewer.ids.length || at === viewer.at || unsaved()) return;
  viewer.at = at;
  showPhoto();
}

function parsePlace(text) {
  const match = text.trim().match(/^(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)$/);
  const [lat, lon] = match ? [Number(match[1]), Number(match[2])] : [NaN, NaN];
  return Math.abs(lat) <= 90 && Math.abs(lon) <= 180 ? [lat, lon] : null;
}

$("viewer-form").onsubmit = (event) => {
  event.preventDefault();
  const { place, date } = edited();
  const body = { targets: [viewer.file.id] };
  if (place) {
    const spot = typedPlace();
    if (!spot) {
      $("viewer-note").textContent = $("viewer-place").value.trim() ? "Type the place like 48.85837, 2.29448." : "The app can set a place but not remove one. Type a place or press Discard.";
      return;
    }
    body.place = { lat: spot[0], lon: spot[1], typed: true };
  }
  if (date) {
    if (!$("viewer-date").value) {
      $("viewer-note").textContent = "Fill in the whole date and time, or press Discard.";
      return;
    }
    body.date = { at: $("viewer-date").value };
  }
  if (!place && !date) return;
  $("viewer-save").disabled = true; // a second press would do it twice
  savePlan(body);
};

async function savePlan(body) {
  const typed = [$("viewer-place").value, $("viewer-date").value];
  try {
    await call("api/plan", body);
  } catch (error) {
    [$("viewer-place").value, $("viewer-date").value] = typed;
    drawEdits();
    $("viewer-note").textContent = error.message;
    return;
  }
  note = "";
  await refresh();
  await draw();
  viewer.known.clear();
  await showPhoto();
  $("viewer-note").textContent = "Saved to Planned. Open Planned and press Apply to write it into the photo.";
}

$("viewer-place").oninput = () => {
  drawEdits();
  const spot = typedPlace();
  if (spot) viewer.map.setView(spot, Math.max(viewer.map.getZoom(), 10), { animate: false });
};
$("viewer-date").oninput = drawEdits;
$("viewer-discard").onclick = () => { fillEdits(); $("viewer-note").textContent = ""; };
$("viewer-unplan").onclick = () => change("api/unplan", { targets: [viewer.file.id] }, () => "Removed from the plan. The photo was not touched.");
$("viewer-phone-use").onclick = () => usePhone([viewer.file]);
$("viewer-day").onclick = () => {
  if (unsaved()) return;
  const { file } = viewer;
  $("viewer").close();
  Object.assign(view, { name: "day", issue: "", page: 0 });
  dayView.date = (file.plan?.taken ?? file.taken).slice(0, 10);
  draw();
};
$("viewer-prev").onclick = () => go(viewer.at - 1);
$("viewer-next").onclick = () => go(viewer.at + 1);
$("viewer-large").onerror = () => { $("viewer-large").hidden = true; $("viewer-missing").hidden = false; };
$("viewer-close").onclick = () => { if (!unsaved()) $("viewer").close(); };
$("viewer").oncancel = (event) => { if (event.target === $("viewer") && unsaved()) event.preventDefault(); };
$("viewer").onclose = () => { viewer.request++; viewer.file = null; $("viewer-large").removeAttribute("src"); };
$("viewer").onkeydown = (event) => {
  if (!["ArrowLeft", "ArrowRight"].includes(event.key) || event.target.matches("input") || event.ctrlKey || event.metaKey || event.altKey) return;
  event.preventDefault();
  go(viewer.at + (event.key === "ArrowRight" ? 1 : -1));
};

/* The whole collection on one map */

const collection = { map: null, dots: null, points: [], key: null };

async function drawCollection(mine) {
  $("list").replaceChildren();
  $("pages").hidden = $("empty").hidden = true;
  $("filters").replaceChildren();
  let data;
  try {
    data = await call(`api/collection?${viewQuery()}`);
  } catch (error) {
    $("status").textContent = error.message;
    return;
  }
  if (mine !== request) return;
  if (!collection.map) {
    collection.map = L.map("collection-map", { worldCopyJump: true }).setView([20, 0], 2);
    background(collection.map, () => { $("collection-note").textContent = "The map background couldn't load. Is the internet connected?"; });
    collection.dots = L.layerGroup().addTo(collection.map);
    collection.map.on("moveend", drawDots);
    collection.map.on("contextmenu", mapMenu);
  }
  collection.map.invalidateSize();
  collection.points = data.points;
  const key = JSON.stringify([latest.folder, view.search, view.videos]);
  $("collection-count").textContent = `${files(data.points.length)} with a place${data.without ? `, ${data.without.toLocaleString()} without one and not on the map` : ""}. Planned places show up here after you apply them.`;
  if (key !== collection.key) {
    // Only when something else is shown, so the map stays put after an edit.
    collection.key = key;
    showGroup([]);
    if (data.points.length) collection.map.fitBounds(data.points.map(([, lat, lon]) => [lat, lon]), { maxZoom: 13, padding: [30, 30], animate: false });
  }
  drawDots();
  drawBar();
}

// Photos closer together than a circle is wide share one circle.
function drawDots() {
  const { map: target, dots: layer, points } = collection;
  const zoom = target.getZoom(), seen = target.getBounds().pad(0.2), groups = new Map();
  for (const point of points) {
    if (!seen.contains([point[1], point[2]])) continue;
    const at = target.project([point[1], point[2]], zoom);
    const key = `${Math.floor(at.x / 52)},${Math.floor(at.y / 52)}`;
    if (!groups.has(key)) groups.set(key, { list: [], x: 0, y: 0 });
    const group = groups.get(key);
    group.list.push(point);
    group.x += at.x;
    group.y += at.y;
  }
  layer.clearLayers();
  for (const { list, x, y } of groups.values()) {
    const size = 26 + Math.min(20, 5 * Math.log10(list.length) * 1.4);
    const icon = L.divIcon({ className: "dot", iconSize: [size, size], html: el("span", "", list.length < 10000 ? String(list.length) : `${Math.round(list.length / 1000)}k`) });
    L.marker(target.unproject([x / list.length, y / list.length], zoom), { icon, title: `${files(list.length)}. Click to see them.`, alt: files(list.length) })
      .on("click", () => {
        showGroup(list.map(([id]) => id));
        const bounds = L.latLngBounds(list.map(([, lat, lon]) => [lat, lon]));
        if (target.getBoundsZoom(bounds) > zoom && zoom < 17) target.fitBounds(bounds, { maxZoom: 17, padding: [40, 40] });
      }).addTo(layer);
  }
}

async function showGroup(ids) {
  collection.ids = ids;
  shown = [];
  $("collection-list").replaceChildren();
  $("collection-text").textContent = ids.length ? `${files(ids.length)} here, newest first.` : "Click a circle on the map to see its photos here.";
  if (ids.length) await moreOfGroup();
}

async function moreOfGroup() {
  const { ids } = collection;
  const { files: found } = await call("api/details", { ids: ids.slice(shown.length, shown.length + 60) }).catch(() => ({ files: [] }));
  if (ids !== collection.ids || view.name !== "map") return;
  shown = [...shown, ...found];
  $("collection-list").querySelector(".more")?.remove();
  $("collection-list").append(...found.map((file) => tile(file, () => openViewer(ids, file.id))));
  if (found.length && shown.length < ids.length) {
    const node = button("Show more", () => { node.disabled = true; moreOfGroup(); }, "Load the next photos from this spot.");
    node.className = "more";
    $("collection-list").append(node);
  }
  drawBar();
}

/* Day check: one day's photos beside the phone's path */

const dayView = { date: "", data: null, map: null, layer: null, shown: null };

async function drawDay(mine) {
  $("list").replaceChildren();
  $("pages").hidden = $("empty").hidden = true;
  $("filters").replaceChildren();
  let data;
  try {
    data = await call(`api/day?date=${dayView.date}`);
  } catch (error) {
    $("status").textContent = error.message;
    return;
  }
  if (mine !== request) return;
  Object.assign(dayView, { data, date: data.date });
  shown = data.files;
  for (const file of shown) if (selected.has(file.id)) selected.set(file.id, file);
  $("day-date").value = data.date;
  for (const name of ["previous", "next", "previousOdd", "nextOdd"]) {
    $(`day-${name}`).disabled = !data[name];
    $(`day-${name}`).onclick = () => { dayView.date = data[name]; draw(); };
  }
  const far = shown.filter((file) => file.phone?.far).length, bare = shown.filter((file) => !placeOf(file)).length;
  $("day-text").textContent = [`${files(data.total)} on ${data.date}.`, data.total > shown.length && `The first ${shown.length} are shown.`,
    !data.timeline ? "Add your Google Timeline at the top to compare them with your phone."
    : !data.track.points.length ? "Your timeline has nothing for this day." : far ? `${far} more than 50 km from your phone.` : "None is far from your phone.",
    bare && `${bare} without a place.`].filter(Boolean).join(" ");
  $("day-list").replaceChildren(...shown.map((file) => tile(file, () => openViewer(shown.map((each) => each.id), file.id))));
  if (!dayView.map) {
    dayView.map = L.map("day-map", { worldCopyJump: true }).setView([20, 0], 2);
    background(dayView.map);
    dayView.layer = L.layerGroup().addTo(dayView.map);
    dayView.map.on("contextmenu", mapMenu);
  }
  dayView.map.invalidateSize();
  dayView.layer.clearLayers();
  drawPath(dayView.layer, data.track);
  const spots = [...data.track.points, ...data.track.stays].map((each) => [each.lat, each.lon]);
  const stacked = new Map();
  for (const file of shown) {
    const place = placeOf(file);
    if (!place) continue;
    spots.push([place.lat, place.lon]);
    if (file.phone?.far) L.polyline([[place.lat, place.lon], [file.phone.lat, file.phone.lon]], { color: "#c2261a", weight: 2, dashArray: "6 6", interactive: false }).addTo(dayView.layer);
    // Photos from one spot are fanned out a little, so each can be reached.
    const key = coordinates(place), n = stacked.get(key) ?? 0;
    stacked.set(key, n + 1);
    const state = file.plan?.lat != null ? " planned" : file.phone?.far ? " far" : "";
    const icon = L.divIcon({ className: `shot${state}`, iconSize: [44, 44], iconAnchor: [22 - (n % 8) * 12, 22 - Math.floor(n / 8) * 12], html: picture(file) });
    L.marker([place.lat, place.lon], { icon, draggable: true, title: `${file.name} · ${file.taken}`, alt: file.name })
      .on("click", () => openViewer(shown.map((each) => each.id), file.id))
      .on("contextmenu", (event) => { L.DomEvent.stop(event); photoMenu(event.originalEvent, file); })
      .on("dragend", (event) => { const { lat, lng } = event.target.getLatLng().wrap(); putHere([file], lat, lng); })
      .addTo(dayView.layer);
  }
  if (dayView.shown !== data.date && spots.length) dayView.map.fitBounds(spots, { maxZoom: 14, padding: [40, 40], animate: false });
  dayView.shown = data.date;
  drawBar();
}

const placeOf = (file) => file.plan?.lat != null ? file.plan : file.lat !== null ? file : null;
$("day-date").onchange = () => { if ($("day-date").value) { dayView.date = $("day-date").value; draw(); } };

/* Right-click: fix the photo under the pointer, or all selected ones if it is among them */

const usePhone = (group) => change("api/plan-phone", { targets: group.map((file) => file.id) },
  ({ planned, skipped }) => `Planned your phone's place for ${files(planned)}.${skipped ? ` ${files(skipped)} had no match in your timeline.` : ""} Open Planned to review and write.`);
const putHere = (group, lat, lon) => change("api/plan", { targets: group.map((file) => file.id), place: { lat, lon } },
  (result) => `Planned the new place for ${files(result.planned)}. Open Planned to review and write, or remove it from the plan.`);

function closeMenu() {
  if ($("menu").matches(":popover-open")) $("menu").hidePopover();
}

function openMenu(event, title, items) {
  event.preventDefault();
  hideHint();
  $("menu").replaceChildren(el("p", "", title), ...items.filter(Boolean).map(([text, action, hint]) => {
    const node = button(text, () => { closeMenu(); action(); }, hint);
    node.setAttribute("role", "menuitem");
    return node;
  }));
  $("menu").showPopover();
  const size = $("menu").getBoundingClientRect();
  $("menu").style.left = `${Math.max(8, Math.min(event.clientX, innerWidth - size.width - 8))}px`;
  $("menu").style.top = `${Math.max(8, Math.min(event.clientY, innerHeight - size.height - 8))}px`;
  $("menu").querySelector("button")?.focus({ preventScroll: true, focusVisible: false });
}

function photoMenu(event, file) {
  const group = selected.has(file.id) ? [...selected.values()] : [file], one = group.length === 1;
  openMenu(event, one ? file.name : `${files(group.length)} selected`, [
    one && ["View and edit", () => view.name === "map" ? openViewer(collection.ids, file.id) : view.name === "day" ? openViewer(shown.map((each) => each.id), file.id) : browse(file), "See this photo large with all its metadata, and change its date or place there."],
    group.some((each) => Object.keys(each.hints).length) && ["Use suggestion", () => useHints(group), "Accept the suggested date and place. Nothing is written yet: it goes to Planned."],
    latest.timeline && ["Use phone's place", () => usePhone(group), "Plan the place where your phone was when each photo was taken. Nothing is written yet: it goes to Planned."],
    ["Pick on map…", () => openMap(group), "Choose the place on a map. Nothing is written yet: it goes to Planned."],
    ["Copy from another photo…", () => openGallery(group), "Take the date or place of another photo, closest in time first. Nothing is written yet: it goes to Planned."],
    one && copyable(file) && ["Copy to others", () => copy(file), "Copy this photo's date and place. Then select other photos and press Paste."],
    group.some((each) => each.plan) && ["Remove from plan", () => change("api/unplan", { targets: group.map((each) => each.id) }, (result) => `Removed the plan for ${files(result.removed)}.`), "Cancel the planned changes. The photo files are not touched."],
    [selected.has(file.id) ? "Unselect" : "Select", () => pick(file, !selected.has(file.id), false), "Select photos to fix several together, then right-click one of them."],
  ]);
}

function mapMenu({ originalEvent, latlng }) {
  const { lat, lng } = latlng.wrap(), group = targets();
  openMenu(originalEvent, coordinates({ lat, lon: lng }), [
    group.length ? [`Put ${files(group.length)} here`, () => putHere(group, lat, lng), "Plan this spot as the place of the selected photos. Nothing is written yet: it goes to Planned."] : null,
    ["Copy this place", () => {
      copied = { name: "the map", lat, lon: lng, taken: null };
      $("use-place").checked = true;
      $("use-date").checked = false;
      note = "";
      drawBar();
    }, "Copy this spot. Then select photos and press Paste."],
  ]);
}

document.addEventListener("contextmenu", (event) => {
  const node = event.target.closest?.("article[data-id]");
  const file = node && shown.find((each) => each.id === Number(node.dataset.id));
  if (file) photoMenu(event, file);
});
document.addEventListener("pointerdown", (event) => { if (!event.target.closest?.("#menu")) closeMenu(); }, true);
document.addEventListener("scroll", closeMenu, true);
document.addEventListener("keydown", (event) => {
  if (!$("menu").matches(":popover-open")) return;
  const items = [...$("menu").querySelectorAll("button")], at = items.indexOf(document.activeElement);
  if (event.key === "Escape") closeMenu();
  else if (event.key === "ArrowDown") items[(at + 1) % items.length].focus();
  else if (event.key === "ArrowUp") items[(at + items.length - 1) % items.length].focus();
  else return;
  event.preventDefault();
  event.stopPropagation();
}, true);

async function quitText() {
  if (!latest?.portable) return "Your records and planned changes are kept. Start it again from your app menu, or with start.sh.";
  const { planned, undo, aside } = await call("api/session");
  return ["Quitting clears this session: scans, planned changes, undo history and Google Timeline.",
    planned && `${files(planned)} with planned changes will not be written.`,
    undo && `Changes already applied to ${files(undo)} stay, but you can no longer undo them. To undo them, go to History first.`,
    aside && `${files(aside)} that you moved out will be saved in the folder "Set aside", so nothing is deleted.`,
  ].filter(Boolean).join(" ");
}

$("quit").onclick = async () => confirmThen("Quit PhotoTagger?", await quitText(), "Quit", async () => {
  const { aside } = await call("api/quit", {});
  clearTimeout(refresh.timer);
  document.body.replaceChildren(el("h1", "", "PhotoTagger has stopped"), el("p", "", `${aside ? `The copies you moved out are in ${aside}. ` : ""}You can close this tab.`));
});

/* Folder picker */

let folderHere = null;

async function openFolder(path) {
  $("folder-error").hidden = true;
  try {
    const data = await call(`api/folders?${new URLSearchParams({ path })}`);
    folderHere = data.path;
    $("folder-path").value = data.path;
    const rows = data.folders.map((name) => button(`📁 ${name}`, () => openFolder(`${data.path.replace(/\/$/, "")}/${name}`), `Look inside the folder ${name}. This does not scan anything yet.`));
    if (data.parent) rows.unshift(button("⬆ Up one folder", () => openFolder(data.parent), `Go up to ${data.parent}. This does not scan anything yet.`));
    if (!data.folders.length) rows.push(el("p", "", "No folders inside this one."));
    $("folder-list").replaceChildren(...rows);
    $("folder-drives").replaceChildren(...data.drives.map((each) => button(each.name, () => openFolder(each.path), `Go to ${each.path}. This does not scan anything yet.`)));
    drawLibraries(data.libraries);
    return true;
  } catch (error) {
    $("folder-error").textContent = error.message;
    $("folder-error").hidden = false;
    return false;
  }
}

function drawLibraries(libraries) {
  const inside = (each) => folderHere.startsWith(`${each.path.replace(/\/$/, "")}/`);
  const outer = libraries.filter((each) => each.complete && inside(each)).sort((a, b) => a.path.length - b.path.length)[0];
  const own = libraries.find((each) => each.path === folderHere && (each.planned || each.undo));
  $("folder-inside").hidden = !outer;
  $("folder-inside").textContent = !outer ? ""
    : own ? `This folder is inside ${outer.path}, but it has its own planned changes or undo history. So it opens on its own, and suggestions use only the photos in it. Open ${outer.path} to use all of them.`
    : `This folder is inside ${outer.path}, which you already scanned. You will see only this folder, and suggestions use all of ${outer.path}.`;
  $("folder-known").hidden = !libraries.length;
  $("folder-libraries").replaceChildren(...libraries.map((each) => {
    const row = el("div", "known");
    const parts = [files(each.files), each.planned && `${each.planned} planned`, each.undo && `${each.undo} can be undone`, each.current && "open now"];
    row.append(el("span", "", `${each.path} · ${parts.filter(Boolean).join(" · ")}`));
    if (!each.current) row.append(button("Open", () => useFolder(each.path), "Switch to this folder. Its records and planned changes are still there, and a quick scan looks for new photos."));
    if (!latest?.portable) row.append(button("Remove records…", () => {
      $("folder-dialog").close();
      const lost = [each.planned && `${files(each.planned)} with planned changes`, each.undo && `undo for ${files(each.undo)}`].filter(Boolean).join(" and ");
      confirmThen("Remove this folder's records?",
        `This removes what the app remembers about ${each.path}. Your photos aren't touched.${lost ? ` You lose ${lost}.` : ""}${each.undo ? " The untouched files stay in the app's data folder." : ""} If you scan the folder again, every photo in it counts as existing.`,
        "Remove records", async () => { await call("api/forget", { path: each.path }); latest = null; });
    }, "Make the app forget this folder: its scan, previews, planned changes and undo history. Your photos are not touched. You are asked to confirm first, because this can't be undone."));
    return row;
  }));
}

async function useFolder(path) {
  try {
    await call("api/library", { path });
    $("folder-dialog").close();
    Object.assign(view, { name: "new", issue: "", search: "", page: 0 });
    $("search").value = "";
    clearAll();
    latest = null;
    await refresh();
  } catch (error) {
    $("folder-error").textContent = error.message;
    $("folder-error").hidden = false;
  }
}

async function chooseFolder() {
  $("folder-cancel").hidden = !latest?.library;
  if (!$("folder-dialog").open) $("folder-dialog").showModal();
  if (!await openFolder(latest?.folder || "~/Pictures")) await openFolder("~");
}

$("folder").onclick = chooseFolder;
$("folder-cancel").onclick = () => $("folder-dialog").close();
$("folder-dialog").oncancel = (event) => { if (!latest?.library) event.preventDefault(); };
$("folder-form").onsubmit = (event) => { event.preventDefault(); openFolder($("folder-path").value); };
$("folder-use").onclick = async () => {
  // Use what is typed, even if "Go" wasn't pressed.
  if ($("folder-path").value !== folderHere && !await openFolder($("folder-path").value)) return;
  await useFolder(folderHere);
};

/* Map */

let map = null;
let dots = null;
let pin = null;
let point = null; // { lat, lon, file }. file is set when it is a photo's own place.
let mapFor = []; // the photos that get the place

function setPoint(lat, lon, file = null) {
  point = { lat, lon, file };
  pin ??= L.circleMarker([lat, lon], { radius: 11, weight: 4, color: "#fff", fillColor: "#c2261a", fillOpacity: 1 }).addTo(map);
  pin.setLatLng([lat, lon]).bringToFront();
  $("map-text").value = coordinates(point);
  $("map-use").disabled = false;
  $("map-note").textContent = "";
  for (const node of $("map-matches").children) node.setAttribute("aria-pressed", String(Number(node.dataset.id) === file));
}

function clearPoint() {
  point = null;
  pin?.remove();
  pin = null;
  $("map-text").value = "";
  $("map-use").disabled = true;
}

// Start at the places of the photos closest in time, or in the same folder.
async function showMatches() {
  const { files: found } = await call("api/candidates", { targets: mapFor.map((file) => file.id), place: true, sort: "time" });
  const matches = found.filter((file) => file.near).slice(0, 12);
  $("map-matches").replaceChildren(...matches.map((file) => {
    const node = button("", () => { setPoint(file.lat, file.lon, file.id); map.setView([file.lat, file.lon], Math.max(map.getZoom(), 13)); }, `${file.folder ? `${file.folder}/` : ""}${file.name} · ${facts(file)}. Click to put the pin where this photo was taken.`);
    node.dataset.id = file.id;
    node.append(picture(file), el("span", "", file.apart ?? "Same folder"));
    return node;
  }));
  for (const file of matches)
    L.circleMarker([file.lat, file.lon], { radius: 8, weight: 2, color: "#fff", fillColor: "#e08a00", fillOpacity: 1, bubblingMouseEvents: false })
      .bindTooltip(el("span", "", `${file.name} · ${file.apart ?? "same folder"}`)).on("click", () => setPoint(file.lat, file.lon, file.id)).addTo(dots);
  const hint = mapFor.length === 1 ? mapFor[0].hints.place : null;
  if (!matches.length && !hint) return false;
  const best = hint ? { ...hint, id: hint.sources[0]?.id } : matches[0];
  setPoint(best.lat, best.lon, best.id);
  map.setView([best.lat, best.lon], 13);
  $("map-start").textContent = `The pin starts at ${hint ? "the suggested place" : "your closest match"}. Click another match, an orange or green dot, or anywhere on the map to move it.`;
  return true;
}

function background(target, failed = () => {}) {
  L.tileLayer(latest.tiles, {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap contributors</a>',
  }).on("tileerror", failed).addTo(target);
}

async function openMap(group) {
  mapFor = group;
  $("map-use").textContent = group.length ? `Plan for ${files(group.length)}` : "Copy this place";
  $("map-start").textContent = "Click the map, or click a dot to reuse a place from your photos.";
  $("map-matches").replaceChildren();
  clearPoint();
  $("map-note").textContent = "";
  $("map-dialog").showModal();
  if (!map) {
    // Canvas keeps thousands of dots quick.
    map = L.map("map", { preferCanvas: true, worldCopyJump: true }).setView([20, 0], 2);
    background(map, () => { $("map-note").textContent = "The map background couldn't load. Is the internet connected?"; });
    map.on("click", (event) => {
      const spot = event.latlng.wrap();
      setPoint(spot.lat, spot.lng);
    });
    dots = L.layerGroup().addTo(map);
  }
  map.invalidateSize();
  try {
    const { places } = await call("api/places");
    dots.clearLayers();
    for (const place of places) {
      const tip = el("span", "", `${files(place.n)}, e.g. in ${place.folder || "the top folder"}`);
      L.circleMarker([place.lat, place.lon], { radius: 6, weight: 1, color: "#fff", fillColor: "#17624a", fillOpacity: 0.85, bubblingMouseEvents: false })
        .bindTooltip(tip)
        .on("click", () => setPoint(place.lat, place.lon))
        .addTo(dots);
    }
    if (group.length && await showMatches()) return;
    const near = copied?.lat != null ? copied : group.find((file) => file.lat !== null);
    if (near) map.setView([near.lat, near.lon], 13);
    else if (places.length) map.fitBounds(places.map((place) => [place.lat, place.lon]), { maxZoom: 13 });
  } catch (error) {
    $("map-note").textContent = error.message;
  }
}

$("map-open").onclick = () => openMap(targets());
$("map-cancel").onclick = () => $("map-dialog").close();
$("map-form").onsubmit = (event) => {
  event.preventDefault();
  const spot = parsePlace($("map-text").value);
  if (!spot) {
    $("map-note").textContent = "Type it like 48.85837, 2.29448.";
    return;
  }
  const [lat, lon] = spot;
  setPoint(lat, lon);
  map.setView([lat, lon], Math.max(map.getZoom(), 13));
};
$("map-use").onclick = () => {
  if (mapFor.length) {
    $("map-dialog").close();
    const place = point.file ? { file: point.file } : { lat: point.lat, lon: point.lon };
    for (const file of mapFor) selected.delete(file.id);
    change("api/plan", { targets: mapFor.map((file) => file.id), place },
      (result) => `Planned the place for ${files(result.planned)}. Open Planned to review and write.`);
    return;
  }
  copied = { name: "the map", lat: point.lat, lon: point.lon, taken: null };
  $("use-place").checked = true;
  $("use-date").checked = false;
  note = "";
  $("map-dialog").close();
  drawBar();
};
$("photo-close").onclick = () => $("photo-dialog").close();

/* Keeping up with the server */

async function refresh() {
  let wait = 30000;
  try {
    const before = latest;
    latest = await call(`api/summary${view.videos ? "?videos=1" : ""}`);
    $("status").textContent = statusText(latest);
    $("scan").disabled = $("rescan").disabled = $("folder").disabled = $("timeline").disabled = latest.scanning || latest.writing;
    $("work").hidden = $("where").hidden = !latest.library;
    $("where-path").textContent = $("first-path").textContent = latest.folder ?? "";
    $("where-more").textContent = latest.folder === latest.library ? "" : `. Suggestions use all of ${latest.library}`;
    $("first").hidden = !latest.library || latest.baseline || latest.scanning;
    $("first-start").textContent = latest.stopped ? "Continue first scan" : "Yes, start first scan";
    $("first-start").disabled = false;
    $("scan").hidden = $("rescan").hidden = !latest.baseline || latest.scanning;
    $("stop").hidden = $("progress").hidden = !latest.scanning;
    $("stop").disabled = latest.stopping;
    if (["reading", "comparing"].includes(latest.scan.step) && latest.scan.total) {
      $("progress").max = latest.scan.total;
      $("progress").value = latest.scan.done;
    } else $("progress").removeAttribute("value"); // moving bar: the total isn't known
    $("folder").textContent = latest.library ? "Change folder" : "Choose folder";
    if (latest.library) {
      for (const name of ["new", "existing"])
        $(`n-${name}`).textContent = latest.counts[name].flagged.toLocaleString();
      $("n-all").textContent = (latest.counts.new.total + latest.counts.existing.total).toLocaleString();
      $("n-planned").textContent = latest.planned.toLocaleString();
      if (latest.scanning || latest.writing) wait = 1000;
      // After the very first scan nothing is New, so show what it found.
      if (before && !before.baseline && latest.baseline) view.name = "existing";
      if (!before || before.lastScan !== latest.lastScan || before.writing !== latest.writing || before.scanning !== latest.scanning) await draw();
    } else if (!before) chooseFolder();
  } catch (error) {
    $("status").textContent = error.message;
  }
  clearTimeout(refresh.timer);
  refresh.timer = setTimeout(refresh, wait);
}

function turn(step) {
  view.page += step;
  draw();
  scrollTo(0, 0);
}
$("prev").onclick = () => turn(-1);
$("next").onclick = () => turn(1);
async function control(node, url, body) {
  node.disabled = true;
  await call(url, body).catch((error) => { $("status").textContent = error.message; });
  refresh();
}
$("scan").onclick = () => control($("scan"), "api/scan", {});
$("first-start").onclick = () => control($("first-start"), "api/scan", {});
$("first-change").onclick = chooseFolder;
$("rescan").onclick = () => control($("rescan"), "api/scan", { everything: true });
$("stop").onclick = () => control($("stop"), "api/stop", {});
$("search").oninput = () => {
  clearTimeout(draw.timer);
  draw.timer = setTimeout(() => { view.search = $("search").value; view.page = 0; draw(); }, 250);
};
$("videos").onclick = async () => {
  Object.assign(view, { videos: !view.videos, page: 0 });
  await refresh();
  draw();
};
for (const node of document.querySelectorAll("nav [data-view]"))
  node.onclick = () => { Object.assign(view, { name: node.dataset.view, issue: "", page: 0 }); draw(); };
refresh();
