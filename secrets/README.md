# secrets/

Local credentials live here. **Everything in this folder except this README is gitignored.**

Expected files (created during setup, see the main README):

| File | Created by | Scope |
|---|---|---|
| `gmail_client_secret.json` | Download from Google Cloud Console (OAuth client, type "Desktop app") | n/a |
| `gmail_token.json` | `invoice-tracking auth gmail` | `gmail.readonly` + `gmail.send.self` |

Zapier SDK credentials go in `.env`, not here.
