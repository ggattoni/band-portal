// Gig and setlist editors replace the main content after each save.
document.documentElement.classList.add("js"); // shows the handles

const list = () => document.querySelector("[data-entries]");

let waiting = 0; // outstanding saves, including queued moves
let refusals = 0;
let queue = Promise.resolve();
let uncertainDivider = null;
let editorPath = document.querySelector("[data-editor-path]")?.dataset.editorPath ?? location.pathname;
let editorPosition = history.state?.editorPosition ?? 0;

function drafts() {
  const gig = document.querySelector("[data-gig]");
  const baseline = gig && JSON.parse(gig.dataset.gig);
  return [...document.querySelectorAll("[data-save] [name]:not([type=hidden], [name=separate], [name=overwrite])")]
    .filter((field) => field.type === "checkbox"
      ? field.checked !== field.defaultChecked
      : field.value !== (baseline?.[field.name] ?? field.dataset.unsaved ?? field.defaultValue));
}

function hasRecovery() {
  return document.querySelector("[data-lost]:not([hidden])") !== null;
}

function pendingDivider() {
  const form = document.querySelector('form[action$="/dividers"]');
  return form && (form.elements.submission.value === uncertainDivider || form.querySelector("[data-separate]"))
    ? form : null;
}

function focusAlert(box) {
  box.tabIndex = -1;
  box.focus({ preventScroll: true });
  box.scrollIntoView({ block: "center" });
}

function warn(message) {
  const box = document.querySelector("[data-save-error]");
  box.textContent = message;
  box.hidden = false;
  focusAlert(box);
}

function blockWhileSaving(event) {
  if (!waiting) return false;
  event.preventDefault();
  warn(_("Wait for the save to finish, then try again."));
  return true;
}

function canonical(url) {
  for (const key of ["done", "added", "saved", "gig"]) url.searchParams.delete(key);
  return url;
}

if (document.querySelector("[data-save-error]")) {
  const initial = new URL(location.href);
  initial.pathname = editorPath;
  if (initial.searchParams.has("done")) canonical(initial);
  history.replaceState({ ...history.state, editorPosition }, "", initial);
  const refusal = document.querySelector("main [role=alert]:not([hidden])");
  if (refusal) focusAlert(refusal);
  let leaving = false;
  window.addEventListener("popstate", (event) => {
    // Fragment navigation can create an entry without application state.
    const position = event.state?.editorPosition;
    if (location.pathname === editorPath) {
      editorPosition = position ?? editorPosition + 1;
      if (position == null) history.replaceState({ ...event.state, editorPosition }, "");
      return;
    }
    if (waiting || ((drafts().length || hasRecovery() || pendingDivider())
        && !confirm(_("Discard the other unsaved text on this page?")))) {
      const delta = editorPosition - position;
      if (Number.isInteger(delta) && delta !== 0) history.go(delta);
      else history.replaceState({ editorPosition }, "", editorPath);
      return;
    }
    leaving = true;
    location.reload();
  });
  for (const type of ["click", "auxclick"]) {
    document.addEventListener(type, (event) => {
      if (event.target.closest("a[href]")) blockWhileSaving(event);
    });
  }
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (event.defaultPrevented) return;
    if (drag) {
      event.preventDefault();
      return;
    }
    if (form.matches("[data-move]")) return;
    if (blockWhileSaving(event)) return;
    const pending = pendingDivider();
    const inEditor = form.matches("[data-save]") || (pending && form.matches("[data-remove]"));
    const retained = inEditor && pending;
    const other = drafts().some((field) => field.form !== form && field.form !== retained);
    if ((other || hasRecovery() || (pending && !inEditor))
        && !confirm(_("Discard the other unsaved text on this page?"))) {
      event.preventDefault();
      return;
    }
    if (inEditor) {
      event.preventDefault();
      save(form);
    } else {
      leaving = true;
    }
  });
  window.addEventListener("pageshow", () => { leaving = false; });
  window.addEventListener("beforeunload", (event) => {
    if (!leaving && (waiting || drafts().length || hasRecovery() || pendingDivider())) {
      event.preventDefault();
      event.returnValue = true;
    }
  });
}

