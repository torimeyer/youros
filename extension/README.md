# yourOS Gemini Capture

A Chrome extension that captures your [gemini.google.com](https://gemini.google.com) conversations and sends them to your local yourOS instance.

## Loading the extension in Chrome

1. Open Chrome and go to `chrome://extensions`
2. Toggle **Developer mode** on (top-right)
3. Click **Load unpacked**
4. Select the `extension/` folder from this repo

The extension icon should appear in your toolbar.

## Setup

1. **Get your auth token**
   On macOS or Linux, open a terminal and run:
   ```
   cat ~/.youros/extension_token
   ```
   On Windows, open PowerShell and run:
   ```powershell
   Get-Content "$HOME\.youros\extension_token"
   ```
   If the file doesn't exist, start the yourOS backend once and it'll be created automatically.

2. **Configure the extension**
   Click the extension icon, then click **Settings**.
   - **Backend URL**: leave blank. The extension tries `https://127.0.0.1:8000` first, then `http://127.0.0.1:8000`, and sends nothing until one of them answers.
   - **Auth token**: paste the value from step 1
   - Click **Save**

3. **Enable capture**
   Click the extension icon and toggle **Capture conversations** ON.

## How it works

- The extension watches the Gemini page for new conversation turns.
- When a turn completes (user submit or model stream done), it's sent to `POST /api/gemini-capture` on your local yourOS backend.
- Captured conversations appear in the **Gemini Captures** section on the My Gems page in yourOS.
- Capture is **off by default**: you control it from the popup.

## Privacy

All data stays on your machine. Nothing is sent to any remote server other than your local yourOS backend running at `127.0.0.1:8000`.
