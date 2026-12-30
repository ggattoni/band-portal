// Passkeys, copy buttons and confirmations. Everything else is plain forms.

// Translate a text. Other scripts use this too.
const texts = JSON.parse(document.getElementById("texts").textContent);
const _ = (text, values = {}) =>
  (texts[text] ?? text).replace(/\{(\w+)\}/g, (all, name) => values[name] ?? all);

const toBytes = (text) =>
  Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
const toText = (buffer) =>
  btoa(String.fromCharCode(...new Uint8Array(buffer)))
    .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

async function post(path, body, { signal, redirectError } = {}) {
  const response = await fetch(path, {
    method: "POST",
    signal,
    headers: { "Content-Type": body instanceof Blob ? body.type : "application/json" },
    body: body instanceof Blob ? body : JSON.stringify(body ?? {}),
  }).catch(() => { throw new Error(_("The connection was lost. Try again.")); });
  if (response.redirected) {
    if (redirectError) throw new Error(redirectError);
    location.href = response.url; // sign in again first
    return new Promise(() => {});
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error ?? _("That didn't work. Try again."));
  return data;
}

async function login() {
  const options = await post("/passkeys/login/options");
  options.challenge = toBytes(options.challenge);
  options.allowCredentials = [];
  const { rawId, id, type, response } = await navigator.credentials.get({ publicKey: options });
  await post("/passkeys/login", {
    id, type, rawId: toText(rawId),
    response: {
      clientDataJSON: toText(response.clientDataJSON),
      authenticatorData: toText(response.authenticatorData),
      signature: toText(response.signature),
      userHandle: response.userHandle ? toText(response.userHandle) : null,
    },
  });
}

async function add(label) {
  const options = await post("/passkeys/add/options");
  options.challenge = toBytes(options.challenge);
  options.user.id = toBytes(options.user.id);
  options.excludeCredentials = (options.excludeCredentials ?? []).map((c) => ({ ...c, id: toBytes(c.id) }));
  const { rawId, id, type, response } = await navigator.credentials.create({ publicKey: options });
  await post("/passkeys/add", {
    label,
    credential: {
      id, type, rawId: toText(rawId),
      response: {
        clientDataJSON: toText(response.clientDataJSON),
        attestationObject: toText(response.attestationObject),
      },
    },
  });
}

for (const box of document.querySelectorAll("[data-passkey]")) {
  const [button, message] = [box.querySelector("button"), box.querySelector("[role=alert]")];
  const say = (text) => { message.textContent = text; message.hidden = !text; };
  if (!window.PublicKeyCredential) {
    button.disabled = true;
    say(_("This browser doesn't support passkeys."));
    continue;
  }
  button.addEventListener("click", async () => {
    button.disabled = true;
    say("");
    try {
      if (box.dataset.passkey === "add") {
        await add(box.querySelector("input").value);
        location.href = "/account?done=passkey";
      } else {
        await login();
        location.href = box.dataset.next;
      }
    } catch (error) {
      say({
        NotAllowedError: _("No passkey was used. Try again when you're ready."),
        InvalidStateError: _("This device already has a passkey for your account."),
      }[error.name] ?? error.message);
      button.disabled = false;
    }
  });
}

for (const form of document.querySelectorAll("form[data-confirm]")) {
  form.addEventListener("submit", (event) => {
    if (!confirm(form.dataset.confirm)) event.preventDefault();
  });
}

for (const button of document.querySelectorAll("[data-copy]")) {
  button.addEventListener("click", async () => {
    const source = document.querySelector("[data-copy-source]");
    source.select();
    await navigator.clipboard.writeText(source.value);
    button.textContent = _("Copied");
  });
}