async function postEditor(form, body) {
  const progress = document.querySelector("[data-saving]");
  const expired = document.querySelector("[data-session-expired]");
  expired.hidden = true;
  document.querySelector("main [role=status]:not([data-saving])")?.remove();
  document.querySelector("[data-save-error]").hidden = true;
  progress.hidden = false;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 30_000);
  let response, html;
  try {
    response = await fetch(form.action, {
      method: "POST", body, signal: controller.signal, headers: { "X-Editor": "1" },
    });
    html = await response.text();
  } catch (error) {
    if (!controller.signal.aborted && !(error instanceof TypeError)) throw error;
    throw new Error(controller.signal.aborted
      ? _("The save timed out. Check whether it was saved before trying again.")
      : _("The connection was lost. Check whether it was saved before trying again."));
  } finally {
    clearTimeout(timer);
    progress.hidden = true;
  }
  const url = new URL(response.url);
  if (url.pathname === "/login") {
    expired.hidden = false;
    focusAlert(expired);
    return null;
  }
  const page = new DOMParser().parseFromString(html, "text/html");
  const main = page.querySelector("main");
  const editor = main?.querySelector("[data-lost][data-version]");
  const gig = form.matches("[data-gig]") && main?.querySelector("[data-gig]");
  const refusedCreation = !response.ok && form.matches("[data-create]") && main?.querySelector("[data-create]");
  if (response.status >= 500 || (!response.ok && response.redirected) || (!editor && !gig && !refusedCreation)) {
    throw new Error(main?.querySelector("h1")?.textContent || _("That didn't work. Try again."));
  }
  if (response.ok && form.matches("[data-gig]")) {
    const version = gig ? gig.elements.version?.value : editor.dataset.gigVersion;
    if (version !== url.searchParams.get("saved")) {
      throw new Error(_("The gig changed again after saving. Copy your details before reloading."));
    }
  }
  return { main, editor, url, title: page.title, ok: response.ok };
}

// A second write can replace the saved text between the POST and its redirected GET.
function stillSaved(form, field, result) {
  const added = result.url.searchParams.get("added");
  const target = form.matches("[data-create]") ? 'form[action$="/rename"]'
    : added ? `#entry-${added} [data-save]` : `form[action="${form.getAttribute("action")}"]`;
  const fresh = result.main.querySelector(target)?.elements[field.name];
  // Match Python str.split(): Unicode whitespace plus the four ASCII separators.
  const words = field.value.split(/[\p{White_Space}\u001c-\u001f]+/u).filter(Boolean);
  const expected = field.tagName === "TEXTAREA" && words.length ? field.value : words.join(" ");
  return fresh?.value === expected;
}

function updateHistory(url) {
  canonical(url);
  if (url.pathname === editorPath) {
    history.replaceState(history.state, "", url);
  } else {
    editorPosition += 1;
    history.pushState({ editorPosition }, "", url);
    editorPath = url.pathname;
  }
}

function checkSelection(selected, main) {
  const present = new Set([...main.querySelectorAll("[data-song]")].map((row) => row.dataset.song));
  if (selected.every((box) => present.has(box.value))) return true;
  for (const box of document.querySelectorAll("[data-picker] [name=song]")) {
    const added = present.has(box.value);
    box.defaultChecked = added;
    box.checked = added || selected.includes(box);
    box.disabled = added;
    box.closest("label").querySelector("[data-there]").hidden = !added;
  }
  const search = document.querySelector("[data-search] input");
  search.value = "";
  search.dispatchEvent(new Event("input"));
  warn(_("The setlist changed again. Review the missing songs before adding them again."));
  return false;
}

// Keep the original form until we have a saved page or a refused form with its text.
async function save(form) {
  const current = form.closest("main");
  const row = form.matches("[data-remove]") ? null : form.closest("li");
  const body = new URLSearchParams(new FormData(form));
  const selected = [...form.querySelectorAll("[name=song]:checked:enabled")];
  const fields = current.querySelectorAll("[data-save] input:not([type=checkbox]), [data-save] textarea");
  const controls = current.querySelectorAll("button:enabled, [data-save] select:enabled, [data-save] input[type=checkbox]:enabled");
  waiting += 1;
  for (const field of fields) field.readOnly = true;
  for (const control of controls) control.disabled = true;
  // The POST can commit even if its redirected GET never returns a usable editor.
  const isDivider = form.matches('form[action$="/dividers"]');
  const previousDivider = uncertainDivider;
  if (isDivider) uncertainDivider = form.elements.submission.value;
  try {
    const result = await postEditor(form, body);
    if (!result) return;
    if (result.ok && form.matches("[data-picker]") && !checkSelection(selected, result.main)) return;
    const field = form.querySelector("[name=text], [name=name]");
    const superseded = result.ok && field && !form.matches("[data-gig]") && !stillSaved(form, field, result);
    if (!result.ok && result.editor && field) restoreDraft(result.main, field);
    if (!isDivider && result.editor) {
      const divider = pendingDivider();
      if (divider) restoreDivider(result.main, divider);
    }
    current.replaceWith(document.adoptNode(result.main));
    // A rejected retry doesn't settle an earlier attempt with the same ID.
    if (isDivider) uncertainDivider = result.ok ? null : previousDivider;
    document.title = result.title;
    if (result.ok) {
      if (row) result.url.hash = row.id;
      updateHistory(result.url);
    } else {
      const alert = result.main.querySelector('[role="alert"]:not([hidden])');
      if (alert) focusAlert(alert);
      return;
    }
    if (superseded) {
      result.main.querySelector("[role=status]:not([data-saving])")?.remove();
      result.editor.querySelector("textarea").value = field.value;
      result.editor.hidden = false;
      warn(_("Your change was saved, but the setlist changed again. Review it before retrying."));
      return;
    }
    const target = result.ok && row ? document.getElementById(row.id) : result.main;
    target?.scrollIntoView();
  } catch (error) {
    warn(error.message);
  } finally {
    for (const field of fields) field.readOnly = false;
    for (const control of controls) control.disabled = control.defaultChecked === true;
    waiting -= 1;
  }
}

