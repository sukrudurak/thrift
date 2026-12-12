# Decisions

Short records of choices that shape Thrift, newest first.

- **No outside services.** Thrift never relies on other providers, services or third-party tools; inspiration is fine. The only planned exception is Nexus stage B, which is optional, off by default and shows a privacy warning.
- **Evidence before savings.** A benchmark needs at least 3 shared inputs (configurable) before it recommends anything, and a critical check failure disqualifies a strategy.
- **Safe resume.** Every attempt is written down before it is sent; an attempt whose outcome is unknown is never repeated without `--retry-unknown`.
- **Subscription runs are isolated.** `claude -p` runs without API-key or cloud billing variables, settings files or hooks, so they can only use the subscription.
- **Releases go through GitHub.** PyPI publishing uses Trusted Publishing from the `publish.yml` workflow, never a local upload.
