---
paths: ["src/**/*.py"]
---
# Python code

- Python 3.10+; standard library first, no new dependencies without a decision in docs/decisions.md.
- User-facing text: British English, short plain sentences, no jargon.
- Money and tokens: reserve before sending, record after; never let an error lose a recorded cost.
- Write shared files with `paths.atomic_write_text` and read them with `paths.read_text_shared`.