function reviewOverwrite(form, field, saved, previous) {
  const existing = form.querySelector("[data-review]");
  if (existing) {
    syncReview(existing, field, saved);
    return;
  }
  const review = document.createElement("div");
  review.className = "rounded-xl bg-danger-soft p-4";
  review.dataset.review = "";
  const value = document.createElement("p");
  value.className = "whitespace-pre-wrap wrap-anywhere";
  value.textContent = saved || _("(empty)");
  const label = document.createElement("label");
  const check = document.createElement("input");
  check.type = "checkbox";
  check.name = "overwrite";
  check.value = form.elements.version.value;
  form.elements.version.value = previous.elements.version.value;
  form.elements.baseline?.remove();
  label.append(check, " ", _("Overwrite this saved value with my draft"));
  review.append(_("Someone changed this field. Saved value:"), value, label);
  form.querySelector("button").before(review);
  syncReview(review, field, saved);
}

function syncReview(review, field, saved) {
  const check = review.querySelector("input");
  function sync() {
    check.checked = false;
    check.required = field.value !== saved;
    review.hidden = !check.required;
  }
  field.addEventListener("input", sync);
  sync();
}

for (const review of document.querySelectorAll("[data-review]")) {
  const field = review.closest("form").querySelector("[data-unsaved]");
  syncReview(review, field, field.dataset.unsaved);
}

// Refusals and moves both replace the form, including its saved baseline.
function restoreDraft(main, field) {
  const form = main.querySelector(`form[action="${field.form.getAttribute("action")}"]`);
  if (!form) return false;
  const fresh = form.elements[field.name];
  const saved = fresh.dataset.unsaved ?? fresh.defaultValue;
  fresh.value = field.value;
  if (form.querySelector("[data-review]") || saved !== (field.dataset.unsaved ?? field.defaultValue) || field.form.querySelector("[data-review]")) {
    reviewOverwrite(form, fresh, saved, field.form);
  }
  form.closest("details")?.setAttribute("open", "");
  return true;
}

// An unrelated save isn't a new divider submission, even when the text is empty.
function restoreDivider(main, divider) {
  const fresh = main.querySelector('form[action$="/dividers"]');
  fresh.elements.submission.value = divider.elements.submission.value;
  fresh.elements.text.value = divider.elements.text.value;
  const separate = divider.querySelector("[data-separate]");
  if (separate) {
    const link = separate.querySelector("a");
    if (link && !main.querySelector(link.hash)) link.remove();
    fresh.querySelector("button").before(separate);
  }
}

// After a move, keep drafts, including previously refused text and removed entries.
function show(main) {
  const divider = document.querySelector('form[action$="/dividers"]');
  const typed = drafts().filter((field) => field.form !== divider);
  restoreDivider(main, divider);
  const lost = document.querySelector("[data-lost]");
  const texts = lost && !lost.hidden ? [lost.querySelector("textarea").value] : [];
  const open = [...document.querySelectorAll("main li details[open]")].map((one) => one.closest("li").id);
  document.querySelector("main").replaceWith(document.adoptNode(main));
  for (const id of open) document.getElementById(id)?.querySelector("details").setAttribute("open", "");
  for (const field of typed) {
    if (!restoreDraft(main, field) && field.value.trim()) texts.push(field.value);
  }
  const box = main.querySelector("[data-lost]");
  if (texts.length) {
    box.querySelector("textarea").value = texts.join("\n\n");
    box.hidden = false;
  }
}

