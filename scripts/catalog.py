"""Read the local candidate lock. Runtime hosts never resolve moving branches or tags."""
import hashlib
import json
from pathlib import Path
import tomllib
from zipfile import ZipFile

from common import digest, require

ROOT = Path(__file__).resolve().parents[1]
LOCK = tomllib.loads((ROOT / 'versions/candidate.toml').read_text('utf-8'))
ROLES = {
    'sso': ('sso', 'prepare', 'registration'),
    'laslog': ('laslog', 'image'),
    'plugin': ('plugin', 'properties', 'plugin_info'),
    'monitoring': ('laslog', 'sso'),
}


def verified(directory, role=None, *, lock=LOCK):
    keys = ROLES[role] if role else lock['assets']
    files = {}
    for key in keys:
        entry = lock['assets'][key]
        require(Path(entry['file']).name == entry['file'] and '\\' not in entry['file'], '无效的制品名。')
        path = directory / entry['file']
        require(path.is_file() and not path.is_symlink() and digest(path) == entry['sha256'],
                f"缺少制品或摘要不符：{entry['file']}。不要使用不同批次或同名文件。")
        files[key] = path
    sso = lock['sso']
    if 'sso' in files:
        with ZipFile(files['sso']) as bundle:
            prefix = sso['version'] + '/'
            meta = json.loads(bundle.read(prefix + 'provenance/release-manifest.json'))
            history = json.loads(bundle.read(prefix + 'database/migration-manifest.json'))['migrations']
            require(meta['version'] == sso['version'] and meta['source']['commit'] == sso['commit']
                    and meta['source']['dirty'] is False
                    and (sso['sdk'] != sso['version'] or meta['artifacts']['starter']['sha256'] == sso['starter_sha256'])
                    and max(int(m['jarPath'].split('/')[-1].split('__')[0][1:]) for m in history) == sso['schema'],
                    '身份服务版本、迁移或 Starter 不匹配。')
    if 'sdk' in files:
        with ZipFile(files['sdk']) as sdk:
            name, = [n for n in sdk.namelist() if n.endswith('.jar')]
            require(name.endswith('/las-sso-spring-boot-starter-' + sso['sdk'] + '.jar')
                    and hashlib.sha256(sdk.read(name)).hexdigest() == sso['starter_sha256'], 'SDK 与身份服务不匹配。')
    if 'laslog' in files:
        with ZipFile(files['laslog']) as bundle:
            meta = json.loads(bundle.read('provenance/release.json'))
            log = lock['laslog']
            require(meta['checkoutDirty'] is False and meta['version'] == log['version']
                    and meta['sourceCommit'] == log['commit'] and meta['schemaVersion'] == log['schema']
                    and meta['starterVersion'] == sso['sdk'] and meta['starterSha256'] == sso['starter_sha256'],
                    '网站必须来自清洁的指定提交，且数据库和 SDK 须与组合一致。')
            with bundle.open(f"backend/laslog-server-{log['version']}.jar") as jar, ZipFile(jar) as app:
                name, = [n for n in app.namelist() if n.startswith('BOOT-INF/lib/las-sso-spring-boot-starter-')]
                require(name == f"BOOT-INF/lib/las-sso-spring-boot-starter-{sso['sdk']}.jar"
                        and hashlib.sha256(app.read(name)).hexdigest() == sso['starter_sha256'],
                        '网站内嵌 SDK 与独立发行不一致。')
            if 'web' in files:
                with ZipFile(files['web']) as web:
                    public = {n for n in bundle.namelist() if n.startswith('web-dist/')}
                    require(public == set(web.namelist()) and all(web.read(n) == bundle.read(n) for n in public),
                            '独立网页制品与后端发行包不一致。')
    if 'plugin_info' in files:
        meta = json.loads(files['plugin_info'].read_bytes())
        runtime = lock['runtime']
        # laslogCandidateVersion records the build baseline, not a protocol pin.
        require(meta['pluginVersion'] == lock['plugin']['version'] and meta['gatewayConfigFormat'] == lock['plugin']['format'] == 1
                and meta['schemaVersion'] == 1 and meta['minimumJava'] == runtime['velocity_java']
                and meta['artifact']['filename'] == files['plugin'].name
                and meta['artifact']['sha256'] == lock['assets']['plugin']['sha256']
                and meta['velocity']['sha256'] == runtime['velocity_sha256']
                and meta['limboapi']['sha256'] == runtime['limbo_sha256'], '插件与 LASLOG 或代理依赖不匹配。')
    return files
