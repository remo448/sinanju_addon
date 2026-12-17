# Sinanju - Kodi Addon Repository

**⚠️ TEST BUILD - NOT FOR PRODUCTION USE**

## About

Sinanju is a fork of the [Red Light](https://github.com/Red-Wizard/RedLight) Kodi addon, rebranded and configured for external scraper integration.

### Key Changes from Red Light

- **Rebranded** as "Sinanju" with custom icon and fanart
- **External-First Scraper Strategy**: Native scrapers disabled, relying on:
  - CocoScrapers (v1.0.32)
  - Gears Scrapers (v1.7.6)
- **Bundled Dependencies**: External scrapers bundled within the addon for easier distribution
- **Repository Distribution**: Hosted via GitHub Pages for easy installation

## Installation

### Method 1: Via GitHub Pages (Recommended)

1. In Kodi, go to **Settings → File Manager → Add source**
2. Path: `https://remo448.github.io/sinanju_addon/`
3. Name: `Sinanju Repository`
4. Click OK

5. Go to **Add-ons → Install from zip file**
6. Select `Sinanju Repository`
7. Navigate to `repository.sinanju/` folder
8. Select `repository.sinanju-0.0.1.zip` and install

9. After installation, go to **Add-ons → Browse repository → Sinanju Repository**
10. Install `Sinanju` addon

### Method 2: Direct Zip Installation

1. Download the zip files from the [Releases](https://github.com/remo448/sinanju_addon/releases) page
2. In Kodi, go to **Add-ons → Install from zip file**
3. Select the downloaded zip file

## Current Status

**Version:** 0.0.1 (Test Build)

**Known Issues:**
- External scraper integration under testing
- Credential management in progress
- Repository distribution newly configured

**Testing Focus:**
- Verifying CocoScrapers and Gears Scrapers return sources correctly
- Testing ResolveURL integration
- Validating addon functionality across different media types

## Repository Structure

```
sinanju_addon/
├── addons.xml                 # Master addon list
├── addons.xml.md5            # Checksum for addons.xml
├── plugin.video.sinanju/     # Main addon
│   └── plugin.video.sinanju-0.0.1.zip
└── repository.sinanju/       # Repository addon
    ├── addon.xml
    ├── icon.png
    ├── fanart.jpg
    └── repository.sinanju-0.0.1.zip
```

## Credits

- **Original Addon:** [Red Light](https://github.com/Red-Wizard/RedLight) by The Red Wizard team
- **CocoScrapers:** [CocoJoe2411](https://github.com/CocoJoe2411)
- **Gears Scrapers:** Distributed via Chains Repository (no public source available)

## License

This project is licensed under the GNU General Public License v3.0 - see the [LICENSE](LICENSE) file for details.

## Disclaimer

The author of this addon does not host any content and has no affiliation with the content providers. This addon is provided for educational and testing purposes only.

## Support

For issues, questions, or contributions:
- **GitHub Issues:** [https://github.com/remo448/sinanju_addon/issues](https://github.com/remo448/sinanju_addon/issues)
- **Telegram:** [https://t.me/+X-lt1ZDii3I3YjA0](https://t.me/+X-lt1ZDii3I3YjA0)

---

**⚠️ Remember: This is a test build. Use at your own risk.**