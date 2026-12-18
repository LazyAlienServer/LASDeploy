"""Assemble the two tested archives from this run, without rebuilding or modifying them."""
import argparse
from pathlib import Path
import shutil

from releases import digest, order, require

PLATFORMS = (('linux', 'tar.gz'), ('windows', 'zip'))


def assemble(source, delivery, version):
    if version:
        order('v' + version)
    require({entry.name for entry in source.iterdir()} == {f'lasdeploy-{name}-x86_64' for name, _ in PLATFORMS},
            'Expected exactly the two platform jobs from this run')
    packages = []
    for platform, extension in PLATFORMS:
        directory = source / f'lasdeploy-{platform}-x86_64'
        archive = directory / f'LASDeploy-{platform}-x86_64.{extension}'
        sums = directory / 'SHA256SUMS'
        require(not directory.is_symlink() and set(directory.iterdir()) == {archive, sums}
                and all(p.is_file() and not p.is_symlink() for p in (archive, sums)) and archive.stat().st_size,
                f'Incomplete or unexpected {platform} delivery')
        line = f'{digest(archive)}  {archive.name}\n'
        require(sums.read_bytes() == line.encode('ascii'), f'{platform} package differs from the tested archive')
        packages.append((archive, line))
    delivery.mkdir()
    for archive, _ in packages:
        shutil.move(archive, delivery / archive.name)
    (delivery / 'SHA256SUMS').write_bytes(''.join(line for _, line in packages).encode('ascii'))
    print(f'lasdeploy-v{version}' if version else 'Verification only; no release requested')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument('--source', type=Path, required=True)
    cli.add_argument('--output', type=Path, required=True)
    cli.add_argument('--version', default='', help='X.Y.Z[-rc.N]; omit for verification only')
    args = cli.parse_args()
    assemble(args.source, args.output, args.version)
