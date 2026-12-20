from __future__ import annotations

import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from albedo_novels_infrastructure.auth import AuthenticationError, JwtConfig, JwtVerifier
from albedo_novels_infrastructure.config import RuntimeConfig

ISSUER = "http://localhost:8080"
JWKS_URL = "http://auth-api:8080/oauth2/jwks"
WEB_AUDIENCE = "albedo-client"
MOBILE_AUDIENCE = "albedo-mobile"

_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class StaticJwksClient:
    def get_signing_key_from_jwt(self, _token: str) -> object:
        return type("SigningKey", (), {"key": _PRIVATE_KEY.public_key()})()


def _token(audience: str | list[str], **overrides: object) -> str:
    claims: dict[str, object] = {
        "iss": ISSUER,
        "aud": audience,
        "sub": "reader-1",
        "roles": ["ROLE_USER"],
        "exp": int(time.time()) + 300,
        **overrides,
    }
    return jwt.encode(claims, _PRIVATE_KEY, algorithm="RS256")


def _verifier(environment: dict[str, str]) -> JwtVerifier:
    config = JwtConfig.from_environment({"AUTH_ISSUER": ISSUER, "AUTH_JWKS_URL": JWKS_URL, **environment})
    return JwtVerifier(config, StaticJwksClient())


def test_web_audience_is_accepted() -> None:
    verifier = _verifier({"AUTH_AUDIENCES": f"{WEB_AUDIENCE},{MOBILE_AUDIENCE}"})

    assert verifier.verify(_token(WEB_AUDIENCE)).user_id == "reader-1"


def test_mobile_audience_is_accepted_when_configured() -> None:
    verifier = _verifier({"AUTH_AUDIENCES": f"{WEB_AUDIENCE}, {MOBILE_AUDIENCE}"})

    assert verifier.verify(_token(MOBILE_AUDIENCE)).user_id == "reader-1"


def test_mobile_audience_is_rejected_when_not_configured() -> None:
    verifier = _verifier({"AUTH_AUDIENCES": WEB_AUDIENCE})

    with pytest.raises(AuthenticationError, match="invalid or expired"):
        verifier.verify(_token(MOBILE_AUDIENCE))


def test_unknown_audience_is_rejected() -> None:
    verifier = _verifier({"AUTH_AUDIENCES": f"{WEB_AUDIENCE},{MOBILE_AUDIENCE}"})

    with pytest.raises(AuthenticationError, match="invalid or expired"):
        verifier.verify(_token("another-client"))


def test_array_audience_is_accepted_when_any_value_is_allowed() -> None:
    verifier = _verifier({"AUTH_AUDIENCES": MOBILE_AUDIENCE})

    assert verifier.verify(_token(["another-client", MOBILE_AUDIENCE])).user_id == "reader-1"


def test_array_audience_is_rejected_when_no_value_is_allowed() -> None:
    verifier = _verifier({"AUTH_AUDIENCES": f"{WEB_AUDIENCE},{MOBILE_AUDIENCE}"})

    with pytest.raises(AuthenticationError, match="invalid or expired"):
        verifier.verify(_token(["another-client", "third-client"]))


def test_issuer_and_expiry_checks_are_unchanged() -> None:
    verifier = _verifier({"AUTH_AUDIENCES": f"{WEB_AUDIENCE},{MOBILE_AUDIENCE}"})

    with pytest.raises(AuthenticationError):
        verifier.verify(_token(MOBILE_AUDIENCE, iss="https://other-issuer.test"))
    with pytest.raises(AuthenticationError):
        verifier.verify(_token(MOBILE_AUDIENCE, exp=int(time.time()) - 60))


def test_legacy_single_audience_variable_is_supported() -> None:
    config = RuntimeConfig.from_environment(
        {"AUTH_ISSUER": ISSUER, "AUTH_AUDIENCE": f" {WEB_AUDIENCE} ", "AUTH_JWKS_URL": JWKS_URL}
    )
    verifier = _verifier({"AUTH_AUDIENCE": WEB_AUDIENCE})

    assert config.auth_audiences == (WEB_AUDIENCE,)
    assert verifier.verify(_token(WEB_AUDIENCE)).user_id == "reader-1"
    with pytest.raises(AuthenticationError):
        verifier.verify(_token(MOBILE_AUDIENCE))


def test_audience_list_takes_precedence_over_legacy_variable() -> None:
    config = RuntimeConfig.from_environment(
        {
            "AUTH_ISSUER": ISSUER,
            "AUTH_AUDIENCE": "legacy-audience",
            "AUTH_AUDIENCES": f"{WEB_AUDIENCE},{MOBILE_AUDIENCE},{WEB_AUDIENCE}",
            "AUTH_JWKS_URL": JWKS_URL,
        }
    )

    assert config.auth_audiences == (WEB_AUDIENCE, MOBILE_AUDIENCE)


def test_blank_audience_list_falls_back_to_legacy_variable() -> None:
    config = RuntimeConfig.from_environment(
        {"AUTH_ISSUER": ISSUER, "AUTH_AUDIENCE": WEB_AUDIENCE, "AUTH_AUDIENCES": "  ", "AUTH_JWKS_URL": JWKS_URL}
    )

    assert config.auth_audiences == (WEB_AUDIENCE,)


@pytest.mark.parametrize(
    "audience_settings",
    [
        {},
        {"AUTH_AUDIENCE": "  "},
        {"AUTH_AUDIENCES": ""},
        {"AUTH_AUDIENCES": " , ,"},
        {"AUTH_AUDIENCES": ",", "AUTH_AUDIENCE": WEB_AUDIENCE},
    ],
)
def test_empty_audience_configuration_fails_fast(audience_settings: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="AUTH_AUDIENCES"):
        RuntimeConfig.from_environment({"AUTH_ISSUER": ISSUER, "AUTH_JWKS_URL": JWKS_URL, **audience_settings})


def test_jwt_config_rejects_empty_audiences() -> None:
    with pytest.raises(ValueError, match="audience"):
        JwtConfig(ISSUER, (), JWKS_URL)
