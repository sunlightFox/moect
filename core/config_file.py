"""Keep a single desktop writer per data directory without locking out read-only MCP."""
import json
import os
from contextlib import nullcontext


def _lock(path):
    # config.json itself is atomically replaced. Keep a stable, empty sibling instead.
    try:
        stream = path.with_name('.config.lock').open('a+b')
    except OSError as exc:
        raise OSError(f'无法打开配置目录，请检查读写权限。\n{path.parent}') from exc
    try:
        if os.name == 'nt':
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        stream.close()
        raise OSError('无法独占配置目录。若 Moect 已经打开，请使用原窗口或退出后重试。') from exc
    return stream


class ConfigFile:
    def __init__(self, path, desktop):
        self.path = path
        self.writer = _lock(path) if desktop else None

    def _stamp(self):
        try:
            info = self.path.stat()
        except FileNotFoundError:
            return None
        return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def load(self):
        with nullcontext(self.writer) if self.writer else _lock(self.path):
            try:
                self.stamp = self._stamp()
                if self.stamp is None:
                    return {}
                saved = json.loads(self.path.read_text(encoding='utf-8-sig'))
                if not isinstance(saved, dict):
                    raise ValueError()
                return saved
            except OSError as exc:
                raise OSError(f'无法读取配置，请检查文件占用和权限后重试。原文件已保留。\n{self.path}') from exc
            except (ValueError, RecursionError) as exc:
                raise OSError(f'配置文件格式异常。请先备份原文件，修复或移走后重试。\n{self.path}') from exc

    def save(self, write, data, closing):
        if self.writer:
            if not self.writer.closed:
                write(self.path, data)
            return
        # Non-desktop callers may overlap. Never replace a newer snapshot on exit.
        with _lock(self.path):
            if self._stamp() != self.stamp:
                if closing:
                    return
                raise OSError('配置已在其他窗口更新，请重新打开 Moect。')
            write(self.path, data)
            self.stamp = self._stamp()

    def close(self):
        if self.writer:
            self.writer.close()
