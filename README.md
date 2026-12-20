# aging-ncbi-agent

Educational research assistant for exploring published aging studies and public NCBI datasets with traceable evidence and safety guardrails.

This first version lets approved users sign in and search PubMed. Each search returns up to ten links to the original PubMed records. The app sends search terms to NCBI. Use public information only.

## Local setup

Use Python 3.10 or newer. From the repository root on Linux or macOS, run

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest -v
umask 077
cp -n .env.example .env
python -c 'import secrets; print(secrets.token_urlsafe(48))'
```

The tests use temporary session data, locally signed tokens and mocked HTTP responses. They need no real credentials. Copy the last command's output into the local `.env` as `SECRET_KEY`. Keep that value private.

1. Register a **confidential web application** with your OpenID Connect provider. Enable authorization code flow with S256 PKCE, the `openid` scope and a query-string callback. Register exactly `http://127.0.0.1:5000/callback` as the redirect URI.
2. Obtain the approved users' `sub` identifiers for this client from your identity administrator. A provider may assign different subject IDs to different clients. Use the exact values from this application's issuer, including case.
3. Create an API key in your [NCBI account settings](https://www.ncbi.nlm.nih.gov/account/settings/). This app requires a key even for local searches.
4. Edit `.env` with the following values. Use single quotes around values containing spaces or a comment character. Existing process environment variables take precedence.

| Variable | Value |
| --- | --- |
| `APP_ORIGIN` | Keep `http://127.0.0.1:5000` locally. Use an HTTPS origin without a trailing slash in deployment. |
| `SECRET_KEY` | Random session signing key generated above. Use a separate key for each environment. |
| `OIDC_ISSUER` | Exact HTTPS issuer from the provider's discovery document, including any tenant path. The app appends `/.well-known/openid-configuration` for discovery. |
| `OIDC_CLIENT_ID` | Registered web client ID. |
| `OIDC_CLIENT_SECRET` | Secret for this confidential client. |
| `OIDC_ALLOWED_SUBJECTS` | Comma-separated list of approved subject IDs. No wildcard. |
| `NCBI_EMAIL` | Operator contact address sent to NCBI. |
| `NCBI_API_KEY` | Server's NCBI API key. Keep it separate from the OIDC credentials. |

Start the development server with `python app.py`. Open [the local search page](http://127.0.0.1:5000/), sign in, search for `aging`, and sign out. Use the exact host shown here so the cookie and callback match.

If sign-in fails, check the issuer, client credentials and redirect URI. A 403 on callback means the subject was denied. Check the client-specific subject ID and restart after editing the allowlist. A 502 on search can indicate a rejected key, a rate limit or an upstream outage.

## Request and credential flow

- `GET /login` starts [OpenID Connect](https://openid.net/specs/openid-connect-core-1_0.html) through Authlib. During login, Flask's signed cookie holds temporary state, nonce and PKCE data. Signed cookies are readable by their holder. Keep secrets out of them.
- `GET /callback` exchanges the code on the server. Authlib checks state and validates the ID token signature, issuer, audience, time claims and nonce. The app checks the subject against the allowlist. It discards provider tokens after the request and requests no offline access.
- After login, the cookie contains a random session ID and CSRF token. SQLite stores a hash of the session ID, issuer, subject and absolute expiry in `instance/sessions.sqlite3`. Sessions expire after one hour. The app checks the allowlist on every protected request and removes expired rows at the next successful login.
- `POST /search` requires a valid session and CSRF token. The server sends the key, contact and query in an HTTPS POST body to the fixed NCBI ESearch endpoint. It refuses redirects and displays only numeric PubMed IDs. Upstream errors produce a generic response.
- `POST /logout` checks CSRF, deletes the local session and clears the browser cookie. The identity provider's own session can remain active.

## Deployment and rotation

Run the Flask factory `app:create_app()` with a production WSGI server on one host. Provide a writable private instance directory shared by its workers. Multiple hosts need a shared session store. Inject settings through your deployment secret manager. Only the local `python app.py` entry point explicitly reads `.env`.

Terminate HTTPS at a trusted proxy, preserve the public Host header and register the new origin plus `/callback` with the provider. HTTPS cookies use Secure, HttpOnly and SameSite=Lax. Keep debug output off. Configure proxy, application and tracing logs to omit query strings, cookies, authorization headers and request bodies. Callback URLs contain short-lived codes. Apply rate limits to login and search according to your [NCBI usage limits](https://www.ncbi.nlm.nih.gov/books/NBK25497/).

Never commit local secrets or session files. If a key leaks, revoke it with its provider, replace the deployed value and restart all workers. Rotate `SECRET_KEY` to invalidate all signed cookies, including when changing OIDC clients. To remove a user, update the allowlist and restart all workers.
