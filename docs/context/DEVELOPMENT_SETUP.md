# Development Setup

## Prerequisites
- Python 3.8+
- Git
- FFmpeg (System installation or via Python package `imageio-ffmpeg`)

## Environment Setup
```bash
# Clone repository
git clone https://github.com/sejeeswarank/Tools.git
cd Tools

# Optional: Install Python FFmpeg dependency if system FFmpeg is not installed
pip install imageio-ffmpeg

# Install GUI dependency
pip install customtkinter
```

## Launching the GUI

```bash
# Option 1: Double-click the batch launcher
Media Tools.bat

# Option 2: Run directly
python app.py
```

## Building the Standalone Executable (.exe)

```bash
# Option 1: Double-click the build script
build.bat

# Option 2: Run from terminal
cd P:\Tools
pyinstaller --noconfirm "Media Tools.spec"
```
The output `.exe` will be generated at `dist/Media Tools.exe`.
