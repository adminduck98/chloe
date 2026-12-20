"use strict";
const el = id => document.getElementById(id);
const storage = "chloe-phone-key";
const key = localStorage.getItem(storage);
let after = -1, post = null, urls = [];
function message(text, mine=false) {
  const row = document.createElement("article");
  row.textContent = text;
  if (mine) row.className = "mine";
  el("messages").append(row);
  el("prompt").scrollIntoView({block:"nearest"});
}
function login() {
  el("status").textContent = "Нужен код";
  el("login").style.display = "flex";
  el("submit").disabled = true;
}
el("login").onsubmit = event => {
  event.preventDefault();
  localStorage.setItem(storage, el("code").value.trim());
  location.reload();
};
el("forget").onclick = () => { localStorage.removeItem(storage); location.reload(); };
async function api(path, options={}) {
  const response = await fetch("/api/"+path, {
    ...options, cache:"no-store", headers:{"X-Chloe-Key":key, "Content-Type":"application/json"}
  });
  if (response.status === 401) login();
  if (!response.ok) throw new Error("Проверьте связь, код и доступ к пульту.");
  return response;
}
async function poll() {
  try {
    const data = await (await api("events?after="+after)).json();
    after = data.next;
    el("status").textContent = "На связи";
    el("submit").disabled = false;
    if (data.reset) message("Часть ответов пропущена. Проверьте журнал на компьютере.");
    for (const [name, args] of data.events) {
      if (name === "chloeReply" && args[1] === "phone") message(args[0]);
    }
    setTimeout(poll, 80);
  } catch {
    if (el("login").style.display === "flex") return;
    el("status").textContent = "Связь прервана";
    el("submit").disabled = true;
    setTimeout(poll, 3000);
  }
}
el("send").onsubmit = async event => {
  event.preventDefault();
  const text = el("prompt").value.trim();
  if (!text || el("submit").disabled) return;
  el("prompt").value = "";
  message(text, true);
  try {
    await api("command", {method:"POST", body:JSON.stringify({args:[text]})});
    el("notice").textContent = "";
  } catch { el("notice").textContent = "Доставка не подтверждена. Сверьтесь с компьютером перед повтором."; }
};
el("receive").onclick = async () => {
  el("receive").disabled = true;
  el("copy").hidden = el("share").hidden = true;
  el("files").replaceChildren();
  urls.forEach(url => URL.revokeObjectURL(url));
  urls = [];
  post = null;
  try {
    const data = await (await api("post")).json();
    if (!data) throw new Error("Сейчас нет одобренного поста.");
    const files = [];
    for (const [i, name] of data.files.entries()) {
      const blob = await (await api("post/"+data.key+"/"+i)).blob();
      files.push(new File([blob], name, {type:blob.type}));
    }
    post = {files, text:data.text};
    el("caption").textContent = data.network+" · "+data.text;
    el("copy").hidden = false;
    el("share").hidden = !(navigator.share && navigator.canShare?.({files}));
    for (const file of files) {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(file);
      urls.push(a.href);
      a.download = file.name;
      a.textContent = "Скачать "+file.name;
      a.style.display = "block";
      el("files").append(a);
    }
  } catch (e) { el("caption").textContent = e.message; }
  finally { el("receive").disabled = false; }
};
el("share").onclick = async () => {
  try { await navigator.share(post); }
  catch { el("notice").textContent = "Передача отменена или недоступна. Можно скачать файлы."; }
};
el("copy").onclick = async () => {
  try { await navigator.clipboard.writeText(post.text); el("notice").textContent = "Подпись скопирована."; }
  catch { el("notice").textContent = "Выделите подпись и скопируйте её вручную."; }
};
if (key) poll(); else login();
