import json
from pathlib import Path

Path("build").mkdir(exist_ok=True)
entry = {"directory": str(Path.cwd()), "file": "src/main.cpp",
         "arguments": ["g++", "-O2", "-c", "src/main.cpp", "-o", "build/main.o"]}
Path("build/compile_commands.json").write_text(json.dumps([entry]))
