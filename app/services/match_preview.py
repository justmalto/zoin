"""Short-lived, owner-bound proofs for already validated saved-resume previews."""
import base64
import hashlib
import hmac
import json
from cryptography.fernet import Fernet, InvalidToken
from core.config import get_settings
from services.groq_client import AIError

TTL = 3600

def cipher():
    secret=get_settings().mail_encryption_key.get_secret_value()
    if not secret:raise AIError('Saving generated previews is unavailable on this server.',503)
    # Domain separation: preview tokens cannot be used as saved-mail credentials.
    key=hmac.new(secret.encode(),b'zoin:match-preview:v1',hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(key))

def issue(owner,resume,jd,analysis):
    return cipher().encrypt(json.dumps({'owner':owner,'resume_id':str(resume['id']),
        'hash':resume['content_hash'],'jd_hash':hashlib.sha256(jd.encode()).hexdigest(),
        'analysis':analysis},separators=(',',':')).encode()).decode()

def verify(token,owner,resume_id,jd):
    try:
        value=json.loads(cipher().decrypt(token.encode(),ttl=TTL))
        if value['owner']!=owner or value['resume_id']!=str(resume_id) or value['jd_hash']!=hashlib.sha256(jd.encode()).hexdigest():raise ValueError()
        return value
    except (InvalidToken,ValueError,KeyError,TypeError):
        raise AIError('The generated match expired or its inputs changed. Generate again before saving, or save without the preview.',409) from None
