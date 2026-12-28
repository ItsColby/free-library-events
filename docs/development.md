# Changing and validating the integration

See the [architecture](architecture.md) for runtime boundaries and the [user guide](usage.md) for caller contracts and examples.

## Validation

The [Validate workflow](../.github/workflows/validate.yaml) defines the **Release gate**, including the [pre-push checks](../.pre-commit-config.yaml). [Upcoming Core](../.github/workflows/upcoming-core.yaml) is advisory and omits Hassfest and HACS because neither takes a Core version. [Dependabot auto-merge](../.github/workflows/dependabot-auto-merge.yaml) defines which updates can merge after required checks pass.

Use public synthetic test inputs. Keep household recipients, profiles, subscription tokens, deployment routes, and operational records outside the repository. Gitleaks runs in the pre-push hook and Validate with its default rules plus [`.gitleaks.toml`](../.gitleaks.toml), and it does not inspect ignored files or release assets, so a pass is not proof of no private data.

## Start with the affected contract

| Contract | Tests |
| --- | --- |
| RSS acquisition, taxonomy, coverage, retry, and diagnostics | [test_acquisition_ha.py](../tests/test_acquisition_ha.py) |
| Config flows, entry compatibility and lifecycle, status, manual recovery, diagnostics, both calendars, and digest actions including image attachments | [test_integration_ha.py](../tests/test_integration_ha.py) |
| Age fit and audience wording | [test_age_fit.py](../tests/test_age_fit.py) |
| Parsing, identity, event links, and digest response | [test_digest.py](../tests/test_digest.py), [test_description.py](../tests/test_description.py) |
| Email content and layout, household calendar, and recurring programs | [test_weekly_email.py](../tests/test_weekly_email.py) |
| Image download, attachment, and cleanup | [test_email_images.py](../tests/test_email_images.py) |
| Public metadata, UI text, and the support floor in the Core test pin, [`hacs.json`](../hacs.json), and [README](../README.md) | [test_metadata.py](../tests/test_metadata.py) and the flow and render tests above |

[`translations/en.json`](../custom_components/free_library_events/translations/en.json) owns UI text, including action and field labels and descriptions. [`services.yaml`](../custom_components/free_library_events/services.yaml) owns fields, defaults, and selectors.

Keep identity, settings, action-response fields, and their consumers aligned. A changed schema or unique ID needs a migration or explicit compatibility decision.

Check the [branch registry](../custom_components/free_library_events/model.py) against the [Free Library directory](https://libwww.freelibrary.org/locations/) and [RSS selector](https://libwww.freelibrary.org/rss/). Match names and addresses to branch codes, verify each new feed, and keep Parkway Central departments under CEN. Approximate coordinates for routing and digest prioritization come from the [city library map](https://services3.arcgis.com/9nfxWATFamVUTTGb/ArcGIS/rest/services/Free_Libraries_2/FeatureServer/29) and the [LAMP location](https://mapcarta.com/N3499206770).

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

## Check the taxonomy before a release

For every release, compare the RSS builder's age and type options with the local taxonomy, using a browser if the builder challenges access.
