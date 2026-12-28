"""Assemble the two tested archives from this run, without rebuilding or modifying them."""
import argparse
import os
from pathlib import Path
import re
import shutil
import sys

from portable import PYTHON
from releases import ROOT, digest, order, require

PLATFORMS = (('linux', 'tar.gz'), ('windows', 'zip'))
REPOSITORY = 'https://github.com/LazyAlienServer/LASDeploy'
LEGACY_LASLOG = f'{REPOSITORY}/releases/tag/las-set-533a4af407b4722b-652a6684d716'


def _archive_name(platform, extension):
    return f'LASDeploy-{platform}-x86_64.{extension}'


def _user_changes(version):
    source = ROOT / 'ci/tool-notes' / f'{version}.md'
    if not source.exists() and not source.is_symlink():
        return []
    require(source.is_file() and source.resolve() == source, f'Unsafe tool notes input: {source.name}')
    changes = source.read_text(encoding='utf-8').splitlines()
    require(changes and all(re.fullmatch(r'- \S.*', line) for line in changes),
            f'Tool notes {source.name} must contain nonempty Markdown bullets, one per line')
    return changes


def _release_notes(version, run_url=''):
    order('v' + version)
    require(not run_url or re.fullmatch(r'https://github\.com/[\w.-]+/[\w.-]+/actions/runs/[1-9][0-9]*', run_url, re.ASCII),
            'Invalid GitHub verification run URL')
    tag = f'lasdeploy-v{version}'
    download = f'{REPOSITORY}/releases/download/{tag}'
    guide = f'{REPOSITORY}/blob/{tag}'
    lines = ['你可以用自带 Python 的便携工具核验组件、生成本机配置和准备更新，无需另装工具运行时。']
    if '-rc.' in version:
        lines += ['', '> ⚠️ 本版为预发行（RC），不代表生产放行。']
    changes = _user_changes(version)
    if changes:
        lines += ['', '## 🛠️ 改进与优化', '', *changes]
    lines += [
        '', '## 📦 便携包与兼容性', '',
        '| 平台 | 本次便携包 | 解压后在 `LASDeploy` 目录运行 | 随包运行时 |',
        '| --- | --- | --- | --- |',
    ]
    for platform, extension in reversed(PLATFORMS):
        archive = _archive_name(platform, extension)
        system, launcher = ('Linux', './lasdeploy') if platform == 'linux' else ('Windows', r'.\lasdeploy.exe')
        lines.append(f'| {system} x86-64 | [{archive}]({download}/{archive}) | `{launcher}` | Python {PYTHON} |')
    lines += [
        '', '上表是工具启动器的平台；网站和身份服务的主机配置需要 Linux。组件和代理的运行依赖另备，按所选组合核对。',
        '工具版本 `lasdeploy-v…` 与独立验收的组件组合 `las-set-…` 分开发布。',
        '', '## 🚀 安装与升级', '',
        f'- 下载对应平台的便携包和本次发布的 [SHA256SUMS]({download}/SHA256SUMS)，'
        '用 `Get-FileHash`（Windows）或 `sha256sum`（Linux）核对后解压到 Git 仓库外。',
        '- 只更换工具时，在单独目录解压并沿用原账号和本机登记，不覆盖服务安装目录或配置。工具不会自动升级或切换服务。',
        '- 首次建站按安装指南；已有站点按目标版本的发行手册核对升级起点和迁移步骤，不重新初始化。',
        f'- 历史 LASLOG `0.1.0-rc.2` 使用[原离线包及其手册]({LEGACY_LASLOG})，不使用新版向导重新配置。',
        '', '## 📖 相关文档', '',
        f'- [下载与快速开始]({guide}/README.md#快速开始)',
        f'- [安装与部署]({guide}/docs/installation.md) · [配置说明]({guide}/docs/configuration.md)',
        f'- [升级与数据保护]({guide}/docs/operations.md#升级及数据保护)',
    ]
    if run_url:
        lines.append(f'- [本次便携包验收运行]({run_url})')
    return '\n'.join(lines) + '\n'


def assemble(source, delivery, version):
    notes = _release_notes(version, os.environ.get('LASDEPLOY_VERIFICATION_URL', '')) if version else ''
    require({entry.name for entry in source.iterdir()} == {f'lasdeploy-{name}-x86_64' for name, _ in PLATFORMS},
            'Expected exactly the two platform jobs from this run')
    packages = []
    for platform, extension in PLATFORMS:
        directory = source / f'lasdeploy-{platform}-x86_64'
        archive = directory / _archive_name(platform, extension)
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
    if notes:
        (delivery / 'release-notes.md').write_text(notes, encoding='utf-8', newline='\n')
    print(f'lasdeploy-v{version}' if version else 'Verification only; no release requested')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument('--source', type=Path)
    cli.add_argument('--output', type=Path)
    cli.add_argument('--version', default='', help='X.Y.Z[-rc.N]; omit for verification only')
    cli.add_argument('--preview', action='store_true', help='render release notes to stdout, without archives')
    args = cli.parse_args()
    try:
        if args.preview:
            if not args.version or args.source is not None or args.output is not None:
                cli.error('--preview requires --version and does not accept --source or --output')
            sys.stdout.buffer.write(_release_notes(args.version).encode('utf-8'))
        else:
            if args.source is None or args.output is None:
                cli.error('assembly requires --source and --output')
            assemble(args.source, args.output, args.version)
    except (OSError, ValueError) as error:
        cli.exit(1, f'Tool delivery failed: {error}\n')
