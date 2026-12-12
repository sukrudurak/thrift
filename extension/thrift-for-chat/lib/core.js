// Thrift for Chat: the logic, kept separate from the page so it can be tested.
// Nothing here calls a model, sends data anywhere or saves conversation text.
(function (root) {
  const SECTIONS = [
    { key: "goal", title: "Goal" },
    { key: "decisions", title: "Decisions" },
    { key: "constraints", title: "Constraints" },
    { key: "files", title: "Relevant files" },
    { key: "next", title: "Next action" }
  ];

  // About four characters per token is a common rough rule for English text.
  const CHARS_PER_TOKEN = 4;

  function estimateTokens(text) {
    return Math.ceil((text || "").length / CHARS_PER_TOKEN);
  }

  function formatTokens(n) {
    if (n < 1000) return String(n);
    if (n < 100000) return (Math.round(n / 100) / 10).toFixed(1).replace(/\.0$/, "") + "k";
    return Math.round(n / 1000) + "k";
  }

  // Find messages in page order. Returns { messages, available }.
  // messages: [{ role: "user" | "assistant", text }]
  function extractMessages(doc, selectors) {
    const found = [];
    for (const role of ["user", "assistant"]) {
      for (const sel of selectors[role] || []) {
        let nodes = [];
        try { nodes = Array.from(doc.querySelectorAll(sel)); } catch (e) { nodes = []; }
        for (const node of nodes) {
          // Skip a node inside another node that was already found (the same message twice).
          if (found.some(f => f.node === node || f.node.contains(node) || node.contains(f.node))) continue;
          found.push({ node, role });
        }
      }
    }
    found.sort((a, b) => {
      if (a.node === b.node) return 0;
      const pos = a.node.compareDocumentPosition(b.node);
      return pos & 4 ? -1 : 1; // 4 = DOCUMENT_POSITION_FOLLOWING
    });
    const messages = found
      .map(f => ({ role: f.role, text: (f.node.innerText || f.node.textContent || "").trim() }))
      .filter(m => m.text.length > 0);
    return { messages, available: messages.length > 0 };
  }

  // What the size estimate covers, in plain words. Never a percentage of the allowance.
  function sizeSummary(messages, opts) {
    opts = opts || {};
    const text = messages.map(m => m.text).join("\n");
    const tokens = estimateTokens(text);
    const covers = [`${messages.length} message${messages.length === 1 ? "" : "s"} loaded on this page`];
    const notCovered = ["attachment contents", "older messages that are not loaded", "Claude's hidden instructions and tools"];
    if (opts.hasAttachments) notCovered[0] = "attachment contents (this chat has attachments)";
    return {
      tokens,
      label: `Visible chat ≈ ${formatTokens(tokens)} tokens (estimate)`,
      covers: covers.join(", "),
      notCovered: notCovered.join(", "),
      level: tokens >= 60000 ? "long" : tokens >= 20000 ? "medium" : "short"
    };
  }

  function clip(text, max) {
    max = max || 1200;
    const t = text.replace(/\n{3,}/g, "\n\n").trim();
    return t.length > max ? t.slice(0, max).trimEnd() + " …" : t;
  }

  // selections: [{ text, role, section }], notes: { sectionKey: "your own words" }
  // Returns Markdown. It is assembled from what you selected; nothing is summarised by AI.
  function buildHandover(selections, notes) {
    notes = notes || {};
    const lines = [
      "# Handover from my previous chat",
      "",
      "I'm continuing a task from another conversation. These are the parts I selected from it. Please read them and continue from the next action.",
      ""
    ];
    for (const s of SECTIONS) {
      const picked = selections.filter(x => x.section === s.key);
      const note = (notes[s.key] || "").trim();
      lines.push(`## ${s.title}`, "");
      if (!picked.length && !note) { lines.push("(none selected)", ""); continue; }
      if (note) lines.push(note, "");
      for (const p of picked) {
        const who = p.role === "assistant" ? "Claude said" : "I said";
        lines.push(`- **${who}:** ${clip(p.text).replace(/\n/g, "\n  ")}`);
      }
      lines.push("");
    }
    return lines.join("\n").trimEnd() + "\n";
  }

  const api = { SECTIONS, estimateTokens, formatTokens, extractMessages, sizeSummary, buildHandover, clip };
  root.ThriftCore = api;
  if (typeof module !== "undefined") module.exports = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
