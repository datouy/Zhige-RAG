"""OIDC and SAML federation with strict transaction and signature checks.

This module deliberately keeps identity-provider configuration in deployment
environment variables.  It does not trust arbitrary metadata supplied by an
HTTP caller and stores only a hash of the browser state value.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlencode, urlparse

import httpx
import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from fastapi import HTTPException
from lxml import etree
from sqlalchemy.orm import Session

from src.db.models import (
    DirectoryGroup,
    DirectoryGroupMember,
    SSOIdentity,
    SSOTransaction,
    User,
)
from src.team_auth import hash_password, normalize_role
from src.utils import get_logger

logger = get_logger("sso")

TRANSACTION_SECONDS = max(60, int(os.getenv("ZHIGE_SSO_TRANSACTION_SECONDS", "600")))
HTTP_TIMEOUT = max(2.0, min(30.0, float(os.getenv("ZHIGE_SSO_HTTP_TIMEOUT", "10"))))
AUTHORITY_RE = re.compile(r"^[^\s\x00-\x1f\x7f]{3,255}$")
XMLDSIG = "http://www.w3.org/2000/09/xmldsig#"
SAML_ASSERTION = "urn:oasis:names:tc:SAML:2.0:assertion"
SAML_PROTOCOL = "urn:oasis:names:tc:SAML:2.0:protocol"


class SSOError(HTTPException):
    def __init__(self, detail: str, status_code: int = 400) -> None:
        super().__init__(status_code=status_code, detail=detail)


@dataclass(frozen=True)
class FederatedPrincipal:
    provider: str
    subject: str
    email: str
    username: str
    display_name: str
    groups: Tuple[str, ...]


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _bool_env(name: str, default: bool = False) -> bool:
    return _env(name, "1" if default else "0").lower() in {"1", "true", "yes", "on"}


def _split_env(name: str) -> Tuple[str, ...]:
    return tuple(item.strip() for item in _env(name).split(",") if item.strip())


def safe_relay(value: Optional[str]) -> str:
    relay = str(value or "/").strip()
    if not relay.startswith("/") or relay.startswith("//") or "\\" in relay:
        return "/"
    parsed = urlparse(relay)
    if parsed.scheme or parsed.netloc or any(ord(ch) < 0x20 for ch in relay):
        return "/"
    return relay[:512]


def provider_catalog() -> List[Dict[str, Any]]:
    result = []
    oidc = _bool_env("ZHIGE_OIDC_ENABLED") and bool(_env("ZHIGE_OIDC_ISSUER"))
    saml = _bool_env("ZHIGE_SAML_ENABLED") and bool(_env("ZHIGE_SAML_IDP_SSO_URL"))
    if oidc:
        result.append({"id": "oidc", "name": _env("ZHIGE_OIDC_LABEL", "企业 OIDC"), "protocol": "OIDC"})
    if saml:
        result.append({"id": "saml", "name": _env("ZHIGE_SAML_LABEL", "企业 SAML"), "protocol": "SAML 2.0"})
    return result


def _transaction(db: Session, provider: str, *, relay: str, nonce: str, verifier: str = "") -> tuple[str, SSOTransaction]:
    state = secrets.token_urlsafe(32)
    row = SSOTransaction(
        provider=provider,
        state_hash=hashlib.sha256(state.encode()).hexdigest(),
        nonce=nonce[:255],
        code_verifier=verifier[:255] or None,
        relay=safe_relay(relay),
        expires_at=datetime.utcnow() + timedelta(seconds=TRANSACTION_SECONDS),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return state, row


def consume_transaction(db: Session, provider: str, state: str) -> SSOTransaction:
    digest = hashlib.sha256(str(state or "").encode()).hexdigest()
    now = datetime.utcnow()
    claimed = (
        db.query(SSOTransaction)
        .filter(
            SSOTransaction.provider == provider,
            SSOTransaction.state_hash == digest,
            SSOTransaction.used_at.is_(None),
            SSOTransaction.expires_at > now,
        )
        .update({SSOTransaction.used_at: now}, synchronize_session=False)
    )
    # Claim the row with one conditional UPDATE. A read-then-write check can let
    # two concurrent callbacks both observe used_at=NULL; the database rowcount
    # makes the login transaction single-use across workers and replicas.
    if claimed != 1:
        db.rollback()
        raise SSOError("登录事务无效、已过期或已使用")
    db.commit()
    row = (
        db.query(SSOTransaction)
        .filter(
            SSOTransaction.provider == provider,
            SSOTransaction.state_hash == digest,
            SSOTransaction.used_at.is_not(None),
        )
        .one_or_none()
    )
    if row is None:
        raise SSOError("登录事务已被消费")
    return row


def _require_provider(value: str) -> str:
    provider = (value or "").strip().lower()
    if provider not in {"oidc", "saml"}:
        raise SSOError("不支持的 SSO 协议")
    return provider


OIDC_DISCOVERY_CACHE: Dict[str, Dict[str, Any]] = {}


def oidc_discovery() -> Dict[str, Any]:
    issuer = _env("ZHIGE_OIDC_ISSUER").rstrip("/")
    if not _bool_env("ZHIGE_OIDC_ENABLED") or not issuer:
        raise SSOError("OIDC 未启用或未配置 issuer", 404)
    if issuer in OIDC_DISCOVERY_CACHE:
        return OIDC_DISCOVERY_CACHE[issuer]
    url = issuer + "/.well-known/openid-configuration"
    try:
        response = httpx.get(url, timeout=HTTP_TIMEOUT, follow_redirects=False)
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning("OIDC discovery 失败: %s", exc)
        raise SSOError("无法读取 OIDC discovery 文档", 503) from exc
    if data.get("issuer", "").rstrip("/") != issuer:
        raise SSOError("OIDC discovery issuer 与配置不一致", 502)
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        parsed = urlparse(str(data.get(key) or ""))
        if parsed.scheme != "https" or not parsed.netloc:
            raise SSOError(f"OIDC {key} 必须是 HTTPS URL", 502)
    OIDC_DISCOVERY_CACHE[issuer] = data
    return data


def oidc_begin(db: Session, relay: str) -> str:
    discovery = oidc_discovery()
    client_id = _env("ZHIGE_OIDC_CLIENT_ID")
    redirect_uri = _env("ZHIGE_OIDC_REDIRECT_URI")
    if not client_id or not redirect_uri:
        raise SSOError("OIDC 缺少 client id 或 redirect uri", 503)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    nonce = secrets.token_urlsafe(32)
    state, row = _transaction(db, "oidc", relay=relay, nonce=nonce, verifier=verifier)
    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": _env("ZHIGE_OIDC_SCOPES", "openid profile email"),
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return str(discovery["authorization_endpoint"]) + "?" + urlencode(params)


def _jwt_groups(claims: Dict[str, Any]) -> Tuple[str, ...]:
    claim = _env("ZHIGE_OIDC_GROUPS_CLAIM", "groups")
    raw = claims.get(claim) or claims.get("roles") or []
    if isinstance(raw, str):
        raw = [item for item in re.split(r"[,; ]+", raw) if item]
    groups = []
    for item in raw if isinstance(raw, list) else []:
        value = str(item).strip()
        if value and len(value) <= 255 and value not in groups:
            groups.append(value)
    return tuple(groups[:200])


def verify_oidc_id_token(token: str, discovery: Dict[str, Any], nonce: str) -> Dict[str, Any]:
    try:
        signing_key = jwt.PyJWKClient(discovery["jwks_uri"], timeout=HTTP_TIMEOUT).get_signing_key_from_jwt(token)
        allowed = _split_env("ZHIGE_OIDC_ALGORITHMS") or ("RS256", "ES256")
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=list(allowed),
            audience=_env("ZHIGE_OIDC_CLIENT_ID"),
            issuer=_env("ZHIGE_OIDC_ISSUER").rstrip("/"),
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise SSOError("OIDC ID Token 签名或声明校验失败", 401) from exc
    except Exception as exc:  # noqa: BLE001
        raise SSOError("无法读取 OIDC 签名密钥", 503) from exc
    if not secrets.compare_digest(str(claims.get("nonce") or ""), nonce):
        raise SSOError("OIDC nonce 不匹配", 401)
    aud = claims.get("aud")
    if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != _env("ZHIGE_OIDC_CLIENT_ID"):
        raise SSOError("OIDC 多受众 azp 校验失败", 401)
    return claims


def oidc_complete(db: Session, code: str, state: str) -> tuple[User, str]:
    row = consume_transaction(db, "oidc", state)
    discovery = oidc_discovery()
    client_id = _env("ZHIGE_OIDC_CLIENT_ID")
    redirect_uri = _env("ZHIGE_OIDC_REDIRECT_URI")
    payload = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": row.code_verifier or "",
    }
    auth: Any = None
    secret = _env("ZHIGE_OIDC_CLIENT_SECRET")
    if secret:
        auth = (client_id, secret)
    try:
        response = httpx.post(discovery["token_endpoint"], data=payload, auth=auth, timeout=HTTP_TIMEOUT)
        response.raise_for_status()
        tokens = response.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning("OIDC token 交换失败: %s", exc)
        raise SSOError("OIDC 授权码交换失败", 401) from exc
    id_token = str(tokens.get("id_token") or "")
    if not id_token:
        raise SSOError("OIDC token 响应缺少 id_token", 502)
    claims = verify_oidc_id_token(id_token, discovery, row.nonce or "")
    principal = FederatedPrincipal(
        provider="oidc",
        subject=str(claims.get("sub") or ""),
        email=str(claims.get(_env("ZHIGE_OIDC_EMAIL_CLAIM", "email")) or "").strip().lower(),
        username=str(claims.get(_env("ZHIGE_OIDC_USERNAME_CLAIM", "preferred_username")) or "").strip(),
        display_name=str(claims.get("name") or claims.get("preferred_username") or "").strip(),
        groups=_jwt_groups(claims),
    )
    user = bind_principal(db, principal)
    return user, safe_relay(row.relay)


def _profile_authority(value: str) -> str:
    authority = str(value or "").strip()
    if not AUTHORITY_RE.fullmatch(authority):
        raise SSOError("身份提供方标识包含非法字符")
    return authority


def bind_principal(db: Session, principal: FederatedPrincipal) -> User:
    _profile_authority(principal.subject)
    if not principal.email or re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", principal.email) is None:
        raise SSOError("身份提供方未返回有效邮箱", 401)
    identity = (
        db.query(SSOIdentity)
        .filter(SSOIdentity.provider == principal.provider, SSOIdentity.subject == principal.subject)
        .first()
    )
    user = db.query(User).filter(User.id == identity.user_id).first() if identity else None
    if user is None:
        user = db.query(User).filter(User.email == principal.email).first()
    if user is None and _bool_env("ZHIGE_SSO_JIT_PROVISIONING"):
        candidates = _split_env("ZHIGE_SSO_ALLOWED_EMAIL_DOMAINS")
        domain = principal.email.rsplit("@", 1)[-1]
        if candidates and domain not in candidates:
            raise SSOError("当前邮箱域未获 SSO 准入", 403)
        base = re.sub(r"[^A-Za-z0-9_.-]", "-", principal.username or principal.email.split("@", 1)[0])[:42] or "sso-user"
        username = base
        suffix = 1
        while db.query(User).filter(User.username == username).first() is not None:
            suffix += 1
            username = f"{base[:38]}-{suffix}"
        user = User(
            username=username,
            email=principal.email,
            is_active=True,
            role=normalize_role(_env("ZHIGE_SSO_DEFAULT_ROLE", "viewer")),
            base_role=normalize_role(_env("ZHIGE_SSO_DEFAULT_ROLE", "viewer")),
            base_department="",
            password_hash=hash_password(secrets.token_urlsafe(32)),
        )
        db.add(user)
        db.flush()
    if user is None:
        raise SSOError("该 SSO 账号尚未绑定；请管理员先创建或启用 JIT provisioning", 403)
    if not user.is_active:
        raise SSOError("账号已停用", 403)
    if identity is None:
        conflict = (
            db.query(SSOIdentity)
            .filter(SSOIdentity.provider == principal.provider, SSOIdentity.user_id == user.id)
            .first()
        )
        if conflict is not None:
            raise SSOError("该本地账号已绑定其他外部身份", 409)
        identity = SSOIdentity(provider=principal.provider, subject=principal.subject, user_id=user.id)
        db.add(identity)
    identity.email = principal.email
    identity.groups_json = json.dumps(list(principal.groups), ensure_ascii=False)
    identity.last_login_at = datetime.utcnow()
    db.commit()
    apply_directory_groups(db, user, principal.groups)
    db.refresh(user)
    return user


def apply_directory_groups(
    db: Session,
    user: User,
    group_names: Sequence[str],
    *,
    commit: bool = True,
) -> None:
    """Apply only groups that an administrator explicitly mapped."""
    names = {str(name).strip() for name in group_names if str(name).strip()}
    groups = (
        db.query(DirectoryGroup)
        .filter(DirectoryGroup.display_name.in_(names), DirectoryGroup.active.is_(True))
        .all()
        if names
        else []
    )
    role = normalize_role(user.base_role or user.role)
    department = (
        user.base_department
        if user.base_department is not None
        else user.department or ""
    )
    for group in groups:
        if group.mapped_role:
            candidate = normalize_role(group.mapped_role)
            if {"viewer": 1, "editor": 2, "admin": 3}[candidate] > {"viewer": 1, "editor": 2, "admin": 3}.get(role, 1):
                role = candidate
        if group.mapped_department:
            department = group.mapped_department
    user.role = role
    user.is_admin = role == "admin"
    user.department = department[:100]
    if commit:
        db.commit()


def groups_for_user(db: Session, user_id: str) -> List[DirectoryGroup]:
    return (
        db.query(DirectoryGroup)
        .join(DirectoryGroupMember, DirectoryGroupMember.group_id == DirectoryGroup.id)
        .filter(DirectoryGroupMember.user_id == user_id, DirectoryGroup.active.is_(True))
        .all()
    )


def saml_begin(db: Session, relay: str) -> str:
    if not _bool_env("ZHIGE_SAML_ENABLED"):
        raise SSOError("SAML 未启用", 404)
    sso_url = _env("ZHIGE_SAML_IDP_SSO_URL")
    issuer = _env("ZHIGE_SAML_ISSUER") or _env("ZHIGE_SAML_ENTITY_ID")
    acs = _env("ZHIGE_SAML_ACS_URL")
    if not sso_url or not issuer or not acs:
        raise SSOError("SAML 缺少 IdP SSO URL、issuer 或 ACS URL", 503)
    request_id = "_" + secrets.token_hex(24)
    state, _ = _transaction(db, "saml", relay=relay, nonce=request_id)
    xml = (
        f'<samlp:AuthnRequest xmlns:samlp="{SAML_PROTOCOL}" xmlns:saml="{SAML_ASSERTION}" '
        f'ID="{request_id}" Version="2.0" IssueInstant="{datetime.now(timezone.utc).isoformat()}" '
        f'Destination="{_xml_attr(sso_url)}" AssertionConsumerServiceURL="{_xml_attr(acs)}" '
        f'ProtocolBinding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST">'
        f'<saml:Issuer>{_xml_text(issuer)}</saml:Issuer>'
        '<samlp:NameIDPolicy Format="urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress" AllowCreate="true"/>'
        '</samlp:AuthnRequest>'
    ).encode()
    compressed = zlib.compress(xml)[2:-4]
    encoded = base64.b64encode(compressed).decode()
    separator = "&" if "?" in sso_url else "?"
    return sso_url + separator + urlencode({"SAMLRequest": encoded, "RelayState": state})


def _xml_attr(value: str) -> str:
    return str(value).replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")


def _xml_text(value: str) -> str:
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _xml_root(value: str) -> etree._Element:
    if len(value.encode()) > max(1024, int(_env("ZHIGE_SAML_MAX_BYTES", "2097152"))):
        raise SSOError("SAML 响应过大")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, recover=False, huge_tree=False)
    try:
        root = etree.fromstring(value.encode(), parser=parser)
    except Exception as exc:  # noqa: BLE001
        raise SSOError("SAML 响应不是合法 XML") from exc
    if root.getroottree().docinfo.doctype:
        raise SSOError("SAML 响应禁止 DTD")
    return root


def _single(parent: etree._Element, path: str) -> Optional[etree._Element]:
    found = parent.xpath(path, namespaces={"ds": XMLDSIG, "s": SAML_ASSERTION, "p": SAML_PROTOCOL})
    return found[0] if len(found) == 1 else None


def _verified_cert() -> bytes:
    value = _env("ZHIGE_SAML_IDP_CERT")
    if not value:
        raise SSOError("SAML 未配置受信任 IdP 证书", 503)
    try:
        return base64.b64decode(re.sub(r"-----[^-]+-----|\s+", "", value), validate=True)
    except Exception as exc:  # noqa: BLE001
        raise SSOError("SAML IdP 证书格式错误", 503) from exc


def _verify_xml_signature(root: etree._Element, signed: etree._Element) -> None:
    signature = _single(signed, "ds:Signature")
    if signature is None:
        raise SSOError("SAML 签名节点缺失或不唯一")
    signed_info = _single(signature, "ds:SignedInfo")
    if signed_info is None:
        raise SSOError("SAML SignedInfo 无效")
    cert_nodes = signature.xpath(".//ds:X509Certificate", namespaces={"ds": XMLDSIG})
    if len(cert_nodes) != 1:
        raise SSOError("SAML 签名证书不唯一")
    try:
        embedded = base64.b64decode(re.sub(r"\s+", "", cert_nodes[0].text or ""), validate=True)
    except Exception as exc:  # noqa: BLE001
        raise SSOError("SAML 签名证书格式错误") from exc
    if not secrets.compare_digest(embedded, _verified_cert()):
        raise SSOError("SAML 签名证书不受信任")
    c14n = _single(signed_info, "ds:CanonicalizationMethod")
    exclusive = c14n is not None and (c14n.get("Algorithm") or "").endswith("exc-c14n")
    canonical = etree.tostring(signed_info, method="c14n", exclusive=exclusive, with_comments=False)
    sig_value = _single(signature, "ds:SignatureValue")
    if sig_value is None or not sig_value.text:
        raise SSOError("SAML SignatureValue 缺失")
    try:
        signature_bytes = base64.b64decode(re.sub(r"\s+", "", sig_value.text), validate=True)
        cert = x509.load_der_x509_certificate(embedded)
        public_key = cert.public_key()
        method = signed_info.find("ds:SignatureMethod", namespaces={"ds": XMLDSIG})
        algorithm = (method.get("Algorithm") if method is not None else "") or ""
        digest_name = "sha256"
        if algorithm.endswith("rsa-sha384"):
            digest_name = "sha384"
        elif algorithm.endswith("rsa-sha512"):
            digest_name = "sha512"
        digest_class = {"sha256": hashes.SHA256, "sha384": hashes.SHA384, "sha512": hashes.SHA512}[digest_name]
        public_key.verify(signature_bytes, canonical, padding.PKCS1v15(), digest_class())
    except SSOError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SSOError("SAML 签名校验失败", 401) from exc
    reference = _single(signed_info, "ds:Reference")
    if reference is None or (reference.get("URI") or "") != "#" + str(signed.get("ID") or ""):
        raise SSOError("SAML 签名引用目标不匹配", 401)
    digest_method = reference.find("ds:DigestMethod", namespaces={"ds": XMLDSIG})
    digest_value = reference.find("ds:DigestValue", namespaces={"ds": XMLDSIG})
    if digest_method is None or digest_value is None:
        raise SSOError("SAML Digest 信息缺失")
    clone = etree.fromstring(etree.tostring(signed))
    clone_signature = _single(clone, "ds:Signature")
    if clone_signature is not None:
        clone_signature.getparent().remove(clone_signature)
    expected = base64.b64decode(str(digest_value.text or ""), validate=True)
    algorithm = digest_method.get("Algorithm") or ""
    digest = "sha1" if algorithm.endswith("sha1") else "sha384" if algorithm.endswith("sha384") else "sha512" if algorithm.endswith("sha512") else "sha256"
    actual = hashlib.__dict__[digest](etree.tostring(clone, method="c14n", exclusive=False, with_comments=False)).digest()
    if not secrets.compare_digest(expected, actual):
        raise SSOError("SAML 摘要校验失败", 401)


def _parse_datetime(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SSOError("SAML 时间格式错误") from exc


def _texts(node: etree._Element, path: str) -> Tuple[str, ...]:
    values = node.xpath(path, namespaces={"s": SAML_ASSERTION})
    return tuple(
        str(value.text if isinstance(value, etree._Element) else value).strip()
        for value in values
        if str(value.text if isinstance(value, etree._Element) else value).strip()
    )


def saml_complete(db: Session, response: str, relay_state: str) -> tuple[User, str]:
    row = consume_transaction(db, "saml", relay_state)
    try:
        payload = base64.b64decode(response, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise SSOError("SAMLResponse 不是合法 Base64") from exc
    try:
        decoded = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SSOError("SAML 响应不是 UTF-8 文本") from exc
    root = _xml_root(decoded)
    if etree.QName(root).namespace != SAML_PROTOCOL:
        raise SSOError("SAML 顶层协议元素错误")
    status_codes = root.xpath(
        "./p:Status/p:StatusCode",
        namespaces={"p": SAML_PROTOCOL},
    )
    if (
        len(status_codes) != 1
        or status_codes[0].get("Value")
        != "urn:oasis:names:tc:SAML:2.0:status:Success"
    ):
        raise SSOError("SAML 响应状态不是 Success", 401)
    if root.get("InResponseTo") != (row.nonce or ""):
        raise SSOError("SAML InResponseTo 与登录事务不匹配", 401)
    destination = root.get("Destination")
    acs = _env("ZHIGE_SAML_ACS_URL")
    if not destination or destination.rstrip("/") != acs.rstrip("/"):
        raise SSOError("SAML Destination 不匹配", 401)
    assertions = root.xpath(".//s:Assertion", namespaces={"s": SAML_ASSERTION})
    if len(assertions) != 1:
        raise SSOError("SAML 响应必须包含且只包含一个 Assertion", 401)
    assertion = assertions[0]
    signed = root if _single(root, "ds:Signature") is not None else assertion
    _verify_xml_signature(root, signed)
    conditions = _single(assertion, "s:Conditions")
    if conditions is None:
        raise SSOError("SAML Conditions 缺失", 401)
    auds = _texts(assertion, ".//s:AudienceRestriction/s:Audience")
    expected_aud = _env("ZHIGE_SAML_ISSUER") or _env("ZHIGE_SAML_ENTITY_ID")
    if expected_aud not in auds:
        raise SSOError(f"SAML Audience 不匹配（收到 {list(auds)}）", 401)
    now = datetime.now(timezone.utc)
    tolerance = max(0, int(_env("ZHIGE_SAML_CLOCK_SKEW_SECONDS", "60")))
    not_before = _parse_datetime(conditions.get("NotBefore"))
    not_after = _parse_datetime(conditions.get("NotOnOrAfter"))
    if not_after is None:
        raise SSOError("SAML Conditions 缺少 NotOnOrAfter", 401)
    if not_before and now + timedelta(seconds=tolerance) < not_before:
        raise SSOError("SAML Assertion 尚未生效", 401)
    if now - timedelta(seconds=tolerance) >= not_after:
        raise SSOError("SAML Assertion 已过期", 401)
    confirmations = assertion.xpath(
        "./s:Subject/s:SubjectConfirmation",
        namespaces={"s": SAML_ASSERTION},
    )
    valid_confirmation = False
    for confirmation in confirmations:
        if confirmation.get("Method") != "urn:oasis:names:tc:SAML:2.0:cm:bearer":
            continue
        data = _single(confirmation, "s:SubjectConfirmationData")
        if data is None:
            continue
        if data.get("Recipient", "").rstrip("/") != acs.rstrip("/"):
            continue
        if data.get("InResponseTo") != (row.nonce or ""):
            continue
        confirmation_expiry = _parse_datetime(data.get("NotOnOrAfter"))
        confirmation_not_before = _parse_datetime(data.get("NotBefore"))
        if confirmation_expiry is None or now - timedelta(seconds=tolerance) >= confirmation_expiry:
            continue
        if confirmation_not_before and now + timedelta(seconds=tolerance) < confirmation_not_before:
            continue
        valid_confirmation = True
        break
    if not valid_confirmation:
        raise SSOError("SAML SubjectConfirmation 无效", 401)
    issuer = _texts(assertion, "./s:Issuer")
    if len(issuer) != 1 or issuer[0] != _env("ZHIGE_SAML_IDP_ENTITY_ID"):
        raise SSOError("SAML Issuer 不匹配", 401)
    name_ids = _texts(assertion, ".//s:Subject/s:NameID")
    if len(name_ids) != 1:
        raise SSOError("SAML NameID 缺失", 401)
    email_claim = _env("ZHIGE_SAML_EMAIL_ATTRIBUTE", "email")
    groups_claim = _env("ZHIGE_SAML_GROUPS_ATTRIBUTE", "groups")
    attributes: Dict[str, List[str]] = {}
    for attr in assertion.xpath(".//s:Attribute", namespaces={"s": SAML_ASSERTION}):
        name = str(attr.get("Name") or "")
        attributes.setdefault(name, []).extend(_texts(attr, "./s:AttributeValue"))
    email = (attributes.get(email_claim) or [name_ids[0]])[0].strip().lower()
    principal = FederatedPrincipal(
        provider="saml",
        subject=name_ids[0],
        email=email,
        username=email.split("@", 1)[0],
        display_name="",
        groups=tuple(attributes.get(groups_claim) or ()),
    )
    return bind_principal(db, principal), safe_relay(row.relay)


def directory_authorization_groups(db: Session, user_id: str) -> List[Tuple[str, str]]:
    rows = (
        db.query(DirectoryGroup, DirectoryGroupMember)
        .join(DirectoryGroupMember, DirectoryGroupMember.group_id == DirectoryGroup.id)
        .filter(DirectoryGroupMember.user_id == user_id, DirectoryGroup.active.is_(True))
        .all()
    )
    return [(group.display_name, group.mapped_role or "") for group, _member in rows]


__all__ = [
    "FederatedPrincipal",
    "SSOError",
    "apply_directory_groups",
    "bind_principal",
    "consume_transaction",
    "directory_authorization_groups",
    "groups_for_user",
    "oidc_begin",
    "oidc_complete",
    "oidc_discovery",
    "provider_catalog",
    "safe_relay",
    "saml_begin",
    "saml_complete",
    "verify_oidc_id_token",
]
