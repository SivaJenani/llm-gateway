"use strict";
const el = id => document.getElementById(id);
const editor = el("editor");
let registering = false;
let change;
const usd = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", maximumFractionDigits: 6
});

function signedIn(active) {
  el("access").hidden = active;
  el("logout").hidden = !active;
  el("overview").hidden = !active;
  if (!active) {
    editor.close();
    el("keys").replaceChildren();
    el("password").value = "";
  }
}

async function api(path, method = "GET", body) {
  const response = await fetch("/account/" + path, {
    method,
    headers: {"X-Dashboard": "1", "Content-Type": "application/json"},
    body: JSON.stringify(body),
    cache: "no-store"
  });
  const data = await response.json();
  if (response.status === 401 && path !== "login") {
    signedIn(false);
    el("notice").textContent = path === "overview" ? "" : "Sign in to continue.";
    return null;
  }
  if (!response.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail : "Check the form and try again.");
  }
  return data;
}

function openEditor(mode, key) {
  change = {mode, key};
  const revoke = mode === "revoke";
  const create = mode === "create";
  el("action").textContent = create ? "Generate API key" :
    (revoke ? "Revoke " : "Edit expiry for ") + key.prefix + "…";
  el("confirm").textContent = create ? "Generate key" : revoke ? "Revoke" : "Save expiry";
  el("warning").hidden = !revoke;
  el("lifetime").hidden = revoke;
  el("days").disabled = revoke;
  el("days").value = create || revoke ? 90 :
    Math.max(1, Math.min(365, Math.ceil((Date.parse(key.expires_at) - Date.now()) / 86400000)));
  el("change").hidden = false;
  el("result").hidden = true;
  el("error").textContent = "";
  editor.setAttribute("aria-labelledby", "action");
  editor.showModal();
}

function renderKey(key) {
  const row = el("keys").insertRow();
  const active = key.is_active && Date.parse(key.expires_at) > Date.now();
  const status = !key.is_active ? "Revoked" : active ? "Active" : "Expired";
  const format = value => new Date(value).toLocaleString(undefined, {dateStyle:"medium", timeStyle:"short"});
  const values = [key.prefix + "…", status, format(key.created_at), format(key.expires_at), "—"];
  values.forEach((value, index) => {
    const cell = row.insertCell();
    cell.dataset.label = document.querySelectorAll("th")[index].textContent;
    cell.textContent = value;
  });
  const badge = document.createElement("span");
  badge.className = active ? "badge live" : "badge";
  badge.textContent = status;
  row.cells[1].replaceChildren(badge);
  if (!active) return;
  const actions = row.cells[4];
  actions.replaceChildren();
  for (const [mode, label] of [["edit","Edit expiry"], ["revoke","Revoke"]]) {
    const button = document.createElement("button");
    button.className = "link";
    button.textContent = label;
    button.onclick = () => openEditor(mode, key);
    actions.append(button);
  }
}

async function refresh() {
  try {
    const data = await api("overview");
    if (!data) return;
    signedIn(true);
    el("notice").textContent = "";
    el("identity").textContent = "Signed in as " + data.username;
    el("requests").textContent = data.requests.toLocaleString();
    el("tokens").textContent = data.tokens.toLocaleString();
    el("spent").textContent = usd.format(data.spent);
    el("remaining").textContent = data.budget === null ? "Unlimited" :
      usd.format(Math.max(0, data.budget - data.spent - data.reserved));
    el("period").textContent = new Date().toLocaleString("en-US", {month:"long", year:"numeric", timeZone:"UTC"}) +
      " · Resets on the first day of each month (UTC)" +
      (data.reserved ? " · " + usd.format(data.reserved) + " reserved" : "");
    el("keys").replaceChildren();
    el("empty").hidden = data.keys.length > 0;
    document.querySelector("table").hidden = !data.keys.length;
    data.keys.forEach(renderKey);
  } catch (error) {
    el("notice").textContent = "Could not refresh dashboard. " + error.message;
  }
}

el("switch").onclick = () => {
  registering = !registering;
  el("title").textContent = el("submit").textContent = registering ? "Create account" : "Sign in";
  el("password").autocomplete = registering ? "new-password" : "current-password";
  el("password").value = "";
  el("question").textContent = registering ? "Already registered?" : "New to Gateway Chat?";
  el("rules").hidden = !registering;
  el("switch").textContent = registering ? "Sign in" : "Create account";
  el("notice").textContent = "";
};

el("access").onsubmit = async event => {
  event.preventDefault();
  el("submit").disabled = el("switch").disabled = true;
  try {
    await api(registering ? "register" : "login", "POST", {
      username: el("username").value, password: el("password").value
    });
    el("password").value = "";
    await refresh();
  } catch (error) {
    el("notice").textContent = error.message;
  } finally {
    el("submit").disabled = el("switch").disabled = false;
  }
};

el("logout").onclick = async () => {
  try {
    await api("logout", "POST");
    sessionStorage.removeItem("gateway.chat.key");
    location.replace("/dashboard");
  } catch (error) {
    el("notice").textContent = error.message;
  }
};
el("refresh").onclick = refresh;
el("generate").onclick = () => openEditor("create");
el("cancel").onclick = el("done").onclick = () => editor.close();
editor.oncancel = event => { if (el("confirm").disabled) event.preventDefault(); };
editor.onclose = () => {
  el("raw").value = "";
  el("copy").textContent = "Copy key";
};
el("copy").onclick = async () => {
  el("raw").select();
  try {
    await navigator.clipboard.writeText(el("raw").value);
    el("copy").textContent = "Copied";
  } catch {
    el("copy").textContent = "Press Ctrl+C";
  }
};
el("change").onsubmit = async event => {
  event.preventDefault();
  el("cancel").disabled = el("confirm").disabled = true;
  const {mode, key} = change;
  const body = {days: el("days").valueAsNumber};
  try {
    if (mode === "create") {
      const result = await api("keys", "POST", body);
      if (!result) return;
      el("raw").value = result.api_key;
      el("change").hidden = true;
      el("result").hidden = false;
      editor.setAttribute("aria-labelledby", "result-title");
      el("copy").focus();
    } else {
      const revoke = mode === "revoke";
      await api("keys/" + key.id, revoke ? "DELETE" : "PATCH", revoke ? undefined : body);
      editor.close();
    }
    await refresh();
  } catch (error) {
    el("error").textContent = error.message;
  } finally {
    el("cancel").disabled = el("confirm").disabled = false;
  }
};
window.addEventListener("pageshow", event => {
  if (event.persisted) location.reload();
});
refresh();
