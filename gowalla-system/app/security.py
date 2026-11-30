import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from fastapi import Depends,HTTPException
from fastapi.security import HTTPAuthorizationCredentials,HTTPBearer

bearer=HTTPBearer(auto_error=False)
def encode(data:bytes):return base64.urlsafe_b64encode(data).rstrip(b'=').decode()
def decode(data:str):return base64.urlsafe_b64decode(data+'='*(-len(data)%4))
def login(username,password):
    role={'admin':'admin','viewer':'viewer'}.get(username)
    expected=os.getenv('API_ADMIN_PASSWORD' if role=='admin' else 'API_VIEWER_PASSWORD','')
    if not role or not expected or not hmac.compare_digest(password.encode(),expected.encode()):
        raise HTTPException(401,'用户名或密码错误')
    payload=encode(json.dumps({'sub':username,'role':role,'exp':int(time.time())+3600,'nonce':secrets.token_hex(8)}).encode())
    signature=encode(hmac.new(os.environ['TOKEN_SECRET'].encode(),payload.encode(),hashlib.sha256).digest())
    return {'access_token':payload+'.'+signature,'token_type':'bearer','role':role,'expires_in':3600}
def current(credentials:HTTPAuthorizationCredentials=Depends(bearer)):
    try:
        payload,signature=credentials.credentials.split('.')
        expected=encode(hmac.new(os.environ['TOKEN_SECRET'].encode(),payload.encode(),hashlib.sha256).digest())
        if not hmac.compare_digest(signature,expected):raise ValueError()
        data=json.loads(decode(payload))
        if data['exp']<=time.time() or data['role'] not in ['admin','viewer']:raise ValueError()
        return data
    except (AttributeError,ValueError,KeyError,TypeError):raise HTTPException(401,'登录已失效')
def admin(user=Depends(current)):
    if user['role']!='admin':raise HTTPException(403,'需要管理权限')
    return user
