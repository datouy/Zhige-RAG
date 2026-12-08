from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID
from fastapi import HTTPException
from lxml import etree
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from api.routes import scim
from src.db.models import Base, DirectoryGroupMember, KnowledgeBase, User
from src.kb_service import get_accessible_kb, list_accessible_kbs
from src.sso_service import (
    SSOTransaction,
    apply_directory_groups,
    consume_transaction,
    safe_relay,
    saml_complete,
    verify_oidc_id_token,
)


def _db(tmp_path, monkeypatch):
    monkeypatch.setenv("ZHIGE_AUTH_MODE", "team")
    engine = create_engine(f"sqlite:///{tmp_path / 'sso.db'}")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


def test_safe_relay_rejects_offsite_and_scheme_redirects():
    assert safe_relay("/chat?kb=1") == "/chat?kb=1"
    assert safe_relay("https://attacker.invalid") == "/"
    assert safe_relay("//attacker.invalid") == "/"
    assert safe_relay("\\\\attacker") == "/"


def test_scim_group_syncs_role_and_group_knowledge_base(tmp_path, monkeypatch):
    engine, db = _db(tmp_path, monkeypatch)
    try:
        owner = User(username="owner", email="owner@example.com", password_hash="")
        member = User(username="member", email="member@example.com", password_hash="")
        db.add_all([owner, member])
        db.commit()
        kb = KnowledgeBase(
            user_id=owner.id,
            name="Finance",
            collection_name="owner_finance",
            is_default=True,
        )
        db.add(kb)
        db.commit()
        created = scim.create_scim_group(
            scim.SCIMGroupBody(
                displayName="finance-editors",
                members=[scim.SCIMGroupMember(value=member.id)],
                role="editor",
                department="finance",
                knowledgeBaseIds=[kb.id],
            ),
            db,
        )
        assert created["displayName"] == "finance-editors"
        db.refresh(member)
        assert member.role == "editor"
        assert member.department == "finance"
        assert get_accessible_kb(db, member, kb.id, "editor")[1] == "editor"
        assert kb.id in {item[0].id for item in list_accessible_kbs(db, member)}

        patched = scim.patch_scim_group(
            created["id"],
            scim.SCIMPatchBody(
                Operations=[
                    scim.SCIMPatchOperation(op="remove", path='members[value eq "%s"]' % member.id),
                    scim.SCIMPatchOperation(op="replace", path="role", value="viewer"),
                ]
            ),
            db,
        )
        assert patched["members"] == []
        assert db.query(DirectoryGroupMember).count() == 0
        db.refresh(member)
        assert member.role == "viewer"
        assert member.department == ""
    finally:
        db.close()
        engine.dispose()


def test_directory_group_removal_restores_base_role(tmp_path, monkeypatch):
    engine, db = _db(tmp_path, monkeypatch)
    try:
        user = User(
            username="editor-base",
            email="editor@example.com",
            password_hash="",
            role="editor",
            base_role="editor",
            base_department="legal",
        )
        db.add(user)
        db.add(
            scim.DirectoryGroup(
                display_name="temporary-admins",
                mapped_role="admin",
                mapped_department="security",
            )
        )
        db.commit()
        apply_directory_groups(db, user, ["temporary-admins"])
        assert user.role == "admin"
        assert user.department == "security"

        apply_directory_groups(db, user, [])
        assert user.role == "editor"
        assert user.is_admin is False
        assert user.department == "legal"
    finally:
        db.close()
        engine.dispose()


def test_scim_object_remove_and_group_delete_leave_other_groups_effective(
    tmp_path, monkeypatch
):
    engine, db = _db(tmp_path, monkeypatch)
    try:
        member = User(
            username="multi-group",
            email="multi@example.com",
            password_hash="",
            role="viewer",
            base_role="viewer",
        )
        db.add(member)
        db.commit()
        admins = scim.create_scim_group(
            scim.SCIMGroupBody(
                displayName="temporary-admins",
                members=[scim.SCIMGroupMember(value=member.id)],
                role="admin",
            ),
            db,
        )
        editors = scim.create_scim_group(
            scim.SCIMGroupBody(
                displayName="persistent-editors",
                members=[scim.SCIMGroupMember(value=member.id)],
                role="editor",
            ),
            db,
        )
        db.refresh(member)
        assert member.role == "admin"

        scim.delete_scim_group(admins["id"], db)
        db.refresh(member)
        assert member.role == "editor"

        patched = scim.patch_scim_group(
            editors["id"],
            scim.SCIMPatchBody(
                Operations=[
                    scim.SCIMPatchOperation(
                        op="remove",
                        value={"members": [{"value": member.id}]},
                    )
                ]
            ),
            db,
        )
        assert patched["members"] == []
        db.refresh(member)
        assert member.role == "viewer"
    finally:
        db.close()
        engine.dispose()


