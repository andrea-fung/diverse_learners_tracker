# Packaging

Files for building the desktop app, `Diverse Learners Tracking.app` (short name
"DL Tracker"). Build it with `make app`; see docs/DESKTOP_APP.md sections 7–8.

| File | What it is |
|---|---|
| `diverse_learners_tracking.spec` | PyInstaller build settings: what goes in the app, its names and Info.plist. |
| `entry.py` | The script the app starts with. It calls `invoice_tracking.desktop.__main__.main`. |
| `icon.icns` | Optional app icon. Without it the app uses the default icon. |

Nothing personal goes into the app: it bundles code and the fictional default config only.
Real data stays in the data home (`~/Library/Application Support/Diverse-learners/Invoice
Tracker/`).

## Adding an icon

1. Start from a square PNG, at least 1024 × 1024.
2. Make the icon set and convert it:

   ```sh
   mkdir icon.iconset
   for s in 16 32 128 256 512; do
     sips -z $s $s icon.png --out icon.iconset/icon_${s}x${s}.png
     sips -z $((s*2)) $((s*2)) icon.png --out icon.iconset/icon_${s}x${s}@2x.png
   done
   iconutil -c icns icon.iconset -o packaging/icon.icns
   ```

3. Run `make app` again.
