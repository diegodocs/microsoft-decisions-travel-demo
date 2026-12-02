const routes = {
  voos: ["✈", "Voos"],
  carros: ["♧", "Carros"],
  hoteis: ["⌂", "Hotéis"],
  servicos_adicionais: ["✦", "Serviços"],
  servico_ao_consumidor: ["☺", "Atendimento"],
};
const $ = (selector) => document.querySelector(selector);
const messageInput = $("#message");
function resizeMessage() {
  messageInput.style.height = "auto";
  messageInput.style.height = `${messageInput.scrollHeight}px`;
}
messageInput.addEventListener("input", resizeMessage);
window.addEventListener("resize", resizeMessage);
const layout = $(".layout");
const sidebar = $(".sidebar");
const details = $(".details");
const sidebarResizer = $("#sidebar-resizer");
const detailsResizer = $("#details-resizer");
function setPanelWidth(resizer, property, width, minimum, limit, otherPanel) {
  const maxWidth = Math.floor(Math.max(minimum, Math.min(limit, layout.clientWidth - otherPanel.getBoundingClientRect().width - 420)));
  const next = Math.round(Math.max(minimum, Math.min(width, maxWidth)));
  layout.style.setProperty(property, `${next}px`);
  resizer.setAttribute("aria-valuemax", maxWidth);
  resizer.setAttribute("aria-valuenow", next);
  resizeMessage();
}
function setSidebarWidth(width) {
  setPanelWidth(sidebarResizer, "--sidebar-width", width, 180, 400, details);
  detailsResizer.setAttribute("aria-valuemax", Math.floor(Math.max(260, Math.min(600, layout.clientWidth - sidebar.getBoundingClientRect().width - 420))));
}
function setDetailsWidth(width) {
  setPanelWidth(detailsResizer, "--details-width", width, 260, 600, sidebar);
  sidebarResizer.setAttribute("aria-valuemax", Math.floor(Math.max(180, Math.min(400, layout.clientWidth - details.getBoundingClientRect().width - 420))));
}
function bindResizer(resizer, panel, setWidth, direction, minimum, maximum) {
  resizer.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    const startX = event.clientX;
    const startWidth = panel.getBoundingClientRect().width;
    resizer.setPointerCapture(event.pointerId);
    const move = (moveEvent) => setWidth(startWidth + direction * (moveEvent.clientX - startX));
    const stop = () => {
      resizer.removeEventListener("pointermove", move);
      resizer.removeEventListener("pointerup", stop);
      resizer.removeEventListener("pointercancel", stop);
    };
    resizer.addEventListener("pointermove", move);
    resizer.addEventListener("pointerup", stop);
    resizer.addEventListener("pointercancel", stop);
  });
  resizer.addEventListener("keydown", (event) => {
    const width = panel.getBoundingClientRect().width;
    if (event.key === "ArrowLeft") setWidth(width - direction * 20);
    else if (event.key === "ArrowRight") setWidth(width + direction * 20);
    else if (event.key === "Home") setWidth(direction === 1 ? minimum : maximum);
    else if (event.key === "End") setWidth(direction === 1 ? maximum : minimum);
    else return;
    event.preventDefault();
  });
}
bindResizer(sidebarResizer, sidebar, setSidebarWidth, 1, 180, 400);
bindResizer(detailsResizer, details, setDetailsWidth, -1, 260, 600);
window.addEventListener("resize", () => {
  if (!layout.hidden && window.innerWidth > 1050) {
    setSidebarWidth(parseFloat(layout.style.getPropertyValue("--sidebar-width")) || 225);
    setDetailsWidth(parseFloat(layout.style.getPropertyValue("--details-width")) || 340);
  }
});
let chats = [];
let activeId;
let generation = 0;
const pendingChats = new Set();
const deletingChats = new Set();
const updatingCart = new Set();
const deletionResults = new Map();
const writes = new Map();

