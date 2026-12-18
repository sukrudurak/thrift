# Thrift stabilisation report (0.25.0 candidate)

**Review source:** ChatGPT independent code review of 0.24.0 (commit `36975ee`), plus its comments on PRs #19, #20 and #21.
**Implemented by:** Claude, on four branches and pull requests: #22 Nexus, #23 memory and learning, #24 documents and dashboard, and this one (#25): subscription verification, Model Day and the agent.
**Approval:** nothing is merged or released. ChatGPT reviews these pull requests first, then Sukru gives the final approval.

Line numbers below refer to the code with all four branches merged (`integration-check`, tested locally). No paid model calls were made at any point.

## Summary

| | Count |
|---|---|
| High-risk findings verified | 6 of 6 confirmed (H01–H06) |
| Medium-risk findings verified | 21: 20 confirmed, 1 confirmed and fixed by documenting accurately (M02) |
| Subscription findings verified | 16: 14 already fixed with tests, 1 partially fixed (platform limit, #10), 1 already fixed with a new concurrency test added (#13) |
| Findings resolved in these pull requests | 27 (H01–H06, M01–M21) |
| Findings already fixed before this review | 15 (subscription #1–9, #11–16; #13 now has a direct test) |
| Findings disputed with evidence | 0 |
| Remaining unresolved | 0 unresolved; 1 partially fixed by design (subscription #10); limitations listed below |
| New risks found and fixed while working | 7 (listed below) |

## Test results

| Run | Result |
|---|---|
| Before the work, `main` at 0.24.0 | 307 passed |
| All four branches merged, first round | 385 passed, 0 failed, 0 skipped |
| All four branches merged, after the second review | 396 passed, 0 failed, 0 skipped |
| All four branches merged, after the third review | 405 passed, 0 failed, 0 skipped |
| **All four branches merged, after the fourth review** (`python -m pytest -q -rs`, Linux) | **408 passed, 0 failed, 0 skipped** (run twice, same result) |
| Document tests with `THRIFT_REQUIRE_READERS=1` (python-docx, python-pptx, openpyxl, pypdf required) | **48 passed, 0 skipped** |
| Each branch on its own | #22: 339 passed · #23: 321 passed · #24: 334 passed · #25: 312 passed (0 failed, 0 skipped in each) |
| GitHub CI, every pull request (#22–#25) | **All jobs passed** on Ubuntu, Windows and macOS, Python 3.10 and 3.13, plus the new `documents` job on #24 |
| Live runs against real models | Not executed (no paid calls without permission) |

New test files: `tests/test_nexus_safety.py` (31), `tests/test_memory_learning_safety.py` (14), `tests/test_document_safety.py` (27), `tests/test_subscription_and_agent_safety.py` (5). No test was removed or weakened. Three earlier tests were updated to the new behaviour: `test_recovery_moves_a_refused_task_to_the_next_model` (a refused call, not a timeout, now triggers recovery), the Nexus comparison verdict wording, and two memory tests that now turn sharing on explicitly.

A check that a test reproduces its original problem: `test_the_agent_spends_nothing_before_your_examples_exist` was run against the old `agent.py` and failed, then passed with the fix.

## Follow-up review (ChatGPT, second round)

ChatGPT reviewed the four pull requests again and found six residual problems: three high and three medium. All six were confirmed against the code and fixed on the same branches, with regression tests.

| ID | PR | Verified | Root cause | Fix | Tests (all pass) | Status |
|---|---|---|---|---|---|---|
| F-H1 Legacy Nexus budget | #22 | Confirmed | A 0.24.0 workspace had no operation ids, so `ledger_spend([])` was 0 and resume got the full limit again | On load, the old run's operations are found in the ledger by run id, and its recorded `spent_usd` is kept as a floor (`legacy_spent_usd`). Recorded spend never goes down, which also covers the ledger's 32-day reading window | `test_a_resume_from_0_24_keeps_what_was_already_spent` ($0.999 of $1, three resumes, no call), `test_a_resume_from_0_24_finds_its_earlier_calls_in_the_ledger` | Fixed |
| F-H2 Lock expiry and takeover race | #22 | Confirmed | The lock was a file with a 600-second heartbeat that was only refreshed on save; two contenders could each rename the stale lock | Replaced with an operating-system lock held on an open file (`fcntl.flock`, Windows `msvcrt.locking`). It never expires while the process lives and is freed when the process ends, so there is nothing to take over and no race. Heartbeat and lease were removed | `test_a_live_holder_keeps_the_lock_however_long_it_runs_and_only_one_takes_over_after` (a 60-second holder blocks others; after it ends, 4 simultaneous contenders → exactly 1 wins), `test_a_lock_file_left_behind_by_an_ended_process_does_not_block`, `test_two_processes_cannot_run_the_same_workspace` | Fixed |
| F-H3 Memory project isolation | #23 | Confirmed | The id hashed the name only | The id is the SHA-256 of the canonical project (resolved, case-folded where the system ignores case) plus the name. A file is loaded only if its stored project and name match. The dashboard uses its own project folder. (Legacy files: now adopted only when asked; see T-M1) | `test_the_same_conversation_name_in_two_projects_never_shares_history` (a recording provider; project A's text never reaches project B) | Fixed |
| F-M1 Legacy index adopted | #23 | Confirmed (`Session("index")` read the 0.23 list and failed) | Migration didn't check the file's shape | `index.json` is never migrated, and any legacy file must be a conversation object. Listing no longer migrates anything; legacy conversations are listed and move only when opened | `test_a_real_0_23_index_is_never_adopted_as_a_conversation` | Fixed |
| F-M2 Temp folder bypass | #24 | Confirmed | The temporary-folder exception came before the private-name check | Private names are checked first and without case. Inside the temporary folder, only the part below it counts, because Windows keeps it under `AppData` | `test_a_private_folder_inside_a_temporary_folder_is_still_refused` (.ssh, .SSH, AppData, .aws), `test_a_confirmed_audit_of_a_private_temporary_folder_is_refused`, `test_an_ordinary_temporary_project_is_allowed`, `test_a_temporary_folder_under_appdata_is_judged_by_its_own_part` | Fixed |
| F-M3 Agent chooser | #25 | Confirmed (the paid chooser could pick an unready finding) | Readiness was checked for "any" finding, not the one picked | The cheap model is only offered findings whose benchmarks have examples. With one ready finding it is chosen locally, and with none the plain rule decides. No call is made in either case | `test_the_paid_chooser_only_sees_findings_whose_examples_are_ready` (a mocked chooser asks for the unready one), `test_one_ready_finding_is_chosen_locally`, `test_the_agent_spends_nothing_before_your_examples_exist` | Fixed |

**Behaviour changes from this round:**
- A conversation now belongs to the project folder Thrift runs in. `--sessions` lists this project's conversations. Older ones are listed by `thrift-router memory legacy` (see T-M1).
- Nexus locks are freed by the operating system. On a shared network drive, locking depends on that drive supporting file locks.

## Second live trial: the subscription backend (Windows, 12 December 2026)

After Claude Code was installed and signed in to the Ultra plan, the subscription part ran for the first time:
- Try once on Haiku made exactly 1 run: "not charged", 728 tokens, API-equivalent $0.0002, with the real model id recorded.
- The ClassRoar Bingo benchmark ran 7 subscription runs (34,523 tokens, about $0.11 API-equivalent, nothing charged). Local Python passed 3/3. Haiku and Sonnet passed 0/3, which is worse than the API run (2/3 each).
- The report showed the subscription section correctly.

| Finding | Severity | Fix | Test |
|---|---|---|---|
| On Windows the prompt went to `claude -p` in the local code page (cp1252), not UTF-8. The ClassRoar template line `# ClassRoar · Quiz Bingo…` and answers with `’` reached the model garbled, so its copy of the comment line was "changed". This is the likely cause of 0/3 | High for Windows subscription users (wrong results) | `subprocess.run(..., encoding="utf-8", errors="replace")` | `test_prompts_and_replies_are_utf8_on_every_system` |
| On subscription runs the report ranked models by money, so every model showed 0% | Low | Shares follow tokens when nothing was charged | `test_subscription_report_ranks_models_by_tokens_not_zero_dollars` |

**Confirmed live with 0.26.1 (15:03):** the same benchmark on the subscription now gives Haiku 2/3 and Sonnet 2/3, the same as the earlier API run. Each remaining failure is a real model mistake: an unquoted comma in one answer, which ClassRoar's importer would also reject. Plain Python stays 3/3 at $0, so the recommendation is still "local". Across three trial runs: 21 subscription runs, 108,033 tokens, nothing charged. The report now ranks models by tokens (Haiku 56%).

## First live trial (Windows, 12 December 2026, after release)

Thrift 0.25.0 was run on Sukru's own computer against 51 real Claude Code sessions. Part 1 (offline: Usage X-ray, Setup Slimmer, helpers, session and allowance readings, a Nexus demo) worked. Part 2 (the subscription backend) was skipped because the `claude` command isn't on that computer's PATH. Four problems were found and fixed:

| Finding | Severity | Fix | Test |
|---|---|---|---|
| An operation's committed money counted every **settled** reservation again: settle entries carry only the reservation id, so filtering by operation id left them looking open. Operation limits (benchmarks, Nexus, the agent) therefore stopped early, and Nexus reported reservations as spending ($0.0234 instead of $0.0022) | Medium (over-counting: never overspends, but misleading and stops early) | `ledger.op_rows()` includes the settle entries of an operation's reservations; used by `op_committed` and Nexus | `test_a_settled_reservation_is_not_counted_on_top_of_the_real_cost`, `test_nexus_reports_the_real_cost_not_the_reservations`; two money-limit tests now use measured reservation sizes instead of relying on the over-count |
| A request with no API key crashed with a long traceback | Low | A clear message before anything is sent (0.25.1) | `test_no_api_key_gives_a_clear_message_and_sends_nothing` |
| Nexus progress said "build by haiku by haiku" | Low | The model is named once | `test_progress_lines_name_the_model_once` |
| X-ray said "reads came returned"; and images were called "text" | Low | "returned exactly the same content" | existing X-ray tests |

## Fourth review (ChatGPT)

ChatGPT confirmed the three third-review findings as fixed and found one more medium risk. It was confirmed and fixed.

| ID | PR | Verified | Root cause | Fix | Tests (all pass) | Status |
|---|---|---|---|---|---|---|
| Q-M1 Links could escape the audit | #24 | Confirmed: `list_files()` and `spend_from_logs()` checked the link's own name, not where it points, so `looks_fine.py` → `../outside/.ssh/id.py` was read. The link test **fails on the old code** | Paths were checked before links were followed | `scan.readable()` follows links to the real file and refuses it when that file is outside the project, inside a private or skipped folder, broken or looping. Both walkers use it, and linked folders are not followed. A link to an ordinary file inside the project still works | `test_links_to_files_outside_the_project_or_in_private_folders_are_never_read` (file link outside, link into `.ssh` outside, link into `.aws` inside, folder link, linked log file), `test_a_link_inside_the_project_to_an_ordinary_project_file_still_works`, `test_a_broken_link_is_ignored` (skipped only where the system forbids links, such as Windows without developer mode) | Fixed |

The report's earlier descriptions of heartbeat locking and automatic memory migration have been replaced by what the code does now.

**Release package check:** the merged code was built with `python -m build` into a wheel and source package, and installed in a new, empty virtual environment. Results:
- The wheel has 58 files, including `config.json` and the dashboard page.
- The only requirement is `anthropic`.
- `thrift-router --version`, a `--demo` request, `nexus run --demo` and `memory legacy` all worked from the installed package.
- The version number still reads 0.24.0; it changes to 0.25.0 as part of the release.

## Third review (ChatGPT)

ChatGPT found three remaining risks. All three were confirmed against the code and fixed with regression tests.

| ID | PR | Verified | Root cause | Fix | Tests (all pass) | Status |
|---|---|---|---|---|---|---|
| T-H1 Historical Nexus spend | #22 | Confirmed: `spent()` took `max(ledger, legacy, recorded)`, so once the ledger couldn't show the old spending, new spending wasn't added to it | One figure was used for two jobs: remembering the past and counting the present | Each operation is counted once, from the **whole** ledger (no 32-day window), and keeps the largest figure ever seen for it (`op_spend`), so a trimmed or replaced ledger can't make it smaller. What a 0.24.0 run recorded beyond what the ledger still shows is a separate `unrecovered_usd` baseline that later spending is **added** to. Recovered operations are not in the baseline, so nothing is counted twice | `test_new_spending_is_added_to_an_unrecovered_baseline`, `test_partly_recovered_history_is_not_counted_twice` ($0.50 recorded, $0.20 still in the ledger → $0.30 baseline, total $0.50 + new), `test_a_trimmed_or_replaced_ledger_never_lowers_the_count_across_resumes` (3 resumes after the ledger is emptied), `test_old_entries_outside_the_32_day_window_still_count` | Fixed |
| T-M1 Legacy memory ownership | #23 | Confirmed: a conversation from before projects went to the first project that opened it | Automatic adoption | Nothing is adopted automatically. Opening a name with an older file leaves it alone, and chat shows how to adopt it. `thrift-router memory legacy` lists waiting conversations and `thrift-router memory adopt NAME [--project]` brings one in. Adoption is refused if the project already has a conversation of that name. The old file is renamed, never deleted | `test_an_older_conversation_never_reaches_a_project_that_did_not_adopt_it` (a recording provider), `test_adopting_refuses_to_overwrite_a_project_conversation`, `test_the_memory_command_lists_and_adopts`, `test_old_session_files_are_adopted_only_when_asked_and_keep_their_messages` | Fixed |
| T-M2 Private folders inside the project | #24 | Confirmed: folders inside the project skipped the private check, and the audit scan itself would read files in `.ssh` | The check covered the target folder only, and only outside the project | A target inside the project is refused when any part below the project root is private. The audit scan (`scan.skipped`) never reads private folders wherever they sit. The page and the scan share one list, compared without case | `test_a_private_folder_inside_the_project_is_refused` (.ssh, .AWS), `test_the_scan_never_reads_private_folders_inside_a_project` | Fixed |

**Behaviour change:** older conversations now need `thrift-router memory adopt NAME`. Previously (in the unmerged second round) they moved automatically.

## Findings

Field order for each finding: identified by, severity, original problem, verification, root cause, resolution, source references, regression tests, test result, remaining risk, status. Every finding was identified by the ChatGPT independent code review unless marked otherwise.

### High

**H01 – Nexus may repeat potentially charged requests** · High · PR #22
- **Problem:** `nexus.py` `ask()` caught every exception and sent the task to another model.
- **Verification:** confirmed. A `TimeoutError` led to a second model being called.
- **Root cause:** confirmed refusals (an API status code, after which `core._call` releases the reservation) were not told apart from lost responses (no status code; `core._call` keeps the reservation as "unknown").
- **Resolution:** after a failure, Nexus looks at the ledger entries the attempt created. A lost entry means `outcome_unknown`: the run pauses, the reservation stays counted and the task is not sent again. A failure that used allowance (`failed_charged`) is never repeated. Only a confirmed refusal moves on to another model. `--retry-unknown` gives permission for one task and keeps the first reservation.
- **References:** `nexus.py:347` (`ask`), `core.py:241` (timeout), `core.py:266`.
- **Tests:** `test_an_unknown_outcome_pauses_and_is_not_sent_to_another_model` (timeout, connection reset, missing response), `test_retrying_an_unknown_outcome_needs_permission_and_keeps_the_first_reservation`, `test_a_run_that_used_allowance_then_failed_is_not_repeated`, `test_recovery_moves_a_refused_task_to_the_next_model`. All pass.
- **Remaining risk:** none known.
- **Status:** fixed, awaiting review.

**H02 – Nexus budget accounting across resumed runs** · High · PR #22
- **Problem:** resume used `max_usd - workspace spent_usd`, and that only grew on success.
- **Verification:** confirmed.
- **Root cause:** the workspace was treated as the record of spend.
- **Resolution (current):** the workspace keeps every attempt's operation id. Each operation's committed money (known costs plus in-flight and unknown reservations at their full bound) is read from the whole ledger and never allowed to fall. A 0.24.0 run's unrecovered spend is a separate baseline that new spending is added to (see F-H1 and T-H1). Unknown costs are never 0, and resume only gets what is left.
- **References:** `nexus.py:268` (`ledger_spend`), `nexus.py:646` (`_start`), `ledger.py:105` (`_committed`).
- **Tests:** `test_resume_counts_every_earlier_attempt_from_the_ledger` (three resumes after an unknown outcome: nothing more reserved), `test_a_resumed_run_has_only_what_is_left_of_its_limit`. Pass.
- **Remaining risk:** none known.
- **Status:** fixed, awaiting review.

**H03 – Concurrent Nexus execution** · High · PR #22
- **Problem:** two processes could resume one workspace.
- **Verification:** confirmed. Also found: a copy of the workspace loaded *before* taking a lock could repeat a task another process had just finished.
- **Root cause:** no run ownership.
- **Resolution (current):** an exclusive operating-system lock per run, held on an open file (`fcntl.flock`, Windows `msvcrt.locking`). It never expires while the process lives, and the system frees it when the process ends, so there is no stale lock and no takeover race (see F-H2). The workspace is read again under the lock. Pause and stop use the control file, so they keep working while the lock is held.
- **References:** `nexus.py:234` (`acquire`), `nexus.py:646`.
- **Tests:** `test_two_processes_cannot_run_the_same_workspace` (two spawned processes, exactly one call), `test_a_live_holder_keeps_the_lock_however_long_it_runs_and_only_one_takes_over_after`, `test_a_lock_file_left_behind_by_an_ended_process_does_not_block`, `test_pause_still_works_while_another_process_holds_the_lock`, `test_a_stale_copy_loaded_before_the_lock_does_not_run_a_finished_task_again`. Pass.
- **Remaining risk:** locking across two computers depends on the shared drive supporting file locks.
- **Status:** fixed, awaiting review.

**H04 – Memory privacy and session isolation** · High · PR #23
- **Problem:** other conversations' titles and a related summary were added to every request. `a/b` and `a_b` shared a file, and `index` clashed with the index.
- **Verification:** confirmed.
- **Root cause:** sharing was on by default and filenames were sanitised names.
- **Resolution:** private by default. `memory.share_across_sessions` and `memory.share_across_projects` are both off. When sharing is on, only conversations from the same project are used. Files are `sessions/s-<sha256 of project and name>.json` with the readable name and project inside, and the index lives in `memory-index/`. Conversations from earlier versions are never adopted automatically; `thrift-router memory adopt NAME` brings one into the current project (renamed `.json.migrated`, never deleted; see F-H3 and T-M1).
- **References:** `memory.py:39`, `memory.py:103`, `memory.py:229`.
- **Tests:** `test_names_that_used_to_collide_are_separate_conversations`, `test_other_conversations_never_reach_the_provider_by_default` (a recording provider), `test_sharing_is_opt_in_and_stays_inside_the_project_unless_widened`, `test_old_session_files_are_adopted_only_when_asked_and_keep_their_messages`, `test_the_same_conversation_name_in_two_projects_never_shares_history`, `test_an_older_conversation_never_reaches_a_project_that_did_not_adopt_it`. Pass.
- **Remaining risk:** two projects opened from the same folder are one project.
- **Status:** fixed, awaiting review.

**H05 – Learning evidence duplication** · High · PR #23
- **Problem:** the read position was taken before the lock, and the lock was released before appending.
- **Verification:** confirmed.
- **Root cause:** the sync was not one transaction, and its rows had no ids.
- **Resolution:** the whole sync runs under `paths.named_lock("learning")`. Each row's id is its ledger byte position. Rows already filed are skipped, and duplicates are ignored on reading. A 0.23.0 index is rebuilt once.
- **References:** `learning.py:81`, `learning.py:143`, `paths.py:108`.
- **Tests:** `test_a_crash_after_filing_but_before_the_index_moves_on_does_not_duplicate`, `test_concurrent_syncs_never_duplicate_evidence` (3 processes, 200 rows), `test_repeated_sync_is_idempotent_and_a_rebuild_gives_the_same_answer`, `test_an_index_from_0_23_is_rebuilt_once_with_ids`. Pass.
- **Remaining risk:** none known.
- **Status:** fixed, awaiting review.

**H06 – PowerPoint exporter silently loses content** · High · PR #24
- **Problem:** code was cut to 300 characters and paragraphs to 220.
- **Verification:** confirmed.
- **Root cause:** slicing was used instead of splitting.
- **Resolution:** paragraphs are split at word boundaries (420 characters), code in 14-line pieces, and slides are packed by item count (7) and text amount (900), with continuation slides. Nothing is dropped and the order is kept.
- **References:** `exporters.py:314`, `exporters.py:358`.
- **Tests:** `test_every_marker_survives_in_the_slides_in_order`, `test_continuation_slides_stay_readable`, `test_the_long_pptx_opens_in_a_real_reader`. Pass.
- **Remaining risk:** very long answers make many slides.
- **Status:** fixed, awaiting review.

### Medium

| ID | Verification | Root cause → resolution | References | Tests (all pass) | Remaining risk | Status |
|---|---|---|---|---|---|---|
| M01 Unnecessary escalation | Confirmed | Auto escalated with no checks and on inconclusive checks → with no checks, one model is used and the reason recorded; escalation happens only on a **failed** check | `nexus.py:584` | `test_auto_without_checks_uses_one_model_and_explains_why`, `test_auto_does_not_escalate_an_inconclusive_check` | none | Fixed |
| M02 Parallel is sequential | Confirmed | Docs said "at once" → described accurately as independent parts run one after another (avoids thread-safety risk in accounting) | `nexus.py` docstring, README | docs | no speed-up from parallel mode | Fixed (documented) |
| M03 Parts lose requirements | Confirmed | Requirements weren't passed; supplied parts weren't checked → every part gets the requirements and check names; parts must be text, ≤ 2,000 characters and ≤ `--max-parts` | `nexus.py:136`, `nexus.py:522` | `test_every_part_gets_the_shared_requirements_and_checks`, `test_supplied_parts_are_validated` | none | Fixed |
| M04 Failed models not counted | Confirmed | Counted after success → counted before dispatch (`models_attempted`) | `nexus.py:347` | `test_a_failed_model_counts_towards_the_model_limit` | none | Fixed |
| M05 Time limits incomplete | Confirmed | Checked between calls only → the remaining time is passed to `_call(timeout=…)` (API `with_options(timeout)`, `claude -p` timeout). A call that runs out of time is recorded as unknown, with its reservation kept | `nexus.py:384`, `core.py:241` | `test_the_remaining_time_is_passed_to_the_call` | a provider may finish work after the client gives up (recorded as unknown) | Fixed |
| M06 Review by the same model | Confirmed | `role_line(avoid=)` fell back to the builder → returns none; "no independent review" is recorded and not claimed | `nexus.py:494` | `test_review_with_one_allowed_model_does_not_claim_an_independent_check`, `test_debate_never_reviews_with_the_same_model` | none | Fixed |
| M07 Invalid model JSON | Confirmed (array → crash) | Any JSON was accepted → strict `parse_review`/`parse_parts` (object only, verdict PASS/FAIL, problems a list of text, empty or over 20,000 characters refused); no repair call | `nexus.py:109` | `test_bad_review_json_is_refused_without_a_crash` (7 cases), `test_an_invalid_review_stops_the_loop_without_a_repair_call`, `test_an_invalid_split_falls_back_to_one_part` | none | Fixed |
| M08 Unknown costs as zero | Confirmed in Nexus comparisons and Model Day; the main benchmark already labelled them ("+ unknown") and refused cost-per-result | Nexus: unknown stays `None` and comparisons say so. Model Day: an unknown cost counts as the whole share | `nexus.py:750`, `modelday.py:117` | `test_unknown_costs_stay_unknown`, `test_model_day_never_counts_an_unknown_cost_as_zero` | none | Fixed |
| M09 Misleading conclusions | Confirmed | 0 vs 0 gave "one model is enough"; "fewer calls" was unchecked → outcomes: insufficient evidence, both strategies failed, equivalent verified quality, better quality at higher or lower cost, lower cost at equivalent quality, incomplete accounting information; a note says no statistical confidence is claimed | `nexus.py:750` | `test_five_failures_on_both_sides_are_not_called_enough`, `test_equal_calls_are_not_described_as_fewer`, `test_better_and_cheaper_outcomes_are_named` | small samples remain small | Fixed |
| M10 Filename collisions | Confirmed | as H04 | `memory.py:39` | as H04 | none | Fixed |
| M11 Compression loses information | Confirmed, plus a data-loss path: messages were removed **before** summarising, so a budget stop saved a trimmed chat with no summary | Chunks of 12,000 characters, never cut; nothing removed until every chunk is summarised; the prompt keeps constraints, open tasks and code | `memory.py:141`, `core.py` `_summarise` | `test_long_messages_are_summarised_in_chunks_not_cut_short`, `test_a_failed_summary_keeps_the_original_messages` | a summary is still a summary | Fixed |
| M12 Inefficient related search | Confirmed | Opened every file → ranks index keywords and opens the winner only | `memory.py:299` | `test_related_search_opens_only_the_winning_conversation` (301 conversations, 1 file opened, under 2 s) | none | Fixed |
| M13 Concurrent memory updates | Confirmed | Stale read-modify-write → lock plus revision; a stale copy merges its new messages | `memory.py:156`, `memory.py:170` | `test_two_processes_adding_to_one_conversation_lose_nothing`, `test_a_stale_copy_is_merged_not_overwritten` | two concurrent compressions keep the longer summary | Fixed |
| M14 Old feedback ignored | Confirmed | 2,000-entry cap → durable `learning/ops.jsonl` | `learning.py:55` | `test_feedback_on_a_very_old_request_still_counts` | the file grows with use (one short line per request) | Fixed |
| M15 Agent spends before checking | Confirmed (`choose` called the cheap model before the example check) | The model only helps choose when a drafted benchmark already has real examples; otherwise the plain rule is used and nothing is spent | `agent.py:70`, `agent.py:110` | `test_the_agent_spends_nothing_before_your_examples_exist` (fails on old code) | none | Fixed |
| M16 Request size | Confirmed | No limits → body ≤ 40 MB checked before reading (413), bad Content-Length → 400, JSON object only, ≤ 10 files, base64 length checked before decoding and decoded strictly | `web.py:33`, `web.py:120`, `web.py:161` | `test_a_huge_request_is_refused_before_it_is_read`, `test_a_bad_content_length_is_refused`, `test_bad_base64_and_oversized_files_are_refused` | none | Fixed |
| M17 Unsafe decompression | Confirmed | Unbounded read → ≤ 25 MB (header and bounded read), ratio ≤ 200, malformed ZIP/XML → `FileError` | `files.py:32` | `test_a_zip_bomb_is_refused_before_it_is_unpacked`, `test_a_tightly_compressed_file_is_refused`, `test_a_broken_word_file_gives_a_clear_error`, `test_a_zip_without_a_document_or_with_bad_xml_gives_a_clear_error` | none | Fixed |
| M18 Reader tests skipped | Confirmed | A `documents` CI job installs real readers (test-only) and `THRIFT_REQUIRE_READERS=1` turns skips into failures | `.github/workflows/tests.yml` | CI job; `test_the_pdf_opens_in_a_real_reader…`, `test_the_word_file_opens_in_a_real_reader…` | none | Fixed |
| M19 Dashboard formats | Confirmed | Four formats → all seven, with MIME types, buttons and file names | `web.py:27`, `web/index.html` | `test_the_dashboard_exports_every_format` (7), `test_the_page_offers_every_format` | none | Fixed |
| M20 Unrestricted scanning | Confirmed | Any folder → outside the project needs confirmation (409); home, drive roots, system and private folders are refused | `web.py:43`, `web.py:192` | `test_scanning_outside_the_project_needs_confirmation`, `test_private_and_system_folders_are_never_scanned` | the private-folder list can't be complete | Fixed |
| M21 MCP docs | Confirmed | Docstring updated to all formats | `mcp_server.py:49` | `test_mcp_docs_list_every_format` | none | Fixed |

### Subscription backend findings (verified individually)

| # | Finding | Verification | Evidence | Tests | Status |
|---|---|---|---|---|---|
| 1 | Hooks enabled | Already fixed | `claude_code.py:39` `{"disableAllHooks": true}`, `--setting-sources ""` | `test_run_strips_api_billing_and_runs_isolated` | Already fixed |
| 2 | Unreserved API charges | Already fixed | billing variables removed (`claude_code.py:36`); an `apiKeyHelper` or API key in settings is refused (`claude_code.py:140`) | `test_run_strips_api_billing_and_runs_isolated`, `test_an_api_key_in_claude_code_settings_is_refused` | Already fixed |
| 3 | Unknown backend falls back to API | Already fixed | `core.py:148` raises `ValueError` | `test_unknown_backend_and_wrong_client_are_refused`, `test_cli_refuses_an_unknown_backend_before_anything_is_sent` | Already fixed |
| 4 | Injected clients bypass safeguards | Already fixed | `core.py:154` refuses a non-Claude-Code client on that backend; a demo of the backend is now labelled `claude-code` (`core.py:155`) | `test_unknown_backend_and_wrong_client_are_refused`, `test_a_demo_of_the_subscription_backend_is_labelled_as_one` | Already fixed (demo label added) |
| 5 | Lost calls break ledger reads | Already fixed | `ledger.py:169` skips entries without `res_id` | `test_a_lost_run_without_res_id_does_not_break_the_report` | Already fixed |
| 6 | Resume mixes backends | Already fixed | `benchmark.py:446` | `test_benchmark_resume_refuses_a_different_backend` | Already fixed |
| 7 | Rankings treat subscription as equal-cost | Already fixed; tightened | tokens are compared only when **all** equally reliable strategies are subscription runs (`benchmark.py:734`), so an API strategy with unknown cost is not ranked on tokens | `test_subscription_ranking_uses_tokens_not_dollars`, `test_tokens_are_compared_only_between_subscription_runs` | Fixed |
| 8 | Reports label runs as API | Already fixed | `ledger.py:415` subscription section | `test_report_has_a_subscription_section` | Already fixed |
| 9 | Attachments rejected after routing | Already fixed | refused before any run | `test_files_are_refused_before_any_run` | Already fixed |
| 10 | Output beyond the preflight limit | Partially fixed (platform limit) | the reservation holds input bound plus `max_tokens` (`core.py:367`), but `claude -p` can't cap output; real usage is recorded and counts against the next runs. Documented as best-effort | `test_token_cap_stops_before_running` | Partially fixed |
| 11 | Errors discard usage | Already fixed | `core.py:378` records error usage; unreadable output is recorded as lost with the reservation kept | `test_error_result_keeps_its_usage`, `test_failure_before_sending_releases_the_reservation` | Already fixed |
| 12 | Cap omits cache reads | Already fixed | `core.py:342` | `test_token_cap_counts_cache_reads` | Already fixed |
| 13 | Concurrent runs exceed cap | Already fixed (check and reserve under `locked()`, `core.py:361`); no direct test before | — | **new:** `test_concurrent_runs_cannot_together_pass_the_daily_token_cap` (6 threads) | Already fixed, now tested |
| 14 | Batch safeguards | Already fixed | `core.py:893` | `test_batches_need_the_api`, `test_batch_status_and_collect_need_the_api` | Already fixed |
| 15 | Aliases instead of resolved ids | Already fixed | `benchmark.py:158` | `test_result_and_request_use_the_model_that_answered` | Already fixed |
| 16 | Blocked by dollar budgets | Already fixed | `core.py:266` subscription path skips money reservation | `test_strict_money_budget_does_not_block_subscription_calls`, `test_earlier_api_spend_at_the_limit_does_not_block_the_subscription` | Already fixed |

Subscription mode never switches to paid API use: an unknown backend is refused, a wrong client is refused, and billing variables and settings are removed from every run.

## New risks found and fixed during the work (identified by Claude)

1. **Memory data loss:** `compress()` removed old messages before summarising, so a budget stop saved the trimmed chat without a summary (M11).
2. **Excel export dropped text** around tables. It now goes on a "Text" sheet (`test_excel_keeps_the_text_around_tables`).
3. **Nexus stale copy:** a workspace loaded before taking the lock could repeat a finished task (H03 test).
4. **Model Day** counted unknown costs as $0 when splitting its budget (M08).
5. **Benchmark ranking** could compare an API strategy with unknown cost against a subscription run on tokens (subscription #7).
6. **Dashboard uploads** with the same file name overwrote each other in one folder. Each upload now gets its own folder.
7. **Found by CI on #24:** the first version of the M20 scan guard refused temporary folders on macOS (`/private/var`) and Windows (`AppData\Local\Temp`) and so blocked the dashboard's own project in tests. The project the page was opened for is now always allowed, and temporary folders are not treated as private.

## Comprehensive audit (section 6)

Inspected beyond the listed findings: core routing and Try once, accounting and ledger, subscription backend, Subscription Saver (allowance), Usage X-ray, Setup Slimmer, Fresh Start (browser extension), safe resume, the agent, Model Day, memory, learning, playbook, Nexus, document generation, dashboard, CLI, MCP server, configuration, dependencies and GitHub workflows.

- **Browser extension:** content scripts on `claude.ai` only, with no network calls, no storage and no extra permissions. No issue found.
- **Workflows:** publishing uses PyPI Trusted Publishing on release or manual dispatch with `skip-existing`, with no stored tokens. The tests workflow has no `permissions` block (default token rights). This is low risk, not changed.
- **Dependencies:** the runtime needs `anthropic` only; document readers are test-only in CI.
- **Prompt injection:** Nexus passes other models' text as marked data. Playbook notes are the user's own files. Shared memory is now opt-in.
- No further high-risk or medium-risk issues were found beyond the six above.

## Backwards compatibility

- Old `sessions/NAME.json` conversations stay where they are until you adopt one into a project (`thrift-router memory legacy` and `thrift-router memory adopt NAME`). Adopting renames the old file, never deletes it. The 0.23.0 `sessions/index.json` is recognised as metadata and is never adopted.
- A 0.23.0 learning index is rebuilt once.
- 0.24.0 Nexus workspaces load. Their earlier operations are found in the ledger by run id, and any spend the ledger no longer shows is kept as a baseline that new spending is added to.
- **Behaviour changes:**
  - Memory sharing between conversations is now **off** by default, and each conversation belongs to one project folder.
  - Nexus no longer retries timeouts on another model.
  - Auto mode without checks uses one model.
  - Long slide decks gain continuation slides.
  - Excel files with tables gain a "Text" sheet.
  - The dashboard refuses scans outside the project unless you confirm, and private folders are never scanned, inside or outside the project, including through links.

## Release readiness

Ready for Sukru's release decision:

1. Four independent reviews by ChatGPT. Every high and medium finding is fixed with regression tests, and no high risk is outstanding.
2. CI passes on Windows, macOS and Ubuntu (Python 3.10 and 3.13) on all four pull requests, including the `documents` job.
3. The package builds and installs cleanly.
4. On approval: merge #22, #23, #24 and #25 in that order, set the version to 0.25.0, publish to PyPI and create the GitHub release.

**Known limitations (not defects):**
- The subscription output-token cap is best-effort, because the Claude command line can't cap a run's output.
- Nexus parallel mode runs parts one after another.
- Locking on network drives depends on file-lock support.
- Small benchmark samples carry no statistical confidence.

**Recommended before the release is called stable:** one supervised live run on the subscription backend and one small capped API run, because none of this has been tried against real models.

## Nexus live runs (12 December 2026, 0.26.1, Windows, subscription)

- `nexus run --mode auto` (is_palindrome task, checks code_syntax and has_code): Haiku built it alone and the checks verified it. 1 task, 2.8 s, nothing charged.
- `nexus run --mode review --rounds 1` (median task): Sonnet built, Opus reviewed, verified. 2 tasks, 5.1 s, nothing charged.
- Report after the whole trial: 25 subscription runs, 111,514 tokens, $0 charged (about $0.29 API-equivalent). No errors.

## Live trial 2 (12 December 2026, 0.26.1, Windows, subscription)

Ran: the cost coach end to end, cheaper helpers written and used once, a handover from that real session, a rule saved from a real benchmark, Model Day against it, and the status-line setup. 67 subscription runs in the day, nothing charged. Findings, all fixed in 0.26.2 with tests:

- **The coach recommended keeping Opus.** All four strategies passed 6/6 tickets, and Opus used the fewest raw tokens, so token ranking picked it. Tokens on Opus use far more allowance than on Haiku. Subscription benchmarks now rank by API-equivalent cost (an estimate of allowance use) and fall back to tokens only when that is missing.
- **Model Day reported "haiku" as a newer model.** Claude Code lists family names, not versions, so a family name was compared with a pinned id. Family names are no longer treated as models; Model Day says new-model detection needs the Models API, and `--model` still works. Its verdict now compares allowance use on the subscription.
- **The report showed Opus twice** (by id and by family). Subscription runs are grouped by family.
- **`session status` asked for setup right after setup.** It now says the status line is ready and readings follow the next interactive response.

Worked as intended: the coach drafted a benchmark, waited for real examples, then tested them with no repeated calls on resume; helpers were written and the quick-edit helper made the edit; the handover was built from the real log with zero model calls; Model Day ran within its budget and changed no rule.

## Review round 5 (ChatGPT, 12 December 2026) - fixed in 0.27.1

| Id | Finding | Verified | Fix |
|---|---|---|---|
| H01 | Dashboard jobs share one Thrift object, so a benchmark's labels and allowance check (and the Claude Code time limit) could reach a Nexus run going at the same time | Yes | Each page Nexus run gets `Thrift.isolated()`: its own per-run state and its own Claude Code client; the budget and ledger stay shared and locked |
| H02 | Dashboard resume saved the workspace before taking the run's lock, so it could overwrite a run going in another window or process | Yes | Resume no longer writes before `start()`, which reads the workspace again under the lock; a busy run shows 🔒 and is left untouched. Resume also refuses a different backend, like the command line |
| H03 | An OpenAI answer without usage was settled at $0 | Yes | Recorded as unknown cost; the reservation (the most it could cost) stays counted |
| M01 | Consensus with `--max-models 2` and ChatGPT fell back to one model | Yes | The model count is checked after outside models are added |
| M02 | A Codex run that failed without usage was treated as free and moved on | Yes | Recorded as unknown and the run pauses (`--retry-unknown` to send again). Only a Codex that could not start at all counts as nothing sent |

Tests: 8 new (dashboard resume under another process's lock, isolated per-run state, client clone, OpenAI without usage, Codex without usage, Codex that can't start, a Codex failure pausing a run, consensus with two models).

## 0.27.2 stabilisation (review of 0.27.0 by ChatGPT, 12 December 2026)

Sources: ChatGPT's review comments on [PR #29](https://github.com/sukrudurak/thrift/pull/29#issuecomment-7654129170) and [PR #35](https://github.com/sukrudurak/thrift/pull/35#issuecomment-7655533090), and Sukru's brief. 0.27.1 (already published) fixed part of these; this release completes them. **Not merged or published: awaiting independent review and Sukru's approval.**

### H01 (high): dashboard financial accounting concurrency. **Fixed and tested.**
- **Reported:** a demo benchmark switches the process-wide ledger while a Nexus run, started outside the shared lock, writes live entries; the two can mix. Simultaneous starts could both be admitted.
- **Root cause:** the ledger file was chosen by one global (`ledger.LEDGER_NAME`) that the dashboard swapped during demo benchmarks, and `Thrift(demo=True)` also set it. Nexus workers didn't take the page's paid-action lock, and the "already running?" check and the start were two steps.
- **Changes:** the ledger choice is now per thread (`ledger.using(name)`); the process default is never changed by the dashboard, and a demo `Thrift` built inside `using()` leaves it alone. Every paid page action (ask, audit, benchmark, Nexus) holds the same lock and pins its own ledger. Nexus takes the lock without waiting at admission and hands it to its worker, which releases it in `finally` however the run ends; a rejected start releases it at once. Other requests wait at most 2 seconds and then get a clear 409, so nothing hangs. Pause and stop never take the lock, so they can't deadlock. 0.27.1's per-run state copy (`Thrift.isolated()`) stays.
- **Files:** `ledger.py`, `core.py`, `cli.py`, `web.py`.
- **Tests (`tests/test_dashboard_concurrency.py`, 7):** per-thread ledger choice; a demo benchmark while a live Nexus call is in flight (refused, no switch, nothing misplaced); a demo benchmark after a live run (demo ledger only); four simultaneous starts (exactly one admitted); the lock released after a provider crash; the lock released after a rejected start; pause and stop during a run. Four of these fail on the 0.27.1 code and pass now.
- **Limitations:** two *separate* dashboard processes are still separate pages; each process keeps its own lock, and the ledger file lock keeps their writes whole. The lock covers paid actions from one page.
- **Commit:** 3940621.

### H02 (high): dashboard workspace corruption. **Fixed and tested.**
- **Reported:** resume saved a stale workspace before taking the run's OS lock.
- **Root cause:** `web.py` called `run.save()` for resumes before `start()` acquired ownership.
- **Changes (code in 0.27.1, commit 4021199):** resume no longer writes before ownership; `start()` acquires the lock, reloads the newest workspace and only then continues; retry consent is passed in memory and applied after the reload. The command line follows the same path. 0.27.2 adds the missing regression tests.
- **Files:** `web.py`, `nexus.py`, `tests/test_nexus_ownership.py`.
- **Tests (6):** a stale copy can't undo work another owner finished (no calls, tasks, operation ids and spend preserved); resume continues from the newest workspace without repeating the paid build; resume against a run owned elsewhere changes nothing; retry consent travels in memory and is needed to resend (with and without); a 0.26 workspace still resumes. The dashboard-level test from 0.27.1 (resume while another process holds the lock) still passes.
- **Commit:** f03a393 (tests), 4021199 (fix).

### H03 (high): OpenAI missing usage accounting. **Fixed and tested.**
- **Reported:** an answer with no usage settled at $0; malformed usage could throw before recording.
- **Root cause:** missing counts defaulted to 0; `int()` on malformed values; every HTTP error was treated as "not charged".
- **Changes:** the response must be valid JSON and an object; usage counts must be whole numbers of zero or more (no bools, text, fractions or negatives) and cached tokens can't exceed input. Anything else is recorded as unknown cost, the reservation stays counted, and a run pauses (never retried without `--retry-unknown`). A usable answer whose usage is missing is kept, with its cost unknown. HTTP 400, 401, 403, 404, 409, 413, 415, 422 and 429 release the reservation; 408, 5xx and other codes after sending are unknown. Configured prices must be finite and not negative (checked when enabling and before every call). A real cost above the reservation is recorded in full.
- **Files:** `guests.py`, `nexus.py` (an unexpected error from an outside model is never taken as a refusal).
- **Tests (`tests/test_nexus_guests.py`):** content without usage, empty usage, a missing count, text, fractional, bool and negative counts, impossible cached counts, non-object usage, invalid JSON (two kinds), non-object JSON (three kinds), seven HTTP codes, connection loss, valid usage, cost above the estimate, six kinds of invalid prices, three invalid prices when enabling, and an unknown outcome pausing a Nexus run with one call recorded.
- **Limitations:** tested with simulated OpenAI responses only; no live OpenAI call has been made.
- **Commit:** c4b07c3.

### M01 (medium): ChatGPT excluded from consensus. **Fixed and tested.**
- **Reported:** with `max_models=2`, consensus checked the Claude count before adding ChatGPT and fell back to one model.
- **Changes:** the full participant list (Claude plus requested outside models) is built before the check (0.27.1); 0.27.2 refuses a run whose limit can't fit them (`--max-models 2 or more`, with the reason, before anything is sent), so an outside model you asked for is never dropped silently.
- **Files:** `nexus.py`.
- **Tests:** limit 1 (refused clearly), limit 2 (one Claude plus ChatGPT), limit 3 (two Claude plus ChatGPT), never more models than the limit, ChatGPT off (refused, nothing sent), ChatGPT failing during consensus (paused, not paid again).
- **Commit:** c4b07c3.

### M02 (medium): Codex uncertain failure accounting. **Fixed but awaiting verification.**
- **Reported:** a failed Codex run without usage was treated as using nothing.
- **Changes:** only positive evidence counts as "nothing sent": Codex could not be started, or it exited normally with an error before starting a turn (for example not signed in). Anything after a turn started, a run killed by a signal, a timeout, or a success without a usage event is recorded as unknown use of your ChatGPT limits; partial usage is kept; the run pauses and needs `--retry-unknown`. The report counts these as "with unknown usage".
- **Files:** `guests.py`, `ledger.py`.
- **Tests:** Codex unavailable, sign-in failure before dispatch, partial event stream then non-zero exit, killed during generation, timeout after dispatch, missing final usage event, success with usage, malformed counts in the stream, resume after an uncertain outcome (consent needed). The old test that assumed "no usage means no charge" was corrected.
- **Why awaiting verification:** the event names (`thread.started`, `turn.started`, `turn.completed`, `turn.failed`) follow Codex's documented `--json` output but have not been seen live. A live run with your ChatGPT sign-in will confirm them.
- **Commit:** c4b07c3.

### Cross-provider consistency review
- **Claude API:** an answer with missing or malformed usage was priced from zeros. Now it's unknown (`outcome: no_usage`), and the reservation stays counted. Error responses with a status code still release, as before: Anthropic doesn't bill error responses. OpenAI 5xx is treated more cautiously because its billing on server errors isn't documented.
- **Claude Code (subscription):** a run without usage recorded 0 tokens and freed its token hold. Now it's flagged `usage_unknown`, and the hold keeps counting against the daily token cap. An error without usage is recorded as a lost run rather than an error that used 0 tokens.
- **Benchmarks, agent, Nexus and reports** all read the same ledger entries, so they inherit these rules. Workspace recovery uses each operation's reservations and settlements (unchanged since 0.25.2).
- **Commit:** ba19743.

### Testing (actual results)
- **Executed:**
  - Full suite: 517 passed (Python 3.13, Linux).
  - Each new concurrency test was checked to fail on the old code.
  - Package built (sdist and wheel 0.27.2).
  - Clean install into a new virtual environment.
  - CLI smoke from the clean install: version, demo question, Nexus review, guests list and enable (refusals for `--via api` without a model, and for `--max-models 1` with ChatGPT), consensus with ChatGPT at `--max-models 2`, and the report's outside-model section.
  - Dashboard smoke from the clean install with `--web --demo`: list runs, start a run, run detail, benchmark, resume of a finished run, spending.
- **CI:** Windows, macOS and Ubuntu on Python 3.10 and 3.13, plus the documents job. Results are on the pull request.
- **Not performed:** live OpenAI or Codex calls (no permission and no sign-in); live dashboard use on Windows.
- **Known, unrelated to these findings:** in `--demo`, a Nexus review says "review invalid" because the demo client's review reply isn't JSON. It happens on main too. It's a demo-only wording issue and was left alone, since this release adds no features.

## 0.27.2, review 6: financial integrity, ledger isolation and provider accounting

ChatGPT reviewed 0.27.1 (commit 5771c31) and found H01 and H03 only partly resolved and M03 outstanding. This branch (`fix/review-6-financial-integrity`) builds on the earlier 0.27.2 work (PR #37) and supersedes it. References: [PR #29 review](https://github.com/sukrudurak/thrift/pull/29#issuecomment-7654129170), [PR #35 review](https://github.com/sukrudurak/thrift/pull/35#issuecomment-7655533090), [PR #36](https://github.com/sukrudurak/thrift/pull/36). **Not merged or published. Independent verification by ChatGPT has not happened yet**, so nothing below is "independently verified".

### Reproduced first
The new tests in `tests/test_financial_integrity.py` were run against PR #37's code before the fix. 19 of 25 failed, including: a live Nexus run beside a demo benchmark (library level, not just the dashboard), a live agent beside a demo job, a reservation whose settlement moved when the default changed mid-call, duplicate and conflicting settlements, untrustworthy amounts recorded as costs, unknown usage winning a ranking, Model Day calling unknown allowance "the same", and a Nexus task with unknown usage recorded as 0 tokens. All 25 pass now.

### H01 (high): global ledger concurrency and isolation. **Fixed and tested.**
- **Problem:** the ledger was chosen by a process-wide variable. `Thrift(demo=True)` and the dashboard changed it, so a demo job could move a live job's records. 0.27.1's test checked object isolation, not ledger records.
- **Root cause:** ledger selection was ambient global state, not something an operation owned.
- **Architectural correction:**
  - Each `Thrift` has a fixed `ledger_name` and a `ledger.Books(name)` object, which is handed to its `Budget`. Reservations, settlements and spend checks always use that ledger.
  - Every `Thrift` method and every Nexus `Run` method runs pinned to its object's ledger (`ledger.pin_methods`). So do outside-model calls, agent runs, Model Day, benchmarks (demo or live from their own arguments) and audit test calls (always live) (`ledger.pinned_to`).
  - The pin is thread-local and restored in `finally`, so exceptions can't leave a thread on the wrong ledger. Worker threads re-pin at every method call.
  - The module default is only a fallback for code outside any job, such as a `--demo` report. A demo `Thrift` created inside a pinned job never changes it.
  - Existing ledger files are unchanged. On the dashboard, live paid actions still take turns, as PR #29 asked. Demo actions no longer need a turn, so no global lock blocks them.
- **Files:** `ledger.py`, `core.py`, `nexus.py`, `guests.py`, `agent.py`, `modelday.py`, `benchmark.py`, `audit/report.py`, `web.py`, `cli.py`.
- **Tests (barriers and events, no sleeps; all read ledger files and balances):**
  - Live Nexus beside a demo benchmark.
  - Live agent beside a demo job.
  - Two live Nexus runs in flight at the same moment, each spend equal to its own calls.
  - Two demo jobs at once.
  - A reservation, its settlement and its call staying in one ledger while another job switches the default and finishes.
  - An exception inside a demo job.
  - Stopping a background run mid-call (every reservation settled in its own ledger).
  - An interrupted call surviving a restart (held, counted, not re-sent).
  - The dashboard: a demo benchmark beside a live call in flight, one admission out of four, lock recovery after a crash and after a rejected start, pause and stop during a run, and a live question waiting its turn.
- **Limitation:** subprocess safety relies on the ledger file lock (unchanged). Each process pins its own jobs, and child processes start with the default.
- **Commits:** 5979fc2, 5c73c65, 62d6563.

### H03 (high): invalid OpenAI usage accounting. **Fixed and tested.**
- **Problem:** malformed, negative, wrongly typed or non-object answers weren't fully protected and could throw before recording.
- **Correction:**
  - One validation path for all providers. `accounting.trusted_usage` and `guests._count` accept only whole numbers of zero or more, so bools, text, fractions, NaN, infinity, arrays, objects, missing fields and impossible cached counts are all refused. Prices, reservations and settlements must be finite non-negative amounts (`_money`).
  - Untrustworthy figures are never turned into 0. They become `unknown` and the reservation stays counted.
  - Outcome states recorded: confirmed (settled), confirmed zero (released, for HTTP refusals, Codex that never started, or Codex stopping before a turn), unknown expenditure (`no_usage`, `invalid_response`), unknown execution outcome (`lost`), and awaiting reconciliation (an `unknown` settlement listed by `thrift-router reconcile`).
  - Settlement is idempotent: the same settlement again is a no-op, and a different one raises `SettlementConflict`. An unknown outcome is settled only by `reconcile()` (amount and source) or with recorded evidence.
  - OpenAI's request id is kept for reconciliation. A usable answer with unknown cost is kept and marked. A run pauses on unknown outcomes and needs `--retry-unknown` to resend.
- **Files:** `guests.py`, `accounting.py`, `ledger.py`, `core.py`, `nexus.py`, `cli.py`.
- **Tests:**
  - All 17 requested scenarios: missing usage, empty usage, missing counts, negative, text, bool, NaN and infinity, invalid cached counts, invalid JSON, arrays and other non-objects, connection loss, timeout after dispatch, confirmed usage, cost above the reservation, duplicate and conflicting settlement, restart with unresolved reservations (`reconcile` lists and settles after a fresh start), and resume after an uncertain operation.
  - Also: nested counts, invalid prices and amounts, and HTTP classification.
- **Limitation:** only simulated OpenAI responses. No live OpenAI call has been made.
- **Commits:** 62d6563, 084b8a1 (and c4b07c3 from PR #37).

### M03 (medium): successful Codex responses without usage. **Fixed and tested; live Codex format awaiting verification.**
- **Problem:** a success without usage didn't clearly record unknown allowance use.
- **Correction:**
  - Success and measurement are separate. A successful run is kept and never resent, with `usage_unknown`. When some counts are valid, they are kept as partial usage (`usage_partial`).
  - Unknown usage makes a strategy's tokens and API-equivalent unknown, never smaller, so it can't win a ranking ("insufficient evidence on allowance").
  - Model Day says unknown instead of "the same". Result totals are `None` instead of a smaller sum.
  - Subscription token holds stay counted for unmeasured Claude Code runs, so the daily cap (Subscription Saver's money-free guard) stays conservative.
  - The CLI, report, dashboard and Nexus summary all say "usage unknown". API-equivalent dollars are only ever labelled as an estimate of allowance, never as money.
- **Files:** `guests.py`, `core.py`, `accounting.py`, `benchmark.py`, `modelday.py`, `ledger.py`, `nexus.py`, `cli.py`, `web.py`, `web/index.html`.
- **Tests:** complete, missing, partial and malformed usage; failure without usage; a partial stream then termination; a benchmark and a ranking with unknown usage; Model Day; the token cap with unmeasured runs; CLI, report and dashboard reporting; and a Nexus task with unknown usage that isn't resent on resume.
- **Limitation:** Codex's real `--json` event names haven't been seen live. That needs your ChatGPT sign-in.
- **Commits:** 62d6563, 084b8a1.

### Cross-provider audit
- **Claude API, Claude Code, OpenAI and Codex** now share `trusted_usage`, `_money`, `Budget.settle` and `Budget.reconcile`, and the same outcome names. Unknown is never zero for money or allowance.
- **Nexus, agent, Model Day, benchmarks, the dashboard and the CLI** read the same entries, so they inherit the rules, and each is pinned to its own ledger.
- **Workspace recovery** keeps its reservations (reserve, settle and call share one ledger), and "sent" tasks pause on resume.
- **Reports** separate measured, estimated (API-equivalent, ceiling-priced) and unknown figures.
- **Not changed, by decision:** Anthropic HTTP error responses still release their reservation, because Anthropic doesn't bill error responses.

### Regression protection
These areas are still covered by their existing tests in the full suite, unchanged, and all pass:
- Nexus ownership and locks, concurrent CLI and dashboard resume, duplicate paid request prevention, and legacy workspace spend.
- ChatGPT with `max_models=2`.
- Memory isolation, learning deduplication, document exports, sensitive files, symbolic links, subscription routing and model availability.

One existing test was changed, and not weakened. `test_full_route_benchmark_includes_sorting_retries_and_escalation` now reads the demo ledger explicitly, because a demo benchmark no longer switches the whole process to it.

### Actual results (this branch)
- **Full suite:** 557 passed, 0 failed, 0 skipped (Python 3.13, Linux).
- **Run on the previous code:** 19 of the 25 new integrity tests failed on PR #37's code.
- **CI:** Windows, macOS and Ubuntu on 3.10 and 3.13. Results are on the pull request.
- **Build, clean install, and CLI and dashboard smoke:** recorded in the pull request description.
- **Not performed:** live OpenAI or Codex calls, live allowance use, and dashboard use on Windows.

## 0.28.0b5 beta candidate, 13 December 2026

**Release decision: NO-GO for publication pending the repository's release matrix.** The offline Linux checks below passed on the candidate. The release skill calls for the Tests workflow on Ubuntu, Windows and macOS with Python 3.10 and 3.13. The Windows and macOS jobs and the hosted workflow have not run for this commit. The task authorises preparation only. No provider calls, subscription usage, push, PR, tag or publication took place. This is an implementation and verification pass by the same author.

The isolated checkout started at remote main `f2bfcc17c2d2b31707ea2c48729f7e57738b7c21`, version 0.28.0b4. Commit `0481441` already integrated review 6. Inspection and existing tests confirmed the object-bound ledger, locked admission, conservative usage handling, reconciliation and Nexus recovery paths were present. No earlier PR was reapplied. The local implementation commit is `823b23e44c131a2fbf81515b32297e654573c250`. Version metadata and the release notes in README.md, ROADMAP.md and docs/now.md designate the next unpublished beta.

### Corrections and evidence

- Incomplete or malformed batch usage, unmatched items and ambiguous provider error results retain their holds. Collection validates the results before adding item costs. Only items with persisted costs can support release. OpenAI nested cache figures use type checks before pricing.
- Batch recovery records carry their ledger, use atomic file replacement, and serialize submission and manual recovery for the same reference. Older records can establish ownership by reservation ID. An interrupted submission can be attached to a confirmed provider ID after restart. The fixture counts one provider submission across recovery and repeated collection.
- Money held for unresolved work survives a change of day or month and remains visible to reconciliation. A final settlement remains counted if the process stops before the matching call record. Matching reconciliation retries return the recorded evidence. Ledger appends flush and fsync. Nexus pauses on an unclassified primary error after dispatch and SDK automatic retries are disabled for individual paid calls.
- Live and demo Nexus resume checks use the saved ledger and, for older runs, evidence from the other ledger. Existing concurrent agent, Nexus, dashboard, benchmark and cross-process tests inspect on-disk entries. A new barrier test races an OpenAI batch against a Claude batch under one shared allowance and observes one admitted submission, one reservation and the matching balance.
- Codex direct and guest turns share token admission. A successful unmeasured guest answer keeps its hold. Production subprocess dispatch checks the ChatGPT login, including guest use. The offline fixtures cover API-key login refusal, partial and missing usage, successful answers, totals and ranking.
- Nexus CLI status and the dashboard derive run billing from stored tasks. Tests cover API only, subscription only, both mixed directions and missing historical guest billing. A changed guest setting cannot relabel completed work. A legacy primary task can use its saved run backend. The dashboard marks unmeasured plan usage as unknown.

### Commands and results

| Check | Result |
|---|---|
| `git ls-remote origin refs/heads/main` and `git rev-parse HEAD` before edits | Same SHA, recorded above |
| Selected regression cases on a separate baseline checkout with the candidate test files, then on the candidate | 19 failed on the baseline, all 19 passed on the candidate |
| `python -m pytest -q tests/test_{financial_integrity,batch_submission,nexus_dashboard,nexus_guests,openai_review,nexus,nexus_safety,usage_trust,accounting}.py` (Bash) | 243 passed on Linux/Python 3.12.14 |
| `THRIFT_REQUIRE_READERS=1 python -m pytest -q -rs`, with Playwright Chromium installed | 650 passed separately on Linux/Python 3.10.22, 3.12.14 and 3.13.5. No skips in these runs |
| `uv build --out-dir /workspace/thrift-dist` | sdist built, wheel built from that sdist |
| Fresh virtual environment, `uv pip install --python <venv>/bin/python /workspace/thrift-dist/*.whl`, then entry points from a temporary directory outside the checkout | Installed version, demo try-once, Nexus run and status, reconcile, and dashboard passed. Chromium started a run, opened its detail and spending, and displayed all five historical billing fixtures. The CLI showed the same billing. Two demo money reservations matched two settlements, with no live ledger created |
| Archive inspection | Both distributions identify thrift-router 0.28.0b5. Wheel CRC, CLI entry point, configuration and dashboard assets checked |

The billing evidence comes from simulated HTTP, CLI event streams, interrupted writes and local ledgers. It does not establish a match to actual invoices or subscription meters. As docs/openai.md states, production reliance on OpenAI spending needs an authorised account trial. Earlier live observations elsewhere in this report belong to the versions named there. This pass tested Linux local storage and process interruption. Power failure, network filesystems, Windows file locking and macOS were outside the executed checks. Historical guest tasks without trustworthy billing evidence remain unknown.

## 0.28.0b5 independent review (Claude, 13 December 2026)

**Scope:** an independent review of the candidate above, which Codex prepared. The earlier claims were treated as claims and re-run. No paid calls and no subscription use: simulated HTTP, simulated Codex event streams and local ledgers only. Nothing was merged, tagged or published.

**Baseline and candidate:** remote `main` was still `f2bfcc17c2d2b31707ea2c48729f7e57738b7c21` (no later changes). The supplied patch applied cleanly on it. The "final local review commit" `e29b4aa` named in the brief was not available, so the review covers the patch as supplied.

### Re-run of the candidate's claims

| Claim | Independent result |
|---|---|
| 19 regression cases fail on the baseline | **20 failed** on the baseline source with the candidate's test files (`PYTHONPATH` set to the baseline, version 0.28.0b4 confirmed), 131 passed. All pass on the candidate |
| 650 passed | 650 passed on the candidate as supplied (Linux, Python 3.13.18) |
| Recorded costs equal the budget figure | Confirmed on disk: after two questions and a Nexus review run, the sum of call costs equalled `spend_summary()` to six places, with nothing held and every call row carrying its reservation id |

One trap worth recording: a first baseline run reported 151 passed, because the tests imported the installed candidate, not the baseline folder. The figures above are from the corrected run.

### Findings

| Id | Severity | Finding | Root cause and impact | Fix | Regression tests (fail before, pass after) |
|---|---|---|---|---|---|
| R1 | Medium | An expired or cancelled OpenAI batch could never be collected when its error file listed the requests that were never run | The candidate tightened the batch result parser so that only an HTTP refusal counts as "not charged". OpenAI lists a request it never executed with `"response": null` and the code `batch_expired`, which then raised "Ambiguous", so finished answers were never recorded and the whole reservation stayed held. Money was over-held, never under-counted, but the batch was stuck | A row with no response at all and `batch_expired` or `batch_cancelled`, on a batch whose final status matches, is recorded as not run. Every other shape stays ambiguous and held | `test_requests_openai_lists_as_never_run_do_not_block_an_ended_batch` (2 cases), `test_other_rows_without_an_answer_still_keep_the_hold` (3 cases, passed before and after: the tightening is kept) |
| R2 | Low | A ChatGPT task that failed or was interrupted in a new run showed "billing unknown" | Billing was stored only when a task finished. Thrift knew the sign-in or key it used at the moment of sending | Billing is recorded when the task is sent, from the same setting the call uses, and is never recomputed | `test_a_guest_task_that_never_finished_still_shows_how_it_was_billed` |
| R3 | Checked, no defect | A call interrupted before any settlement now counts against the budget until settled, however old | By design in the candidate. Verified that such a hold is listed and can be settled with `reconcile` | None needed; a test now guards it | `test_an_interrupted_reservation_can_be_cleared_after_it_is_checked` |

### Reviewed with no defect found

- **Ledger isolation:** every money and token entry is written through the object's own ledger; the demo and live tests read both files.
- **Admission:** money reservations and Codex token holds are checked and written under one file lock; the cross-provider batch race admits exactly one.
- **Usage trust:** missing, partial, negative, non-finite, boolean and nested-malformed usage all end as unknown with the hold kept.
- **Settlement:** idempotent; a crash between the settlement and the call record no longer frees money, and is not counted twice once the call row exists.
- **Double counting:** every settled reservation's call row carries its reservation id (API, OpenAI API, guests), so the new "settlement minus recorded cost" rule cannot add a cost twice.
- **Guest errors:** a lost Codex or OpenAI outcome is always `charged=True`, so its token hold is kept.

### Limitations found in review (not fixed, by decision)

- **Speed on very large ledgers:** holds are now read from the whole ledger. On a 120,000-line test ledger one budget check took about 0.6 s. Correct, but slower for heavy users; an index is future work.
- **Behaviour change:** an old interrupted reservation that used to age out after 32 days now reduces today's budget until `thrift-router reconcile` settles it.
- **`batch_expired` rows are assumed to be free** from OpenAI's wording ("could not be executed"). This has not been checked against a real invoice.
- **Proposed live check (needs Sukru's approval):** one OpenAI batch of 2 tiny requests on the cheapest configured model, cancelled straight after submission, then collected. Expected cost under $0.01, with `--max-usd 0.05`.

### Verification (actual)

| Check | Result |
|---|---|
| Full suite, `THRIFT_REQUIRE_READERS=1 python -m pytest -q -rs` (Linux, Python 3.13.18) | **657 passed, 0 failed, 0 skipped** |
| Focused financial files (12 files) | 264 passed |
| New review tests on the candidate before the fixes | 3 failed (R1 twice, R2), 4 passed |
| `python -m build` | Wheel and source package built, both 0.28.0b5; the wheel has 62 files including `config.json`, the dashboard page and the CLI entry point |
| Fresh virtual environment outside the checkout, wheel installed | Version, demo try-once, demo Nexus review run, `nexus status` ("This run uses API billing."), `reconcile` and `providers` all worked; only the demo ledger was created, no live ledger |
| Dashboard from the installed wheel, Chromium | Started a Nexus run, opened its detail (billing note shown, verified) and the Spending tab; no page errors |
| GitHub CI on commit `71745f7` (pull request #44) | **All 14 jobs passed**: Ubuntu, Windows and macOS on Python 3.10 and 3.13, plus the documents job, for both the push and the pull-request runs |

### Release decision

**GO for a pre-release (beta).** Every confirmed finding is fixed with a regression test, the full matrix is green and the package installs cleanly. Sukru approved merging and publishing on 13 December 2026. **Not a stable release:** nothing here has been matched against a real OpenAI invoice or subscription meter, and the limitations above stand.

## First live OpenAI run (13 December 2026, 0.28.0b5, Windows) - fixed in 0.28.0b6

Sukru ran the prepared live check with a real OpenAI key in an isolated Thrift folder. **No billing comparison was possible yet:** OpenAI refused every API request, so nothing was billed.

| What happened live | Thrift's accounting | Problem found | Fix in 0.28.0b6 | Test |
|---|---|---|---|---|
| Two chat calls answered HTTP 429 | Correct: each reservation was released, nothing held, nothing spent | The command ended in a Python traceback and OpenAI's reason (for example no quota) was never shown | The reason from OpenAI's error body is added to the message, and the command line ends with one clear line that says whether anything could have been charged | `test_a_refused_openai_call_says_why_without_a_traceback`, `test_a_server_error_is_reported_as_possibly_charged_and_stays_held` |
| Two batch submissions answered HTTP 400 | Correct: recorded as rejected, reservations released | Same traceback and hidden reason | Same fix | as above |
| Nexus review with ChatGPT through Codex 0.177.4: Sonnet built, the Codex turn ended with code 1 after it had started | Correct: recorded as unknown use, its 22,873-token hold kept, the run paused and was not resent | Codex stopped because it wanted an approval nobody could give | Codex runs with `approval_policy="never"`; the sandbox stays read-only | `test_codex_never_waits_for_an_approval_nobody_can_give` |
| Report after the run | - | The lost Codex run was listed as "1 call  0 tokens" | Runs whose usage is unknown are marked "+ N run(s) with usage unknown" | `test_the_report_never_shows_an_unmeasured_run_as_zero_tokens` |

**Still unverified:** a billed OpenAI call, a finished batch and a cancelled batch. The check must be repeated once the OpenAI project can make requests (the refusal reason will now be printed). The Codex fix has not been confirmed live.

### Second live run (13 December 2026, 0.28.0b6 from the branch, Windows)

| Check | What OpenAI did | Thrift's record | Result |
|---|---|---|---|
| Normal call | Answered | 74 tokens in, 76 out, $0.000045, settled | Matches the price table by hand |
| Cut-off answer (`max_completion_tokens` reached) | Answered, incomplete | 97 in, 20 out, $0.000020, marked incomplete, failed its "complete" check | Matches by hand |
| Batch A (2 prompts) | Accepted, in progress when checked | $0.0021 held, not spent | Waiting for OpenAI |
| Batch B (cancelled straight away) | Accepted, "cancelling" when checked | $0.0021 held, not spent | Waiting for OpenAI |
| Nexus review with ChatGPT through Codex | Codex ended with code 1 and nothing on stderr | Unknown use, hold kept, run paused, not resent | Safe, but the reason was shown as "no message" |

**The Codex failure was not the approval policy.** Sukru reports that the ChatGPT plan had reached its five-hour usage limit. Thrift's accounting was safe, but its message was useless. Codex gives its reason as a JSON `error` or `turn.failed` event on stdout, and Thrift now shows that reason (`test_codex_reason_is_read_from_its_own_events`). The exact wording Codex prints for a usage limit has not been captured yet, so Thrift still records such a run as unknown use and does not treat it as free.

**Still open:** collecting both batches once OpenAI finishes them, comparing the two billed calls with OpenAI's usage page, and one Codex run after the plan limit resets.


## One-week pilot review (12–18 December 2026, Windows)

Collected on 18 December 2026 from the normal Thrift data folder on Sukru's PC (read-only: `--report --days 7`, `session status`, `allowance status`, `rules`, the ledger and the saved Nexus runs). Thrift 0.29.0b1 was installed at the time of the review.

| Question | Finding | Evidence |
|---|---|---|
| Did any optional job pause wrongly? | No. No job paused at all: allowance pausing is off (no `allowance keep` limits set), and no ledger entry or Nexus run mentions a pause. | 0 pause entries; 24 Nexus runs, all `done` |
| Did any resumed job repeat a call? | No. | 93 calls, 0 duplicate `call_id`; 92 token reservations, each closed by exactly one call; 0 open holds; no task id repeated inside any of the 24 Nexus runs |
| Did status-line readings arrive? | **No.** The wrapper is installed (`allowance_statusline.py`, and `session status` says the status line is set up), but `allowance_readings.json` is still empty, so the forecast says "insufficient data". | `allowance_readings.json` = `{}` |
| How much allowance did Thrift use? | 92 Claude Code runs, 165,468 tokens (about $0.51 at API prices, not charged), plus 1 Codex run of 15,689 tokens on the ChatGPT plan. No API money: $0.0000. Haiku 43%, Sonnet 41.5%, Opus 6.9%, ChatGPT 8.7% of tokens. | `--report --days 7` |
| When was Thrift used? | Only on 12–13 December (setup day, benchmarks and Nexus trials). The normal data folder shows no use after 13 December 00:14 UTC. The Thrift Work live check on 18 December ran in its own isolated folder, so it is not in these figures. | ledger time range |

**Why no readings, most likely:** Claude Code runs the status line only in interactive terminal sessions. Thrift's own runs use `claude -p`, which never shows a status line, and there is no sign of an interactive Claude Code session since setup. The wrapper itself is covered by tests. This could not be confirmed from the PC because Claude Code's own folder is not readable from this session. Next step: open one interactive `claude` session in a terminal, send one message, then run `thrift-router allowance status`.

**Bugs found:** none. No code change was needed, so no release came out of this review.

**Rule to tidy:** a test rule, `trial-tickets` (Haiku for a one-word ticket label), was saved on 12 December during the trial. It has seen 0 requests since, so it shows "insufficient evidence". It can be removed if it is not wanted.
