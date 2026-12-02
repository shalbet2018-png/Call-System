# Call System

Call System tracks every call on the business Safaricom line. You can scroll back through calls from any date and add notes, categories, follow-ups and "important" flags to each one.

```
 Business phone (Android app)          Office PC (Windows app)
 ┌───────────────────────────┐  Wi-Fi   ┌────────────────────────────────┐
 │ reads the phone's call log│ ───────► │ stores every call (calls.db)   │
 │ picks only the Safaricom  │  or      │ dashboard: scroll, search,     │
 │ SIM, sends after each call│ internet │ notes, categories, follow-ups  │
 └───────────────────────────┘          │ missed-call pop-ups, CSV export│
                                        └────────────────────────────────┘
```

| folder | what |
|---|---|
| `desktop/` | Windows app (Electron). Runs the server in the background, sits in the tray, and alerts you to missed calls. |
| `android/` | Android app (Kotlin). Install it on the phone that has the business SIM. |
| `server/` | The call database, the dashboard and the sync API (Python, no extra packages needed). |
| `.github/workflows/` | GitHub builds both apps automatically on every push. |

## Getting the apps

After each push, open the repository on GitHub → **Actions** → the latest run → **Artifacts**:
- **CallSystem-windows-installer**: run the `.exe` on the office PC.
- **CallSystem-android**: copy `CallSystem.apk` to the business phone and open it. Allow "install unknown apps" when the phone asks.

The Windows app needs **Python 3** installed on the PC (python.org; tick "Add to PATH").

## Setting up

1. **On the PC:** open **Call System**. In the tray icon menu, tick **Start with Windows**. The first time it runs, Windows may ask to allow network access. Allow it on **private networks**, so the phone can reach the PC over the office Wi-Fi.
2. In the app, click **📱 Connect phone**. It shows the server address and the sync key.
3. **On the phone:** open Call System and allow **call history** and **phone** access. Then fill in:
   - the server address and sync key from step 2
   - who uses the phone
   - which SIM is the Safaricom business line
   - the date to start sending calls from

   Tap **Save & test**. You should see *Connected ✓*.
4. Tap **Stop battery saver from pausing sync** and set Call System to *Unrestricted* or *Don't optimise*.

From then on, every call is sent a few seconds after hang-up. If the phone is away from the office Wi-Fi, calls wait on the phone and are sent when it reconnects. The phone also checks every 15 minutes, and nothing is duplicated.

### Call recordings
Android doesn't let ordinary apps record calls, so Call System uses the phone's **built-in call recorder** instead. Tecno, Infinix, itel, Samsung, Xiaomi, Oppo and others have one.
1. In the phone's dialer: ⋮ → **Settings** → **Call recording** → turn on **auto-record all calls**.
2. In the Call System app, keep **Upload call recordings** ticked, and allow access to **audio files**.

After each answered call, the app finds the recorder's file and uploads it. It looks for files saved around the call's time in a folder named like "Call"/"Record", or with the caller's number in the file name. Each recorded call then gets a ▶ player and a download link, and the **🎙 Recorded** filter lists them.

Recordings are stored in `%APPDATA%\Call System\data\recordings\`. Deleting a call deletes its recording too. Some recorders save `.amr` files, which the app can't play: use **Download** and open them in a media player.

### Away from the office Wi-Fi
**Nothing is lost when the phone is away.** Calls stay in the phone's call log and are sent as soon as the phone is back on the office Wi-Fi. Recordings are picked up if the phone is back within **2 days**. The office PC must be on, with Call System running.

To sync **live from anywhere** (over mobile data), use one of these:
- **Tailscale (recommended, free, no domain needed):**
  1. Install Tailscale on the office PC and on the business phone, and sign in to the **same** Tailscale account on both.
  2. In the phone's Tailscale app, turn on **Always-on VPN**.
  3. On the phone, set Call System's server address to the PC's Tailscale address, e.g. `http://100.x.y.z:8080` (shown in the Tailscale app). This address works both in the office and away.

  Nothing is exposed to the public internet.
- **Cloudflare Tunnel:** gives the PC a public HTTPS address such as `https://calls.yourbusiness.co.ke`, but needs a domain. Add `"public_url": "<that address>"` to `config.json` (tray → *Open data folder*) and use it on the phone.

### Deleting calls
Deleting a call in the dashboard also deletes its recording. The PC remembers deleted calls, so the phone app can't add them back when it re-sends recent calls.

## Where the data lives
Everything is stored in `%APPDATA%\Call System\data\`:
- `calls.db`: all calls and notes. **Back this up.**
- `recordings\`: call audio uploaded from the phone. **Back this up too.**
- `config.json`: the sync key and the dashboard login. It's private and is never put on GitHub.

## Development
```
cd desktop && npm install && npx electron .     # run the Windows app
cd server && python server.py                   # or just the server, at http://localhost:8080
```
- **Long folder paths on Windows:** keep the project in a short path such as `C:\dev\call-system`. Electron fails with "V8 startup snapshot" errors in very deep folders.
- **Android:** open `android/` in Android Studio, or let the GitHub workflow build it.

### Signing the Android app (recommended before giving it to staff)
Without your own signing key, each new build has a different signature, so an update means uninstalling the old version first. To fix that:
1. Create a keystore once.
2. Add these repository secrets: `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`.

The workflow uses them automatically.

## Privacy (Kenya Data Protection Act 2019)
Call logs are personal data:
- Only staff who need the dashboard should have its login.
- Delete records you no longer need.
- If you upload recordings, tell callers that calls are recorded. A line in your greeting is enough.
