import json
import os
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from joserfc import jwt
from joserfc.jwk import RSAKey
from requests import Response, Timeout

from app import create_app, LOCAL, ESEARCH

ISSUER = "https://identity.example"
ENV = dict(APP_ORIGIN=LOCAL, SECRET_KEY="s" * 48, OIDC_ISSUER=ISSUER,
           OIDC_CLIENT_ID="client", OIDC_CLIENT_SECRET="private-client-secret",
           OIDC_ALLOWED_SUBJECTS="researcher", NCBI_EMAIL="test@example.org",
           NCBI_API_KEY="private-api-key")
KEY = RSAKey.generate_key(auto_kid=True)


class Gateway(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        with patch.dict(os.environ, ENV):
            self.app = create_app(tmp.name)
        self.app.testing = True
        self.app.config["SERVER_NAME"] = "127.0.0.1:5000"
        self.client = self.app.test_client()
        self.calls = []
        self.payload = {"esearchresult": {"idlist": ["123"]}}
        mock = patch("requests.Session.send", side_effect=self.send)
        mock.start()
        self.addCleanup(mock.stop)

    def send(self, req, **kwargs):
        self.calls.append(req)
        if req.url == ISSUER + "/.well-known/openid-configuration":
            body = dict(issuer=ISSUER, authorization_endpoint=ISSUER + "/auth",
                        token_endpoint=ISSUER + "/token", jwks_uri=ISSUER + "/keys",
                        id_token_signing_alg_values_supported=["RS256"])
        elif req.url == ISSUER + "/keys":
            body = {"keys": [KEY.as_dict(private=False)]}
        elif req.url == ISSUER + "/token":
            self.verifier = parse_qs(req.body)["code_verifier"][0]
            body = dict(access_token="sensitive-access", token_type="Bearer",
                        id_token=jwt.encode({"alg": "RS256", "kid": KEY.kid}, self.claims, getattr(self, "signer", KEY)))
        elif req.url == ESEARCH:
            if self.payload is None:
                raise Timeout(ENV["NCBI_API_KEY"])
            body = self.payload
            self.redirects = kwargs["allow_redirects"]
        else:
            raise AssertionError(req.url)
        response = Response()
        response.status_code = 200
        response._content = json.dumps(body).encode()
        return response

    def login(self, **changes):
        start = self.client.get("/login")
        self.assertEqual(start.status_code, 302)
        args = parse_qs(urlsplit(start.location).query)
        self.assertEqual(args["code_challenge_method"], ["S256"])
        self.assertEqual(args["redirect_uri"], [LOCAL + "/callback"])
        now = int(time.time())
        self.claims = dict(iss=ISSUER, sub="researcher", aud="client",
                           iat=now, exp=now+600, nonce=args["nonce"][0])
        self.claims.update(changes)
        return self.client.get("/callback", query_string={"code": "example", "state": args["state"][0]})

    def authenticate(self):
        self.assertEqual(self.login().status_code, 302)
        self.assertTrue(self.verifier)
        with self.client.session_transaction() as state:
            self.assertEqual(set(state), {"sid", "csrf"})
            return {"csrf": state["csrf"], "term": "aging"}

    def test_required_config(self):
        for bad in [{"SECRET_KEY": "short"}, {"OIDC_ISSUER": "http://example.org"},
                    {"NCBI_API_KEY": ""}, {"OIDC_ALLOWED_SUBJECTS": ""},
                    {"APP_ORIGIN": "http://public.example"}]:
            with patch.dict(os.environ, ENV | bad), self.assertRaises(RuntimeError):
                create_app(self.directory)

    def test_production_cookie(self):
        with patch.dict(os.environ, ENV | {"APP_ORIGIN": "https://app.example"}):
            client = create_app(self.directory).test_client()
        cookie = client.get("/login", base_url="https://app.example").headers["Set-Cookie"]
        for flag in ["__Host-aging=", "Secure", "HttpOnly", "SameSite=Lax"]:
            self.assertIn(flag, cookie)

    def test_bad_state(self):
        self.client.get("/login")
        self.assertEqual(self.client.get("/callback?code=x&state=bad").status_code, 401)
        self.assertEqual(len(self.calls), 1)

    def test_invalid_claims(self):
        for claims in [dict(iss="other"), dict(aud="other"), dict(nonce="other"), dict(exp=1)]:
            with self.subTest(claims=claims):
                self.assertEqual(self.login(**claims).status_code, 401)

    def test_denied(self):
        self.assertEqual(self.login(sub="outsider").status_code, 403)
        self.assertEqual(self.client.post("/search").status_code, 401)

    def test_csrf(self):
        self.authenticate()
        for url in ["/logout", "/search"]:
            self.assertEqual(self.client.post(url, data={"csrf": "bad"}).status_code, 403)
        self.assertNotIn(ESEARCH, [r.url for r in self.calls])

    def test_search(self):
        data = self.authenticate()
        result = self.client.post("/search", data=data)
        self.assertIn(b"PMID 123", result.data)
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        req = self.calls[-1]
        self.assertEqual((req.method, req.url), ("POST", ESEARCH))
        self.assertFalse(self.redirects)
        self.assertEqual(parse_qs(req.body)["api_key"], [ENV["NCBI_API_KEY"]])
        self.assertNotIn("sensitive-access", req.body)
        self.assertNotIn(ENV["NCBI_API_KEY"].encode(), result.data)

    def test_upstream_errors(self):
        data = self.authenticate()
        for self.payload in [None, {"esearchresult": {"idlist": [ENV["NCBI_API_KEY"]]}}]:
            result = self.client.post("/search", data=data)
            self.assertEqual(result.status_code, 502)
            self.assertNotIn(ENV["NCBI_API_KEY"].encode(), result.data)

    def test_logout_revokes_cookie(self):
        data = self.authenticate()
        cookie = self.client.get_cookie("aging", domain="127.0.0.1")
        self.assertEqual(self.client.post("/logout", data=data).status_code, 303)
        self.client.set_cookie("aging", cookie.value, domain="127.0.0.1")
        self.assertEqual(self.client.post("/search", data=data).status_code, 401)

    def test_expired_session(self):
        data = self.authenticate()
        with sqlite3.connect(self.directory + "/sessions.sqlite3") as db:
            db.execute("UPDATE sessions SET expires=0")
        self.assertEqual(self.client.post("/search", data=data).status_code, 401)

    def test_wrong_signature(self):
        self.signer = RSAKey.generate_key()
        self.assertEqual(self.login().status_code, 401)

    def test_anonymous_search(self):
        self.assertEqual(self.client.post("/search", data={"term": "aging"}).status_code, 401)
        self.assertFalse(self.calls)
