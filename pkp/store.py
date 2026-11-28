import json, os
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"

def load(name):
    return json.loads((DATA / name).read_text())

def save(name, obj):
    DATA.mkdir(mode=0o700, exist_ok=True)
    path = DATA / name
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)

def exists(name):
    return (DATA / name).exists()
