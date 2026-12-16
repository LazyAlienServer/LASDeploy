#!/usr/bin/env python3
"""Plan a LASLOG registration and assemble a private handoff from local OP evidence."""

import argparse
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import sys

# Running the support tool must not write to its delivery directory.
sys.dont_write_bytecode = True
from sso_rc3_prepare import (
    CLIENT, MACHINE, Invalid, assignments, create_file, https_origin, matches,
    outside_release_tree, private_host, protected, protected_dir, read_secret, regular, require,
)

SCOPES = ["openid", "profile"]
ENDPOINTS = (
    ("AUTHORIZATION_URI", "authorization_endpoint", "/oauth2/authorize"),
    ("TOKEN_URI", "token_endpoint", "/oauth2/token"),
    ("JWK_SET_URI", "jwks_uri", "/oauth2/jwks"),
    ("END_SESSION_URI", "end_session_endpoint", "/connect/logout"),
    ("REVOCATION_URI", "revocation_endpoint", "/oauth2/revoke"),
)


def deployment_plan(issuer, origin, client, client_name, machine, audiences, idle, days, access):
    require(https_origin(issuer)[0] != https_origin(origin)[0], "身份服务与 LASLOG 必须使用不同的 HTTPS 主机名。")
    require(matches(CLIENT, client), "浏览器 client ID 格式无效。")
    require(matches(MACHINE, machine), "C2 machine ID 只接受小写字母、数字及连字符，并以字母或数字开头。")
    require(matches(r"[^\x00-\x1f\x7f]{1,128}", client_name) and client_name == client_name.strip(), "浏览器客户端名称无效。")
    require(1 <= len(audiences) <= 10 and len(set(audiences)) == len(audiences)
            and all(matches(r"[^\s\x00-\x1f\x7f]{1,500}", item) for item in audiences), "audience 必须逐项精确提供且不能重复。")
    require(type(days) is int and type(idle) is int and 1 <= days <= 90 and 1 <= idle <= days * 86400,
            "独立会话需 1–90 天绝对期，且空闲期为不超过绝对期的正整数秒。")
    require(access is None or matches(CLIENT, access), "资格查询 client ID 格式无效。")
    ids = [client.lower(), machine.lower(), *([access.lower()] if access else [])]
    require(len(set(ids)) == len(ids), "浏览器、正式流和资格查询必须使用各自的身份。")
    return {
        "kind": "laslog-registration-plan-v1",
        "issuer": issuer,
        "publicOrigin": origin,
        "browser": {
            "clientId": client, "clientName": client_name, "clientType": "FIRST_PARTY",
            "redirectUris": [origin + "/login/oauth2/code/las-sso"],
            "postLogoutRedirectUris": [origin + "/logged-out"],
            "backchannelLogoutUri": origin + "/internal/oidc/backchannel-logout",
            "scopes": SCOPES,
            "resourceAudiences": sorted(audiences),
        },
        "c2": {"machineId": machine, "recipient": client, "max_session_absolute_days": days},
        "sessionIdleSeconds": idle,
        "serviceAccessClientId": access,
    }


def unique_mapping(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "JSON 含重复字段。")
        result[key] = value
    return result


def load_json(path):
    regular(path)
    with path.open("rb") as stream:
        content = stream.read(256 * 1024 + 1)
    require(len(content) <= 256 * 1024, "JSON 输入超出离线助手允许大小。")
    result = json.loads(content, object_pairs_hook=unique_mapping)
    require(isinstance(result, dict), "JSON 输入必须是对象。")
    return result


def plan_input(path):
    plan = load_json(path)
    browser, c2 = plan["browser"], plan["c2"]
    checked = deployment_plan(plan["issuer"], plan["publicOrigin"], browser["clientId"], browser["clientName"],
                              c2["machineId"], browser["resourceAudiences"], plan["sessionIdleSeconds"],
                              c2["max_session_absolute_days"], plan["serviceAccessClientId"])
    require(plan == checked, "登记计划和计算的精确注册字段不一致；重新生成计划。")
    return checked


def output_path(path):
    parent = path.parent.resolve(strict=True)
    outside_release_tree(parent)
    protected_dir(parent)
    return parent / path.name


