"use strict";
const el = id => document.getElementById(id);
const history = [];
let busy = false;
let resume = false;
let key = sessionStorage.getItem("gateway.chat.key") || "";

function openKey(sendAfter) {
  resume = sendAfter;
  el("key").value = "";
  el("key-dialog").showModal();
  el("key").focus();
}
el("settings").onclick = () => openKey(false);
el("cancel").onclick = () => el("key-dialog").close();
el("key").oninput = () => el("key").setCustomValidity("");
el("key-form").onsubmit = event => {
  event.preventDefault();
  const candidate = el("key").value.trim();
  if (!/^gw-[A-Za-z0-9_-]+$/.test(candidate)) {
    el("key").setCustomValidity("Paste the gateway key beginning with gw-. This field accepts the key itself.");
    el("key").reportValidity();
    return;
  }
  key = candidate;
  sessionStorage.setItem("gateway.chat.key", key);
  el("key").value = "";
  el("key-dialog").close();
  el("message").focus();
  if (resume) el("composer").requestSubmit();
};
for (const button of document.querySelectorAll("[data-prompt]")) {
  button.onclick = () => { el("message").value = button.dataset.prompt; el("message").focus(); };
}
function addTurn(role, content, name) {
  const turn = document.createElement("article");
  turn.className = "turn " + role;
  const label = document.createElement("div");
  label.className = "who";
  label.textContent = name;
  const body = document.createElement("p");
  body.textContent = content;
  turn.append(label, body);
  el("thread").append(turn);
  return turn;
}
function showConversation(active) {
  el("intro").hidden = active;
  el("reset").hidden = !active;
  document.querySelector("main").classList.toggle("active", active);
}
el("reset").onclick = () => {
  history.length = 0;
  el("thread").replaceChildren();
  el("status").textContent = "";
  el("message").value = "";
  showConversation(false);
  el("message").focus();
};
if (/Mac|iPhone|iPad/.test(navigator.platform)) el("hint").textContent = "⌘ + Enter to send";
el("message").onkeydown = event => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault();
    el("composer").requestSubmit();
  }
};
el("composer").onsubmit = async event => {
  event.preventDefault();
  const content = el("message").value.trim();
  if (busy || !content) return;
  if (!key) { openKey(true); return; }
  busy = true;
  el("send").disabled = el("reset").disabled = el("settings").disabled = true;
  el("message").readOnly = true;
  showConversation(true);
  const pending = addTurn("user", content, "You");
  el("message").value = "";
  el("status").textContent = "Waiting for a reply…";
  el("composer").scrollIntoView({block:"nearest"});
  const messages = [...history, {role:"user", content}];
  try {
    const res = await fetch("/v1/chat/completions", {
      method:"POST", headers:{"Content-Type":"application/json", Authorization:"Bearer " + key},
      body:JSON.stringify({messages})
    });
    if (res.status === 401) {
      sessionStorage.removeItem("gateway.chat.key"); key = "";
      throw new Error("Your gateway key was rejected. Send again to enter a new key.");
    }
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(typeof data.detail === "string" ? data.detail : "The gateway could not complete this request.");
    }
    const data = await res.json();
    const reply = data.choices[0].message.content;
    history.push({role:"user", content}, {role:"assistant", content:reply});
    addTurn("assistant", reply, data.model);
    el("status").textContent = "";
  } catch (error) {
    pending.remove();
    el("message").value = content;
    showConversation(history.length > 0);
    el("status").textContent = error instanceof TypeError ? "Could not reach the gateway. Try again." : error.message;
  } finally {
    busy = false;
    el("message").readOnly = false;
    el("send").disabled = el("reset").disabled = el("settings").disabled = false;
    el("message").focus();
  }
};
