// The logo: shrunk here, so the server only ever gets a small PNG. Drawing it again
// also leaves out what cameras add, such as where a photo was taken.
for (const box of document.querySelectorAll("[data-logo]")) {
  if (typeof post !== "function" || typeof _ !== "function") continue;
  const [picker, message] = [box.querySelector("input"), box.querySelector("[role=alert]")];
  const preview = box.querySelector("img");
  const remove = box.querySelector("button");
  const status = box.querySelector("[role=status]");
  const save = document.querySelector('form[action="/band"] button');
  const say = (text) => { message.textContent = text; message.hidden = !text; };

  const shrink = async (file) => {
    const picture = await createImageBitmap(file).catch(() => {
      throw new Error(_("This picture can't be opened. Choose another one."));
    });
    const scale = Math.min(1, box.dataset.side / Math.max(picture.width, picture.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(picture.width * scale));
    canvas.height = Math.max(1, Math.round(picture.height * scale));
    const pen = canvas.getContext("2d");
    pen.imageSmoothingQuality = "high";
    pen.drawImage(picture, 0, 0, canvas.width, canvas.height);
    return new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
  };

  const change = async (file) => {
    picker.disabled = remove.disabled = save.disabled = true;
    say("");
    status.textContent = _("Updating logo…");
    const controller = new AbortController();
    let timer;
    try {
      const path = file ? "/uploads/logo" : "/band/logo/remove";
      const body = file ? await shrink(file) : undefined;
      timer = setTimeout(() => controller.abort(), 30_000);
      const { logo } = await post(`${path}?expected=${box.dataset.logo}`, body, {
        signal: controller.signal,
        redirectError: _("Sign in again in another tab, then retry the logo change."),
      });
      if (logo === undefined) throw new Error(_("That didn't work. Try again."));
      box.dataset.logo = logo ?? "";
      preview.hidden = remove.hidden = !logo;
      if (logo) preview.src = `/logo/${logo}.png`;
      else preview.removeAttribute("src");
      for (const rel of ["icon", "apple-touch-icon"]) {
        const link = document.querySelector(`link[rel="${rel}"]`) ?? document.createElement("link");
        if (logo) {
          link.rel = rel;
          link.href = preview.src;
          document.head.append(link);
        } else link.remove();
      }
      status.textContent = logo ? _("Logo saved.") : _("Logo removed.");
    } catch (error) {
      status.textContent = "";
      say(controller.signal.aborted ? _("The logo change timed out. Try again.") : error.message);
    } finally {
      clearTimeout(timer);
      picker.disabled = remove.disabled = save.disabled = false;
      picker.value = "";
    }
  };
  picker.addEventListener("change", () => {
    if (picker.files.length) change(picker.files[0]);
  });
  remove.addEventListener("click", () => change(null));
  box.querySelector("[data-logo-controls]").hidden = false;
  box.querySelector("[data-logo-help]").hidden = true;
}
