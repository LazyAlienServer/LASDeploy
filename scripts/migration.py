"""Compare configuration contracts, never infer a rename or coerce an operator value."""
import json
from pathlib import Path
import subprocess
import sys
import tomllib

import descriptor
import distribution
import library
import website
from common import private_file, require, unpack


def versions(old, target, role, *, allow_rc=False, same=False):
    changed = False
    for key, current in library.versions(old, role).items():
        next_version = target[key]['version']
        print(f'{key}：{current} → {next_version}')
        require(distribution.order(next_version) >= distribution.order(current), '拒绝降级，请使用独立恢复流程。')
        require(allow_rc or '-rc.' in current or '-rc.' not in next_version,
                '从稳定版切到预发布版必须显式允许 RC。')
        if next_version != current:
            changed = True
        elif key == role:
            library.compare(old, target, role, downloading=True)
        else:
            require(old['assets'][key]['sha256'] == target['assets'][key]['sha256'], '同版本制品摘要变化。')
        if key in ('laslog', 'sso') and role != 'monitoring':
            before, after = old[key]['schema'], target[key]['schema']
            require(after >= before, '数据库版本倒退，不能继续。')
            print(f'数据库：V{before} → V{after}。' + ('需要迁移，禁止单独回退程序。' if after > before else '仍需检查实际迁移历史。'))
    if not changed and not same:
        print('组件版本未变化，无需更新。要复核同版本配置请显式选择 --same-version。')
    return changed or same


def overrides(root):
    return tomllib.loads(private_file(root / 'overrides.toml').read_text('utf-8'))


def public_fields(spec):
    return {f['key']: f for f in spec['fields'] if f['type'] not in descriptor.PRIVATE}


def translate(previous, current, saved, release):
    before, after = public_fields(previous), public_fields(current)
    require(saved.keys() <= before.keys(), '存在未知或私密配置项，不能自动迁移。')
    for key, value in saved.items():
        descriptor.validate(before[key], value)
    saved.pop('ledger_owner', None)
    v1, v2 = previous['config_version'], current['config_version']
    require(v2 >= v1, '不能降低配置结构版本。')
    print(f'配置结构：{v1} → {v2}')
    incompatible = False
    for key, field in before.items():
        if key not in after or field['type'] != after[key]['type']:
            incompatible = True
            print(f"  需组件转换：{field['label']}")
    if v1 != v2 or incompatible:
        # Only the verified target's fixed entry can define the transformation.
        result = subprocess.run([sys.executable, '-E', '-s', '-B', release / website.ENTRY,
                                 'migrate-options', '--from-version', str(v1)], cwd=release,
                                input=json.dumps(saved).encode('ascii'), capture_output=True, timeout=45)
        require(result.returncode == 0 and len(result.stdout) <= 65536,
                '组件不支持该配置转换或转换失败。保留原配置，请检查该版本升级指南。')
        saved = json.loads(result.stdout, object_pairs_hook=descriptor.unique)
        require(isinstance(saved, dict) and saved.keys() <= after.keys(), '组件返回了未声明或私密的选项。')
    return saved


def changes(previous, current, saved):
    before = {f['key']: f for f in previous['fields']}
    for field in current['fields']:
        key, label = field['key'], field['label']
        if key in saved:
            print(f'  保留选择：{label}')
        elif field['type'] in descriptor.PRIVATE:
            print(f'  私密材料：{label}（由组件核对或重新提供）')
        elif key not in before:
            action = '默认 ' + descriptor.display(field, field['default']) if 'default' in field else (
                '需补充' if field.get('required') else '可选，留空')
            print(f'  新增：{label} · {action}')
        elif before[key].get('default') != field.get('default'):
            values = [descriptor.display(f, f['default']) if 'default' in f else '无默认值'
                      for f in (before[key], field)]
            print(f'  默认值变化：{label} · {values[0]} → {values[1]}')


def website_candidate(args, old, inputs, destination, extra):
    previous = descriptor.parse((args.root / 'release' / website.SPEC).read_bytes(), 'laslog')
    require(previous['config_version'] == old['config_version'], '旧配置描述与安装记录不一致。')
    current = website.description(inputs['laslog'])
    release = destination / 'release'
    unpack(inputs['laslog'], release)
    saved = translate(previous, current, overrides(args.root), release)
    # A live site's private files are bound by the component. Never re-run ledger bootstrap.
    reused = {f['key'] for f in previous['fields'] if f['type'] == 'private_file'}
    current['fields'] = [f for f in current['fields'] if f['key'] != 'ledger_owner'
                         and not (f['key'] in reused and f['type'] == 'private_file')]
    if 'web_root' in saved:
        web = Path(saved.pop('web_root'))
        if 'web_root' not in extra:
            extra['web_root'] = str(web.with_name(web.name + '-' + args.lock['laslog']['version']))
    require(not saved.keys() & extra.keys(), '请用已保存的选项修改配置；补充文件不能覆盖已有选择。')
    changes(previous, current, saved)
    values, explicit = descriptor.collect(current, extra, saved=saved, interactive=args.interactive,
                                           missing_only=True)
    print(f"新静态目录：{values['web_root']}（未发布）")
    website.invoke(destination, args.lock, 'migrate', values, inputs['image'], previous=args.root)
    return explicit, current['config_version']
