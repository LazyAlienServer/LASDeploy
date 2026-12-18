"""Shared Linux host-local I/O. Never log configuration values or subprocess arguments."""
import hashlib
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
from zipfile import ZipFile


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def outside_git(path):
    require(path.is_absolute() and path.resolve() == path and
            not any((p / '.git').exists() for p in (path, *path.parents)),
            '运行文件须使用 Git 外的规范绝对路径，不能经过符号链接。')


def private_file(path):
    outside_git(path)
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600, '需要当前账号独占的 0600 普通文件。')
    return path


def write_file(path, text, mode=0o600):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write(text)


def unpack(archive, dest):
    # Only digest-verified archives. Do not install links or silently replace entries.
    dest.mkdir(mode=0o700)
    with ZipFile(archive) as bundle:
        for item in bundle.infolist():
            rel = PurePosixPath(item.filename)
            require(rel.parts and not rel.is_absolute() and '..' not in rel.parts and
                    '\\' not in item.filename and ':' not in item.filename and
                    not stat.S_ISLNK(item.external_attr >> 16), '发行 ZIP 路径非法。')
            target = dest.joinpath(*rel.parts)
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(item) as data, target.open('xb') as output:
                shutil.copyfileobj(data, output)


def interpreter(root):
    """Portable host commands keep their own interpreter after the installer is removed."""
    executable = Path(sys.executable)
    runtime = Path(__file__).resolve().parents[1] / 'runtime'
    if not executable.is_relative_to(runtime):
        return executable
    local = root / 'runtime'
    if not local.exists():
        shutil.copytree(runtime, local, symlinks=True)
    return local / executable.relative_to(runtime)


def run(argv, *, cwd=None):
    subprocess.run(argv, cwd=cwd, check=True)
