"""Build a relocatable LASDeploy archive with a pinned, standalone CPython runtime."""
import argparse
from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from bundle import TOOLS
from releases import ROOT, digest, require

PYTHON = '3.13.18'
ABI = PYTHON.rsplit('.', 1)[0]
RELEASE = '20261215'
UPSTREAM = f'https://github.com/astral-sh/python-build-standalone/releases/download/{RELEASE}/'
# GitHub's published asset digests: /releases/expanded_assets/20261215
RUNTIMES = {
    'windows': ('x86_64-pc-windows-msvc', '8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932'),
    'linux': ('x86_64-unknown-linux-gnu', 'ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7'),
}
LINUX_LAUNCHER = b'''#!/bin/sh
case $0 in
    /*) root=${0%/*}/ ;;
    */*) root=./${0%/*} ;;
    *) root=. ;;
esac
root=$(CDPATH= cd -P "$root" && printf '%s/.' "$PWD") || exit
root=${root%/.}
exec "$root/runtime/bin/python3" -E -s -B -X utf8 "$root/lasdeploy.py" "$@"
'''


def runtime_archive(platform, cache):
    target, sha256 = RUNTIMES[platform]
    name = f'cpython-{PYTHON}+{RELEASE}-{target}-install_only_stripped.tar.gz'
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / name
    if not path.exists():
        with TemporaryDirectory(dir=cache) as directory:
            download = Path(directory) / name
            with urlopen(UPSTREAM + name, timeout=60) as response, download.open('xb') as stream:
                shutil.copyfileobj(response, stream, length=1 << 20)
            require(digest(download) == sha256, f'CPython SHA-256 mismatch: {name}')
            download.replace(path)
    else:
        require(path.is_file() and not path.is_symlink() and digest(path) == sha256,
                f'CPython cache is invalid: {path}')
    return path


def add_stream(archive, name, stream, size, mode=0o644):
    name = 'LASDeploy/' + name
    if isinstance(archive, ZipFile):
        entry = ZipInfo(name)
        entry.create_system = 3
        entry.external_attr = (0o100000 | mode) << 16
        entry.compress_type = ZIP_DEFLATED
        entry.file_size = size
        with archive.open(entry, 'w') as output:
            shutil.copyfileobj(stream, output, length=1 << 20)
    else:
        entry = tarfile.TarInfo(name)
        entry.size = size
        entry.mode = mode
        archive.addfile(entry, stream)


def add_file(archive, name, source, mode=0o644):
    with source.open('rb') as stream:
        add_stream(archive, name, stream, os.fstat(stream.fileno()).st_size, mode)


def copy_runtime(archive, platform, path):
    # Only regular runtime files are emitted. The real Linux interpreter takes the
    # portable python3 name; the upstream python3 symlink is not carried over.
    needed = {'python.exe', 'LICENSE.txt', 'Lib/os.py'} if platform == 'windows' else {
        'bin/python3', f'lib/python{ABI}/LICENSE.txt', f'lib/python{ABI}/os.py'}
    seen = set()
    with tarfile.open(path, 'r|gz') as runtime:
        for entry in runtime:
            if not entry.isreg():
                continue
            root, *parts = entry.name.split('/')
            require(root == 'python' and parts and all(p and p not in ('.', '..') for p in parts)
                    and not any(c in entry.name for c in '\\:\0'), 'Unsafe CPython archive path')
            if any(p in ('site-packages', 'ensurepip', '__pycache__') for p in parts):
                continue
            name = '/'.join(parts)
            if platform == 'windows':
                if (parts[0] not in ('DLLs', 'Lib', 'tcl') and name not in ('LICENSE.txt', 'python.exe')
                        and not (len(parts) == 1 and name.endswith('.dll'))):
                    continue
            elif name == f'bin/python{ABI}':
                name = 'bin/python3'
            elif parts[0] != 'lib' or parts[:2] == ['lib', 'pkgconfig'] or any(p.startswith('config-') for p in parts):
                continue
            require(name not in seen, f'Duplicate CPython archive path: {name}')
            seen.add(name)
            mode = 0o755 if name in ('bin/python3', 'python.exe') else 0o644
            with runtime.extractfile(entry) as stream:
                add_stream(archive, 'runtime/' + name, stream, entry.size, mode)
    require(needed <= seen, 'Incomplete CPython runtime')


def windows_launcher(work):
    env = dict(os.environ, CGO_ENABLED='0', GOOS='windows', GOARCH='amd64', GOAMD64='v1',
               GOENV='off', GOFLAGS='', GOTOOLCHAIN='local', GOWORK='off', GOPROXY='off')
    source = ROOT / 'ci/portable_windows.go'
    require(source.is_file() and source.resolve() == source, 'Unsafe launcher input')
    launcher = work / 'lasdeploy.exe'
    subprocess.run(['go', 'build', '-trimpath', '-ldflags=-s -w', '-o', str(launcher), str(source)],
                   cwd=ROOT, env=env, check=True)
    goroot = subprocess.check_output(['go', 'env', 'GOROOT'], cwd=ROOT, env=env, text=True).strip()
    return launcher, Path(goroot) / 'LICENSE'


def package(platform, output, cache):
    output = output.absolute()
    require(not output.exists() and not output.is_symlink(), f'Output directory already exists: {output}')
    name = f'LASDeploy-{platform}-x86_64.' + ('zip' if platform == 'windows' else 'tar.gz')
    with TemporaryDirectory(dir=output.parent) as directory:
        work = Path(directory)
        runtime = runtime_archive(platform, cache if cache is not None else work)
        path = work / name
        if platform == 'windows':
            launcher, license_file = windows_launcher(work)
            archive = ZipFile(path, 'x')
        else:
            archive = tarfile.open(path, 'x:gz', compresslevel=6)
        with archive:
            if platform == 'windows':
                add_file(archive, 'lasdeploy.exe', launcher, 0o755)
                add_file(archive, 'GO-LICENSE.txt', license_file)
            else:
                add_stream(archive, 'lasdeploy', BytesIO(LINUX_LAUNCHER), len(LINUX_LAUNCHER), 0o755)
            for source_name in (*TOOLS, 'versions/candidate.toml'):
                source = ROOT / source_name
                require(source.is_file() and source.resolve() == source, 'Unsafe distribution input')
                add_file(archive, 'lasdeploy.py' if source_name == 'lasdeploy' else source_name, source)
            copy_runtime(archive, platform, runtime)
        sums = f'{digest(path)}  {name}\n'
        output.mkdir()
        path.replace(output / name)
        (output / 'SHA256SUMS').write_text(sums, encoding='ascii', newline='\n')
    print(name)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument('--platform', choices=RUNTIMES, required=True)
    cli.add_argument('--output', required=True, type=Path, help='new directory for the archive and SHA256SUMS')
    cli.add_argument('--cache', type=Path, help='reuse or download a SHA-256-verified CPython runtime archive here')
    try:
        package(**vars(cli.parse_args()))
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as error:
        cli.exit(1, f'Portable archive failed: {error}\n')
