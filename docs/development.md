# Changing and validating the integration

See the [architecture](architecture.md) for runtime boundaries and the [user guide](usage.md) for caller contracts and examples.

## Validation

The [Validate workflow](../.github/workflows/validate.yaml) defines the **Release gate**, including the [pre-push checks](../.pre-commit-config.yaml). [Upcoming Core](../.github/workflows/upcoming-core.yaml) is advisory and omits Hassfest and HACS because neither takes a Core version. [Dependabot auto-merge](../.github/workflows/dependabot-auto-merge.yaml) defines which updates can merge after required checks pass.

Use public synthetic test inputs. Keep household recipients, profiles, subscription tokens, deployment routes, and operational records outside the repository. Review outgoing changes and release assets for private data and run the Gitleaks history scan. Gitleaks uses its default credential rules plus the [`.gitleaks.toml`](../.gitleaks.toml) rules for private paths, addresses, hostnames and non-example email addresses; it does not inspect ignored files or release assets, so a passing result does not prove that no private information exists.

## Start with the affected contract

| Contract | Tests |
| --- | --- |
| RSS acquisition, taxonomy, coverage, retry, and diagnostics | [test_acquisition_ha.py](../tests/test_acquisition_ha.py) |
| Config flows, entry compatibility and lifecycle, status, manual recovery, diagnostics, both calendars, and digest actions including image attachments | [test_integration_ha.py](../tests/test_integration_ha.py) |
| Parsing, matching, identity, rendering, and digest response | [test_digest.py](../tests/test_digest.py) |
| Image download, attachment, and cleanup | [test_email_images.py](../tests/test_email_images.py) |
| Public metadata, UI text, and the support floor in the Core test pin, [`hacs.json`](../hacs.json), and [README](../README.md) | [test_metadata.py](../tests/test_metadata.py) and the flow and render tests above |

[`translations/en.json`](../custom_components/free_library_events/translations/en.json) owns UI text, including action and field labels and descriptions. [`services.yaml`](../custom_components/free_library_events/services.yaml) owns fields, defaults, and selectors.

Keep identity, settings, action-response fields, and their consumers aligned. A changed schema or unique ID needs a migration or explicit compatibility decision.

To support another branch, extend the [public registry](../custom_components/free_library_events/model.py), verify its feeds, add deterministic parsing coverage, and update the [branch table](../README.md#is-this-integration-for-you).

## Run the checks locally

Create and activate a Python 3.14 virtual environment before running either group of checks. On Linux or WSL, use these commands.

```bash
python3.14 -m venv .venv
source .venv/bin/activate
```

For the static checks in Windows PowerShell, run `python -m venv .venv` with Python 3.14 on your PATH, then activate it with `.\.venv\Scripts\Activate.ps1`.

```bash
python -m pip install --group dev
pre-commit install
pre-commit run --all-files
```

For the Home Assistant checks, use Linux or WSL and install the entire
`ha-current` [dependency group](../pyproject.toml) in the active environment to
keep Core, the harness, and mypy aligned.

```bash
python -m pip install --group ha-current
python -m pip check
python -m mypy
python -m pytest tests
```

## Prepare a release

Publish immutable [GitHub Releases](https://github.com/ItsColby/free-library-events/releases) with tags matching the manifest version. For every release, compare the RSS builder's age and type options with the local taxonomy, using a browser if the builder challenges access.
