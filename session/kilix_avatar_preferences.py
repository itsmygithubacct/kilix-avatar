"""Small private preferences shared by temporary and saved Avatar chats."""
import json
import os
from pathlib import Path
import stat
import tempfile


class VolumePreference:
    def __init__(self):
        self.root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "kilix-avatar"
        self.path = self.root / "volume.json"

    def check_root(self):
        info = self.root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Avatar preferences must be private and owned by you")

    def load(self):
        if not self.root.exists() and not self.root.is_symlink():
            return 100
        self.check_root()
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return 100
        with os.fdopen(fd, 'r', encoding='utf-8') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 1024:
                raise ValueError("Avatar volume must be a bounded private file")
            record = json.load(stream)
        if (not isinstance(record, dict) or record.get('schema') != 1 or
                type(record.get('volume')) is not int or not 0 <= record['volume'] <= 100):
            raise ValueError("Invalid saved Avatar volume")
        return record['volume']

    def save(self, volume):
        if type(volume) is not int or not 0 <= volume <= 100:
            raise ValueError("Avatar volume must be an integer from 0 to 100")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.check_root()
        fd, temporary = tempfile.mkstemp(prefix='.volume-', dir=self.root)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump({'schema': 1, 'volume': volume}, stream)
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
