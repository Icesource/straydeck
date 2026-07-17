# Stray Companion for Chrome

Stray Companion synchronizes `*.alibaba-inc.com` Chrome cookies into Stray's
loopback-only process. The Mac desktop can then inject them into its native,
inline resource reader before opening an MR or issue.

## Install on the Mac Chrome

1. Download `http://127.0.0.1:9876/stray-companion.zip`.
2. Extract the ZIP to a permanent directory.
3. Open `chrome://extensions` (or `edge://extensions`).
4. Enable **Developer mode**, choose **Load unpacked**, and select the extracted
   directory containing `manifest.json`.
5. Click the extension toolbar icon once to synchronize immediately.

Cookie changes are synchronized automatically and refreshed once per minute.
Remote and local resources both remain inside the Stray workbench.

Cookie values stay in the loopback Stray process and are never returned to LAN
clients. Restarting `serve.py` clears the in-memory copy.
