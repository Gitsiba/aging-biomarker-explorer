"""Small, single-host OIDC gateway for PubMed searches."""
import hashlib
import logging
import os
from pathlib import Path
import secrets
import sqlite3
import time
from urllib.parse import urlsplit

from authlib.integrations.flask_client import OAuth
from dotenv import load_dotenv
from flask import Flask, abort, redirect, render_template, request, session
import requests

ESEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
LOCAL = "http://127.0.0.1:5000"
TTL = 3600


def required(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Set {name}")
    return value


def https_url(name, *, origin=False):
    value = required(name)
    parts = urlsplit(value)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment or (origin and parts.path)):
        raise RuntimeError(f"Invalid HTTPS URL for {name}")
    return value


def digest(sid):
    return hashlib.sha256(sid.encode()).hexdigest()


def create_app(instance_path=None):
    app = Flask(__name__, instance_path=instance_path)
    origin = LOCAL if required("APP_ORIGIN") == LOCAL else https_url("APP_ORIGIN", origin=True)
    issuer = https_url("OIDC_ISSUER")
    allowed = {s.strip() for s in required("OIDC_ALLOWED_SUBJECTS").split(",") if s.strip()}
    key = required("SECRET_KEY")
    if len(key) < 32 or not allowed:
        raise RuntimeError("Use a random SECRET_KEY of at least 32 characters and allow a subject")
    email = required("NCBI_EMAIL")
    api_key = required("NCBI_API_KEY")
    app.config.update(
        SECRET_KEY=key, SESSION_COOKIE_SECURE=origin != LOCAL,
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_NAME="aging" if origin == LOCAL else "__Host-aging",
        PERMANENT_SESSION_LIFETIME=TTL, MAX_CONTENT_LENGTH=8192,
        TRUSTED_HOSTS=[urlsplit(origin).hostname],
    )
    provider = OAuth(app).register(
        "identity", client_id=required("OIDC_CLIENT_ID"),
        client_secret=required("OIDC_CLIENT_SECRET"),
        server_metadata_url=issuer.rstrip("/") + "/.well-known/openid-configuration",
        client_kwargs={"scope": "openid", "code_challenge_method": "S256", "default_timeout": 10},
    )
    directory = Path(app.instance_path)
    directory.mkdir(mode=0o700, exist_ok=True, parents=True)
    db = directory / "sessions.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS sessions "
                     "(id TEXT PRIMARY KEY, issuer TEXT, subject TEXT, expires INTEGER)")

    def authenticated():
        if "sid" not in session:
            return False
        with sqlite3.connect(db) as conn:
            row = conn.execute("SELECT subject FROM sessions WHERE id=? AND issuer=? AND expires>?",
                               (digest(session["sid"]), issuer, time.time())).fetchone()
        return bool(row and row[0] in allowed)

    @app.after_request
    def protect(response):
        response.headers.update({
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; form-action 'self'; frame-ancestors 'none'",
            "X-Content-Type-Options": "nosniff",
        })
        return response

    @app.before_request
    def check_post():
        if request.method == "POST":
            if not authenticated():
                abort(401)
            token = request.form.get("csrf", "")
            if not token or not secrets.compare_digest(token.encode(), session["csrf"].encode()):
                abort(403)

    @app.get("/")
    def index():
        return render_template("index.html", signed_in=authenticated())

    @app.get("/login")
    def login():
        if authenticated():
            return redirect("/")
        session.clear()
        try:
            if provider.load_server_metadata()["issuer"] != issuer:
                return "Identity provider mismatch", 502
            return provider.authorize_redirect(origin + "/callback")
        except Exception:
            return "Identity provider unavailable", 502

    @app.get("/callback")
    def callback():
        if "sid" in session or not request.args.get("code") or not request.args.get("state"):
            abort(400)
        try:
            token = provider.authorize_access_token(
                claims_options={"iss": {"essential": True, "value": issuer}})
            claims = token["userinfo"]
            subject = claims["sub"]
            if not token.get("id_token") or not claims.get("nonce") or claims["iss"] != issuer:
                raise ValueError
        except Exception:
            # Provider exceptions may contain tokens or callback parameters.
            session.clear()
            return "Sign-in failed", 401
        session.clear()
        if subject not in allowed:
            abort(403)
        sid = secrets.token_urlsafe(32)
        now = int(time.time())
        with sqlite3.connect(db) as conn:
            conn.execute("DELETE FROM sessions WHERE expires<=?", (now,))
            conn.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)",
                         (digest(sid), issuer, subject, now + TTL))
        session.update(sid=sid, csrf=secrets.token_urlsafe(32))
        return redirect("/")

    @app.post("/logout")
    def logout():
        with sqlite3.connect(db) as conn:
            conn.execute("DELETE FROM sessions WHERE id=?", (digest(session["sid"]),))
        session.clear()
        return redirect("/", code=303)

    @app.post("/search")
    def search():
        term = request.form.get("term", "").strip()
        if not 1 <= len(term) <= 300:
            abort(400)
        try:
            result = requests.post(
                ESEARCH, timeout=(3, 10), allow_redirects=False,
                data={"db": "pubmed", "term": term, "retmode": "json", "retmax": 10,
                      "tool": "aging_ncbi_agent", "email": email, "api_key": api_key},
            )
            if result.status_code != 200:
                raise ValueError
            ids = result.json()["esearchresult"]["idlist"]
            if not isinstance(ids, list) or not all(
                isinstance(i, str) and i.isascii() and i.isdigit() for i in ids
            ):
                raise ValueError
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return "PubMed search unavailable", 502
        return render_template("index.html", signed_in=True, ids=ids[:10])

    return app


if __name__ == "__main__":
    load_dotenv(".env", interpolate=False)
    # The default access log includes the OIDC callback query string.
    logging.getLogger("werkzeug").disabled = True
    create_app().run(host="127.0.0.1", debug=False, load_dotenv=False)