def test_sso_transaction_is_consumed_only_once(tmp_path, monkeypatch):
    engine, db = _db(tmp_path, monkeypatch)
    try:
        state = secrets.token_urlsafe(32)
        db.add(
            SSOTransaction(
                provider="oidc",
                state_hash=hashlib.sha256(state.encode()).hexdigest(),
                nonce="nonce",
                relay="/chat",
                expires_at=datetime.utcnow() + timedelta(minutes=5),
            )
        )
        db.commit()
        assert consume_transaction(db, "oidc", state).relay == "/chat"
        with pytest.raises(HTTPException, match="已过期或已使用"):
            consume_transaction(db, "oidc", state)
    finally:
        db.close()
        engine.dispose()


def test_oidc_id_token_checks_signature_nonce_and_groups(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    claims = {
        "iss": "https://idp.example.com",
        "aud": "zhige-client",
        "sub": "subject-123",
        "email": "alice@example.com",
        "preferred_username": "alice",
        "nonce": "nonce-value",
        "groups": ["engineering", "security"],
        "iat": int(datetime.now(timezone.utc).timestamp()),
        "exp": int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp()),
    }
    token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def get_signing_key_from_jwt(self, value):
            return type("Key", (), {"key": key.public_key()})()

    monkeypatch.setenv("ZHIGE_OIDC_CLIENT_ID", "zhige-client")
    monkeypatch.setenv("ZHIGE_OIDC_ISSUER", "https://idp.example.com")
    monkeypatch.setattr(jwt, "PyJWKClient", Client)
    verified = verify_oidc_id_token(
        token,
        {"jwks_uri": "https://idp.example.com/jwks"},
        "nonce-value",
    )
    assert verified["sub"] == "subject-123"
    with pytest.raises(HTTPException, match="nonce"):
        verify_oidc_id_token(token, {"jwks_uri": "https://idp.example.com/jwks"}, "wrong")


def _saml_fixture(*, recipient="https://zhige.example.com/saml/acs"):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test-idp")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc) - timedelta(minutes=1))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    assertion_id = "_assertion-1"
    now = datetime.now(timezone.utc)
    assertion = etree.fromstring(
        f'''<saml:Assertion xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="{assertion_id}" Version="2.0">
        <saml:Issuer>https://idp.example.com/metadata</saml:Issuer>
        <saml:Subject>
          <saml:NameID>alice@example.com</saml:NameID>
          <saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">
            <saml:SubjectConfirmationData Recipient="{recipient}" InResponseTo="_request-1" NotOnOrAfter="{(now + timedelta(minutes=5)).isoformat()}"/>
          </saml:SubjectConfirmation>
        </saml:Subject>
        <saml:Conditions NotBefore="{now.isoformat()}" NotOnOrAfter="{(now + timedelta(minutes=5)).isoformat()}">
          <saml:AudienceRestriction><saml:Audience>https://zhige.example.com/saml</saml:Audience></saml:AudienceRestriction>
        </saml:Conditions>
        <saml:AttributeStatement>
          <saml:Attribute Name="email"><saml:AttributeValue>alice@example.com</saml:AttributeValue></saml:Attribute>
          <saml:Attribute Name="groups"><saml:AttributeValue>security</saml:AttributeValue></saml:Attribute>
        </saml:AttributeStatement>
        </saml:Assertion>'''.encode()
    )
    response = etree.fromstring(
        b'<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" InResponseTo="_request-1" Destination="https://zhige.example.com/saml/acs">'
        b'<samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>'
        b'</samlp:Response>'
    )
    response.append(assertion)
    response = etree.fromstring(etree.tostring(response))
    assertion = response.find("{urn:oasis:names:tc:SAML:2.0:assertion}Assertion")
    digest = hashlib.sha256(
        etree.tostring(assertion, method="c14n", exclusive=False, with_comments=False)
    ).digest()
    digest_b64 = base64.b64encode(digest).decode()
    signature = etree.fromstring(
        f'''<ds:Signature xmlns:ds="http://www.w3.org/2000/09/xmldsig#">
          <ds:SignedInfo><ds:CanonicalizationMethod Algorithm="http://www.w3.org/TR/2001/REC-xml-c14n-20010315"/><ds:SignatureMethod Algorithm="http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"/><ds:Reference URI="#{assertion_id}"><ds:DigestMethod Algorithm="http://www.w3.org/2001/04/xmlenc#sha256"/><ds:DigestValue>{digest_b64}</ds:DigestValue></ds:Reference></ds:SignedInfo>
          <ds:SignatureValue>placeholder</ds:SignatureValue>
          <ds:KeyInfo><ds:X509Data><ds:X509Certificate>{base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode()}</ds:X509Certificate></ds:X509Data></ds:KeyInfo>
        </ds:Signature>'''.encode()
    )
    assertion.append(signature)
    response = etree.fromstring(etree.tostring(response))
    placed_signature = response.find(".//{http://www.w3.org/2000/09/xmldsig#}Signature")
    signed_info = placed_signature.find("{http://www.w3.org/2000/09/xmldsig#}SignedInfo")
    canonical = etree.tostring(signed_info, method="c14n", exclusive=False, with_comments=False)
    signature_bytes = key.sign(canonical, padding.PKCS1v15(), hashes.SHA256())
    placed_signature.find("{http://www.w3.org/2000/09/xmldsig#}SignatureValue").text = base64.b64encode(signature_bytes).decode()
    return etree.tostring(response), cert, key


