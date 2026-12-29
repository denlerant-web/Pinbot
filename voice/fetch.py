"""Build-time only. Pin both source and models to one TinyASR release snapshot."""
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
from pathlib import Path
import time
from urllib.request import urlopen

REVISION = "8bdecc4d2bdd3eb53f3c7961372f8b102ea86dd0"
BASE = f"https://raw.githubusercontent.com/dkaraush/tinyasr/{REVISION}/"


def fetch(line):
    checksum, path = line.split()
    for attempt in range(3):
        try:
            with urlopen(BASE + path, timeout=90) as response:
                data = response.read(40 * 1024 * 1024)
            if hashlib.sha256(data).hexdigest() != checksum:
                raise ValueError(f"TinyASR checksum mismatch for {path}")
            break
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if path.endswith(".gz"):
        data = gzip.decompress(data)
        target = target.with_suffix("")
    target.write_bytes(data)


if __name__ == "__main__":
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(fetch, Path("sha256.txt").read_text().splitlines()))
