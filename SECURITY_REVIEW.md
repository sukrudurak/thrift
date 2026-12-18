# Security review: Thrift Work (0.29.0b1)

Reviewed by Claude on 18 December 2026 while building the feature, on branch `thrift-work-integration`. This is a self-review: it should be followed by an independent one, as earlier releases were.

## What could go wrong, and what stops it

| Risk | Protection | Test |
|---|---|---|
| A command found in a document, wiki page or model reply is run | Commands from those sources are never run (`validate_command(source=...)`); test commands are built by Thrift from the project type, never copied from file text | `test_commands_from_documents_or_models_never_run`, `test_the_test_command_is_built_by_thrift_not_copied_from_files` |
| A proof command publishes, pushes, deletes or downloads | No shell, no shell operators, a list of allowed programs, refused words (publish, push, upload, deploy, rm, curl, sudo …), read-only git only, no `pip install` or `npm install` | `test_dangerous_or_shell_commands_are_refused_before_anything_runs` (14 cases) |
| API keys leak into commands Thrift starts | Commands and executors run without variables named like keys, tokens, secrets or passwords; git's own settings are kept | `test_commands_run_without_api_keys_in_their_environment`, `test_git_configuration_survives_the_clean_environment` |
| Prompt injection through the wiki or other files | Entries that read like instructions to an AI are refused when written and left out when retrieved; everything from files and other models is wrapped as data | `test_wiki_refuses_secrets_and_instructions_and_leaves_out_injected_pages`, `test_brief_wraps_project_knowledge_as_data` |
| Secrets stored in lessons, the wiki or the audit history | Refused or scrubbed by pattern | `test_secrets_are_found_and_scrubbed`, lesson and wiki tests |
| An unrestricted autonomous loop | Only authorised tasks run; limits on tasks, minutes, plan tokens and money; the same failure twice blocks a task; one process per queue | queue tests |
| Unexpected API charges | The default executor uses your plan through Claude Code with billing variables removed and refuses if Claude Code is set to an API key; Codex only when you turned it on; every run reserves tokens first and checks Subscription Saver | executor tests |
| The executor damages the project | It may read and edit files only (no shell, no web, no MCP servers) and your hooks and deny rules stay on; a checkpoint (`git stash create`) is recorded before each task | `test_claude_code_executor_can_only_read_and_edit_and_records_usage` |
| The executor weakens tests to make them pass | Thrift Verify compares assertions and skips in changed test files; fewer assertions or new skips stop VERIFIED | `test_weakening_a_test_to_make_it_pass_is_never_verified` |
| Overnight loses your work | Refuses a dirty tree, works on its own new branch, resets only its own commits with `git reset --keep` after checking branch and HEAD, never touches untracked files, discards tries that edit the judge or other files | overnight tests |
| Recovery overwrites your changes | The Regression Guardian restores only files changed since the baseline that you hadn't already changed, and only with `--apply` | `test_regression_guardian_finds_new_failures_and_restores_only_its_own_files` |
| Instruction files damaged | Proposal and diff first; a backup before every change; a file changed since the proposal is skipped; restore keeps your later edits unless forced | instruction tests |
| Another website drives the dashboard | Existing protections: localhost only, Host check, a custom header on every POST; running the queue live needs a tick for "I accept the use of my plan" | `test_work_tab_adds_runs_and_controls_tasks`, `test_live_queue_needs_your_ok_to_use_the_plan` |
| Something happens nobody can trace | Every action is kept in the project's audit history (`work status`, the dashboard's History) | `test_every_action_is_kept_in_the_audit_history_without_secrets` |

## Findings fixed during the review

1. **Medium: git broke inside Thrift's commands.** The first clean-environment filter removed any variable containing "KEY", including git's `GIT_CONFIG_KEY_n`, so 55 of Thrift's own tests failed when run through the Regression Guardian. Fixed with a narrower pattern; test added.
2. **Medium: tests could be weakened to reach VERIFIED.** The executor can edit test files. Thrift Verify now detects lost assertions and new skips.
3. **Low: the release check refused Thrift's own `work release` command** because "release" is a refused word. Thrift's own command is exempt; other programs' "release" scripts stay refused.
4. **Low: Thrift's own spec and wiki files counted as evidence of work.** They are now left out of verification.

## Accepted risks (documented, not fixed)

- **Running tests runs project code.** pytest, npm test and the like execute the project's own code and configuration (for example `conftest.py`). Use Thrift Work only on projects you trust, as you would when running their tests yourself.
- **Pattern-based detection has limits.** Prompt-injection and secret detection are heuristics. They catch common forms, not every form; text is still always passed as data.
- **A proof command you type is trusted.** `python my_script.py` runs your script. The check stops shell tricks and dangerous programs, not a harmful script you chose.
- **The executor edits files in place.** A checkpoint is recorded, and Verify reports files changed outside the brief, but Thrift does not stop the executor editing any file inside the project. Commit before a long queue run.
- **Codex workspace-write sandbox.** When you choose Codex as the executor it can write inside the project folder, as its sandbox allows.

## Not yet reviewed live

No real Claude Code or Codex executor run has been made yet. The command line flags were checked against Claude Code 2.1.352's `--help`; behaviour with a real run is still to be confirmed.