def test_saml_response_requires_trusted_signature_and_is_single_use(tmp_path, monkeypatch):
    engine, db = _db(tmp_path, monkeypatch)
    try:
        user = User(username="alice", email="alice@example.com", password_hash="")
        db.add(user)
        db.commit()
        xml, cert, _key = _saml_fixture()
        state = secrets.token_urlsafe(32)
        db.add(
            SSOTransaction(
                provider="saml",
                state_hash=hashlib.sha256(state.encode()).hexdigest(),
                nonce="_request-1",
                relay="/chat",
                expires_at=datetime.utcnow() + timedelta(minutes=5),
            )
        )
        db.commit()
        monkeypatch.setenv("ZHIGE_SAML_IDP_CERT", base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode())
        monkeypatch.setenv("ZHIGE_SAML_IDP_ENTITY_ID", "https://idp.example.com/metadata")
        monkeypatch.setenv("ZHIGE_SAML_ISSUER", "https://zhige.example.com/saml")
        monkeypatch.setenv("ZHIGE_SAML_ACS_URL", "https://zhige.example.com/saml/acs")
        bound, relay = saml_complete(db, base64.b64encode(xml).decode(), state)
        assert bound.id == user.id
        assert relay == "/chat"
        with pytest.raises(HTTPException, match="已过期或已使用"):
            saml_complete(db, base64.b64encode(xml).decode(), state)
    finally:
        db.close()
        engine.dispose()


def test_saml_subject_confirmation_must_match_the_login_transaction(tmp_path, monkeypatch):
    engine, db = _db(tmp_path, monkeypatch)
    try:
        user = User(username="alice", email="alice@example.com", password_hash="")
        db.add(user)
        db.commit()
        xml, cert, _key = _saml_fixture(recipient="https://attacker.invalid/acs")
        state = secrets.token_urlsafe(32)
        db.add(
            SSOTransaction(
                provider="saml",
                state_hash=hashlib.sha256(state.encode()).hexdigest(),
                nonce="_request-1",
                relay="/chat",
                expires_at=datetime.utcnow() + timedelta(minutes=5),
            )
        )
        db.commit()
        monkeypatch.setenv(
            "ZHIGE_SAML_IDP_CERT",
            base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode(),
        )
        monkeypatch.setenv("ZHIGE_SAML_IDP_ENTITY_ID", "https://idp.example.com/metadata")
        monkeypatch.setenv("ZHIGE_SAML_ISSUER", "https://zhige.example.com/saml")
        monkeypatch.setenv("ZHIGE_SAML_ACS_URL", "https://zhige.example.com/saml/acs")
        with pytest.raises(HTTPException, match="SubjectConfirmation"):
            saml_complete(db, base64.b64encode(xml).decode(), state)
    finally:
        db.close()
        engine.dispose()
