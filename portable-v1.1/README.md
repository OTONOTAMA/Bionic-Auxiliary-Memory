# Portable auxiliary memory v1.1

This release uses the shared v1.1 r2 runtime (API 1, schema 3). A project shares its retained knowledge across chats; chat progress belongs to DEV_STATE. Use a verified Python 3.11+ interpreter and local, explicit paths. No additional pip dependencies are required.

1. Download the release ZIP and SHA256SUMS.txt. Compare the archive SHA-256 with the checksum, then extract to a new directory. Run `python -B -X utf8 build_release.py --verify` there to check shipped files. Run `python -B -X utf8 -m unittest discover -s common -p "test_*.py"` for isolated regression tests.
2. Decide which project is allowed to use memory. Preserve existing stores and settings. Confirm the host's current project identity for each operation. Never copy the example placeholder values into a live configuration.
3. Use a separately chosen data home. OneDrive and comparable paths may be used when accessible. Concurrent live writes to a cloud-synced store from multiple PCs are outside the validated workflow.
4. Initialize a fresh store only when authorized, then check status and bootstrap. For an existing store, check status and the exact project binding first. Previous public releases use a different layout; upgrading code does not migrate data. Keep the old store and use a separate, reviewed migration if its records are needed.

Search uses exact or substring matching. Check the operation envelope and retrieve any missing required policy text. For uncertain write outcomes, use the identical saved request via the host's retry option. A response preview is bounded; follow its cursor or view offsets rather than treating it as the full record.

## Bionic integration

- Keep `driver/`, `common/` and `config/` together. Copy `config/driver.example.json` to `config/driver.json` and set an absolute data home. An explicit `--data-home` overrides that file.
- Install `skill/SKILL.md` with Bionic's Skill mechanism as `auxmem`. Replace the driver path placeholder with the actual absolute driver path; use that path throughout the Skill.
- Obtain the current project's value from Bionic's official self reference and its current scratchpad from Bionic. Pass the project value verbatim and use that scratchpad as the job parent.
- Run `python -I -B -X utf8 <ABSOLUTE_DRIVER_PATH> call --op bootstrap --project-id <OFFICIAL_PROJECT_ID> --job-parent <SESSION_SCRATCHPAD>`. For an authorized fresh store, run `call --op maintain --action init` with the same routing arguments first. Confirm the response and follow any required policy continuations.
- Bootstrap and the periodic memory review are agent-led. No Bionic application patch, MCP registration or background process is required.
