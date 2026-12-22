import hashlib
import http.client
import json
import uuid
from pathlib import Path

from net import ApiSession, HttpTransport, _ssl_context

HOST = 'www.aiwenyun.cn'
VERSION = '5.74.1065'


def post_once(path, payload, headers):
    conn = http.client.HTTPSConnection(HOST, timeout=20, context=_ssl_context())
    try:
        conn.request('POST', '/' + path.lstrip('/'), json.dumps(payload).encode(), headers)
        response = conn.getresponse()
        return HttpTransport._parse_response(response.status, response.read(), dict(response.getheaders()), path)
    finally:
        conn.close()


class GradingSession(ApiSession):
    def headers(self):
        headers = super().headers()
        if self.version == VERSION:
            headers.update(device='android')
            headers['plaso-requestid'] = uuid.uuid4().hex
        return headers

    def post(self, path, payload, *args, **kwargs):
        if path.endswith(('/pigai', '/zaipigai', '/pigai/start', '/pigai/stop')):
            return post_once(path, payload, self.headers())
        return super().post(path, payload, *args, **kwargs)


def mobile_login(root: Path, body):
    if body.get('coexist') is not True:
        raise ValueError('请先确认机构允许移动端与电脑同时在线')
    name = str(body.get('name') or '').strip()
    password = body.get('password')
    if not name or not isinstance(password, str) or not password:
        raise ValueError('请输入教师账号和密码')
    device = root / 'mobile_device'
    if not device.exists():
        device.write_text(uuid.uuid4().hex)
    payload = dict(name=name, rawName=name, loginName=name, role=0,
                   passwd=hashlib.md5(password.encode()).hexdigest(),
                   deviceName='爱问云批改工作台', deviceId=device.read_text().strip(),
                   osInfo='Windows', systemInfo='Windows', clientVersion=VERSION, version=VERSION)
    try:
        user = post_once('custom/usr/doLogin', payload,
                         GradingSession('https://' + HOST, 'previewToken', version=VERSION).headers()).get('obj') or {}
    except Exception:
        raise ValueError('移动登录失败，请核对账号、网络或机构验证要求。未尝试电脑登录。') from None
    token = user.get('access_token') or user.get('token')
    if not token or token == 'null' or str(user.get('mytype', 0)) != '0':
        raise ValueError('未获得教师会话，请检查账号或机构限制')
    org = (user.get('myOrg') or {}).get('id', '')
    key = hashlib.sha256(f"{name}:{org}".encode()).hexdigest()
    return dict(token=token, key=key, label=name[:1] + '***' + name[-2:])


def vault(path, data=None):
    import win32crypt
    if data is None:
        return json.loads(win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1])
    encrypted = win32crypt.CryptProtectData(json.dumps(data).encode(), '作业工作台', None, None, None, 1)
    tmp = path.with_suffix('.new')
    tmp.write_bytes(encrypted)
    tmp.replace(path)