async function api(url, options = {}) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (response.status === 401 && !url.startsWith("/api/auth/")) showLogin("Sua sessão expirou. Entre novamente.");
  if (!response.ok) throw new Error(data.error || "Não foi possível concluir a operação.");
  return data;
}
function jsonOptions(method, body) {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}
function queued(chat, action) {
  const previous = writes.get(chat.id) || Promise.resolve();
  const next = previous.catch(() => {}).then(action);
  writes.set(chat.id, next);
  return next.finally(() => { if (writes.get(chat.id) === next) writes.delete(chat.id); });
}
function save(chat) {
  const snapshot = JSON.stringify(chat);
  return queued(chat, () => api(`/api/conversations/${chat.id}`, {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: snapshot,
  }));
}
function showError(error) {
  console.error(error);
  alert(error.message || "Não foi possível salvar. Tente novamente.");
}
function current() { return chats.find((chat) => chat.id === activeId); }
async function createChat() {
  const chat = { id: crypto.randomUUID(), title: "Nova conversa", messages: [], cart: [], decision: null };
  const sessionGeneration = generation;
  try {
    await api("/api/conversations", jsonOptions("POST", chat));
    if (sessionGeneration !== generation) return null;
    chats.unshift(chat);
    activeId = chat.id;
    render();
    return chat;
  } catch (error) {
    showError(error);
    return null;
  }
}
function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
function render() {
  const chat = current();
  $("#history").replaceChildren();
  $("#history-count").textContent = chats.length;
  chats.forEach((item) => {
    const row = element("div", `history-row${item.id === activeId ? " active" : ""}`);
    const button = element("button", `history-item${item.id === activeId ? " active" : ""}`);
    button.type = "button";
    button.append(element("span", "", "▤"), element("span", "", item.title));
    if (pendingChats.has(item.id)) {
      const indicator = element("span", "history-pending", "●");
      indicator.setAttribute("aria-hidden", "true");
      button.append(indicator, element("span", "sr-only", "Resposta em andamento"));
    }
    button.onclick = () => { activeId = item.id; render(); };
    const remove = element("button", "history-remove", "×");
    remove.type = "button";
    remove.setAttribute("aria-label", `Excluir conversa: ${item.title}`);
    remove.title = "Excluir conversa";
    remove.disabled = deletingChats.has(item.id);
    remove.onclick = () => {
      if (!confirm(`Excluir a conversa "${item.title}" e seu plano de viagem? Esta ação não pode ser desfeita.`)) return;
      deletingChats.add(item.id);
      render();
      const deletion = (async () => {
        try {
          await queued(item, () => api(`/api/conversations/${item.id}`, { method: "DELETE" }));
          chats = chats.filter((chat) => chat.id !== item.id);
          if (activeId === item.id) activeId = chats[0]?.id;
          render();
          ($("#history .history-item.active") || $("#new-chat")).focus();
        } catch (error) {
          showError(error);
        } finally {
          deletingChats.delete(item.id);
          render();
        }
      })();
      deletionResults.set(item.id, deletion);
      deletion.finally(() => deletionResults.delete(item.id));
    };
    row.append(button, remove);
    $("#history").append(row);
  });
  $("#messages").replaceChildren();
  $("#empty").hidden = !!chat?.messages.length;
  (chat?.messages || []).forEach((message) => {
    const wrapper = element("article", `message ${message.role}`);
    const name = message.role === "user" ? "VOCÊ" : `${routes[message.route]?.[0] || "✳"} ${routes[message.route]?.[1] || "Especialista"}`;
    wrapper.append(element("div", "message-label", name), element("div", "message-body", message.text));
    (message.recommendations || []).forEach((recommendation, index) => {
      const item = element("div", "recommendation");
      item.append(element("span", "", recommendation));
      const accepted = chat.cart.some((entry) => entry.messageId === message.id && entry.index === index);
      const button = element("button", "accept", accepted ? "✓ Adicionado" : "+ Adicionar");
      button.disabled = accepted || updatingCart.has(chat.id) || deletingChats.has(chat.id);
      button.onclick = async () => {
        updatingCart.add(chat.id);
        const entry = { id: crypto.randomUUID(), messageId: message.id, index, text: recommendation, route: message.route };
        chat.cart.push(entry);
        render();
        try { await save(chat); }
        catch (error) { chat.cart = chat.cart.filter((item) => item.id !== entry.id); showError(error); }
        finally { updatingCart.delete(chat.id); render(); }
      };
      item.append(button);
      wrapper.append(item);
    });
    $("#messages").append(wrapper);
  });
  const pending = !!chat && pendingChats.has(chat.id);
  const send = $("#send");
  send.disabled = pending || (!!chat && deletingChats.has(chat.id));
  send.classList.toggle("is-loading", pending);
  send.setAttribute("aria-label", pending ? "Aguardando resposta" : "Enviar mensagem");
  send.textContent = pending ? "…" : "➜";
  if (pending) {
    const status = element("div", "pending-response");
    status.setAttribute("role", "status");
    const dots = element("span", "pending-dots");
    dots.setAttribute("aria-hidden", "true");
    for (let i = 0; i < 3; i++) dots.append(element("span"));
    const text = element("span", "pending-copy");
    text.append(element("strong", "", "Estamos cuidando da sua viagem"), element("small", "", "Consultando nossos especialistas. Isso pode levar alguns instantes."));
    status.append(dots, text);
    $("#messages").append(status);
    $("#messages").scrollTop = $("#messages").scrollHeight;
  }
  $("#route-nodes").replaceChildren();
  Object.entries(routes).forEach(([key, [icon, label]]) => {
    const node = element("div", `route-node${chat?.decision?.selected.includes(key) ? " selected" : ""}`);
    node.append(element("span", "", icon), element("span", "", label));
    $("#route-nodes").append(node);
  });
  $("#cart").replaceChildren();
  $("#cart-count").textContent = chat?.cart.length || 0;
  if (!chat?.cart.length) {
    $("#cart").append(element("div", "cart-empty", "✧\nMeu plano de viagem está vazio.\nAceite uma recomendação para adicioná-la aqui."));
  } else {
    chat.cart.forEach((item) => {
      const row = element("div", "cart-item");
      const content = element("div");
      content.append(element("small", "", routes[item.route]?.[1] || "Viagem"), element("p", "", item.text));
      const remove = element("button", "remove", "×");
      remove.setAttribute("aria-label", "Remover item");
      remove.disabled = updatingCart.has(chat.id) || deletingChats.has(chat.id);
      remove.onclick = async () => {
        updatingCart.add(chat.id);
        const index = chat.cart.findIndex((entry) => entry.id === item.id);
        chat.cart.splice(index, 1);
        render();
        try { await save(chat); }
        catch (error) { chat.cart.splice(index, 0, item); showError(error); }
        finally { updatingCart.delete(chat.id); render(); }
      };
      row.append(content, remove);
      $("#cart").append(row);
    });
  }
}
$("#new-chat").onclick = createChat;
$("#flow").onclick = () => {
  const decision = current()?.decision;
  $("#probabilities").replaceChildren();
  if (!decision) $("#probabilities").append(element("p", "", "Envie um pedido para visualizar as probabilidades."));
  else Object.entries(routes).forEach(([key, [icon, label]]) => {
    const row = element("div", "probability");
    row.append(element("span", "", `${icon}  ${label}`), element("strong", "", `${(decision.probabilities[key] * 100).toFixed(1)}%${decision.selected.includes(key) ? " · utilizada" : ""}`));
    $("#probabilities").append(row);
  });
  $("#decision-dialog").showModal();
};
$("#close-dialog").onclick = () => $("#decision-dialog").close();
document.querySelectorAll("[data-prompt]").forEach((button) => {
  button.onclick = () => { messageInput.value = button.dataset.prompt; resizeMessage(); messageInput.focus(); };
});
$("#chat-form").onsubmit = async (event) => {
  event.preventDefault();
  const text = $("#message").value.trim();
  if (!text) return;
  $("#send").disabled = true;
  const chat = current() || await createChat();
  if (!chat) { render(); return; }
  if (pendingChats.has(chat.id)) return;
  const sessionGeneration = generation;
  const history = chat.messages.slice(-20).map(({ role, text: content }) => ({ role, text: content.slice(0, 4000) }));
  chat.messages.push({ id: crypto.randomUUID(), role: "user", text });
  if (chat.title === "Nova conversa") chat.title = text.slice(0, 38);
  messageInput.value = "";
  resizeMessage();
  pendingChats.add(chat.id);
  render();
  try {
    await save(chat);
    const data = await api("/api/chat", jsonOptions("POST", { message: text, history }));
    if (sessionGeneration !== generation) return;
    chat.decision = data.decision;
    data.responses.forEach((item) => chat.messages.push({ id: crypto.randomUUID(), role: "assistant", ...item }));
  } catch (error) {
    if (sessionGeneration !== generation) return;
    chat.messages.push({ id: crypto.randomUUID(), role: "assistant", text: `Não foi possível responder: ${error.message}` });
  } finally {
    if (sessionGeneration !== generation) return;
    pendingChats.delete(chat.id);
    if (deletionResults.has(chat.id)) await deletionResults.get(chat.id);
    if (chats.includes(chat)) {
      try { await save(chat); }
      catch (error) { showError(error); }
    }
    render();
    if (activeId === chat.id) $("#messages").scrollTop = $("#messages").scrollHeight;
  }
};
$("#message").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("#chat-form").requestSubmit(); }
});
function showLogin(message = "") {
  generation++;
  chats = [];
  activeId = undefined;
  pendingChats.clear();
  $(".layout").hidden = true;
  $("#account").hidden = true;
  $("#login").hidden = false;
  $("#code-form").hidden = true;
  $("#login-code").value = "";
  $("#login-status").textContent = message;
}
async function loadAccount() {
  const account = await api("/api/auth/session");
  const loadedChats = await api("/api/conversations");
  chats = loadedChats;
  activeId = chats[0]?.id;
  $("#account-email").textContent = account.email;
  $("#account").hidden = false;
  $("#login").hidden = true;
  $(".layout").hidden = false;
  if (window.innerWidth > 1050) {
    setSidebarWidth(parseFloat(layout.style.getPropertyValue("--sidebar-width")) || 225);
    setDetailsWidth(parseFloat(layout.style.getPropertyValue("--details-width")) || 340);
  }
  render();
}
$("#login-form").onsubmit = async (event) => {
  event.preventDefault();
  const button = $("#request-code");
  button.disabled = true;
  try {
    const data = await api("/api/auth/request", jsonOptions("POST", { email: $("#login-email").value }));
    $("#login-status").textContent = data.message;
    $("#code-form").hidden = false;
    $("#login-code").focus();
  } catch (error) { $("#login-status").textContent = error.message; }
  finally { button.disabled = false; }
};
$("#code-form").onsubmit = async (event) => {
  event.preventDefault();
  const button = $("#verify-code");
  button.disabled = true;
  try {
    await api("/api/auth/verify", jsonOptions("POST", { email: $("#login-email").value, code: $("#login-code").value }));
    $("#login-code").value = "";
    await loadAccount();
  } catch (error) { $("#login-status").textContent = error.message; }
  finally { button.disabled = false; }
};
$("#logout").onclick = async () => {
  try { await api("/api/auth/logout", { method: "POST" }); showLogin("Sessão encerrada."); }
  catch (error) { showError(error); }
};
loadAccount().catch((error) => showLogin(error.message === "Entre para continuar." ? "" : error.message));
