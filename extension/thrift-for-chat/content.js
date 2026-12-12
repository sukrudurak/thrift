// Thrift for Chat: the part that runs on claude.ai.
// Everything happens in this tab. No model calls, no network requests and
// no saved conversation text. Closing the panel forgets your selections.
(function () {
  const Core = globalThis.ThriftCore;
  const SELECTORS = globalThis.ThriftSelectors;
  if (!Core || !SELECTORS || document.getElementById("thrift-for-chat-host")) return;

  const host = document.createElement("div");
  host.id = "thrift-for-chat-host";
  document.documentElement.appendChild(host);
  const shadow = host.attachShadow({ mode: "open" });

  shadow.innerHTML = `
  <style>
    :host { all: initial; }
    * { box-sizing: border-box; font-family: system-ui, -apple-system, "Segoe UI", sans-serif; }
    .badge { position: fixed; right: 16px; bottom: 84px; z-index: 2147483646;
      display: flex; align-items: center; gap: 8px; padding: 8px 12px; border-radius: 999px;
      background: #fff; color: #222; border: 2px solid #F65602; font-size: 13px; cursor: pointer;
      box-shadow: 0 2px 10px rgba(0,0,0,.12); }
    .badge .dot { width: 10px; height: 10px; border-radius: 50%; background: #9EDCAF; }
    .badge.medium .dot { background: #FE9C53; }
    .badge.long .dot { background: #FC6D54; }
    .badge.unavailable { border-color: #999; color: #666; }
    .badge.unavailable .dot { background: #bbb; }
    .panel { position: fixed; right: 16px; bottom: 132px; z-index: 2147483647; width: min(520px, calc(100vw - 32px));
      max-height: min(78vh, 760px); display: none; flex-direction: column; background: #fff; color: #222;
      border-radius: 14px; border: 2px solid #F65602; box-shadow: 0 8px 30px rgba(0,0,0,.2); overflow: hidden; }
    .panel.open { display: flex; }
    header { background: #F65602; color: #fff; padding: 10px 14px; display: flex; justify-content: space-between; align-items: center; }
    header h2 { margin: 0; font-size: 16px; }
    header button { background: transparent; border: 0; color: #fff; font-size: 20px; cursor: pointer; }
    .body { padding: 12px 14px; overflow: auto; display: flex; flex-direction: column; gap: 10px; }
    .body > * { flex-shrink: 0; }
    .info { font-size: 12px; color: #444; background: #f6f6f6; border-radius: 8px; padding: 8px 10px; }
    .step { font-weight: 600; font-size: 13px; margin: 4px 0 0; }
    .list { display: flex; flex-direction: column; gap: 6px; max-height: 260px; overflow: auto; }
    .msg { display: grid; grid-template-columns: auto 1fr auto; gap: 8px; align-items: start;
      border: 1px solid #e3e3e3; border-left: 4px solid #CC91F9; border-radius: 8px; padding: 6px 8px; font-size: 12px; }
    .msg.user { border-left-color: #FC6D54; }
    .msg .who { font-weight: 600; font-size: 11px; color: #555; }
    .msg .text { white-space: pre-wrap; max-height: 3.9em; overflow: hidden; }
    select, textarea, input { font-size: 12px; }
    textarea { width: 100%; min-height: 180px; border: 1px solid #ccc; border-radius: 8px; padding: 8px;
      font-family: ui-monospace, Consolas, monospace; }
    .row { display: flex; gap: 8px; flex-wrap: wrap; }
    .btn { border: 0; border-radius: 8px; padding: 8px 12px; cursor: pointer; font-size: 13px; }
    .primary { background: #F65602; color: #fff; }
    .secondary { background: #eee; color: #222; }
    .status { font-size: 12px; color: #1a7f37; min-height: 1em; }
    .warn { font-size: 12px; color: #8a4b00; }
  </style>
  <div class="badge" role="button" tabindex="0" aria-label="Open Thrift Fresh Start">
    <span class="dot"></span><span class="label">Thrift</span>
  </div>
  <div class="panel" role="dialog" aria-label="Thrift Fresh Start">
    <header><h2>Fresh Start</h2><button class="close" aria-label="Close">×</button></header>
    <div class="body">
      <div class="info size"></div>
      <p class="step">1. Tick the messages that matter and choose where each one goes</p>
      <div class="list"></div>
      <p class="step">2. Build the handover, then edit it in your own words</p>
      <div class="row"><button class="btn primary build">Build handover</button></div>
      <textarea class="handover" aria-label="Handover text" placeholder="Your handover appears here. You can edit it."></textarea>
      <p class="step">3. Copy it and paste it into a new chat</p>
      <div class="row">
        <button class="btn primary copy">Copy handover</button>
        <button class="btn secondary clear">Clear</button>
      </div>
      <div class="status" aria-live="polite"></div>
      <p class="warn">This handover is built only from what you selected. No AI summary is made and nothing leaves this tab.</p>
    </div>
  </div>`;

  const $ = s => shadow.querySelector(s);
  const badge = $(".badge"), panel = $(".panel"), list = $(".list");
  const handoverBox = $(".handover"), status = $(".status");
  let current = { messages: [], available: false };

  function read() {
    current = Core.extractMessages(document, SELECTORS);
    return current;
  }

  function updateBadge() {
    const { messages, available } = read();
    badge.classList.remove("short", "medium", "long", "unavailable");
    if (!available) {
      badge.classList.add("unavailable");
      $(".label").textContent = "Thrift: can't read this page";
      return;
    }
    const size = Core.sizeSummary(messages);
    badge.classList.add(size.level);
    $(".label").textContent = size.label;
  }

  function renderPanel() {
    const { messages, available } = read();
    list.textContent = "";
    if (!available) {
      $(".size").textContent = "Fresh Start is unavailable here: Thrift can't find the messages on this page. claude.ai may have changed its design. Nothing has been read or saved.";
      return;
    }
    const size = Core.sizeSummary(messages);
    $(".size").textContent = `${size.label}. Covers: ${size.covers}. Not covered: ${size.notCovered}. This is not your remaining allowance.`;
    messages.forEach((m, i) => {
      const row = document.createElement("div");
      row.className = `msg ${m.role}`;
      const box = document.createElement("input");
      box.type = "checkbox"; box.dataset.index = String(i);
      box.setAttribute("aria-label", `Select message ${i + 1}`);
      const middle = document.createElement("div");
      const who = document.createElement("div");
      who.className = "who"; who.textContent = m.role === "user" ? "You" : "Claude";
      const text = document.createElement("div");
      text.className = "text"; text.textContent = m.text;
      middle.append(who, text);
      const sel = document.createElement("select");
      sel.dataset.index = String(i);
      sel.setAttribute("aria-label", `Section for message ${i + 1}`);
      for (const s of Core.SECTIONS) {
        const o = document.createElement("option");
        o.value = s.key; o.textContent = s.title;
        if (s.key === (m.role === "user" && i === 0 ? "goal" : "decisions")) o.selected = true;
        sel.appendChild(o);
      }
      row.append(box, middle, sel);
      list.appendChild(row);
    });
  }

  function selected() {
    const out = [];
    shadow.querySelectorAll('.list input[type="checkbox"]').forEach(box => {
      if (!box.checked) return;
      const i = Number(box.dataset.index);
      const sel = shadow.querySelector(`.list select[data-index="${i}"]`);
      const m = current.messages[i];
      if (m) out.push({ role: m.role, text: m.text, section: sel.value });
    });
    return out;
  }

  function toggle(open) {
    const willOpen = open === undefined ? !panel.classList.contains("open") : open;
    panel.classList.toggle("open", willOpen);
    if (willOpen) renderPanel();
    else { handoverBox.value = ""; status.textContent = ""; } // forget on close
  }

  badge.addEventListener("click", () => toggle());
  badge.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); } });
  $(".close").addEventListener("click", () => toggle(false));
  $(".build").addEventListener("click", () => {
    const picks = selected();
    if (!picks.length) { status.textContent = "Tick at least one message first."; return; }
    handoverBox.value = Core.buildHandover(picks);
    status.textContent = `Built from ${picks.length} message${picks.length === 1 ? "" : "s"}. Edit it before copying.`;
  });
  $(".copy").addEventListener("click", async () => {
    if (!handoverBox.value.trim()) { status.textContent = "Build the handover first."; return; }
    try {
      await navigator.clipboard.writeText(handoverBox.value);
      status.textContent = "Copied. Start a new chat and paste it in.";
    } catch (e) {
      handoverBox.select();
      status.textContent = "Your browser blocked copying. The text is selected: press Ctrl+C (or Cmd+C).";
    }
  });
  $(".clear").addEventListener("click", () => {
    handoverBox.value = ""; status.textContent = "";
    shadow.querySelectorAll('.list input[type="checkbox"]').forEach(b => { b.checked = false; });
  });

  let pending = null;
  new MutationObserver(() => {
    if (pending) return;
    pending = setTimeout(() => { pending = null; updateBadge(); }, 1500);
  }).observe(document.body, { childList: true, subtree: true, characterData: true });
  updateBadge();
})();
