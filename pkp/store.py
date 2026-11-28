import json, os
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"

def load(name):
    return json.loads((DATA / name).read_text())

def save(name, obj):
    DATA.mkdir(mode=0o700, exist_ok=True)
    path = DATA / name
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)  # atomic: sync and delays.py read each other's files

def load_or(name, default):
    return load(name) if exists(name) else default

def exists(name):
    return (DATA / name).exists()
