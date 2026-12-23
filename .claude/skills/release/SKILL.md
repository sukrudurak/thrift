---
name: release
description: Release a new Thrift version to GitHub and PyPI. Use when asked to release, publish or ship a version.
---
# Release Thrift

1. Make sure `python -m pytest -q` passes and docs/guide.md, CHANGELOG.md and ROADMAP.md describe the change (README.md only if the start changes).
2. Bump `__version__` in `src/thrift_router/__init__.py` (new feature: minor; fixes only: patch).
3. Commit on a branch, push it and open a pull request.
4. Wait until the Tests workflow passes on all six setups, then merge.
5. Start `.github/workflows/publish.yml` on main (workflow_dispatch). PyPI uses Trusted Publishing: never upload from this computer.
6. Check the new version downloads: `pip download --no-deps thrift-router==VERSION`.
7. Create the GitHub release `vVERSION` on the merge commit with short notes and the install line.