// Save a move. `aim` gives the new number of the entry from the current order.
function move(id, aim, { step = 0, undo = () => {} } = {}) {
  waiting += 1;
  const before = refusals;
  queue = queue.then(async () => {
    if (refusals !== before) return; // aimed at a list that has changed since
    const row = document.getElementById(id);
    if (!row) return; // removed by someone else
    const to = aim([...list().children].map((one) => one.id));
    if (to < 0 || to >= list().children.length) return;
    const form = row.querySelector("[data-move]");
    const version = form.elements.version.value;
    const top = row.getBoundingClientRect().top;
    try {
      const result = await postEditor(form, new URLSearchParams({ version, to }));
      if (!result) {
        refusals += 1;
        undo();
        return;
      }
      show(result.main);
      document.title = result.title;
      if (!result.ok) {
        refusals += 1;
        const alert = document.querySelector("main [role=alert]:not([hidden])");
        if (alert) focusAlert(alert);
      } else if (Number(result.editor.dataset.version) !== Number(version) + 1) {
        // A second write landed between the POST and its redirected GET.
        refusals += 1;
        warn(_("The setlist changed again. Check the order before moving more songs."));
      } else if (step) {
        // Keep it under the finger, for the next tap.
        const moved = document.getElementById(id);
        scrollBy(0, moved.getBoundingClientRect().top - top);
        const [up, down] = moved.querySelectorAll("[data-move] button");
        const same = step < 0 ? up : down;
        (same.disabled ? (same === up ? down : up) : same).focus({ preventScroll: true });
      }
    } catch (error) {
      refusals += 1;
      undo();
      warn(error.message);
    }
  }).finally(() => { waiting -= 1; });
}

document.addEventListener("submit", (event) => {
  const form = event.target.closest("[data-move]");
  if (!form || event.defaultPrevented) return;
  event.preventDefault();
  const { id } = form.closest("li");
  const step = event.submitter === form.querySelector("button") ? -1 : 1;
  move(id, (order) => order.indexOf(id) + step, { step });
});

// Dragging. The others move around the dragged entry: moving the entry itself in the
// document would end the drag.

const EDGE = 110; // pixels from the top or bottom where the page scrolls
const SPEED = 0.5; // pixels each millisecond
let drag = null;

function follow() {
  const { row } = drag;
  const middle = (other) => {
    const { top, height } = other.getBoundingClientRect();
    return top + height / 2;
  };
  while (row.nextElementSibling && drag.y > middle(row.nextElementSibling)) row.before(row.nextElementSibling);
  while (row.previousElementSibling && drag.y < middle(row.previousElementSibling)) row.after(row.previousElementSibling);
  row.style.transform = "";
  row.style.transform = `translateY(${drag.y - drag.grip - row.getBoundingClientRect().top}px)`;
}

function scroll(now, before = now) {
  if (!drag) return;
  const side = drag.y < EDGE ? -1 : drag.y > innerHeight - EDGE ? 1 : 0;
  if (side) {
    scrollBy(0, side * Math.min(now - before, 50) * SPEED);
    follow();
  }
  requestAnimationFrame((next) => scroll(next, now));
}

function drop(save) {
  const { row, order } = drag;
  drag = null;
  row.style.transform = "";
  delete row.dataset.dragging;
  const undo = () => {
    if (row.parentElement === list() && row.isConnected) list().append(...order);
  };
  if (!save) return undo();
  if (order.every((one, at) => one === list().children[at])) return;
  const to = [...list().children].indexOf(row);
  move(row.id, () => to, { undo });
}

document.addEventListener("pointerdown", (event) => {
  const handle = event.target.closest("[data-handle]");
  if (!handle || drag || waiting || event.button) return;
  event.preventDefault();
  handle.setPointerCapture(event.pointerId);
  const row = handle.closest("li");
  row.dataset.dragging = "";
  const y = event.clientY;
  drag = { row, y, grip: y - row.getBoundingClientRect().top, order: [...list().children], pointer: event.pointerId };
  requestAnimationFrame((now) => scroll(now));
});
document.addEventListener("pointermove", (event) => {
  if (event.pointerId !== drag?.pointer) return;
  drag.y = event.clientY;
  follow();
});
document.addEventListener("pointerup", (event) => {
  if (event.pointerId === drag?.pointer) drop(true);
});
document.addEventListener("pointercancel", (event) => {
  if (event.pointerId === drag?.pointer) drop(false);
});
document.addEventListener("keydown", (event) => {
  if (drag && event.key === "Escape") drop(false);
});

// Searching the songs to add. What is hidden stays ticked.

const plain = (text) => text.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();
for (const box of document.querySelectorAll("[data-search]")) {
  box.hidden = false;
  box.addEventListener("input", (event) => {
    const wanted = plain(event.target.value.trim());
    for (const group of document.querySelectorAll("fieldset")) {
      const rows = [...group.querySelectorAll("[data-words]")];
      for (const row of rows) row.hidden = !plain(row.dataset.words).includes(wanted);
      group.hidden = rows.every((row) => row.hidden);
    }
  });
}

for (const button of document.querySelectorAll("[data-print]")) {
  button.hidden = false;
  button.addEventListener("click", () => print());
}
