// Uploads: one request per file, so each has its own progress and can be retried.
const ALIASES = {
  vox: "Vocals", vocal: "Vocals", voice: "Vocals", gtr: "Guitar", drum: "Drums",
  piano: "Keyboards", keys: "Keyboards", synth: "Keyboards", sax: "Saxophone",
};
const INACTIVITY_MS = 120_000;
const words = (text) => text.normalize().toLowerCase().replace(/[^\p{L}\p{M}\p{N}]+/gu, " ").trim();

for (const form of document.querySelectorAll("[data-upload]")) {
  const { upload, done, max } = form.dataset;
  const kinds = JSON.parse(form.dataset.kinds);
  const instruments = JSON.parse(form.dataset.instruments);
  const old = form.dataset.old && JSON.parse(form.dataset.old);
  const picker = form.querySelector("input[type=file]");
  const list = form.querySelector("[data-files]");
  const button = form.querySelector("button.btn-main");
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "btn";
  cancel.textContent = "Cancel upload";
  cancel.hidden = true;
  button.after(cancel);
  const alert = form.querySelector("[role=alert]");
  const rows = new Set();
  const pending = () => [...rows].filter((row) => !row.tooLarge);
  let reference = form.dataset.reference;
  const hasReference = () => reference !== "0" || pending().some((row) => row.kind.value === "reference");
  let busy = false;
  let active;
  let cancelled = false;
  cancel.addEventListener("click", () => {
    cancelled = true;
    active?.abort();
  });

  const known = instruments.map((one) => [words(one), one]).concat(Object.entries(ALIASES));
  known.sort((a, b) => b[0].length - a[0].length); // "acoustic guitar" before "guitar"
  const guessInstrument = (name) => {
    const text = ` ${words(name)} `;
    return known.find(([word]) => word && text.includes(` ${word} `))?.[1] ?? "";
  };
  const guessKind = (end, instrument) => {
    if (kinds.stem.includes(end)) {
      return instrument || hasReference() ? "stem" : "reference";
    }
    return kinds.sheet.includes(end) ? "sheet" : "attachment";
  };

  const refresh = () => {
    button.hidden = pending().length === 0;
    button.disabled = busy;
    cancel.hidden = !busy;
    picker.disabled = busy;
    for (const row of rows) {
      for (const field of [row.kind, row.instrument, row.label]) field.disabled = busy || row.tooLarge;
      row.item.querySelector("[data-remove]").disabled = busy;
    }
  };

  const addRow = (file) => {
    const item = document.getElementById("file-row").content.firstElementChild.cloneNode(true);
    const [kind, instrument, label] = ["kind", "instrument", "label"].map((name) => item.querySelector(`[name=${name}]`));
    const status = item.querySelector("[data-status]");
    const say = (text) => { status.textContent = text; status.hidden = !text; };
    const end = /\.[^.]+$/.exec(file.name)?.[0].toLowerCase() ?? "";
    const uploadId = crypto.randomUUID().replaceAll("-", "");
    const row = { file, item, kind, instrument, label, say, uploadId, tooLarge: file.size > Number(max) };

    item.querySelector("[data-name]").textContent = file.name;
    for (const option of kind.options) {
      const formats = kinds[option.value];
      option.disabled = formats.length > 0 && !formats.includes(end);
    }
    if (row.tooLarge) {
      kind.value = "";
      item.querySelector("[data-for=kind]").hidden = true;
      say(`This file is too large. The limit is ${Math.floor(max / 1048576)} MB.`);
    } else if (old) {
      [kind.value, instrument.value, label.value] = [old.kind, old.instrument, old.label];
      item.querySelector("[data-for=kind]").hidden = true;
    } else {
      instrument.value = guessInstrument(file.name);
      kind.value = guessKind(end, instrument.value);
    }
    const show = () => {
      const hasPart = kind.value === "stem" || kind.value === "sheet";
      item.querySelector("[data-for=part]").hidden = !hasPart;
      item.querySelector("[data-optional]").hidden = kind.value !== "sheet";
      item.querySelector("[data-replaces]").hidden = Boolean(old) || kind.value !== "reference" || reference === "0";
      instrument.required = !row.tooLarge && kind.value === "stem";
    };
    kind.addEventListener("change", show);
    show();
    row.show = show;
    item.querySelector("[data-remove]").addEventListener("click", () => {
      rows.delete(row);
      item.remove();
      refresh();
    });
    rows.add(row);
    list.append(item);
  };

  const send = async (row) => {
    const query = new URLSearchParams({ name: row.file.name, kind: row.kind.value, upload_id: row.uploadId });
    if (row.kind.value === "stem" || row.kind.value === "sheet") {
      query.set("instrument", row.instrument.value);
      query.set("label", row.label.value);
    }
    if (row.kind.value === "reference") {
      query.set("version", form.dataset.referenceVersion);
      if (reference !== "0") query.set("replaces", reference);
    } else if (old) {
      query.set("replaces", old.replaces);
      query.set("version", old.version);
    }
    const bar = row.item.querySelector("progress");
    const request = new XMLHttpRequest(); // fetch can't report progress
    request.open("POST", `${upload}?${query}`);
    request.setRequestHeader("Content-Type", "application/octet-stream");
    let timer;
    let timedOut = false;
    const resetTimer = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        timedOut = true;
        request.abort();
      }, INACTIVITY_MS);
    };
    request.upload.addEventListener("progress", (event) => {
      resetTimer();
      if (event.total) bar.value = event.loaded / event.total;
    });
    request.addEventListener("progress", resetTimer);
    bar.hidden = false;
    bar.value = 0;
    row.say("");
    active = request;
    try {
      await new Promise((resolve, reject) => {
        const timeout = () => reject(new Error("Upload timed out. Try again."));
        request.addEventListener("load", resolve);
        request.addEventListener("error", () => reject(new Error("The connection was lost. Try again.")));
        request.addEventListener("timeout", timeout);
        request.addEventListener("abort", () => timedOut ? timeout() : reject(new Error("Upload cancelled.")));
        resetTimer();
        request.send(row.file);
      });
    } finally {
      clearTimeout(timer);
      active = null;
    }
    if (request.responseURL && new URL(request.responseURL).pathname === "/login") {
      throw new Error("You were signed out. Sign in again in another tab, then upload.");
    }
    let message = "That didn't work. Try again.";
    try {
      const result = JSON.parse(request.responseText);
      if (request.status === 200 && result.id) return result.id;
      message = result.error ?? message;
    } catch { /* a proxy answered */ }
    throw new Error(message);
  };

  picker.addEventListener("change", () => {
    if (old) {
      rows.clear();
      list.replaceChildren();
    }
    for (const file of picker.files) addRow(file);
    picker.value = ""; // so more can be picked, even the same one again
    refresh();
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const batch = pending();
    if (busy || !batch.length || (old && batch.length !== 1)) return;
    const references = batch.filter((row) => row.kind.value === "reference");
    if (references.length > 1) { // each would replace the one before
      alert.textContent = "A song has only one reference track. Choose something else for the others, or remove them.";
      alert.hidden = false;
      references[1].kind.focus();
      return;
    }
    busy = true;
    cancelled = false;
    try {
      alert.hidden = true;
      refresh();
      for (const row of batch) {
        if (cancelled) break;
        let id;
        try {
          id = await send(row);
        } catch (error) {
          row.item.querySelector("progress").hidden = true;
          row.say(error.message);
          continue;
        }
        rows.delete(row);
        if (row.kind.value === "reference") { // one added after this would replace it
          reference = id;
          form.dataset.referenceVersion = String(Number(form.dataset.referenceVersion) + 1);
          for (const other of rows) other.show();
        }
        row.item.replaceChildren(`${row.file.name}: added`);
      }
    } finally {
      busy = false;
      refresh();
    }
    if (rows.size === 0) {
      location.href = done;
      return;
    }
    const count = pending().length;
    alert.textContent = cancelled ? "Upload cancelled. Upload again to retry the remaining files."
      : count === 1 ? "One file wasn't added." : `${count} files weren't added.`;
    alert.hidden = !count;
  });

  addEventListener("beforeunload", (event) => { if (busy) event.preventDefault(); });
}
