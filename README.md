<div align="center">
  <img src="/bk_maya/data/icons/blendkit_logo.png" alt="Blendkit logo" width="100" height="100"/>
  <h1>Blendkit for Maya</h1>
  <p>Find, download, and place Blendkit assets without leaving Autodesk Maya.</p>

  [![GitHub Release](https://img.shields.io/github/v/release/blenderkit/bk_maya?color=green)](https://github.com/BlenderKit/bk_maya/releases/latest)
  [![License](https://img.shields.io/github/license/blenderkit/bk_maya.svg?color=orange)](LICENSE)
</div>

## What you can do

- Search the Blendkit library and filter or order the results.
- Sign in with your existing Blendkit account and use your available assets.
- Drag models, materials, and HDRIs into Maya; locked assets display a padlock.
- Manage settings and check for plugin updates from the **Blendkit** menu.

Asset availability depends on your account and the asset's access conditions.
The shared Blendkit Client controls the API server and usage-data opt-out;
Maya displays these settings without changing them.

## Requirements

- Autodesk Maya 2023–2027 and an internet connection.
- Blender 5.0 or newer installed separately for model and material conversion.
  The plugin tries to find Blender automatically; set its location under
  **Blendkit > Settings > Files** if needed. HDRIs do not require Blender.
- Maya USD for importing converted models and materials.
- A Blendkit account for assets requiring authentication.

The plugin archive includes its Python dependencies and Blendkit Client; there
is no separate Python package installation. Client binaries are bundled for
Windows, macOS, and Linux on x86_64 and ARM64. Availability of a binary does
not by itself guarantee that every Maya/OS combination has been tested.

## Installation

1. Download the latest [stable release](https://github.com/BlenderKit/bk_maya/releases/latest).
   For experimental builds, choose an alpha from [all releases](https://github.com/BlenderKit/bk_maya/releases).
2. Choose **one** archive:
   - `-py39.zip` for Maya 2023.
   - `-py311.zip` for Maya 2024–2027.
3. Extract the archive and place **both** `blendkit.mod` and the `blendkit`
   folder into your Maya modules directory. Create it if necessary:
   - Windows: `Documents\maya\modules`
   - macOS: `~/Library/Preferences/Autodesk/maya/modules`
   - Linux: `~/maya/modules`
4. Restart Maya. In **Windows > Settings/Preferences > Plug-in Manager**, find
   `maya_plugin.py` and enable **Loaded** and, optionally, **Auto load**.
5. Open **Blendkit > Open Asset Bar**. Use **Blendkit > Log In** to sign in.

The archive also contains `INSTALL.txt`. To update, replace the installed
`blendkit.mod` and `blendkit` folder with the new versions and restart Maya.
To uninstall, unload the plugin in Plug-in Manager, remove those two installed
items, and restart Maya.

### Verify your download

Each release provides `SHA256SUMS.txt` for its two zip files. Compare the
downloaded file's SHA-256 hash with the matching line in that file. For example,
on Windows PowerShell run `Get-FileHash .\blendkit-maya-<version>-py311.zip`
and compare the `Hash` value. On macOS or Linux, run `shasum -a 256 <zip-file>`
and compare the output. Checksums detect corruption; they are not a signature.

## Using the asset bar

Search by keyword, use **Filters** to narrow results, and choose an **Order**
to sort them. Default ordering uses relevance for keyword searches and recent
uploads otherwise. The selected order is saved for subsequent searches.
Drag an accessible asset into the viewport. For conversion problems, check the
Blender path under **Settings > Files** and verify that Maya USD is available.

## Help and feedback

From Maya, choose **Blendkit > Report a Bug** or **Request a Feature** to open
the corresponding GitHub form. Bug reports prefill plugin, Maya, Python, and
operating-system versions; review the information before submitting. GitHub
issues are public: remove credentials and personal information from logs and
screenshots. You can also use the [issue tracker](https://github.com/BlenderKit/bk_maya/issues)
directly. Relevant plugin messages appear in Maya's Script Editor.

## Releases and changes

Each push to `main` publishes an alpha prerelease; stable releases are published
manually. Release pages include automatically generated change notes and
SHA-256 checksums. Versions use `major.minor.YYMMDDHHmm`, with an `-alpha`
suffix for prereleases. The installed version appears in Plug-in Manager and
the **Blendkit > About** menu.

## Developers and contributors

See [CONTRIBUTING.md](CONTRIBUTING.md) for the architecture, development setup,
testing, builds, and release procedure. The Maya plugin lives in
[bk_maya/](bk_maya), the shared Client in [bk_client/](bk_client), and
synthetic Python tests in [tests/](tests). CI checks are defined in
[.github/workflows/CI.yml](.github/workflows/CI.yml).

## License

[GPL-3.0](LICENSE).
