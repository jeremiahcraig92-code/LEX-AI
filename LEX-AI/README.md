# LEX — Cyberpunk Desktop AI Assistant

LEX is a Windows desktop assistant with a dark aqua/cyan and red dashboard, powered by Groq.
It uses the two uploaded ALFRED Groq source files as its functional starting point, rebranded and
connected to a new dashboard. The Claude/Anthropic variants are kept only in `legacy/` for reference.

## Features included

- Groq chat with multi-turn context and tool calling
- Voice input through Groq Whisper (`sounddevice` + `numpy`)
- Spoken replies through `pyttsx3`
- System overview: CPU, RAM, disk, uptime and a live CPU history graph
- Webcam preview, snapshots, video recording, pause/resume, fullscreen and opt-in Groq image analysis
- Quick actions: Notepad, browser, screenshot, shutdown and restart (power actions ask for permission)
- Apps launcher for common Windows applications
- File browser for user-selected folders
- Deep research through the `ddgs` search package
- Browser launcher
- Calculator with restricted arithmetic evaluation, calendar view, translator and unit conversions
- Network information and a Windows Defender status query
- Notes/memory, to-dos and reminders from the original Groq assistant backend
- Settings page that reports configured models without displaying the API key
- Optional Open-Meteo weather panel when `LEX_HOME_LOCATION` is configured in `.env`

## Install on Windows

1. Extract the project into a folder, for example `C:\LEX`.
2. Double-click `install.bat` once to create the virtual environment and install dependencies. Alternatively, open CMD in that folder and run:

   ```cmd
   cd /d C:\LEX
   py -3 -m venv .venv
   .venv\Scripts\activate
   python -m pip install -r requirements.txt
   copy .env.example .env
   notepad .env
   ```

3. In `.env`, add your Groq API key. The default vision model is `qwen/qwen3.8-27b`, which Groq currently lists as vision-capable. The chat model is `openai/gpt-oss-120b`.

   ```env
   GROQ_API_KEY=your_new_groq_key
   GROQ_MODEL=openai/gpt-oss-120b
   GROQ_VISION_MODEL=qwen/qwen3.8-27b
   GROQ_STT_MODEL=whisper-large-v3-turbo
   LEX_HOME_LOCATION=Kampala, Uganda
   ```

4. Save `.env`, then launch by double-clicking `run_lex.bat` or run:

   ```cmd
   python main.py
   ```

   Or double-click `run_lex.bat` again.

### Existing `.venv` and `.env`

If you already have a working `C:\LEX\.venv` and `C:\LEX\.env`, keep them. Extract the new project files into `C:\LEX` and allow the new source files to replace the old ALFRED source files. Do **not** replace your existing `.env` or `.venv` folder. Your key must stay private.

## Camera and microphone privacy

- The webcam is off at startup. Click **START CAMERA** to activate it.
- Click **SNAPSHOT** to save a still image locally.
- Click **ANALYZE LAST SNAPSHOT WITH LEX** only when you explicitly want the image sent to the Groq vision model.
- Video recording only starts when you click **RECORD**.
- Microphone listening only starts when you click **START LISTENING**.
- LEX stops the camera when the application closes.

The app does not implement an always-listening wake-word detector yet. Voice mode is user-activated, continuous listening while enabled, and can be stopped with the same button.

## Useful commands

- `help`
- `briefing`
- `todos`
- `reminders`
- `memory`
- `voice on` / `voice off`
- `talk` / `text`
- `permissions` / `revoke`

You can also ask LEX naturally to open applications, search the web, inspect system usage, find files, create reminders, and use the supported computer tools. Sensitive operations prompt for permission.

## Troubleshooting

- **401 Invalid API Key:** revoke any key that has been shared, create a fresh key in Groq Console, and update `GROQ_API_KEY` in `.env`.
- **Model not found/decommissioned:** set `GROQ_MODEL` to a model currently available in your Groq Console.
- **No camera:** install dependencies again, check Windows Settings → Privacy & security → Camera, and confirm that another application is not using the camera.
- **No microphone:** check Windows Settings → Privacy & security → Microphone and Windows input-device selection.
- **Tkinter missing:** install the standard Windows Python distribution from python.org (with Tcl/Tk support).
- **Web search unavailable:** LEX will report that the DDGS provider is not configured or cannot be reached.

## File map

- `main.py` — application entry point
- `install.bat` — first-time Windows setup
- `run_lex.bat` — launches LEX after setup
- `test_groq.py` — standalone Groq connection test
- `dashboard.py` — new LEX cyberpunk dashboard and UI integration
- `lex_core.py` — Groq assistant brain based on the uploaded `alfred_groq.py`
- `webcam.py` — local webcam preview and recording
- `weather_service.py` — optional Open-Meteo current weather lookup
- `requirements.txt` — dependencies
- `.env.example` — safe configuration template
- `legacy/` — original Groq GUI/backend copies for reference
