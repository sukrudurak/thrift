// Where Thrift for Chat looks for messages on claude.ai.
// claude.ai can change its page design at any time. If none of these
// selectors finds a message, the extension shows "unavailable" instead of
// guessing. To fix it after a page change, update this list only.
(function (root) {
  const SELECTORS = {
    user: [
      '[data-testid="user-message"]',
      '[data-test-render-count] .font-user-message'
    ],
    assistant: [
      '.font-claude-response',
      '.font-claude-message',
      '[data-is-streaming] .standard-markdown'
    ]
  };
  root.ThriftSelectors = SELECTORS;
  if (typeof module !== "undefined") module.exports = SELECTORS;
})(typeof globalThis !== "undefined" ? globalThis : this);
