# Free Library Events

Find age-matched Free Library of Philadelphia events in Home Assistant.

## Is this integration for you?

You need Home Assistant **2026.11.3 or newer** and internet access to the library's public feeds. No library account or API key is required. The integration supports a single entry for one person, from infancy through adulthood.

| Branch | Official calendar |
| --- | --- |
| Charles Santore Library | [View events](https://libwww.freelibrary.org/calendar/?location_code=SWK) |
| Independence Library | [View events](https://libwww.freelibrary.org/calendar/?location_code=IND) |
| Parkway Central Library | [View events](https://libwww.freelibrary.org/calendar/?location_code=CEN) |
| Philadelphia City Institute | [View events](https://libwww.freelibrary.org/calendar/?location_code=PCI) |

## Install and add your profile

With the built-in [Marketplace](https://www.home-assistant.io/integrations/marketplace/):

1. In **Settings > Marketplace**, select **Add from link**, enter `https://github.com/ItsColby/free-library-events`, and select **Add**. If prompted, connect GitHub through device sign-in.
2. Open **Free Library Events** from the list, install it, and restart Home Assistant when prompted.
3. In **Settings > Devices & services**, select **Add integration**, then **Free Library Events**.
4. Enter **Person's display name**, **Person's birth date**, and **Library branches**. All branches are selected initially; keep at least one. Submit the form.

For a manual installation, copy the release's `custom_components/free_library_events` directory into your Home Assistant configuration's `custom_components` directory. Restart Home Assistant, then complete steps 3–4. Setup is UI-only.

## Choose how to use the results

- [Browse matching events in Home Assistant](docs/usage.md#use-the-calendar)
- [Change the profile, branches, matching, or refresh interval](docs/usage.md#adjust-your-profile-and-matching)
- [Subscribe from another calendar app](docs/usage.md#subscribe-from-another-calendar-app)
- [Send a weekly digest](docs/usage.md#render-and-send-a-weekly-digest)
- [Check coverage, recover stale data, or report a problem](docs/usage.md#check-coverage-and-recover)

See [privacy and removal](docs/usage.md#privacy-and-removal) for data handling and uninstall steps. Developers can start with [architecture](docs/architecture.md) and [development](docs/development.md).

Licensed under the [MIT License](LICENSE). Changes in each version are in [GitHub Releases](https://github.com/ItsColby/free-library-events/releases).
