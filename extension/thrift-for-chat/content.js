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

  const lion = (globalThis.chrome && chrome.runtime && chrome.runtime.getURL) ? chrome.runtime.getURL("icons/icon48.png") : "";
  shadow.innerHTML = `
  <style>
    :host { all: initial; }
    .root {
      --orange: #F65602; --orange-text: #B93E00; --coral: #FC6D54; --lilac: #CC91F9; --mint: #9EDCAF; --peach: #FE9C53;
      --surface: #ffffff; --surface-2: #f7f5f2; --text: #1f1f1f; --muted: #5c5c5c; --line: #e5e1dc;
      --ok: #1a7f37; --note: #7a4100; --focus: #1d4ed8;
      --ease-out: cubic-bezier(0.23, 1, 0.32, 1);
      --shadow: 0 0 0 1px rgb(0 0 0 / 0.06), 0 12px 32px -6px rgb(0 0 0 / 0.22), 0 4px 10px -4px rgb(0 0 0 / 0.12);
      font: 14px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; color: var(--text);
    }
    @media (prefers-color-scheme: dark) {
      .root { --surface: #1f1e1d; --surface-2: #2a2826; --text: #f1eee9; --muted: #b5aea6; --line: #3b3835;
        --orange-text: #FF8A50; --ok: #6fd38b; --note: #ffbe85; --focus: #8ab4ff;
        --shadow: 0 0 0 1px rgb(255 255 255 / 0.08), 0 12px 32px -6px rgb(0 0 0 / 0.6); }
    }
    * { box-sizing: border-box; }
    button, select, textarea, input { font: inherit; color: inherit; }
    :focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }

    .badge { position: fixed; right: 16px; bottom: 84px; z-index: 2147483646; min-height: 40px;
      display: inline-flex; align-items: center; gap: 8px; padding: 6px 14px 6px 6px; border-radius: 999px;
      background: var(--surface); border: 1px solid transparent; box-shadow: var(--shadow); cursor: pointer;
      font-size: 13px; font-weight: 500; transition: transform 120ms var(--ease-out); -webkit-tap-highlight-color: transparent; }
    .badge:active { transform: scale(0.97); }
    .badge img { width: 28px; height: 28px; display: block; }
    .level { font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: #e8f6ec; color: #14532d; }
    .level.medium { background: #fff0e3; color: #7a3a00; }
    .level.long { background: #ffe5df; color: #8f1d0b; }
    .badge.unavailable { color: var(--muted); }

    .panel { position: fixed; right: 16px; bottom: 136px; z-index: 2147483647; width: min(480px, calc(100vw - 32px));
      max-height: min(76vh, 720px); display: flex; flex-direction: column; background: var(--surface);
      border: 1px solid transparent; border-radius: 16px; box-shadow: var(--shadow); overflow: hidden;
      transform-origin: bottom right; }
    .panel[hidden] { display: none; }
    @media (prefers-reduced-motion: no-preference) {
      .panel.opening { animation: pop 200ms var(--ease-out); }
      @keyframes pop { from { opacity: 0; transform: scale(0.97) translateY(6px); } }
    }
    @media (prefers-reduced-motion: reduce) {
      .panel.opening { animation: fade 150ms ease-out; }
      @keyframes fade { from { opacity: 0; } }
    }
    .pads { display: grid; grid-template-columns: repeat(4, 1fr); height: 4px; }
    .pads span:nth-child(1) { background: var(--coral); } .pads span:nth-child(2) { background: var(--lilac); }
    .pads span:nth-child(3) { background: var(--mint); } .pads span:nth-child(4) { background: var(--peach); }
    header { display: flex; align-items: center; gap: 10px; padding: 12px 12px 12px 16px; border-bottom: 1px solid var(--line); }
    header img { width: 32px; height: 32px; }
    header h2 { margin: 0; font-size: 16px; font-weight: 650; flex: 1; }
    header p { margin: 0; font-size: 12px; color: var(--muted); }
    .icon-btn { width: 40px; height: 40px; border: 0; border-radius: 10px; background: transparent; cursor: pointer;
      display: grid; place-items: center; color: var(--muted); }
    @media (hover: hover) { .icon-btn:hover { background: var(--surface-2); color: var(--text); } }

    .body { padding: 14px 16px 16px; overflow: auto; overscroll-behavior: contain; display: flex; flex-direction: column; gap: 12px; }
    .body > * { flex-shrink: 0; }
    .info { font-size: 12.5px; color: var(--muted); background: var(--surface-2); border-radius: 10px; padding: 10px 12px; }
    .info strong { color: var(--text); font-weight: 600; }
    .step { display: flex; align-items: center; gap: 8px; margin: 4px 0 0; font-size: 13px; font-weight: 650; }
    .num { width: 22px; height: 22px; border-radius: 50%; display: grid; place-items: center; font-size: 12px;
      background: var(--orange); color: #1a0a00; font-weight: 700; }
    .count { margin-left: auto; font-weight: 500; color: var(--muted); font-size: 12px; }
    .list { display: flex; flex-direction: column; gap: 6px; max-height: 260px; overflow: auto; overscroll-behavior: contain; padding: 2px; }
    .msg { display: grid; grid-template-columns: auto 1fr auto; gap: 10px; align-items: start; padding: 10px 10px 10px 12px;
      border: 1px solid var(--line); border-left: 4px solid var(--lilac); border-radius: 10px; cursor: pointer; background: var(--surface); }
    .msg.user { border-left-color: var(--coral); }
    .msg:has(input:checked) { border-color: var(--orange); border-left-width: 4px; background: color-mix(in srgb, var(--orange) 6%, var(--surface)); }
    .msg input { width: 18px; height: 18px; margin: 1px 0 0; accent-color: var(--orange); }
    .who { font-size: 11.5px; font-weight: 650; color: var(--muted); }
    .text { font-size: 13px; white-space: pre-wrap; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
    select { min-height: 32px; border: 1px solid var(--line); border-radius: 8px; padding: 2px 6px; background: var(--surface); font-size: 12.5px; }
    textarea { width: 100%; min-height: 190px; resize: vertical; border: 1px solid #b9b2aa; border-radius: 10px; padding: 10px 12px;
      font: 12.5px/1.5 ui-monospace, "Cascadia Code", Consolas, monospace; background: var(--surface); }
    .row { display: flex; gap: 8px; flex-wrap: wrap; }
    .btn { min-height: 40px; border: 1px solid transparent; border-radius: 10px; padding: 8px 16px; cursor: pointer; font-size: 14px; font-weight: 600;
      transition: transform 120ms var(--ease-out), background-color 150ms ease; }
    .btn:active { transform: scale(0.97); }
    .primary { background: var(--orange-text); color: #fff; }
    .secondary { background: var(--surface-2); border-color: var(--line); }
    @media (hover: hover) { .primary:hover { background: #9a3300; } .secondary:hover { background: var(--line); } }
    @media (prefers-color-scheme: dark) { .primary { background: #c24704; } }
    .status { font-size: 13px; min-height: 1.2em; color: var(--ok); font-weight: 500; }
    .status.warn { color: var(--note); }
    .foot { display: flex; gap: 8px; align-items: flex-start; font-size: 12px; color: var(--muted); border-top: 1px solid var(--line); padding-top: 12px; }
  </style>
  <div class="root">
    <button class="badge" type="button" aria-haspopup="dialog" aria-expanded="false">
      ${lion ? `<img src="${lion}" alt="" aria-hidden="true">` : ""}<span class="label">Thrift</span><span class="level" hidden></span>
    </button>
    <section class="panel" role="dialog" aria-modal="false" aria-labelledby="tfc-title" hidden>
      <div class="pads" aria-hidden="true"><span></span><span></span><span></span><span></span></div>
      <header>
        ${lion ? `<img src="${lion}" alt="" aria-hidden="true">` : ""}
        <div style="flex:1"><h2 id="tfc-title">Fresh Start</h2><p>Carry the important parts into a new chat</p></div>
        <button class="icon-btn close" type="button" aria-label="Close Fresh Start">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>
        </button>
      </header>
      <div class="body">
        <div class="info size"></div>
        <p class="step"><span class="num">1</span>Tick the messages that matter<span class="count" aria-live="polite"></span></p>
        <div class="list" role="group" aria-label="Messages in this chat"></div>
        <p class="step"><span class="num">2</span>Build the handover, then edit it</p>
        <div class="row"><button class="btn primary build" type="button">Build handover</button></div>
        <label class="step" for="tfc-handover" style="margin:0;font-weight:500;color:var(--muted);font-size:12px">Handover (you can edit it)</label>
        <textarea id="tfc-handover" class="handover" placeholder="Your handover appears here."></textarea>
        <p class="step"><span class="num">3</span>Copy it into a new chat</p>
        <div class="row">
          <button class="btn primary copy" type="button">Copy handover</button>
          <button class="btn secondary clear" type="button">Clear</button>
        </div>
        <div class="status" role="status" aria-live="polite"></div>
        <p class="foot"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex:none;margin-top:1px"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>
        Built only from what you selected. No AI summary is made, nothing leaves this tab and nothing is kept after you close this panel.</p>
      </div>
    </section>
  </div>`;

  const $ = s => shadow.querySelector(s);
  const badge = $(".badge"), panel = $(".panel"), list = $(".list");
  const handoverBox = $(".handover"), status = $(".status");
  // The open panel keeps its own snapshot: badge refreshes never change what a ticked box points to.
  let snapshot = { messages: [], available: false };

  function read() {
    return Core.extractMessages(document, SELECTORS);
  }

  const LEVEL_WORDS = { short: "Short", medium: "Getting long", long: "Long chat" };

  function updateBadge() {
    const { messages, available } = read();
    const level = $(".level");
    badge.classList.toggle("unavailable", !available);
    if (!available) {
      $(".label").textContent = "Thrift can't read this page";
      level.hidden = true;
      badge.setAttribute("aria-label", "Thrift Fresh Start is unavailable on this page");
      return;
    }
    const size = Core.sizeSummary(messages);
    $(".label").textContent = `≈ ${Core.formatTokens(size.tokens)} tokens`;
    level.hidden = false;
    level.className = `level ${size.level}`;
    level.textContent = LEVEL_WORDS[size.level];
    badge.setAttribute("aria-label", `Open Thrift Fresh Start. ${size.label}, ${LEVEL_WORDS[size.level].toLowerCase()}.`);
  }

  function setStatus(text, warn) {
    status.textContent = text;
    status.classList.toggle("warn", !!warn);
  }

  function updateCount() {
    const n = shadow.querySelectorAll('.list input[type="checkbox"]:checked').length;
    $(".count").textContent = n ? `${n} selected` : "";
  }

  function renderPanel() {
    snapshot = read();
    const { messages, available } = snapshot;
    list.textContent = "";
    updateCount();
    if (!available) {
      $(".size").innerHTML = "<strong>Fresh Start is unavailable here.</strong> Thrift can't find the messages on this page. claude.ai may have changed its design. Nothing has been read or saved.";
      return;
    }
    const size = Core.sizeSummary(messages);
    $(".size").innerHTML = "";
    const strong = document.createElement("strong");
    strong.textContent = `${size.label}. `;
    $(".size").append(strong, `Covers ${size.covers}. Not covered: ${size.notCovered}. This is not your remaining allowance. `,
      "If older messages are missing, scroll up in the chat to load them, then reopen this panel.");
    messages.forEach((m, i) => {
      const row = document.createElement("label");
      row.className = `msg ${m.role}`;
      const box = document.createElement("input");
      box.type = "checkbox"; box.dataset.index = String(i);
      box.addEventListener("change", updateCount);
      const middle = document.createElement("div");
      const who = document.createElement("div");
      who.className = "who"; who.textContent = m.role === "user" ? "You" : "Claude";
      const text = document.createElement("div");
      text.className = "text"; text.textContent = m.text; text.title = m.text.slice(0, 600);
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
      // choosing a section is not a tick: stop the label from toggling the checkbox
      const holder = document.createElement("span");
      holder.addEventListener("click", e => e.stopPropagation());
      holder.appendChild(sel);
      row.append(box, middle, holder);
      list.appendChild(row);
    });
  }

  function selected() {
    const out = [];
    shadow.querySelectorAll('.list input[type="checkbox"]').forEach(box => {
      if (!box.checked) return;
      const i = Number(box.dataset.index);
      const sel = shadow.querySelector(`.list select[data-index="${i}"]`);
      const m = snapshot.messages[i];
      if (m) out.push({ role: m.role, text: m.text, section: sel.value });
    });
    return out;
  }

  function isOpen() { return !panel.hidden; }

  function toggle(open) {
    const willOpen = open === undefined ? !isOpen() : open;
    if (willOpen === isOpen()) return;
    badge.setAttribute("aria-expanded", String(willOpen));
    if (willOpen) {
      renderPanel();
      panel.hidden = false;
      panel.classList.remove("opening"); void panel.offsetWidth; panel.classList.add("opening");
      (shadow.querySelector('.list input') || $(".close")).focus();
    } else {
      panel.hidden = true;
      // forget everything on close: the handover, the copied messages, the ticks and the snapshot
      handoverBox.value = ""; setStatus("");
      list.textContent = ""; updateCount();
      snapshot = { messages: [], available: false };
      badge.focus();
    }
  }

  badge.addEventListener("click", () => toggle());
  $(".close").addEventListener("click", () => toggle(false));
  panel.addEventListener("keydown", e => { if (e.key === "Escape") { e.stopPropagation(); toggle(false); } });
  $(".build").addEventListener("click", () => {
    const picks = selected();
    if (!picks.length) { setStatus("Tick at least one message first.", true); return; }
    handoverBox.value = Core.buildHandover(picks);
    setStatus(`Built from ${picks.length} message${picks.length === 1 ? "" : "s"}. Edit it before copying.`);
    handoverBox.focus(); handoverBox.setSelectionRange(0, 0); handoverBox.scrollTop = 0;
  });
  const copyBtn = $(".copy");
  copyBtn.addEventListener("click", async () => {
    if (!handoverBox.value.trim()) { setStatus("Build the handover first.", true); return; }
    try {
      await navigator.clipboard.writeText(handoverBox.value);
      setStatus("Copied. Start a new chat and paste it in.");
      copyBtn.textContent = "Copied ✓";
      setTimeout(() => { copyBtn.textContent = "Copy handover"; }, 2000);
    } catch (e) {
      handoverBox.focus(); handoverBox.select();
      setStatus("Your browser blocked copying. The text is selected: press Ctrl+C (or Cmd+C).", true);
    }
  });
  $(".clear").addEventListener("click", () => {
    handoverBox.value = ""; setStatus("");
    shadow.querySelectorAll('.list input[type="checkbox"]').forEach(b => { b.checked = false; });
    updateCount();
  });

  let pending = null;
  new MutationObserver(() => {
    if (pending) return;
    pending = setTimeout(() => { pending = null; updateBadge(); }, 1500);
  }).observe(document.body, { childList: true, subtree: true, characterData: true });
  updateBadge();
})();
