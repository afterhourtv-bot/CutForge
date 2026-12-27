"use strict";

// The action opens a full editor tab. No access to websites or active tabs.
if (typeof document === "undefined") {
  chrome.action.onClicked.addListener(() => {
    chrome.tabs.create({ url: chrome.runtime.getURL("native.html") });
  });
} else {
  setupBridge();
}

function setupBridge() {
  const $ = (id) => document.getElementById(id);
  const endpoint = "http://127.0.0.1:7189/v1/command";
  let token = "";
  let files = [];
  let frames = 0;
  let pending = false;
  let last = null;
  let validatedPath = null;

  function showStatus(message, kind = "", body = "") {
    $("status").textContent = message;
    $("status").dataset.kind = kind;
    $("response").textContent = body;
  }

  function setConnected(yes, version) {
    $("connection").textContent = yes ? "Local · " + (version || "conectado") : "Sin conexión";
    $("connection").classList.toggle("on", yes);
    $("connect").hidden = yes;
    $("disconnect").hidden = !yes;
    $("welcome").textContent = yes ? "Selecciona un montaje" : "Conecta tu carpeta de trabajo";
    $("help").hidden = yes;
  }

  function busy(active) {
    pending = active;
    document.querySelectorAll("[data-action], #files button, #connect button, #disconnect")
      .forEach(control => { control.disabled = active; });
    $("seek").disabled = active || frames < 2;
    $("at").disabled = active;
    $("project").disabled = active;
    $("filter").disabled = active;
    $("tracks").setAttribute("aria-busy", String(active));
  }

  function showFiles() {
    const list = $("files");
    list.replaceChildren();
    $("projects").replaceChildren();
    const query = $("filter").value.trim().toLowerCase();
    for (const path of files) {
      if (/\.json$/i.test(path)) {
        const opt = document.createElement("option");
        opt.value = path;
        $("projects").append(opt);
      }
      if (!path.toLowerCase().includes(query)) continue;
      const row = document.createElement("button");
      row.textContent = path;
      row.title = path;
      row.dataset.type = /\.json$/i.test(path) ? "json" : "media";
      row.disabled = pending;
      row.onclick = () => {
        list.querySelectorAll("button").forEach(x => x.removeAttribute("aria-current"));
        row.setAttribute("aria-current", "true");
        $("path").value = path;
        if (/\.json$/i.test(path)) {
          if (/(^|\/)scene[-_.]/i.test(path)) {
            $("destination").value = path.replace(/\.json$/i, "");
          } else {
            $("project").value = path;
            resetTimeline();
            execute({ command: "validate", project: path });
          }
        } else {
          $("destination").value = "edit.json";
        }
      };
      list.append(row);
    }
    if (!list.childElementCount) list.textContent = query ? "Sin coincidencias" : "Sin archivos";
  }

  function clearPreview() {
    $("image").removeAttribute("src");
    $("image").hidden = true;
    $("imageTag").hidden = true;
    $("empty").hidden = false;
  }

  function resetTimeline() {
    validatedPath = null;
    frames = 0;
    $("at").value = "0";
    $("at").removeAttribute("max");
    $("seek").max = "0";
    $("seek").disabled = true;
    $("duration").textContent = "—";
    $("format").textContent = "Sin validar";
    $("tracks").textContent = "Valida el proyecto para ver las pistas.";
    clearPreview();
  }

  function setAt(value) {
    $("at").value = String(Math.max(0, Math.min(frames ? frames - 1 : Number.MAX_SAFE_INTEGER, value)));
    $("seek").value = $("at").value;
    const head = $("cursor");
    if (head) {
      const x = String((Number($("at").value) + .5) / frames * 1000);
      head.setAttribute("x1", x);
      head.setAttribute("x2", x);
    }
  }

  function makeSvg(tag, attributes) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    Object.entries(attributes).forEach(([key, value]) => el.setAttribute(key, String(value)));
    return el;
  }

  function timeline(result, project) {
    if (!Number.isSafeInteger(result.frames) || result.frames < 1) return;
    if (project !== validatedPath) resetTimeline();
    $("project").value = validatedPath = project;
    frames = result.frames;
    $("at").max = $("seek").max = String(frames - 1);
    $("duration").textContent = frames + " cuadros";
    $("format").textContent = result.width + " × " + result.height + " · " + result.fps + " fps";
    const tracks = $("tracks");
    tracks.replaceChildren();
    const rows = [...(result.layers || []).map(x => [x, "video"]), ...(result.audio || []).map(x => [x, "audio"])];
    const svg = makeSvg("svg", { width: "100%", height: Math.max(1, rows.length) * 27, "aria-hidden": "true" });
    const plane = makeSvg("svg", { width: "100%", height: "100%", viewBox: "0 0 1000 " + Math.max(1, rows.length) * 27, preserveAspectRatio: "none" });
    svg.append(plane);
    rows.forEach(([layer, kind], i) => {
      const x = (layer.start ?? 0) / frames * 1000;
      const y = i * 27;
      const w = layer.duration / frames * 1000;
      const bar = makeSvg("rect", { x, y, width: Math.max(.2, w), height: 24, rx: 3, class: kind });
      const title = makeSvg("title", {});
      title.textContent = layer.id + " · " + (layer.start ?? 0) + " + " + layer.duration;
      bar.append(title);
      plane.append(bar);
      if (w > 70) {
        const text = makeSvg("text", { x: (x / 10 + .5) + "%", y: y + 16 });
        text.textContent = String(layer.id).slice(0, Math.max(2, Math.floor(w / 21)));
        svg.append(text);
      }
    });
    plane.append(makeSvg("line", { id: "cursor", y1: 0, y2: "100%", "stroke-width": 2 }));
    svg.onclick = event => {
      if (pending) return;
      const rect = svg.getBoundingClientRect();
      setAt(Math.floor((event.clientX - rect.left) / rect.width * frames));
      preview();
    };
    tracks.append(svg);
    setAt(Number($("at").value));
  }

  function requireValue(id) {
    const text = $(id).value.trim();
    if (!text) {
      $(id).focus();
      throw new Error("Falta el campo " + ($(id).labels[0]?.textContent || id));
    }
    return text;
  }

  async function request(payload) {
    const res = await fetch(endpoint, {
      method: "POST",
      headers: {"Content-Type": "application/json", Authorization: "Bearer " + token},
      body: JSON.stringify(payload), credentials: "omit", cache: "no-store", redirect: "error"
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      const error = new Error(data.error || "HTTP " + res.status);
      error.unauthorized = res.status === 401 || res.status === 403;
      throw error;
    }
    return data.result;
  }

  async function forget() {
    token = "";
    files = [];
    last = null;
    $("token").value = "";
    $("toJson").disabled = true;
    $("files").textContent = "Conecta el servidor para cargar la carpeta.";
    $("projects").replaceChildren();
    resetTimeline();
    setConnected(false);
    await chrome.storage.session.remove("cutforgeToken");
  }

  async function execute(payload, connecting = false) {
    if (pending) return;
    if (!token) {
      showStatus("Introduce el token local para conectar.", "error");
      $("token").focus();
      return;
    }
    if (!payload || typeof payload.command !== "string" || !payload.command.trim()) {
      showStatus("Falta una propiedad command válida.", "error");
      return;
    }
    last = payload;
    $("toJson").disabled = false;
    const command = payload.command;
    const started = performance.now();
    busy(true);
    showStatus(command + " · Procesando…", "busy");
    try {
      const result = await request(payload);
      if (command === "health") {
        setConnected(true, result.version);
        await chrome.storage.session.set({ cutforgeToken: token });
        $("token").value = "";
      }
      if (command === "list") {
        files = result.files;
        showFiles();
      }
      if (command === "validate") timeline(result, payload.project);
      if (["init", "create", "edit"].includes(command)) {
        $("project").value = payload.out;
        resetTimeline();
        timeline(result, payload.out);
      }
      if (["frame", "review"].includes(command) && typeof result.image === "string" &&
          /^data:image\/(png|jpeg|webp);base64,/.test(result.image)) {
        if (payload.project !== $("project").value.trim()) {
          resetTimeline();
          $("project").value = payload.project;
        }
        setAt(payload.at ?? 0);
        $("image").src = result.image;
        $("image").alt = "Vista de " + payload.project + " en el cuadro " + (payload.at ?? 0);
        $("image").hidden = $("imageTag").hidden = false;
        $("empty").hidden = true;
        $("imageTag").textContent = command + " / " + (payload.at ?? 0);
      }
      const elapsed = ((performance.now() - started) / 1000).toFixed(2);
      const printable = JSON.stringify(result, (key, value) => key === "image" ? "[vista previa]" : value, 2);
      showStatus(command + " · " + elapsed + " s", "ok", printable);
      if (connecting || ["init", "create", "edit", "scene", "render"].includes(command)) {
        try {
          files = (await request({ command: "list" })).files;
          showFiles();
        } catch {
          $("files").textContent = "No se pudo actualizar la carpeta.";
        }
      }
    } catch (e) {
      if (e.unauthorized || connecting) await forget();
      const message = e instanceof TypeError ? "Comprueba que el motor está activo en 127.0.0.1:7189." : e.message;
      showStatus(command + " · Error", "error", message);
    } finally {
      busy(false);
    }
  }

  function safely(fn) {
    return event => {
      event.preventDefault();
      try { fn(); } catch (e) { showStatus(e.message, "error"); }
    };
  }

  function preview(command = "frame") {
    const at = Number($("at").value);
    if (!Number.isSafeInteger(at) || at < 0 || !$("at").value || (frames && at >= frames)) {
      showStatus("El cuadro está fuera del montaje.", "error");
      return;
    }
    if (!$("project").value.trim()) { showStatus("Selecciona un proyecto.", "error"); return; }
    execute({ command, project: $("project").value.trim(), at });
  }

  function selectEditor(json) {
    $("editTab").setAttribute("aria-pressed", String(!json));
    $("jsonTab").setAttribute("aria-pressed", String(json));
    $("editForm").hidden = json;
    $("jsonForm").hidden = !json;
  }

  $("connect").onsubmit = safely(() => {
    token = requireValue("token");
    execute({ command: "health" }, true);
  });
  $("disconnect").onclick = async () => { await forget(); showStatus("Sesión cerrada."); };
  $("health").onclick = () => execute({ command: "health" });
  $("list").onclick = () => execute({ command: "list" });
  $("filter").oninput = showFiles;
  $("project").oninput = resetTimeline;
  for (const command of ["inspect", "analyze", "scene", "init"]) {
    $(command).onclick = safely(() => {
      const req = {command, path: requireValue("path")};
      if (command === "scene" || command === "init") req.out = requireValue("destination");
      execute(req);
    });
  }
  $("validate").onclick = safely(() => execute({ command: "validate", project: requireValue("project") }));
  $("render").onclick = safely(() => execute({ command: "render", project: requireValue("project"), out: requireValue("out") }));
  $("editTab").onclick = () => selectEditor(false);
  $("jsonTab").onclick = () => selectEditor(true);
  $("editForm").onsubmit = safely(() => {
    const operations = JSON.parse(requireValue("ops"));
    if (!Array.isArray(operations) || !operations.length) throw new Error("Escribe una lista de operaciones.");
    execute({ command: "edit", project: requireValue("project"), operations, out: requireValue("revision") });
  });
  $("jsonForm").onsubmit = safely(() => execute(JSON.parse(requireValue("payload"))));
  $("toJson").onclick = () => {
    if (!last) return;
    selectEditor(true);
    $("payload").value = JSON.stringify(last, null, 2);
    $("payload").focus();
  };
  $("frame").onclick = () => preview();
  $("review").onclick = () => preview("review");
  $("at").onchange = () => { if ($("at").checkValidity() && $("at").value) setAt(Number($("at").value)); };
  $("at").onkeydown = e => { if (e.key === "Enter") preview(); };
  $("back").onclick = () => { setAt(Number($("at").value) - 1); preview(); };
  $("next").onclick = () => { setAt(Number($("at").value) + 1); preview(); };
  $("seek").oninput = () => setAt(Number($("seek").value));
  $("seek").onchange = () => preview();

  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "session" && changes.cutforgeToken && token &&
        changes.cutforgeToken.newValue !== token) {
      token = "";
      resetTimeline();
      files = [];
      $("files").textContent = "Conecta el servidor para cargar la carpeta.";
      $("projects").replaceChildren();
      setConnected(false);
      showStatus("La sesión cambió en otra pestaña. Vuelve a conectar.");
    }
  });
  chrome.storage.session.get("cutforgeToken").then(state => {
    if (state.cutforgeToken && !pending) {
      token = state.cutforgeToken;
      execute({ command: "health" }, true);
    }
  });
}
