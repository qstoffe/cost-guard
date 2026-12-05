"""Separate, bounded, disposable last-good public benchmark cache."""
import json
import os
from pathlib import Path
import tempfile

MAX_BYTES = 2 * 1024 * 1024


class BenchmarkCache:
    def __init__(self, root):
        directory = Path(root) / 'cache'
        self.path = directory / 'terminal-bench-v2.json'
        self.legacy_path = directory / 'terminal-bench-4-v1.json'

    def candidates(self):
        for path, legacy in ((self.path, False), (self.legacy_path, True)):
            try:
                with path.open('rb') as stream:
                    data = stream.read(MAX_BYTES + 1)
                if len(data) <= MAX_BYTES:
                    yield json.loads(data), legacy
            except (OSError, ValueError, RecursionError):
                continue

    def put(self, value):
        data = json.dumps(value, allow_nan=False, separators=(',', ':')).encode('utf-8')
        if len(data) > MAX_BYTES:
            raise ValueError('benchmark_cache_size')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix='benchmark-', suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(data)
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
