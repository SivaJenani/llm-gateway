"use strict";
const el = id => document.getElementById(id);
const history = [];
let activeRequest = null;
el("stop").onclick = () => activeRequest?.abort();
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
async function readReply(response, onText) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const {value, done} = await reader.read();
      if (done) throw new Error("The stream ended early.");
      buffer += value;
      let boundary;
      while ((boundary = /\r?\n\r?\n/.exec(buffer))) {
        const frame = buffer.slice(0, boundary.index);
        buffer = buffer.slice(boundary.index + boundary[0].length);
        const data = frame.split(/\r?\n/)
          .filter(line => line.startsWith("data:"))
          .map(line => line.slice(5).trimStart()).join("\n");
        if (!data) continue;
        if (data === "[DONE]") return;
        const chunk = JSON.parse(data);
        if (chunk.error) throw new Error(chunk.error.message || "The provider interrupted the reply.");
        const text = chunk.choices?.[0]?.delta?.content;
        if (text) onText(text, chunk.model);
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

el("composer").onsubmit = async event => {
  event.preventDefault();
  const content = el("message").value.trim();
  if (activeRequest || !content) return;
  if (!key) { openKey(true); return; }
  const controller = new AbortController();
  activeRequest = controller;
  el("send").hidden = true;
  el("stop").hidden = false;
  el("thread").setAttribute("aria-busy", "true");
  el("send").disabled = el("reset").disabled = el("settings").disabled = true;
  el("message").readOnly = true;
  showConversation(true);
  const pending = addTurn("user", content, "You");
  el("message").value = "";
  el("status").textContent = "Waiting for a reply…";
  el("composer").scrollIntoView({block:"nearest"});
  const messages = [...history, {role:"user", content}];
  let answer;
  let reply = "";
  try {
    const res = await fetch("/v1/chat/completions", {
      method:"POST", headers:{"Content-Type":"application/json", Authorization:"Bearer " + key},
      signal:controller.signal, body:JSON.stringify({messages, stream:true})
    });
    if (res.status === 401) {
      sessionStorage.removeItem("gateway.chat.key"); key = "";
      throw new Error("Your gateway key was rejected. Send again to enter a new key.");
    }
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(typeof data.detail === "string" ? data.detail : "The gateway could not complete this request.");
    }
    await readReply(res, (text, model) => {
      if (!answer) {
        answer = addTurn("assistant", "", model || "Assistant");
        el("status").textContent = "Receiving reply...";
      }
      answer.querySelector("p").append(text);
      reply += text;
    });
    if (!answer) answer = addTurn("assistant", "", "Assistant");
    el("status").textContent = "";
  } catch (error) {
    const stopped = controller.signal.aborted;
    const message = stopped ? "Reply stopped." : error.message;
    if (answer) {
      const note = document.createElement("small");
      note.textContent = stopped ? message : "Reply interrupted.";
      answer.append(note);
    } else {
      pending.remove();
      el("message").value = content;
      showConversation(history.length > 0);
    }
    el("status").textContent = error instanceof TypeError && !stopped
      ? "Connection lost. Try again." : message;
  } finally {
    if (answer) history.push({role:"user", content}, {role:"assistant", content:reply});
    activeRequest = null;
    el("thread").setAttribute("aria-busy", "false");
    el("stop").hidden = true;
    el("send").hidden = false;
    el("message").readOnly = false;
    el("send").disabled = el("reset").disabled = el("settings").disabled = false;
    el("message").focus();
  }
};
