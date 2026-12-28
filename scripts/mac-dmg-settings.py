"""dmgbuild settings for the yourOS drag-to-Applications window.

Used by scripts/make-mac-dmg.sh. Positions must match scripts/make-mac-art.py.
"""

import os.path

app_path = defines["app"]  # noqa: F821 (dmgbuild provides `defines`)
art_dir = defines["art"]  # noqa: F821
app_name = os.path.basename(app_path)

format = "UDZO"
filesystem = "HFS+"
files = [app_path]
symlinks = {"Applications": "/Applications"}
# Never set hide_extensions for the app: it tags the bundle with Finder info,
# which makes macOS reject the app signature.

icon = os.path.join(art_dir, "AppIcon.icns")
background = os.path.join(art_dir, "dmg-background.png")

default_view = "icon-view"
window_rect = ((240, 180), (660, 420))
icon_locations = {app_name: (180, 205), "Applications": (480, 205)}
icon_size = 128
text_size = 14
