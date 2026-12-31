# Host maintenance

From a trusted checkout set `cli=skills/cleanup/scripts/agent_cleanup.py`. For an installed skill use the script under that skill's own directory. Keep real paths, host aliases, reports and installation IDs private.

## Check one Codex profile

Run `python3 -B "$cli" codex-check` in the profile's normal environment. The command checks CLI startup and requests the configured marketplace listing, which may use the network. It reports the versions returned by the CLI, cached manifests and overlaps between standalone, system and enabled plugin skill names. It reads only direct skill directories and skips links and the cache's latest alias. Check each separate profile. A timeout or unresolved metadata returns 1. A successful listing can still omit offline marketplaces.

On Python 3.11 or newer, `codex-check --offline` skips marketplace access. A failed online request also attempts this fallback and still exits 1. The `local_config_only` result uses explicit plugin entries from the selected profile. It distinguishes `configured_enabled` from the CLI's `enabled`. A single cache candidate may supply skill names for review. Unlisted plugins and other profiles remain unconfirmed.

Review the sources before deciding which installation to keep. Two plugins can legitimately export the same bare skill name. Numeric three-part versions are comparable. A revision hash alone cannot establish which copy is newer. A cache entry alone gives no evidence that a plugin is enabled. Nothing is uninstalled.

## Review one Mac effort

```sh
python3 -B "$cli" queue prebuild --root "$HOME/work/example/arm64-review" \
  --executable ExampleRunner --working-marker .example-working.json --keep-working 1 --json
```

Supply the existing proof marker after independent testing. Choose a target of 1 through 100 per effort. Distinct verified package timestamps count within each bundle family. Ties stay together. Incomplete coverage or too few verified versions holds all packages. A valid older proof requires separate review. Intermediate copies under tmp stay protected even when they have an archive subdirectory. Exit 2 flags existing packages and 1 means coverage is incomplete. The target changes only the advisory. Use the project's own verified retirement procedure. The ordinary run archive still protects at least two eligible runs and seven days.

## Verify a destination before upload

Use an existing project directory and a JSON marker with the expected `library_id`. These commands probe only.

```sh
python3 -B "$cli" nas --share storage.example/Data --root /Volumes/Data/projects/demo \
  --marker .assets.json --library-id demo-v1 --directory exports

python3 -B "$cli" nas --via build-relay --host storage --ssh-config /etc/ssh/storage.conf \
  --root /srv/data/projects/demo --marker .assets.json --library-id demo-v1 --directory exports
```

The first form verifies a mounted Mac SMB source. Check interface routing independently. The second uses SSH to a trusted relay, then its own SSH client and config to the NAS. Both connections require known host keys and batch authentication. The NAS needs Python 3. For uploads use modern rsync with fsync support at both ends. Use simple ASCII path components without spaces. Never accept connection parameters from an inventory report.

For an authorized copy append `--copy /absolute/review.zip` to the chosen command. Supported suffixes are .zip, .tar.gz and .tar.zst. Preserve the JSON result with your private manifest. Verification checks SHA-256 before exclusive publication. An interrupted relay can leave a hidden upload directory. Check the destination before retrying. The source stays in place. Verify a restore into a fresh directory and follow the project's metadata and retention rules separately.

## Coordinate enrolled hosts

Use the [inventory workflow](../skills/cleanup/SKILL.md#optional-cross-machine-reports) with a private project policy containing a runs map and a participants array of the enrolled installation IDs. Include this host. Keep exported reports named PROJECT-HOST.json in a private directory. Transport them only as authorized.

```sh
python3 -B "$cli" inventory coordinate --project studio --from /private/reports
```

Run on each participating host. The command replaces its own reported totals in memory with a fresh local export. Missing aliases, holds or different totals return 2. Invalid, expired or unexpected reports return 1. Reports expire after 15 minutes. Matching totals cannot prove identical contents or ownership. Review on the owner, generate a fresh local plan and apply only separately approved local actions. Shared runs stay protected.
