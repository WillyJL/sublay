# Development

From a checkout of [the repository](https://github.com/WillyJL/sublay):

```sh
uv run sublay    # runs it, installing nothing outside .venv/
uv run pytest    # the tests; no models, GPU or display needed
```

The tests also check that:

- the Python code is formatted as `uv run ruff format` leaves it, passes `uv run ruff check`,
  and type checks with `uv run ty check`;
- the extensions are formatted as `uv run deno fmt` leaves them, and pass `uv run deno lint`;
- the extensions' versions match the package's.

## Browser extension

The code shared between browsers is in `extension/shared/`, linked from `extension/firefox/`
and `extension/chrome/`.

Firefox doesn't follow that link, so load the Firefox extension zipped, which `zip` does
follow:

```sh
(cd extension/firefox && zip -FSr ../sublay.xpi .)
```

Then open `about:debugging` → This Firefox → Load Temporary Add-on..., and pick `extension/sublay.xpi`. It
stays until the browser restarts.

Chrome loads `extension/chrome/` as it is: open `chrome://extensions`, turn on Developer mode,
click Load unpacked, and pick that folder.

## Releases

Pushing a tag `vVERSION` publishes that version to PyPI, after the tests pass. The version is
in `pyproject.toml` and both extensions' `manifest.json`.

For signed tags:

```sh
git tag -s vVERSION -m "sublay VERSION"
git tag -v vVERSION
git push origin vVERSION
```
