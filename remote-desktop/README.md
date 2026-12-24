# Remote desktop

See and control your Mac or Windows PC from a browser: phone, tablet or another computer.
The page is served by the computer itself, so nothing goes through someone else's website.

## Set up

**1. Install [Tailscale](https://tailscale.com/download)** (free for personal use) on the computer and on
your phone, and sign in to the same account on both. It connects your own devices with an encrypted
private network, so this works from anywhere without opening your router to the internet.

**2. Start the program on the computer you want to control.** It needs
[Python](https://www.python.org/downloads/) 3.9 or newer.

- **Mac:** open Terminal, type `bash ` (with a space), drag `start-mac.command` into the window, press Enter.
  The first time, macOS asks for two permissions. Switch on Terminal under *System Settings > Privacy & Security*
  in **Screen & System Audio Recording** and **Accessibility**, quit Terminal with Cmd+Q and start again.
- **Windows:** double-click `start-windows.bat`. If the firewall asks, allow access.

**3. Scan the QR code** with your phone, or open the shown address and enter the password.
On an iPhone, *Share > Add to Home Screen* gives you a full-screen version.

Only at home? Without Tailscale the program offers to use your Wi-Fi instead. That connection is not
encrypted, so don't do it on a network you share with strangers.

## Using it

| | Trackpad mode | Touch mode |
|---|---|---|
| Click | tap | tap the spot |
| Right-click | two-finger tap, or hold and let go | hold and let go |
| Drag | hold, then move | hold, then move |
| Scroll | two fingers | one finger |
| Zoom | pinch | pinch; two fingers also move the view |

**Keyboard** opens the phone's keyboard. **Ctrl**, **Alt**, **Cmd/Win** and **Shift** apply to the next key or
click. From a computer, mouse and keyboard just work, and Cmd+C on a Mac becomes Ctrl+C on a PC (and vice versa).

## Options

Add these after the start command, e.g. `bash start-mac.command --view-only`.

| Option | |
|---|---|
| `--lan` | also allow devices on the same Wi-Fi (not encrypted) |
| `--view-only` | show the screen, ignore mouse and keyboard |
| `--new-password` | replace the password |
| `--port 8800` | use another port |
| `--allow-sleep` | let the computer go to sleep as usual |

## Good to know

- Anyone with the password has full control of the computer. It's stored in `.remote-desktop/password` in your
  home folder, never in this project. **Don't forward the port on your router.**
- While the program runs, the computer stays awake and doesn't lock by itself. A closed laptop still sleeps.
- No sound, and no file transfer.
- Windows hides its admin prompts and lock screen from normal programs, so those can't be controlled.
- Some shortcuts, like Cmd+W, are taken by the browser. Use the buttons in the bar for those.

Tests: `.venv/bin/python -m unittest` (Windows: `.venv\Scripts\python -m unittest`).
