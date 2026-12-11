# Windows / PowerShell reproduction

The validated local interpreter is CPython 3.12.10. The project has its own
ignored `.venv`; no shared deep-learning environment is required.

```powershell
py -3.12 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements-repro.txt
& .\.venv\Scripts\python.exe -m pip install --no-build-isolation -e .
& .\.venv\Scripts\python.exe -m pytest -q
& .\.venv\Scripts\python.exe -m cutflow_agent.cli run --prompt '12秒海边日落旅行，不要感叹号'
& .\.venv\Scripts\python.exe scripts\demo_hitl_cli.py --instruction '把第1个镜头文案改为「海风轻轻吹过」'
```

The CLI prints the actual thread ID and output paths. Keep the workspace and
thread ID together to resume or refine an existing draft. PNG files are rendered
storyboard cards, WAV files contain synthetic rhythm tones, and AVI previews
are silent; audio is exported separately. This is a local workflow demonstration,
not neural video generation or intelligible TTS.

Windows rendering uses an installed CJK font; no proprietary font file is
distributed. On other platforms set `CUTFLOW_FONT_PATH` to a locally licensed
CJK font. Without one the image displays an explicit notice, while Unicode
text remains in PNG metadata and draft/SRT exports.

For the three-process HTTP integration, keep `AIGC-Gateway-Runtime` next to this
checkout and run from this project:

```powershell
& .\.venv\Scripts\python.exe ..\AIGC-Gateway-Runtime\scripts\run_day2_e2e_bridge.py
```

This verifies the real local HTTP path through the gateway with a deterministic
fixture. No API key or commercial model is required. The report identifies both
source SHAs and states `external_llm_tested=false`.

GitHub Actions installs the fixed dependencies in a fresh Windows environment
and runs the suite. Action revisions were resolved from the official
[checkout](https://github.com/actions/checkout) and
[setup-python](https://github.com/actions/setup-python) repositories on 2026-12-11.
The dependency file reproduces package versions, not byte-identical machine
images or deterministic performance timings.
