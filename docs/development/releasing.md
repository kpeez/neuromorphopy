# Releasing

A maintainer releases from a local clone with `scripts/release`. It releases the version in
`pyproject.toml`. Without an argument it is a dry run.

## One-time setup

- On [PyPI](https://pypi.org/manage/account/token/), create an API token with the scope
  `neuromorphopy`. Keep it in a password manager, not in a file in the repository.
- Log in to GitHub with `gh auth login`.
- Install `uv` and `just`.

## Routine release

Bump the version in a pull request, because `main` accepts no direct push:

```bash
git fetch origin
git switch -C release/next origin/main
uv version --bump patch   # or minor / major
git commit -am "bump: version $(uv version --short)"
git push -u origin release/next
gh pr create --fill
```

After the merge, do a dry run on `main`:

```bash
git switch main
git pull
scripts/release
```

The dry run:

1. Refuses a tree that is not clean, a `HEAD` that is not `origin/main`, and a version that
   already has a tag or is already on PyPI. It lists every problem, continues, and exits 1 at
   the end.
2. Runs `.githooks/check merge` in a fresh clone.
3. Builds the sdist and wheel from another fresh clone into `build/release/dist`.
4. Prints the release steps, but does not run them.

Then set `UV_PUBLISH_TOKEN` in the environment to the PyPI token, and release:

```bash
scripts/release --publish
```

This does the same, but stops at the first problem. Then it creates and pushes the `vX.Y.Z` tag,
uploads to PyPI, and creates the GitHub release with generated notes and the built files. The
checks and the build do not get the token.

Confirm the new version on [PyPI](https://pypi.org/project/neuromorphopy/).

## Finish a release that stopped part way

Before the tag step, nothing has changed outside the clone. Correct the problem and run the
command again.

If a later step fails, the command prints that step and the steps that are left. Do not run
`scripts/release` again, because it refuses a version that has a tag. Look at what is done:

| State | What to do |
| --- | --- |
| The tag is only in the clone | `git tag -d vX.Y.Z`, then start again |
| The tag is on GitHub, PyPI does not have both files | Run the printed `uv publish` and `gh release create` steps |
| PyPI has both files, GitHub has no release | Run the printed `gh release create` step |

`uv publish` can be repeated with the same files in `build/release/dist`. PyPI accepts a file that
it already has only if the content is the same. If the files are lost, build them again from the
tag:

```bash
git clone --branch vX.Y.Z https://github.com/kpeez/neuromorphopy build/release/tag
uv build --python 3.14 --out-dir build/release/dist build/release/tag
```

If the tagged commit itself is wrong, do not move the tag. Release a new version.
