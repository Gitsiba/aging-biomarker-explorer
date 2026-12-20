# Aging Biomarker Explorer

Aging Biomarker Explorer is a Flask web app for finding published research on biomarkers of aging. Enter a PubMed query and get up to **10 clickable PubMed IDs (PMIDs)**. Follow a link to read the study record on PubMed.

The app searches literature. It does not analyze samples, interpret lab results, or calculate biological age.

## Search for studies

If you already have access to a running instance, open its home page and choose **Sign in to search**. To run your own copy, follow [Local setup](#local-setup).

1. Sign in with an approved account.
2. Enter a query in **Search terms** and select **Search**. The app accepts up to 300 characters.
3. Select a PMID to open its PubMed record. If there are no matches, try removing a term.
4. Return to the app and choose **Sign out** when finished.

| Research interest | Example query |
| --- | --- |
| Broad overview | `aging AND biomarkers AND review[pt]` |
| Epigenetic clocks | `"epigenetic clock" AND aging` |
| Telomere length | `"telomere length" AND "healthy aging"` |

The app sends your query to NCBI. **Use public information only.** Keep names, patient identifiers, and private health details out of searches.

## Local setup

You need Python 3.10 or newer, a confidential OpenID Connect (OIDC) web client, an approved account's subject ID, and an NCBI API key. You can run the offline tests before obtaining credentials.

### 1. Install and test

On Linux or macOS, run

```sh
git clone https://github.com/Gitsiba/aging-biomarker-explorer.git
cd aging-biomarker-explorer
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest -v
```

The tests use temporary session data, locally signed tokens, and mocked HTTP responses. They do not contact your identity provider or PubMed.

### 2. Configure sign-in and PubMed access

Create a private settings file and generate a session signing key.

```sh
umask 077
cp -n .env.example .env
python -c 'import secrets; print(secrets.token_urlsafe(48))'
```

Copy the generated value into `SECRET_KEY` in **`.env`**. Keep [`.env.example`](.env.example) free of credentials.

1. Register a **confidential web application** with your OpenID Connect provider. Enable authorization code flow with S256 PKCE, the `openid` scope and a query-string callback. Register exactly `http://127.0.0.1:5000/callback` as the redirect URI.
2. Obtain the approved users' `sub` identifiers for this client from your identity administrator. A provider may assign different subject IDs to different clients. Use the exact values from this application's issuer, including case.
3. Create an API key in your [NCBI account settings](https://www.ncbi.nlm.nih.gov/account/settings/). This app requires a key even for local searches.
4. Edit `.env` with the following values. Use single quotes around values containing spaces or a comment character. Existing process environment variables take precedence.

| Variable | Value |
| --- | --- |
| `APP_ORIGIN` | Keep `http://127.0.0.1:5000` locally. Use an HTTPS origin without a trailing slash in deployment. |
| `SECRET_KEY` | Random session signing key generated above. Use a separate key for each environment. |
| `OIDC_ISSUER` | Exact HTTPS issuer from the provider's discovery document, including any tenant path. The app appends `/.well-known/openid-configuration` for discovery. |
| `OIDC_CLIENT_ID` | Full web client ID. Google client IDs end in `.apps.googleusercontent.com`. |
| `OIDC_CLIENT_SECRET` | Secret for this confidential client. |
| `OIDC_ALLOWED_SUBJECTS` | Comma-separated list of approved subject IDs. Use the `sub` claim, not an email address or client ID. Wildcards are unsupported. |
| `NCBI_EMAIL` | Operator contact address sent to NCBI. |
| `NCBI_API_KEY` | Server's NCBI API key. Keep it separate from the OIDC credentials. |

### 3. Start the app

```sh
python app.py
```

Open [http://127.0.0.1:5000/](http://127.0.0.1:5000/) and [try a search](#search-for-studies). Use this exact address so the host matches the registered callback. Restart the server after changing `.env`.

### Troubleshooting

| Symptom | What to check |
| --- | --- |
| Startup stops with `Set …` | Supply the named setting in `.env` and start the app from the repository root. |
| Sign-in fails | Check the issuer, client ID, client secret, and exact redirect URI. |
| Callback returns 403 | Confirm that the signed-in account's `sub` is in `OIDC_ALLOWED_SUBJECTS`. |
| Search returns 401 | Sign in again. Sessions expire after one hour. |
| Search returns 502 | Check the NCBI key, request limits, and NCBI availability. |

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

## License

[MIT](LICENSE)
