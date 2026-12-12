---
paths: ["tests/**/*.py"]
---
# Tests

- No paid calls and no network: use `DemoClient`, fake clients or monkeypatch.
- Each test sets up its own data folder (the `conftest.py` fixture does this).
- Name tests after the behaviour they prove, in plain words.
- Must pass on Windows: build paths with `pathlib`, open text files with `encoding="utf-8"`.
