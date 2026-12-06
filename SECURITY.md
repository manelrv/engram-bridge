# Security

## Threat model

engram-bridge copies memories between Engram stores and pushes them to cloud servers using bearer tokens. Two things matter most:

| Threat | Impact | Defense |
|---|---|---|
| **Misrouting**: a private project reaches the wrong cloud (for example a work cloud), or a token reaches the wrong server. | Private memories disclosed to a third party. | Guards below. |
| **Token leakage** into logs, state, unit files, process environments of other calls, or JSON output. | Credential theft. | Redaction, per-call environment, 0600 files. |

**Pull-back writes your main store.** By default the bridge never writes it; a target with `pull: true` makes `run` import that target's routed projects into the main store (`engram import`, last writer wins by `updated_at`). Leave it off if the target cloud is not as trusted as your main store: anything in the target cloud for a routed project can reach the main store and your agents.

Trust assumptions: the local user account, the `engram` binary and the OS secret store are trusted. The target server is trusted with the data you route to it.

## Guarantees and their tests

| Guarantee | Tests |
|---|---|
| Sanitized environment on every `engram` call: every inherited `ENGRAM_*` variable (including `ENGRAM_BRIDGE_*`) and every configured token variable is removed; `ENGRAM_NO_UPDATE_CHECK=1`, `ENGRAM_DATA_DIR` on every store call (not on the storeless `engram version` check), and `ENGRAM_CLOUD_TOKEN` only on target calls. | `tests/test_engram.py` (`test_sanitized_env_with_data_dir_and_no_update_check`, `test_token_injected_only_when_given`, `test_own_binary_variable_only`), `tests/test_run.py` (`test_inherited_engram_controls_never_reach_engram`) |
| `doctor` on an invalid config still hides the token variable names it can read from the file. | `tests/test_run.py` (`test_doctor_with_invalid_config_still_hides_token_variables`) |
| Secret helpers (`security`, `secret-tool`) never see `ENGRAM_*` variables or another target's token variable. | `tests/test_run.py` (`test_secret_helper_gets_no_other_token_or_engram_controls`) |
| A target's token only reaches calls on that target's store. | `tests/test_run.py` (`test_target_tokens_never_cross`, `test_hostile_inherited_token_never_reaches_tokenless_target`) |
| Stores that share a canonical path or filesystem identity are refused before routing. | `tests/test_run.py` (`test_aliased_stores_refused_before_any_call`, `test_case_alias_stores_refused_before_invoking_engram`) |
| An explicitly empty `run` selector is refused without calling Engram. | `tests/test_run.py` (`test_empty_selector_rejects_without_invoking_engram`) |
| Exactly one `Server:` line equal to the configured server, checked without the token immediately before every write (import, sync, remirror, enroll). | `tests/test_run.py` (`test_server_line_must_be_exact_and_single`, `test_missing_server_line_refused`, `test_server_is_rechecked_before_every_target_write`, `test_store_reconfigured_mid_run_stops_before_the_next_write`, `test_target_status_checks_never_carry_the_token`, `test_misconfigured_target_is_refused_before_any_source_work`, `test_add_checks_the_server_immediately_before_enrolling`) |
| Status output is redacted with the target's token even though the token is not sent with the status check; the server comparison itself uses the raw values. | `tests/test_run.py` (`test_status_output_never_shows_the_token`, `test_server_check_compares_raw_values_and_redacts_only_messages`) |
| Pull-back (opt-in per target, `pull: true`) is the only way the main store is written, and only through `engram import` with a sanitized environment, `ENGRAM_DATA_DIR` = main store and no token. Only routed projects are pulled, from their owner target; a project enrolled in the main store's cloud is refused first (exit 3) and again immediately before the import, and never pulled; the main store is never created (a store without `engram.db` is refused by the enrollment guard, exit 3, nothing imported); a pull failure marks the project failed (`pull: …`) and the next run retries (the bridge never deletes anything and rolls nothing back; a pull reported as failed after the import already ran (for example an unparseable import summary) may already have imported memories, which is safe because Engram's import is idempotent); targets without pull behave exactly as before. | `tests/test_pull.py` (`PullGuards`, `NonPullTargetsUnchanged`, `PullConfig`), e2e lab (pull scenario) |
| Source-cloud enrollment check, fail closed: exactly one `Project enrollment:` line naming the requested project. | `tests/test_run.py` (`test_source_cloud_enrolled_project_refused`, `test_unknown_source_enrollment_fails_closed`, `test_source_enrollment_must_name_the_requested_project_once`) |
| Every `Server:` line counts, so a malformed one next to a valid one is refused. | `tests/test_run.py` (`test_server_line_without_space_is_refused`) |
| `run`, `add` and `target add` refuse to write with an Engram outside the supported range. | `tests/test_run.py` (`test_unsupported_engram_version_refuses_before_any_write`) |
| `doctor` health and token messages are redacted with the target's token. | `tests/test_run.py` (`test_doctor_health_and_token_messages_never_show_the_token`) |
| Tokens redacted before truncation in errors, diagnostics and state. | `tests/test_engram.py` (`test_redacts_before_truncating`, `test_failure_is_redacted_before_truncation`), `tests/test_run.py` (`test_tokens_redacted_everywhere`) |
| Project names validated, including hand-edited configs. | `tests/test_run.py` (`test_hand_edited_project_name_rejected_at_load`) |
| Pending remirror retried until success. | `tests/test_run.py` (`test_pending_remirror_retried_until_success`, `test_pending_survives_a_sync_failure`) |
| Exit code `3` means a safety check stopped that project before its next write; earlier steps of the run may already have happened; it never promises that nothing was pushed. | `tests/test_run.py`, `gentle-shell/extensions/engram-route/engram-route.test.mjs` |
| A token with a control character is refused (also in `doctor`, which never prints a traceback); `target add` redacts its diagnostics with the new target's token; empty token options, repeated `run` selectors and names with a trailing newline are refused; prerelease Engram versions are refused; the import summary must be a whole line. | `tests/test_final_hardening.py` |
| Scheduler helpers (`launchctl`, `systemctl`) get the same scrubbed environment as secret helpers. | `tests/test_schedule.py` (`test_tool_runner_never_sees_engram_or_token_variables`) |
| Output that is not valid UTF-8 is a refusal in the version check and every status check, including the recheck before sync and remirror (exit 3); in the output of a write command it fails that step (exit 1, nothing further written; `project` exits 2). | `tests/test_fail_closed.py` (`test_version_with_undecodable_output_is_a_safety_refusal`), `tests/test_run.py` (`test_undecodable_import_output_fails_before_sync`, `test_bad_utf8_in_status_recheck_after_import_refuses_before_sync`) |
| Unparseable Engram output fails closed. | `tests/test_engram.py` (`test_server_missing_or_duplicated_fails_closed`, `test_enrollment_missing_or_conflicting_fails_closed`, `test_import_unparseable_or_ambiguous_fails_closed`) |
| Config and state files 0600, directory 0700; private export temp directory removed. | `tests/test_cli.py`, `tests/test_run.py` (`test_state_file_perms_and_other_entries_preserved`, `test_export_tmpdir_is_private_and_removed`) |
| Scheduled unit files contain no tokens. | `tests/test_schedule.py` |
| `install-schedule` refuses paths and environment values with control characters, checked on the raw value before normalization (no unit-file injection), and writes nothing. | `tests/test_schedule.py` (`test_control_characters_are_refused_and_nothing_is_written`) |
| CI actions are pinned to commit SHAs, checkout does not persist credentials, workflow permissions are `contents: read`. | `.github/workflows/ci.yml` |
| A bearer token is never configured for a plain-`http://` server, and `target add` rejects it before touching Engram. | `tests/test_config.py` (`test_http_server_with_token_rejected`), `tests/test_cli.py` (`test_add_http_server_with_token_rejected_before_any_engram_call`) |
| `doctor`'s token probe goes only to the target's own server over verified TLS, never follows redirects, and never prints the token. | `tests/test_doctor.py` (`test_token_probe_ok_sends_bearer_to_own_server_only`, `test_token_probe_rejected_is_fail_and_redacted`), `tests/test_cloud.py` (`test_redirects_are_not_followed`, `test_timeout_is_ten_seconds_and_tls_verified`) |
| `target add --token-stdin` keeps the token out of every child argv, output, config and state; empty, control-character and un-quotable (`security -i`) tokens are refused and nothing is saved; helper failures are redacted; it refuses an interactive terminal on stdin (no echo of a typed token), reads one stdin line only and is refused when another target already uses the same Keychain service+account or `secret-tool` attributes, so it cannot overwrite that target's secret; it is also refused (exit 3) when the item already holds a different token, so it never silently replaces a secret (same value proceeds); if the existing item cannot be read (timeout, dismissed prompt, locked store, undecodable output) it is refused too, never treated as absent. | `tests/test_token_stdin.py` |
| `target add` configures the target store's cloud without a token and requires the exact `Server:` line. | `tests/test_cli.py` (`test_add_configures_the_target_store_cloud_without_token`, `test_add_requires_exact_server_line_after_configuring`) |

Test names are listed so you can verify each claim; run `PYTHONPATH=src python3 -m unittest discover -s tests -t .`.

## Out of scope

- A compromised local account, `engram` binary, or OS secret store.
- Confidentiality or integrity of the target server and the network beyond requiring `https://` for any target with a token (plain `http://` is accepted only for token-less `localhost` / `127.0.0.1` lab servers).
- Data already pushed: removing a project or target from the config does not delete anything from the target store or cloud.
- Vulnerabilities in Engram itself; report those to the Engram project.
- `target add --token-stdin` writes the token to the Keychain / `secret-tool` through the helper's stdin only; it is verified by reading it back and never echoed. If the target is later rejected (for example by the server check) the stored secret stays; remove it with `security delete-generic-password` / `secret-tool clear`. Rotating a token is manual: update the item with `security add-generic-password -U …` / `secret-tool store …`, then run `target add` without `--token-stdin`.
- Environment-variable tokens (`--token-env`) are visible to the user's other processes by nature; prefer Keychain or `secret-tool`.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting: on the repository, open **Security → Report a vulnerability** (a private security advisory). Please do not file public issues or post exploit details. Include the version (`engram-bridge version`), your OS, and minimal reproduction steps; never include real tokens or private memories.
