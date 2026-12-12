// Run with: node --test extension/thrift-for-chat/test/core.test.js
const test = require("node:test");
const assert = require("node:assert");
const Core = require("../lib/core.js");

test("estimateTokens uses about four characters per token", () => {
  assert.strictEqual(Core.estimateTokens(""), 0);
  assert.strictEqual(Core.estimateTokens("abcd"), 1);
  assert.strictEqual(Core.estimateTokens("abcde"), 2);
});

test("formatTokens is short and readable", () => {
  assert.strictEqual(Core.formatTokens(950), "950");
  assert.strictEqual(Core.formatTokens(12000), "12k");
  assert.strictEqual(Core.formatTokens(12345), "12.3k");
  assert.strictEqual(Core.formatTokens(250000), "250k");
});

test("sizeSummary says what it covers and never gives a percentage", () => {
  const s = Core.sizeSummary([{ role: "user", text: "x".repeat(400) }]);
  assert.strictEqual(s.tokens, 100);
  assert.match(s.label, /estimate/);
  assert.match(s.covers, /1 message loaded/);
  assert.match(s.notCovered, /attachment contents/);
  assert.doesNotMatch(s.label + s.covers, /%/);
  assert.strictEqual(s.level, "short");
  assert.strictEqual(Core.sizeSummary([{ role: "user", text: "x".repeat(300000) }]).level, "long");
});

test("buildHandover groups selections by section and adds notes", () => {
  const md = Core.buildHandover(
    [
      { role: "user", text: "Make a bingo importer", section: "goal" },
      { role: "assistant", text: "Use the csv module", section: "decisions" }
    ],
    { files: "importer.py" }
  );
  assert.match(md, /## Goal\n\n- \*\*I said:\*\* Make a bingo importer/);
  assert.match(md, /## Decisions\n\n- \*\*Claude said:\*\* Use the csv module/);
  assert.match(md, /## Relevant files\n\nimporter.py/);
  assert.match(md, /## Constraints\n\n\(none selected\)/);
});

test("very long messages are clipped so the handover stays small", () => {
  const md = Core.buildHandover([{ role: "assistant", text: "y".repeat(5000), section: "decisions" }]);
  assert.ok(md.length < 1700);
  assert.match(md, / …/);
});
