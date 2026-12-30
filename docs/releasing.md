# Release procedure

Start with a new version and the intended repository, `xmpuspus/ph-civic-data-mcp`.
Use this procedure for an authorized release. A documentation change can ship on the default branch without replacing a published package.

## Before merge

1. Set `__version__` in [the package](../src/ph_civic_data_mcp/__init__.py). Hatch reads it during the build.
2. Update [manifest.json](../manifest.json) in both `version` and the exact package pin in `server.mcp_config.args`.
3. Update [server.json](../server.json) in `version` and each `packages[].version`. Run `mcp-publisher validate server.json`.
4. Keep the README's `mcp-name` comment. Check the counts, client commands, tool reference and [changelog](../CHANGELOG.md).
5. Update the expected version in [the installed client check](../scripts/check_installed.py) and [discovery tests](../tests/test_civic_discovery.py).
6. Check tool counts in both files and the workflows. Keep assertions in sync with the release.
7. Run the [offline checks](maintainers.md#run-the-server-checks). Record the revision, interpreter, results and skipped live checks.

## Build from the merge commit

Record the actual merge SHA. Use a clean checkout of that commit and an empty output directory.

Before uploading anything, check the remote tag with `git ls-remote --tags origin "refs/tags/v<version>"`.
Replace `<version>` with the new version. Stop if the lookup fails or a tag already exists.
An existing tag can point to a different commit.

Check that the reviewed and merged trees match.

```bash
uv lock --check
uv build
uvx twine check dist/*.whl dist/*.tar.gz
version=$(python3 -c 'import json; print(json.load(open("manifest.json"))["version"])')
mkdir dist/bundle
cp manifest.json README.md LICENSE server.json dist/bundle/
npx --yes @anthropic-ai/mcpb pack dist/bundle "dist/ph-civic-data-mcp-$version.mcpb"
unzip -l "dist/ph-civic-data-mcp-$version.mcpb"
(cd dist && shasum -a 256 *.whl *.tar.gz *.mcpb > SHA256SUMS && shasum -a 256 -c SHA256SUMS)
```

The desktop bundle should list just those four files. Its `uvx` command installs the version from PyPI.
Inspect the wheel for bundled data. Check the distribution outside the development environment.

```bash
uv venv .venv-release
uv pip install --python .venv-release/bin/python dist/*.whl
.venv-release/bin/python -I scripts/check_installed.py
```

Use `--live` for network checks. For the optional archive check, install the modern 2025 Q1 index.
This check looks for award `1669` under bid `3843`. The [Cavite example](local-data.md#trace-an-award-to-a-project) uses a different export.

```bash
.venv-release/bin/ph-civic-procurement-cache --year 2025 --quarter 1 --system modern
.venv-release/bin/python -I scripts/check_installed.py --archive
```

## Publish and check each destination

Check the [PyPI Trusted Publisher](https://docs.pypi.org/trusted-publishers/adding-a-publisher/) for `xmpuspus/ph-civic-data-mcp`, workflow `publish.yml` and environment `pypi`.
The [pinned publish action](https://github.com/pypa/gh-action-pypi-publish/blob/dc37677b2e1c63e2034f94d8a5b11f265b73ba33/twine-upload.sh#L121-L123) authenticates before Twine applies `skip-existing`.
Even after a manual upload, an authentication failure blocks the downstream provenance and inventory job.

The following order worked for 1.0.0. The [tag workflow](../.github/workflows/release-smoke.yml) installs from PyPI.
The [publish workflow](../.github/workflows/publish.yml) starts on a published GitHub release.

1. Check PyPI for the version first. For a new version, run `uvx twine upload dist/*.whl dist/*.tar.gz` with the authorized publisher.
2. Read `https://pypi.org/pypi/ph-civic-data-mcp/<version>/json`. Match both SHA-256 digests and install the exact version in a fresh environment.
3. Push a new lightweight tag with `git push origin "HEAD:refs/tags/v$version"` from the checked merge commit.
   Check `git ls-remote --tags origin "refs/tags/v$version"` again. Stop unless the remote tag points to that SHA.
   Use `gh release create` with `--verify-tag` for that tag. Attach the checked files and checksums.
4. Check the tag commit, release assets and downloaded hashes. Check the tag and release workflows separately.
5. Check the wheel and source archive attestations. The SPDX inventory covers the installed wheel environment.
6. From the release checkout, run `mcp-publisher publish server.json`. Read the [Registry versions](https://registry.modelcontextprotocol.io/v0.1/servers/io.github.xmpuspus%2Fph-civic-data-mcp/versions).
7. Match the server name, version and package pin. Record each destination in [SUBMISSIONS.md](SUBMISSIONS.md).

The publish workflow rebuilds the Python files and uses `skip-existing` for PyPI.
Its final upload replaces release assets of the same name, including the wheel and source archive.
Download them after the workflow finishes. Compare the hashes with PyPI and the original `SHA256SUMS`.
The workflow's `SHA256SUMS.txt` and build attestations cover the Python distributions.
Check the desktop bundle against the separate `SHA256SUMS` file.

A successful workflow alone cannot confirm the contents of an earlier upload.
If hosted jobs cannot run, keep the local checks and distribution receipts separate from pending workflow results.

## Recovery

If a PyPI upload times out, check the version and file hashes before retrying. Stop on a conflicting digest.
Publish fixes under a new version. Keep existing tags and files intact.
If the Registry returns an expired-token error, the owner signs in with `mcp-publisher login github`.
Retry only the missing destination and check the full version list again.
