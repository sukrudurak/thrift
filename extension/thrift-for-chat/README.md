# 🦁 Thrift for Chat (pilot)

A small Chrome extension for **claude.ai in the browser**. It helps you leave a long chat and carry on in a fresh one, without explaining everything again.

It works **locally**: no model calls, no network requests and no saved conversation text.

## ✨ What it does

| Feature | What you see |
|---|---|
| **Fresh Start** | Tick the important messages, put each one under Goal, Decisions, Constraints, Relevant files or Next action, then edit and copy the handover. |
| **Visible chat size** | A small badge such as *"Visible chat ≈ 12k tokens (estimate)"*. Green is short, peach is getting long, coral is long. |

The handover is **built from what you selected**. It is not an AI summary.

## 📦 Install (developer mode)

1. Download or clone this repository.
2. Open `chrome://extensions` in Chrome.
3. Turn on **Developer mode** (top right).
4. Click **Load unpacked** and choose the `extension/thrift-for-chat` folder.
5. Open a chat on claude.ai. The Thrift badge appears at the bottom right.

## 🧭 How to use Fresh Start

1. Click the **Thrift** badge.
2. Tick the messages that matter and choose a section for each one.
3. Click **Build handover** and edit the text in your own words.
4. Click **Copy handover**, start a new chat and paste it in.

Using the Claude desktop app? Build the handover in the browser, then paste it into a desktop chat by hand.

## 🔍 What the size estimate covers

- ✅ The text of the messages loaded on the page (about 4 characters per token)
- ❌ Attachment contents, older messages that are not loaded, and Claude's hidden instructions and tools
- ❌ It is **not** your remaining allowance, a message count or a saving. Check **Settings → Usage** on claude.ai for your limits.

## 🔒 Privacy and permissions

- Runs only on `https://claude.ai/*`. It asks for no other permissions.
- Reads the page in your browser only. It sends nothing anywhere and keeps nothing after you close the panel.
- If claude.ai changes its design and the extension can't find the messages, it says **"can't read this page"** instead of guessing. The message selectors live in `lib/selectors.js`, so a fix only needs that one file.

## 🧪 Tests

```bash
node --test extension/thrift-for-chat/test/core.test.js     # the handover and size logic
python -m pytest tests/test_fresh_start_extension.py         # the real extension in Chromium, on a mock page
```
