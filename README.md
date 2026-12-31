# Keyr

An autotyper for Windows that types your text into any window the way a person would: uneven rhythm, natural pauses, and the occasional typo that gets noticed and fixed.

![The Keyr window with some text ready to type](docs/screenshot.png)

## Features

- **Human-like typing:** speed, pauses and typos vary naturally, and every typo is corrected.
- **Personas:** five built-in typing styles, and you can save your own.
- **Auto-pause:** typing pauses if you switch to another window.
- **Resume later:** if you stop partway, Keyr remembers where you were.
- **Test run:** see how your settings feel in a preview before typing into a real document.
- **Text formats:** optional handling for documents, chat apps and code editors, which change text as you type.

## Install

Download `Keyr-Setup.exe` from the [latest release](https://github.com/kebabcode1/keyr/releases/latest) and run it. It installs for your user only, so it doesn't need administrator rights. To update, run the newer setup file; your settings are kept.

To remove Keyr, use **Settings > Apps** in Windows. Your settings and saved text stay in `%LOCALAPPDATA%\Keyr`; delete that folder to remove them too.

## Run from source

You need Windows, Python and the [WebView2 runtime](https://developer.microsoft.com/microsoft-edge/webview2/), which Windows 11 already includes. Keyr is developed on Python 3.15.

```powershell
git clone https://github.com/kebabcode1/keyr.git
cd keyr
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.py
```

After that, `run.bat` starts it too.

## Using it

1. Paste your text and press **Start**.
2. Click into the document where you want it typed before the countdown ends.
3. Leave that window focused while Keyr types.

| Key | Action |
| --- | --- |
| F8 | Pause or resume |
| F9 or Esc | Stop |

You can change these keys in Settings.

### Pause tags

Put these in your text to control pauses. They aren't typed.

| Tag | Effect |
| --- | --- |
| `[pause]` | Pause for 2 seconds |
| `[pause:10s]`, `[pause:1m30s]` | Pause for that long |
| `[pause:10-15s]` | Pause for a random time in that range |
| `[wait]` | Pause until you resume |

### Text formats

The default, **Exact keys**, types everything as written. If an app adds its own bullets, indents or brackets, choose a matching format in Settings:

- **Documents** lets Google Docs or Word continue lists.
- **Chat** uses Shift+Enter for new lines, so messages aren't sent early.
- **Code editor** removes automatic indents and brackets. Start on an empty line at the end of the file, because it can delete text after the cursor.
- **Detect from window** picks one from the window title.

These are new and have only been tested in simulated editors, so try a short text first.

### Terminal version

```powershell
.venv\Scripts\python.exe main.py --cli
```

Add `-f notes.txt` to load a file or `--wpm 80` to set the speed. Both work with either version.

## Your data

Settings, personas and unfinished sessions are stored on your computer in `%LOCALAPPDATA%\Keyr`. An unfinished session includes its full text, unencrypted, until you finish or dismiss it.

## Development

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests   # run the tests
.venv\Scripts\pyinstaller.exe Keyr.spec --noconfirm      # build the app in dist\Keyr
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" Keyr.iss   # pack it into dist\Keyr-Setup.exe
```

The installer needs [Inno Setup 6](https://jrsoftware.org/isinfo.php). Python is included in the app, so it runs on PCs without Python.

Before building a release, compile PyInstaller's launcher yourself. The ready-made one is also used by a lot of malware, so antivirus tools are more likely to flag it by mistake. You need the Visual Studio C++ build tools. This is only needed once per virtualenv:

```powershell
$env:PYINSTALLER_COMPILE_BOOTLOADER = "1"
.venv\Scripts\python.exe -m pip install --force-reinstall --no-deps --no-cache-dir --no-binary pyinstaller pyinstaller==6.22.3
```

[CLAUDE.md](CLAUDE.md) describes how the code is organized.

## License

[MIT](LICENSE)
