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

### Syncing away from the office (optional)
To sync over mobile data anywhere, give the PC a public address with Cloudflare Tunnel. Then add `"public_url": "https://calls.example.co.ke"` to the config file (tray → *Open data folder* → `config.json`) and use that address on the phone.

## Where the data lives
Everything is stored in `%APPDATA%\Call System\data\`:
- `calls.db`: all calls and notes. **Back this up.**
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
- The apps don't record call audio.
