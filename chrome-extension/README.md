# Stray Companion for Chrome

Stray Companion opens every remote resource (MR, issue, deployment page, and so
on) in one reusable Chrome popup. The resource is a top-level Chrome page, so it
uses the login and cookies already present in the current Chrome profile instead
of relying on third-party cookies inside Stray's iframe.

## Install on the Windows computer

1. In the Windows browser that is already viewing Stray, download
   `http://<your-mac>:9876/stray-companion.zip`.
2. Extract the ZIP to a permanent directory.
3. Open `chrome://extensions` (or `edge://extensions`).
4. Enable **Developer mode**, choose **Load unpacked**, and select the extracted
   directory containing `manifest.json`.
5. Reload the Stray board once.

Clicking a remote resource now opens or reuses one popup. Move and resize it once;
the extension remembers the latest bounds. Local Markdown, HTML, source files,
images, PDFs, and git diffs continue to open inline in the Stray workbench.

The extension does not copy cookies to the Mac or store credentials. The remote
page simply runs as a normal top-level page in the same Chrome profile.
