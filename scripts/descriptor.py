"""Format 1 describes questions, never programs or output paths to write."""
import getpass
import json
from pathlib import Path
import re
import sys
import tomllib
import warnings
from urllib.parse import urlsplit

from common import outside_git, require
from settings import domain

TYPES = {'boolean', 'integer', 'select', 'string', 'domain', 'url', 'directory', 'file', 'private_file', 'secret'}
PRIVATE = {'secret', 'private_file'}
ATTRIBUTES = {'key', 'label', 'type', 'required', 'default', 'description', 'options', 'min', 'max',
              'advanced', 'depends_on'}


def nonblank(text):
    return isinstance(text, str) and text.strip() and text.isprintable()


def validate(field, value):
    key, kind = field['key'], field['type']
    error = f'{key}：值不符合 {kind} 的约束。'
    if kind == 'boolean':
        require(type(value) is bool, error)
    elif kind == 'integer':
        require(type(value) is int and field.get('min', value) <= value <= field.get('max', value), error)
    else:
        require(nonblank(value), error)
        if kind == 'domain':
            domain(value)
        elif kind == 'url':
            try:
                parsed = urlsplit(value)
                valid = (parsed.scheme == 'https' and parsed.hostname and parsed.username is None
                         and not parsed.fragment and not parsed.query and parsed.port != 0
                         and not any(c.isspace() or c == '\\' for c in value))
            except ValueError:
                valid = False
            require(valid, error)
        elif kind == 'select':
            require(value in field['options'], error)
        elif kind in ('directory', 'file', 'private_file'):
            path = Path(value)
            require(path.is_absolute(), f'{key}：请填写本机绝对路径。')
            outside_git(path)
            if kind == 'directory':
                require(not path.exists() or path.is_dir(), f'{key}：该位置已存在且不是目录。')
            else:
                require(path.is_file(), f'{key}：找不到指定文件，请检查路径和读取权限。')
    return value


def parse(raw, component):
    spec = tomllib.loads(raw.decode('utf-8'))
    require(type(spec.get('format')) is int and spec['format'] == 1, '不支持此配置描述格式，请更新 LASDeploy。')
    require(set(spec) == {'format', 'component', 'config_version', 'name', 'fields'}
            and spec['component'] == component and type(spec['config_version']) is int and spec['config_version'] > 0
            and nonblank(spec['name']) and isinstance(spec['fields'], list) and spec['fields'], '组件配置描述无效。')
    types = {}
    for field in spec['fields']:
        require(isinstance(field, dict) and field.keys() <= ATTRIBUTES, '不支持的字段属性，请检查配置描述。')
        key, kind = field.get('key'), field.get('type')
        require(isinstance(key, str) and re.fullmatch(r'[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)*', key)
                and key not in types and nonblank(field.get('label')) and isinstance(kind, str) and kind in TYPES,
                '字段标识重复、标签无效或参数类型不受支持。')
        require(all(type(field.get(k, False)) is bool for k in ('required', 'advanced'))
                and ('description' not in field or nonblank(field['description'])), f'{key}：字段属性无效。')
        if 'depends_on' in field:
            require(isinstance(field['depends_on'], str) and types.get(field['depends_on']) == 'boolean',
                    f'{key}：只能依赖之前声明的布尔开关。')
        if 'options' in field or kind == 'select':
            options = field.get('options')
            require(kind == 'select' and isinstance(options, list) and options and all(map(nonblank, options))
                    and len(options) == len(set(options)), f'{key}：选项无效。')
        if 'min' in field or 'max' in field:
            require(kind == 'integer' and all(type(field.get(k, 0)) is int for k in ('min', 'max'))
                    and field.get('min', field.get('max')) <= field.get('max', field.get('min')),
                    f'{key}：数值范围无效。')
        if 'default' in field:
            require(kind not in PRIVATE, '敏感字段不能声明默认值。')
            validate(field, field['default'])
        types[key] = kind
    return spec