def create_json(path, obj):
    create_file(path, (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def machine_properties(plan, secret):
    machine = plan["c2"]["machineId"]
    prefix = f"las.sso.c2-stream.machines.{machine}"
    return {prefix + ".recipient": plan["c2"]["recipient"],
            prefix + ".secret-sha256": hashlib.sha256(secret.encode("ascii")).hexdigest()}


def create_machine_config(plan, path):
    target = output_path(path)
    target.mkdir(mode=0o700)
    try:
        protected_dir(target)
        secret = secrets.token_hex(32)
        create_file(target / "machine-secret", secret.encode("ascii"))
        properties = machine_properties(plan, secret)
        create_file(target / "machine.properties", "".join(f"{k}={v}\n" for k, v in properties.items()).encode("ascii"))
    except BaseException:
        shutil.rmtree(target)
        raise
    print("C2 机器材料已生成；需要 OP 审查并登记，尚未启用。")


def matches_readback(actual, expected):
    for key, desired in expected.items():
        found = actual.get(key)
        if isinstance(desired, list):
            if not isinstance(found, list) or any(not isinstance(item, str) for item in found) or sorted(found) != sorted(desired):
                return False
        elif found != desired:
            return False
    return True


def browser_view(args, plan):
    browser = load_json(args.browser_view)
    require(matches_readback(browser, plan["browser"]) and browser.get("status") == "ACTIVE"
            and type(browser.get("configVersion")) is int and browser["configVersion"] >= 1,
            "浏览器实际登记的类型、状态、URL、scope、audience 或 configVersion 与计划不符。")
    internal_id = browser["id"]
    require(matches(r"[^\s\x00-\x1f\x7f]+", internal_id), "需要浏览器 OP 实际内部登记 ID。")
    return internal_id


def c2_evidence(args, plan, internal_id):
    enrollment = load_json(args.c2_enrollment)
    c2 = plan["c2"]
    require(enrollment == {"recipient": c2["recipient"], "registered_client_id": internal_id,
                           "max_session_absolute_days": c2["max_session_absolute_days"]}
            and type(enrollment["max_session_absolute_days"]) is int, "OP 的 C2 登记、内部 ID 或会话覆盖与计划不符。")
    head = load_json(args.c2_head)
    oldest, through = head["oldest"], head["through"]
    require(matches(r"[A-Za-z0-9._~-]{1,64}", args.epoch) and
            (head.get("issuer"), head.get("recipient"), head.get("epoch")) == (plan["issuer"], c2["recipient"], args.epoch)
            and type(oldest) is int and type(through) is int and 0 <= through < 2**63 and 1 <= oldest <= through + 1,
            "HEAD 未绑定到独立核验的 issuer/recipient/epoch，或流边界无效。")
    machine = read_secret(args.machine_secret_file)
    require(matches(r"[!-~]{32,512}", machine), "同步凭据须为 32–512 个非空白可见 ASCII 字符。")
    protected(args.machine_properties)
    verified_properties = assignments(args.machine_properties.read_text(encoding="utf-8"))
    expected = machine_properties(plan, machine)
    require(verified_properties == expected, "机器 secret 与 OP 实际机器配置导出的摘要或 recipient 不匹配。")
    return machine


def handoff(args, plan):
    internal_id = browser_view(args, plan)
    machine = c2_evidence(args, plan, internal_id)
    discovery = load_json(args.discovery)
    issuer = plan["issuer"]
    require(discovery.get("issuer") == issuer and discovery.get("backchannel_logout_supported") is True
            and discovery.get("backchannel_logout_session_supported") is True,
            "OP discovery 的 issuer 或 back-channel 能力与公开 RC3 不符。")
    endpoints = {}
    for suffix, name, path in ENDPOINTS:
        require(discovery.get(name) == issuer + path, "OP discovery 端点与公开 RC3 的精确地址不符。")
        endpoints[suffix] = discovery[name]
    browser = read_secret(args.browser_secret_file)
    require(matches(r"[!-~]{1,4096}", browser) and browser != machine, "浏览器 secret 无效或与机器 secret 复用。")
    output = {
        "PUBLIC_ORIGIN": plan["publicOrigin"], "ISSUER": issuer,
        "CLIENT_ID": plan["browser"]["clientId"], "CLIENT_SECRET": browser,
        **endpoints,
        "SCOPES": ",".join(SCOPES), "SESSION_IDLE_TIMEOUT": f"PT{plan['sessionIdleSeconds']}S",
        "SESSION_ABSOLUTE_TIMEOUT": f"P{plan['c2']['max_session_absolute_days']}D",
        "REVOCATION_SYNC_CLIENT_ID": plan["c2"]["machineId"], "REVOCATION_SYNC_CLIENT_SECRET": machine,
        "REVOCATION_SYNC_SECURITY_EPOCH": args.epoch,
    }
    access_id = plan["serviceAccessClientId"]
    if access_id:
        require(args.access_client_view and args.access_secret_file, "已计划资格查询；需要独立的实际 FIRST_PARTY 登记和 secret。")
        access_view = load_json(args.access_client_view)
        require(matches_readback(access_view, {"clientId": access_id, "clientType": "FIRST_PARTY", "status": "ACTIVE"}),
                "资格查询实际登记不是预定的独立 ACTIVE FIRST_PARTY client。")
        access = read_secret(args.access_secret_file)
        require(matches(r"[!-~]{1,512}", access) and access not in {browser, machine}, "资格查询 secret 无效或被复用。")
        output.update(ACCESS_ENABLED="true", ACCESS_QUERY_BASE_URI=issuer, ACCESS_CLIENT_ID=access_id, ACCESS_CLIENT_SECRET=access)
    else:
        require(not args.access_client_view and not args.access_secret_file, "未批准资格查询，不得提供资格查询秘密。")
    require(all('${' not in value and '#{' not in value for value in output.values()),
            "交接值包含配置插值语法，不能交给站点。")
    create_json(output_path(args.output), {f"LASLOG_SSO_{name}": value for name, value in output.items()})
    print("已将所提供证据组装为 LASLOG 私有交接文件。离线检查不证明 OP 真实性、访问或游标状态。")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan", help="不登记，只生成可复现的非秘密登记计划")
    for name in ("issuer", "public-origin", "browser-client-id", "browser-client-name", "machine-id"):
        plan.add_argument(f"--{name}", required=True)
    plan.add_argument("--audience", action="append", required=True)
    plan.add_argument("--idle-seconds", type=int, default=14 * 86400)
    plan.add_argument("--absolute-days", type=int, default=30)
    plan.add_argument("--access-client-id", help="仅已批准独立 FIRST_PARTY 资格查询时指定")
    machine = sub.add_parser("machine-config", help="生成专用机器 secret 和 OP 配置片段，不安装")
    export = sub.add_parser("handoff", help="只在真实登记后从本地证据生成最小 LASLOG 私有 JSON")
    for parser in (plan, machine, export):
        parser.add_argument("--output", type=Path, required=True)
    for parser in (machine, export):
        parser.add_argument("--plan", type=Path, required=True)
    for name in ("discovery", "browser-view", "browser-secret-file", "c2-enrollment", "c2-head",
                 "machine-properties", "machine-secret-file"):
        export.add_argument(f"--{name}", type=Path, required=True)
    export.add_argument("--epoch", required=True, help="由 OP 负责人独立核验的当前 epoch；不是秘密")
    export.add_argument("--access-client-view", type=Path)
    export.add_argument("--access-secret-file", type=Path)
    args = cli.parse_args()
    try:
        private_host()
        if args.command == "plan":
            plan = deployment_plan(args.issuer, args.public_origin, args.browser_client_id, args.browser_client_name,
                                   args.machine_id, args.audience, args.idle_seconds, args.absolute_days, args.access_client_id)
            create_json(output_path(args.output), plan)
            print("已写入可复现登记计划；该文件不是 OP 登记结果。")
        elif args.command == "machine-config":
            create_machine_config(plan_input(args.plan), args.output)
        else:
            handoff(args, plan_input(args.plan))
    except Invalid as error:
        cli.exit(1, f"失败：{error}\n")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        cli.exit(1, "失败：无法读取、解析或创建交接材料；请私下核对格式、路径与权限。\n")


if __name__ == "__main__":
    main()
