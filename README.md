<div align="center">
  <img src="/bk_maya/data/icons/blendkit_logo.png" alt="Blendkit logo" width="100" height="100"/>
  <h1>Blendkit for Maya</h1>
  <p>Find, download, and place Blendkit assets without leaving Autodesk Maya.</p>

  ![GitHub Downloads (all assets, all releases)](https://img.shields.io/github/downloads/blenderkit/bk_maya/total?color=blue)
  ![GitHub Downloads (all assets, latest release)](https://img.shields.io/github/downloads/blenderkit/bk_maya/latest/total?color=blue)
  [![GitHub Release](https://img.shields.io/github/v/release/blenderkit/bk_maya?color=green)](https://github.com/BlenderKit/bk_maya/releases/latest)
  [![License](https://img.shields.io/github/license/blenderkit/bk_maya.svg?color=orange)](LICENSE)
</div>

## What you can do

- Search the Blendkit library, narrow it to a category, and filter or order the results.
- Browse asset collections in the **Collections** tab (all, your own, or bookmarked
  with the filters) and open one to place its models, materials, and HDRIs.
- Sign in (or sign up) with your Blendkit account and use your available assets;
  a login made in the Blender add-on is shared with Maya.
- Drag models, materials, and HDRIs into Maya; locked assets display a padlock.
- Rate assets, bookmark them, read and post comments, and tell Blendkit when
  you did not use an asset.
- Change the texture resolution of an asset already in the scene.
- Manage settings, find support information and check for plugin updates from
  the **Blendkit** menu.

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

1. Download `blendkit-maya-<version>.zip` from the latest
   [stable release](https://github.com/BlenderKit/bk_maya/releases/latest).
   The same archive works in every supported Maya (2023–2027).
   For experimental builds, choose an alpha from [all releases](https://github.com/BlenderKit/bk_maya/releases).
2. Extract the archive and place **both** `blendkit.mod` and the `blendkit`
   folder into your Maya modules directory. Create it if necessary:
   - Windows: `Documents\maya\modules`
   - macOS: `~/Library/Preferences/Autodesk/maya/modules`
   - Linux: `~/maya/modules`
3. Restart Maya. In **Windows > Settings/Preferences > Plug-in Manager**, find
   `maya_plugin.py` and enable **Loaded** and, optionally, **Auto load**.
4. Open **Blendkit > Open Asset Bar**. Use **Blendkit > Log In** to sign in.

The archive also contains `INSTALL.txt`. To update, replace the installed
`blendkit.mod` and `blendkit` folder with the new versions and restart Maya.
To uninstall, unload the plugin in Plug-in Manager, remove those two installed
items, and restart Maya.

### Verify your download

Each release provides `SHA256SUMS.txt` for its zip file. Compare the
downloaded file's SHA-256 hash with the line in that file. For example,
on Windows PowerShell run `Get-FileHash .\blendkit-maya-<version>.zip`
and compare the `Hash` value. On macOS or Linux, run `shasum -a 256 <zip-file>`
and compare the output. Checksums detect corruption; they are not a signature.

## Using the asset bar

Search by keyword, use **Filters** to narrow results, and choose an **Order**
to sort them. Default ordering uses relevance for keyword searches and recent
uploads otherwise. The selected order is saved for subsequent searches.
Drag an accessible asset into the viewport. For conversion problems, check the
Blender path under **Settings > Files** and verify that Maya USD is available.
A failed download names the asset and the step it stopped at.

The **Category** menu narrows results to a Blendkit category of the selected
asset type, as in Blender; with no keywords, category results are ordered by
Blendkit score. The arrows left of the search field go back and forward through
earlier searches. Copying an asset's ID on blendkit.com (text starting with
`asset_base_id:`) searches for it in an open asset bar; turn this off under
**Settings > Search**.

Right-click a thumbnail for its details. When logged in, the detail window
rates quality (stars) and, for models, complexity in working hours; it shows
your earlier ratings, reports **I didn't use this…** with a reason, and lists
and posts comments. Ratings, bookmarks and comments go through the shared
Blendkit Client.

## Account

Use **Blendkit > Log In…** or **Sign Up…**, the asset bar, or **Settings >
Account**. Login opens blendkit.com in the web browser using the Blender
add-on's OAuth2 flow. The shared Blendkit Client sends logins and logouts to
every application connected to it, so logging in or out in Blender or Maya
applies to both while they share a Client. If Maya has no login of its own, it
uses the login stored by the Blender add-on. Tokens are refreshed before they
expire and stored in the operating system's credential vault.

## Assets in the scene

Imported asset groups and HDRI dome lights store the asset's ids, texture
resolution and search data as `blendkit*` attributes. As in Blender, where a new
HDRI replaces the world texture, dropping another HDRI swaps the image of the
Blendkit dome light already in the scene instead of adding a second light.

Select an imported asset and choose **Blendkit > Change Resolution of Selected
Asset…** to download another texture resolution and swap it in. This works for
HDRIs and for assets brought in as a USD stage or reference (**Settings >
Files > Import method**); merged imports must be dragged in again.

When the scene is saved, the Blendkit assets it contains are reported to
Blendkit, in the Blender add-on's format, so creators are credited for use.
Unchanged scenes are reported at most hourly. The Client's shared usage-data
opt-out disables these reports.

Imported materials are built from the USD's UsdPreviewSurface network, which
Maya reads with every map connected (base colour, metallic, roughness, normal,
opacity); MaterialX is the fallback. Metallic, roughness, normal and opacity
textures are set to the Raw colour space. A character with several materials
on one rigged mesh keeps each material on its own faces. Cached conversions
made by an older exporter are converted again automatically.

## Help and feedback

From Maya, choose **Blendkit > Report a Bug** or **Request a Feature** to open
the corresponding GitHub form. Bug reports prefill plugin, Maya, Python, and
operating-system versions; review the information before submitting. GitHub
issues are public: remove credentials and personal information from logs and
screenshots. You can also use the [issue tracker](https://github.com/BlenderKit/bk_maya/issues)
directly. Relevant plugin messages appear in Maya's Script Editor.
**Settings > Support** shows the versions to include in a report and opens the
Blendkit Client log, a bug report or an update check.

**Settings > Networking** sets the proxy, SSL verification and an optional
trusted CA bundle; Maya passes them, with the global download directory, to the
Blendkit Client it starts. Maya leaves the shared Client when it closes and
polls it less often while idle.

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