def unique(items):
    values = dict(items)
    require(len(values) == len(items), '输入文件含重复字段。')
    return values


def read_answers(path):
    data = json.loads(path.read_bytes(), object_pairs_hook=unique)
    require(isinstance(data, dict), '需要以字段名为键的 JSON 对象。')
    return data


def display(field, value):
    if field['type'] in PRIVATE:
        return '已提供（隐藏）'
    if field['type'] == 'boolean':
        return '是' if value else '否'
    return str(value)


def hidden(question):
    require(sys.stdin.isatty(), '敏感输入需要交互终端。')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        try:
            return getpass.getpass(question)
        except getpass.GetPassWarning:
            raise ValueError('当前终端无法隐藏输入，请更换终端。') from None


def prompt(field, previous=None):
    """Return the value and whether the operator chose it (as opposed to a default)."""
    kind = field['type']
    if 'description' in field:
        print(field['description'])
    hint = ' (y/n)' if kind == 'boolean' else ''
    if kind == 'select':
        hint = ' (' + ' / '.join(field['options']) + ')'
    if kind == 'integer' and 'min' in field and 'max' in field:
        hint = f" ({field['min']}–{field['max']})"
    if previous is not None:
        hint += f' [已保存：{display(field, previous)}]'
    elif 'default' in field:
        hint += f" [{display(field, field['default'])}]"
    elif not field.get('required'):
        hint += ' [可留空]'
    question = field['label'] + hint + '：'
    while True:
        text = hidden(question) if kind == 'secret' else input(question).strip()
        try:
            if not text and previous is not None:
                return validate(field, previous), True
            if (not text or text == '-' and kind != 'secret') and (
                    'default' in field or not field.get('required')):
                return field.get('default'), False
            if kind == 'integer':
                text = int(text)
            elif kind == 'boolean':
                text = {'y': True, 'n': False, '是': True, '否': False}[text.lower()]
            return validate(field, text), True
        except (KeyError, ValueError, OSError):
            if kind in ('file', 'private_file', 'directory'):
                print('请检查绝对路径、文件类型与权限。不能使用 Git 目录或符号链接。')
            else:
                print('输入无效，请按提示重试。')


def collect(spec, supplied, *, interactive=False, advanced=False, saved=None, missing_only=False):
    fields = spec['fields']
    saved = saved or {}
    names = {f['key'] for f in fields}
    require(supplied.keys() <= names, '存在未声明的配置项，请核对目标版本。')
    require(saved.keys() <= {f['key'] for f in fields if f['type'] not in PRIVATE},
            '已保存的配置包含未知项或敏感字段，请核对组件版本。')
    answers, overrides = {}, {}
    for field in fields:
        key = field['key']
        if 'depends_on' in field and not answers.get(field['depends_on']):
            require(key not in supplied, f'{key}：未启用对应功能，不能设置此项。')
            require(not missing_only or key not in saved, f'{key}：新版本不再启用此项，不能丢弃已有选择。')
            continue
        # Never display an unvalidated saved value (e.g. terminal control characters).
        if key in saved and field['type'] not in ('file', 'directory'):
            validate(field, saved[key])
        elif key in saved:
            require(nonblank(saved[key]), f'{key}：已保存的路径无效。')
        required_input = field.get('required') and 'default' not in field
        ask = required_input and key not in saved if missing_only else advanced or not field.get('advanced') or required_input
        if key in supplied:
            require(field['type'] != 'secret', '禁止在普通配置输入中传递口令。')
            value, explicit = validate(field, supplied[key]), True
        elif interactive and ask:
            value, explicit = prompt(field, saved.get(key))
        elif key in saved:
            value, explicit = validate(field, saved[key]), True
        else:
            value, explicit = field.get('default'), False
        require(value is not None or not field.get('required'), f'{key}：缺少必填项。')
        if value is not None:
            answers[key] = value
            if explicit and field['type'] not in PRIVATE:
                overrides[key] = value
    return answers, overrides
