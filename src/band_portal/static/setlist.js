// Setlists: dragging, moving without a reload, searching songs and printing.
// The page is replaced after each move, so most listeners are on the document.
document.documentElement.classList.add("js"); // shows the handles

const list = () => document.querySelector("[data-entries]");

let waiting = 0; // moves that aren't saved yet
let queue = Promise.resolve();

// Show a page the server sent, keeping what was typed elsewhere but not saved.
function show(html) {
  const main = new DOMParser().parseFromString(html, "text/html").querySelector("main");
  if (!main) throw new Error(_("That didn't work. Try again."));
  const typed = [...document.querySelectorAll("main [name]")]
    .filter((field) => "defaultValue" in field && field.value !== field.defaultValue);
  const open = [...document.querySelectorAll("main li details[open]")].map((one) => one.closest("li").id);
  document.querySelector("main").replaceWith(document.adoptNode(main));
  for (const id of open) document.getElementById(id)?.querySelector("details").setAttribute("open", "");
  for (const field of typed) {
    const form = main.querySelector(`form[action="${field.form.getAttribute("action")}"]`);
    if (!form) continue;
    form.elements[field.name].value = field.value;
    form.closest("details")?.setAttribute("open", "");
  }
}

// Save a move. `aim` gives the new number of the entry from the current order.
function move(id, aim, { step = 0, undo = () => {} } = {}) {
  waiting += 1;
  queue = queue.then(async () => {
    const row = document.getElementById(id);
    if (!row) return; // removed by someone else
    const to = aim([...list().children].map((one) => one.id));
    if (to < 0 || to >= list().children.length) return;
    const form = row.querySelector("[data-move]");
    const top = row.getBoundingClientRect().top;
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new URLSearchParams({ version: form.elements.version.value, to }),
      }).catch(() => { throw new Error(_("The connection was lost. Try again.")); });
      if (new URL(response.url).pathname === "/login") {
        location.href = response.url;
        return;
      }
      show(await response.text());
      if (!response.ok) {
        document.querySelector("main [role=alert]")?.scrollIntoView({ block: "center" });
      } else if (step) {
        // Keep it under the finger, for the next tap.
        const moved = document.getElementById(id);
        scrollBy(0, moved.getBoundingClientRect().top - top);
        const [up, down] = moved.querySelectorAll("[data-move] button");
        const same = step < 0 ? up : down;
        (same.disabled ? (same === up ? down : up) : same).focus({ preventScroll: true });
      }
    } catch (error) {
      undo();
      const message = document.querySelector("[data-move-error]");
      message.textContent = error.message;
      message.hidden = false;
      message.scrollIntoView({ block: "center" });
    }
  }).finally(() => { waiting -= 1; });
}

document.addEventListener("submit", (event) => {
  const form = event.target.closest("[data-move]");
  if (!form) return;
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
  const undo = () => list().append(...order);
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
