# Development

[All guides](README.md) · [Agent Custodian](../README.md)

Run the checks locally from the repository root. Use `python` on Windows. Ruff is a development dependency only.

```sh
ruff check --config skills/ruff.toml skills scripts
python3 -m unittest discover -s tests -v
```

To inspect the two line-specific security exceptions, add `--ignore-noqa --select S` to the Ruff command. They cover the checked Vibe Kanban path and the validated subprocess call.

Tests create disposable Git repositories and VS Code metadata databases. Platform-specific tests skip where unavailable. The [test workflow](../.github/workflows/test.yml) defines Ubuntu, macOS and Windows jobs. Its macOS jobs also mount a temporary disk image to exercise archive moves. Runs containing Mac resource forks are retained. Use a metadata-preserving backup for other extended attributes or ACLs.

PRs that add an agent's worktree or log location are welcome. Please include a link to where the agent documents it.

## Documentation

GitHub renders these Markdown files directly. Keep the repository README short and link new tasks from the [guide index](README.md). Use relative links and check headings when moving sections. Include linked guides and screenshots in CLI bundles.

### VS Code Marketplace

Edit [`vscode/README.md`](../vscode/README.md) for the public listing and [`docs/vscode.md`](vscode.md) for the full manual. The [packager](../vscode/package_vsix.py) copies the listing into the VSIX unchanged. Use absolute HTTPS links for guides and PNG images in the listing. Check those links before publishing. Updating the Marketplace description requires publishing a new extension version.

For screenshots, use a disposable project and a private report with sample data. Check visible paths, account names, tokens and notifications before committing images. Store screenshots in `assets/screenshots/` and describe the relevant controls in text.

---

[Build and test the extension](../vscode/TESTING.md) · [Changelog](../CHANGELOG.md)
