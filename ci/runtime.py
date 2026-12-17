"""Disposable, offline Linux runner only. No external accounts, server directories or shared databases."""
import base64
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import ssl
import subprocess
import time
from urllib.error import URLError
from urllib.request import Request, urlopen
import uuid

from releases import LOCK, LIMBO, VELOCITY, digest, require

OP = 'https://identity.ci.invalid'
RP = 'https://community.ci.invalid'
BUSINESS = 'laslog_ci_business'
IDENTITY = 'issuer_ci'


def isolated():
    require(set(os.listdir('/sys/class/net')) == {'lo'} and os.geteuid() != 0
            and socket.gethostbyname('identity.ci.invalid') == '127.0.0.2'
            and socket.gethostbyname('community.ci.invalid') == '127.0.0.1',
            'Requires an isolated network namespace and dedicated loopback hosts')


def sql(pg, db, query):
    require(pg['PGHOST'] == '127.0.0.1' and pg['PGUSER'] == 'las_ci_admin', 'Unexpected database fixture')
    return subprocess.run(['psql', '-XAtq', '-v', 'ON_ERROR_STOP=1', '-d', db], text=True, env=pg,
                          input=query, capture_output=True, timeout=10, check=True).stdout.strip()


def until(label, process, probe, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        require(process.poll() is None, f'{label}: process exited')
        if probe():
            print('Verified:', label, flush=True)
            return
        time.sleep(.4)
    raise RuntimeError(f'Timed out: {label}')


@contextmanager
def child(command, work, **extra):
    with subprocess.Popen(command, cwd=work, env={**os.environ, **extra}, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            yield process
        finally:
            process.terminate()
            try:
                process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                process.kill()


def trust(work):
    return ['-Djavax.net.ssl.trustStore=' + str(work / 'truststore.jks'), '-Djavax.net.ssl.trustStoreType=JKS']


@contextmanager
def issuer(work, sso, pg):
    """Only the owner-enabled CI workflow may launch the exact published issuer in isolation."""
    isolated()
    require(os.environ.get('LAS_CI_FEDERATION') == 'approved', 'Identity owner opt-in required')
    version = LOCK['sso']['version']
    jar = sso / f'package/{version}/application/las-sso-server-{version}.jar'
    sql(pg, 'postgres', f'CREATE DATABASE {IDENTITY};')
    password = secrets.token_hex(24)
    subprocess.run(['openssl', 'pkcs12', '-export', '-in', 'tls.crt', '-inkey', 'tls.key', '-out', 'tls.p12',
                    '-passout', 'stdin'], input=password + '\n', text=True, cwd=work, check=True)
    registration = sso / 'registration'
    plan = json.loads((registration / 'registration-plan.json').read_bytes())['c2']
    secret = (registration / 'c2-machine/machine-secret').read_text().strip()
    machine = {'recipient': plan['recipient'], 'secret-sha256': hashlib.sha256(secret.encode()).hexdigest()}
    config = {'server.address': '127.0.0.2', 'server.port': 443, 'server.ssl.enabled': True,
              'server.ssl.key-store': (work / 'tls.p12').as_uri(), 'server.ssl.key-store-type': 'PKCS12',
              'server.ssl.key-store-password': password, 'server.forward-headers-strategy': 'none',
              'spring.profiles.active': 'local', 'las.sso.issuer': OP, 'las.sso.signing-key.key-id': 'ci-runtime',
              'spring.datasource.url': f"jdbc:postgresql://127.0.0.1:{pg['PGPORT']}/{IDENTITY}",
              'spring.datasource.username': pg['PGUSER'], 'spring.datasource.password': pg['PGPASSWORD'],
              'las.sso.c2-stream.machines': {plan['machineId']: machine}}
    context = ssl.create_default_context(cafile=work / 'tls.crt')

    def discovery():
        try:
            with urlopen(OP + '/.well-known/openid-configuration', context=context, timeout=2) as response:
                data = json.load(response)
        except URLError:
            return False
        return data['issuer'] == OP and data['authorization_endpoint'] == OP + '/oauth2/authorize'

    with child(['java', '-Xmx512m', *trust(work), '-jar', jar], work, SPRING_APPLICATION_JSON=json.dumps(config)) as op:
        until('published identity discovery', op, discovery, 90)
        epoch = sql(pg, IDENTITY, 'SELECT security_epoch FROM system_security_state WHERE id=1;')
        require(str(uuid.UUID(epoch)) == epoch, 'Expected a fresh security epoch')
        yield epoch
        require(op.poll() is None, 'Identity process stopped unexpectedly')


def register(sso, pg):
    # This is the published issuer's isolated local profile. Only its preconfigured client *settings*
    # are copied. Neither the user's database nor a real operator registration is ever used.
    handoff = json.loads((sso / 'registration/laslog-sso.json').read_bytes())
    subject, password = str(uuid.uuid4()), secrets.token_hex(24)
    browser = handoff['LASLOG_SSO_CLIENT_ID']
    plan = json.loads((sso / 'registration/registration-plan.json').read_bytes())
    days = plan['c2']['max_session_absolute_days']
    require(plan['c2']['recipient'] == browser and type(days) is int and 1 <= days <= 90,
            'Unexpected isolated client registration')
    statements = [f"""CREATE EXTENSION pgcrypto; BEGIN;
        INSERT INTO users(id, display_name, created_at, updated_at) VALUES('{subject}','Delivery CI',now(),now());
        INSERT INTO usernames(id,user_id,username,valid_from,changed_by_user_id,change_reason)
          VALUES(gen_random_uuid(),'{subject}','DeliveryUser',now(),'{subject}','CI');
        INSERT INTO password_credentials(user_id,password_hash,password_changed_at)
          VALUES('{subject}','{{bcrypt}}'||crypt('{password}',gen_salt('bf',6)),now());"""]
    for prefix, redirect in [('', RP + '/login/oauth2/code/las-sso'), ('ACCESS_', OP + '/unused')]:
        client = handoff[f'LASLOG_SSO_{prefix}CLIENT_ID']
        secret = handoff[f'LASLOG_SSO_{prefix}CLIENT_SECRET'].replace("'", "''")
        statements.append(f"""INSERT INTO oauth2_registered_client
            (id,client_id,client_secret,client_name,client_authentication_methods,authorization_grant_types,
             redirect_uris,post_logout_redirect_uris,scopes,client_settings,token_settings)
            SELECT '{client}','{client}','{{bcrypt}}'||crypt('{secret}',gen_salt('bf',6)), 'Disposable integration',
             client_authentication_methods,authorization_grant_types,'{redirect}','{RP}/logged-out',scopes,
             client_settings,token_settings FROM oauth2_registered_client WHERE client_id='laslog-bff';
            INSERT INTO registered_client_metadata
             (registered_client_id,client_type,resource_audiences,require_pkce,updated_at)
            VALUES('{client}','FIRST_PARTY',ARRAY['{RP}'],true,now());""")
    statements.append(f"""INSERT INTO registered_client_backchannel_logout_uris
        (registered_client_id,uri,session_required)
        VALUES('{browser}','{RP}/internal/oidc/backchannel-logout',true);
        INSERT INTO c2_recipients(recipient,registered_client_id,max_session_absolute_days)
        VALUES('{browser}','{browser}',{days}); COMMIT;""")
    sql(pg, IDENTITY, '\n'.join(statements))
    print('Prepared isolated issuer registration and disposable account', flush=True)
    return subject, password, browser


def federation(work, account, pg, nginx):
    from selenium.webdriver import Chrome, ChromeOptions
    from selenium.webdriver.chrome.service import Service
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait

    subject, password, recipient = account
    # There is no public durable-ACK readback. HEAD only reports the issuer's event tail.
    until('initial revocation reconciliation', nginx, lambda: sql(pg, BUSINESS,
          'SELECT count(*) FROM laslog.formal_streams WHERE caught_up AND fence IS NULL AND acknowledged_through=0;') == '1')
    public_key = subprocess.check_output(['openssl', 'x509', '-in', work / 'tls.crt', '-pubkey', '-noout'])
    der = subprocess.check_output(['openssl', 'pkey', '-pubin', '-outform', 'DER'], input=public_key)
    spki = base64.b64encode(hashlib.sha256(der).digest()).decode()
    options = ChromeOptions()
    for flag in ('--headless', '--no-sandbox', '--no-proxy-server', '--ignore-certificate-errors-spki-list=' + spki):
        options.add_argument(flag)

    def browser():
        return Chrome(options=options, service=Service('/usr/bin/chromedriver'))

    def login(driver):
        driver.implicitly_wait(12)
        driver.get(RP + '/me/profile')
        driver.find_element(By.CSS_SELECTOR, 'a[href^="/api/auth/login?"]').click()
        WebDriverWait(driver, 15).until(lambda d: d.current_url.split('?')[0] == OP + '/login')
        driver.find_element(By.NAME, 'username').send_keys('DeliveryUser')
        driver.find_element(By.NAME, 'password').send_keys(password)
        driver.find_element(By.CSS_SELECTOR, 'form:has(input[name=password]) button[type=submit]').click()
        WebDriverWait(driver, 20).until(lambda d: d.current_url == RP + '/me/profile')
        cookie = driver.get_cookie('__Host-laslog_session')
        require(cookie and cookie['httpOnly'] and cookie['secure'] and cookie['path'] == '/', 'Session cookie failed')
        require(authenticated(driver), 'Browser login mismatch')
        print('Verified: OIDC login and authenticated LASLOG session', flush=True)
        return cookie['value']

    def authenticated(driver):
        return driver.execute_script('''return fetch('/api/auth/session').then(async r => {
          if (r.status === 401) return false;
          if (r.status !== 200) throw new Error('Session service unavailable');
          const data = await r.json();
          if (data.authenticated === false) return false;
          if (data.authenticated !== true || data.user.sub !== arguments[0]) throw new Error('Wrong identity');
          return true;
        })''', subject)

    with browser() as first, browser() as other:
        first_session = login(first)
        require(login(other) != first_session and authenticated(first), 'Expected two independent live sessions')
        other.get(OP + '/api/v1/me/sessions')
        status = other.execute_script('''return (async () => {
          const devices = await (await fetch('/api/v1/me/sessions')).json();
          const targets = devices.filter(value => !value.current);
          if (devices.length !== 2 || targets.length !== 1) return 0;
          const csrf = await (await fetch('/api/v1/csrf')).json();
          return (await fetch('/api/v1/me/sessions/' + targets[0].sid,
            {method:'DELETE', headers:{[csrf.headerName]:csrf.token}})).status;
        })()''')
        require(status == 204, 'Device revocation failed')
        until('durable revocation acknowledgment', nginx, lambda: sql(pg, BUSINESS,
              'SELECT count(*) FROM laslog.formal_streams WHERE caught_up AND fence IS NULL AND acknowledged_through>=1;') == '1'
              and sql(pg, IDENTITY, f"""SELECT count(*) FROM c2_stream_heads WHERE recipient='{recipient}'
                  AND applied_through=through AND through>=1;""") == '1')
        other.get(RP + '/me/profile')
        require(not authenticated(first) and authenticated(other), 'Revocation must affect only the intended session')
        result = other.execute_script('''return (async () => {
          const csrf = await (await fetch('/api/auth/csrf')).json();
          const r = await fetch('/api/auth/logout', {method:'POST', headers:{[csrf.headerName]:csrf.token}});
          return r.redirected && new URL(r.url).pathname === '/signed-out';
        })()''')
        require(result and not authenticated(other), 'Local logout failed')
    return dict(chromium=True, oidc=True, independentSessions=True, revocationAck=True, logout=True)


def gateway(inputs, work, website, plugin, pg):
    config = json.loads((website / 'minecraft.yml').read_bytes())['laslog']['gateway']
    key_id = config['active-digest-key-id']
    gateway_id = uuid.uuid4()
    token = f'{gateway_id}.{secrets.token_urlsafe(32)}'
    key = base64.b64decode(config['digest-keys'][key_id])
    mac = hmac.digest(key, b'LASLOG gateway service credential v1\x00' + token.encode(), 'sha256').hex()
    sql(pg, BUSINESS, f"""INSERT INTO laslog.gateway_service_principals
         (gateway_id,name,state,revision,credential_generation,digest_key_id,credential_digest,created_at,updated_at)
         VALUES ('{gateway_id}','Delivery fixture','ACTIVE',0,1,'{key_id}','{mac}',now(),now());""")
    plugins = plugin / 'plugins'
    for path, role in [(inputs / LIMBO, 'limbo'), (inputs / VELOCITY, 'velocity')]:
        require(digest(path) == LOCK['runtime'][role + '_sha256'], 'Wrong proxy runtime')
    shutil.copyfile(inputs / LIMBO, plugins / LIMBO)
    (plugins / 'limboapi').mkdir()
    (plugins / 'limboapi/config.yml').write_text("main:\n  check-for-updates: false\n  prepare-min-version: '1_18_2'\n"
                                               "  prepare-max-version: '1_18_2'\n  pre-limbo-profile-request-plugins: [lasvcplugin]\n")
    (plugin / 'forwarding.secret').write_text(secrets.token_hex(32))
    (plugin / 'velocity.toml').write_text('''config-version = "2.8"
bind = "127.0.0.1:29580"
online-mode = true
force-key-authentication = false
player-info-forwarding-mode = "MODERN"
forwarding-secret-file = "forwarding.secret"
enable-player-address-logging = false
[servers]
game = "127.0.0.1:29581"
try = ["game"]
[forced-hosts]
[advanced]
haproxy-protocol = false
''')
    context = ssl.create_default_context(cafile=work / 'tls.crt')
    request = Request(RP + '/api/v1/gateway/endpoints')
    request.add_unredirected_header('Authorization', 'Bearer ' + token)

    def discovered():
        with urlopen(request, context=context, timeout=4) as response:
            endpoints = json.load(response)['data']['endpoints']
        return any(row['present'] and row['serverName'] == 'game' and row['port'] == 29581
                   and row['address'] == '127.0.0.1' for row in endpoints)

    java = Path(os.environ['JAVA25_HOME']) / 'bin/java'
    with child([java, '-Xmx512m', *trust(work), '-jar', inputs / VELOCITY], plugin, LASLOG_GATEWAY_CREDENTIAL=token) as proxy:
        until('Velocity -> HTTPS -> LASLOG endpoint discovery', proxy, discovered)


def exercise(inputs, work, website, account, plugin, pg, app_port):
    isolated()
    site = (website / 'nginx.conf').read_text().replace('listen 443 ssl;', 'listen 127.0.0.1:443 ssl;')
    site = site.replace('127.0.0.1:8090', f'127.0.0.1:{app_port}')
    conf = work / 'edge.conf'
    conf.write_text(f'''pid {work}/edge.pid;
error_log /dev/null crit;
events {{}}
http {{
  include /etc/nginx/mime.types;
  access_log off;
  client_body_temp_path {work}/body;
  proxy_temp_path {work}/proxy;
  fastcgi_temp_path {work}/fastcgi;
  uwsgi_temp_path {work}/uwsgi;
  scgi_temp_path {work}/scgi;
  {site}
}}
''')
    with child(['nginx', '-e', 'stderr', '-p', work, '-c', conf, '-g', 'daemon off;'], work) as nginx:
        context = ssl.create_default_context(cafile=work / 'tls.crt')

        def frontend():
            try:
                with urlopen(RP + '/', context=context, timeout=3) as response:
                    return response.status == 200 and 'text/html' in response.headers['Content-Type']
            except URLError:
                return False

        until('installed HTTPS site', nginx, frontend, 10)
        gateway(inputs, work, website, plugin, pg)
        result = dict(https=True, gatewayDiscovery=True)
        if account:
            result.update(federation(work, account, pg, nginx))
        return result
